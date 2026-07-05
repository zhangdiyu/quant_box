# -*- coding: utf-8 -*-
"""
AI战法顾问 REST 路由（契约：ARCHITECTURE.md 第48/49节，由 server 自动加载）。

- GET  /api/ai/config    当前配置（api_key 掩码）
- POST /api/ai/config    合并更新配置（api_key 留空=不修改）
- POST /api/ai/test      最小请求验证连通
- POST /api/ai/advise    body {"type":"stock"|"review","code":,"date":}
                         （qsys.ai_advisor 模块级 Lock 串行防并发烧钱）
- GET  /api/ai/prompts   两段战法 prompt 原文（前端查看）

出口统一 clean_json；参数错误→400，其他异常→500，均 {"error":...}。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from qsys import ai_advisor as adv
from webapp.jsonutil import clean_json

router = APIRouter()


def _err(e, status=500):
    return JSONResponse({"error": str(e)}, status_code=status)


@router.get("/api/ai/config")
def api_ai_config():
    try:
        return clean_json(adv.get_config(mask=True))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@router.post("/api/ai/config")
async def api_ai_config_save(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    if not isinstance(body, dict):
        return _err("请求体必须是对象", 400)
    try:
        return clean_json(adv.save_config(body))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:  # noqa: BLE001
        return _err(e)


@router.post("/api/ai/test")
def api_ai_test():
    try:
        return clean_json(adv.test_connection())
    except Exception as e:  # noqa: BLE001
        return _err(e)


@router.post("/api/ai/advise")
async def api_ai_advise(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    if not isinstance(body, dict) or not body.get("type"):
        return _err("缺少 type 字段（stock|review）", 400)
    try:
        return clean_json(adv.advise(
            str(body["type"]).strip(),
            code=(str(body["code"]).strip() if body.get("code") else None),
            date=(str(body["date"]).strip() if body.get("date") else None),
            message=(str(body["message"]).strip() if body.get("message") else None),
            history=(body.get("history") if isinstance(body.get("history"), list) else None),
        ))
    except Exception as e:  # noqa: BLE001
        return _err(e)


@router.get("/api/ai/prompts")
def api_ai_prompts():
    return {
        "strategy_prompt": adv.STRATEGY_PROMPT,
        "advisor_instructions": adv.ADVISOR_INSTRUCTIONS,
    }
