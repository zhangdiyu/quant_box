# -*- coding: utf-8 -*-
"""
个股信号 + 择时回测 REST 路由（契约：ARCHITECTURE.md 第22/23节，由 server 自动加载）。

- GET  /api/signals/{code}?lookback=250
- GET  /api/wshf/{code}?lookback=500   王绍涵形态阶段报告（契约§46）
- GET  /api/timing/strategies
- POST /api/timing/backtest   body = run_timing_backtest 的函数参数
- POST /api/timing/validate   时序验证（默认不评估留出期）

出口统一 clean_json；参数/数据错误 ValueError→400，其他异常→500，均 {"error":...}。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from qsys import signals as qsignals
from qsys import timing as qtiming
from qsys.timing_validation import validate_timing
from qsys import wshf as qwshf
from qsys import bbi_main as qbbi
from webapp.jsonutil import clean_json

router = APIRouter()


def _err(e, status=500):
    return JSONResponse({"error": str(e)}, status_code=status)


@router.get("/api/signals/{code}")
def api_signals(code: str, lookback: int = 250):
    try:
        return clean_json(qsignals.stock_signal_report(code, lookback=lookback))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)


@router.get("/api/wshf/{code}")
def api_wshf(code: str, lookback: int = 500):
    try:
        return clean_json(qwshf.stock_wshf_report(code, lookback=lookback))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)


@router.get("/api/bbi-main/{code}")
def api_bbi_main(code: str, lookback: int = 500):
    try:
        return clean_json(qbbi.stock_report(code, lookback=lookback))
    except ValueError as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)


@router.get("/api/timing/strategies")
def api_timing_strategies():
    try:
        return clean_json(qtiming.list_strategies())
    except Exception as e:
        return _err(e)


@router.post("/api/timing/validate")
def api_timing_validate(body: dict):
    """同步路由由 FastAPI 线程池执行，避免阻塞行情请求。"""
    try:
        return clean_json(validate_timing(**body))
    except (ValueError, TypeError, KeyError, OverflowError) as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)


@router.post("/api/timing/backtest")
async def api_timing_backtest(request: Request):
    try:
        body = await request.json()
    except Exception:
        return _err("请求体不是合法JSON", 400)
    if not isinstance(body, dict) or not body.get("code"):
        return _err("缺少 code 字段", 400)
    try:
        return clean_json(qtiming.run_timing_backtest(
            code=str(body["code"]).strip(),
            strategy=body.get("strategy") or "macd",
            params=body.get("params") or None,
            start=body.get("start") or None,
            end=body.get("end") or None,
            cost_bps=float(body.get("cost_bps", 15.0)),
            slippage_bps=float(body.get("slippage_bps", 10.0)),
        ))
    except (ValueError, KeyError) as e:
        return _err(e, 400)
    except Exception as e:
        return _err(e)
