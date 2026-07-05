# -*- coding: utf-8 -*-
"""
实时查询子进程 CLI（ARCHITECTURE.md §41）—— 本地大数据 + API 小查询混合数据层的 API 端。

自包含：自己 ad.login（环境变量 AD_USERNAME/AD_PASSWORD/AD_HOST/AD_PORT），
用完即退。**stdout 只输出一行 JSON**——脚本启动即把 sys.stdout 重定向到 stderr，
SDK 登录/查询打印的所有噪音都进 stderr，最后经保留的真实 stdout 输出结果。

模式：
    --mode kline --code 600519.SH --days 30
        query_kline 近N个交易日 → {"ok":true,"mode":"kline","code":..,
        "rows":[{date,open,high,low,close,volume,amount}...]}
    --mode fundamental --code X [--category 估值|盈利能力|...|valuation|...]
        90 项基本面指标。优先模块化复用
        ~/.claude/skills/ad_fundamental_analysis/scripts/run_fundamental_analysis.py
        的 run_analysis（sys.path 注入后 import，捕获其打印的 JSON 转结构化）；
        复用失败降级 subprocess 跑原脚本 + 解析文本（兜底 raw 字段）。
        → {"ok":true,"mode":"fundamental","code":..,"categories":{类别名:[{name,value,date}...]}}
    --mode snapshot --codes-file data/live_requests/xxx.json
        批量当前快照 → {"ok":true,"mode":"snapshot","rows":[...]}
    --mode technical --code X [--days 250]
        同法复用 run_technical_analysis.py 的 56 指标
        → {"ok":true,"mode":"technical","code":..,"indicators":{指标名:{子字段:值}},
           "as_of":..,"categories":{类别名:[指标名...]}}

失败输出 {"ok":false,"error":"..."}，退出码恒为 0（调用方看 ok 字段）。
--timeout N 秒自我保护：到点输出超时 JSON 后 os._exit(0)。

注意：本脚本会真实登录 AmazingData（同账号并发登录互踢、tgw 非线程安全），
必须由 qsys.live 的全局锁串行调度，且确认无 pull/update/pipeline 脚本运行时才可执行。
"""

import argparse
import contextlib
import io
import json
import os
import subprocess
import sys
import threading
import traceback
from datetime import datetime, timedelta
from pathlib import Path

# ---------------------------------------------------------------------------
# stdout 保护：真实 stdout 只留给最终的一行 JSON，其余全部改道 stderr
# ---------------------------------------------------------------------------
_REAL_STDOUT = sys.stdout
try:  # 控制台可能是 gbk：结果 JSON 用 ensure_ascii，不依赖 stdout 编码
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass
sys.stdout = sys.stderr  # SDK/skill 脚本的 print 噪音全部进 stderr

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _resolve_skill_scripts(env_name, skill_name):
    """Resolve a skill script directory without machine-specific absolute paths."""
    configured = os.environ.get(env_name)
    if configured:
        path = Path(configured).expanduser()
        return path if path.is_absolute() else PROJECT_ROOT / path
    candidates = (
        PROJECT_ROOT / "skills" / skill_name / "scripts",
        PROJECT_ROOT / ".agents" / "skills" / skill_name / "scripts",
        Path.home() / ".codex" / "skills" / skill_name / "scripts",
    )
    return next((path for path in candidates if path.is_dir()), candidates[0])


FUND_SKILL_DIR = _resolve_skill_scripts(
    "AD_FUNDAMENTAL_SKILL_DIR", "ad_fundamental_analysis"
)
TECH_SKILL_DIR = _resolve_skill_scripts(
    "AD_TECHNICAL_SKILL_DIR", "ad_technical_analysis"
)

# 基本面类别：中文名 ↔ skill 脚本的英文 key
FUND_CATEGORY_ALIAS = {
    "盈利能力": "profitability",
    "成长": "growth",
    "成长指标": "growth",
    "营运效率": "efficiency",
    "盈余质量": "earnings_quality",
    "安全性": "safety",
    "公司治理": "governance",
    "估值": "valuation",
    "估值指标": "valuation",
    "股东": "shareholder",
    "股东指标": "shareholder",
    "规模": "size",
    "规模指标": "size",
}


def emit(obj):
    """向真实 stdout 输出唯一一行 JSON（ASCII 安全，免受控制台编码影响）。"""
    _REAL_STDOUT.write(json.dumps(obj, ensure_ascii=True, default=str) + "\n")
    _REAL_STDOUT.flush()


def _arm_timeout(seconds):
    """自我保护：seconds 秒后强制输出超时 JSON 并退出（0 = 不启用）。"""
    if not seconds or seconds <= 0:
        return
    def _fire():
        emit({"ok": False, "error": f"live_query internal timeout after {seconds}s"})
        os._exit(0)
    t = threading.Timer(seconds, _fire)
    t.daemon = True
    t.start()


def _check_env():
    missing = [k for k in ("AD_USERNAME", "AD_PASSWORD", "AD_HOST", "AD_PORT")
               if not os.environ.get(k)]
    if missing:
        raise RuntimeError("缺少环境变量: " + ", ".join(missing))


def _login():
    """登录 AmazingData 并返回模块对象；登录后把 ad.login 打成 no-op，
    使被复用的 skill 脚本内部的二次 ad.login 不再真的重复登录/打噪音。"""
    import AmazingData as ad
    ad.login(
        username=os.environ["AD_USERNAME"],
        password=os.environ["AD_PASSWORD"],
        host=os.environ["AD_HOST"],
        port=int(os.environ["AD_PORT"]),
    )
    ad.login = lambda *a, **k: None  # noqa: E731 —— skill 脚本 import 的是同一模块对象
    return ad


def _extract_json(text):
    """从混有噪音的文本里提取第一个可解析的 JSON dict（skill 脚本 indent=2 打印）。"""
    if not text:
        return None
    dec = json.JSONDecoder()
    idx = text.find("{")
    while idx != -1:
        try:
            obj, _ = dec.raw_decode(text[idx:])
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        idx = text.find("{", idx + 1)
    return None


def _capture_run(func, *args, **kwargs):
    """调用 skill 脚本的 run_analysis 并捕获其打印到 stdout 的 JSON。"""
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        func(*args, **kwargs)
    return _extract_json(buf.getvalue())


# ---------------------------------------------------------------------------
# kline
# ---------------------------------------------------------------------------

def do_kline(code, days):
    ad = _login()
    base = ad.BaseData()
    calendar = base.get_calendar()
    market = ad.MarketData(calendar)
    idx = max(-int(days), -len(calendar))
    begin_date, end_date = calendar[idx], calendar[-1]
    kline_dict = market.query_kline(
        code_list=[code], begin_date=begin_date, end_date=end_date,
        period=ad.constant.Period.day.value,
    )
    df = (kline_dict or {}).get(code)
    if df is None or len(df) == 0:
        return {"ok": False, "error": f"未获取到 {code} 的K线数据"}
    import pandas as pd
    df = df.copy()
    df["kline_time"] = pd.to_datetime(df["kline_time"]).dt.normalize()
    df = df.sort_values("kline_time").drop_duplicates("kline_time", keep="last")
    rows = []
    for _, r in df.iterrows():
        rows.append({
            "date": r["kline_time"].strftime("%Y-%m-%d"),
            "open": float(r["open"]), "high": float(r["high"]),
            "low": float(r["low"]), "close": float(r["close"]),
            "volume": int(r["volume"]) if pd.notna(r["volume"]) else None,
            "amount": float(r["amount"]) if "amount" in df.columns and pd.notna(r["amount"]) else None,
        })
    # 盘中增强：历史K线服务可能只到昨日 → 用当日最后一条快照合成实时K线(rt=true)。
    # 快照失败/为空静默跳过（收盘后 kline 自然含当日数据）。
    rt_bar = False
    today_str = datetime.now().strftime("%Y-%m-%d")
    if not rows or rows[-1]["date"] != today_str:
        try:
            today_int = int(datetime.now().strftime("%Y%m%d"))
            snap_dict = market.query_snapshot(
                code_list=[code], begin_date=today_int, end_date=today_int)
            sdf = (snap_dict or {}).get(code)
            if sdf is not None and len(sdf) > 0:
                s = sdf.iloc[-1]
                last_price = float(s.get("last") or 0)
                if last_price > 0:
                    rows.append({
                        "date": today_str,
                        "open": float(s.get("open") or last_price),
                        "high": float(s.get("high") or last_price),
                        "low": float(s.get("low") or last_price),
                        "close": last_price,
                        "volume": int(s["volume"]) if pd.notna(s.get("volume")) else None,
                        "amount": float(s["amount"]) if pd.notna(s.get("amount")) else None,
                        "rt": True,  # 盘中实时合成，未收盘
                    })
                    rt_bar = True
        except Exception as e:
            print(f"[live_query] 当日快照合成失败(忽略): {e}", file=sys.stderr)
    return {"ok": True, "mode": "kline", "code": code, "rows": rows, "rt_bar": rt_bar}


def do_snapshot(codes_file):
    """单次登录批量获取全市场最新快照，仅返回实时扫描需要的字段。"""
    import pandas as pd

    path = Path(codes_file)
    codes = json.loads(path.read_text(encoding="utf-8"))
    codes = [str(code).upper().strip() for code in codes if code]
    if not codes:
        return {"ok": False, "error": "实时快照代码列表为空"}
    ad = _login()
    base = ad.BaseData()
    market = ad.MarketData(base.get_calendar())
    today = int(datetime.now().strftime("%Y%m%d"))
    rows = []
    # 控制单次请求大小；同一登录会话内串行查询，不会互踢。
    for start in range(0, len(codes), 500):
        batch = codes[start:start + 500]
        result = market.query_snapshot(
            code_list=batch, begin_date=today, end_date=today
        ) or {}
        for code in batch:
            frame = result.get(code)
            if frame is None or len(frame) == 0:
                continue
            item = frame.iloc[-1]
            last = pd.to_numeric(item.get("last"), errors="coerce")
            if not pd.notna(last) or float(last) <= 0:
                continue

            def number(name, default=None):
                value = pd.to_numeric(item.get(name), errors="coerce")
                return float(value) if pd.notna(value) else default

            rows.append({
                "code": code,
                "open": number("open", float(last)),
                "high": number("high", float(last)),
                "low": number("low", float(last)),
                "close": float(last),
                "volume": number("volume"),
                "amount": number("amount"),
            })
    return {
        "ok": True,
        "mode": "snapshot",
        "as_of": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "rows": rows,
        "requested": len(codes),
    }


# ---------------------------------------------------------------------------
# fundamental —— 模块化复用 run_fundamental_analysis.run_analysis
# ---------------------------------------------------------------------------

def _fund_transform(raw, code):
    """skill 输出 {"categories":{key:{"name","latest_values","latest_period"/"latest_date"}}}
    → 契约 {"categories":{类别名:[{name,value,date}...]}}"""
    if raw is None:
        return None
    if "error" in raw and "categories" not in raw:
        return {"ok": False, "error": str(raw.get("error"))}
    cats = {}
    errors = {}
    for key, cat in (raw.get("categories") or {}).items():
        cname = cat.get("name") or key
        if "error" in cat:
            errors[cname] = str(cat["error"])
            continue
        date = cat.get("latest_period") or cat.get("latest_date")
        items = [{"name": k, "value": v, "date": date}
                 for k, v in (cat.get("latest_values") or {}).items() if k != "code"]
        cats[cname] = items
    out = {"ok": True, "mode": "fundamental", "code": code,
           "as_of": raw.get("analysis_date"), "categories": cats,
           "n_indicators": sum(len(v) for v in cats.values())}
    if errors:
        out["category_errors"] = errors
    return out


def do_fundamental(code, category, begin, end):
    cat_key = None
    if category:
        cat_key = FUND_CATEGORY_ALIAS.get(category, category)
    # --- 优先：模块化复用 ---
    try:
        _check_env()
        _login()
        sys.path.insert(0, str(FUND_SKILL_DIR))
        import run_fundamental_analysis as rfa  # noqa: E402
        raw = _capture_run(rfa.run_analysis, code, begin, end,
                           category=cat_key or "all")
        result = _fund_transform(raw, code)
        if result is not None:
            result.setdefault("reuse", "module")
            return result
        raise RuntimeError("模块化复用未产出可解析 JSON")
    except Exception as e:
        print(f"[live_query] fundamental 模块化复用失败，降级 subprocess: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
    # --- 降级：subprocess 跑原脚本 + 解析文本 ---
    cmd = [sys.executable, str(FUND_SKILL_DIR / "run_fundamental_analysis.py"), code,
           "--begin", str(begin), "--end", str(end)]
    if cat_key:
        cmd += ["--category", str(cat_key)]
    proc = subprocess.run(cmd, capture_output=True, timeout=600, env=os.environ.copy())
    text = (proc.stdout or b"").decode("utf-8", errors="ignore")
    raw = _extract_json(text)
    result = _fund_transform(raw, code)
    if result is not None:
        result.setdefault("reuse", "subprocess")
        return result
    return {"ok": True, "mode": "fundamental", "code": code, "categories": {},
            "reuse": "subprocess-raw", "raw": text[-20000:],
            "note": "原脚本输出无法结构化，raw为其stdout尾部"}


# ---------------------------------------------------------------------------
# technical —— 模块化复用 run_technical_analysis.run_analysis
# ---------------------------------------------------------------------------

def _tech_transform(raw, code):
    """skill 输出 categories:{key:{"name","indicators":[{"name","values"}]}}
    → 契约 indicators:{指标名:{子字段:值}} + categories 分组辅助字段"""
    if raw is None:
        return None
    if "error" in raw and "categories" not in raw:
        return {"ok": False, "error": str(raw.get("error"))}
    indicators = {}
    grouping = {}
    errors = {}
    for _key, cat in (raw.get("categories") or {}).items():
        cname = cat.get("name") or _key
        names = []
        for ind in cat.get("indicators") or []:
            iname = ind.get("name")
            if not iname:
                continue
            if ind.get("error"):
                errors[iname] = str(ind["error"])
                continue
            vals = ind.get("values") or {}
            indicators[iname] = vals
            names.append(iname)
        grouping[cname] = names
    as_of = str(raw.get("date") or "")[:10]
    out = {"ok": True, "mode": "technical", "code": code,
           "indicators": indicators, "as_of": as_of,
           "categories": grouping, "price": raw.get("price"),
           "n_indicators": len(indicators)}
    if errors:
        out["indicator_errors"] = errors
    return out


def do_technical(code, days, begin=None, end=None):
    if end is None:
        end = int(datetime.now().strftime("%Y%m%d"))
    if begin is None:
        # 交易日→自然日粗略换算（x1.7 + 缓冲），保证足够的指标预热窗口
        begin = int((datetime.now() - timedelta(days=int(days * 1.7) + 40)).strftime("%Y%m%d"))
    # --- 优先：模块化复用 ---
    try:
        _check_env()
        _login()
        sys.path.insert(0, str(TECH_SKILL_DIR))
        import run_technical_analysis as rta  # noqa: E402
        raw = _capture_run(rta.run_analysis, code, begin, end, None, None)
        result = _tech_transform(raw, code)
        if result is not None:
            result.setdefault("reuse", "module")
            return result
        raise RuntimeError("模块化复用未产出可解析 JSON")
    except Exception as e:
        print(f"[live_query] technical 模块化复用失败，降级 subprocess: {e}", file=sys.stderr)
        traceback.print_exc(file=sys.stderr)
    # --- 降级：subprocess 跑原脚本 + 解析文本 ---
    cmd = [sys.executable, str(TECH_SKILL_DIR / "run_technical_analysis.py"), code,
           "--begin", str(begin), "--end", str(end)]
    proc = subprocess.run(cmd, capture_output=True, timeout=600, env=os.environ.copy())
    text = (proc.stdout or b"").decode("utf-8", errors="ignore")
    raw = _extract_json(text)
    result = _tech_transform(raw, code)
    if result is not None:
        result.setdefault("reuse", "subprocess")
        return result
    return {"ok": True, "mode": "technical", "code": code, "indicators": {},
            "reuse": "subprocess-raw", "raw": text[-20000:],
            "note": "原脚本输出无法结构化，raw为其stdout尾部"}


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="AmazingData 实时小查询子进程")
    parser.add_argument("--mode", required=True,
                        choices=["kline", "snapshot", "fundamental", "technical"])
    parser.add_argument("--code", required=False, help="如 600519.SH")
    parser.add_argument("--codes-file", required=False,
                        help="snapshot模式的代码JSON文件")
    parser.add_argument("--days", type=int, default=None,
                        help="kline: 近N交易日(默认30)；technical: 指标窗口(默认250)")
    parser.add_argument("--category", type=str, default=None, help="fundamental 类别(中文或英文key)")
    parser.add_argument("--begin", type=int, default=None, help="fundamental K线开始日期(默认20200101)")
    parser.add_argument("--end", type=int, default=None, help="结束日期(默认今天)")
    parser.add_argument("--timeout", type=int, default=0, help="内部自我超时秒数(0=不启用)")
    args = parser.parse_args()

    _arm_timeout(args.timeout)
    try:
        _check_env()
        if args.mode == "kline":
            if not args.code:
                raise ValueError("kline模式缺少 --code")
            result = do_kline(args.code, args.days or 30)
        elif args.mode == "snapshot":
            if not args.codes_file:
                raise ValueError("snapshot模式缺少 --codes-file")
            result = do_snapshot(args.codes_file)
        elif args.mode == "fundamental":
            if not args.code:
                raise ValueError("fundamental模式缺少 --code")
            begin = args.begin or 20200101
            end = args.end or int(datetime.now().strftime("%Y%m%d"))
            result = do_fundamental(args.code, args.category, begin, end)
        else:
            result = do_technical(args.code, args.days or 250, args.begin, args.end)
    except Exception as e:
        traceback.print_exc(file=sys.stderr)
        result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    emit(result)


if __name__ == "__main__":
    main()
