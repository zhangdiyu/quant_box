# -*- coding: utf-8 -*-
"""
每日复盘路由（ARCHITECTURE.md 第14节契约）。

- GET /api/review?date=&force=false  情绪温度计/连板梯队/炸板率/板块轮动
  （缓存命中直接回，force=true 重算）

出口统一过 clean_json；异常统一返回 {"error": ...} + 500。
"""

from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import review as qreview
from webapp.jsonutil import clean_json

router = APIRouter()


@router.get("/api/review")
def api_review(date: Optional[str] = None, force: bool = False):
    """每日复盘。date 缺省取 panel 最新交易日。"""
    try:
        result = qreview.market_review(date=date or None, force=bool(force))
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})
