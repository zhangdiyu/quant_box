# -*- coding: utf-8 -*-
"""
单标的轻量事件驱动回测框架（契约：ARCHITECTURE.md 第31节）。

模型：
- Strategy.on_bar(ctx, bar) 在每个交易日 t 收盘后被调用，bar 为当日行情；
  ctx.history(n) 只返回截至 t 日（含）的近 n 行K线切片，严禁未来数据。
- ctx.buy()/ctx.sell() 下的单在 t+1 日开盘成交：
  停牌（开盘价缺失/非正）与开盘触及涨跌停（阈值按板别，安全系数0.98，规则同§23/组合回测）
  时不成交——买单当日作废（等策略重新发信号），卖单保留次日继续尝试。
- 止损/移动止损/止盈在持仓期每日盘中检查，触发按触发价成交；
  跳空劣于触发价（开盘已低于止损价）则按开盘价成交（保守）。
  同日先查止损后查止盈（保守假设先走坏路径）。
- 双边成本：每边 (cost_bps + slippage_bps)/1e4 计入成交价；equity/buyhold 首日归一。

返回结构与 qsys.timing.run_timing_backtest（§23）完全一致，前端零改动。

内置策略：
- event_trailing 突破跟踪止损：突破 lookback 日最高收盘买入，移动止损 trail_pct
- event_atr_stop ATR止损动量：站上MA(ma)且创20日新高买入，
  止损=入场-stop_mult×ATR(atr_n)，止盈=入场+profit_mult×ATR(atr_n)
"""

import numpy as np
import pandas as pd

from qsys import data
from qsys import indicators as ind
from qsys import signals as qsignals

__all__ = ["Strategy", "Context", "run_event_backtest", "list_event_strategies"]

# 涨跌停判定安全系数：开盘价距理论涨跌停价 98% 以内即视为触板（与 qsys.portfolio 一致）
LIMIT_SAFETY = 0.98


def _limit_threshold(code):
    """按代码前缀返回涨跌停阈值：60/00主板0.10、30/68创业科创0.20、8/4北交0.30。

    其余前缀（001/002/003等深主板）按主板 0.10 处理。（拷贝自 qsys.portfolio，规则同§23。）
    """
    c = str(code)
    if c.startswith("30") or c.startswith("68"):
        return 0.20
    if c.startswith("8") or c.startswith("4"):
        return 0.30
    return 0.10


def _max_drawdown(equity):
    peak = np.maximum.accumulate(equity)
    dd = 1.0 - equity / np.where(peak > 0, peak, 1.0)
    return float(np.nanmax(dd)) if len(dd) else None


def _ann_ret(total, n_days):
    if n_days <= 0 or total <= 0:
        return None
    return float(total ** (252.0 / n_days) - 1.0)


# ---------------------------------------------------------------------------
# 框架核心：Bar / Context / Strategy
# ---------------------------------------------------------------------------

class Bar:
    """单日行情（on_bar 的第二个参数）。"""

    __slots__ = ("date", "open", "high", "low", "close", "volume", "amount")

    def __init__(self, date, open_, high, low, close, volume, amount):
        self.date = date
        self.open = open_
        self.high = high
        self.low = low
        self.close = close
        self.volume = volume
        self.amount = amount


class Context:
    """策略与引擎的交互句柄。

    只读状态：position(0或1)、entry_price(入场成交开盘价,未含成本)、days_held(入场日=0)。
    指令：buy()/sell()（次日开盘成交）、set_stop(price)、set_trailing_stop(pct)、
    set_take_profit(price)。history(n) 返回截至当日的近 n 行K线（严禁未来数据）。
    """

    def __init__(self, df):
        self._df = df
        self._gi = -1              # 当前bar在全历史df中的下标（引擎推进）
        self.position = 0
        self.entry_price = None
        self.days_held = 0
        self._pending = 0          # +1 待买 / -1 待卖 / 0 无
        self._stop = None          # 固定止损价
        self._take_profit = None   # 止盈价
        self._trail_pct = None     # 移动止损比例
        self._trail_peak = np.nan  # 入场以来最高价基准（入场价与其后收盘的最大值）

    # ---- 指令 ----
    def buy(self):
        """空仓时下买单，次日开盘成交。"""
        if self.position == 0:
            self._pending = 1

    def sell(self):
        """持仓时下卖单，次日开盘成交。"""
        if self.position == 1:
            self._pending = -1

    def set_stop(self, price):
        """固定止损价（盘中最低价触及即离场）。传 None/非法值清除。"""
        try:
            p = float(price)
        except (TypeError, ValueError):
            p = np.nan
        self._stop = p if np.isfinite(p) and p > 0 else None

    def set_trailing_stop(self, pct):
        """移动止损：入场以来最高价回撤 pct 触发。pct∈(0,1)，非法值清除。"""
        try:
            p = float(pct)
        except (TypeError, ValueError):
            p = np.nan
        self._trail_pct = p if np.isfinite(p) and 0.0 < p < 1.0 else None

    def set_take_profit(self, price):
        """止盈价（盘中最高价触及即离场）。传 None/非法值清除。"""
        try:
            p = float(price)
        except (TypeError, ValueError):
            p = np.nan
        self._take_profit = p if np.isfinite(p) and p > 0 else None

    # ---- 数据 ----
    def history(self, n):
        """截至当日（含）的近 n 行K线 DataFrame 切片。只含 ≤t 的数据，无未来。"""
        n = max(1, int(n))
        lo = max(0, self._gi - n + 1)
        return self._df.iloc[lo:self._gi + 1]

    # ---- 引擎内部 ----
    def _effective_stop(self):
        """固定止损与移动止损的较高者（更靠近现价者优先触发）。"""
        s = self._stop
        if self._trail_pct is not None and np.isfinite(self._trail_peak):
            t = self._trail_peak * (1.0 - self._trail_pct)
            s = t if s is None else max(s, t)
        return s

    def _reset_position(self):
        self.position = 0
        self.entry_price = None
        self.days_held = 0
        self._pending = 0
        self._stop = None
        self._take_profit = None
        self._trail_pct = None
        self._trail_peak = np.nan


class Strategy:
    """策略基类。子类定义 key/name/desc/params_schema 并实现 on_bar。"""

    key = ""
    name = ""
    desc = ""
    params_schema = []  # [{key,label,default}]
    params = {}

    def __init__(self, params=None):
        merged = {p["key"]: p["default"] for p in self.params_schema}
        merged.update({k: v for k, v in (params or {}).items()
                       if v is not None and v != ""})
        self.params = merged

    def on_bar(self, ctx, bar):
        """t日收盘后调用。只能使用 bar 与 ctx.history(n)（≤t 的数据）。"""
        raise NotImplementedError


# ---------------------------------------------------------------------------
# 内置策略
# ---------------------------------------------------------------------------

class EventTrailing(Strategy):
    key = "event_trailing"
    name = "突破跟踪止损"
    desc = "收盘突破近lookback日最高收盘价买入，入场后按最高价回撤trail_pct移动止损离场"
    params_schema = [
        {"key": "lookback", "label": "突破窗口(日)", "default": 60},
        {"key": "trail_pct", "label": "移动止损比例", "default": 0.08},
    ]

    def on_bar(self, ctx, bar):
        lookback = max(2, int(self.params.get("lookback", 60)))
        if ctx.position == 0:
            hist = ctx.history(lookback + 1)
            if len(hist) < lookback + 1:
                return
            prior_max = float(hist["close"].iloc[:-1].max())
            if np.isfinite(prior_max) and bar.close > prior_max:
                ctx.buy()
        else:
            # 持仓期维持移动止损（入场日收盘即生效，次日盘中开始检查）
            ctx.set_trailing_stop(float(self.params.get("trail_pct", 0.08)))


class EventAtrStop(Strategy):
    key = "event_atr_stop"
    name = "ATR止损动量"
    desc = "收盘站上MA且创20日收盘新高买入；止损=入场-stop_mult×ATR，止盈=入场+profit_mult×ATR"
    params_schema = [
        {"key": "ma", "label": "均线周期", "default": 20},
        {"key": "atr_n", "label": "ATR周期", "default": 14},
        {"key": "stop_mult", "label": "止损ATR倍数", "default": 2},
        {"key": "profit_mult", "label": "止盈ATR倍数", "default": 4},
    ]

    BREAK_N = 20  # 契约固定：创20日新高

    def on_bar(self, ctx, bar):
        ma_n = max(2, int(self.params.get("ma", 20)))
        atr_n = max(2, int(self.params.get("atr_n", 14)))
        if ctx.position == 0:
            need = max(ma_n, self.BREAK_N + 1)
            hist = ctx.history(need)
            if len(hist) < need:
                return
            close = hist["close"]
            ma = float(close.iloc[-ma_n:].mean())
            prior_max = float(close.iloc[-(self.BREAK_N + 1):-1].max())
            if np.isfinite(ma) and np.isfinite(prior_max) \
                    and bar.close > ma and bar.close > prior_max:
                ctx.buy()
        elif ctx.days_held == 0 and ctx.entry_price is not None:
            # 入场当日收盘：按入场时点的ATR定死止损/止盈价
            hist = ctx.history(atr_n + 2)
            a = ind.atr(hist, atr_n)
            a = float(a.iloc[-1]) if len(a) else np.nan
            if np.isfinite(a) and a > 0:
                ctx.set_stop(ctx.entry_price - float(self.params.get("stop_mult", 2)) * a)
                ctx.set_take_profit(ctx.entry_price + float(self.params.get("profit_mult", 4)) * a)


_EVENT_STRATEGIES = {
    EventTrailing.key: EventTrailing,
    EventAtrStop.key: EventAtrStop,
}


def list_event_strategies():
    """事件驱动策略清单，结构同 timing.list_strategies() 元素。"""
    return [
        {"key": cls.key, "name": cls.name, "desc": cls.desc,
         "params_schema": cls.params_schema}
        for cls in _EVENT_STRATEGIES.values()
    ]


# ---------------------------------------------------------------------------
# 回测主函数
# ---------------------------------------------------------------------------

def run_event_backtest(code, strategy_key, params=None, start=None, end=None,
                       cost_bps=15.0, slippage_bps=10.0):
    """单标的事件驱动回测。返回结构与§23 timing 完全一致。非法参数 raise ValueError。"""
    key = str(strategy_key or "").strip().lower()
    if key not in _EVENT_STRATEGIES:
        raise ValueError(f"未知事件策略 {key}，可选: {sorted(_EVENT_STRATEGIES)}")
    strat = _EVENT_STRATEGIES[key](params)

    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df.dropna(subset=["open", "close"])
    if len(df) < 30:
        raise ValueError(f"标的 {code} 有效K线不足30根")

    idx = df.index
    mask = np.ones(len(df), dtype=bool)
    if start:
        mask &= np.asarray(idx >= pd.to_datetime(str(start)))
    if end:
        mask &= np.asarray(idx <= pd.to_datetime(str(end)))
    w_pos = np.where(mask)[0]
    if len(w_pos) < 5:
        raise ValueError("回测区间内有效交易日不足5天")

    O = df["open"].to_numpy(dtype=float)
    H = df["high"].to_numpy(dtype=float)
    L = df["low"].to_numpy(dtype=float)
    C = df["close"].to_numpy(dtype=float)
    V = df["volume"].to_numpy(dtype=float) if "volume" in df.columns else np.full(len(df), np.nan)
    A = df["amount"].to_numpy(dtype=float) if "amount" in df.columns else np.full(len(df), np.nan)

    side_cost = (float(cost_bps) + float(slippage_bps)) / 1e4  # 每边成本+滑点
    lim = _limit_threshold(code) * LIMIT_SAFETY

    n = len(w_pos)
    dates = idx[w_pos]
    daily_ret = np.zeros(n)
    pos_flag = np.zeros(n)
    trades = []
    ctx = Context(df)
    entry_fill = None   # 含买入成本的成交价
    entry_wi = None     # 入场日在回测窗口内的下标

    def _open_ok(gi):
        return np.isfinite(O[gi]) and O[gi] > 0

    def _prev_close(gi):
        return C[gi - 1] if gi > 0 else np.nan

    for i, gi in enumerate(w_pos):
        entered_today = False

        # 1) 开盘执行昨日指令（涨跌停/停牌规则同§23：触板/无价不成交）
        if ctx._pending == 1 and ctx.position == 0:
            pc = _prev_close(gi)
            blocked = (not _open_ok(gi)) or (
                np.isfinite(pc) and pc > 0 and O[gi] >= pc * (1.0 + lim))  # 涨停开盘买不进
            if not blocked:
                entry_fill = O[gi] * (1.0 + side_cost)
                entry_wi = i
                ctx.position = 1
                ctx.entry_price = float(O[gi])
                ctx.days_held = 0
                ctx._trail_peak = float(O[gi])
                entered_today = True
                daily_ret[i] = C[gi] / entry_fill - 1.0
                trades.append({
                    "entry_date": str(dates[i].date()),
                    "entry_price": round(float(O[gi]), 4),
                    "exit_date": None, "exit_price": None,
                    "ret": None, "hold_days": None,
                })
            ctx._pending = 0  # 买单不保留：涨停/停牌当日作废，等策略重新发信号
        elif ctx._pending == -1 and ctx.position == 1:
            pc = _prev_close(gi)
            blocked = (not _open_ok(gi)) or (
                np.isfinite(pc) and pc > 0 and O[gi] <= pc * (1.0 - lim))  # 跌停开盘卖不出
            if not blocked:
                exit_fill = O[gi] * (1.0 - side_cost)
                daily_ret[i] = exit_fill / C[gi - 1] - 1.0
                t = trades[-1]
                t["exit_date"] = str(dates[i].date())
                t["exit_price"] = round(float(O[gi]), 4)
                t["ret"] = round(float(exit_fill / entry_fill - 1.0), 6)
                t["hold_days"] = int(i - entry_wi)
                ctx._reset_position()
                entry_fill = None
                entry_wi = None
            # else: 卖单保留，次日开盘继续尝试

        # 2) 盘中止损/止盈检查（持仓期每日；先止损后止盈，保守）
        exited_intraday = False
        if ctx.position == 1:
            fill_raw = None
            eff_stop = ctx._effective_stop()
            if eff_stop is not None and np.isfinite(L[gi]) and L[gi] <= eff_stop:
                # 跳空劣于触发价（开盘已低于止损）则按开盘价成交，保守
                fill_raw = O[gi] if (_open_ok(gi) and O[gi] < eff_stop) else float(eff_stop)
            elif ctx._take_profit is not None and np.isfinite(H[gi]) \
                    and H[gi] >= ctx._take_profit:
                fill_raw = float(ctx._take_profit)  # 止盈按触发价（跳空高开也按触发价，保守）
            if fill_raw is not None and fill_raw > 0:
                exit_fill = fill_raw * (1.0 - side_cost)
                base = entry_fill if entered_today else C[gi - 1]
                daily_ret[i] = exit_fill / base - 1.0
                t = trades[-1]
                t["exit_date"] = str(dates[i].date())
                t["exit_price"] = round(float(fill_raw), 4)
                t["ret"] = round(float(exit_fill / entry_fill - 1.0), 6)
                t["hold_days"] = int(i - entry_wi)
                ctx._reset_position()
                entry_fill = None
                entry_wi = None
                exited_intraday = True

        # 3) 持仓日收益（入场日已在成交时记账）
        if ctx.position == 1 and not entered_today and not exited_intraday:
            daily_ret[i] = C[gi] / C[gi - 1] - 1.0

        pos_flag[i] = ctx.position

        # 4) 收盘簿记：移动止损峰值、持仓天数
        if ctx.position == 1:
            if np.isfinite(C[gi]):
                ctx._trail_peak = max(ctx._trail_peak, C[gi]) \
                    if np.isfinite(ctx._trail_peak) else C[gi]
            if not entered_today:
                ctx.days_held += 1

        # 5) 收盘后调用策略（ctx.history 只含 ≤t 数据）
        ctx._gi = gi
        bar = Bar(dates[i], float(O[gi]), float(H[gi]), float(L[gi]),
                  float(C[gi]), float(V[gi]), float(A[gi]))
        strat.on_bar(ctx, bar)

    # 未平仓：按最新收盘估浮盈（不计卖出成本），exit 置 null
    if ctx.position == 1 and trades:
        t = trades[-1]
        t["ret"] = round(float(C[w_pos[-1]] / entry_fill - 1.0), 6)
        t["hold_days"] = int(n - 1 - entry_wi)

    equity = np.cumprod(1.0 + daily_ret)
    c0 = C[w_pos[0]]
    base = c0 if np.isfinite(c0) and c0 > 0 else 1.0
    buyhold = C[w_pos] / base

    # ---- 统计（口径与§23 timing 完全一致） ----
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
        "strategy": key,
        "strategy_name": strat.name,
        "params": strat.params,
        "dates": [str(d.date()) for d in dates],
        "equity": [round(float(v), 6) for v in equity],
        "buyhold": [round(float(v), 6) if np.isfinite(v) else None for v in buyhold],
        "trades": trades,
        "stats": stats,
        "position": "holding" if ctx.position == 1 else "empty",
    }
