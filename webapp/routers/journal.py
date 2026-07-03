# -*- coding: utf-8 -*-
"""
交易日志 REST 路由（契约：ARCHITECTURE.md 第18节，由 server 自动加载）。

- GET    /api/journal/trades?code=
- POST   /api/journal/trades
- DELETE /api/journal/trades/{tid}
- GET    /api/journal/stats

出口统一 clean_json；校验失败 400 {"error":...}，其他异常 500 {"error":...}。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from qsys import journal
from webapp.jsonutil import clean_json

router = APIRouter()


def _err(e, status=500):
    return JSONResponse({"error": str(e)}, status_code=status)


@router.get("/api/journal/trades")
def journal_trades(code: str = None):
    try:
        return clean_json(journal.list_trades(code=code or None))
    except Exception as e:
        return _err(e)


@router.post("/api/journal/trades")
async def journal_add(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    try:
        return clean_json(journal.add_trade(body))
    except ValueError as e:
        return _err(e, 400)  # 校验失败
    except Exception as e:
        return _err(e)


@router.delete("/api/journal/trades/{tid}")
def journal_delete(tid: int):
    try:
        if not journal.delete_trade(tid):
            return _err(f"交易记录 {tid} 不存在", 404)
        return {"ok": True, "id": tid}
    except Exception as e:
        return _err(e)


@router.get("/api/journal/stats")
def journal_stats():
    try:
        return clean_json(journal.stats())
    except Exception as e:
        return _err(e)
