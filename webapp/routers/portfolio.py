# -*- coding: utf-8 -*-
"""
组合回测路由（契约见 ARCHITECTURE.md 第15节）：
    POST /api/portfolio/backtest
    GET  /api/portfolio/results
    GET  /api/portfolio/results/{rid}

由 webapp.server 自动扫描加载（须暴露 router = APIRouter()，路径写全 /api 前缀）。
所有 handler try/except → {"error": ...} + 500；出口统一 clean_json 清洗。
"""

import threading
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import portfolio as qpf
from webapp.jsonutil import clean_json

router = APIRouter()

# 组合回测较重（逐调仓日模拟），加锁防并发重算
_backtest_lock = threading.Lock()


def _num(v, default):
    """表单数值容错：None/空串 → 默认值；0 保留（不能用 `or` 短路）。"""
    if v is None or v == "":
        return default
    return float(v)


@router.post("/api/portfolio/backtest")
def api_portfolio_backtest(payload: Optional[dict] = None):
    try:
        payload = payload or {}
        factor = payload.get("factor")
        if not factor:
            return JSONResponse(status_code=500, content={"error": "缺少 factor 字段"})
        # v4 新参数（契约第29节）；不带这些字段的旧 body 完全兼容
        uf = payload.get("universe_filter")
        with _backtest_lock:
            result = qpf.run_portfolio_backtest(
                str(factor),
                start=payload.get("start") or None,
                end=payload.get("end") or None,
                top_n=int(_num(payload.get("top_n"), 50)),
                rebalance=str(payload.get("rebalance") or "W"),
                cost_bps=_num(payload.get("cost_bps"), 15.0),
                slippage_bps=_num(payload.get("slippage_bps"), 10.0),
                universe_filter=True if uf is None else bool(uf),
                benchmark=str(payload.get("benchmark") or "equal"),
                max_participation=_num(payload.get("max_participation"), 0.1),
                capital=_num(payload.get("capital"), 100_000_000.0),
            )
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/portfolio/results")
def api_portfolio_results():
    try:
        return JSONResponse(content=clean_json(qpf.list_results()))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/portfolio/results/{rid}")
def api_portfolio_result(rid: str):
    try:
        result = qpf.load_result(rid)
        if result is None:
            return JSONResponse(status_code=404, content={"error": f"组合回测结果 {rid} 不存在"})
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
