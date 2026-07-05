# -*- coding: utf-8 -*-
"""
webapp.server — FastAPI REST 服务（契约见 ARCHITECTURE.md 第8节）。

- 所有 endpoint 前缀 /api，出错统一返回 {"error": "..."} + 500
- JSON 出口统一清洗：NaN/inf → None，numpy 类型 → python 原生
- panel 未构建时（get_panel 抛 FileNotFoundError）返回固定提示
- 只读本地数据；数据更新以子进程方式调 scripts/update_daily.py
"""

import functools
import json
import math
import os
import subprocess
import sys
import threading
import time
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Optional

# 项目根插入 sys.path，保证从任意 cwd 都能 import qsys / webapp
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd
from fastapi import FastAPI
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from qsys import data
from qsys import factor as qfactor
from qsys import indicators as qind
from qsys import backtest as qbt
from qsys import live as qlive
from qsys import sector as qsector

# 固定 python 解释器路径（契约第8节）
PYTHON = sys.executable.replace("\\", "/")
PANEL_MISSING_MSG = "该功能需要完整Panel；服务仍可使用个股查询，请在数据下载完成后重建Panel"
REQUIRED_ENVS = ("AD_USERNAME", "AD_PASSWORD", "AD_HOST", "AD_PORT")

LOG_DIR = data.DATA_ROOT / "logs"
UPDATE_LOG = LOG_DIR / "update_daily.log"          # update_daily.py 自身 FileHandler 写入
UPDATE_LAUNCH_LOG = LOG_DIR / "update_daily.launch.log"  # Popen stdout/stderr 重定向（捕获启动期崩溃）
PULL_LOG = LOG_DIR / "pull_full.log"


# ---------------------------------------------------------------------------
# JSON 清洗：递归把 NaN/inf → None、numpy 标量 → python 原生、时间 → "YYYY-MM-DD"
# ---------------------------------------------------------------------------

def clean_json(obj):
    """所有 endpoint 出口统一过一遍，保证 JSON 中不出现 NaN/Infinity/numpy 类型。"""
    if obj is None:
        return None
    if isinstance(obj, (str, bool)):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if math.isfinite(v) else None
    if isinstance(obj, (pd.Timestamp, datetime, date)):
        try:
            if pd.isna(obj):
                return None
        except (TypeError, ValueError):
            pass
        return str(obj)[:10]
    if isinstance(obj, dict):
        return {str(k): clean_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [clean_json(v) for v in obj]
    if isinstance(obj, np.ndarray):
        return [clean_json(v) for v in obj.tolist()]
    if isinstance(obj, (pd.Series, pd.Index)):
        return [clean_json(v) for v in obj.tolist()]
    return obj


def guarded(func):
    """endpoint 统一守卫：异常 → {"error": ...} 500；panel 缺失给固定提示；出口清洗。"""

    @functools.wraps(func)
    def wrapper(*args, **kwargs):
        try:
            result = func(*args, **kwargs)
        except FileNotFoundError as e:
            msg = PANEL_MISSING_MSG if "panel" in str(e).lower() else str(e)
            status = 503 if "panel" in str(e).lower() else 500
            return JSONResponse(status_code=status, content={"error": msg, "code": "PANEL_REQUIRED"})
        except Exception as e:  # noqa: BLE001 —— 契约要求兜住一切异常返回500
            return JSONResponse(status_code=500, content={"error": str(e)})
        if isinstance(result, Response):
            return result
        return JSONResponse(content=clean_json(result))

    return wrapper


# ---------------------------------------------------------------------------
# 小工具：名称缓存 / 日志尾部 / 进程检测 / state.json
# ---------------------------------------------------------------------------

_names_cache = {"ts": 0.0, "map": {}}
_codes_cache = {"stamp": None, "df": None}


def _name_of(code):
    """标的名称查询（不依赖 panel，10分钟刷新一次 names.csv/code_list.csv）。"""
    now = time.time()
    if now - _names_cache["ts"] > 600 or not _names_cache["map"]:
        try:
            df = data.list_codes("all")
            _names_cache["map"] = dict(zip(df["code"], df["name"]))
            _names_cache["ts"] = now
        except Exception:
            pass
    return _names_cache["map"].get(code, "") or ""


def _code_search_frame():
    """代码/中文名/拼音搜索索引，源文件变化后自动刷新。"""
    stamps = []
    for path in (data.CODE_LIST_CSV, data.NAMES_CSV):
        try:
            stamps.append(path.stat().st_mtime_ns)
        except OSError:
            stamps.append(None)
    stamp = tuple(stamps)
    if _codes_cache["df"] is not None and _codes_cache["stamp"] == stamp:
        return _codes_cache["df"]

    df = data.list_codes("all").copy()
    if len(df):
        try:
            from pypinyin import Style, lazy_pinyin

            names = df["name"].fillna("").astype(str)
            df["_initials"] = names.map(
                lambda s: "".join(lazy_pinyin(s, style=Style.FIRST_LETTER)).lower()
            )
            df["_pinyin"] = names.map(lambda s: "".join(lazy_pinyin(s)).lower())
        except ImportError:
            df["_initials"] = ""
            df["_pinyin"] = ""
    _codes_cache.update({"stamp": stamp, "df": df})
    return df


def _tail_lines(path, n):
    """读文本文件最后 n 行；文件缺失/损坏容错返回 []。"""
    try:
        path = Path(path)
        if not path.exists() or n <= 0:
            return []
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - 131072))
            text = f.read().decode("utf-8", errors="replace")
        return text.splitlines()[-n:]
    except Exception:
        return []


def _count_files(subdir):
    d = data.DATA_ROOT / subdir
    if not d.is_dir():
        return 0
    try:
        return sum(1 for _ in d.glob("*.parquet"))
    except Exception:
        return 0


_wmic_cache = {"ts": 0.0, "text": ""}
_wmic_lock = threading.Lock()


def _get_cmdlines():
    """取全机进程命令行文本（wmic，超时5s，3秒内存缓存，异常容错返回空串）。"""
    with _wmic_lock:
        now = time.time()
        if now - _wmic_cache["ts"] < 3:
            return _wmic_cache["text"]
        try:
            # 只筛python进程：全量 commandline 输出可达14MB、耗时超5s会触发超时误报"未运行"
            out = subprocess.run(
                ["wmic", "process", "where", "name like '%python%'", "get", "commandline"],
                capture_output=True, timeout=15,
            )
            raw = out.stdout or b""
            # wmic 重定向输出可能是 UTF-16LE：剔除空字节后按 utf-8 容错解码
            text = raw.replace(b"\x00", b"").decode("utf-8", errors="ignore")
        except Exception:
            text = ""
        _wmic_cache["ts"] = time.time()
        _wmic_cache["text"] = text
        return text


def _proc_running(keyword):
    """进程命令行里是否含 keyword；任何异常都视为未运行（容错）。"""
    try:
        return keyword in _get_cmdlines()
    except Exception:
        return False


def _read_state():
    p = data.DATA_ROOT / "state.json"
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _panel_capability():
    """只检查完整 Panel 缓存是否可读，不在 server 启动时构建或加载宽表。"""
    meta = data.panel_meta("stock")
    panel_dir = data.PANEL_ROOT / "stock"
    missing = [f for f in data.PANEL_FIELDS if not (panel_dir / f"{f}.parquet").exists()]
    ready = bool(meta) and not missing
    return {
        "available": ready,
        "reason": "" if ready else PANEL_MISSING_MSG,
        "missing_fields": missing,
    }


def _load_kline_with_live_fallback(code, adjust):
    """本地无K线时按需调用银河API落盘，再重新读取；失败时保留降级原因。"""
    df = data.load_kline(code, adjust=adjust)
    if df is not None and len(df):
        return df, None
    refresh = qlive.live_kline_merge(code, days=500)
    if refresh.get("ok"):
        df = data.load_kline(code, adjust=adjust)
    return df, refresh


# ---------------------------------------------------------------------------
# app 与静态资源
# ---------------------------------------------------------------------------

@asynccontextmanager
async def _lifespan(_app):
    try:
        qfactor.load_all_factors()
    except Exception as e:  # 因子加载失败不应阻止服务启动
        print(f"[server] 启动加载因子失败: {e}", file=sys.stderr)
    yield


app = FastAPI(title="Quant System", lifespan=_lifespan)
app.mount("/static", StaticFiles(directory=str(ROOT / "webapp" / "static")), name="static")


def _include_routers():
    """自动加载 webapp/routers/*.py 中的 router（v2扩展模块的endpoint挂载点）。

    每个文件须暴露 router = fastapi.APIRouter()（路径自带/api前缀写全）。
    单个 router 加载失败只告警，不影响其他模块和主服务。
    """
    import importlib

    routers_dir = Path(__file__).parent / "routers"
    if not routers_dir.is_dir():
        return
    for p in sorted(routers_dir.glob("*.py")):
        if p.stem.startswith("_"):
            continue
        try:
            mod = importlib.import_module(f"webapp.routers.{p.stem}")
            r = getattr(mod, "router", None)
            if r is not None:
                app.include_router(r)
        except Exception as e:
            print(f"[routers] 加载 {p.name} 失败: {e}", file=sys.stderr)


_include_routers()


@app.get("/")
def index():
    return RedirectResponse("/static/index.html")


# ---------------------------------------------------------------------------
# 基础 / 行情
# ---------------------------------------------------------------------------

@app.get("/api/health")
@guarded
def api_health():
    panel_capability = _panel_capability()
    return {
        "status": "ok",
        "panel": data.panel_meta("stock"),
        "capabilities": {
            "individual_kline": True,
            "backtest": panel_capability,
        },
        "factor_count": len(qfactor.list_factors()),
    }


@app.get("/api/codes")
@guarded
def api_codes(q: str = "", kind: str = "all", limit: int = 50):
    df = _code_search_frame()
    if kind in ("stock", "etf"):
        df = df[df["type"] == kind]
    q = (q or "").strip()
    if q and len(df):
        needle = q.lower()
        code = df["code"].fillna("").astype(str).str.lower()
        name = df["name"].fillna("").astype(str).str.lower()
        initials = df["_initials"].fillna("").astype(str)
        pinyin = df["_pinyin"].fillna("").astype(str)
        mask = (
            code.str.startswith(needle)
            | name.str.contains(needle, regex=False)
            | initials.str.startswith(needle)
            | pinyin.str.startswith(needle)
        )
        df = df[mask].copy()
        if len(df):
            df["_rank"] = (
                (code.loc[df.index] == needle).astype(int) * 8
                + code.loc[df.index].str.startswith(needle).astype(int) * 4
                + name.loc[df.index].str.startswith(needle).astype(int) * 2
                + initials.loc[df.index].str.startswith(needle).astype(int)
            )
            df = df.sort_values(["_rank", "code"], ascending=[False, True])
    limit = max(1, min(int(limit), 500))
    df = df.head(limit)
    return [
        {"code": r.code, "name": r.name or "", "type": r.type}
        for r in df.itertuples(index=False)
    ]


@app.get("/api/kline/{code}")
@guarded
def api_kline(code: str, adjust: str = "qfq", limit: int = 500, indicators: str = ""):
    # 全量加载再计算指标（MA60/BOLL 等需要足够历史），最后截取尾部 limit 根
    full, refresh = _load_kline_with_live_fallback(code, adjust)
    if full is None or len(full) == 0:
        detail = (refresh or {}).get("error") or (refresh or {}).get("reason")
        content = {"error": f"标的 {code} 无K线数据"}
        if detail:
            content["live_error"] = detail
        return JSONResponse(status_code=404, content=content)
    names = [s.strip() for s in (indicators or "").split(",") if s.strip()]
    ind = qind.compute_indicators(full, names) if names else {}
    df = full.iloc[-int(limit):] if limit and int(limit) > 0 else full
    n = len(df)
    ind = {k: (v[-n:] if isinstance(v, list) else v) for k, v in ind.items()}
    return {
        "code": code,
        "name": _name_of(code),
        "dates": [d.strftime("%Y-%m-%d") for d in df.index],
        "ohlc": df[["open", "high", "low", "close"]].values.tolist(),
        "volume": df["volume"].tolist(),
        "amount": df["amount"].tolist(),
        "indicators": ind,
        "on_demand_refresh": bool(refresh and refresh.get("ok")),
    }


@app.get("/api/analysis/{code}")
@guarded
def api_analysis(code: str, lookback: int = 250, adjust: str = "qfq"):
    # adjust 需与K线图当前复权模式一致，否则缺口/压力位会画在错误价位上
    if adjust not in ("qfq", "none", "hfq"):
        adjust = "qfq"
    df, refresh = _load_kline_with_live_fallback(code, adjust)
    if df is None or len(df) == 0:
        detail = (refresh or {}).get("error") or (refresh or {}).get("reason")
        content = {"error": f"标的 {code} 无K线数据"}
        if detail:
            content["live_error"] = detail
        return JSONResponse(status_code=404, content=content)
    gaps_all = qind.detect_gaps(df, lookback=lookback)
    unfilled = [g for g in gaps_all if not g.get("filled")]
    filled = [g for g in gaps_all if g.get("filled")]
    filled = sorted(filled, key=lambda g: g.get("date", ""))[-5:]  # 最近已回补5条
    gaps = sorted(unfilled + filled, key=lambda g: g.get("date", ""))
    return {
        "code": code,
        "name": _name_of(code),
        "last_close": float(df["close"].iloc[-1]),
        "gaps": gaps,
        "levels": qind.support_resistance(df, lookback=lookback),
        "volume_profile": qind.volume_profile(df),
    }


@app.get("/api/market/overview")
@guarded
def api_market_overview():
    panel = data.get_panel("stock")
    ret = panel.returns          # 日收益宽表（date x code）
    amount = panel.amount
    close = panel.close
    as_of = str(panel.dates[-1].date())

    last_ret = ret.iloc[-1]
    valid = last_ret.dropna()
    adv = int((valid > 0).sum())
    dec = int((valid < 0).sum())
    flat = int((valid == 0).sum())
    median_ret = float(valid.median()) if len(valid) else None
    limit_up = int((valid >= 0.095).sum())
    limit_down = int((valid <= -0.095).sum())

    # 站上MA20占比：只看最近20日切片，避免全历史 rolling
    tail20 = close.tail(20)
    ma20 = tail20.mean()
    last_close = close.iloc[-1]
    ok = last_close.notna() & ma20.notna() & (tail20.notna().sum() >= 10)
    up_ma20_ratio = float((last_close[ok] > ma20[ok]).mean()) if ok.any() else None

    total_amount = float(amount.iloc[-1].sum())

    amt60 = amount.tail(60)
    ret60 = ret.tail(60)
    denom = ret60.notna().sum(axis=1).replace(0, np.nan)
    adv_ratio = ((ret60 > 0).sum(axis=1) / denom)

    last_amt = amount.iloc[-1]
    board = pd.DataFrame({"ret": last_ret, "amount": last_amt}).dropna(subset=["ret"])

    def _rows(df_sorted):
        return [
            {
                "code": c,
                "name": panel.name_of(c),
                "ret": float(row["ret"]),
                "amount": None if pd.isna(row["amount"]) else float(row["amount"]),
            }
            for c, row in df_sorted.head(20).iterrows()
        ]

    top_gainers = _rows(board.sort_values("ret", ascending=False))
    top_amount = _rows(board.dropna(subset=["amount"]).sort_values("amount", ascending=False))

    return {
        "as_of": as_of,
        "adv": adv, "dec": dec, "flat": flat,
        "median_ret": median_ret,
        "up_ma20_ratio": up_ma20_ratio,
        "limit_up_approx": limit_up,
        "limit_down_approx": limit_down,
        "total_amount": total_amount,
        "amount_series": {
            "dates": [str(d.date()) for d in amt60.index],
            "values": amt60.sum(axis=1).tolist(),
        },
        "breadth_series": {
            "dates": [str(d.date()) for d in ret60.index],
            "adv_ratio": adv_ratio.tolist(),
        },
        "top_gainers": top_gainers,
        "top_amount": top_amount,
    }


# ---------------------------------------------------------------------------
# 因子 / 回测
# ---------------------------------------------------------------------------

@app.get("/api/factors")
@guarded
def api_factors():
    return qfactor.list_factors()


@app.post("/api/factors/reload")
@guarded
def api_factors_reload():
    count = qfactor.load_all_factors(reload=True)
    # reload会清空注册表，合成因子(data/composites/*.json)需要重新挂载
    try:
        from qsys import composite as qcomp
        qcomp.load_composites()
        count = len(qfactor.list_factors())
    except Exception:
        pass
    return {"count": count}


@app.get("/api/factors/{name}/snapshot")
@guarded
def api_factor_snapshot(name: str, top: int = 50):
    panel = data.get_panel("stock")
    fdf = qfactor.compute_factor(name, panel)
    last = fdf.iloc[-1].dropna()
    top = max(1, min(int(top), 200))

    def _rows(series):
        return [
            {"code": c, "name": panel.name_of(c), "value": round(float(v), 6)}
            for c, v in series.items()
        ]

    return {
        "date": str(fdf.index[-1].date()),
        "top": _rows(last.sort_values(ascending=False).head(top)),
        "bottom": _rows(last.sort_values(ascending=True).head(top)),
    }


_backtest_lock = threading.Lock()


@app.post("/api/backtest")
@guarded
def api_backtest(payload: Optional[dict] = None):
    capability = _panel_capability()
    if not capability["available"]:
        return JSONResponse(
            status_code=503,
            content={"error": capability["reason"], "code": "PANEL_REQUIRED"},
        )
    payload = payload or {}
    factor_name = payload.get("factor")
    if not factor_name:
        return JSONResponse(status_code=500, content={"error": "缺少 factor 字段"})
    start = payload.get("start") or None
    end = payload.get("end") or None
    with _backtest_lock:  # 防并发重算
        result = qbt.run_backtest(
            factor_name,
            start=start,
            end=end,
            quantiles=int(payload.get("quantiles") or 5),
            horizon=int(payload.get("horizon") or 1),
            cost_bps=float(payload.get("cost_bps") or 0.0),
            stock_pool=payload.get("stock_pool") or "all",
        )
    return result


@app.get("/api/backtest/results")
@guarded
def api_backtest_results():
    return qbt.list_results()


@app.get("/api/backtest/results/{rid}")
@guarded
def api_backtest_result(rid: str):
    result = qbt.load_result(rid)
    if result is None:
        return JSONResponse(status_code=404, content={"error": f"回测结果 {rid} 不存在"})
    return result


# ---------------------------------------------------------------------------
# 板块强度（10分钟内存缓存，按 window 参数分键）
# ---------------------------------------------------------------------------

_sector_cache = {}
_sector_lock = threading.Lock()
SECTOR_CACHE_TTL = 600  # 秒


@app.get("/api/sectors/strength")
@guarded
def api_sector_strength(window: int = 20):
    window = int(window)
    now = time.time()
    with _sector_lock:
        hit = _sector_cache.get(window)
        if hit and now - hit[0] < SECTOR_CACHE_TTL:
            return hit[1]
    result = clean_json(qsector.sector_strength(window=window))
    with _sector_lock:
        _sector_cache[window] = (time.time(), result)
    return result


@app.get("/api/sectors/{industry_code}/members")
@guarded
def api_sector_members(industry_code: str):
    return qsector.sector_members(industry_code)


# ---------------------------------------------------------------------------
# 数据管理
# ---------------------------------------------------------------------------

@app.get("/api/data/status")
@guarded
def api_data_status():
    return {
        "kline_files": _count_files("kline"),
        "balance_files": _count_files("balance_sheet"),
        "income_files": _count_files("income"),
        "cashflow_files": _count_files("cash_flow"),
        "panel": data.panel_meta("stock"),
        "pull_running": _proc_running("pull_full_market_data.py"),
        "update_running": _proc_running("update_daily.py"),
        "industry_ready": (data.DATA_ROOT / "industry" / "constituents.parquet").exists(),
        "last_update": _read_state(),
        "log_tail": _tail_lines(PULL_LOG, 10),
    }


_update_state = {"pid": None}


@app.post("/api/data/update")
@guarded
def api_data_update(payload: Optional[dict] = None):
    payload = payload or {}
    if _proc_running("pull_full_market_data.py"):
        return {"started": False, "reason": "全量拉取进行中，请等待其完成后再更新"}
    if _proc_running("update_daily.py"):
        return {"started": False, "reason": "增量更新已在运行中"}
    missing = [k for k in REQUIRED_ENVS if not os.environ.get(k)]
    if missing:
        return {
            "started": False,
            "reason": f"缺少环境变量 {', '.join(missing)}，请先设置后重启服务再更新",
        }
    cmd = [PYTHON, str(ROOT / "scripts" / "update_daily.py")]
    if payload.get("with_financials"):
        cmd.append("--with-financials")
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    # update_daily.py 自身会写 update_daily.log；Popen 输出定向到 launch 日志捕获启动期报错
    logf = open(UPDATE_LAUNCH_LOG, "w", encoding="utf-8")
    proc = subprocess.Popen(
        cmd, cwd=str(ROOT), env=os.environ.copy(),
        stdout=logf, stderr=subprocess.STDOUT,
    )
    _update_state["pid"] = proc.pid
    return {"started": True}


@app.get("/api/data/update/log")
@guarded
def api_data_update_log(lines: int = 100):
    lines = max(1, min(int(lines), 2000))
    tail = _tail_lines(UPDATE_LOG, lines)
    if not tail:  # 脚本尚未走到自建日志（或启动即崩），退回 launch 日志
        tail = _tail_lines(UPDATE_LAUNCH_LOG, lines)
    return {"running": _proc_running("update_daily.py"), "lines": tail}


_rebuild_state = {"running": False, "error": None}
_rebuild_lock = threading.Lock()


def _rebuild_worker():
    try:
        data.build_panel(kind="stock", force=True)
        try:
            data.get_panel("stock", refresh=True)  # 刷新进程内单例
        except Exception:
            pass
        with _sector_lock:
            _sector_cache.clear()  # panel 变了，板块强度缓存作废
    except Exception as e:
        _rebuild_state["error"] = str(e)
    finally:
        _rebuild_state["running"] = False


@app.post("/api/data/rebuild-panel")
@guarded
def api_rebuild_panel():
    with _rebuild_lock:  # 全局flag防重入（双击防抖）
        if _rebuild_state["running"]:
            return {"started": False}
        _rebuild_state["running"] = True
        _rebuild_state["error"] = None
    threading.Thread(target=_rebuild_worker, daemon=True).start()
    return {"started": True}


@app.get("/api/data/rebuild-panel/status")
@guarded
def api_rebuild_panel_status():
    resp = {"running": _rebuild_state["running"], "meta": data.panel_meta("stock")}
    if _rebuild_state["error"]:
        # 字段名不能叫 error：前端 Q.api 会把含 error 字段的200响应当请求失败抛异常
        resp["last_error"] = _rebuild_state["error"]
    return resp


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, port=8088)
