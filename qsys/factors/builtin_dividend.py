# -*- coding: utf-8 -*-
"""
内置股息率因子（ARCHITECTURE.md 第27节）。

依赖 data/extras/dividend.parquet（由 scripts/pull_dividend.py 拉取）：
文件不存在或列名无法适配时，div_yield_12m 返回与 panel 对齐的全 NaN 宽表
（因子仍正常注册、compute 不报错）。

口径：
    - 每股现金分红优先取税前（DVD_PER_SHARE_PRE_TAX_CASH），列名启发式适配
    - 生效日优先 除权除息日(DATE_EX) > 股权登记日(DATE_EQY_RECORD) > 公告日(ANN_DATE)
      —— 只在生效日当天及之后计入，防未来函数（分红预案公布前不可见）
    - div_yield_12m = 近12个月（365自然日）每股现金分红合计 / 当日原始收盘价
      （每股分红与未复权价同口径；送转股导致的口径漂移忽略不计）
"""

import numpy as np
import pandas as pd

from qsys import data
from qsys.factor import factor

DIVIDEND_PATH = data.DATA_ROOT / "extras" / "dividend.parquet"

# 列名启发式候选（接口文档字段优先，冗余覆盖大小写变体）
CODE_CANDIDATES = ["MARKET_CODE", "SECURITY_CODE", "STOCK_CODE", "CODE", "code"]
DPS_CANDIDATES = [
    "DVD_PER_SHARE_PRE_TAX_CASH", "DVD_PER_SHARE_AFTER_TAX_CASH",
    "DVD_PER_SHARE_CASH", "CASH_DVD_PER_SHARE", "dvd_per_share_pre_tax_cash",
]
DATE_CANDIDATES = [
    "DATE_EX", "DATE_EQY_RECORD", "DATE_DVD_ANN", "ANN_DATE",
    "date_ex", "ann_date",
]
PROGRESS_CANDIDATES = ["DIV_PROGRESS", "div_progress"]

# 事件表缓存：(文件mtime, panel末日) -> 每股分红事件宽表
_cache = {"key": None, "events": None}


def _pick_col(df, candidates):
    for c in candidates:
        if c in df.columns:
            return c
    return None


def _nan_frame(panel):
    """与 panel 对齐的全 NaN 宽表（数据缺失时的返回值）。"""
    return pd.DataFrame(
        np.full((len(panel.dates), len(panel.codes)), np.nan, dtype=np.float32),
        index=panel.dates, columns=panel.codes,
    )


def _load_dividend_events(panel):
    """读 dividend.parquet 适配成事件宽表 DataFrame(生效日 x code, 每股分红元)。

    文件缺失/损坏/列名无法适配返回 None。
    """
    if not DIVIDEND_PATH.exists():
        return None
    try:
        df = pd.read_parquet(DIVIDEND_PATH)
    except Exception:
        return None
    if df is None or len(df) == 0:
        return None

    code_col = _pick_col(df, CODE_CANDIDATES)
    dps_col = _pick_col(df, DPS_CANDIDATES)
    date_col = _pick_col(df, DATE_CANDIDATES)
    if code_col is None or dps_col is None or date_col is None:
        return None

    # 方案进度过滤：仅保留"实施"类记录；值不含"实施"字样时不强过滤
    prog_col = _pick_col(df, PROGRESS_CANDIDATES)
    if prog_col is not None:
        try:
            impl = df[df[prog_col].astype(str).str.contains("实施", na=False)]
            if len(impl):
                df = impl
        except Exception:
            pass

    out = pd.DataFrame({
        "code": df[code_col].astype(str).str.strip(),
        "dps": pd.to_numeric(df[dps_col], errors="coerce"),
        "date": pd.to_datetime(df[date_col].astype(str), errors="coerce"),
    })
    out = out.dropna(subset=["dps", "date"])
    out = out[(out["dps"] > 0) & np.isfinite(out["dps"])]
    out = out[out["code"].isin(set(panel.codes))]
    if len(out) == 0:
        return None
    # 同一 (生效日, code) 多条记录求和
    return out.pivot_table(index="date", columns="code", values="dps", aggfunc="sum")


def _trailing_12m_dps(panel):
    """近12个月每股分红合计宽表，对齐 panel（date x code, float32）。"""
    try:
        mtime = DIVIDEND_PATH.stat().st_mtime
    except OSError:
        mtime = None
    key = (mtime, str(panel.dates[-1]), len(panel.codes))
    if _cache["key"] == key:
        return _cache["events"]

    events = _load_dividend_events(panel)
    if events is None:
        result = None
    else:
        # 事件表铺到自然日日历上，365自然日滚动求和后对齐交易日
        start = panel.dates[0] - pd.Timedelta(days=370)
        daily_idx = pd.date_range(start, panel.dates[-1], freq="D")
        daily = events.reindex(daily_idx).fillna(0.0).astype(np.float32)
        trailing = daily.rolling(365, min_periods=1).sum()
        result = trailing.reindex(index=panel.dates, columns=panel.codes)
        result = result.fillna(0.0).astype(np.float32)

    _cache["key"] = key
    _cache["events"] = result
    return result


@factor(name="div_yield_12m", category="fundamental",
        description="股息率：近12个月每股现金分红合计除以现价，高分红价值风格因子。")
def div_yield_12m(panel):
    """近12月股息率 = 近365自然日每股现金分红合计 / 当日原始收盘价。

    依赖 data/extras/dividend.parquet（scripts/pull_dividend.py 拉取）；
    文件不存在或列名无法适配时返回与 panel 对齐的全 NaN 宽表（不报错）。
    分红按 除权除息日/登记日/公告日 生效，只使用当日及以前信息，无未来函数。
    """
    trailing = _trailing_12m_dps(panel)
    if trailing is None:
        return _nan_frame(panel)
    close = panel.close  # 未复权价，与每股分红同口径
    res = trailing / close.where(close > 0)
    return res.replace([np.inf, -np.inf], np.nan).astype(np.float32)
