# -*- coding: utf-8 -*-
"""
银河官方因子检验路由（ARCHITECTURE.md 第42节契约）。

- POST /api/official/report   body {factor, start, end, quantiles?}
    进程内跑 AmazingData.factor_analysis 官方四件套检验并生成HTML报告，
    可能耗时1-2分钟；全局 Lock 防并发（占用中直接返回 ok:false 提示）
- GET  /api/official/reports  历史报告列表（扫描 webapp/static/reports/）

出口统一 clean_json；异常统一 {"error": ...} + 500；
AmazingData 缺失等"环境性不可用"走 200 {"ok": false, "reason": ...}（前端友好降级）。
"""

import threading
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import official_factor as qofficial
from webapp.jsonutil import clean_json

router = APIRouter()

_report_lock = threading.Lock()


@router.post("/api/official/report")
def api_official_report(payload: Optional[dict] = None):
    """生成官方因子检验报告（较慢，约1-2分钟）。"""
    payload = payload or {}
    factor_name = (payload.get("factor") or "").strip()
    if not factor_name:
        return JSONResponse(status_code=500, content={"error": "缺少 factor 字段"})
    if not _report_lock.acquire(blocking=False):
        return JSONResponse(content={
            "ok": False,
            "reason": "已有官方报告任务在运行（约1-2分钟），请稍后再试",
        })
    try:
        result = qofficial.run_official_report(
            factor_name,
            start=payload.get("start") or None,
            end=payload.get("end") or None,
            quantiles=int(payload.get("quantiles") or 5),
        )
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})
    finally:
        _report_lock.release()


@router.get("/api/official/reports")
def api_official_reports():
    """历史报告列表（新的在前）。"""
    try:
        return JSONResponse(content=clean_json({"reports": qofficial.list_reports()}))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
