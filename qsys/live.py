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
import sys
import threading
import time
import re
import uuid
from datetime import datetime
from pathlib import Path

import pandas as pd

from qsys import data

ROOT = Path(__file__).resolve().parents[1]
# 使用启动 server 的同一个解释器；避免部署目录/用户名变化后实时查询失效。
PYTHON = sys.executable
LIVE_QUERY_SCRIPT = ROOT / "scripts" / "live_query.py"
CACHE_DIR = data.DATA_ROOT / "live_cache"
REQUEST_DIR = data.DATA_ROOT / "live_requests"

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


def _pull_full_running():
    return "pull_full_market_data.py" in _get_cmdlines()


def _request_kline_from_full_pull(code, timeout=120):
    """让已登录的全量拉取进程代拉单只K线，避免第二次登录互踢。"""
    code = str(code).upper().strip()
    if not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code):
        return {"ok": False, "error": f"非法证券代码: {code}"}

    REQUEST_DIR.mkdir(parents=True, exist_ok=True)
    request_path = REQUEST_DIR / f"{code}.request.json"
    error_path = REQUEST_DIR / f"{code}.error.json"
    target = data.KLINE_DIR / f"{code}.parquet"
    try:
        error_path.unlink(missing_ok=True)
        request_path.write_text(
            json.dumps({"code": code, "requested_at": datetime.now().isoformat()}),
            encoding="utf-8",
        )
    except Exception as e:
        return {"ok": False, "error": f"写入优先拉取请求失败: {e}"}

    started = time.time()
    while time.time() - started < timeout:
        if target.exists():
            try:
                if target.stat().st_size > 0:
                    return {
                        "ok": True,
                        "delegated": True,
                        "code": code,
                        "seconds": round(time.time() - started, 2),
                    }
            except OSError:
                pass
        if error_path.exists():
            try:
                detail = json.loads(error_path.read_text(encoding="utf-8"))
                return {"ok": False, "error": detail.get("error") or "全量进程代拉失败"}
            except Exception:
                return {"ok": False, "error": "全量进程代拉失败"}
        if not _pull_full_running():
            return {"ok": False, "retry_direct": True, "error": "全量拉取进程已结束"}
        time.sleep(0.5)
    return {"ok": False, "error": f"等待全量进程代拉 {code} 超时", "queued": True}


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


def live_snapshot(codes):
    """单次子进程登录批量取当前快照，不落盘；供盘中扫描器使用。"""
    codes = [str(code).upper().strip() for code in codes if code]
    if not codes:
        return {"ok": False, "error": "实时快照代码列表为空"}
    with _lock:
        avail = live_available()
        if not avail["available"]:
            return {"ok": False, "reason": avail["reason"], "degraded": True}
        REQUEST_DIR.mkdir(parents=True, exist_ok=True)
        request_path = REQUEST_DIR / f"snapshot_{uuid.uuid4().hex}.json"
        request_path.write_text(json.dumps(codes), encoding="utf-8")
        cmd = [
            PYTHON, str(LIVE_QUERY_SCRIPT), "--mode", "snapshot",
            "--codes-file", str(request_path), "--timeout", str(INTERNAL_TIMEOUT),
        ]
        started = time.time()
        try:
            proc = subprocess.run(
                cmd, cwd=str(ROOT), capture_output=True, timeout=SUBPROCESS_TIMEOUT,
                env=os.environ.copy(),
            )
            lines = [
                line for line in (proc.stdout or b"").decode(
                    "utf-8", errors="ignore"
                ).splitlines() if line.strip()
            ]
            result = json.loads(lines[-1]) if lines else {
                "ok": False, "error": "live_query 无输出"
            }
        except subprocess.TimeoutExpired:
            result = {"ok": False, "error": f"实时快照超时(>{SUBPROCESS_TIMEOUT}s)"}
        except Exception as exc:
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            request_path.unlink(missing_ok=True)
        _last_call.update({
            "mode": "snapshot", "code": f"{len(codes)} codes",
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "ok": bool(result.get("ok")),
            "seconds": round(time.time() - started, 2),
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
        if _pull_full_running():
            delegated = _request_kline_from_full_pull(code)
            if delegated.get("ok"):
                return delegated
            if not delegated.get("retry_direct"):
                return delegated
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
    try:
        codes = data.list_codes("all")
        matched = codes[codes["code"].astype(str) == str(code)]
        kind = str(matched.iloc[0].get("type") or "") if len(matched) else ""
        if kind.lower() == "etf":
            return {
                "ok": True,
                "mode": "fundamental",
                "code": code,
                "source": "not_applicable",
                "not_applicable": True,
                "categories": {
                    "ETF说明": [
                        {
                            "name": "公司基本面",
                            "value": "ETF不适用资产负债表、利润表和现金流量表",
                            "date": "",
                        },
                        {
                            "name": "可分析数据",
                            "value": "净值/IOPV、基金份额、跟踪指数及成分股基本面",
                            "date": "",
                        },
                    ]
                },
                "n_indicators": 2,
            }
    except Exception:
        pass
    cache = _cache_path("fundamental", code, category)
    if not force:
        hit = _cache_read(cache)
        if hit is not None and any(hit.get("categories") or {}):
            return hit
        if category:  # 已有当日全量缓存时直接按类别过滤，不再打 API
            full = _cache_read(_cache_path("fundamental", code))
            if full is not None and any(full.get("categories") or {}):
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
    if result.get("ok") and any(result.get("categories") or {}):
        _cache_write(cache, result)
        return result

    # 银河实时通道被下载进程占用或请求失败时，回退本地PIT财务报表。
    try:
        from qsys import fundamental as qfund

        fields = qfund._stock_fields(code)
        labels = {
            "net_profit_ttm": "归母净利润TTM",
            "revenue_ttm": "营业收入TTM",
            "ocf_ttm": "经营现金流TTM",
            "equity": "归母净资产",
            "assets": "总资产",
            "liab": "总负债",
            "net_profit_yoy": "净利润同比",
            "revenue_yoy": "营业收入同比",
        }
        items = []
        for key, label in labels.items():
            series = fields.get(key)
            if series is None:
                continue
            valid = series.dropna()
            if len(valid) == 0:
                continue
            items.append({
                "name": label,
                "value": float(valid.iloc[-1]),
                "date": str(valid.index[-1].date()),
            })
        if items:
            return {
                "ok": True,
                "mode": "fundamental",
                "code": code,
                "source": "local_pit",
                "degraded": True,
                "live_reason": result.get("reason") or result.get("error"),
                "as_of": max(item["date"] for item in items),
                "categories": {"本地财报": items},
                "n_indicators": len(items),
            }
    except Exception:
        pass
    return result


def live_technical(code, days=250, force=False):
    """56 项技术指标最新值（当日缓存）。"""
    cache = _cache_path("technical", code)
    if not force:
        hit = _cache_read(cache)
        if hit is not None and any(hit.get("indicators") or {}):
            return hit
    result = run_live("technical", code, days=days)
    if result.get("ok") and any(result.get("indicators") or {}):
        _cache_write(cache, result)
    elif result.get("ok"):
        result = dict(result)
        result["ok"] = False
        result["reason"] = result.get("reason") or "官方技术指标计算返回空结果"
    return result
