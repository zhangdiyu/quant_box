# -*- coding: utf-8 -*-
"""
实时查询网关（ARCHITECTURE.md §40/§41）—— 本地大数据 + API 小查询混合数据层的服务端。

安全模型（实测教训：tgw 非线程安全 + 同账号并发登录互踢）：
    1. 服务进程**永不** import AmazingData / 登录：所有 API 查询封装成子进程
       （scripts/live_query.py，自己登录、用完即退）；
    2. 全局 threading.RLock 串行化所有子进程调用（同时最多 1 个）；
    3. 检测到 pull/update/pipeline/live_query 等登录脚本在运行时拒绝实时查询
       （wmic 进程守卫，复用 webapp/server.py 的检测模式）。

磁盘缓存：fundamental/technical 结果按 (mode, code, 当日) 缓存
data/live_cache/{mode}_{code}_{date}.json（带 category 时文件名追加 _{category_key}），
当日命中直接返回（force=True 绕过）；kline 不缓存。
"""

import json
import os
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import pandas as pd

from qsys import data

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "C:/Users/Admin/scoop/apps/python/current/python.exe"
LIVE_QUERY_SCRIPT = ROOT / "scripts" / "live_query.py"
CACHE_DIR = data.DATA_ROOT / "live_cache"

SUBPROCESS_TIMEOUT = 300  # 秒；fundamental 全量拉多张表较慢，留足余量
INTERNAL_TIMEOUT = 280    # live_query.py 的自我保护超时（先于外层触发，能回 JSON）

# 互踢守卫：这些脚本任一在跑就拒绝实时查询（都会 ad.login）
GUARD_KEYWORDS = (
    "pull_full_market_data.py",
    "update_daily.py",
    "pull_industry_data.py",
    "pull_flow_extras.py",
    "pull_index_data.py",
    "pull_dividend.py",
    "pull_minutes.py",
    "daily_pipeline.py",
    "live_query.py",
)

# 全局串行锁（RLock：live_kline_merge 内部再调 run_live 不自锁死）
_lock = threading.RLock()
_last_call = {"mode": None, "code": None, "at": None, "ok": None, "seconds": None}

_wmic_cache = {"ts": 0.0, "text": ""}
_wmic_lock = threading.Lock()


def _get_cmdlines():
    """全机 python 进程命令行文本（wmic，3秒内存缓存，异常容错返回空串）。
    与 webapp/server.py 同模式（qsys 不 import webapp，各自持有一份）。"""
    with _wmic_lock:
        now = time.time()
        if now - _wmic_cache["ts"] < 3:
            return _wmic_cache["text"]
        try:
            out = subprocess.run(
                ["wmic", "process", "where", "name like '%python%'", "get", "commandline"],
                capture_output=True, timeout=15,
            )
            raw = out.stdout or b""
            text = raw.replace(b"\x00", b"").decode("utf-8", errors="ignore")
        except Exception:
            text = ""
        _wmic_cache["ts"] = time.time()
        _wmic_cache["text"] = text
        return text


def live_available():
    """实时查询是否可用：AD_* 环境变量齐全 且 无登录类脚本进程在跑。"""
    missing = [k for k in ("AD_USERNAME", "AD_PASSWORD", "AD_HOST", "AD_PORT")
               if not os.environ.get(k)]
    if missing:
        return {"available": False,
                "reason": "缺少环境变量: " + ", ".join(missing) + "（服务进程需以 AD_* 启动）"}
    cmdlines = _get_cmdlines()
    running = [k for k in GUARD_KEYWORDS if k in cmdlines]
    if running:
        return {"available": False,
                "reason": "数据拉取/查询进程运行中（同账号并发登录会互踢）: " + ", ".join(running)}
    return {"available": True, "reason": ""}


def last_call_info():
    """最近一次子进程调用信息（/api/live/status 用）。"""
    return dict(_last_call)


def run_live(mode, code, **kw):
    """全局锁串行 → 子进程跑 scripts/live_query.py → 解析 stdout 最后一行 JSON。

    kw: days=N / category=xx / force 由上层缓存处理（不透传）。
    异常/超时/不可用一律返回 {"ok": False, ...}，不抛出。
    """
    with _lock:
        avail = live_available()
        if not avail["available"]:
            return {"ok": False, "reason": avail["reason"], "degraded": True}
        cmd = [PYTHON, str(LIVE_QUERY_SCRIPT), "--mode", str(mode), "--code", str(code),
               "--timeout", str(INTERNAL_TIMEOUT)]
        if kw.get("days"):
            cmd += ["--days", str(int(kw["days"]))]
        if kw.get("category"):
            cmd += ["--category", str(kw["category"])]
        t0 = time.time()
        ok = False
        try:
            proc = subprocess.run(
                cmd, cwd=str(ROOT), capture_output=True,
                timeout=SUBPROCESS_TIMEOUT, env=os.environ.copy(),
            )
            stdout = (proc.stdout or b"").decode("utf-8", errors="ignore")
            lines = [ln for ln in stdout.splitlines() if ln.strip()]
            if not lines:
                stderr_tail = (proc.stderr or b"").decode("utf-8", errors="ignore")[-2000:]
                result = {"ok": False, "error": "live_query 无输出", "stderr_tail": stderr_tail}
            else:
                try:
                    result = json.loads(lines[-1])
                except Exception:
                    result = {"ok": False, "error": "live_query stdout 非JSON",
                              "stdout_tail": stdout[-2000:]}
            ok = bool(result.get("ok"))
        except subprocess.TimeoutExpired:
            result = {"ok": False, "error": f"live_query 超时(>{SUBPROCESS_TIMEOUT}s)"}
        except Exception as e:  # noqa: BLE001
            result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        _last_call.update({
            "mode": mode, "code": code,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ok": ok, "seconds": round(time.time() - t0, 2),
        })
        return result


# ---------------------------------------------------------------------------
# kline 合并写回
# ---------------------------------------------------------------------------

def live_kline_merge(code, days=30):
    """API 实时拉近 N 日K线，与本地 data/kline/{code}.parquet 按日期去重 upsert。

    合并口径与 scripts/update_daily.py 的 upsert_kline_parquet 一致：
    concat 后 index 去重 keep="last"（live 新数据覆盖同日旧行）再 sort_index。

    backward_factor 处理：live K线不含复权因子——新增行的 factor 沿用本地最后
    已知值（ffill）。**注意**：若当日恰逢除权除息，该近似当天会偏差，需等
    update_daily.py 的每日更新用 SDK 复权因子校正（qfq 图表口径影响极小）。

    盘中实时行（rt=true，由当日快照合成）同样写回；收盘后再次刷新/每日更新
    会按日期去重覆盖为正式收盘K线。

    返回 {"ok","merged_rows","new_rows","local_last","live_last","rt_bar"}。
    """
    with _lock:  # RLock：包住 run_live + 写回，防与本模块其他调用交错写文件
        res = run_live("kline", code, days=days)
        if not res.get("ok"):
            return res
        rows = res.get("rows") or []
        if not rows:
            return {"ok": False, "error": "API 返回 0 行K线"}

        df_new = pd.DataFrame(rows)
        df_new["date"] = pd.to_datetime(df_new["date"])
        df_new = df_new.set_index("date").sort_index()
        df_new = df_new[~df_new.index.duplicated(keep="last")]
        df_new = df_new[["open", "high", "low", "close", "volume", "amount"]].astype(float)
        if df_new["volume"].notna().all():
            df_new["volume"] = df_new["volume"].astype("int64")  # 与本地 parquet dtype 一致
        df_new.insert(0, "code", code)

        path = data.DATA_ROOT / "kline" / f"{code}.parquet"
        local_last = None
        last_factor = None
        df_old = None
        if path.exists():
            try:
                df_old = pd.read_parquet(path)
                if len(df_old):
                    df_old = df_old.sort_index()
                    local_last = df_old.index[-1].strftime("%Y-%m-%d")
                    if "backward_factor" in df_old.columns:
                        s = df_old["backward_factor"].dropna()
                        if len(s):
                            last_factor = float(s.iloc[-1])
            except Exception:
                df_old = None  # 损坏/写入中：不合并旧数据，直接覆盖为新拉取的行

        # 新增行 factor 用本地最后已知值 ffill（除权日当天需等每日更新校正）
        df_new["backward_factor"] = last_factor if last_factor is not None else float("nan")

        if df_old is not None and len(df_old):
            merged = pd.concat([df_old, df_new])
            merged = merged[~merged.index.duplicated(keep="last")].sort_index()
        else:
            merged = df_new
        merged.index.name = "date"
        path.parent.mkdir(parents=True, exist_ok=True)
        merged.to_parquet(path)

        live_last = df_new.index[-1].strftime("%Y-%m-%d")
        new_rows = int((df_new.index > pd.Timestamp(local_last)).sum()) if local_last else len(df_new)
        return {
            "ok": True,
            "merged_rows": int(len(df_new)),   # 本次 upsert 的 live 行数
            "new_rows": new_rows,              # 其中晚于本地原最后日期的行数
            "local_last": local_last,          # 合并前本地最后日期
            "live_last": live_last,            # live 数据最后日期
            "rt_bar": bool(res.get("rt_bar")), # 最后一行是否为盘中快照合成
        }


# ---------------------------------------------------------------------------
# fundamental / technical 带当日磁盘缓存
# ---------------------------------------------------------------------------

# 缓存文件名用英文 key（避免中文文件名）；与 scripts/live_query.py 的映射保持一致
_FUND_CATEGORY_ALIAS = {
    "盈利能力": "profitability", "成长": "growth", "成长指标": "growth",
    "营运效率": "efficiency", "盈余质量": "earnings_quality", "安全性": "safety",
    "公司治理": "governance", "估值": "valuation", "估值指标": "valuation",
    "股东": "shareholder", "股东指标": "shareholder", "规模": "size", "规模指标": "size",
}


def _cache_path(mode, code, category=None):
    today = datetime.now().strftime("%Y%m%d")
    suffix = ""
    if category:
        key = _FUND_CATEGORY_ALIAS.get(category, str(category))
        suffix = f"_{key}"
    return CACHE_DIR / f"{mode}_{code}_{today}{suffix}.json"


def _cache_read(path):
    if not path.exists():
        return None
    try:
        obj = json.loads(path.read_text(encoding="utf-8"))
        if obj.get("ok"):
            obj["cached"] = True
            return obj
    except Exception:
        pass
    return None


def _cache_write(path, obj):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass  # 缓存写失败不影响响应


def live_fundamental(code, category=None, force=False):
    """90 项基本面指标（当日缓存）。category 支持中文（估值/盈利能力/...）或英文 key。"""
    cache = _cache_path("fundamental", code, category)
    if not force:
        hit = _cache_read(cache)
        if hit is not None:
            return hit
        if category:  # 已有当日全量缓存时直接按类别过滤，不再打 API
            full = _cache_read(_cache_path("fundamental", code))
            if full is not None:
                cats = full.get("categories") or {}
                want_key = _FUND_CATEGORY_ALIAS.get(category, str(category))
                picked = {name: items for name, items in cats.items()
                          if name == category or _FUND_CATEGORY_ALIAS.get(name) == want_key}
                if picked:
                    out = dict(full)
                    out["categories"] = picked
                    out["n_indicators"] = sum(len(v) for v in picked.values())
                    return out
    result = run_live("fundamental", code, category=category)
    if result.get("ok"):
        _cache_write(cache, result)
    return result


def live_technical(code, days=250, force=False):
    """56 项技术指标最新值（当日缓存）。"""
    cache = _cache_path("technical", code)
    if not force:
        hit = _cache_read(cache)
        if hit is not None:
            return hit
    result = run_live("technical", code, days=days)
    if result.get("ok"):
        _cache_write(cache, result)
    return result
