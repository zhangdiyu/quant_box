# -*- coding: utf-8 -*-
"""
个股择时回测引擎（契约：ARCHITECTURE.md 第23节）。

7种策略，统一交易规则：
- 只做多、满仓进出（全长仓）
- 信号当日收盘确认，次日开盘价成交（T+1）
- 双边成本：每边 (cost_bps + slippage_bps) / 1e4 计入成交价
- equity 与 buyhold 同起点归一（首日=1）

策略：
- macd      DIF金叉DEA买 / 死叉卖
- kdj       低位金叉(K上穿D且J<30)买 / 高位死叉(K下穿D且J>80)卖
- bbi       收盘上穿BBI买 / 下穿卖
- dual_ma   双均线（fast=5, slow=20）
- boll      收盘下穿下轨买 / 上穿上轨卖
- signal_score 综合信号分（§22引擎，buy_th=3, sell_th=-3）
- factor    因子择时：该股因子值近250日rolling分位 >=buy_pct买 / <=sell_pct卖
            （panel 可能正在重建：读失败等60秒重试一次）
"""

import time as _time

import numpy as np
import pandas as pd

from qsys import data
from qsys import indicators as ind
from qsys import signals as qsignals

__all__ = ["run_timing_backtest", "list_strategies"]

FACTOR_RANK_WINDOW = 250  # 因子择时 rolling 分位窗口


def _cross_up(a, b):
    return (a > b) & (a.shift(1) <= b.shift(1))


def _cross_dn(a, b):
    return (a < b) & (a.shift(1) >= b.shift(1))


def _to_signal(buy, sell):
    """两个bool序列 -> {+1, -1, 0} 信号序列（同日同触发时买优先，几乎不会发生）。"""
    sig = pd.Series(0.0, index=buy.index)
    sig[sell.fillna(False)] = -1.0
    sig[buy.fillna(False)] = 1.0
    return sig


# ---------------------------------------------------------------------------
# 各策略信号函数：f(df, params, code) -> pd.Series in {+1,-1,0}
# ---------------------------------------------------------------------------

def _sig_macd(df, params, code):
    m = ind.macd(df)
    return _to_signal(_cross_up(m["DIF"], m["DEA"]), _cross_dn(m["DIF"], m["DEA"]))


def _sig_kdj(df, params, code):
    k = ind.kdj(df)
    return _to_signal(
        _cross_up(k["K"], k["D"]) & (k["J"] < 30),
        _cross_dn(k["K"], k["D"]) & (k["J"] > 80),
    )


def _sig_bbi(df, params, code):
    b = ind.bbi(df)
    return _to_signal(_cross_up(df["close"], b), _cross_dn(df["close"], b))


def _sig_bbi_main(df, params, code):
    from qsys import bbi_main
    return bbi_main.signal_series(df)


def _sig_dual_ma(df, params, code):
    fast = max(1, int(params.get("fast", 5)))
    slow = max(2, int(params.get("slow", 20)))
    if fast >= slow:
        raise ValueError(f"dual_ma 要求 fast({fast}) < slow({slow})")
    close = df["close"]
    ma_f = close.rolling(fast, min_periods=fast).mean()
    ma_s = close.rolling(slow, min_periods=slow).mean()
    return _to_signal(_cross_up(ma_f, ma_s), _cross_dn(ma_f, ma_s))


def _sig_boll(df, params, code):
    b = ind.boll(df)
    close = df["close"]
    return _to_signal(_cross_dn(close, b["LOWER"]), _cross_up(close, b["UPPER"]))


def _sig_signal_score(df, params, code):
    buy_th = float(params.get("buy_th", 3))
    sell_th = float(params.get("sell_th", -3))
    score = qsignals.compute_score_series(df)
    return _to_signal(score >= buy_th, score <= sell_th)


def _load_factor_column(factor_name, code):
    """取该股因子列。panel 可能正在重建（~9000只），读失败等60秒重试一次。"""
    from qsys import factor as qfactor

    qfactor.load_all_factors()

    def _once():
        panel = data.get_panel("stock")
        fdf = qfactor.compute_factor(factor_name, panel)
        if code not in fdf.columns:
            raise ValueError(f"因子 {factor_name} 中无标的 {code} 的数据")
        return fdf[code]

    try:
        return _once()
    except (ValueError, KeyError):
        raise  # 因子/标的本身不存在，重试无意义
    except Exception:
        _time.sleep(60)
        try:
            data.get_panel("stock", refresh=True)
        except Exception:
            pass
        return _once()


def _sig_factor(df, params, code):
    factor_name = str(params.get("factor_name") or "mom_20")
    buy_pct = float(params.get("buy_pct", 0.8))
    sell_pct = float(params.get("sell_pct", 0.2))
    col = _load_factor_column(factor_name, code)
    # 该股因子值相对自身近250日的 rolling 分位
    pct = col.rolling(FACTOR_RANK_WINDOW, min_periods=FACTOR_RANK_WINDOW).rank(pct=True)
    pct = pct.reindex(df.index)
    return _to_signal(pct >= buy_pct, pct <= sell_pct)


_STRATEGIES = {
    "macd": {
        "name": "MACD金叉死叉", "func": _sig_macd,
        "desc": "DIF上穿DEA买入，下穿卖出", "params_schema": [],
    },
    "kdj": {
        "name": "KDJ低位金叉", "func": _sig_kdj,
        "desc": "K上穿D且J<30买入；K下穿D且J>80卖出", "params_schema": [],
    },
    "bbi": {
        "name": "BBI多空线", "func": _sig_bbi,
        "desc": "收盘上穿BBI买入，下穿卖出", "params_schema": [],
    },
    "bbi_main": {
        "name": "BBI主图策略", "func": _sig_bbi_main,
        "desc": "520启动或趋势回踩BBI买入；超买指标下穿70卖出",
        "params_schema": [],
    },
    "dual_ma": {
        "name": "双均线", "func": _sig_dual_ma,
        "desc": "快线上穿慢线买入，下穿卖出",
        "params_schema": [
            {"key": "fast", "label": "快线周期", "default": 5},
            {"key": "slow", "label": "慢线周期", "default": 20},
        ],
    },
    "boll": {
        "name": "布林反转", "func": _sig_boll,
        "desc": "收盘下穿下轨买入，上穿上轨卖出", "params_schema": [],
    },
    "signal_score": {
        "name": "综合信号分", "func": _sig_signal_score,
        "desc": "个股信号引擎逐日score，达到买入阈值买入、卖出阈值卖出",
        "params_schema": [
            {"key": "buy_th", "label": "买入阈值", "default": 3},
            {"key": "sell_th", "label": "卖出阈值", "default": -3},
        ],
    },
    "factor": {
        "name": "因子择时", "func": _sig_factor,
        "desc": "该股因子值相对自身近250日rolling分位，高分位买入、低分位卖出",
        "params_schema": [
            {"key": "factor_name", "label": "因子名", "default": "mom_20"},
            {"key": "buy_pct", "label": "买入分位", "default": 0.8},
            {"key": "sell_pct", "label": "卖出分位", "default": 0.2},
        ],
    },
}


# v4（§31）：事件驱动策略 key，run_timing_backtest 转调 qsys.event_bt
_EVENT_KEYS = ("event_trailing", "event_atr_stop")


def list_strategies():
    """策略清单（前端动态渲染参数表单用）。"""
    out = [
        {"key": k, "name": v["name"], "desc": v["desc"], "params_schema": v["params_schema"]}
        for k, v in _STRATEGIES.items()
    ]
    try:
        from qsys import event_bt
        out.extend(event_bt.list_event_strategies())
    except Exception:
        pass  # event_bt 异常不影响原有策略清单
    return out


# ---------------------------------------------------------------------------
# 回测主函数
# ---------------------------------------------------------------------------

def _max_drawdown(equity):
    peak = np.maximum.accumulate(equity)
    dd = 1.0 - equity / np.where(peak > 0, peak, 1.0)
    return float(np.nanmax(dd)) if len(dd) else None


def _ann_ret(total, n_days):
    if n_days <= 0 or total <= 0:
        return None
    return float(total ** (252.0 / n_days) - 1.0)


def run_timing_backtest(code, strategy="macd", params=None, start=None, end=None,
                        cost_bps=15.0, slippage_bps=10.0):
    """单标的择时回测（契约第23节）。参数非法/数据不足时 raise ValueError。"""
    strategy = str(strategy or "macd").strip().lower()
    if strategy in _EVENT_KEYS:  # v4（§31）：事件驱动策略转调 event_bt，返回结构一致
        from qsys import event_bt
        return event_bt.run_event_backtest(
            code, strategy, params=params, start=start, end=end,
            cost_bps=cost_bps, slippage_bps=slippage_bps)
    if strategy not in _STRATEGIES:
        raise ValueError(f"未知策略 {strategy}，可选: {sorted(list(_STRATEGIES) + list(_EVENT_KEYS))}")
    sdef = _STRATEGIES[strategy]
    # 合并默认参数
    merged = {p["key"]: p["default"] for p in sdef["params_schema"]}
    merged.update({k: v for k, v in (params or {}).items() if v is not None and v != ""})

    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df.dropna(subset=["open", "close"])
    if len(df) < 30:
        raise ValueError(f"标的 {code} 有效K线不足30根")

    # 信号在全历史上计算（保证指标 warm-up），再截取回测窗口
    sig_full = sdef["func"](df, merged, code)

    idx = df.index
    mask = pd.Series(True, index=idx)
    if start:
        mask &= idx >= pd.to_datetime(str(start))
    if end:
        mask &= idx <= pd.to_datetime(str(end))
    w = df[mask.to_numpy()]
    if len(w) < 5:
        raise ValueError("回测区间内有效交易日不足5天")
    sig = sig_full.reindex(w.index).fillna(0.0).to_numpy(dtype=float)

    dates = w.index
    open_px = w["open"].to_numpy(dtype=float)
    close_px = w["close"].to_numpy(dtype=float)
    n = len(w)
    side_cost = (float(cost_bps) + float(slippage_bps)) / 1e4  # 每边成本+滑点

    daily_ret = np.zeros(n)
    pos_flag = np.zeros(n)
    trades = []
    pos = 0
    pending = 0          # 前一日收盘确认、今日开盘执行的信号
    entry_fill = None    # 含买入成本的成交价
    entry_i = None

    for i in range(n):
        # 1) 开盘执行昨日信号
        if pending == 1 and pos == 0 and np.isfinite(open_px[i]) and open_px[i] > 0:
            entry_fill = open_px[i] * (1.0 + side_cost)
            entry_i = i
            pos = 1
            daily_ret[i] = close_px[i] / entry_fill - 1.0
            trades.append({
                "entry_date": str(dates[i].date()),
                "entry_price": round(float(open_px[i]), 4),
                "exit_date": None, "exit_price": None,
                "ret": None, "hold_days": None,
            })
        elif pending == -1 and pos == 1 and np.isfinite(open_px[i]) and open_px[i] > 0:
            exit_fill = open_px[i] * (1.0 - side_cost)
            daily_ret[i] = exit_fill / close_px[i - 1] - 1.0
            t = trades[-1]
            t["exit_date"] = str(dates[i].date())
            t["exit_price"] = round(float(open_px[i]), 4)
            t["ret"] = round(float(exit_fill / entry_fill - 1.0), 6)
            t["hold_days"] = int(i - entry_i)
            pos = 0
            entry_fill = None
            entry_i = None
        elif pos == 1:
            daily_ret[i] = close_px[i] / close_px[i - 1] - 1.0

        pos_flag[i] = pos
        # 2) 收盘确认今日信号，次日开盘执行
        pending = 0
        if sig[i] > 0 and pos == 0:
            pending = 1
        elif sig[i] < 0 and pos == 1:
            pending = -1

    # 未平仓：按最新收盘估浮盈（不计卖出成本），exit 置 null
    if pos == 1 and trades:
        t = trades[-1]
        t["ret"] = round(float(close_px[-1] / entry_fill - 1.0), 6)
        t["hold_days"] = int(n - 1 - entry_i)

    equity = np.cumprod(1.0 + daily_ret)
    base = close_px[0] if np.isfinite(close_px[0]) and close_px[0] > 0 else 1.0
    buyhold = close_px / base

    # ---- 统计 ----
    closed = [t for t in trades if t["exit_date"] is not None]
    rets = np.array([t["ret"] for t in closed], dtype=float) if closed else np.array([])
    gains = float(rets[rets > 0].sum()) if len(rets) else 0.0
    losses = float(-rets[rets < 0].sum()) if len(rets) else 0.0
    std = float(np.std(daily_ret, ddof=1)) if n > 2 else 0.0
    hold_list = [t["hold_days"] for t in trades if t["hold_days"] is not None]

    stats = {
        "ann_ret": _ann_ret(float(equity[-1]), n),
        "sharpe": round(float(np.mean(daily_ret) / std * np.sqrt(252.0)), 4) if std > 0 else None,
        "max_dd": _max_drawdown(equity),
        "win_rate": round(float((rets > 0).mean()), 4) if len(rets) else None,
        "profit_factor": round(gains / losses, 4) if losses > 0 else None,
        "n_trades": len(trades),
        "avg_hold_days": round(float(np.mean(hold_list)), 2) if hold_list else None,
        "exposure": round(float(pos_flag.mean()), 4),
        "bh_ann_ret": _ann_ret(float(buyhold[-1]), n),
    }
    if stats["ann_ret"] is not None:
        stats["ann_ret"] = round(stats["ann_ret"], 6)
    if stats["bh_ann_ret"] is not None:
        stats["bh_ann_ret"] = round(stats["bh_ann_ret"], 6)
    if stats["max_dd"] is not None:
        stats["max_dd"] = round(stats["max_dd"], 6)

    return {
        "code": code,
        "name": qsignals._name_of(code),
        "strategy": strategy,
        "strategy_name": sdef["name"],
        "params": merged,
        "dates": [str(d.date()) for d in dates],
        "equity": [round(float(v), 6) for v in equity],
        "buyhold": [round(float(v), 6) if np.isfinite(v) else None for v in buyhold],
        "trades": trades,
        "stats": stats,
        "position": "holding" if pos == 1 else "empty",
    }
