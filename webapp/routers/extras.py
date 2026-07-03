# -*- coding: utf-8 -*-
"""龙虎榜/大宗/两融 REST 路由（ARCHITECTURE.md 第17节）。

由 webapp/server.py 自动扫描挂载；路径自带 /api 前缀写全。
只读本地 data/extras/ 数据，禁止任何网络登录。
"""

import sys
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from qsys import extras
from webapp.jsonutil import clean_json

router = APIRouter()


def _err(e):
    return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/extras/status")
def extras_status():
    """三类数据文件就绪状态。"""
    try:
        return clean_json(extras.extras_ready())
    except Exception as e:
        return _err(e)


@router.get("/api/extras/lhb")
def extras_lhb(date: str = None, code: str = None, limit: int = 100):
    """龙虎榜：code优先按个股查历史，否则按日期查当日全榜。"""
    try:
        if code:
            rows = extras.lhb_by_code(code, limit=limit)
        else:
            rows = extras.lhb_by_date(date=date, limit=limit)
        return clean_json({"rows": rows, "count": len(rows)})
    except Exception as e:
        return _err(e)


@router.get("/api/extras/margin/{code}")
def extras_margin(code: str, days: int = 60):
    """个股（或全市场汇总）近 days 日两融数据。"""
    try:
        rows = extras.margin_summary_recent(code, days=days)
        return clean_json({"code": code, "rows": rows, "count": len(rows)})
    except Exception as e:
        return _err(e)
