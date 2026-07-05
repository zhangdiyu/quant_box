# -*- coding: utf-8 -*-
"""
银河官方因子检验（ARCHITECTURE.md 第42节契约）。

用 AmazingData.factor_analysis（纯本地计算子包，不联网不登录，§40修订例外）
对本地因子宽表做官方四件套检验：IC分析 / 回归法 / 分层法 / 因子拥挤度，
并生成 HTML 报告落盘 webapp/static/reports/{factor}_{ts}.html。

设计要点：
- AmazingData 延迟 import（模块级不 import），ImportError 时函数返回
  {"ok": False, "reason": "AmazingData未安装"}，不影响服务其他部分
- 四种分析各自独立 try/except：任何一个失败只降级该分析，summary 注明成败
- 报告优先复用 ad_factor_analysis skill 自带的 report_renderer（官方示例渲染器，
  ECharts 交互报告）；skill 不可用时降级为自包含纯 HTML（表格+内联SVG小图）
"""

import importlib.util
import json
import os
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from qsys import data
from qsys import factor as qfactor

ROOT = Path(__file__).resolve().parents[1]
REPORTS_DIR = ROOT / "webapp" / "static" / "reports"

# ad_factor_analysis skill 的官方报告渲染器位置（不存在则自动降级）
SKILL_RENDERER = ROOT / Path(os.environ.get(
    "AD_FACTOR_RENDERER", "skills/ad_factor_analysis/scripts/report_renderer.py"
))

BENCHMARK_CODE = "000300.SH"  # 回归法/分层法基准：沪深300（本地指数K线）

# 拥挤度指标英文 key → 中文名（照抄 skill run_analysis.py）
CROWDING_KEY_MAP = {
    "valuation_spread": "估值价差",
    "pairwise_corr": "配对相关性",
    "return_reversal": "长期收益反转",
    "factor_volatility": "因子波动率",
    "composite_crowding": "复合拥挤度",
}


# ---------------------------------------------------------------------------
# 小工具
# ---------------------------------------------------------------------------

def _parse_date(s):
    """'20240101' / '2024-01-01' → Timestamp；空/非法返回 None。"""
    if not s:
        return None
    try:
        return pd.Timestamp(str(s).strip().replace("-", ""))
    except Exception:
        return None


def _load_skill_renderer():
    """按文件路径加载 skill 自带 report_renderer（官方示例渲染器）。失败返回 None。"""
    if not SKILL_RENDERER.exists():
        return None
    try:
        spec = importlib.util.spec_from_file_location(
            "ad_skill_report_renderer", str(SKILL_RENDERER))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return getattr(mod, "FactorAnalysisReport", None)
    except Exception as e:  # noqa: BLE001 —— skill 缺失/损坏都走降级
        print(f"[official] skill 渲染器加载失败，降级自包含HTML: {e}", file=sys.stderr)
        return None


def _rename_group_data(group_navs, group_metrics, turnover, group_keys):
    """group_0→分组1 等中文映射（照抄 skill run_analysis.py 的用法）。"""
    name_map = {f"group_{i}": f"分组{i + 1}" for i in range(len(group_keys))}
    renamed_navs = group_navs.rename(columns=name_map)
    renamed_metrics = {name_map.get(k, k): v for k, v in group_metrics.items()}
    turnover_map = {}
    for old_key, new_key in name_map.items():
        turnover_map[f"{old_key}_count"] = f"{new_key}-个数法"
        turnover_map[f"{old_key}_weight"] = f"{new_key}-权重法"
    renamed_turnover = turnover.rename(columns=turnover_map) if turnover is not None else None
    return renamed_navs, renamed_metrics, renamed_turnover, name_map


def _prepare_data(factor_name, start=None, end=None):
    """本地因子宽表 + close_adj 宽表：共同代码、区间过滤、float64。"""
    panel = data.get_panel("stock")
    fdf = qfactor.compute_factor(factor_name, panel)
    close = panel.close_adj

    d0, d1 = _parse_date(start), _parse_date(end)
    if d0 is not None:
        fdf = fdf.loc[fdf.index >= d0]
    if d1 is not None:
        fdf = fdf.loc[fdf.index <= d1]
    if len(fdf) < 30:
        raise ValueError(f"区间内因子数据不足（{len(fdf)} 天 < 30 天），请放宽区间")

    # 共同代码 + 剔除区间内全 NaN 的因子列
    common = fdf.columns.intersection(close.columns)
    fdf = fdf[common].dropna(axis=1, how="all")
    close = close.reindex(index=fdf.index, columns=fdf.columns)

    return panel, fdf.astype("float64"), close.astype("float64")


def _load_benchmark(dates):
    """本地沪深300日K → benchmark_df(columns=['close'])。缺失返回 None。"""
    try:
        from qsys import index_data
        df = index_data.load_index_kline(BENCHMARK_CODE)
        if df is None or "close" not in df.columns:
            return None
        bench = df.loc[(df.index >= dates[0]) & (df.index <= dates[-1]), ["close"]].dropna()
        return bench if len(bench) > 2 else None
    except Exception:
        return None


def _load_market_cap(panel, fdf):
    """总市值宽表（拥挤度用），与因子同形对齐。失败返回 None。"""
    try:
        from qsys import fundamental
        mc = fundamental.get_mktcap(panel)
        mc = mc.reindex(index=fdf.index, columns=fdf.columns)
        return mc if mc.notna().any().any() else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# 降级用自包含 HTML（纯表格 + 内联 SVG 折线小图，零外部依赖）
# ---------------------------------------------------------------------------

def _svg_line(series, width=760, height=140, color="#4c9aff"):
    s = pd.Series(series).astype(float).dropna()
    if len(s) < 2:
        return ""
    vals = s.values
    lo, hi = float(np.min(vals)), float(np.max(vals))
    span = (hi - lo) or 1.0
    n = len(vals)
    pts = " ".join(
        f"{(i / (n - 1) * (width - 10) + 5):.1f},{(height - 8 - (v - lo) / span * (height - 16)):.1f}"
        for i, v in enumerate(vals)
    )
    first, last = str(s.index[0])[:10], str(s.index[-1])[:10]
    return (
        f'<svg width="{width}" height="{height + 18}" style="max-width:100%;">'
        f'<polyline fill="none" stroke="{color}" stroke-width="1.5" points="{pts}"/>'
        f'<text x="5" y="{height + 13}" fill="#8b98a8" font-size="11">{first}</text>'
        f'<text x="{width - 80}" y="{height + 13}" fill="#8b98a8" font-size="11">{last}</text>'
        f"</svg>"
    )


def _html_table(df, max_rows=40):
    df = df.round(4) if df is not None else None
    if df is None or len(df) == 0:
        return "<p>（无数据）</p>"
    if len(df) > max_rows:
        df = df.tail(max_rows)
    head = "<tr><th></th>" + "".join(f"<th>{c}</th>" for c in df.columns) + "</tr>"
    rows = []
    for idx, row in df.iterrows():
        cells = "".join(f"<td>{'' if pd.isna(v) else v}</td>" for v in row)
        rows.append(f"<tr><td>{str(idx)[:19]}</td>{cells}</tr>")
    return f"<table>{head}{''.join(rows)}</table>"


def _fallback_html(title, sections):
    """sections: [(标题, html片段)]。生成自包含暗色单页 HTML。"""
    body = "".join(
        f"<section><h2>{h}</h2>{frag}</section>" for h, frag in sections
    )
    return f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>
body{{background:#0d1117;color:#b0bec5;font-family:"Segoe UI",sans-serif;
     max-width:900px;margin:0 auto;padding:24px;line-height:1.6;}}
h1{{color:#e0e6ed;font-size:22px;}} h2{{color:#4c9aff;font-size:16px;
   border-bottom:1px solid #232c38;padding-bottom:6px;margin-top:32px;}}
table{{border-collapse:collapse;font-size:12px;width:100%;overflow-x:auto;display:block;}}
th,td{{padding:5px 10px;border-bottom:1px solid #232c38;text-align:left;white-space:nowrap;}}
th{{color:#5bb1e8;}}
.meta{{color:#607d8b;font-size:12px;}}
</style></head><body>
<h1>{title}</h1>
<div class="meta">生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} ·
自包含降级模式（skill 渲染器不可用）</div>
{body}
</body></html>"""


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def run_official_report(factor_name, start=None, end=None, quantiles=5):
    """官方因子检验全流程：预处理 + IC/回归/分层/拥挤度 + HTML 报告。

    返回 {"ok": True, "factor", "report_url", "summary": {...}}；
    AmazingData 未安装 / 数据不可用等返回 {"ok": False, "reason": ...}。
    """
    # ---- ① 延迟 import（§40：factor_analysis 子包纯本地计算，允许进程内 import）
    try:
        from AmazingData.factor_analysis import (  # noqa: PLC0415
            FactorPreProcessing, IcAnalysis, RegressionAnalysis,
            StratificationAnalysis, FactorCrowdingAnalysis,
            ExtremeMethod, ScaleMethod, FillNanMethod,
        )
    except Exception as e:  # noqa: BLE001 —— ImportError/环境损坏都友好降级
        return {"ok": False, "reason": f"AmazingData未安装或不可用: {e}"}

    quantiles = max(2, min(int(quantiles or 5), 20))

    # ---- ② 本地数据：因子宽表 + close_adj 宽表
    try:
        panel, factor_raw, close = _prepare_data(factor_name, start, end)
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"数据准备失败: {e}"}

    benchmark_df = _load_benchmark(factor_raw.index)
    market_cap = _load_market_cap(panel, factor_raw)

    # ---- ③ 预处理：MAD去极值 + ZSCORE标准化 + 中位数填NaN（skill 示例参数）
    errors = {}
    try:
        fpp = FactorPreProcessing(factor_raw)
        fpp.extreme_processing({ExtremeMethod.MAD.value: {"median_multiple": 5}})
        fpp.scale_processing(ScaleMethod.Z_SCORE.value)
        fpp.fill_nan_processing(FillNanMethod.MEDIAN.value)
        factor_p = fpp.processed_data
        prep_desc = "MAD(5倍) → Z-Score → 中位数补空值"
    except Exception as e:  # noqa: BLE001 —— 预处理失败退回原始因子
        errors["preprocessing"] = str(e)
        factor_p = factor_raw
        prep_desc = f"预处理失败（{e}），使用原始因子值"

    # ---- ④ 四种分析各自独立降级
    results = {}
    summary = {
        "start": str(factor_p.index[0].date()),
        "end": str(factor_p.index[-1].date()),
        "n_dates": int(len(factor_p)),
        "n_codes": int(factor_p.shape[1]),
        "quantiles": quantiles,
        "benchmark": BENCHMARK_CODE if benchmark_df is not None else None,
    }

    # IC 分析
    try:
        ia = IcAnalysis(factor_p, factor_name, close, ic_decay=20)
        ia.cal_ic_df(method="spearmanr")
        ia.cal_ic_indicator()
        results["ic"] = ia
        col = ia.ic_result.columns[0]
        summary["ic_mean"] = float(ia.ic_result.loc["IC 均值", col])
        summary["ic_ir"] = float(ia.ic_result.loc["IC IR", col])
    except Exception as e:  # noqa: BLE001
        errors["ic"] = str(e)

    # 回归法
    try:
        ra = RegressionAnalysis(factor_p, factor_name, close, benchmark_df)
        ra.cal_factor_return()
        ra.cal_t_value_statistics()
        ra.cal_net_analysis()
        try:
            ra.cal_acf(nlags=10)
        except Exception:  # noqa: BLE001 —— ACF 为附加项，失败不算回归失败
            pass
        results["regression"] = ra
        tv = ra.factor_t_value.dropna()
        if len(tv):
            summary["regression_t"] = float(tv.abs().mean())
            summary["regression_t_sig_ratio"] = float((tv.abs() > 2).mean())
        nv = (ra.net_analysis_result or {}).get("cumprod", {})
        if nv:
            summary["regression_annual_return"] = float(nv.get("annual_return", 0))
            summary["regression_sharpe"] = float(nv.get("sharpe_ratio", 0))
    except Exception as e:  # noqa: BLE001
        errors["regression"] = str(e)

    # 分层法
    try:
        bm_series = None
        if benchmark_df is not None and len(benchmark_df):
            bm_series = benchmark_df["close"] / benchmark_df["close"].iloc[0]
        sa = StratificationAnalysis(factor_p, close, quantiles, False, bm_series)
        sa.run()
        try:
            sa._backtest.calc_signal_decay_reversal(10)  # noqa: SLF001 —— skill 官方示例用法
        except Exception:  # noqa: BLE001
            pass
        results["stratification"] = sa
        gk = list(getattr(sa, "group_keys", None) or sa.group_metrics.keys())
        if gk:
            top_m = sa.group_metrics.get(gk[0], {}) or {}
            summary["strat_top_annual_return"] = float(top_m.get("annual_return", 0))
    except Exception as e:  # noqa: BLE001
        errors["stratification"] = str(e)

    # 因子拥挤度
    crowding_series, crowding_summary = {}, pd.DataFrame()
    try:
        fca = FactorCrowdingAnalysis(factor_p, close, market_cap, quantiles, False)
        cr = fca.calc_all(60) or {}
        crowding_summary = fca.crowding_summary()
        crowding_series = {
            CROWDING_KEY_MAP.get(k, k): v
            for k, v in cr.items()
            if v is not None and len(pd.Series(v).dropna()) > 1
        }
        results["crowding"] = fca
        try:
            summary["crowding_level"] = str(fca.get_crowding_level())
        except Exception:  # noqa: BLE001
            pass
        if "复合拥挤度" in getattr(crowding_summary, "index", []):
            row = crowding_summary.loc["复合拥挤度"]
            if "历史分位" in row.index:
                summary["crowding_latest"] = float(row["历史分位"])
            elif "最新值" in row.index:
                summary["crowding_latest"] = float(row["最新值"])
    except Exception as e:  # noqa: BLE001
        errors["crowding"] = str(e)

    summary["analyses"] = {
        k: ("ok" if k in results else f"failed: {errors.get(k, '?')}")
        for k in ("ic", "regression", "stratification", "crowding")
    }
    if errors:
        summary["errors"] = errors
    if not results:
        return {"ok": False, "reason": "四种分析全部失败", "summary": summary}

    # ---- ⑤ 生成 HTML 报告
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    fname = f"{factor_name}_{ts}.html"
    out_path = REPORTS_DIR / fname
    try:
        _render_report(
            out_path, factor_name, factor_p, quantiles, prep_desc, results,
            crowding_summary, crowding_series, summary,
        )
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "reason": f"报告生成失败: {e}", "summary": summary}

    # 摘要 sidecar（历史报告下拉展示用；纯附属，失败忽略）
    try:
        (REPORTS_DIR / f"{factor_name}_{ts}.json").write_text(
            json.dumps({"factor": factor_name, "created_at": ts,
                        "summary": _jsonable(summary)}, ensure_ascii=False, indent=2),
            encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    return {
        "ok": True,
        "factor": factor_name,
        "report_url": f"/static/reports/{fname}",
        "summary": summary,
    }


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, (np.integer,)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        v = float(obj)
        return v if np.isfinite(v) else None
    return obj


def _render_report(out_path, factor_name, factor_p, quantiles, prep_desc,
                   results, crowding_summary, crowding_series, summary):
    """优先 skill 官方渲染器（ECharts 交互报告），不可用时降级自包含 HTML。"""
    ia = results.get("ic")
    ra = results.get("regression")
    sa = results.get("stratification")

    renderer_cls = _load_skill_renderer()
    title = f"{factor_name} 银河官方因子检验报告"

    desc_rows = [
        ("因子名称", factor_name),
        ("股票数量", f"{factor_p.shape[1]} 只"),
        ("测试区间", f"{summary['start']} ~ {summary['end']}（{summary['n_dates']} 个交易日）"),
        ("预处理", prep_desc),
        ("IC 方法", "Spearman 秩相关系数（ic_decay=20）"),
        ("分层数", f"{quantiles}组 (降序)"),
        ("基准", summary.get("benchmark") or "无（指数数据缺失）"),
        ("分析状态", " / ".join(f"{k}:{v if v == 'ok' else '失败'}"
                             for k, v in summary["analyses"].items())),
    ]

    if renderer_cls is not None:
        report = renderer_cls(factor_name, title)
        desc = ("<table><tr><th style='width:120px'>项目</th><th>内容</th></tr>"
                + "".join(f"<tr><td>{k}</td><td>{v}</td></tr>" for k, v in desc_rows)
                + "</table>")
        report.add_definition_section(desc)
        if ia is not None:
            report.add_ic_section(ia.ic_df, ia.ic_result,
                                  getattr(ia, "p_value_df", None))
        if ra is not None:
            report.add_regression_section(ra.factor_return, ra.factor_t_value,
                                          ra.net_analysis_result)
        if sa is not None:
            gk = list(getattr(sa, "group_keys", None) or sa.group_metrics.keys())
            navs, metrics, turnover, _ = _rename_group_data(
                sa.group_navs, sa.group_metrics, sa.turnover, gk)
            report.add_stratification_section(
                navs, metrics, turnover,
                getattr(sa, "signal_decay", None),
                getattr(sa, "signal_reversal", None),
                getattr(sa, "long_short_nav", None))
        if crowding_summary is not None and len(crowding_summary):
            report.add_crowding_section(crowding_summary, crowding_series)
        report.generate(str(out_path), open_browser=False)
        return

    # ---- 降级：自包含纯 HTML（表格 + 内联 SVG 小图）
    sections = [("因子定义", _html_table(
        pd.DataFrame(desc_rows, columns=["项目", "内容"]).set_index("项目")))]
    if ia is not None:
        frag = _html_table(ia.ic_result)
        col = ia.ic_df.columns[0]
        frag += "<h3>IC 时序（delay_1，累计）</h3>" + _svg_line(ia.ic_df[col].cumsum())
        sections.append(("IC 分析", frag))
    if ra is not None:
        frag = ""
        if "cumprod" in ra.factor_return.columns:
            frag += "<h3>因子收益复利净值</h3>" + _svg_line(
                ra.factor_return["cumprod"], color="#e8c46b")
        frag += "<h3>T 值序列（末40期）</h3>" + _html_table(
            ra.factor_t_value.to_frame("T值"))
        nv = pd.DataFrame(ra.net_analysis_result or {})
        frag += "<h3>净值绩效</h3>" + _html_table(nv)
        sections.append(("回归法分析", frag))
    if sa is not None:
        frag = "<h3>分组净值</h3>"
        for c in sa.group_navs.columns:
            frag += f"<div>{c}</div>" + _svg_line(sa.group_navs[c])
        frag += "<h3>分组绩效</h3>" + _html_table(pd.DataFrame(sa.group_metrics).T)
        sections.append(("分层法分析", frag))
    if crowding_summary is not None and len(crowding_summary):
        frag = _html_table(crowding_summary)
        for name, sr in (crowding_series or {}).items():
            frag += f"<h3>{name}</h3>" + _svg_line(sr, color="#f0a94b")
        sections.append(("因子拥挤度", frag))
    out_path.write_text(_fallback_html(title, sections), encoding="utf-8")


# ---------------------------------------------------------------------------
# 历史报告
# ---------------------------------------------------------------------------

def list_reports():
    """扫描 reports 目录 → [{file,factor,created_at,url,size,summary?}]，新的在前。"""
    if not REPORTS_DIR.is_dir():
        return []
    out = []
    for p in sorted(REPORTS_DIR.glob("*.html"),
                    key=lambda x: x.stat().st_mtime, reverse=True):
        stem = p.stem
        parts = stem.rsplit("_", 2)
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            fac, created = parts[0], f"{parts[1]}_{parts[2]}"
        else:
            fac, created = stem, ""
        item = {
            "file": p.name,
            "factor": fac,
            "created_at": created,
            "url": f"/static/reports/{p.name}",
            "size": int(p.stat().st_size),
        }
        sidecar = p.with_suffix(".json")
        if sidecar.exists():
            try:
                meta = json.loads(sidecar.read_text(encoding="utf-8"))
                s = meta.get("summary") or {}
                item["ic_mean"] = s.get("ic_mean")
                item["crowding_level"] = s.get("crowding_level")
            except Exception:  # noqa: BLE001
                pass
        out.append(item)
    return out
