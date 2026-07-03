# -*- coding: utf-8 -*-
"""
最新论文因子库（ARCHITECTURE.md 第21节契约，category="paper"）。

先经 WebSearch 文献检索（2023-2026 A股/横截面选股研究），实现 8 个
仅需日频 OHLCV + 股本 的因子。检索确认的真实出处写在各因子 docstring：

1. overnight_rev_20   隔夜收益反转
   Lou, Polk & Skouras (2019, JFE) "A tug of war: Overnight versus intraday
   expected returns" 首次拆解隔夜/日内收益；A股证据：Jiang et al. (2022,
   Pacific-Basin Finance Journal) "Overnight returns, daytime reversals, and
   future stock returns: Is China different?" —— A股隔夜收益普遍为负且高隔夜
   收益个股未来收益更低（负向因子）。
2. max_lottery_20     彩票效应 MAX
   Bali, Cakici & Whitelaw (2011, JFE) "Maxing out"；A股证据：Gu, Hu & Xiong
   (2025, Accounting & Finance) "Dissecting the lottery-like anomaly:
   Evidence from China"。
3. salience_st_20     凸显性理论 ST（本次检索新增，非保底清单）
   Cosemans & Frehen (2021, JFE) "Salience theory and stock prices"；A股证据：
   Sun & Gao 等 (2023, Journal of Empirical Finance) "Salience theory in price
   and trading volume: Evidence from China"、(2024, Pacific-Basin Finance
   Journal) "The change in salience and the cross-section of stock returns:
   Empirical evidence from China A-shares"。
4. ideal_amplitude_20 理想振幅（本次检索新增，非保底清单）
   开源证券金工"市场微观结构研究系列"《振幅因子的隐藏结构》：按股价高低价态
   切割振幅，高价态振幅减低价态振幅为强负向因子（截至2024-2025定期跟踪仍有效）。
5. pv_corr_20         量价相关性
   国盛证券金工《2024年度金融工程中期策略展望》(2024-07) 日频量价相关
   daily_pv_corr；量价背离逻辑经典出处可溯 Ying (1966)。
6. turnover_chg_5_60  换手率变化（依赖股本缓存）
   Liu, Stambaugh & Yuan (2019, JFE) "Size and value in China" 以换手率代理
   投机强度；异常换手（近期/长期换手比）为A股强负向因子（国内券商金工通用）。
7. ivol_20            特质波动率
   Ang, Hodrick, Xing & Zhang (2006, JF)；A股证据：Replicating and Digesting
   Anomalies in the Chinese A-Share Market (2023, Management Science)——A股
   显著异象集中于交易类变量（换手/波动/流动性）。
8. streak_reversal    连涨连跌反转
   Grinblatt & Moskowitz (2004, JFE) 连续收益的信息含量；A股短周期反转强于
   动量（同上 Management Science 2023 复现结论），连涨越久反转预期越强。

实现约束：全部 Panel 宽表向量化（滚动窗口类因子用 numpy sliding_window_view
按列分块，块内向量化，不逐股循环）；只用截至当日数据，禁止未来函数；
除零/NaN 防护；float32 输出控制内存。
换手率因子的股本来自 qsys.neutralize.build_shares_table()（读缓存
data/aux_win/shares.parquet 或 data/aux/），单位为股（volume 亦为股，
经实测 000001.SZ 日换手约 0.4%，量级正确无需换算）；股本缓存不可用时
turnover_chg_5_60 返回全 NaN。
"""

import numpy as np
import pandas as pd

from qsys.factor import factor

# 滚动窗口分块大小（列数）：控制 sliding_window_view 物化时的内存峰值
_CHUNK = 128


def _safe_div(num, den):
    """宽表除法保护：分母为0/负/缺失 → NaN，并清洗 inf。"""
    res = num / den.where(den > 0)
    return res.replace([np.inf, -np.inf], np.nan)


def _empty_like_close(panel):
    """与 panel.close 同形的全 NaN 宽表。"""
    return pd.DataFrame(np.nan, index=panel.close.index,
                        columns=panel.close.columns, dtype="float32")


# ---------------------------------------------------------------------------
# 1. 隔夜收益反转
# ---------------------------------------------------------------------------

@factor(name="overnight_rev_20", category="paper",
        description="隔夜收益反转：近20日隔夜收益(开盘/昨收-1)累计取负，A股高隔夜收益者未来收益更低"
                    "（出处：Lou-Polk-Skouras 2019 JFE；A股 Jiang et al. 2022 PBFJ）。")
def overnight_rev_20(panel):
    """隔夜收益反转因子。

    公式：overnight_t = open_adj_t / close_adj_{t-1} - 1；
          factor = -Σ_{近20日} overnight。
    出处：Lou, Polk & Skouras (2019, JFE) 隔夜/日内收益拆解（tug of war）；
    A股证据 Jiang et al. (2022, Pacific-Basin Finance Journal)
    "Overnight returns, daytime reversals, and future stock returns:
    Is China different?"：A股隔夜收益整体为负、横截面上高隔夜收益预示低未来
    收益，故取负构造。复权口径：开盘与昨收均为后复权，除权日不产生假隔夜跳空。
    """
    o = panel.open_adj
    c_prev = panel.close_adj.shift(1)
    overnight = _safe_div(o, c_prev) - 1
    return (-overnight.rolling(20, min_periods=15).sum()).astype("float32")


# ---------------------------------------------------------------------------
# 2. 彩票效应 MAX
# ---------------------------------------------------------------------------

@factor(name="max_lottery_20", category="paper",
        description="彩票效应MAX：近20日最大单日收益取负，博彩型股票被高估后收益更低"
                    "（出处：Bali et al. 2011 JFE；A股 Gu-Hu-Xiong 2025 Accounting & Finance）。")
def max_lottery_20(panel):
    """彩票效应 MAX 因子。

    公式：factor = -max(ret_{t-19..t})。
    出处：Bali, Cakici & Whitelaw (2011, JFE) "Maxing out: Stocks as lotteries
    and the cross-section of expected returns"；A股证据 Gu, Hu & Xiong (2025,
    Accounting & Finance) "Dissecting the lottery-like anomaly: Evidence from
    China"——A股博彩偏好显著，高MAX组合未来收益显著为负，故取负。
    """
    return (-panel.returns.rolling(20, min_periods=15).max()).astype("float32")


# ---------------------------------------------------------------------------
# 3. 凸显性理论 ST
# ---------------------------------------------------------------------------

def _rolling_salience_st(r_vals, sal_vals, window=20, delta=0.7):
    """滚动凸显性加权收益差 ST（numpy 分块向量化）。

    对每个 (t, 股票)：取近 window 日收益 r 与凸显度 sal，按 sal 降序得名次 k
    （最凸显 k=0），权重 w=delta^k 归一化，ST = Σ w*r - mean(r)
    （凸显加权收益 − 等权收益）。窗口内任一日缺失 → NaN。
    按列分块控制 sliding_window_view 物化内存。
    """
    T, C = r_vals.shape
    out = np.full((T, C), np.nan, dtype="float32")
    if T < window:
        return out
    base = np.arange(window)
    for j0 in range(0, C, _CHUNK):
        j1 = min(j0 + _CHUNK, C)
        r = r_vals[:, j0:j1]
        s = sal_vals[:, j0:j1]
        rw = np.lib.stride_tricks.sliding_window_view(r, window, axis=0)
        sw = np.lib.stride_tricks.sliding_window_view(s, window, axis=0)
        valid = np.isfinite(rw).all(axis=2) & np.isfinite(sw).all(axis=2)
        # NaN 凸显度填 -inf 使其排到最后（这些窗口最终会被 valid 掩掉）
        s_filled = np.where(np.isfinite(sw), sw, -np.inf)
        order = np.argsort(-s_filled, axis=2, kind="stable")
        ranks = np.empty_like(order)
        np.put_along_axis(ranks, order, base[None, None, :], axis=2)
        w = (delta ** ranks).astype("float64")
        w /= w.sum(axis=2, keepdims=True)
        rw64 = np.where(np.isfinite(rw), rw, 0.0).astype("float64")
        st = (w * rw64).sum(axis=2) - rw64.mean(axis=2)
        out[window - 1:, j0:j1] = np.where(valid, st, np.nan).astype("float32")
    return out


@factor(name="salience_st_20", category="paper",
        description="凸显性ST：近20日按相对市场的凸显度加权收益减等权收益，凸显上涨被追高后收益走低取原值即负向已内含"
                    "（出处：Cosemans-Frehen 2021 JFE；A股 JEF 2023 / PBFJ 2024）。")
def salience_st_20(panel):
    """凸显性理论 ST 因子（简化日频实现）。

    公式：市场收益 rm_t = 全市场 returns 行均值；
          凸显度 sigma_it = |r_it - rm_t| / (|r_it| + |rm_t| + theta)，theta=0.1；
          近20日窗口内按 sigma 降序名次 k（最凸显 k=0），权重 w ∝ delta^k
          （delta=0.7，归一化后求和为1）；
          ST_it = Σ w*r − mean(r)（凸显加权收益 − 等权收益）。
    ST 大 = 凸显的是上涨日 → 被凸显思维投资者追高、当前高估 → 未来收益低，
    ST 本身即负向预测（高 ST 做空端），保留原值方向由回测 IC 符号体现。
    出处：Cosemans & Frehen (2021, JFE) "Salience theory and stock prices:
    Empirical evidence"（原文 ST = cov(w, r)，月频；此处为日频滚动简化版）；
    A股证据："Salience theory in price and trading volume: Evidence from
    China" (2023, Journal of Empirical Finance)、"The change in salience and
    the cross-section of stock returns: Empirical evidence from China
    A-shares" (2024, Pacific-Basin Finance Journal)。
    """
    r = panel.returns.to_numpy(dtype="float32")
    # 全市场等权收益（pandas skipna 行均值，避免全NaN行的 numpy 警告）
    rm = panel.returns.mean(axis=1).to_numpy(dtype="float32")[:, None]
    sal = np.abs(r - rm) / (np.abs(r) + np.abs(rm) + 0.1)
    st = _rolling_salience_st(r, sal, window=20, delta=0.7)
    # 高 ST → 未来低收益，取负使因子值大 = 预期收益高（与其余负向异象口径一致）
    return pd.DataFrame(-st, index=panel.returns.index,
                        columns=panel.returns.columns)


# ---------------------------------------------------------------------------
# 4. 理想振幅
# ---------------------------------------------------------------------------

def _rolling_ideal_amplitude(close_vals, amp_vals, window=20, k=5):
    """滚动理想振幅（numpy 分块向量化）。

    对每个 (t, 股票)：近 window 日中，按复权收盘价排序，取价格最高的 k 日
    振幅均值 V_high 与最低的 k 日振幅均值 V_low，返回 V_high - V_low。
    窗口内任一日缺失 → NaN。
    """
    T, C = close_vals.shape
    out = np.full((T, C), np.nan, dtype="float32")
    if T < window:
        return out
    for j0 in range(0, C, _CHUNK):
        j1 = min(j0 + _CHUNK, C)
        c = close_vals[:, j0:j1]
        a = amp_vals[:, j0:j1]
        cw = np.lib.stride_tricks.sliding_window_view(c, window, axis=0)
        aw = np.lib.stride_tricks.sliding_window_view(a, window, axis=0)
        valid = np.isfinite(cw).all(axis=2) & np.isfinite(aw).all(axis=2)
        c_filled = np.where(np.isfinite(cw), cw, np.inf)
        order = np.argsort(c_filled, axis=2, kind="stable")  # 升序：前k低价态,后k高价态
        aw64 = np.where(np.isfinite(aw), aw, 0.0).astype("float64")
        v_low = np.take_along_axis(aw64, order[:, :, :k], axis=2).mean(axis=2)
        v_high = np.take_along_axis(aw64, order[:, :, -k:], axis=2).mean(axis=2)
        out[window - 1:, j0:j1] = np.where(valid, v_high - v_low,
                                           np.nan).astype("float32")
    return out


@factor(name="ideal_amplitude_20", category="paper",
        description="理想振幅：近20日高价态5日振幅均值减低价态5日振幅均值取负，高位放大振幅预示回落"
                    "（出处：开源证券金工·市场微观结构系列《振幅因子的隐藏结构》）。")
def ideal_amplitude_20(panel):
    """理想振幅因子（振幅的高低价态切割）。

    公式：日振幅 amp_t = (high_t - low_t) * factor_t / close_adj_{t-1}
          （分子用后复权高低价差，除权日不失真）；
          近20日内按后复权收盘价排序，V_high = 价格最高5日的 amp 均值，
          V_low = 价格最低5日的 amp 均值；factor = -(V_high - V_low)。
    出处：开源证券金融工程"市场微观结构研究系列"《振幅因子的隐藏结构》——
    振幅信息存在价态结构性差异：高价态振幅为强负向（高位放大波动预示见顶），
    低价态振幅偏正向；两者相减得"理想振幅"，取负后因子值大 = 预期收益高。
    该系列因子在开源金工 2024-2025 年定期跟踪中持续有效。
    """
    c_adj = panel.close_adj
    amp = _safe_div((panel.high - panel.low) * panel.factor, c_adj.shift(1))
    ia = _rolling_ideal_amplitude(c_adj.to_numpy(dtype="float32"),
                                  amp.to_numpy(dtype="float32"),
                                  window=20, k=5)
    return pd.DataFrame(-ia, index=c_adj.index, columns=c_adj.columns)


# ---------------------------------------------------------------------------
# 5. 量价相关性
# ---------------------------------------------------------------------------

@factor(name="pv_corr_20", category="paper",
        description="量价相关性：20日收盘价与成交量的滚动相关取负，量价背离（缩量上涨）更健康"
                    "（出处：国盛证券金工2024中期策略 daily_pv_corr；经典 Ying 1966）。")
def pv_corr_20(panel):
    """量价相关性因子。

    公式：factor = -corr_20(close_adj, volume)（Pearson 滚动相关）。
    出处：国盛证券金融工程《2024年度金融工程中期策略展望》(2024-07) 中
    日频量价相关 daily_pv_corr 因子（负向：量价同涨=拥挤追高，未来收益低；
    量价负相关=缩量上涨/放量下跌后的修复，未来收益高，故取负）；
    量价关系经典出处 Ying (1966, Econometrica)。
    相关系数对价格量纲不敏感，volume 直接用原始成交量。
    """
    corr = panel.close_adj.rolling(20, min_periods=15).corr(panel.volume)
    return (-corr.replace([np.inf, -np.inf], np.nan)).astype("float32")


# ---------------------------------------------------------------------------
# 6. 换手率变化（依赖股本缓存）
# ---------------------------------------------------------------------------

@factor(name="turnover_chg_5_60", category="paper",
        description="换手率变化：近5日均换手/近60日均换手取负，异常放量换手预示投机过热"
                    "（出处：Liu-Stambaugh-Yuan 2019 JFE 换手投机代理；国内券商金工通用）。")
def turnover_chg_5_60(panel):
    """换手率变化（异常换手）因子。

    公式：turnover_t = volume_t / shares_t（均为股，实测 000001.SZ 日换手
          约0.4%，量级正确无需单位换算）；
          factor = -(mean_5(turnover) / mean_60(turnover))。
    出处：Liu, Stambaugh & Yuan (2019, JFE) "Size and value in China" 以
    换手率代理散户投机强度；近/远期换手比（异常换手）为A股经典负向因子
    （国内券商金工低频量价因子库通用构造）。
    依赖：股本宽表来自 qsys.neutralize.build_shares_table()（缓存
    data/aux_win/shares.parquet 或 data/aux/shares.parquet，源数据为
    balance_sheet 的 TOT_SHARE 按公告日生效）。股本缓存不可用（文件缺失且
    无法重建）时本因子返回全 NaN。
    """
    try:
        from qsys import neutralize
        shares = neutralize.build_shares_table()
        if shares is None or shares.shape[1] == 0:
            return _empty_like_close(panel)
    except Exception:
        return _empty_like_close(panel)
    vol = panel.volume
    sh = shares.reindex(index=vol.index, columns=vol.columns)
    turn = _safe_div(vol, sh)
    ratio = _safe_div(turn.rolling(5, min_periods=4).mean(),
                      turn.rolling(60, min_periods=40).mean())
    return (-ratio).astype("float32")


# ---------------------------------------------------------------------------
# 7. 特质波动率
# ---------------------------------------------------------------------------

@factor(name="ivol_20", category="paper",
        description="特质波动率：对市场等权收益60日滚动beta回归后残差的20日标准差取负，高特质波动预示低收益"
                    "（出处：Ang et al. 2006 JF；A股 Management Science 2023 异象复现）。")
def ivol_20(panel):
    """特质波动率因子（IVOL puzzle）。

    公式：市场收益 rm_t = panel.returns 行均值（全市场等权）；
          beta_it = cov_60(r_i, rm) / var_60(rm)（60日滚动）；
          残差 e_it = r_it - beta_it * rm_t；factor = -std_20(e)。
    出处：Ang, Hodrick, Xing & Zhang (2006, JF) "The cross-section of
    volatility and expected returns"；A股证据 "Replicating and Digesting
    Anomalies in the Chinese A-Share Market" (2023, Management Science)：
    A股显著异象以波动率/换手等交易类变量为主，IVOL 负溢价稳健，故取负。
    beta 用截至当日的滚动窗口估计，无未来数据。
    """
    r = panel.returns.astype("float64")
    rm = r.mean(axis=1)  # 全市场等权日收益
    r_rm = r.mul(rm, axis=0)
    cov = (r_rm.rolling(60, min_periods=40).mean()
           - r.rolling(60, min_periods=40).mean()
             .mul(rm.rolling(60, min_periods=40).mean(), axis=0))
    var_m = ((rm ** 2).rolling(60, min_periods=40).mean()
             - rm.rolling(60, min_periods=40).mean() ** 2)
    beta = cov.div(var_m.where(var_m > 0), axis=0)
    resid = r - beta.mul(rm, axis=0)
    ivol = resid.rolling(20, min_periods=15).std()
    return (-ivol.replace([np.inf, -np.inf], np.nan)).astype("float32")


# ---------------------------------------------------------------------------
# 8. 连涨连跌反转
# ---------------------------------------------------------------------------

@factor(name="streak_reversal", category="paper",
        description="连涨连跌反转：当前连续同向收益天数×方向取负，连涨越久反转预期越强"
                    "（出处：Grinblatt-Moskowitz 2004 JFE；A股短期反转显著强于动量）。")
def streak_reversal(panel):
    """连涨连跌反转因子。

    公式：streak_t = 截至当日的连续同向（日收益符号相同且非零）天数 × 符号；
          factor = -streak（连涨5天 → -5，连跌3天 → +3）。
    出处：Grinblatt & Moskowitz (2004, JFE) "Predicting stock price movements
    from past returns: the role of consistency and tax-loss selling" 证明
    连续性（streak）含独立定价信息；A股短期反转效应显著强于动量
    （Replicating anomalies in China, 2023, Management Science），连续同向
    走势越长反转预期越强，故取负。
    向量化：last-change-index 技巧（np.maximum.accumulate），无逐股循环。
    收益为0或缺失 → 中断计数；当日收益缺失 → 因子 NaN。
    """
    v = panel.returns.to_numpy(dtype="float32")
    T, C = v.shape
    if T == 0:
        return _empty_like_close(panel)
    s = np.sign(v)
    snz = np.where(np.isfinite(s), s, 0.0)
    prev = np.vstack([np.zeros((1, C), dtype="float32"), snz[:-1]])
    # 断点：符号变化 或 当日无涨跌（0/缺失）
    change = (snz != prev) | (snz == 0.0)
    t_idx = np.arange(T, dtype="int64")[:, None]
    last_change = np.maximum.accumulate(np.where(change, t_idx, -1), axis=0)
    streak_len = (t_idx - last_change + 1).astype("float32")
    streak = streak_len * snz
    out = np.where(np.isfinite(v), -streak, np.nan).astype("float32")
    return pd.DataFrame(out, index=panel.returns.index,
                        columns=panel.returns.columns)
