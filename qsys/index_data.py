# -*- coding: utf-8 -*-
"""
指数数据层：读取 scripts/pull_index_data.py 落盘的指数日K，提供基准收益序列。

数据布局：data/index/{code}.parquet（index=date，columns 含 close 等，同个股K线结构）
指数数据未拉取时所有函数优雅回退（返回 None 或全市场等权），不阻塞回测。
"""

import pandas as pd

from qsys import data

INDEX_DIR = data.DATA_ROOT / "index"
CONSTITUENTS_PATH = INDEX_DIR / "constituents.parquet"

# 常用基准（拉取脚本至少要覆盖这些）
COMMON_BENCHMARKS = {
    "000300.SH": "沪深300",
    "000905.SH": "中证500",
    "000852.SH": "中证1000",
    "000001.SH": "上证指数",
    "399006.SZ": "创业板指",
    "899050.BJ": "北证50",
}


def list_available():
    """已落盘的指数列表 [{code,name}]。目录不存在返回[]。"""
    if not INDEX_DIR.is_dir():
        return []
    out = []
    for p in sorted(INDEX_DIR.glob("*.parquet")):
        code = p.stem
        out.append({"code": code, "name": COMMON_BENCHMARKS.get(code, code)})
    return out


def load_index_kline(code, limit=None):
    """读单个指数日K。缺失/损坏返回 None。"""
    path = INDEX_DIR / f"{code}.parquet"
    if not path.exists():
        return None
    try:
        df = pd.read_parquet(path).sort_index()
    except Exception:
        return None
    if limit:
        df = df.iloc[-int(limit):]
    return df


def constituent_mask(index_code, dates, codes):
    """按 in_date/out_date 生成历史指数成分掩码（date×code）。

    缺少本地成分文件或指定指数无记录时明确报错，避免静默退回全市场。
    """
    index_code = str(index_code or "").strip()
    if not index_code or index_code == "all":
        return pd.DataFrame(True, index=dates, columns=codes)
    if not CONSTITUENTS_PATH.exists():
        raise ValueError(
            "指数成分数据未就绪，请先运行 scripts/pull_index_data.py"
        )
    try:
        frame = pd.read_parquet(CONSTITUENTS_PATH)
    except Exception as exc:
        raise ValueError(f"指数成分数据读取失败: {exc}") from exc
    required = {"index_code", "code", "in_date", "out_date"}
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"指数成分数据缺少字段: {sorted(missing)}")
    members = frame[frame["index_code"].astype(str) == index_code].copy()
    if members.empty:
        raise ValueError(f"指数 {index_code} 没有本地成分记录")

    dates = pd.DatetimeIndex(dates)
    codes = pd.Index(codes)
    mask = pd.DataFrame(False, index=dates, columns=codes)
    for row in members.itertuples(index=False):
        code = str(row.code)
        if code not in mask.columns:
            continue
        start = pd.to_datetime(row.in_date, errors="coerce")
        end = pd.to_datetime(row.out_date, errors="coerce")
        active = pd.Series(True, index=dates)
        if pd.notna(start):
            active &= dates >= start
        if pd.notna(end):
            active &= dates < end
        mask.loc[active.to_numpy(), code] = True
    return mask


def benchmark_returns(benchmark="equal", panel=None):
    """基准日收益 Series（index=date）与显示名。

    benchmark="equal" → 全市场等权（panel.returns 行均值）；
    否则视为指数代码，读本地指数K线的 close pct_change；
    指数数据缺失时回退等权并在名称上注明。
    返回 (ret_series, label)
    """
    if benchmark and benchmark != "equal":
        df = load_index_kline(str(benchmark))
        if df is not None and "close" in df.columns and len(df) > 2:
            ret = df["close"].pct_change()
            label = COMMON_BENCHMARKS.get(str(benchmark), str(benchmark))
            return ret, label
        # 回退
        if panel is None:
            panel = data.get_panel("stock")
        return panel.returns.mean(axis=1), f"等权基准(指数{benchmark}数据缺失)"
    if panel is None:
        panel = data.get_panel("stock")
    return panel.returns.mean(axis=1), "等权基准(全市场)"
