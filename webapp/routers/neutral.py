# -*- coding: utf-8 -*-
"""
中性化回测 + 参数敏感性检验路由（ARCHITECTURE.md 第16节契约）。

POST /api/backtest
    v1 同名端点的中性化增强版：body 增加可选 "neutral":["industry","size"]，
    其余字段与 v1 完全一致。本 router 在 server.py 自有端点之前注册
    （_include_routers 先于 server.py 的 @app.post 执行），FastAPI 按注册顺序
    匹配，故本端点生效、v1 端点被遮蔽 —— 从而在不改 server.py 的前提下
    透传 neutral 参数（server.py 本期禁止修改）。

POST /api/backtest/sensitivity
    body {"factor","start","end","horizons":[1,5,10,20],"quantiles_list":[5,10],
          "neutral":可选}
    → {"matrix":[{"horizon","quantiles","ic_mean","ls_sharpe"}...]}

复用 run_backtest 串行执行（sensitivity 用 save=False, min_stocks=100）；
threading.Lock 防并发；同一 (horizon, quantiles) 组合内存缓存防重复；
异常 → {"error": "..."} + 500；出口统一 clean_json。
"""

import threading

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from qsys.backtest import run_backtest
from qsys import data
from webapp.jsonutil import clean_json

router = APIRouter()

# 回测/敏感性矩阵计算较重，全局串行防并发重算
_LOCK = threading.Lock()
PANEL_REQUIRED = "该功能需要完整Panel；服务仍可使用个股查询，请在数据下载完成后重建Panel"


def _panel_ready():
    meta = data.panel_meta("stock")
    panel_dir = data.PANEL_ROOT / "stock"
    return bool(meta) and all(
        (panel_dir / f"{field}.parquet").exists() for field in data.PANEL_FIELDS
    )


@router.post("/api/backtest")
def backtest(body: dict = Body(...)):
    """v1 POST /api/backtest 的中性化增强版（字段兼容，新增可选 neutral）。"""
    try:
        if not _panel_ready():
            return JSONResponse(
                status_code=503,
                content={"error": PANEL_REQUIRED, "code": "PANEL_REQUIRED"},
            )
        body = body or {}
        factor = body.get("factor")
        if not factor:
            return JSONResponse(status_code=500, content={"error": "缺少 factor 字段"})
        neutral = body.get("neutral") or None
        with _LOCK:
            result = run_backtest(
                str(factor),
                start=body.get("start") or None,
                end=body.get("end") or None,
                quantiles=int(body.get("quantiles") or 5),
                horizon=int(body.get("horizon") or 1),
                cost_bps=float(body.get("cost_bps") or 0.0),
                neutral=neutral,
                stock_pool=body.get("stock_pool") or "all",
            )
        return clean_json(result)
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/backtest/sensitivity")
def sensitivity(body: dict = Body(...)):
    try:
        if not _panel_ready():
            return JSONResponse(
                status_code=503,
                content={"error": PANEL_REQUIRED, "code": "PANEL_REQUIRED"},
            )
        body = body or {}
        factor = body.get("factor")
        if not factor:
            raise ValueError("缺少 factor 参数")
        horizons = body.get("horizons") or [1, 5, 10, 20]
        quantiles_list = body.get("quantiles_list") or [5, 10]
        neutral = body.get("neutral") or None

        matrix = []
        cache = {}  # (horizon, quantiles) -> result，防重复计算
        with _LOCK:
            for h in horizons:
                for q in quantiles_list:
                    key = (int(h), int(q))
                    r = cache.get(key)
                    if r is None:
                        r = run_backtest(
                            str(factor),
                            start=body.get("start"),
                            end=body.get("end"),
                            quantiles=int(q),
                            horizon=int(h),
                            min_stocks=100,
                            save=False,
                            neutral=neutral,
                            stock_pool=body.get("stock_pool") or "all",
                        )
                        cache[key] = r
                    ls = (r.get("quantile_stats") or {}).get("long_short") or {}
                    matrix.append({
                        "horizon": int(h),
                        "quantiles": int(q),
                        "ic_mean": (r.get("ic") or {}).get("mean"),
                        "ls_sharpe": ls.get("sharpe"),
                    })
        return clean_json({"matrix": matrix})
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})
