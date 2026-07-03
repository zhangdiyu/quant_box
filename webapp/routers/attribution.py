# -*- coding: utf-8 -*-
"""
收益归因 + walk-forward 路由（ARCHITECTURE.md 第33节契约）。

GET  /api/attribution/{result_id}
    对 data/portfolio_results/{id}.json 的组合结果做三因子(MKT/SMB/MOM)归因
    + 行业相关 top5。结果按 result_id 内存缓存（同一结果文件不可变）。

POST /api/walkforward
    body {"factor","n_splits":4,"start","end", 可选 quantiles/horizon/cost_bps/
          min_stocks/neutral} → qsys.attribution.walk_forward 结果。

异常 → {"error": "..."} + 500（结果不存在 → 404）；出口统一 clean_json；
threading.Lock 全局串行防并发重算。
"""

import threading

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from qsys.attribution import attribute_portfolio, walk_forward
from webapp.jsonutil import clean_json

router = APIRouter()

# 归因/walk-forward 计算较重，全局串行
_LOCK = threading.Lock()
# result_id -> 归因结果缓存（结果文件写入后不变，可安全长缓存）
_ATTR_CACHE = {}


@router.get("/api/attribution/{result_id}")
def attribution(result_id: str):
    try:
        rid = str(result_id)
        with _LOCK:
            cached = _ATTR_CACHE.get(rid)
            if cached is None:
                cached = attribute_portfolio(rid)
                _ATTR_CACHE[rid] = cached
        return clean_json(cached)
    except ValueError as e:
        # 结果不存在/数据不完整 → 404（前端提示更友好）
        return JSONResponse(status_code=404, content={"error": str(e)})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/walkforward")
def walkforward(body: dict = Body(...)):
    try:
        body = dict(body or {})
        factor = body.pop("factor", None)
        if not factor:
            return JSONResponse(status_code=500, content={"error": "缺少 factor 字段"})
        n_splits = int(body.pop("n_splits", 4) or 4)
        # 其余字段（start/end/quantiles/horizon/cost_bps/min_stocks/neutral）原样透传
        kw = {k: v for k, v in body.items() if v is not None}
        with _LOCK:
            result = walk_forward(str(factor), n_splits=n_splits, **kw)
        return clean_json(result)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
