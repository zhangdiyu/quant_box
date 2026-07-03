# -*- coding: utf-8 -*-
"""
实时查询网关路由（ARCHITECTURE.md §41）。

- GET  /api/live/status                          可用性 + 最近一次调用信息
- POST /api/live/kline/{code}/refresh            body {"days":30} → 拉最新K线并 upsert 本地 parquet
- GET  /api/live/fundamental/{code}?category=&force=false   90 项基本面指标（当日缓存）
- GET  /api/live/technical/{code}?force=false&days=250      56 项技术指标（当日缓存）

约定：live 不可用 / API 调用失败 → 200 + {"ok":false,"reason"/"error":...}
（前端友好降级，不用 500）；真正的服务端异常才 500 {"error":...}。出口 clean_json。
"""

from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import live as qlive
from webapp.jsonutil import clean_json

router = APIRouter()


@router.get("/api/live/status")
def api_live_status():
    """实时查询可用性（AD_* 环境变量 + 拉取进程守卫）+ 最近一次子进程调用信息。"""
    try:
        st = qlive.live_available()
        st["last_call"] = qlive.last_call_info()
        return JSONResponse(content=clean_json(st))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/live/kline/{code}/refresh")
def api_live_kline_refresh(code: str, payload: Optional[dict] = None):
    """实时拉近N日K线并按日期去重 upsert 写回本地 parquet。
    成功后调用方重新请求 /api/kline/{code} 即可看到最新数据。"""
    try:
        days = int((payload or {}).get("days", 30) or 30)
        days = max(1, min(days, 250))
        result = qlive.live_kline_merge(code, days=days)
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/live/fundamental/{code}")
def api_live_fundamental(code: str, category: str = "", force: bool = False):
    """90 项基本面指标（AmazingData 实时计算，当日磁盘缓存）。
    category 支持中文（估值/盈利能力/成长/营运效率/盈余质量/安全性/公司治理/股东/规模）
    或英文 key（valuation/profitability/...）；留空 = 全部 9 类。"""
    try:
        result = qlive.live_fundamental(code, category=category or None, force=bool(force))
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/live/technical/{code}")
def api_live_technical(code: str, force: bool = False, days: int = 250):
    """56 项技术指标最新值（AmazingData 官方口径，当日磁盘缓存），按 7 大类分组。"""
    try:
        days = max(60, min(int(days or 250), 1000))
        result = qlive.live_technical(code, days=days, force=bool(force))
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
