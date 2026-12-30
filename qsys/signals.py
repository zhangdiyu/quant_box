# -*- coding: utf-8 -*-
"""
个股确定性买卖信号引擎（契约：ARCHITECTURE.md 第22节）。

固定阈值的规则集，同数据必同输出：
- macd_cross   MACD金叉+2 / 死叉-2
- kdj_cross    KDJ低位金叉(K上穿D且J<30)+1.5 / 高位死叉(K下穿D且J>80)-1.5
- bbi_cross    收盘上穿BBI+1.5 / 下穿-1.5
- breakout     放量(>1.5×20日均额)突破60日最高收盘+2 / 跌破20日最低收盘-2
- near_support 现价距强支撑(strength>=3)2%内+1
- near_resistance 现价距强压力(strength>=3)2%内-1
- rsi_extreme  RSI14<30 +1 / >80 -1
- flow_5d      5日资金流(mfv=amount*clv)为正+0.5 / 为负-0.5
- wshf_stage   王绍涵形态（§45/46）：今日处于③首踩BBI或③后2日内+2.5；
               今日=一阳穿多线pierce日+1.5；今日触发形态失效-2.0

历史信号回放：全部规则向量化算成带符号贡献序列再求和（禁止逐日循环调指标；
wshf_stage 由 qsys.wshf 的单遍状态机产出事件旗标，属§46允许的时间轴单层循环）。
近似说明：indicators.support_resistance 只给"最新一天"的支撑/压力位，
因此 near_support / near_resistance 两条规则只对最新交易日生效，
历史回放的 score 序列只由其余7条可回放规则构成（history_markers 采用该近似）。
"""

import time

import numpy as np
import pandas as pd

from qsys import data
from qsys import indicators as ind
from qsys import wshf

__all__ = ["stock_signal_report", "compute_score_series", "compute_rule_contributions"]

DISCLAIMER = "规则化技术信号仅供研究参考，不构成投资建议"

# 规则元数据：key -> (名称, 多头权重, 空头权重, 规则说明)
RULE_DEFS = [
    ("macd_cross", "MACD金叉/死叉", 2.0, 2.0, "DIF上穿DEA金叉+2；下穿死叉-2"),
    ("kdj_cross", "KDJ低位金叉/高位死叉", 1.5, 1.5, "K上穿D且J<30为低位金叉+1.5；K下穿D且J>80为高位死叉-1.5"),
    ("bbi_cross", "收盘上穿/下穿BBI", 1.5, 1.5, "收盘价上穿BBI+1.5；下穿-1.5"),
    ("breakout", "放量突破/破位", 2.0, 2.0, "放量(>1.5×20日均额)突破60日最高收盘+2；跌破20日最低收盘-2"),
    ("near_support", "临近强支撑", 1.0, 0.0, "现价距强支撑位(strength>=3)2%以内+1（仅最新日生效）"),
    ("near_resistance", "临近强压力", 0.0, 1.0, "现价距强压力位(strength>=3)2%以内-1（仅最新日生效）"),
    ("rsi_extreme", "RSI超卖/超买", 1.0, 1.0, "RSI14<30超卖+1；RSI14>80超买-1"),
    ("flow_5d", "5日资金流向", 0.5, 0.5, "5日资金流(mfv=amount*clv)累计为正+0.5；为负-0.5"),
    ("wshf_stage", "王绍涵形态阶段", 2.5, 2.0,
     "首踩BBI(阶段③主升浪临界)或其后2日内+2.5；一阳穿多线当日+1.5；形态失效当日-2.0"),
]

# 参与历史回放（可向量化）的7条规则 key
_VECTOR_RULES = ("macd_cross", "kdj_cross", "bbi_cross", "breakout",
                 "rsi_extreme", "flow_5d", "wshf_stage")


# ---------------------------------------------------------------------------
# 向量化基元
# ---------------------------------------------------------------------------

def _cross_up(a, b):
    """a 上穿 b（当日 a>b 且前一日 a<=b）。NaN 比较自动为 False。"""
    return (a > b) & (a.shift(1) <= b.shift(1))


def _cross_dn(a, b):
    return (a < b) & (a.shift(1) >= b.shift(1))


def _mfv(df):
    """单标的资金流代理 mfv = amount * clv，clv=(2c-h-l)/(h-l)，h==l 时 clv=0。"""
    high, low, close = df["high"], df["low"], df["close"]
    rng = high - low
    clv = (2.0 * close - high - low).div(rng.where(rng != 0))
    clv = clv.replace([np.inf, -np.inf], np.nan).clip(-1.0, 1.0)
    flat = (rng == 0) & close.notna() & high.notna() & low.notna()
    clv = clv.mask(flat, 0.0)
    return df["amount"] * clv


def compute_rule_contributions(df, *, strict=False):
    """7条可回放规则的带符号贡献宽表 DataFrame(index=df.index, columns=rule key)。

    每列值 = 当日该规则触发的带符号权重（未触发为0）。全程 pandas 向量化
    （wshf_stage 用 qsys.wshf 单遍状态机的事件旗标，见模块docstring）。
    """
    close, amount = df["close"], df["amount"]

    m = ind.macd(df)
    macd_c = _cross_up(m["DIF"], m["DEA"]).astype(float) * 2.0 \
        - _cross_dn(m["DIF"], m["DEA"]).astype(float) * 2.0

    k = ind.kdj(df)
    kdj_c = (_cross_up(k["K"], k["D"]) & (k["J"] < 30)).astype(float) * 1.5 \
        - (_cross_dn(k["K"], k["D"]) & (k["J"] > 80)).astype(float) * 1.5

    b = ind.bbi(df)
    bbi_c = _cross_up(close, b).astype(float) * 1.5 - _cross_dn(close, b).astype(float) * 1.5

    # 放量突破：当日成交额 > 1.5×前20日均额，且收盘突破前60日最高收盘
    vol_surge = amount > 1.5 * amount.rolling(20, min_periods=20).mean().shift(1)
    brk_up = close > close.rolling(60, min_periods=60).max().shift(1)
    brk_dn = close < close.rolling(20, min_periods=20).min().shift(1)
    brk_c = (vol_surge & brk_up).astype(float) * 2.0 - brk_dn.astype(float) * 2.0

    r14 = ind.rsi(df, periods=(14,))["RSI14"]
    rsi_c = (r14 < 30).astype(float) * 1.0 - (r14 > 80).astype(float) * 1.0

    flow5 = _mfv(df).rolling(5, min_periods=5).sum()
    flow_c = (flow5 > 0).astype(float) * 0.5 - (flow5 < 0).astype(float) * 0.5

    # 王绍涵形态阶段（§45/46）：③或③后2日+2.5、pierce日+1.5、失效日-2.0
    try:
        ef = wshf.event_flags(df)
        wshf_c = (ef["touch_recent"].astype(float) * 2.5
                  + ef["pierce"].astype(float) * 1.5
                  - ef["invalid"].astype(float) * 2.0)
    except Exception:  # 缺列/数据异常时该规则整体降级为0，不影响其余规则
        if strict:
            raise ValueError("形态规则计算失败，无法可靠归因")
        wshf_c = pd.Series(0.0, index=df.index)

    return pd.DataFrame(
        {
            "macd_cross": macd_c, "kdj_cross": kdj_c, "bbi_cross": bbi_c,
            "breakout": brk_c, "rsi_extreme": rsi_c, "flow_5d": flow_c,
            "wshf_stage": wshf_c,
        },
        index=df.index,
    )


def compute_score_series(df):
    """逐日综合信号分序列（7条可回放规则贡献之和）。供 timing.signal_score 策略复用。"""
    return compute_rule_contributions(df).sum(axis=1)


# ---------------------------------------------------------------------------
# 名称缓存（不依赖 panel）
# ---------------------------------------------------------------------------

_names_cache = {"ts": 0.0, "map": {}}


def _name_of(code):
    now = time.time()
    if now - _names_cache["ts"] > 600 or not _names_cache["map"]:
        try:
            df = data.list_codes("all")
            _names_cache["map"] = dict(zip(df["code"], df["name"]))
            _names_cache["ts"] = now
        except Exception:
            pass
    return _names_cache["map"].get(code, "") or ""


# ---------------------------------------------------------------------------
# 信号报告
# ---------------------------------------------------------------------------

def _verdict(score):
    if score >= 3:
        return "强买入信号"
    if score >= 1.5:
        return "偏多"
    if score <= -3:
        return "强卖出信号"
    if score <= -1.5:
        return "偏空"
    return "中性观望"


def _rnd(v, d=4):
    if v is None:
        return None
    v = float(v)
    return round(v, d) if np.isfinite(v) else None


def stock_signal_report(code, lookback=250):
    """个股确定性信号报告（契约第22节）。数据不足/标的缺失时 raise ValueError。"""
    lookback = max(20, int(lookback))
    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df.dropna(subset=["close"])
    if len(df) < 30:
        raise ValueError(f"标的 {code} K线不足30根，无法计算信号")

    last_close = float(df["close"].iloc[-1])
    as_of = str(df.index[-1].date())

    # ---- 7条可回放规则：全历史算好再截窗口（历史回放禁止逐日循环调指标） ----
    contrib = compute_rule_contributions(df)
    win = contrib.iloc[-lookback:]
    score6 = win.sum(axis=1)

    # ---- 支撑/压力（只有最新一天的位；near_* 两条规则仅对最新日生效，见模块docstring） ----
    sr = ind.support_resistance(df, lookback=lookback)
    supports = sr.get("supports") or []
    resistances = sr.get("resistances") or []

    def _near(levels, strength_min=3, tol=0.02):
        for lv in levels:
            p = lv.get("price")
            if p and lv.get("strength", 0) >= strength_min and abs(p - last_close) / last_close <= tol:
                return lv
        return None

    near_sup = _near(supports)
    near_res = _near(resistances)

    latest = {k: float(win[k].iloc[-1]) for k in _VECTOR_RULES}
    latest["near_support"] = 1.0 if near_sup else 0.0
    latest["near_resistance"] = -1.0 if near_res else 0.0

    score = float(sum(latest.values()))

    # ---- 当日规则明细 ----
    rules = []
    for key, name, w_buy, w_sell, desc in RULE_DEFS:
        c = latest.get(key, 0.0)
        triggered = c != 0.0
        direction = "buy" if c > 0 else ("sell" if c < 0 else "neutral")
        extra = ""
        if key == "near_support" and near_sup:
            extra = f"（支撑 {near_sup['price']}）"
        elif key == "near_resistance" and near_res:
            extra = f"（压力 {near_res['price']}）"
        rules.append({
            "key": key, "name": name, "direction": direction,
            "weight": _rnd(c, 2) if triggered else 0.0,
            "triggered": bool(triggered), "desc": desc + extra,
        })

    # ---- 建议价位：entry=最新收盘；stop/target 基于最近支撑压力与 ATR14 ----
    atr14 = ind.atr(df, 14).iloc[-1]
    atr14 = float(atr14) if np.isfinite(atr14) else None
    entry = last_close

    nearest_sup = max((s["price"] for s in supports if s.get("price")), default=None)
    nearest_res = min((r["price"] for r in resistances if r.get("price")), default=None)

    stop = None
    cands = []
    if nearest_sup is not None:
        cands.append(nearest_sup * 0.99)
    if atr14 is not None:
        cands.append(entry - 2.0 * atr14)
    if cands:
        stop = max(cands)

    target = nearest_res
    if target is None and atr14 is not None:
        target = entry + 3.0 * atr14

    rr = None
    if stop is not None and target is not None and (entry - stop) > 0:
        rr = (target - entry) / (entry - stop)

    # ---- 历史信号标记：|score6| >= 3（仅7条可回放规则，near_* 不参与，见docstring近似说明） ----
    markers = []
    hit = score6[score6.abs() >= 3]
    closes = df["close"].iloc[-lookback:]
    for dt, sc in hit.items():
        px = closes.get(dt)
        if px is None or not np.isfinite(px):
            continue
        markers.append({
            "date": str(dt.date()), "side": "buy" if sc > 0 else "sell",
            "score": _rnd(sc, 2), "price": _rnd(px, 4),
        })

    return {
        "code": code,
        "name": _name_of(code),
        "as_of": as_of,
        "score": _rnd(score, 2),
        "verdict": _verdict(score),
        "rules": rules,
        "advice": {
            "entry": _rnd(entry, 4), "stop": _rnd(stop, 4),
            "target": _rnd(target, 4), "rr_ratio": _rnd(rr, 2),
        },
        "history_markers": markers,
        "disclaimer": DISCLAIMER,
    }
