# -*- coding: utf-8 -*-
"""
扫描器模块（ARCHITECTURE.md 第13节契约）。

scan(date=None, force=False)：对指定交易日全市场跑一遍技术信号扫描，
全部信号基于 Panel 宽表向量化计算（不逐股读文件），结果缓存
data/screener/{date}.json，缓存命中直接返回（force=True 强制重算）。

信号清单（key → 中文名）：
- vol_breakout    放量突破：成交额>2倍20日均额 且 收盘创前60日新高
- bbi_cross_up    站上BBI：昨收<昨BBI 且 今收>今BBI
- macd_golden     MACD金叉：DIF 昨日在 DEA 下方、今日上穿
- near_gap        接近缺口：距最近未回补缺口区间边缘<3%（近120日缺口，
                  回补判定用未来最低价的反向 cummin / 未来最高价的反向 cummax）
- inflow_streak   连续资金流入：mfv(=amount*clv) 连续≥3日>0 且 5日流入强度居截面前10%
- oversold_bounce 超跌反弹：昨日RSI14<30 且 今日阳线 且 成交额>1.5倍20日均额
- limit_up        今日涨停(近似)：涨幅达板别近似阈值 且 收盘=最高
- broken_limit    炸板(近似)：盘中触及涨停阈值但收盘未封住
- wshf_pierce     王绍涵·一阳穿多线：前30个交易日内有放量洗盘，今日放量阳线收上全部MA5/10/20/30/60
- wshf_bbi_touch  王绍涵·首踩BBI：穿线站稳后首次回踩BBI未跌穿（主升浪临界，§45/46）
- wshf_target_hit 王绍涵·核心卖点：穿线后首次触及2×洗盘低点（回本位）
- bbi_main_520    BBI主图·520启动：重新站上MA5/MA20且位于长期趋势线上方
- bbi_main_touch  BBI主图·趋势回踩：多头趋势中回踩BBI后收回
- bbi_main_sell   BBI主图·超买回落：强弱指标从70上方回落

涨跌停阈值按代码前缀分板别：60/00→0.10、30/68→0.20、8/4开头→0.30
（近似触发线分别取 9.8% / 19.8% / 29%）。

容忍 panel 部分数据：NaN 行情在所有布尔比较中自然为 False，被排除。
"""

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from qsys import data
from qsys import wshf as qwshf
from qsys import bbi_main as qbbi

# 缓存目录（模块自行 mkdir）
CACHE_DIR = data.DATA_ROOT / "screener"

# 计算窗口（交易日）：缺口需要 121+1，ewm(MACD/RSI) 需要足够行数收敛
_TAIL = 160
# 缺口只看近 120 日
_GAP_TAIL = 122
# 每个信号最多返回的股票数
_MAX_STOCKS = 80
_CACHE_VERSION = 5

# 信号中文名与一句话说明（契约要求的 name / desc）
_SIGNAL_META = {
    "vol_breakout": ("放量突破", "成交额>2倍20日均额且收盘创前60日新高"),
    "bbi_cross_up": ("站上BBI", "收盘价由下向上穿越多空指标BBI"),
    "macd_golden": ("MACD金叉", "DIF昨日低于DEA、今日上穿DEA"),
    "near_gap": ("接近缺口", "现价距最近未回补缺口区间边缘不足3%"),
    "inflow_streak": ("连续资金流入", "资金流连续3日以上净流入且5日流入强度居截面前10%"),
    "oversold_bounce": ("超跌反弹", "昨日RSI14<30且今日放量收阳(量>1.5倍20日均额)"),
    "limit_up": ("今日涨停(近似)", "涨幅达板别阈值且收盘=最高价(按日线近似判定)"),
    "broken_limit": ("炸板(近似)", "盘中最高触及涨停阈值但收盘未封住(按日线近似判定)"),
    "wshf_pierce": (
        "王绍涵·一阳穿多线",
        "前30个交易日内必须出现放量洗盘破位，今日阳线放量收上全部MA5/10/20/30/60（形态确立）",
    ),
    "wshf_bbi_touch": (
        "王绍涵·核心买点（首踩BBI）",
        "一阳穿多线后曾连续至少5日收于BBI上方，今日首次回踩BBI且收盘未有效跌破（主升浪临界买点）",
    ),
    "wshf_target_hit": (
        "王绍涵·核心卖点（回本位）",
        "一阳穿多线后，今日盘中最高价首次触及2×洗盘低点；每轮形态仅触发一次",
    ),
    "bbi_main_520": ("BBI主图·520启动", "股价重新站上MA5和MA20，并保持在自适应长期趋势线上方"),
    "bbi_main_touch": ("BBI主图·趋势回踩", "多头趋势与活跃度满足条件，今日回踩BBI后收回"),
    "bbi_main_sell": ("BBI主图·超买回落S", "强弱指标昨日不低于70，今日回落到70以下"),
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _jf(v, nd=6):
    """JSON 安全 float：NaN/Inf/异常 -> None，其余 round(nd)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return round(f, nd)


def limit_thresholds(codes):
    """按代码前缀分板别的涨跌停阈值。

    返回 (exact, trigger) 两个 pd.Series（index=code）：
    - exact：精确阈值  60/00主板 0.10、30/68创业科创 0.20、8/4北交 0.30
    - trigger：近似触发线 9.8% / 19.8% / 29%（日线数据只能近似判定涨停）
    """
    exact, trig = [], []
    for c in codes:
        s = str(c)
        if s.startswith(("30", "68")):
            e, t = 0.20, 0.198
        elif s.startswith(("8", "4")):
            e, t = 0.30, 0.290
        else:  # 60/00 主板（其余前缀也按主板兜底）
            e, t = 0.10, 0.098
        exact.append(e)
        trig.append(t)
    idx = pd.Index(codes)
    return pd.Series(exact, index=idx), pd.Series(trig, index=idx)


def _resolve_date(panel, date):
    """把入参日期解析成 panel 中的实际交易日（<=date 的最后一个交易日）。

    v1 教训：整数会被 pandas 当纳秒时间戳，必须先 str() 再 to_datetime。
    """
    dates = panel.dates
    if len(dates) == 0:
        raise ValueError("panel 无数据，请先构建 panel")
    if date is None or str(date).strip() == "":
        return dates[-1]
    ts = pd.to_datetime(str(date).strip())
    valid = dates[dates <= ts]
    if len(valid) == 0:
        raise ValueError(f"日期 {date} 早于 panel 起始日 {dates[0].date()}")
    return valid[-1]


def _clv_mfv(close, high, low, amount):
    """宽表向量化资金流代理 mfv = amount * clv（同 qsys.sector 定义）。

    clv = (2c-h-l)/(h-l)；h==l 时置 0；clip 到 [-1,1]；行情缺失保持 NaN。
    """
    rng = high - low
    clv = (2.0 * close - high - low).div(rng.where(rng != 0))
    clv = clv.replace([np.inf, -np.inf], np.nan).clip(-1.0, 1.0)
    flat = (rng == 0) & close.notna() & high.notna() & low.notna()
    clv = clv.mask(flat, 0.0)
    return amount * clv


def _consecutive_true(df_bool):
    """宽表向量化：每列「截至当日连续 True 的天数」（float DataFrame）。"""
    cum = df_bool.cumsum()
    reset = cum.where(~df_bool).ffill().fillna(0)
    return (cum - reset).astype(float)


def _wide_rsi(cadj, n=14):
    """宽表 Wilder RSI（ewm alpha=1/n）。除零保护：跌幅均值为0时 RSI=100。"""
    delta = cadj.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    avg_loss = loss.ewm(alpha=1.0 / n, adjust=False, min_periods=n).mean()
    rs = avg_gain.div(avg_loss.where(avg_loss > 0))
    rsi = 100.0 - 100.0 / (1.0 + rs)
    # avg_loss==0 且 avg_gain 有效 → 全涨无跌，RSI=100
    rsi = rsi.mask((avg_loss <= 0) & avg_gain.notna() & avg_loss.notna(), 100.0)
    return rsi


# ---------------------------------------------------------------------------
# 缺口信号（宽表向量化，反向 cummin/cummax 判回补）
# ---------------------------------------------------------------------------

def _near_gap(hadj, ladj, c_last_adj, f_last):
    """接近未回补缺口信号。

    入参均为后复权口径：hadj/ladj 为近 ~121 日宽表（多1行做 shift），
    c_last_adj 为当日后复权收盘 Series，f_last 为当日复权因子（用于把
    缺口价换算回与前端图表一致的前复权/现价口径）。

    返回 (mask: bool Series, extras: dict[code -> dict])。
    """
    prev_h = hadj.shift(1)
    prev_l = ladj.shift(1)

    # 缺口日判定（幅度阈值 0.5%）：up 缺口区间 [high_{t-1}, low_t]，down 对称
    up_gap = ladj > prev_h * 1.005
    dn_gap = hadj < prev_l * 0.995

    # 回补判定：未来（不含当日）最低价的反向 cummin / 最高价的反向 cummax
    rev_min_low = ladj.iloc[::-1].cummin().iloc[::-1].shift(-1)
    rev_max_high = hadj.iloc[::-1].cummax().iloc[::-1].shift(-1)
    up_unfilled = up_gap & ~(rev_min_low <= prev_h)    # 未来低点未触及下沿
    dn_unfilled = dn_gap & ~(rev_max_high >= prev_l)   # 未来高点未触及上沿

    n = len(ladj)
    codes = list(ladj.columns)
    pos = np.arange(n).reshape(-1, 1)
    up_pos = np.where(up_unfilled.to_numpy(), pos, -1).max(axis=0)
    dn_pos = np.where(dn_unfilled.to_numpy(), pos, -1).max(axis=0)
    use_up = up_pos >= dn_pos                # 取最近一个未回补缺口（同日不可能两种都出现）
    sel_pos = np.where(use_up, up_pos, dn_pos)
    has_gap = sel_pos >= 0

    rows = np.clip(sel_pos, 0, None).reshape(1, -1)
    take = lambda df: np.take_along_axis(df.to_numpy(dtype=np.float64), rows, axis=0)[0]
    lo = np.where(use_up, take(prev_h), take(hadj))    # 区间下沿
    hi = np.where(use_up, take(ladj), take(prev_l))    # 区间上沿

    c = c_last_adj.to_numpy(dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        inside = (c >= lo) & (c <= hi)
        dist = np.where(
            inside, 0.0,
            np.minimum(np.abs(c - lo), np.abs(c - hi)) / np.where(c > 0, c, np.nan),
        )
    ok = has_gap & np.isfinite(dist) & (dist < 0.03)
    mask = pd.Series(ok, index=codes)

    # 缺口价换算回现价口径（除以当日复权因子，与前端 qfq 图表一致）
    f = f_last.reindex(codes).to_numpy(dtype=np.float64)
    with np.errstate(invalid="ignore", divide="ignore"):
        lo_disp = np.where(f > 0, lo / f, np.nan)
        hi_disp = np.where(f > 0, hi / f, np.nan)
    date_strs = np.array([str(d.date()) for d in ladj.index])
    gap_dates = date_strs[np.clip(sel_pos, 0, None)]

    extras = {}
    for j, code in enumerate(codes):
        if not ok[j]:
            continue
        extras[code] = {
            "gap_kind": "up" if use_up[j] else "down",
            "gap_date": str(gap_dates[j]),
            "gap_low": _jf(lo_disp[j], 3),
            "gap_high": _jf(hi_disp[j], 3),
            "dist_pct": _jf(dist[j] * 100, 2),
        }
    return mask, extras


# ---------------------------------------------------------------------------
# 主计算
# ---------------------------------------------------------------------------

def _stock_rows(panel, mask, c_last, r_last, a_last, extras=None):
    """把布尔信号 Series 转成契约的 stocks 列表（按 amount 降序，≤80条）。

    extras：code -> dict 或 code -> 标量 的映射（信号专属字段）。
    返回 (rows, total_count)。
    """
    mask = mask.fillna(False).astype(bool)
    hit = mask.index[mask]
    total = int(len(hit))
    order = a_last.reindex(hit).sort_values(ascending=False, na_position="last")
    rows = []
    for code in order.index[:_MAX_STOCKS]:
        row = {
            "code": str(code),
            "name": panel.name_of(code),
            "close": _jf(c_last.get(code), 3),
            "ret": _jf(r_last.get(code), 4),
            "amount": _jf(a_last.get(code), 0),
        }
        if extras is not None:
            row["extra"] = extras.get(code)
        rows.append(row)
    return rows, total


def _compute(panel, ts, bbi_trend_filter=False):
    """在 ts 交易日截面上计算全部信号（宽表向量化，只切近 _TAIL 日数据）。"""
    # --- 数据切片（只取尾部窗口，控制内存与耗时） ---
    close = panel.close.loc[:ts].tail(_TAIL)
    open_ = panel.open.loc[:ts].tail(_TAIL)
    high = panel.high.loc[:ts].tail(_TAIL)
    low = panel.low.loc[:ts].tail(_TAIL)
    amount = panel.amount.loc[:ts].tail(_TAIL)
    factor = panel.factor.loc[:ts].tail(_TAIL)
    cadj = panel.close_adj.loc[:ts].tail(_TAIL)
    ret = panel.returns.loc[:ts].tail(_TAIL)
    if len(close) < 3:
        raise ValueError("panel 数据不足，无法扫描")

    codes = list(close.columns)
    c_last = close.iloc[-1]          # 当日原始收盘（展示用）
    a_last = amount.iloc[-1]
    r_last = ret.iloc[-1]            # 当日复权收益
    f_last = factor.iloc[-1]

    signals = {}
    counts = {}

    def _put(key, mask, extras=None):
        name, desc = _SIGNAL_META[key]
        rows, total = _stock_rows(panel, mask, c_last, r_last, a_last, extras)
        signals[key] = {"name": name, "desc": desc, "stocks": rows}
        counts[key] = total

    # --- 1. 放量突破：amount > 2×前20日均额 且 close_adj > 前60日最高(不含当日) ---
    amt_ma20 = amount.rolling(20, min_periods=10).mean().shift(1)   # 不含当日的20日均额
    amt_ratio = amount.div(amt_ma20.where(amt_ma20 > 0))
    hi60 = cadj.rolling(60, min_periods=30).max().shift(1)
    vb_mask = (amt_ratio.iloc[-1] > 2.0) & (cadj.iloc[-1] > hi60.iloc[-1])
    with np.errstate(invalid="ignore", divide="ignore"):
        hi60_disp = hi60.iloc[-1] / f_last.where(f_last > 0)        # 前高换算回现价口径
    vb_extras = {
        c: {"amt_ratio": _jf(amt_ratio.iloc[-1].get(c), 2),
            "prev_high_60": _jf(hi60_disp.get(c), 3)}
        for c in vb_mask.index[vb_mask.fillna(False)]
    }
    _put("vol_breakout", vb_mask, vb_extras)

    # --- 2. 站上BBI：昨close<昨BBI 且 今close>今BBI ---
    bbi = (cadj.rolling(3).mean() + cadj.rolling(6).mean()
           + cadj.rolling(12).mean() + cadj.rolling(24).mean()) / 4.0
    bbi_mask = (cadj.iloc[-2] < bbi.iloc[-2]) & (cadj.iloc[-1] > bbi.iloc[-1])
    with np.errstate(invalid="ignore", divide="ignore"):
        bbi_disp = bbi.iloc[-1] / f_last.where(f_last > 0)
    bbi_extras = {c: {"bbi": _jf(bbi_disp.get(c), 3)}
                  for c in bbi_mask.index[bbi_mask.fillna(False)]}
    _put("bbi_cross_up", bbi_mask, bbi_extras)

    # --- 3. MACD金叉：DIF昨<DEA昨 且 DIF今>DEA今（宽表 ewm） ---
    ema12 = cadj.ewm(span=12, adjust=False).mean()
    ema26 = cadj.ewm(span=26, adjust=False).mean()
    dif = ema12 - ema26
    dea = dif.ewm(span=9, adjust=False).mean()
    macd_mask = (dif.iloc[-2] < dea.iloc[-2]) & (dif.iloc[-1] > dea.iloc[-1])
    # DIF/DEA 换算回现价口径便于展示
    with np.errstate(invalid="ignore", divide="ignore"):
        dif_disp = dif.iloc[-1] / f_last.where(f_last > 0)
        dea_disp = dea.iloc[-1] / f_last.where(f_last > 0)
    macd_extras = {c: {"dif": _jf(dif_disp.get(c), 4), "dea": _jf(dea_disp.get(c), 4)}
                   for c in macd_mask.index[macd_mask.fillna(False)]}
    _put("macd_golden", macd_mask, macd_extras)

    # --- 4. 接近缺口：近120日最近未回补缺口，距区间边缘<3% ---
    hadj = (high * factor).tail(_GAP_TAIL)
    ladj = (low * factor).tail(_GAP_TAIL)
    gap_mask, gap_extras = _near_gap(hadj, ladj, cadj.iloc[-1], f_last)
    _put("near_gap", gap_mask, gap_extras)

    # --- 5. 连续资金流入：mfv连续≥3日>0 且 5日flow_ratio进入截面前10% ---
    mfv = _clv_mfv(close, high, low, amount)
    streak = _consecutive_true(mfv > 0).iloc[-1]
    flow_5d = mfv.rolling(5, min_periods=1).sum().iloc[-1]
    amt_mean20 = amount.rolling(20, min_periods=10).mean().iloc[-1]
    flow_ratio = flow_5d.div(amt_mean20.where(amt_mean20 > 0))
    valid_fr = flow_ratio[np.isfinite(flow_ratio)]
    q90 = valid_fr.quantile(0.9) if len(valid_fr) else np.nan
    if np.isfinite(q90):
        in_mask = (streak >= 3) & (flow_ratio >= q90)
    else:
        in_mask = pd.Series(False, index=close.columns)
    in_extras = {c: {"streak_days": int(streak.get(c, 0)),
                     "flow_ratio": _jf(flow_ratio.get(c), 3)}
                 for c in in_mask.index[in_mask.fillna(False)]}
    _put("inflow_streak", in_mask, in_extras)

    # --- 6. 超跌反弹：昨RSI14<30 且 今日阳线 且 amount>1.5×20日均额 ---
    rsi = _wide_rsi(cadj, 14)
    ob_mask = ((rsi.iloc[-2] < 30.0)
               & (close.iloc[-1] > open_.iloc[-1])
               & (amt_ratio.iloc[-1] > 1.5))
    ob_extras = {c: {"rsi_prev": _jf(rsi.iloc[-2].get(c), 1),
                     "amt_ratio": _jf(amt_ratio.iloc[-1].get(c), 2)}
                 for c in ob_mask.index[ob_mask.fillna(False)]}
    _put("oversold_bounce", ob_mask, ob_extras)

    # --- 7/8. 涨停 / 炸板（近似，按板别阈值） ---
    exact, trig = limit_thresholds(codes)
    lu_mask = r_last.ge(trig) & (c_last == high.iloc[-1])
    # 盘中最高触及涨停：最高价复权涨幅 >= 触发线
    prev_cadj = cadj.iloc[-2]
    high_ret = (high.iloc[-1] * f_last).div(prev_cadj.where(prev_cadj > 0)) - 1.0
    touched = high_ret.ge(trig)
    bl_mask = touched & ~lu_mask.fillna(False)
    lu_extras = {c: {"threshold": _jf(exact.get(c), 2)}
                 for c in lu_mask.index[lu_mask.fillna(False)]}
    bl_extras = {c: {"high_ret": _jf(high_ret.get(c), 4),
                     "threshold": _jf(exact.get(c), 2)}
                 for c in bl_mask.index[bl_mask.fillna(False)]}
    _put("limit_up", lu_mask, lu_extras)
    _put("broken_limit", bl_mask, bl_extras)

    # --- 9/10. 王绍涵形态两信号（§46）：复用 wshf.wide_events 全市场事件矩阵 ---
    # 事件状态机需要全历史（洗盘→穿线跨度可达数月），不受 _TAIL 截窗限制；
    # wide_events 按 panel 起止缓存，本函数多次调用/与因子共享同一次计算。
    ev = qwshf.wide_events(panel)
    bbi_ev = qbbi.wide_events(panel)
    ev_dates = ev["stage"].index
    wo_idx_row = ev["woidx"].loc[ts]
    wo_low_row = ev["wolow"].loc[ts]
    trend_history = bbi_ev["adaptive_long"].loc[:ts]
    trend_row = trend_history.iloc[-1]
    trend_prev = (
        trend_history.iloc[-6]
        if len(trend_history) >= 6
        else pd.Series(np.nan, index=trend_row.index)
    )
    trend_up = trend_row > trend_prev
    above_trend = panel.close_adj.loc[ts] > trend_row

    def _wshf_extras(mask):
        extras = {}
        for c in mask.index[mask.fillna(False).astype(bool)]:
            wi = int(wo_idx_row.get(c, -1))
            wl = wo_low_row.get(c)
            f = f_last.get(c)
            wl_disp = None
            if wl is not None and np.isfinite(wl) and f is not None and np.isfinite(f) and f > 0:
                wl_disp = float(wl) / float(f)  # 后复权低点换算回现价口径
            extras[c] = {
                "washout_date": str(ev_dates[wi].date()) if wi >= 0 else None,
                "washout_low": _jf(wl_disp, 3),
                "target_2x": _jf(wl_disp * 2.0, 3) if wl_disp else None,
                "bbi_trend": _jf(
                    trend_row.get(c) / float(f), 3
                ) if f is not None and np.isfinite(f) and f > 0 else None,
                "bbi_trend_up": bool(trend_up.get(c, False)),
            }
        return extras

    wp_mask = ev["pierce"].loc[ts]
    if bbi_trend_filter:
        wp_mask = wp_mask & above_trend & trend_up
    wt_mask = ev["touch"].loc[ts]
    target_mask = ev["target_hit"].loc[ts]
    _put("wshf_pierce", wp_mask, _wshf_extras(wp_mask))
    _put("wshf_bbi_touch", wt_mask, _wshf_extras(wt_mask))
    _put("wshf_target_hit", target_mask, _wshf_extras(target_mask))

    # --- 11/12/13. BBI主图策略：520启动 / 趋势回踩 / 超买回落 ---
    bbi_value = bbi_ev["bbi"].loc[ts]
    trend_value = bbi_ev["adaptive_long"].loc[ts]
    oscillator = bbi_ev["oscillator"].loc[ts]

    def _bbi_extras(mask):
        extras = {}
        for code in mask.index[mask.fillna(False).astype(bool)]:
            factor_value = f_last.get(code)
            divisor = factor_value if pd.notna(factor_value) and factor_value > 0 else np.nan
            extras[code] = {
                "bbi": _jf(bbi_value.get(code) / divisor, 3),
                "trend": _jf(trend_value.get(code) / divisor, 3),
                "oscillator": _jf(oscillator.get(code), 2),
            }
        return extras

    start_mask = bbi_ev["start_520"].loc[ts]
    touch_mask = bbi_ev["bbi_touch"].loc[ts]
    sell_mask = bbi_ev["sell"].loc[ts]
    _put("bbi_main_520", start_mask, _bbi_extras(start_mask))
    _put("bbi_main_touch", touch_mask, _bbi_extras(touch_mask))
    _put("bbi_main_sell", sell_mask, _bbi_extras(sell_mask))

    return {
        "version": _CACHE_VERSION,
        "as_of": str(ts.date()),
        "filters": {"bbi_trend": bool(bbi_trend_filter)},
        "signals": signals,
        "counts": counts,
    }


# ---------------------------------------------------------------------------
# 契约入口
# ---------------------------------------------------------------------------

def scan(date=None, force=False, bbi_trend_filter=False):
    """全市场信号扫描。date=None 取 panel 最新交易日。

    结果缓存 data/screener/{date}.json；缓存命中直接返回，force=True 重算。
    """
    panel = data.get_panel("stock")
    ts = _resolve_date(panel, date)
    if bbi_trend_filter:
        return _compute(panel, ts, bbi_trend_filter=True)
    as_of = str(ts.date())
    cache_path = CACHE_DIR / f"{as_of}.json"
    if cache_path.exists() and not force:
        try:
            cached = json.loads(cache_path.read_text(encoding="utf-8"))
            if cached.get("version") == _CACHE_VERSION:
                return cached
        except Exception:
            pass  # 缓存损坏 → 重算覆盖

    result = _compute(panel, ts)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass  # 缓存写失败不影响返回
    return result


def scan_realtime():
    """用银河当前快照临时合成今日K线，只扫描王绍涵核心买/卖点。

    不写日线、不写扫描缓存；结果属于盘中预判，收盘前可能随价格变化而消失。
    """
    from qsys import live

    panel = data.get_panel("stock")
    snapshot = live.live_snapshot(panel.codes)
    if not snapshot.get("ok"):
        raise RuntimeError(
            snapshot.get("error") or snapshot.get("reason") or "银河实时快照获取失败"
        )
    rows = snapshot.get("rows") or []
    if not rows:
        raise RuntimeError("银河实时快照返回为空，当前可能不是交易时段")

    frame = pd.DataFrame(rows).drop_duplicates("code", keep="last").set_index("code")
    codes = panel.close.columns
    frame = frame.reindex(codes)
    valid_quote = frame["close"].notna() & frame["close"].gt(0)
    if not bool(valid_quote.any()):
        raise RuntimeError("银河实时快照没有有效价格")

    today = pd.Timestamp(datetime.now().date())
    factor_now = panel.factor.iloc[-1].reindex(codes).fillna(1.0)

    def _with_today(history, field, adjusted=False):
        values = pd.to_numeric(frame[field], errors="coerce")
        if adjusted:
            values = values * factor_now
        values = values.where(valid_quote)
        result = history.copy()
        if len(result) and result.index[-1].normalize() == today:
            result.loc[result.index[-1], valid_quote] = values[valid_quote]
        else:
            result.loc[today] = values
        return result

    close_adj = _with_today(panel.close_adj, "close", adjusted=True)
    low_adj = _with_today(panel.low * panel.factor, "low", adjusted=True)
    high_adj = _with_today(panel.high * panel.factor, "high", adjusted=True)
    volume = _with_today(panel.volume, "volume", adjusted=False)

    detected = qwshf._detect(close_adj, low_adj, high_adj, volume)
    touch = pd.Series(detected["touch"][-1], index=codes) & valid_quote
    target = pd.Series(detected["target_hit"][-1], index=codes) & valid_quote
    washout_low = pd.Series(detected["wolow"][-1], index=codes)

    close_now = pd.to_numeric(frame["close"], errors="coerce")
    amount_now = pd.to_numeric(frame["amount"], errors="coerce")
    prev_row = -2 if panel.close.index[-1].normalize() == today and len(panel.close) > 1 else -1
    prev_close = panel.close.iloc[prev_row].reindex(codes)
    ret_now = close_now.div(prev_close.where(prev_close > 0)) - 1.0

    def _extras(mask):
        extras = {}
        for code in mask.index[mask.fillna(False)]:
            factor_value = factor_now.get(code)
            low_value = washout_low.get(code)
            low_display = (
                float(low_value) / float(factor_value)
                if pd.notna(low_value) and pd.notna(factor_value) and factor_value > 0
                else None
            )
            extras[code] = {
                "washout_low": _jf(low_display, 3),
                "target_2x": _jf(low_display * 2.0, 3) if low_display else None,
                "realtime_price": _jf(close_now.get(code), 3),
            }
        return extras

    signals, counts = {}, {}
    for key, mask in (
        ("wshf_bbi_touch", touch),
        ("wshf_target_hit", target),
    ):
        name, desc = _SIGNAL_META[key]
        stock_rows, total = _stock_rows(
            panel, mask, close_now, ret_now, amount_now, _extras(mask)
        )
        signals[key] = {
            "name": name + " · 盘中",
            "desc": desc + "；当前为盘中预判，需收盘确认",
            "stocks": stock_rows,
        }
        counts[key] = total

    return {
        "version": _CACHE_VERSION,
        "as_of": snapshot.get("as_of") or datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "realtime": True,
        "provisional": True,
        "quote_count": int(valid_quote.sum()),
        "signals": signals,
        "counts": counts,
        "warning": "盘中信号会随价格、最高/最低价和成交量变化，最终以收盘后扫描为准。",
    }


def list_cached_dates():
    """已缓存扫描结果的日期列表（升序）。"""
    if not CACHE_DIR.is_dir():
        return []
    return sorted(p.stem for p in CACHE_DIR.glob("*.json"))
