# -*- coding: utf-8 -*-
"""
内置技术指标类因子：BBI乖离 / MACD柱 / RSI / 布林位置 / KDJ的J值。

全部在 data.Panel 宽表上直接实现指标公式（DataFrame 的 rolling/ewm 天然逐列计算），
不依赖 qsys.indicators（那是单标的接口）。只使用当日及以前的数据，严禁未来函数。
价格统一用后复权口径（close_adj = close*factor，high/low 同乘 factor），
避免除权除息造成的指标跳变。
"""

import numpy as np

from qsys.factor import factor


def _safe_div(num, den):
    """宽表除法保护：分母为 0 或缺失时结果为 NaN，并清洗掉 inf。"""
    res = num / den.where(den != 0)
    return res.replace([np.inf, -np.inf], np.nan)


@factor(name="bbi_dev", category="technical",
        description="BBI乖离：收盘价相对多空指标BBI((MA3+MA6+MA12+MA24)/4)的偏离幅度，正值代表多头占优。")
def bbi_dev(panel):
    c = panel.close_adj
    bbi = (c.rolling(3).mean() + c.rolling(6).mean()
           + c.rolling(12).mean() + c.rolling(24).mean()) / 4
    return _safe_div(c, bbi) - 1


@factor(name="macd_hist", category="technical",
        description="MACD柱：快慢线差离值DIF(12,26)减去信号线DEA(9)，再除以收盘价做截面可比归一。")
def macd_hist(panel):
    c = panel.close_adj
    ema_fast = c.ewm(span=12, adjust=False).mean()
    ema_slow = c.ewm(span=26, adjust=False).mean()
    dif = ema_fast - ema_slow
    dea = dif.ewm(span=9, adjust=False).mean()
    return _safe_div(dif - dea, c)


@factor(name="rsi_14", category="technical",
        description="14日相对强弱指标RSI（Wilder平滑）：0-100区间，值越大代表近期买方力量越强。")
def rsi_14(panel):
    diff = panel.close_adj.diff()
    up = diff.clip(lower=0).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    down = (-diff.clip(upper=0)).ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    # RSI = 100*up/(up+down)；up+down==0（长期无波动）时为NaN
    return _safe_div(100 * up, up + down)


@factor(name="boll_pos", category="technical",
        description="布林带位置：(收盘价-20日均线)/(2倍20日标准差)，即中心化的%b，衡量价格在布林带中的相对位置。")
def boll_pos(panel):
    c = panel.close_adj
    mid = c.rolling(20).mean()
    std = c.rolling(20).std()
    return _safe_div(c - mid, 2 * std)


@factor(name="kdj_j", category="technical",
        description="KDJ的J值：9日RSV经ewm(com=2)两次平滑得K、D后取J=3K-2D，反映超买超卖动量。")
def kdj_j(panel):
    f = panel.factor
    h = panel.high * f
    l = panel.low * f
    c = panel.close_adj
    low_n = l.rolling(9).min()
    high_n = h.rolling(9).max()
    # RSV=(C-9日最低)/(9日最高-9日最低)*100；最高==最低时为NaN（除零保护）
    rsv = _safe_div((c - low_n) * 100, high_n - low_n)
    k = rsv.ewm(com=2, adjust=False).mean()
    d = k.ewm(com=2, adjust=False).mean()
    return 3 * k - 2 * d
