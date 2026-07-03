# -*- coding: utf-8 -*-
"""
WorldQuant 101 Formulaic Alphas 精选10个（Kakushadze, 2015, arXiv:1601.00991）。

仅使用日频量价数据（open/high/low/close/volume/amount/factor 宽表），
文件内自带全部算子工具函数（_ 前缀），全部宽表向量化，禁止未来函数。

价格口径约定（每个因子处再单独注明）：
- 跨日 delta / corr / rank(价格水平) 类：用后复权价 price * panel.factor，
  避免除权除息造成的跳变污染时序运算（001/002的log(volume)项/003/006/012/026）。
- 纯日内比值 / 日内结构类：分子分母同日同乘复权因子会自动抵消（或根本不跨日），
  直接用原始价（041/053/054/101；002 的 (close-open)/open 项同理用原始价）。
- vwap = amount / volume（元，原始价口径，除零保护）。
"""

import numpy as np
import pandas as pd

from qsys.factor import factor


# ---------------------------------------------------------------------------
# 算子工具（全部作用于 DataFrame(date x code) 宽表）
# ---------------------------------------------------------------------------

def _safe_div(num, den):
    """宽表除法保护：分母为 0 或缺失时结果为 NaN，并清洗 inf。"""
    res = num / den.where(den != 0)
    return res.replace([np.inf, -np.inf], np.nan)


def _log(df):
    """自然对数，<=0 的输入置 NaN（log(0)/log(负) 防护）。"""
    return np.log(df.where(df > 0))


def _sign(df):
    return np.sign(df)


def _signedpower(df, power):
    """signedpower(x, a) = sign(x) * |x|^a。"""
    return np.sign(df) * df.abs() ** power


def _cs_rank(df):
    """截面百分位排名（横截面操作，天然无未来数据）。"""
    return df.rank(axis=1, pct=True)


def _delay(df, n):
    """d 天前的值。"""
    return df.shift(n)


def _delta(df, n):
    """当日值 - d 天前的值。"""
    return df.diff(n)


def _stddev(df, n):
    """滚动 n 日标准差。"""
    return df.rolling(n, min_periods=n).std()


def _ts_max(df, n):
    return df.rolling(n, min_periods=n).max()


def _ts_min(df, n):
    return df.rolling(n, min_periods=n).min()


def _ts_corr(x, y, n):
    """滚动 n 日相关系数（按列配对），极端数据下裁剪到 [-1,1] 并清洗 inf。"""
    corr = x.rolling(n, min_periods=n).corr(y)
    return corr.replace([np.inf, -np.inf], np.nan).clip(-1, 1)


def _ts_rank(df, n):
    """当日值在过去 n 日窗口内的时序百分位排名。

    numpy 滑窗实现（sliding_window_view 为零拷贝视图），
    2200列 x 3300行、n<=10 时耗时在秒级，远快于 rolling.apply。
    窗口内含 NaN 则该点输出 NaN。
    """
    arr = df.to_numpy(dtype=np.float32)
    out = np.full(arr.shape, np.nan, dtype=np.float32)
    if arr.shape[0] >= n:
        win = np.lib.stride_tricks.sliding_window_view(arr, n, axis=0)  # (T-n+1, C, n)
        valid = ~np.isnan(win).any(axis=-1)
        last = win[..., -1]
        rank = (win <= last[..., None]).sum(axis=-1).astype(np.float32) / n
        out[n - 1:] = np.where(valid, rank, np.nan)
    return pd.DataFrame(out, index=df.index, columns=df.columns)


def _ts_argmax(df, n):
    """过去 n 日窗口内最大值出现的位置（0=窗口最早一天, n-1=当日）。

    同样用 numpy 滑窗实现（rolling.apply 在 2200x3300 规模下过慢），
    窗口内含 NaN 则输出 NaN。
    """
    arr = df.to_numpy(dtype=np.float32)
    out = np.full(arr.shape, np.nan, dtype=np.float32)
    if arr.shape[0] >= n:
        win = np.lib.stride_tricks.sliding_window_view(arr, n, axis=0)  # (T-n+1, C, n)
        valid = ~np.isnan(win).any(axis=-1)
        filled = np.where(np.isnan(win), -np.inf, win)
        am = np.argmax(filled, axis=-1).astype(np.float32)
        out[n - 1:] = np.where(valid, am, np.nan)
    return pd.DataFrame(out, index=df.index, columns=df.columns)


def _vwap(panel):
    """vwap = 成交额 / 成交量（元/股，原始价口径），成交量为 0 时 NaN。"""
    return _safe_div(panel.amount, panel.volume)


# ---------------------------------------------------------------------------
# 10 个 Alpha 因子
# ---------------------------------------------------------------------------

@factor(name="wq_alpha001", category="worldquant",
        description="Alpha#001 波动切换动量：下跌日看波动率、上涨日看价格，取近5日峰值位置的截面排名，捕捉动量高点后的持续效应。")
def wq_alpha001(panel):
    # 口径：returns 基于后复权价；close 用后复权价（跨日 ts_argmax 比较价格水平）
    # rank(ts_argmax(signedpower(returns<0 ? stddev(returns,20) : close, 2), 5)) - 0.5
    ret = panel.returns
    base = _stddev(ret, 20).where(ret < 0, panel.close_adj)
    base = base.where(ret.notna())          # 收益缺失（停牌/首日）时不给值
    sp = _signedpower(base, 2.0)
    return _cs_rank(_ts_argmax(sp, 5)) - 0.5


@factor(name="wq_alpha002", category="worldquant",
        description="Alpha#002 量价背离：成交量变化排名与日内涨幅排名6日负相关，量增价涨同步性弱者得分高，捕捉量价背离反转。")
def wq_alpha002(panel):
    # -1 * ts_corr(rank(delta(log(volume),2)), rank((close-open)/open), 6)
    # 口径：(close-open)/open 为日内比值，复权因子抵消，用原始价；volume 跨日 delta 用原始成交量
    r1 = _cs_rank(_delta(_log(panel.volume), 2))
    r2 = _cs_rank(_safe_div(panel.close - panel.open, panel.open))
    return -1 * _ts_corr(r1, r2, 6)


@factor(name="wq_alpha003", category="worldquant",
        description="Alpha#003 价量排名负相关：开盘价截面排名与成交量截面排名的10日相关取负，捕捉高价放量的反转效应。")
def wq_alpha003(panel):
    # -1 * ts_corr(rank(open), rank(volume), 10)
    # 口径：rank(open) 跨日参与时序相关，用后复权开盘价避免除权跳变
    return -1 * _ts_corr(_cs_rank(panel.open_adj), _cs_rank(panel.volume), 10)


@factor(name="wq_alpha006", category="worldquant",
        description="Alpha#006 开盘价与成交量原始负相关：10日价量同向性取负，量价齐升的股票被做空，捕捉放量滞涨反转。")
def wq_alpha006(panel):
    # -1 * ts_corr(open, volume, 10)
    # 口径：open 跨日参与时序相关，用后复权开盘价
    return -1 * _ts_corr(panel.open_adj, panel.volume, 10)


@factor(name="wq_alpha012", category="worldquant",
        description="Alpha#012 量升价跌反转：成交量变化方向乘以负的价格变化，放量下跌看多、放量上涨看空，捕捉短期反转。")
def wq_alpha012(panel):
    # sign(delta(volume,1)) * (-1 * delta(close,1))
    # 口径：delta(close,1) 跨日差分，用后复权收盘价（契约指定用复权价）
    return _sign(_delta(panel.volume, 1)) * (-1 * _delta(panel.close_adj, 1))


@factor(name="wq_alpha026", category="worldquant",
        description="Alpha#026 量价时序排名相关取负：成交量与最高价各自5日时序排名的相关峰值取负，惩罚量价趋势过度同步的股票。")
def wq_alpha026(panel):
    # -1 * ts_max(ts_corr(ts_rank(volume,5), ts_rank(high,5), 5), 3)
    # 口径：high 跨日做时序排名，用后复权最高价
    tr_v = _ts_rank(panel.volume, 5)
    tr_h = _ts_rank(panel.high * panel.factor, 5)
    return -1 * _ts_max(_ts_corr(tr_v, tr_h, 5), 3)


@factor(name="wq_alpha041", category="worldquant",
        description="Alpha#041 几何均价对VWAP溢价：高低价几何平均减成交均价，衡量日内价格重心相对成交重心的偏离。")
def wq_alpha041(panel):
    # sqrt(high*low) - vwap
    # 口径：同日价格与 vwap 相减，复权因子对两项一致，直接用原始价
    geo = np.sqrt((panel.high * panel.low).clip(lower=0))
    return geo - _vwap(panel)


@factor(name="wq_alpha053", category="worldquant",
        description="Alpha#053 日内多空结构9日变化取负：收盘价在日内高低区间位置的变化反向，捕捉日内强弱切换的反转。")
def wq_alpha053(panel):
    # -1 * delta(((close-low)-(high-close))/(close-low), 9)
    # 口径：内层为日内无量纲比值（复权因子抵消），用原始价；delta 作用于比值本身，跨日安全
    inner = _safe_div((panel.close - panel.low) - (panel.high - panel.close),
                      panel.close - panel.low)
    return -1 * _delta(inner, 9)


@factor(name="wq_alpha054", category="worldquant",
        description="Alpha#054 日内动量强化：收盘距最低的幅度乘以开收盘五次方比值，放大收盘强于开盘且远离最低价的信号。")
def wq_alpha054(panel):
    # -1 * (low-close)*open^5 / ((low-high)*close^5)
    # 口径：整体为无量纲比值（复权因子 f^6 上下抵消），用原始价；
    #      改写为 (low-close)/(low-high) * (open/close)^5 避免 float32 五次方溢出
    part1 = _safe_div(panel.low - panel.close, panel.low - panel.high)
    part2 = _safe_div(panel.open, panel.close) ** 5
    return -1 * part1 * part2


@factor(name="wq_alpha101", category="worldquant",
        description="Alpha#101 日内动量：收盘相对开盘的涨幅除以日内振幅，衡量当日多头把价格推到区间上沿的力度。")
def wq_alpha101(panel):
    # (close-open) / (high-low+0.001)
    # 口径：纯日内结构，用原始价（+0.001 为原始价口径的平滑常数）
    den = panel.high - panel.low + 0.001
    return _safe_div(panel.close - panel.open, den)
