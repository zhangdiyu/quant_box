# -*- coding: utf-8 -*-
"""龙虎榜/大宗/两融数据读取层（ARCHITECTURE.md 第17节）。

数据由 scripts/pull_flow_extras.py 生成，列名结构未知（原样落盘），
这里对日期列/代码列做启发式识别，识别失败时退化为返回原始记录列表。
文件缺失/损坏一律容错：返回 [] / False，不抛异常。
"""

import os
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parents[1]
_data_path = Path(os.environ.get("AD_OUTPUT_DIR", "data"))
DATA_ROOT = _data_path if _data_path.is_absolute() else PROJECT_ROOT / _data_path
EXTRAS_DIR = DATA_ROOT / "extras"

_FILES = {
    "lhb": EXTRAS_DIR / "long_hu_bang.parquet",
    "block": EXTRAS_DIR / "block_trading.parquet",
    "margin": EXTRAS_DIR / "margin_summary.parquet",
}

# 进程内缓存：{key: (mtime, DataFrame)}，文件更新后自动失效
_cache = {}


def _load(key):
    """读对应 parquet，文件缺失/损坏返回 None；按 mtime 缓存。"""
    path = _FILES.get(key)
    if path is None or not path.exists():
        return None
    try:
        mtime = path.stat().st_mtime
        hit = _cache.get(key)
        if hit is not None and hit[0] == mtime:
            return hit[1]
        df = pd.read_parquet(path)
        _cache[key] = (mtime, df)
        return df
    except Exception:
        return None


def _find_date_col(df):
    """启发式找日期列：列名含 DATE/TRADE 且值能 to_datetime。"""
    named = [c for c in df.columns if "DATE" in str(c).upper()]
    named += [c for c in df.columns if "TRADE" in str(c).upper() and c not in named]
    for c in named:
        if _parse_dates(df[c]) is not None:
            return c
    return None


def _parse_dates(s):
    """整列转 datetime；兼容 '20240101' / '2024-01-01' / 数值型；失败返回 None。"""
    try:
        sample = s.dropna()
        if len(sample) == 0:
            return None
        vals = s.astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
        # 8位纯数字（20240101）需显式 format，避免被当作纳秒时间戳
        if vals.str.fullmatch(r"\d{8}").mean() > 0.9:
            out = pd.to_datetime(vals, format="%Y%m%d", errors="coerce")
        else:
            out = pd.to_datetime(vals, errors="coerce")
        if out.notna().mean() < 0.5:
            return None
        return out.dt.normalize()
    except Exception:
        return None


def _find_code_col(df):
    """启发式找证券代码列：列名含 CODE（优先 MARKET_CODE / code）。"""
    cols = list(df.columns)
    for pref in ("MARKET_CODE", "code", "CODE", "SECURITY_CODE", "STOCK_CODE"):
        if pref in cols:
            return pref
    for c in cols:
        if "CODE" in str(c).upper():
            return c
    return None


def _records(df, limit=None):
    """DataFrame -> list[dict]；Timestamp 转 'YYYY-MM-DD' 字符串，NaN 保留由路由层清洗。"""
    if df is None or len(df) == 0:
        return []
    if limit is not None:
        df = df.head(int(limit))
    df = df.copy()
    for c in df.columns:
        if pd.api.types.is_datetime64_any_dtype(df[c]):
            df[c] = df[c].dt.strftime("%Y-%m-%d")
    return df.to_dict("records")


def _norm_date(date):
    """入参日期归一化成 Timestamp；失败返回 None。（先str再to_datetime，v1教训）"""
    if date is None:
        return None
    try:
        return pd.to_datetime(str(date)).normalize()
    except Exception:
        return None


def lhb_by_date(date=None, limit=100):
    """某交易日的龙虎榜记录；date=None 取数据中最新一天；无数据/识别失败容错。"""
    try:
        df = _load("lhb")
        if df is None or len(df) == 0:
            return []
        date_col = _find_date_col(df)
        if date_col is None:
            # 日期列识别失败：退化为返回原始记录
            return _records(df, limit)
        dates = _parse_dates(df[date_col])
        if dates is None:
            return _records(df, limit)
        target = _norm_date(date)
        if target is None:
            target = dates.max()
        sub = df[dates == target]
        return _records(sub, limit)
    except Exception:
        return []


def lhb_by_code(code, limit=20):
    """某只股票的龙虎榜历史记录（按日期降序）；识别失败退化为原始记录。"""
    try:
        df = _load("lhb")
        if df is None or len(df) == 0:
            return []
        code_col = _find_code_col(df)
        if code_col is None:
            return _records(df, limit)
        sub = df[df[code_col].astype(str).str.strip() == str(code).strip()]
        date_col = _find_date_col(sub) if len(sub) else None
        if date_col is not None:
            dates = _parse_dates(sub[date_col])
            if dates is not None:
                sub = sub.assign(_d=dates.values).sort_values("_d", ascending=False).drop(columns="_d")
        return _records(sub, limit)
    except Exception:
        return []


def margin_summary_recent(code, days=60):
    """近 days 日的两融汇总（按日期升序）。

    get_margin_summary 可能是全市场按日汇总（无代码列）——此时忽略 code 参数，
    直接返回全市场近 days 日；有代码列则先按 code 过滤。
    """
    try:
        df = _load("margin")
        if df is None or len(df) == 0:
            return []
        code_col = _find_code_col(df)
        if code_col is not None:
            df = df[df[code_col].astype(str).str.strip() == str(code).strip()]
            if len(df) == 0:
                return []
        date_col = _find_date_col(df)
        if date_col is None:
            return _records(df, days)
        dates = _parse_dates(df[date_col])
        if dates is None:
            return _records(df, days)
        df = df.assign(_d=dates.values).sort_values("_d").drop(columns="_d")
        return _records(df.tail(int(days)))
    except Exception:
        return []


def extras_ready():
    """三类数据文件是否已就绪：{"lhb":bool,"block":bool,"margin":bool}。"""
    out = {}
    for key, path in _FILES.items():
        try:
            out[key] = bool(path.exists() and path.stat().st_size > 0)
        except Exception:
            out[key] = False
    return out
