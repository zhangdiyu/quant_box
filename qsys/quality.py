# -*- coding: utf-8 -*-
"""
数据质量巡检（ARCHITECTURE.md 第27节）。

data_quality_report(force=False) -> dict 巡检项：
    - panel 最新日期 / 构建时间
    - 逐股缺日率：对比全市场交易日（panel.dates），在每只股票 [首个有效日, 末个
      有效日] 窗口内统计缺失比例（停牌/数据缺口），输出最差10只清单
    - 复权因子日跳变异常：factor / 前日factor 变动幅度超过±50% 的 (code, date) 清单
    - 最新交易日零成交占比：当日有收盘价但 volume/amount 为0或缺失的股票占比
    - 财务文件覆盖率：balance_sheet/income/cash_flow 目录文件数 / 股票总数

结果缓存 data/quality_report.json：panel 未重建（end/built_at 不变）且非 force
时直接返回缓存。panel 读取失败等60秒重试一次（v4 §36）。
"""

import json
import time
from datetime import datetime

import numpy as np
import pandas as pd

from qsys import data

REPORT_PATH = data.DATA_ROOT / "quality_report.json"

N_WORST = 10          # 缺日率最差清单条数
MAX_JUMP_ITEMS = 50   # 复权因子跳变清单最多输出条数
JUMP_THRESHOLD = 0.5  # 日跳变幅度阈值（±50%）


def _get_panel_retry():
    """读 panel，失败等60秒重试一次再抛错（全量重建期间可能短暂不可读）。"""
    try:
        return data.get_panel("stock")
    except Exception:
        time.sleep(60)
        return data.get_panel("stock", refresh=True)


def _load_cached():
    if not REPORT_PATH.exists():
        return None
    try:
        return json.loads(REPORT_PATH.read_text(encoding="utf-8"))
    except Exception:
        return None


def _missing_rate_section(panel):
    """逐股缺日率：每只股票在 [首个有效日, 末个有效日] 窗口内缺失占比。"""
    notna = panel.close.notna().to_numpy()
    n_dates, n_codes = notna.shape
    codes = panel.codes

    has_any = notna.any(axis=0)
    first_idx = notna.argmax(axis=0)                       # 首个有效日位置
    last_idx = n_dates - 1 - notna[::-1].argmax(axis=0)    # 末个有效日位置
    valid_days = notna.sum(axis=0)
    window = last_idx - first_idx + 1
    with np.errstate(divide="ignore", invalid="ignore"):
        miss_ratio = np.where(has_any & (window > 0), 1.0 - valid_days / window, np.nan)

    order = np.argsort(-np.nan_to_num(miss_ratio, nan=-1.0))
    worst = []
    dates = panel.dates
    for j in order[:N_WORST]:
        if not has_any[j] or not np.isfinite(miss_ratio[j]):
            continue
        code = codes[j]
        worst.append({
            "code": code,
            "name": panel.name_of(code),
            "missing_ratio": round(float(miss_ratio[j]), 4),
            "n_missing": int(window[j] - valid_days[j]),
            "window_days": int(window[j]),
            "first_date": str(dates[first_idx[j]].date()),
            "last_date": str(dates[last_idx[j]].date()),
        })
    valid_mask = has_any & np.isfinite(miss_ratio)
    return {
        "n_codes_checked": int(valid_mask.sum()),
        "mean_missing_ratio": round(float(np.nanmean(miss_ratio[valid_mask])), 4)
        if valid_mask.any() else None,
        "worst": worst,
    }


def _factor_jump_section(panel):
    """复权因子日跳变 >±50% 的异常清单（正常复权因子应平滑单调）。"""
    fac = panel.factor
    ratio = fac / fac.shift(1)
    jump = (ratio > 1 + JUMP_THRESHOLD) | (ratio < 1 - JUMP_THRESHOLD)
    jump &= fac.notna() & fac.shift(1).notna()

    idx = np.argwhere(jump.to_numpy())
    items = []
    dates, codes = panel.dates, panel.codes
    # 按日期倒序取最近的异常
    for i, j in sorted(idx.tolist(), key=lambda x: -x[0])[:MAX_JUMP_ITEMS]:
        code = codes[j]
        prev = float(fac.iat[i - 1, j])
        curr = float(fac.iat[i, j])
        items.append({
            "code": code,
            "name": panel.name_of(code),
            "date": str(dates[i].date()),
            "prev_factor": round(prev, 6),
            "curr_factor": round(curr, 6),
            "ratio": round(curr / prev, 4) if prev else None,
        })
    return {"count": int(len(idx)), "items": items}


def _latest_day_section(panel):
    """最新交易日活跃度：无数据家数、零成交占比。"""
    last_close = panel.close.iloc[-1]
    last_vol = panel.volume.iloc[-1]
    last_amt = panel.amount.iloc[-1]

    active = last_close.notna()
    n_active = int(active.sum())
    zero = active & (
        last_vol.isna() | (last_vol <= 0) | last_amt.isna() | (last_amt <= 0)
    )
    n_zero = int(zero.sum())
    return {
        "date": str(panel.dates[-1].date()),
        "n_codes": int(len(panel.codes)),
        "n_active": n_active,
        "n_no_data": int(len(panel.codes) - n_active),
        "zero_volume": n_zero,
        "zero_volume_ratio": round(n_zero / n_active, 4) if n_active else None,
    }


def _financial_coverage_section():
    """财务文件覆盖率：三大报表目录 parquet 文件数 / 股票总数。"""
    codes_df = data.list_codes("stock")
    n_stocks = int(len(codes_df))
    out = {"n_stocks": n_stocks}
    for name in ("balance_sheet", "income", "cash_flow"):
        d = data.DATA_ROOT / name
        n_files = len(list(d.glob("*.parquet"))) if d.is_dir() else 0
        out[name] = {
            "files": n_files,
            "ratio": round(n_files / n_stocks, 4) if n_stocks else None,
        }
    return out


def _build_issues(report):
    """汇总异常提示（前端红色展示用）。"""
    issues = []
    latest = report["latest"]
    if latest["zero_volume_ratio"] is not None and latest["zero_volume_ratio"] > 0.05:
        issues.append(
            f"最新日零成交占比 {latest['zero_volume_ratio']:.1%}（>5%），疑似数据不完整"
        )
    if report["factor_jumps"]["count"] > 0:
        issues.append(f"复权因子日跳变超±50% 共 {report['factor_jumps']['count']} 处")
    miss = report["missing"]
    if miss["worst"] and miss["worst"][0]["missing_ratio"] > 0.5:
        issues.append(
            f"存在缺日率>50%的股票（最差 {miss['worst'][0]['code']} "
            f"{miss['worst'][0]['missing_ratio']:.1%}）"
        )
    fin = report["financial_coverage"]
    for name in ("balance_sheet", "income", "cash_flow"):
        ratio = fin[name]["ratio"]
        if ratio is not None and ratio < 0.8:
            issues.append(f"{name} 财务文件覆盖率仅 {ratio:.1%}")
    try:
        end = pd.to_datetime(str(report["as_of"]))
        lag = (pd.Timestamp.now().normalize() - end).days
        if lag > 7:
            issues.append(f"panel 最新日期 {report['as_of']} 距今已 {lag} 天，数据可能未更新")
    except Exception:
        pass
    return issues


def data_quality_report(force=False):
    """数据质量巡检报告。缓存 data/quality_report.json，panel 未重建时直接命中。"""
    meta = data.panel_meta("stock") or {}
    if not force:
        cached = _load_cached()
        if (
            cached
            and cached.get("panel", {}).get("end") == meta.get("end")
            and cached.get("panel", {}).get("built_at") == meta.get("built_at")
        ):
            cached["from_cache"] = True
            return cached

    panel = _get_panel_retry()
    meta = data.panel_meta("stock") or {}

    report = {
        "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "as_of": str(panel.dates[-1].date()),
        "trading_days": int(len(panel.dates)),
        "panel": {
            "built_at": meta.get("built_at"),
            "n_codes": meta.get("n_codes"),
            "start": meta.get("start"),
            "end": meta.get("end"),
        },
        "missing": _missing_rate_section(panel),
        "factor_jumps": _factor_jump_section(panel),
        "latest": _latest_day_section(panel),
        "financial_coverage": _financial_coverage_section(),
    }
    report["issues"] = _build_issues(report)
    report["from_cache"] = False

    try:
        REPORT_PATH.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except Exception:
        pass  # 缓存写失败不影响返回
    return report
