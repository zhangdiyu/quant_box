# -*- coding: utf-8 -*-
"""
扫描器路由（ARCHITECTURE.md 第13节契约）。

- GET /api/screener/scan?date=&force=false  信号扫描（缓存命中直接回，force=true重算）
- GET /api/screener/dates                   已缓存的扫描日期列表

出口统一过 clean_json；异常统一返回 {"error": ...} + 500。
"""

from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import screener as qscreener
from webapp.jsonutil import clean_json

router = APIRouter()


@router.get("/api/screener/scan")
def api_screener_scan(date: Optional[str] = None, force: bool = False,
                      realtime: bool = False, bbi_trend_filter: bool = False):
    """全市场信号扫描。date 缺省取 panel 最新交易日。"""
    try:
        result = (
            qscreener.scan_realtime()
            if realtime
            else qscreener.scan(
                date=date or None,
                force=bool(force),
                bbi_trend_filter=bool(bbi_trend_filter),
            )
        )
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/screener/dates")
def api_screener_dates():
    """已缓存的扫描日期列表（升序）。"""
    try:
        return JSONResponse(content=clean_json({"dates": qscreener.list_cached_dates()}))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
