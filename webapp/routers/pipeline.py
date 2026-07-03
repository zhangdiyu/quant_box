# -*- coding: utf-8 -*-
"""
自动化流水线路由（ARCHITECTURE.md 第32节契约）。

- GET  /api/pipeline/status  读 data/pipeline_status.json + 检测流水线进程是否在跑
- POST /api/pipeline/run     Popen 启动 scripts/daily_pipeline.py（重入保护；
                             AD_* 环境变量缺失时返回 started:false + 说明）

出口统一过 clean_json；异常统一返回 {"error": ...} + 500。
"""

import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body
from fastapi.responses import JSONResponse

from webapp.jsonutil import clean_json

router = APIRouter()

ROOT = Path(__file__).resolve().parents[2]
STATUS_FILE = ROOT / "data" / "pipeline_status.json"
LOG_DIR = ROOT / "data" / "logs"
LAUNCH_LOG = LOG_DIR / "pipeline.launch.log"

PYTHON = "C:/Users/Admin/scoop/apps/python/current/python.exe"
REQUIRED_ENVS = ("AD_USERNAME", "AD_PASSWORD", "AD_HOST", "AD_PORT")

# 本进程启动的流水线句柄（重入保护）
_state = {"proc": None}
_run_lock = threading.Lock()

# wmic 输出 3 秒内存缓存（避免频繁轮询拖慢接口）
_wmic_cache = {"ts": 0.0, "text": ""}
_wmic_lock = threading.Lock()


def _local_running():
    proc = _state.get("proc")
    return proc is not None and proc.poll() is None


def _wmic_running():
    """全机检测 daily_pipeline.py 进程（wmic，容错：失败视为未运行）。"""
    with _wmic_lock:
        now = time.time()
        if now - _wmic_cache["ts"] >= 3:
            try:
                out = subprocess.run(
                    ["wmic", "process", "where", "name like '%python%'",
                     "get", "commandline"],
                    capture_output=True, timeout=15,
                )
                raw = out.stdout or b""
                _wmic_cache["text"] = raw.replace(b"\x00", b"").decode(
                    "utf-8", errors="ignore")
            except Exception:
                _wmic_cache["text"] = ""
            _wmic_cache["ts"] = time.time()
        return "daily_pipeline.py" in _wmic_cache["text"]


def _pipeline_running():
    return _local_running() or _wmic_running()


def _read_status():
    """读 pipeline_status.json；不存在/损坏返回 None（合理空态）。"""
    try:
        if not STATUS_FILE.exists():
            return None
        obj = json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except Exception:
        return None


@router.get("/api/pipeline/status")
def api_pipeline_status():
    """流水线状态：上次运行结果 + 是否正在运行。"""
    try:
        return JSONResponse(content=clean_json({
            "running": _pipeline_running(),
            "status": _read_status(),
        }))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})


@router.post("/api/pipeline/run")
def api_pipeline_run(payload: Optional[dict] = Body(default=None)):
    """启动流水线（后台子进程）。body 可选 {"with_financials": false}。"""
    try:
        payload = payload or {}
        with _run_lock:
            if _pipeline_running():
                return JSONResponse(content=clean_json(
                    {"started": False, "reason": "流水线已在运行中"}))
            missing = [k for k in REQUIRED_ENVS if not os.environ.get(k)]
            if missing:
                return JSONResponse(content=clean_json({
                    "started": False,
                    "reason": "缺少环境变量 %s：请先 setx 设置后重启服务"
                              % ", ".join(missing),
                }))
            cmd = [PYTHON, str(ROOT / "scripts" / "daily_pipeline.py")]
            if payload.get("with_financials"):
                cmd.append("--with-financials")
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            logf = open(LAUNCH_LOG, "w", encoding="utf-8")
            proc = subprocess.Popen(
                cmd, cwd=str(ROOT), env=os.environ.copy(),
                stdout=logf, stderr=subprocess.STDOUT,
            )
            _state["proc"] = proc
            return JSONResponse(content=clean_json(
                {"started": True, "pid": proc.pid}))
    except Exception as e:  # noqa: BLE001
        return JSONResponse(status_code=500, content={"error": str(e)})
