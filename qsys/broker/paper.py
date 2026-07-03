# -*- coding: utf-8 -*-
"""
qsys.broker.paper — 模拟盘执行器（契约：ARCHITECTURE.md 第34节）。

流程：
    generate_orders  最新因子截面（compute_factor 取最后一行）+ universe 过滤
                     → top_n 等权目标持仓 → 与 data/broker/paper_positions.json
                     当前持仓 diff → 买卖订单（100股整数倍，ref_price=最新收盘）
    execute_paper    按 ref_price 全额成交：更新持仓（原子写 tmp+os.replace）
                     并逐笔 qsys.journal.add_trade(note="paper")，交易日志页直接可见
    export_orders_csv 订单导出 data/broker/orders_{date}.csv（GBK 编码，Excel 友好）
    get_positions    当前模拟持仓 + 最新市值/浮盈

约定：
- 参考价/成交价均为最新收盘的不复权价（与真实委托口径一致）
- 买单 100 股整数倍；清仓卖单允许卖出全部零头，减仓卖单向下取整到 100
- 订单排序：先卖后买（先腾出资金），同方向按金额降序
- 模拟盘不校验资金余额（capital 仅用于确定目标仓位大小）
"""

import csv
import json
import os
import threading
import time

import pandas as pd

from qsys import data, journal, universe
from qsys.factor import compute_factor, load_all_factors

BROKER_DIR = data.DATA_ROOT / "broker"
POSITIONS_PATH = BROKER_DIR / "paper_positions.json"
LOT = 100  # A股一手
_LOCK = threading.Lock()


# ---------- 基础 ----------

def _get_panel():
    """读 panel；失败等60秒重试一次（v4 通用约束：容忍panel重建中）。"""
    try:
        return data.get_panel("stock")
    except Exception:
        time.sleep(60)
        return data.get_panel("stock")


def latest_trade_date():
    """panel 最新交易日 'YYYY-MM-DD'。"""
    return pd.Timestamp(_get_panel().dates[-1]).strftime("%Y-%m-%d")


def _name_map():
    try:
        df = data.list_codes()
        if df is None or len(df) == 0:
            return {}
        return dict(zip(df["code"].astype(str), df["name"].astype(str)))
    except Exception:
        return {}


def _latest_close(code):
    """单标的最新不复权收盘价（panel 无价时的兜底），拿不到返回 None。"""
    try:
        df = data.load_kline(code, limit=1)
        if df is not None and len(df):
            v = float(df["close"].iloc[-1])
            if v == v and v > 0:
                return v
    except Exception:
        pass
    return None


# ---------- 持仓存储 ----------

def _load_file():
    """读持仓文件全量对象；缺失/损坏返回空骨架。"""
    if not POSITIONS_PATH.exists():
        return {"updated_at": None, "positions": {}}
    try:
        with open(POSITIONS_PATH, "r", encoding="utf-8") as f:
            obj = json.load(f)
        if not isinstance(obj, dict):
            return {"updated_at": None, "positions": {}}
        obj.setdefault("updated_at", None)
        pos = obj.get("positions")
        obj["positions"] = pos if isinstance(pos, dict) else {}
        return obj
    except Exception:
        return {"updated_at": None, "positions": {}}


def _load_positions():
    """当前持仓 {code: {"shares": int, "cost": float}}（只含 shares>0）。"""
    out = {}
    for code, rec in _load_file()["positions"].items():
        try:
            shares = int(rec.get("shares", 0))
            cost = float(rec.get("cost", 0.0))
        except (TypeError, ValueError):
            continue
        if shares > 0:
            out[str(code)] = {"shares": shares, "cost": cost}
    return out


def _save_positions(positions):
    """原子写：先写 .tmp 再 os.replace（调用方须已持锁）。"""
    BROKER_DIR.mkdir(parents=True, exist_ok=True)
    obj = {
        "updated_at": pd.Timestamp.now().strftime("%Y-%m-%d %H:%M:%S"),
        "positions": positions,
    }
    tmp = str(POSITIONS_PATH) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, str(POSITIONS_PATH))


# ---------- 订单生成 ----------

def generate_orders(factor_name, top_n=20, capital=1000000.0, universe_filter=True):
    """最新因子截面 top_n 等权目标持仓 vs 当前模拟持仓 → 买卖订单列表。

    返回 [{code, name, side, shares(100整数倍), ref_price(最新收盘), amount}]，
    先卖后买、同方向按金额降序。目标仓位不足一手(100股)的股票自动跳过。
    """
    top_n = int(top_n)
    capital = float(capital)
    if top_n <= 0:
        raise ValueError("top_n 必须大于0")
    if not (capital > 0):
        raise ValueError("capital 必须大于0")

    load_all_factors()
    panel = _get_panel()
    fac = compute_factor(factor_name, panel)
    row = fac.iloc[-1].astype("float64")  # 最新截面

    if universe_filter:
        mask = universe.tradeable_mask(panel).iloc[-1]
        row = row[mask.reindex(row.index, fill_value=False)]

    # 最新收盘（不复权）：近120日内前向填充，覆盖短期停牌
    prices = panel.close.iloc[-120:].ffill().iloc[-1].astype("float64")

    row = row.dropna()
    px = prices.reindex(row.index)
    row = row[px.notna() & (px > 0)]
    top = row.sort_values(ascending=False).head(top_n)

    # 等权目标持仓（100股整数倍，不足一手跳过）
    target = {}
    if len(top):
        alloc = capital / len(top)
        for code in top.index:
            p = float(prices[code])
            shares = int(alloc // (p * LOT)) * LOT
            if shares > 0:
                target[str(code)] = shares

    current = {c: rec["shares"] for c, rec in _load_positions().items()}
    names = _name_map()
    orders = []
    for code in sorted(set(target) | set(current)):
        diff = target.get(code, 0) - current.get(code, 0)
        if diff == 0:
            continue
        p = None
        try:
            v = float(prices.get(code, float("nan")))
            if v == v and v > 0:
                p = v
        except (TypeError, ValueError):
            p = None
        if p is None:
            p = _latest_close(code)
        if p is None:
            continue  # 无任何价格数据（极端情况），跳过该标的
        if diff > 0:
            side, shares = "buy", (diff // LOT) * LOT
        else:
            side = "sell"
            # 清仓卖出全部（含零头）；减仓向下取整到一手
            shares = current[code] if target.get(code, 0) == 0 else ((-diff) // LOT) * LOT
        if shares <= 0:
            continue
        orders.append({
            "code": code,
            "name": names.get(code, ""),
            "side": side,
            "shares": int(shares),
            "ref_price": round(p, 2),
            "amount": round(shares * p, 2),
        })
    orders.sort(key=lambda o: (0 if o["side"] == "sell" else 1, -o["amount"]))
    return orders


# ---------- 模拟成交 ----------

def execute_paper(orders):
    """按 ref_price 全额成交：更新持仓（原子写）+ 逐笔 journal.add_trade(note="paper")。

    journal 的 date 用 panel 最新交易日。卖出数量超过持仓时按持仓截断，
    无持仓的卖单跳过（记入 skipped）。
    """
    if not isinstance(orders, list) or not orders:
        raise ValueError("orders 必须是非空的订单列表")

    trade_date = latest_trade_date()
    executed, skipped = [], []

    with _LOCK:
        pos = _load_positions()
        for o in orders:
            try:
                code = str(o.get("code") or "").strip()
                side = str(o.get("side") or "").strip().lower()
                shares = int(o.get("shares"))
                price = float(o.get("ref_price"))
                if not code or side not in ("buy", "sell") or shares <= 0 \
                        or not (price > 0) or price != price:
                    raise ValueError("字段非法")
            except (TypeError, ValueError):
                skipped.append({"order": o, "reason": "订单字段非法(code/side/shares/ref_price)"})
                continue
            if side == "buy":
                rec = pos.setdefault(code, {"shares": 0, "cost": 0.0})
                total_cost = rec["cost"] * rec["shares"] + price * shares
                rec["shares"] += shares
                rec["cost"] = round(total_cost / rec["shares"], 4)
            else:
                held = pos.get(code, {}).get("shares", 0)
                if held <= 0:
                    skipped.append({"order": o, "reason": "无持仓可卖"})
                    continue
                if shares > held:
                    shares = held  # 超卖截断为实际持仓
                pos[code]["shares"] -= shares
                if pos[code]["shares"] <= 0:
                    pos.pop(code, None)
            executed.append({
                "code": code, "name": str(o.get("name") or ""), "side": side,
                "shares": shares, "ref_price": round(price, 2),
                "amount": round(shares * price, 2),
            })
        _save_positions(pos)

    # 持仓落盘后逐笔记账（journal 自带锁与原子写）
    journal_ids, journal_errors = [], []
    for o in executed:
        try:
            rec = journal.add_trade({
                "code": o["code"], "side": o["side"], "date": trade_date,
                "price": o["ref_price"], "shares": o["shares"], "note": "paper",
            })
            journal_ids.append(rec["id"])
        except Exception as e:
            journal_errors.append(f"{o['code']} {o['side']}: {e}")

    return {
        "date": trade_date,
        "n_executed": len(executed),
        "executed": executed,
        "skipped": skipped,
        "journal_ids": journal_ids,
        "journal_errors": journal_errors,
        "positions": get_positions(),
    }


# ---------- 导出 / 查询 ----------

def export_orders_csv(orders, date=None):
    """订单导出 data/broker/orders_{date}.csv（GBK 编码，Excel 双击不乱码），返回路径。"""
    if date is None:
        try:
            date = latest_trade_date().replace("-", "")
        except Exception:
            date = time.strftime("%Y%m%d")
    BROKER_DIR.mkdir(parents=True, exist_ok=True)
    path = BROKER_DIR / f"orders_{date}.csv"
    with open(path, "w", encoding="gbk", errors="replace", newline="") as f:
        w = csv.writer(f)
        w.writerow(["代码", "名称", "方向", "委托数量", "参考价", "金额"])
        for o in orders or []:
            w.writerow([
                o.get("code", ""), o.get("name", ""),
                "买入" if o.get("side") == "buy" else "卖出",
                o.get("shares", ""), o.get("ref_price", ""), o.get("amount", ""),
            ])
    return str(path)


def get_positions():
    """当前模拟持仓 + 最新市值/浮盈（最新价=单标的K线最后收盘，不复权）。"""
    with _LOCK:
        obj = _load_file()
    names = _name_map()
    items = []
    total_mv, total_cost, has_mv = 0.0, 0.0, False
    for code in sorted(obj["positions"]):
        rec = obj["positions"][code]
        try:
            shares = int(rec.get("shares", 0))
            cost = float(rec.get("cost", 0.0))
        except (TypeError, ValueError):
            continue
        if shares <= 0:
            continue
        lc = _latest_close(code)
        mv = round(lc * shares, 2) if lc is not None else None
        fp = round((lc - cost) * shares, 2) if lc is not None else None
        items.append({
            "code": code, "name": names.get(code, ""), "shares": shares,
            "cost": round(cost, 4), "last_close": lc, "market_value": mv,
            "float_pnl": fp,
            "float_pnl_pct": round(lc / cost - 1, 6) if (lc is not None and cost > 0) else None,
        })
        total_cost += cost * shares
        if mv is not None:
            total_mv += mv
            has_mv = True
    return {
        "updated_at": obj.get("updated_at"),
        "n_positions": len(items),
        "positions": items,
        "total_cost": round(total_cost, 2),
        "total_market_value": round(total_mv, 2) if has_mv else None,
        "total_float_pnl": round(total_mv - total_cost, 2) if has_mv else None,
        "path": str(POSITIONS_PATH),
    }
