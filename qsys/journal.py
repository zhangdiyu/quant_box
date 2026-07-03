# -*- coding: utf-8 -*-
"""
qsys.journal — 交易日志（契约：ARCHITECTURE.md 第18节）。

- 持久化：data/journal.json（threading.Lock 保护读写；原子写：先写 .tmp 再 os.replace）
- add_trade 校验：code 存在于 data.list_codes、price/shares>0、side ∈ {buy,sell}、date 合法
- stats：同一 code 的 buy 队列按时间序与 sell 逐笔 FIFO 配对（部分成交拆分 shares），
  输出已平仓明细/持仓浮盈（最新价用 data.load_kline(code, limit=1)，不复权）/
  汇总统计/按平仓日累计已实现盈亏序列
"""

import json
import os
import threading
from collections import defaultdict, deque

import pandas as pd

from qsys import data

JOURNAL_PATH = data.DATA_ROOT / "journal.json"
_LOCK = threading.Lock()
_VALID_SIDES = ("buy", "sell")


# ---------- 存储 ----------

def _load():
    """读 journal.json，缺失/损坏返回空列表（调用方须已持锁或只读容忍）。"""
    if not JOURNAL_PATH.exists():
        return []
    try:
        with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, list) else []
    except Exception:
        return []


def _save(trades):
    """原子写：先写 tmp 再 os.replace，避免写入中断留下半个文件。"""
    JOURNAL_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = str(JOURNAL_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(trades, f, ensure_ascii=False, indent=1)
    os.replace(tmp, str(JOURNAL_PATH))


def _name_map():
    """code -> name（来自 data.list_codes，name 可能为空串）。"""
    try:
        df = data.list_codes()
        if df is None or len(df) == 0:
            return {}
        return dict(zip(df["code"].astype(str), df["name"].astype(str)))
    except Exception:
        return {}


# ---------- 增删查 ----------

def add_trade(t):
    """录入一笔交易并返回带自增 id 的记录。校验失败抛 ValueError。

    t = {code, side:"buy"|"sell", date:"YYYY-MM-DD", price, shares, note?}
    """
    if not isinstance(t, dict):
        raise ValueError("请求体必须是JSON对象")

    code = str(t.get("code") or "").strip()
    if not code:
        raise ValueError("code 不能为空")
    codes_df = data.list_codes()
    if code not in set(codes_df["code"].astype(str)):
        raise ValueError(f"代码 {code} 不存在于标的清单")

    side = str(t.get("side") or "").strip().lower()
    if side not in _VALID_SIDES:
        raise ValueError("side 必须是 buy 或 sell")

    try:
        d = pd.to_datetime(str(t.get("date")))
        if pd.isna(d):
            raise ValueError
        date_str = d.strftime("%Y-%m-%d")
    except Exception:
        raise ValueError("date 非法，应为 YYYY-MM-DD")

    try:
        price = float(t.get("price"))
    except (TypeError, ValueError):
        raise ValueError("price 必须是数字")
    if not (price > 0) or price != price or price == float("inf"):
        raise ValueError("price 必须大于0")

    try:
        shares = float(t.get("shares"))
    except (TypeError, ValueError):
        raise ValueError("shares 必须是数字")
    if not (shares > 0) or shares != shares or shares == float("inf"):
        raise ValueError("shares 必须大于0")
    if shares == int(shares):
        shares = int(shares)  # 整数股数存整数，JSON更干净

    note = str(t.get("note") or "").strip()

    with _LOCK:
        trades = _load()
        tid = max((int(x.get("id", 0)) for x in trades), default=0) + 1
        rec = {
            "id": tid, "code": code, "side": side, "date": date_str,
            "price": round(price, 4), "shares": shares, "note": note,
        }
        trades.append(rec)
        _save(trades)
    return rec


def list_trades(code=None):
    """全部（或指定 code 的）交易记录，按 date 升序（同日按 id 升序）。"""
    with _LOCK:
        trades = _load()
    if code:
        code = str(code).strip()
        trades = [x for x in trades if str(x.get("code")) == code]
    return sorted(trades, key=lambda x: (str(x.get("date", "")), int(x.get("id", 0))))


def delete_trade(trade_id):
    """删除指定 id 的记录。删除成功返回 True，不存在返回 False。"""
    try:
        trade_id = int(trade_id)
    except (TypeError, ValueError):
        return False
    with _LOCK:
        trades = _load()
        kept = [x for x in trades if int(x.get("id", -1)) != trade_id]
        if len(kept) == len(trades):
            return False
        _save(kept)
    return True


# ---------- 统计 ----------

def _fifo_pair(trades, names):
    """FIFO 配对：返回 (closed 已平仓明细, lots 各code剩余买入队列)。

    同一 code 的 buy 按时间序入队；sell 逐笔与队首配对，部分成交拆分 shares。
    无对应买入的卖出份额直接忽略（不计入统计）。
    """
    lots = defaultdict(deque)  # code -> deque[{date, price, shares}]
    closed = []
    for tr in trades:
        code = str(tr.get("code"))
        try:
            price = float(tr.get("price"))
            shares = float(tr.get("shares"))
        except (TypeError, ValueError):
            continue
        if tr.get("side") == "buy":
            lots[code].append({"date": tr.get("date"), "price": price, "shares": shares})
            continue
        # sell：与该 code 的 buy 队列 FIFO 配对
        remain = shares
        q = lots[code]
        while remain > 1e-9 and q:
            lot = q[0]
            qty = min(remain, lot["shares"])
            entry_p, exit_p = lot["price"], price
            pnl = (exit_p - entry_p) * qty
            try:
                hold_days = int((pd.to_datetime(str(tr.get("date")))
                                 - pd.to_datetime(str(lot["date"]))).days)
            except Exception:
                hold_days = None
            closed.append({
                "code": code, "name": names.get(code, ""),
                "entry_date": lot["date"], "exit_date": tr.get("date"),
                "entry_price": round(entry_p, 4), "exit_price": round(exit_p, 4),
                "shares": int(qty) if qty == int(qty) else round(qty, 2),
                "pnl": round(pnl, 2),
                "pnl_pct": round(exit_p / entry_p - 1, 6) if entry_p else None,
                "hold_days": hold_days,
            })
            lot["shares"] -= qty
            remain -= qty
            if lot["shares"] <= 1e-9:
                q.popleft()
    return closed, lots


def _open_positions(lots, names):
    """剩余买入队列 → 持仓明细（最新价=不复权最后一根K线close，缺数据则浮盈为None）。"""
    open_pos = []
    last_close_cache = {}
    for code, q in lots.items():
        if not q:
            continue
        if code not in last_close_cache:
            lc = None
            try:
                df = data.load_kline(code, limit=1)
                if df is not None and len(df):
                    v = float(df["close"].iloc[-1])
                    lc = v if v == v else None
            except Exception:
                lc = None
            last_close_cache[code] = lc
        lc = last_close_cache[code]
        for lot in q:
            entry_p, shares = lot["price"], lot["shares"]
            fp = (lc - entry_p) * shares if lc is not None else None
            open_pos.append({
                "code": code, "name": names.get(code, ""),
                "entry_date": lot["date"], "entry_price": round(entry_p, 4),
                "shares": int(shares) if shares == int(shares) else round(shares, 2),
                "last_close": lc,
                "float_pnl": round(fp, 2) if fp is not None else None,
                "float_pnl_pct": round(lc / entry_p - 1, 6) if (lc is not None and entry_p) else None,
            })
    open_pos.sort(key=lambda x: (str(x["entry_date"]), x["code"]))
    return open_pos


def _summary(closed):
    n_closed = len(closed)
    if not n_closed:
        return {"n_closed": 0, "win_rate": None, "avg_win_pct": None,
                "avg_loss_pct": None, "profit_factor": None,
                "total_pnl": 0.0, "avg_hold_days": None}
    wins = [c for c in closed if (c["pnl"] or 0) > 0]
    losses = [c for c in closed if (c["pnl"] or 0) < 0]
    win_pcts = [c["pnl_pct"] for c in wins if c["pnl_pct"] is not None]
    loss_pcts = [c["pnl_pct"] for c in losses if c["pnl_pct"] is not None]
    gross_win = sum(c["pnl"] for c in wins)
    gross_loss = abs(sum(c["pnl"] for c in losses))
    holds = [c["hold_days"] for c in closed if c["hold_days"] is not None]
    return {
        "n_closed": n_closed,
        "win_rate": round(len(wins) / n_closed, 4),
        "avg_win_pct": round(sum(win_pcts) / len(win_pcts), 6) if win_pcts else None,
        "avg_loss_pct": round(sum(loss_pcts) / len(loss_pcts), 6) if loss_pcts else None,
        "profit_factor": round(gross_win / gross_loss, 4) if gross_loss > 0 else None,
        "total_pnl": round(sum(c["pnl"] for c in closed), 2),
        "avg_hold_days": round(sum(holds) / len(holds), 1) if holds else None,
    }


def _cum_pnl_series(closed):
    """按平仓日聚合已实现盈亏 → 累计序列 {dates, values}。"""
    daily = defaultdict(float)
    for c in closed:
        daily[str(c["exit_date"])] += c["pnl"] or 0.0
    dates = sorted(daily)
    values, acc = [], 0.0
    for d in dates:
        acc += daily[d]
        values.append(round(acc, 2))
    return {"dates": dates, "values": values}


def stats():
    """FIFO 配对统计（结构见契约第18节）。"""
    trades = list_trades()
    names = _name_map()
    closed, lots = _fifo_pair(trades, names)
    return {
        "closed": closed,
        "open": _open_positions(lots, names),
        "summary": _summary(closed),
        "cum_pnl_series": _cum_pnl_series(closed),
    }
