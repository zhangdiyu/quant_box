# -*- coding: utf-8 -*-
"""
板块强度模块（ARCHITECTURE.md 第6节契约）。

基于 Panel 宽表纯本地行情计算板块强度，不依赖券商资金流数据：
- 个股日资金流代理 mfv = amount * clv，clv = (2*close - high - low) / (high - low)
  （h==l 时 clv=0，clip 到 [-1, 1]）
- 板块日净流入 = Σ成员 mfv；板块成交额 = Σ成员 amount
- score = 契约给定权重的横截面 zscore 加权（zscore clip ±3），成员<5只的板块剔除

行业成分数据（data/industry/constituents.parquet，由 scripts/pull_industry_data.py 生成）
缺失时自动退化为按代码前缀分板块（board_fallback），返回中 mode="board_fallback"。

本模块不做结果缓存（缓存交给 webapp 层）；所有返回值 JSON 安全（无 NaN/Inf）。
"""

import numpy as np
import pandas as pd

from qsys import data

# 行业成分文件路径（契约固定）
CONSTITUENTS_PATH = data.DATA_ROOT / "industry" / "constituents.parquet"

# score 各分项权重（契约固定）
_WEIGHTS = {
    "ret_5d": 0.20,
    "rel_20d": 0.20,
    "flow_ratio": 0.25,
    "consec_capped": 0.15,
    "breadth": 0.10,
    "vol_expansion": 0.10,
}

# score_history 回看的交易日数
_HISTORY_DAYS = 60


# ---------------------------------------------------------------------------
# 工具函数
# ---------------------------------------------------------------------------

def _jf(v, nd=6):
    """JSON 安全的 float：NaN/Inf/异常 -> None，其余 round(nd)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return round(f, nd)


def _clv_mfv(close, high, low, amount):
    """宽表向量化计算 clv 与 mfv=amount*clv。

    clv = (2c-h-l)/(h-l)；h==l 时为 0；clip 到 [-1, 1]。
    行情缺失（NaN）的位置 mfv 保持 NaN，聚合时自动跳过。
    """
    rng = high - low
    clv = (2.0 * close - high - low).div(rng)
    # h==l 时 rng=0：0/0->NaN、x/0->±Inf，统一先转 NaN 再按契约置 0
    clv = clv.replace([np.inf, -np.inf], np.nan)
    clv = clv.clip(-1.0, 1.0)
    valid_flat = (rng == 0) & close.notna() & high.notna() & low.notna()
    clv = clv.mask(valid_flat, 0.0)
    mfv = amount * clv
    return clv, mfv


def _zscore_rows(df):
    """逐行（逐日）横截面 zscore，clip ±3，NaN/退化列填 0。"""
    mu = df.mean(axis=1)
    sd = df.std(axis=1)
    z = df.sub(mu, axis=0).div(sd.where(sd > 0), axis=0)
    return z.clip(-3.0, 3.0).fillna(0.0)


def _consecutive_positive(df):
    """宽表向量化：每列每日「截至当日连续>0的天数」。

    cum 累计计数减去最近一次非正位置的累计值，即得连续天数。
    """
    pos = df > 0
    cum = pos.cumsum()
    reset = cum.where(~pos).ffill().fillna(0)
    return (cum - reset).astype(float)


def _group_series(mapping):
    """mapping(DataFrame) -> (成员code列表, code->industry_code 的分组Series, 行业名dict)。

    同一 code 出现在多个行业时保留第一条（宽表 groupby 需要唯一映射）。
    """
    m = mapping.drop_duplicates(subset=["code"], keep="first")
    codes = m["code"].astype(str).tolist()
    grp = pd.Series(m["industry_code"].astype(str).values, index=codes)
    dedup = mapping.drop_duplicates(subset=["industry_code"], keep="first")
    name_map = dict(zip(dedup["industry_code"].astype(str), dedup["industry_name"].astype(str)))
    return codes, grp, name_map


# ---------------------------------------------------------------------------
# 契约函数：行业映射
# ---------------------------------------------------------------------------

def load_industry_mapping():
    """读 data/industry/constituents.parquet。

    返回 DataFrame(columns: industry_code, industry_name, code)；
    文件不存在 / 损坏 / 缺列 / 空表 均返回 None（容忍部分数据）。
    """
    if not CONSTITUENTS_PATH.exists():
        return None
    try:
        df = pd.read_parquet(CONSTITUENTS_PATH)
    except Exception:
        return None
    need = ["industry_code", "industry_name", "code"]
    if df is None or len(df) == 0 or not set(need).issubset(df.columns):
        return None
    out = df[need].dropna().astype(str).drop_duplicates()
    if len(out) == 0:
        return None
    return out.reset_index(drop=True)


def board_fallback_mapping(codes):
    """无行业数据时按代码前缀分板块。

    60x=沪主板, 000/001=深主板, 002/003=中小板, 300/301=创业板,
    688/689=科创板, 8xx/4xx=北交所；industry_code=板块名。
    其余前缀归入「其他」（成员<5会在 sector_strength 中被剔除）。
    """
    rows = []
    for code in codes:
        num = str(code).split(".")[0]
        if num.startswith(("688", "689")):
            board = "科创板"
        elif num.startswith("60"):
            board = "沪主板"
        elif num.startswith(("000", "001")):
            board = "深主板"
        elif num.startswith(("002", "003")):
            board = "中小板"
        elif num.startswith(("300", "301")):
            board = "创业板"
        elif num.startswith(("8", "4")):
            board = "北交所"
        else:
            board = "其他"
        rows.append((board, board, str(code)))
    return pd.DataFrame(rows, columns=["industry_code", "industry_name", "code"])


# ---------------------------------------------------------------------------
# 契约函数：板块强度
# ---------------------------------------------------------------------------

def sector_strength(window=20):
    """板块强度打分（详见模块 docstring 与 ARCHITECTURE.md 第6节）。

    全程宽表向量化：先把个股宽表按行业分组聚合成「日期×板块」的小矩阵，
    再在小矩阵上做 rolling / 逐日横截面 zscore，性能与板块数无关紧要（~31或~6列）。
    """
    window = max(int(window), 2)
    panel = data.get_panel("stock")

    mapping = load_industry_mapping()
    mode = "industry"
    if mapping is None:
        mapping = board_fallback_mapping(panel.codes)
        mode = "board_fallback"

    # 只取尾部数据：score_history 需要 60 日，rolling 最长 60 日（vol_expansion），
    # 再加 window 与少量余量，避免在全历史宽表上做重复计算
    tail = _HISTORY_DAYS + 60 + max(window, 20) + 10

    close = panel.close.iloc[-tail:]
    high = panel.high.iloc[-tail:]
    low = panel.low.iloc[-tail:]
    amount = panel.amount.iloc[-tail:]
    rets = panel.returns.iloc[-tail:]
    cadj = panel.close_adj.iloc[-tail:]

    empty = {
        "as_of": str(close.index[-1].date()) if len(close) else None,
        "mode": mode, "window": window, "sectors": [],
        "score_history": {"dates": [], "series": {}},
    }
    if len(close) < 2:
        return empty

    # 成员过滤：只保留 panel 中存在的 code；成员<5只的板块剔除
    col_set = set(close.columns)
    mapping = mapping[mapping["code"].astype(str).isin(col_set)]
    mapping = mapping.drop_duplicates(subset=["code"], keep="first")
    counts = mapping.groupby("industry_code")["code"].size()
    counts.index = counts.index.astype(str)
    keep = counts[counts >= 5].index
    mapping = mapping[mapping["industry_code"].astype(str).isin(keep)]
    if len(mapping) == 0:
        return empty

    cols, grp, name_map = _group_series(mapping)

    # --- 个股宽表 -> 资金流代理 ---
    _, mfv = _clv_mfv(close[cols], high[cols], low[cols], amount[cols])

    # --- 按行业聚合成「日期×板块」时序矩阵（转置后 groupby 列映射，纯向量化） ---
    sec_mfv = mfv.T.groupby(grp).sum(min_count=1).T
    sec_amount = amount[cols].T.groupby(grp).sum(min_count=1).T
    sec_ret = rets[cols].T.groupby(grp).mean().T

    # --- 板块级时序指标（每个都是 日期×板块 的 DataFrame） ---
    sec_cum = (1.0 + sec_ret.fillna(0.0)).cumprod()
    ret_5d_ts = sec_cum / sec_cum.shift(5) - 1.0
    ret_20d_ts = sec_cum / sec_cum.shift(window) - 1.0

    mkt_ret = rets[cols].mean(axis=1)
    mkt_cum = (1.0 + mkt_ret.fillna(0.0)).cumprod()
    mkt_ret_20d = mkt_cum / mkt_cum.shift(window) - 1.0
    rel_20d_ts = ret_20d_ts.sub(mkt_ret_20d, axis=0)

    flow_5d_ts = sec_mfv.rolling(5, min_periods=1).sum()
    amt_mean_ts = sec_amount.rolling(window, min_periods=1).mean()
    flow_ratio_ts = flow_5d_ts.div(amt_mean_ts.where(amt_mean_ts > 0))

    consec_ts = _consecutive_positive(sec_mfv)
    consec_capped_ts = (consec_ts / 10.0).clip(upper=1.0)

    # breadth：成员中 close > MA(window) 的比例（个股宽表 -> 板块聚合）
    ma = close[cols].rolling(window).mean()
    valid = close[cols].notna() & ma.notna()
    above = (close[cols] > ma).astype("float32").where(valid)
    breadth_ts = above.T.groupby(grp).mean().T

    vol_expansion_ts = sec_amount.rolling(5, min_periods=1).mean().div(
        sec_amount.rolling(60, min_periods=20).mean().where(lambda x: x > 0)
    )

    # --- 逐日横截面 zscore 加权得分（clip ±3） ---
    score_ts = (
        _WEIGHTS["ret_5d"] * _zscore_rows(ret_5d_ts)
        + _WEIGHTS["rel_20d"] * _zscore_rows(rel_20d_ts)
        + _WEIGHTS["flow_ratio"] * _zscore_rows(flow_ratio_ts)
        + _WEIGHTS["consec_capped"] * _zscore_rows(consec_capped_ts)
        + _WEIGHTS["breadth"] * _zscore_rows(breadth_ts)
        + _WEIGHTS["vol_expansion"] * _zscore_rows(vol_expansion_ts)
    )

    # --- 个股级指标（top_stocks 用） ---
    stock_ret_5d = (cadj[cols].iloc[-1] / cadj[cols].iloc[-6] - 1.0) if len(cadj) >= 6 \
        else pd.Series(np.nan, index=cols)
    stock_flow_5d = mfv.iloc[-5:].sum(min_count=1)

    # --- 组装最新截面 ---
    last_score = score_ts.iloc[-1]
    order = last_score.sort_values(ascending=False).index.tolist()
    members_of = {str(ic): g["code"].astype(str).tolist()
                  for ic, g in mapping.groupby("industry_code")}

    sectors = []
    for rank, ic in enumerate(order, start=1):
        ms = members_of.get(str(ic), [])
        flows = stock_flow_5d.reindex(ms).sort_values(ascending=False)
        top_stocks = [
            {
                "code": c,
                "name": panel.name_of(c),
                "ret_5d": _jf(stock_ret_5d.get(c)),
                "flow_5d": _jf(flows[c]),
            }
            for c in flows.head(8).index
        ]
        sectors.append({
            "industry_code": str(ic),
            "industry_name": name_map.get(str(ic), str(ic)),
            "score": _jf(last_score[ic]),
            "rank": rank,
            "ret_5d": _jf(ret_5d_ts[ic].iloc[-1]),
            "ret_20d": _jf(ret_20d_ts[ic].iloc[-1]),
            "rel_20d": _jf(rel_20d_ts[ic].iloc[-1]),
            "flow_5d": _jf(flow_5d_ts[ic].iloc[-1]),
            "flow_ratio": _jf(flow_ratio_ts[ic].iloc[-1]),
            "consec_inflow_days": int(consec_ts[ic].iloc[-1]) if np.isfinite(consec_ts[ic].iloc[-1]) else 0,
            "breadth": _jf(breadth_ts[ic].iloc[-1]),
            "vol_expansion": _jf(vol_expansion_ts[ic].iloc[-1]),
            "n_members": int(counts.get(ic, len(ms))),
            "top_stocks": top_stocks,
        })

    # --- 近60交易日得分历史（仅总分前10板块） ---
    hist = score_ts.iloc[-_HISTORY_DAYS:]
    hist_dates = [str(d.date()) for d in hist.index]
    series = {}
    for ic in order[:10]:
        series[name_map.get(str(ic), str(ic))] = [_jf(v, 4) for v in hist[ic].tolist()]

    return {
        "as_of": str(close.index[-1].date()),
        "mode": mode,
        "window": window,
        "sectors": sectors,
        "score_history": {"dates": hist_dates, "series": series},
    }


# ---------------------------------------------------------------------------
# 契约函数：板块成员明细
# ---------------------------------------------------------------------------

def sector_members(industry_code):
    """板块成员明细，按 flow_5d 降序。

    返回 [{"code","name","close","ret_1d","ret_5d","ret_20d","flow_5d","amount_5d"}]。
    industry_code 无匹配成员时返回 []。
    """
    panel = data.get_panel("stock")
    mapping = load_industry_mapping()
    if mapping is None:
        mapping = board_fallback_mapping(panel.codes)
    mapping = mapping.drop_duplicates(subset=["code"], keep="first")

    sel = mapping[mapping["industry_code"].astype(str) == str(industry_code)]
    col_set = set(panel.close.columns)
    members = [c for c in sel["code"].astype(str).tolist() if c in col_set]
    if not members:
        return []

    tail = 26  # 20日收益需要21行，留少量余量
    close = panel.close[members].iloc[-tail:]
    high = panel.high[members].iloc[-tail:]
    low = panel.low[members].iloc[-tail:]
    amount = panel.amount[members].iloc[-tail:]
    cadj = panel.close_adj[members].iloc[-tail:]
    n = len(close)
    if n == 0:
        return []

    _, mfv = _clv_mfv(close, high, low, amount)

    last_close = close.iloc[-1]
    nan_row = pd.Series(np.nan, index=members)
    ret_1d = (cadj.iloc[-1] / cadj.iloc[-2] - 1.0) if n >= 2 else nan_row
    ret_5d = (cadj.iloc[-1] / cadj.iloc[-6] - 1.0) if n >= 6 else nan_row
    ret_20d = (cadj.iloc[-1] / cadj.iloc[-21] - 1.0) if n >= 21 else nan_row
    flow_5d = mfv.iloc[-5:].sum(min_count=1)
    amount_5d = amount.iloc[-5:].sum(min_count=1)

    rows = []
    for c in members:
        rows.append({
            "code": c,
            "name": panel.name_of(c),
            "close": _jf(last_close.get(c)),
            "ret_1d": _jf(ret_1d.get(c)),
            "ret_5d": _jf(ret_5d.get(c)),
            "ret_20d": _jf(ret_20d.get(c)),
            "flow_5d": _jf(flow_5d.get(c)),
            "amount_5d": _jf(amount_5d.get(c)),
        })
    rows.sort(key=lambda r: r["flow_5d"] if r["flow_5d"] is not None else float("-inf"),
              reverse=True)
    return rows
