# -*- coding: utf-8 -*-
"""
龙头战法路由（契约 ARCHITECTURE.md 第38节）：
    GET  /api/leader/today?top_ind=3&top_stock=3        # 10分钟内存缓存
    GET  /api/leader/industry/{code}/stocks?date=&top=10
    POST /api/leader/backtest                            # 加锁防并发，结果落盘
    GET  /api/leader/results
    GET  /api/leader/results/{rid}

由 webapp.server 自动扫描加载（须暴露 router = APIRouter()，路径写全 /api 前缀）。
所有 handler try/except → {"error": ...} + 500；出口统一 clean_json 清洗。
回测结果持久化 data/leader_results/{id}.json（与 portfolio_results 同模式）。
"""

import json
import threading
import time
from datetime import datetime
from typing import Optional

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from qsys import data
from qsys import leader as qleader
from webapp.jsonutil import clean_json

router = APIRouter()

RESULTS_DIR = data.DATA_ROOT / "leader_results"

# 月度回测较重（全历史~160个月），加锁防并发重算
_backtest_lock = threading.Lock()

# today 快照 10 分钟内存缓存：key=(top_ind, top_stock) -> (expire_ts, payload)
_today_cache = {}
_today_lock = threading.Lock()
_TODAY_TTL = 600.0


def _num(v, default):
    """表单数值容错：None/空串 → 默认值；0 保留（不能用 or 短路）。"""
    if v is None or v == "":
        return default
    return float(v)


# ---------------------------------------------------------------------------
# 今日龙头
# ---------------------------------------------------------------------------

@router.get("/api/leader/today")
def api_leader_today(top_ind: int = 3, top_stock: int = 3):
    try:
        key = (int(top_ind), int(top_stock))
        now = time.time()
        with _today_lock:
            hit = _today_cache.get(key)
            if hit and hit[0] > now:
                return JSONResponse(content=hit[1])
        result = clean_json(qleader.leader_candidates(
            date=None, top_ind=int(top_ind), top_stock=int(top_stock)))
        with _today_lock:
            _today_cache[key] = (now + _TODAY_TTL, result)
        return JSONResponse(content=result)
    except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/leader/industry/{code}/stocks")
def api_leader_industry_stocks(code: str, date: Optional[str] = None, top: int = 10):
    try:
        rows = qleader.stock_leader_score(code, date=date or None, top=int(top))
        return JSONResponse(content=clean_json({"industry_code": code, "stocks": rows}))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


# ---------------------------------------------------------------------------
# 战法回测（结果持久化）
# ---------------------------------------------------------------------------

@router.post("/api/leader/backtest")
def api_leader_backtest(payload: Optional[dict] = None):
    try:
        payload = payload or {}
        with _backtest_lock:
            result = qleader.run_leader_backtest(
                start=payload.get("start") or None,
                end=payload.get("end") or None,
                top_ind=int(_num(payload.get("top_ind"), 3)),
                top_stock=int(_num(payload.get("top_stock"), 3)),
                cost_bps=_num(payload.get("cost_bps"), 30.0),
                benchmark=str(payload.get("benchmark") or "equal"),
            )
        rid = "leader_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        result["id"] = rid
        result["run_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        result = clean_json(result)
        try:
            RESULTS_DIR.mkdir(parents=True, exist_ok=True)
            (RESULTS_DIR / f"{rid}.json").write_text(
                json.dumps(result, ensure_ascii=False), encoding="utf-8")
        except Exception:
            pass  # 落盘失败不影响本次返回
        return JSONResponse(content=result)
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/leader/results")
def api_leader_results():
    """结果摘要列表，按 run_at 倒序；单文件损坏跳过。"""
    try:
        out = []
        if RESULTS_DIR.exists():
            for path in RESULTS_DIR.glob("*.json"):
                try:
                    r = json.loads(path.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(r, dict):
                    continue
                st = r.get("stats") or {}
                p = r.get("params") or {}
                out.append({
                    "id": r.get("id") or path.stem,
                    "run_at": r.get("run_at"),
                    "params": p,
                    "n_months": st.get("n_months"),
                    "win_rate": st.get("win_rate"),
                    "excess_win_rate": st.get("excess_win_rate"),
                    "ann_ret": st.get("ann_ret"),
                    "avg_month_ret": st.get("avg_month_ret"),
                })
        out.sort(key=lambda d: d.get("run_at") or "", reverse=True)
        return JSONResponse(content=clean_json(out))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.get("/api/leader/results/{rid}")
def api_leader_result(rid: str):
    try:
        s = str(rid)
        if "/" in s or "\\" in s or ".." in s:
            return JSONResponse(status_code=404, content={"error": "非法 id"})
        path = RESULTS_DIR / f"{s}.json"
        if not path.exists():
            return JSONResponse(status_code=404,
                                content={"error": f"龙头回测结果 {s} 不存在"})
        return JSONResponse(content=clean_json(
            json.loads(path.read_text(encoding="utf-8"))))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
