# -*- coding: utf-8 -*-
"""
数据质量巡检路由（ARCHITECTURE.md 第27节契约）。

- GET /api/quality/report?force=false   数据质量报告（缓存命中直接回，force=true重算）

出口统一过 clean_json；异常统一返回 {"error": ...} + 500。
"""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import quality as qquality
from webapp.jsonutil import clean_json

router = APIRouter()


@router.get("/api/quality/report")
def api_quality_report(force: bool = False):
    """数据质量巡检报告。panel 未重建时命中 data/quality_report.json 缓存。"""
    try:
        result = qquality.data_quality_report(force=bool(force))
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})
