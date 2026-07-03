# -*- coding: utf-8 -*-
"""
多因子合成路由（ARCHITECTURE.md 第30节契约）。

- GET    /api/composite/corr?names=a,b,c&start=&end=   相关性矩阵
- POST   /api/composite/build                          构建并注册 comp_{name}
- GET    /api/composite/list                           已保存合成因子列表
- DELETE /api/composite/{name}                         删除（配置+注册表）

构建后用现有 POST /api/backtest {"factor": "comp_xxx"} 即可回测。
出口统一过 clean_json；异常统一返回 {"error": ...} + 500。
"""

import sys
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import composite as qcomposite
from webapp.jsonutil import clean_json

router = APIRouter()

# import 时重新注册已保存的合成因子（容错：失败只告警，不阻断router加载）
try:
    _n = qcomposite.load_composites()
    if _n:
        print(f"[composite] 已加载 {_n} 个合成因子")
except Exception as e:  # noqa: BLE001
    print(f"[composite] 启动加载合成因子失败: {e}", file=sys.stderr)


@router.get("/api/composite/corr")
def api_composite_corr(names: str = "", start: Optional[str] = None,
                       end: Optional[str] = None):
    """因子相关性矩阵。names 逗号分隔，至少2个。"""
    try:
        result = qcomposite.factor_corr_matrix(names, start=start or None, end=end or None)
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/composite/build")
def api_composite_build(payload: Optional[dict] = None):
    """构建合成因子。body: {name, components, weighting, orthogonalize}。"""
    payload = payload or {}
    try:
        result = qcomposite.build_composite(
            payload.get("name"),
            payload.get("components"),
            weighting=payload.get("weighting") or "equal",
            orthogonalize=bool(payload.get("orthogonalize")),
        )
        return JSONResponse(content=clean_json(result))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/composite/list")
def api_composite_list():
    """已保存的合成因子配置列表。"""
    try:
        return JSONResponse(content=clean_json({"composites": qcomposite.list_composites()}))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.delete("/api/composite/{name}")
def api_composite_delete(name: str):
    """删除合成因子（接受带/不带 comp_ 前缀的名字）。"""
    try:
        return JSONResponse(content=clean_json(qcomposite.delete_composite(name)))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
