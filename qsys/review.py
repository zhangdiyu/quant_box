# -*- coding: utf-8 -*-
"""
每日复盘模块（ARCHITECTURE.md 第14节契约）。

market_review(date=None, force=False)：
- 情绪温度计：涨停数/跌停数（近似，板别阈值）、连板高度分布{1板/2板/3板+}、
  炸板率=炸板/(封板+炸板)、涨跌家数比、总成交额及其近250日分位数、
  情绪分(0-100)=涨停数分位40% + 涨跌比分位30% + 成交额分位30%
- 近20日情绪分时序
- 板块轮动：调 qsys.sector.sector_strength()，取 score_history 近5日变化排名
  （今日score − 5日前score）→ {"risers":[...], "fallers":[...]}
- 涨停梯队：按连板数降序 ≤50 条

结果缓存 data/review/{date}.json（同 screener 模式，force=True 重算）。
涨跌停均为日线近似判定：涨停=涨幅达板别近似触发线且收盘=最高，
跌停=跌幅达触发线且收盘=最低；炸板=盘中最高触及涨停线但收盘未封。
板别阈值按代码前缀：60/00→0.10、30/68→0.20、8/4开头→0.30。
"""

import json
from pathlib import Path

import numpy as np
import pandas as pd

from qsys import data
from qsys import sector as qsector

# 缓存目录（模块自行 mkdir）
CACHE_DIR = data.DATA_ROOT / "review"

# 分位数回看窗口 / 情绪分时序长度
_PCTILE_WINDOW = 250
_SERIES_DAYS = 20
# 计算窗口：分位窗口 + 时序长度 + 余量（连板计数也在该窗口内，足够容纳长连板）
_TAIL = _PCTILE_WINDOW + _SERIES_DAYS + 5

_NOTES = [
    "涨停/跌停/炸板为日线近似判定（板别阈值：主板10%/创业科创20%/北交30%，触发线9.8%/19.8%/29%）",
    "情绪分=涨停数近250日分位×40% + 涨跌家数比分位×30% + 总成交额分位×30%",
]


def _jf(v, nd=6):
    """JSON 安全 float：NaN/Inf/异常 -> None，其余 round(nd)。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(f):
        return None
    return round(f, nd)


def _limit_trigger(codes):
    """按代码前缀分板别的涨跌停近似触发线（Series，index=code）。

    60/00主板 9.8%、30/68创业科创 19.8%、8/4北交 29%。
    """
    trig = []
    for c in codes:
        s = str(c)
        if s.startswith(("30", "68")):
            trig.append(0.198)
        elif s.startswith(("8", "4")):
            trig.append(0.290)
        else:
            trig.append(0.098)
    return pd.Series(trig, index=pd.Index(codes))


def _resolve_date(panel, date):
    """入参日期 → panel 实际交易日（<=date 的最后一个）。先 str() 再 to_datetime。"""
    dates = panel.dates
    if len(dates) == 0:
        raise ValueError("panel 无数据，请先构建 panel")
    if date is None or str(date).strip() == "":
        return dates[-1]
    ts = pd.to_datetime(str(date).strip())
    valid = dates[dates <= ts]
    if len(valid) == 0:
        raise ValueError(f"日期 {date} 早于 panel 起始日 {dates[0].date()}")
    return valid[-1]


def _rolling_pctile(s, window=_PCTILE_WINDOW):
    """序列每个点在其近 window 日窗口内的分位（0-1）。"""
    return s.rolling(window, min_periods=60).rank(pct=True)


def _rotation(as_of):
    """板块轮动：sector_strength 的 score_history 近5日得分变化排名。

    若复盘日期在 score_history 的日期范围内，则按该日期截面取值
    （sector_strength 本身总是以 panel 最新日为基准计算近60日历史）。
    """
    try:
        ss = qsector.sector_strength()
    except Exception as e:
        return {"as_of": None, "mode": None, "risers": [], "fallers": [],
                "unavailable": str(e)}
    hist = ss.get("score_history") or {}
    dates = hist.get("dates") or []
    series = hist.get("series") or {}
    if not dates or not series:
        return {"as_of": ss.get("as_of"), "mode": ss.get("mode"),
                "risers": [], "fallers": []}
    i = dates.index(as_of) if as_of in dates else len(dates) - 1
    j = max(0, i - 5)
    items = []
    for name, vals in series.items():
        if i >= len(vals):
            continue
        cur, prev = vals[i], vals[j]
        if cur is None or prev is None:
            continue
        items.append({
            "industry_name": name,
            "score": round(float(cur), 4),
            "change": round(float(cur) - float(prev), 4),
        })
    risers = sorted([x for x in items if x["change"] > 0],
                    key=lambda x: x["change"], reverse=True)
    fallers = sorted([x for x in items if x["change"] <= 0],
                     key=lambda x: x["change"])
    return {"as_of": ss.get("as_of"), "mode": ss.get("mode"),
            "risers": risers, "fallers": fallers}


def _compute(panel, ts):
    """在 ts 截面上计算复盘全量指标（宽表向量化，只切尾部 _TAIL 日）。"""
    close = panel.close.loc[:ts].tail(_TAIL)
    high = panel.high.loc[:ts].tail(_TAIL)
    low = panel.low.loc[:ts].tail(_TAIL)
    amount = panel.amount.loc[:ts].tail(_TAIL)
    factor = panel.factor.loc[:ts].tail(_TAIL)
    ret = panel.returns.loc[:ts].tail(_TAIL)
    # 盘中最高涨幅需要前收：多切一行再 shift
    prev_cadj = panel.close_adj.loc[:ts].tail(_TAIL + 1).shift(1).tail(_TAIL)
    if len(close) < 3:
        raise ValueError("panel 数据不足，无法复盘")

    as_of = str(ts.date())
    codes = list(close.columns)
    trig = _limit_trigger(codes)

    # --- 涨跌停宽表（近似判定，全窗口逐日，供计数时序与连板统计复用） ---
    limit_up_b = ret.ge(trig) & (close == high)
    limit_dn_b = ret.le(-trig) & (close == low)
    with np.errstate(invalid="ignore", divide="ignore"):
        high_ret = (high * factor).div(prev_cadj.where(prev_cadj > 0)) - 1.0
    touched = high_ret.ge(trig)
    broken_b = touched & ~limit_up_b

    # --- 逐日市场级序列 ---
    lu_cnt = limit_up_b.sum(axis=1)
    ld_cnt = limit_dn_b.sum(axis=1)
    adv_cnt = (ret > 0).sum(axis=1)
    dec_cnt = (ret < 0).sum(axis=1)
    adv_dec_ratio = adv_cnt / dec_cnt.clip(lower=1)       # 除零保护
    total_amt = amount.sum(axis=1)

    # --- 情绪分：三项近250日分位加权（0-100） ---
    score_ts = 100.0 * (
        0.4 * _rolling_pctile(lu_cnt)
        + 0.3 * _rolling_pctile(adv_dec_ratio)
        + 0.3 * _rolling_pctile(total_amt)
    )
    tail_scores = score_ts.tail(_SERIES_DAYS)
    sentiment_series = {
        "dates": [str(d.date()) for d in tail_scores.index],
        "scores": [_jf(v, 1) for v in tail_scores],
    }

    # --- 连板梯队：涨停bool的连续计数（宽表向量化） ---
    cum = limit_up_b.cumsum()
    reset = cum.where(~limit_up_b).ffill().fillna(0)
    streak_last = (cum - reset).iloc[-1].astype(int)
    on_board = streak_last[streak_last >= 1]
    streak_dist = {
        "1": int((on_board == 1).sum()),
        "2": int((on_board == 2).sum()),
        "3+": int((on_board >= 3).sum()),
    }

    a_last = amount.iloc[-1]
    c_last = close.iloc[-1]
    ladder_df = pd.DataFrame({
        "streak": on_board,
        "amount": a_last.reindex(on_board.index),
    }).sort_values(["streak", "amount"], ascending=[False, False])
    ladder = [
        {
            "code": str(code),
            "name": panel.name_of(code),
            "streak": int(row["streak"]),
            "close": _jf(c_last.get(code), 3),
            "amount": _jf(row["amount"], 0),
        }
        for code, row in ladder_df.head(50).iterrows()
    ]

    # --- 当日情绪温度计 ---
    n_broken = int(broken_b.iloc[-1].sum())
    n_lu = int(lu_cnt.iloc[-1])
    denom = n_lu + n_broken
    broken_rate = (n_broken / denom) if denom > 0 else None
    n_adv, n_dec = int(adv_cnt.iloc[-1]), int(dec_cnt.iloc[-1])

    sentiment = {
        "score": _jf(score_ts.iloc[-1], 1),
        "limit_up": n_lu,
        "limit_down": int(ld_cnt.iloc[-1]),
        "streak_dist": streak_dist,
        "broken_count": n_broken,
        "broken_rate": _jf(broken_rate, 4),
        "adv": n_adv,
        "dec": n_dec,
        "adv_dec_ratio": _jf(n_adv / max(n_dec, 1), 3),
        "total_amount": _jf(total_amt.iloc[-1], 0),
        "amount_pctile": _jf(_rolling_pctile(total_amt).iloc[-1], 4),
    }

    return {
        "as_of": as_of,
        "sentiment": sentiment,
        "sentiment_series": sentiment_series,
        "ladder": ladder,
        "rotation": _rotation(as_of),
        "notes": _NOTES,
    }


# ---------------------------------------------------------------------------
# 契约入口
# ---------------------------------------------------------------------------

def market_review(date=None, force=False):
    """每日复盘。date=None 取 panel 最新交易日；缓存 data/review/{date}.json。"""
    panel = data.get_panel("stock")
    ts = _resolve_date(panel, date)
    as_of = str(ts.date())
    cache_path = CACHE_DIR / f"{as_of}.json"
    if cache_path.exists() and not force:
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except Exception:
            pass  # 缓存损坏 → 重算覆盖

    result = _compute(panel, ts)
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(result, ensure_ascii=False), encoding="utf-8"
        )
    except Exception:
        pass  # 缓存写失败不影响返回
    return result


def list_cached_dates():
    """已缓存复盘结果的日期列表（升序）。"""
    if not CACHE_DIR.is_dir():
        return []
    return sorted(p.stem for p in CACHE_DIR.glob("*.json"))
