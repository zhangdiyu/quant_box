#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
每日自动化流水线（ARCHITECTURE.md 第32节契约）。

串行执行六步，每步独立 try/except 记录结果并继续（不因单步失败中断）：
    ① update_daily.py 子进程增量更新行情（继承环境变量，需 AD_* 已配置）
    ② qsys.data.build_panel(force=True) 重建 Panel 宽表
    ③ qsys.screener.scan(force=True) 全市场信号扫描
    ④ qsys.review.market_review(force=True) 每日复盘
    ⑤ qsys.quality.data_quality_report(force=True) 数据质量巡检
       （quality 模块可能尚未部署：ImportError/AttributeError 时跳过该步）
    ⑥ qsys.notify.send(...) 推送摘要（情绪分/涨停数/各信号命中数/质量异常数；
       未配置 data/notify_config.json 时静默跳过）

日志：data/logs/pipeline.log
结束写 data/pipeline_status.json：
    {"last_run": "...", "ok": bool, "steps": [{"name","ok","msg","seconds"}]}

用法：
    python scripts/daily_pipeline.py                    # 完整执行
    python scripts/daily_pipeline.py --with-financials  # ①同时刷新财务报表
    python scripts/daily_pipeline.py --dry-run          # 只打印每步将执行什么，不实跑

调度：由 scripts/setup_schedule.ps1 注册 Windows 计划任务（周一至五 17:00）。
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))  # 保证从任意 cwd 都能 import qsys

# 控制台可能是 cp936/cp1252（计划任务/重定向场景），中文输出统一 UTF-8 容错
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except Exception:  # noqa: BLE001
        pass

DATA_ROOT = ROOT / "data"
LOG_DIR = DATA_ROOT / "logs"
STATUS_FILE = DATA_ROOT / "pipeline_status.json"
UPDATE_LAUNCH_LOG = LOG_DIR / "pipeline_update.launch.log"

PYTHON = sys.executable or "C:/Users/Admin/scoop/apps/python/current/python.exe"
REQUIRED_ENVS = ("AD_USERNAME", "AD_PASSWORD", "AD_HOST", "AD_PORT")

# 各信号 key → 中文名（推送摘要用，与 screener 保持一致；缺 key 时原样显示）
_SIGNAL_NAMES = {
    "vol_breakout": "放量突破", "bbi_cross_up": "站上BBI", "macd_golden": "MACD金叉",
    "near_gap": "接近缺口", "inflow_streak": "连续流入", "oversold_bounce": "超跌反弹",
    "limit_up": "涨停", "broken_limit": "炸板",
}


def get_logger():
    logger = logging.getLogger("daily_pipeline")
    logger.setLevel(logging.INFO)
    if logger.handlers:  # 防重复添加 handler
        return logger
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_DIR / "pipeline.log", encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    logger.addHandler(fh)
    logger.addHandler(sh)
    return logger


# ---------------------------------------------------------------------------
# 步骤实现：成功返回一句话 msg（str），失败抛异常；ctx 用于跨步骤传递摘要数据
# ---------------------------------------------------------------------------

def step_update(ctx, logger):
    """① update_daily.py 子进程（继承环境变量）。"""
    missing = [k for k in REQUIRED_ENVS if not os.environ.get(k)]
    if missing:
        raise RuntimeError("缺少环境变量 %s，跳过行情更新" % ", ".join(missing))
    cmd = [PYTHON, str(ROOT / "scripts" / "update_daily.py")]
    if ctx.get("with_financials"):
        cmd.append("--with-financials")
    logger.info("启动子进程：%s", " ".join(cmd))
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    with open(UPDATE_LAUNCH_LOG, "w", encoding="utf-8") as logf:
        proc = subprocess.run(
            cmd, cwd=str(ROOT), env=os.environ.copy(),
            stdout=logf, stderr=subprocess.STDOUT,
            timeout=4 * 3600,  # 单步兜底超时4小时
        )
    if proc.returncode != 0:
        raise RuntimeError(
            "update_daily.py 退出码 %s（详见 %s / data/logs/update_daily.log）"
            % (proc.returncode, UPDATE_LAUNCH_LOG.name))
    return "行情增量更新完成" + ("（含财务）" if ctx.get("with_financials") else "")


def step_build_panel(ctx, logger):
    """② 重建 Panel 宽表。"""
    from qsys import data
    meta = data.build_panel(kind="stock", force=True)
    meta = meta or {}
    ctx["panel_end"] = meta.get("end")
    return "panel 重建完成：%s 只，截至 %s" % (meta.get("n_codes", "?"), meta.get("end", "?"))


def step_screener(ctx, logger):
    """③ 全市场信号扫描。"""
    from qsys import screener
    r = screener.scan(force=True) or {}
    ctx["scan_counts"] = r.get("counts") or {}
    ctx["scan_as_of"] = r.get("as_of")
    total = sum(int(v) for v in ctx["scan_counts"].values() if v is not None)
    return "扫描完成（%s）：共 %d 个信号命中" % (r.get("as_of", "?"), total)


def step_review(ctx, logger):
    """④ 每日复盘。"""
    from qsys import review
    r = review.market_review(force=True) or {}
    senti = r.get("sentiment") or {}
    ctx["sentiment_score"] = senti.get("score")
    ctx["limit_up"] = senti.get("limit_up")
    ctx["limit_down"] = senti.get("limit_down")
    ctx["review_as_of"] = r.get("as_of")
    return "复盘完成（%s）：情绪分 %s，涨停 %s 家" % (
        r.get("as_of", "?"), senti.get("score", "?"), senti.get("limit_up", "?"))


def _count_quality_issues(report):
    """质量报告异常数启发式统计（quality 模块由并行开发，结构未知，容错）。"""
    if not isinstance(report, dict):
        return None
    n = 0
    keywords = ("anomal", "worst", "jump", "issue", "error", "abnormal")
    for key, val in report.items():
        lk = str(key).lower()
        if isinstance(val, list) and any(w in lk for w in keywords):
            n += len(val)
        elif isinstance(val, dict):
            sub = _count_quality_issues(val)
            if sub:
                n += sub
    return n


def step_quality(ctx, logger):
    """⑤ 数据质量巡检（模块未就绪时容错跳过）。"""
    try:
        from qsys import quality
        fn = quality.data_quality_report
    except (ImportError, AttributeError):
        ctx["quality_skipped"] = True
        return "质量模块未就绪，已跳过"
    report = fn(force=True) or {}
    ctx["quality_issues"] = _count_quality_issues(report)
    return "质量巡检完成：异常项约 %s 个" % (
        "-" if ctx["quality_issues"] is None else ctx["quality_issues"])


def _build_summary(ctx, steps):
    """构建推送摘要 markdown 文本。"""
    lines = []
    as_of = ctx.get("review_as_of") or ctx.get("scan_as_of") or ctx.get("panel_end") or "?"
    lines.append("**交易日**：%s" % as_of)
    lines.append("**情绪分**：%s　**涨停**：%s　**跌停**：%s" % (
        ctx.get("sentiment_score", "-"), ctx.get("limit_up", "-"), ctx.get("limit_down", "-")))
    counts = ctx.get("scan_counts") or {}
    if counts:
        parts = ["%s %s" % (_SIGNAL_NAMES.get(k, k), v) for k, v in counts.items()]
        lines.append("**信号命中**：" + "，".join(parts))
    if ctx.get("quality_skipped"):
        lines.append("**质量巡检**：模块未就绪，跳过")
    else:
        qi = ctx.get("quality_issues")
        lines.append("**质量异常数**：%s" % ("-" if qi is None else qi))
    lines.append("")
    lines.append("**步骤**：" + "　".join(
        "%s%s" % ("✓" if s["ok"] else "✗", s["name"]) for s in steps))
    fails = [s for s in steps if not s["ok"]]
    for s in fails:
        lines.append("- ✗ %s：%s" % (s["name"], s["msg"]))
    return "\n\n".join(lines)


def step_notify(ctx, logger):
    """⑥ 推送摘要（未配置渠道时静默）。"""
    from qsys import notify
    notify.write_example()  # 顺手生成示例配置模板（已存在则跳过）
    steps = ctx.get("steps") or []
    n_fail = sum(1 for s in steps if not s["ok"])
    title = "量化日报 %s%s" % (
        ctx.get("review_as_of") or ctx.get("scan_as_of") or "",
        "（%d 步失败）" % n_fail if n_fail else "")
    text = _build_summary(ctx, steps)
    res = notify.send(title, text)
    if not res.get("enabled"):
        return "未配置通知渠道（data/notify_config.json），静默跳过"
    msg = "已推送：%s" % ("、".join(res.get("sent") or []) or "无渠道成功")
    if res.get("errors"):
        msg += "；失败：" + "、".join(
            "%s(%s)" % (e.get("channel"), e.get("error")) for e in res["errors"])
        if not res.get("sent"):
            raise RuntimeError(msg)  # 全部渠道失败视为该步失败
    return msg


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

STEP_DEFS = [
    ("update_daily", "行情增量更新", step_update,
     "子进程运行 scripts/update_daily.py（需 AD_* 环境变量）"),
    ("build_panel", "重建Panel", step_build_panel,
     "qsys.data.build_panel(kind='stock', force=True)"),
    ("screener", "信号扫描", step_screener,
     "qsys.screener.scan(force=True)"),
    ("review", "每日复盘", step_review,
     "qsys.review.market_review(force=True)"),
    ("quality", "质量巡检", step_quality,
     "qsys.quality.data_quality_report(force=True)（模块未就绪则跳过）"),
    ("notify", "推送摘要", step_notify,
     "qsys.notify.send(情绪分/涨停数/信号命中数/质量异常数)"),
]


def dry_run(with_financials):
    """只打印每步将执行什么，不做任何实际操作、不写状态文件。"""
    print("=== daily_pipeline DRY-RUN（不执行任何实际操作）===")
    print("项目根：%s" % ROOT)
    print("解释器：%s" % PYTHON)
    missing = [k for k in REQUIRED_ENVS if not os.environ.get(k)]
    for i, (key, name, _fn, desc) in enumerate(STEP_DEFS, 1):
        extra = ""
        if key == "update_daily":
            if with_financials:
                desc += " + --with-financials"
            if missing:
                extra = "　[注意] 当前缺少环境变量 %s，实跑时该步会失败并继续后续步骤" % ", ".join(missing)
        print("  步骤%d %s(%s)：将执行 %s%s" % (i, name, key, desc, extra))
    print("结束后将写 %s 并记录日志到 %s" % (STATUS_FILE, LOG_DIR / "pipeline.log"))
    return 0


def run(with_financials=False):
    logger = get_logger()
    logger.info("=== 每日流水线开始（with_financials=%s）===", with_financials)
    ctx = {"with_financials": with_financials, "steps": []}
    steps = ctx["steps"]

    for key, name, fn, _desc in STEP_DEFS:
        t0 = time.time()
        try:
            msg = fn(ctx, logger)
            ok = True
        except Exception as e:  # noqa: BLE001 —— 契约：每步独立容错继续
            msg = str(e)
            ok = False
        seconds = round(time.time() - t0, 1)
        steps.append({"name": key, "ok": ok, "msg": msg, "seconds": seconds})
        logger.info("[%s] %s %s（%.1fs）：%s", "OK" if ok else "FAIL", key, name, seconds, msg)

    status = {
        "last_run": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "ok": all(s["ok"] for s in steps),
        "steps": steps,
    }
    try:
        STATUS_FILE.write_text(
            json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        logger.error("写 pipeline_status.json 失败：%s", e)
    logger.info("=== 每日流水线结束（ok=%s）===", status["ok"])
    return 0 if status["ok"] else 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="每日自动化流水线：更新→重建panel→扫描→复盘→质量→推送")
    parser.add_argument("--with-financials", action="store_true",
                        help="步骤①同时刷新财务三大报表（建议每周一次）")
    parser.add_argument("--dry-run", action="store_true",
                        help="只打印每步将执行什么，不实跑、不写状态文件")
    args = parser.parse_args()

    if args.dry_run:
        sys.exit(dry_run(args.with_financials))
    sys.exit(run(with_financials=args.with_financials))
