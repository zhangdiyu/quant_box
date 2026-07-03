# -*- coding: utf-8 -*-
"""
技术指标库：单标的日K的常用技术指标 + 缺口 / 支撑压力 / 量价分布分析。

所有函数第一个参数 df 为单标的 DataFrame（index=DatetimeIndex 升序，
columns 含 open,high,low,close,volume,amount），指标结果与 df.index 对齐。

实现约定（见 ARCHITECTURE.md 第4节）：
- 纯 pandas/numpy 向量化，禁止逐行循环（detect_gaps / 分型允许必要的 numpy 循环）
- KDJ 用 ewm(com=m-1) 平滑 RSV；RSI 用 Wilder 平滑（ewm alpha=1/n）
- h==l 等除零情形均有保护；不足窗口期返回 NaN
- compute_indicators 输出 JSON 安全的扁平 dict（值为 list，NaN→None）
"""

import numpy as np
import pandas as pd

__all__ = [
    "ma", "bbi", "macd", "kdj", "rsi", "boll", "dmi", "atr", "vol_ma",
    "compute_indicators", "detect_gaps", "support_resistance", "volume_profile",
]


# ---------------------------------------------------------------------------
# 基础指标
# ---------------------------------------------------------------------------

def ma(df, periods=(5, 10, 20, 60)):
    """均线族。列名 MA5, MA10, ...；不足窗口期为 NaN。"""
    close = df["close"]
    return pd.DataFrame(
        {f"MA{p}": close.rolling(int(p), min_periods=int(p)).mean() for p in periods},
        index=df.index,
    )


def bbi(df):
    """多空指标 BBI = (MA3+MA6+MA12+MA24)/4。返回 Series(name='BBI')。"""
    close = df["close"]
    parts = [close.rolling(p, min_periods=p).mean() for p in (3, 6, 12, 24)]
    return ((parts[0] + parts[1] + parts[2] + parts[3]) / 4.0).rename("BBI")


def macd(df, fast=12, slow=26, signal=9):
    """MACD。列 DIF, DEA, MACD（MACD=2*(DIF-DEA)，即国内软件的红绿柱）。"""
    close = df["close"]
    ema_fast = close.ewm(span=int(fast), adjust=False).mean()
    ema_slow = close.ewm(span=int(slow), adjust=False).mean()
    dif = ema_fast - ema_slow
    dea = dif.ewm(span=int(signal), adjust=False).mean()
    hist = 2.0 * (dif - dea)
    return pd.DataFrame({"DIF": dif, "DEA": dea, "MACD": hist}, index=df.index)


def kdj(df, n=9, m1=3, m2=3):
    """KDJ。RSV 用 ewm(com=m-1) 平滑；hhv==llv 时 RSV 取中性值 50。"""
    high, low, close = df["high"], df["low"], df["close"]
    hhv = high.rolling(int(n), min_periods=int(n)).max()
    llv = low.rolling(int(n), min_periods=int(n)).min()
    rng = hhv - llv
    # 除零保护：窗口内价格完全走平时 RSV=50（中性）
    rsv = pd.Series(
        np.where(rng.to_numpy() > 0,
                 (close - llv).to_numpy() / np.where(rng.to_numpy() > 0, rng.to_numpy(), 1.0) * 100.0,
                 50.0),
        index=df.index,
    )
    rsv[rng.isna()] = np.nan  # 不足窗口期保持 NaN
    k = rsv.ewm(com=int(m1) - 1, adjust=False).mean()
    d = k.ewm(com=int(m2) - 1, adjust=False).mean()
    j = 3.0 * k - 2.0 * d
    return pd.DataFrame({"K": k, "D": d, "J": j}, index=df.index)


def rsi(df, periods=(6, 12, 24)):
    """RSI 族（Wilder 平滑：ewm(alpha=1/n)）。列 RSI6, RSI12, RSI24。"""
    close = df["close"]
    diff = close.diff()
    up = diff.clip(lower=0.0)
    down = (-diff).clip(lower=0.0)
    out = {}
    for p in periods:
        p = int(p)
        avg_up = up.ewm(alpha=1.0 / p, adjust=False).mean()
        avg_dn = down.ewm(alpha=1.0 / p, adjust=False).mean()
        denom = avg_up + avg_dn
        # 除零保护：无任何波动时 RSI 取中性值 50
        r = pd.Series(
            np.where(denom.to_numpy() > 0,
                     avg_up.to_numpy() / np.where(denom.to_numpy() > 0, denom.to_numpy(), 1.0) * 100.0,
                     50.0),
            index=df.index,
        )
        r[denom.isna()] = np.nan
        out[f"RSI{p}"] = r
    return pd.DataFrame(out, index=df.index)


def boll(df, n=20, k=2):
    """布林带。列 MID, UPPER, LOWER。"""
    close = df["close"]
    mid = close.rolling(int(n), min_periods=int(n)).mean()
    std = close.rolling(int(n), min_periods=int(n)).std()
    return pd.DataFrame(
        {"MID": mid, "UPPER": mid + k * std, "LOWER": mid - k * std}, index=df.index
    )


def _true_range(df):
    """真实波幅 TR = max(h-l, |h-prev_c|, |l-prev_c|)。"""
    high, low = df["high"], df["low"]
    prev_close = df["close"].shift(1)
    return pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()], axis=1
    ).max(axis=1)


def dmi(df, n=14, m=6):
    """动向指标 DMI（通达信口径：N 日累计）。列 PDI, MDI, ADX, ADXR。"""
    n, m = int(n), int(m)
    up_move = df["high"].diff()
    dn_move = -df["low"].diff()
    pdm = pd.Series(
        np.where((up_move > dn_move) & (up_move > 0), up_move, 0.0), index=df.index
    )
    mdm = pd.Series(
        np.where((dn_move > up_move) & (dn_move > 0), dn_move, 0.0), index=df.index
    )
    tr_n = _true_range(df).rolling(n, min_periods=n).sum()
    pdm_n = pdm.rolling(n, min_periods=n).sum()
    mdm_n = mdm.rolling(n, min_periods=n).sum()
    tr_arr = tr_n.to_numpy()
    safe_tr = np.where(tr_arr > 0, tr_arr, 1.0)  # 除零保护（连续 h==l 走平）
    pdi = pd.Series(np.where(tr_arr > 0, pdm_n.to_numpy() / safe_tr * 100.0, 0.0), index=df.index)
    mdi = pd.Series(np.where(tr_arr > 0, mdm_n.to_numpy() / safe_tr * 100.0, 0.0), index=df.index)
    pdi[tr_n.isna()] = np.nan
    mdi[tr_n.isna()] = np.nan
    s = pdi + mdi
    s_arr = s.to_numpy()
    dx = pd.Series(
        np.where(s_arr > 0, np.abs((pdi - mdi).to_numpy()) / np.where(s_arr > 0, s_arr, 1.0) * 100.0, 0.0),
        index=df.index,
    )
    dx[s.isna()] = np.nan
    adx = dx.rolling(m, min_periods=m).mean()
    adxr = (adx + adx.shift(m)) / 2.0
    return pd.DataFrame({"PDI": pdi, "MDI": mdi, "ADX": adx, "ADXR": adxr}, index=df.index)


def atr(df, n=14):
    """平均真实波幅 ATR = MA(TR, n)（通达信口径）。返回 Series(name='ATR')。"""
    return _true_range(df).rolling(int(n), min_periods=int(n)).mean().rename("ATR")


def vol_ma(df, periods=(5, 10)):
    """成交量均线。列 VMA5, VMA10。"""
    vol = df["volume"]
    return pd.DataFrame(
        {f"VMA{p}": vol.rolling(int(p), min_periods=int(p)).mean() for p in periods},
        index=df.index,
    )


# ---------------------------------------------------------------------------
# 指标汇总（JSON 安全输出）
# ---------------------------------------------------------------------------

_INDICATOR_FUNCS = {
    "ma": ma, "bbi": bbi, "macd": macd, "kdj": kdj, "rsi": rsi,
    "boll": boll, "dmi": dmi, "atr": atr, "vol_ma": vol_ma,
}


def _jsonify_series(s):
    """Series -> list，NaN/Inf -> None，数值 round(4)，全部为 Python 原生类型。"""
    arr = np.asarray(pd.to_numeric(s, errors="coerce"), dtype=float)
    obj = np.round(arr, 4).astype(object)
    obj[~np.isfinite(arr)] = None
    return obj.tolist()


def compute_indicators(df, names):
    """按 names 计算指标并合并为扁平 dict：{"MA5":[...], "BBI":[...], "DIF":[...]}。

    names 合法值: ma,bbi,macd,kdj,rsi,boll,dmi,atr,vol_ma；非法名忽略。
    值为与 df.index 等长的 list，NaN 转 None（JSON 安全）。
    """
    out = {}
    if df is None or len(df) == 0:
        return out
    for name in names or []:
        func = _INDICATOR_FUNCS.get(str(name).strip().lower())
        if func is None:
            continue
        res = func(df)
        if isinstance(res, pd.Series):
            out[str(res.name)] = _jsonify_series(res)
        else:
            for col in res.columns:
                out[str(col)] = _jsonify_series(res[col])
    return out


# ---------------------------------------------------------------------------
# 缺口检测
# ---------------------------------------------------------------------------

def detect_gaps(df, min_gap_pct=0.005, lookback=250):
    """检测近 lookback 日内的跳空缺口。

    向上缺口: low[t] > high[t-1]；向下缺口: high[t] < low[t-1]；
    幅度 pct（带符号，向下为负）绝对值 >= min_gap_pct 才保留。
    回补判定：后续任一日 K 线区间 [low, high] 完全覆盖缺口区间即回补。

    返回 [{"date","kind","low","high","pct","filled","filled_date"}]，按日期升序。
    """
    if df is None or len(df) < 2:
        return []
    d = df[["high", "low"]].dropna()
    if len(d) < 2:
        return []
    # 多取一行作为窗口首日的前一日参照
    d = d.iloc[-(int(lookback) + 1):]
    highs = d["high"].to_numpy(dtype=float)
    lows = d["low"].to_numpy(dtype=float)
    dates = d.index

    gaps = []
    up_idx = np.nonzero(lows[1:] > highs[:-1])[0] + 1
    dn_idx = np.nonzero(highs[1:] < lows[:-1])[0] + 1

    def _fill_info(pos, g_low, g_high):
        """在 pos 之后寻找首个完全覆盖 [g_low, g_high] 的 K 线。"""
        later_low = lows[pos + 1:]
        later_high = highs[pos + 1:]
        mask = (later_low <= g_low) & (later_high >= g_high)
        hit = np.nonzero(mask)[0]
        if len(hit) == 0:
            return False, None
        return True, str(dates[pos + 1 + hit[0]].date())

    for i in up_idx:  # 缺口数量很少，numpy 索引循环
        g_low, g_high = highs[i - 1], lows[i]
        if not (np.isfinite(g_low) and np.isfinite(g_high)) or g_low <= 0:
            continue
        pct = (g_high - g_low) / g_low
        if pct < float(min_gap_pct):
            continue
        filled, filled_date = _fill_info(i, g_low, g_high)
        gaps.append({
            "date": str(dates[i].date()), "kind": "up",
            "low": round(float(g_low), 4), "high": round(float(g_high), 4),
            "pct": round(float(pct), 4), "filled": filled, "filled_date": filled_date,
        })

    for i in dn_idx:
        g_low, g_high = highs[i], lows[i - 1]
        if not (np.isfinite(g_low) and np.isfinite(g_high)) or g_high <= 0:
            continue
        pct = (g_low - g_high) / g_high  # 负值
        if abs(pct) < float(min_gap_pct):
            continue
        filled, filled_date = _fill_info(i, g_low, g_high)
        gaps.append({
            "date": str(dates[i].date()), "kind": "down",
            "low": round(float(g_low), 4), "high": round(float(g_high), 4),
            "pct": round(float(pct), 4), "filled": filled, "filled_date": filled_date,
        })

    gaps.sort(key=lambda g: g["date"])
    return gaps


# ---------------------------------------------------------------------------
# 支撑 / 压力位
# ---------------------------------------------------------------------------

def _cluster_prices(prices, tol=0.01):
    """把价格列表按 tol 相对容差聚类，返回 [(簇均价, 触及次数)]。"""
    arr = np.sort(np.asarray([p for p in prices if np.isfinite(p) and p > 0], dtype=float))
    clusters = []
    for p in arr:  # pivot 数量有限，允许的 numpy 循环
        if clusters and p <= np.mean(clusters[-1]) * (1.0 + tol):
            clusters[-1].append(p)
        else:
            clusters.append([p])
    return [(float(np.mean(c)), len(c)) for c in clusters]


def _fuse_group(group):
    """把 1% 容差内的多个候选位合并为一条：强度加成、标签拼接。"""
    group = sorted(group, key=lambda g: -g["strength"])
    weights = np.asarray([g["strength"] for g in group], dtype=float)
    prices = np.asarray([g["price"] for g in group], dtype=float)
    price = float((prices * weights).sum() / weights.sum())
    kinds, labels = [], []
    for g in group:
        if g["kind"] not in kinds:
            kinds.append(g["kind"])
        if g["label"] not in labels:
            labels.append(g["label"])
    strength = int(min(5, group[0]["strength"] + len(kinds) - 1))
    return {"price": round(price, 3), "strength": strength,
            "kind": kinds[0], "label": " / ".join(labels[:3])}


def _merge_candidates(cands, tol=0.01):
    """按价格 1% 容差把候选位分组合并。"""
    cands = [c for c in cands if np.isfinite(c["price"]) and c["price"] > 0]
    cands.sort(key=lambda c: c["price"])
    merged, group = [], []
    for c in cands:
        if group and c["price"] > np.mean([g["price"] for g in group]) * (1.0 + tol):
            merged.append(_fuse_group(group))
            group = [c]
        else:
            group.append(c)
    if group:
        merged.append(_fuse_group(group))
    return merged


def support_resistance(df, lookback=250):
    """综合支撑/压力位。

    候选来源：5 日分型 pivot 高低点聚类(1%容差) + 未回补缺口边缘 +
    成交量密集区(volume_profile top3) + MA60/MA120 + 近 lookback 日最高最低。
    输出 supports(均 < last_close) / resistances(均 > last_close)，
    各最多 8 条，按 strength(1-5) 降序（同强度按距现价近者优先）。
    """
    out = {"supports": [], "resistances": [], "last_close": None}
    if df is None or len(df) == 0:
        return out
    d = df.dropna(subset=["high", "low", "close"])
    if len(d) == 0:
        return out
    last_close = float(d["close"].iloc[-1])
    out["last_close"] = round(last_close, 3)
    w = d.iloc[-int(lookback):]

    candidates = []

    # 1) 5 日分型 pivot 高低点 → 1% 容差聚类，触及次数越多强度越高
    if len(w) >= 5:
        hi, lo = w["high"], w["low"]
        roll_max = hi.rolling(5, center=True, min_periods=5).max()
        roll_min = lo.rolling(5, center=True, min_periods=5).min()
        piv = hi[roll_max.notna() & (hi >= roll_max)].tolist() \
            + lo[roll_min.notna() & (lo <= roll_min)].tolist()
        for price, cnt in _cluster_prices(piv, tol=0.01):
            candidates.append({"price": price, "strength": min(5, cnt + 1),
                               "kind": "pivot", "label": f"枢轴点×{cnt}"})

    # 2) 未回补缺口的上下边缘（缺口越大强度越高）
    for g in detect_gaps(df, lookback=lookback):
        if g["filled"]:
            continue
        direction = "向上" if g["kind"] == "up" else "向下"
        strength = 4 if abs(g["pct"]) >= 0.02 else 3
        label = f"未回补{direction}缺口 {g['date']}"
        for edge in (g["low"], g["high"]):
            candidates.append({"price": float(edge), "strength": strength,
                               "kind": "gap", "label": label})

    # 3) 成交量密集区：量价分布 top3 桶的中价
    vp = volume_profile(df, lookback=min(int(lookback), 120))
    top_bins = sorted(vp, key=lambda b: b["amount"], reverse=True)[:3]
    for rank_i, b in enumerate(top_bins):
        if b["amount"] <= 0:
            continue
        mid_price = (b["price_low"] + b["price_high"]) / 2.0
        candidates.append({"price": mid_price, "strength": 4 if rank_i == 0 else 3,
                           "kind": "volume", "label": "量能密集区"})

    # 4) MA60 / MA120 最新值
    for p in (60, 120):
        if len(d) >= p:
            v = float(d["close"].iloc[-p:].mean())
            if np.isfinite(v) and v > 0:
                candidates.append({"price": v, "strength": 3,
                                   "kind": "ma", "label": f"MA{p}"})

    # 5) 近 lookback 日最高 / 最低（前高前低）
    hh, ll = float(w["high"].max()), float(w["low"].min())
    if np.isfinite(hh) and hh > 0:
        candidates.append({"price": hh, "strength": 5,
                           "kind": "prev_high", "label": f"近{int(lookback)}日最高"})
    if np.isfinite(ll) and ll > 0:
        candidates.append({"price": ll, "strength": 5,
                           "kind": "prev_low", "label": f"近{int(lookback)}日最低"})

    merged = _merge_candidates(candidates, tol=0.01)
    sort_key = lambda c: (-c["strength"], abs(c["price"] - last_close))
    supports = sorted([c for c in merged if c["price"] < last_close], key=sort_key)
    resistances = sorted([c for c in merged if c["price"] > last_close], key=sort_key)
    out["supports"] = supports[:8]
    out["resistances"] = resistances[:8]
    return out


# ---------------------------------------------------------------------------
# 量价分布
# ---------------------------------------------------------------------------

def volume_profile(df, lookback=120, bins=24):
    """按典型价 (h+l+c)/3 分 bins 桶累计成交额。

    返回 [{"price_low","price_high","amount"}]，按价格从低到高，含空桶。
    """
    if df is None or len(df) == 0:
        return []
    d = df.dropna(subset=["high", "low", "close", "amount"]).iloc[-int(lookback):]
    if len(d) == 0:
        return []
    tp = ((d["high"] + d["low"] + d["close"]) / 3.0).to_numpy(dtype=float)
    amt = d["amount"].to_numpy(dtype=float)
    lo, hi = float(np.min(tp)), float(np.max(tp))
    if not (np.isfinite(lo) and np.isfinite(hi)):
        return []
    if hi <= lo:  # 退化保护：窗口内全部同价
        hi = lo + max(abs(lo) * 0.001, 1e-6)
    edges = np.linspace(lo, hi, int(bins) + 1)
    sums, _ = np.histogram(tp, bins=edges, weights=amt)
    return [
        {"price_low": round(float(edges[i]), 4),
         "price_high": round(float(edges[i + 1]), 4),
         "amount": round(float(sums[i]), 2)}
        for i in range(len(sums))
    ]
