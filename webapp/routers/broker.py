# -*- coding: utf-8 -*-
"""
模拟盘/实盘对接 REST 路由（契约：ARCHITECTURE.md 第34节，由 server 自动加载）。

- POST /api/broker/orders/generate       body {factor_name, top_n?, capital?, universe_filter?}
                                         → {factor, as_of, n_orders, orders, csv_path}
- POST /api/broker/orders/execute-paper  body {orders:[...]} → 模拟成交+持仓+journal回执
- GET  /api/broker/positions             → 当前模拟持仓

无独立前端页；成交记录 note="paper"，在交易日志页直接可见。
出口统一 clean_json；参数校验失败 400 {"error":...}，其他异常 500 {"error":...}。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from qsys.broker import paper
from webapp.jsonutil import clean_json

router = APIRouter()


def _err(e, status=500):
    return JSONResponse({"error": str(e)}, status_code=status)


@router.post("/api/broker/orders/generate")
async def broker_generate_orders(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    if not isinstance(body, dict):
        return _err("请求体必须是JSON对象", 400)
    factor_name = str(body.get("factor_name") or "").strip()
    if not factor_name:
        return _err("factor_name 必填", 400)
    try:
        orders = paper.generate_orders(
            factor_name,
            top_n=body.get("top_n", 20),
            capital=body.get("capital", 1000000.0),
            universe_filter=bool(body.get("universe_filter", True)),
        )
        csv_path = paper.export_orders_csv(orders) if orders else None
        return clean_json({
            "factor": factor_name,
            "as_of": paper.latest_trade_date(),
            "n_orders": len(orders),
            "orders": orders,
            "csv_path": csv_path,
        })
    except (KeyError, ValueError, TypeError) as e:
        return _err(e, 400)  # 因子不存在/参数非法
    except Exception as e:
        return _err(e)


@router.post("/api/broker/orders/execute-paper")
async def broker_execute_paper(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    orders = body.get("orders") if isinstance(body, dict) else None
    if not isinstance(orders, list) or not orders:
        return _err("orders 必填且须为非空订单列表（generate 接口的 orders 原样传入）", 400)
    try:
        return clean_json(paper.execute_paper(orders))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)


@router.get("/api/broker/positions")
def broker_positions():
    try:
        return clean_json(paper.get_positions())
    except Exception as e:
        return _err(e)
