# -*- coding: utf-8 -*-
"""BBI主图策略：520启动、趋势回踩BBI、超买回落卖出。"""

import numpy as np
import pandas as pd

from qsys import data

DISCLAIMER = "仅按给定公式做历史信号识别，不构成投资建议。信号收盘确认，回测按次日开盘成交。"


def _tdx_sma(series, n=9, m=1):
    """通达信 SMA(X,N,M)：Y=(M*X+(N-M)*Y')/N。"""
    values = series.to_numpy(dtype=float)
    out = np.full(len(values), np.nan)
    alpha = float(m) / float(n)
    prev = np.nan
    for i, value in enumerate(values):
        if not np.isfinite(value):
            continue
        prev = value if not np.isfinite(prev) else alpha * value + (1.0 - alpha) * prev
        out[i] = prev
    return pd.Series(out, index=series.index)


def compute(df):
    """返回原公式的指标和事件序列，所有条件只使用当日及历史数据。"""
    close = df["close"].astype(float)
    open_ = df["open"].astype(float)
    high = df["high"].astype(float)
    low = df["low"].astype(float)
    volume = df["volume"].astype(float)
    bars = close.notna().cumsum()

    ma3 = close.rolling(3, min_periods=3).mean()
    ma5 = close.rolling(5, min_periods=5).mean()
    ma6 = close.rolling(6, min_periods=6).mean()
    ma12 = close.rolling(12, min_periods=12).mean()
    ma20 = close.rolling(20, min_periods=20).mean()
    ma24 = close.rolling(24, min_periods=24).mean()
    short = (ma3 + ma6 + ma12 + ma24) / 4.0
    ma89 = close.rolling(89, min_periods=89).mean()
    ma144 = close.rolling(144, min_periods=144).mean()
    ma233 = close.rolling(233, min_periods=233).mean()
    adaptive = ma89.where(bars < 144, ma144).where(bars < 233, ma233)

    bull = pd.Series(False, index=df.index)
    bull.loc[bars >= 144] = (
        (ma89 >= ma144) & (ma144 >= adaptive)
    ).loc[bars >= 144]
    bull.loc[(bars >= 89) & (bars < 144)] = (
        close >= ma89
    ).loc[(bars >= 89) & (bars < 144)]

    amp60 = (
        (high.rolling(60, min_periods=60).max() - low.rolling(60, min_periods=60).min())
        / low.rolling(60, min_periods=60).min() * 100.0
    )
    pullback = (
        (low >= short.shift(1) * 0.98)
        & (low <= short * 1.01)
        & (close >= short)
    )
    drop_ok = pd.Series(True, index=df.index)
    for lag in (1, 2, 3, 4):
        prev_high = high.shift(lag)
        drop_ok &= ((prev_high - low) / prev_high) < 0.10
    vol5 = volume.rolling(5, min_periods=5)
    vol10 = volume.rolling(10, min_periods=10)
    volume_ok = (
        (vol5.max() <= vol5.mean() * 2.0)
        & (vol10.max() <= vol10.mean() * 2.0)
    )
    body_ok = (close - low) / low >= 0.01
    gap_up = open_ > close.shift(1)
    effective_range = (high - low).where(~gap_up, high - close.shift(1))
    shadow_ok = (
        (high > low)
        & (effective_range > 0)
        & ((high - pd.concat([close, open_], axis=1).max(axis=1)) / effective_range <= 0.4)
    )
    dynamic_trend = ma89.where(bars < 144, ma144)

    bbi_touch = (
        pullback & bull & shadow_ok & (low > adaptive * 0.9)
        & (amp60 > 25.0) & drop_ok & volume_ok & body_ok
        & (close > dynamic_trend)
    ).fillna(False)

    below_yesterday = (close.shift(1) <= ma5.shift(1)) & (close.shift(1) <= ma20.shift(1))
    below_today_low = (low <= ma5) & (low <= ma20)
    above_today = (close > ma5) & (close > ma20)
    start_520 = ((below_yesterday | below_today_low) & above_today & (close > adaptive)).fillna(False)

    change = close - close.shift(1)
    up_sma = _tdx_sma(change.clip(lower=0), 9, 1)
    abs_sma = _tdx_sma(change.abs(), 9, 1)
    oscillator = up_sma / abs_sma.replace(0, np.nan) * 100.0
    sell = ((oscillator < 70) & (oscillator.shift(1) >= 70)).fillna(False)

    return pd.DataFrame({
        "bbi": short,
        "ma89": ma89,
        "ma144": ma144,
        "adaptive_long": adaptive,
        "oscillator": oscillator,
        "start_520": start_520,
        "bbi_touch": bbi_touch,
        "sell": sell,
        "buy": start_520 | bbi_touch,
    }, index=df.index)


def signal_series(df):
    ev = compute(df)
    sig = pd.Series(0.0, index=df.index)
    sig[ev["sell"]] = -1.0
    sig[ev["buy"]] = 1.0
    return sig


def wide_events(panel):
    """全市场 BBI 主图事件矩阵，供扫描器与因子共用。"""
    close = panel.close_adj
    open_ = panel.open_adj
    high = panel.high * panel.factor
    low = panel.low * panel.factor
    volume = panel.volume
    bars = close.notna().cumsum()
    ma3 = close.rolling(3).mean()
    ma5 = close.rolling(5).mean()
    ma6 = close.rolling(6).mean()
    ma12 = close.rolling(12).mean()
    ma20 = close.rolling(20).mean()
    ma24 = close.rolling(24).mean()
    short = (ma3 + ma6 + ma12 + ma24) / 4.0
    ma89 = close.rolling(89).mean()
    ma144 = close.rolling(144).mean()
    ma233 = close.rolling(233).mean()
    adaptive = ma89.where(bars < 144, ma144).where(bars < 233, ma233)
    bull = ((ma89 >= ma144) & (ma144 >= adaptive)).where(
        bars >= 144, close >= ma89
    ) & (bars >= 89)
    amp60 = (
        (high.rolling(60).max() - low.rolling(60).min())
        / low.rolling(60).min() * 100.0
    )
    pullback = (
        (low >= short.shift(1) * 0.98) & (low <= short * 1.01) & (close >= short)
    )
    drop_ok = pd.DataFrame(True, index=close.index, columns=close.columns)
    for lag in (1, 2, 3, 4):
        ph = high.shift(lag)
        drop_ok &= ((ph - low) / ph) < 0.10
    volume_ok = (
        (volume.rolling(5).max() <= volume.rolling(5).mean() * 2.0)
        & (volume.rolling(10).max() <= volume.rolling(10).mean() * 2.0)
    )
    body_ok = (close - low) / low >= 0.01
    gap_up = open_ > close.shift(1)
    effective_range = (high - low).where(~gap_up, high - close.shift(1))
    shadow_ok = (
        (high > low) & (effective_range > 0)
        & ((high - close.where(close >= open_, open_)) / effective_range <= 0.4)
    )
    dynamic = ma89.where(bars < 144, ma144)
    touch = (
        pullback & bull & shadow_ok & (low > adaptive * 0.9)
        & (amp60 > 25) & drop_ok & volume_ok & body_ok & (close > dynamic)
    ).fillna(False)
    start520 = (
        (((close.shift(1) <= ma5.shift(1)) & (close.shift(1) <= ma20.shift(1)))
         | ((low <= ma5) & (low <= ma20)))
        & (close > ma5) & (close > ma20) & (close > adaptive)
    ).fillna(False)
    change = close.diff()
    up = change.clip(lower=0).ewm(alpha=1 / 9, adjust=False).mean()
    absolute = change.abs().ewm(alpha=1 / 9, adjust=False).mean()
    osc = up / absolute.replace(0, np.nan) * 100.0
    sell = ((osc < 70) & (osc.shift(1) >= 70)).fillna(False)
    return {
        "start_520": start520,
        "bbi_touch": touch,
        "sell": sell,
        "bbi": short,
        "adaptive_long": adaptive,
        "oscillator": osc,
    }


def wide_factor(panel):
    """全市场 BBI主图事件强度：回踩=2、520启动=1、卖点=-1、其余=0。"""
    events = wide_events(panel)
    return (
        events["bbi_touch"].astype("float32") * 2.0
        + events["start_520"].astype("float32")
        - events["sell"].astype("float32")
    )


def stock_report(code, lookback=500):
    lookback = max(120, min(int(lookback), 2000))
    df = data.load_kline(code, adjust="qfq")
    if df is None or len(df) == 0:
        raise ValueError(f"标的 {code} 无K线数据")
    df = df.dropna(subset=["open", "high", "low", "close", "volume"])
    if len(df) < 89:
        raise ValueError(f"标的 {code} K线不足89根，无法计算BBI主图策略")
    ev = compute(df)
    start = max(0, len(df) - lookback)
    markers = []
    for i in range(start, len(df)):
        if bool(ev["start_520"].iloc[i]):
            markers.append({"date": str(df.index[i].date()), "kind": "start_520",
                            "label": "520", "price": round(float(df["low"].iloc[i]), 3)})
        if bool(ev["bbi_touch"].iloc[i]):
            markers.append({"date": str(df.index[i].date()), "kind": "bbi_touch",
                            "label": "BBI", "price": round(float(df["low"].iloc[i]), 3)})
        if bool(ev["sell"].iloc[i]):
            markers.append({"date": str(df.index[i].date()), "kind": "sell",
                            "label": "S", "price": round(float(df["high"].iloc[i]), 3)})
    last = ev.iloc[-1]
    latest = "bbi_touch" if bool(last["bbi_touch"]) else (
        "start_520" if bool(last["start_520"]) else ("sell" if bool(last["sell"]) else "none")
    )
    line_frame = ev.iloc[start:]

    def _line_values(column):
        return [
            round(float(value), 4) if pd.notna(value) else None
            for value in line_frame[column]
        ]

    return {
        "code": code,
        "as_of": str(df.index[-1].date()),
        "latest_signal": latest,
        "latest_signal_name": {
            "bbi_touch": "BBI回踩买点", "start_520": "520启动买点",
            "sell": "超买回落卖点", "none": "今日无信号",
        }[latest],
        "values": {
            "close": round(float(df["close"].iloc[-1]), 3),
            "bbi": round(float(last["bbi"]), 3) if pd.notna(last["bbi"]) else None,
            "ma89": round(float(last["ma89"]), 3) if pd.notna(last["ma89"]) else None,
            "ma144": round(float(last["ma144"]), 3) if pd.notna(last["ma144"]) else None,
            "oscillator": round(float(last["oscillator"]), 2) if pd.notna(last["oscillator"]) else None,
        },
        "lines": {
            "dates": [str(index.date()) for index in line_frame.index],
            "bbi": _line_values("bbi"),
            "ma89": _line_values("ma89"),
            "adaptive_long": _line_values("adaptive_long"),
        },
        "markers": markers,
        "counts": {
            "start_520": int(ev["start_520"].iloc[start:].sum()),
            "bbi_touch": int(ev["bbi_touch"].iloc[start:].sum()),
            "sell": int(ev["sell"].iloc[start:].sum()),
        },
        "description": "多头趋势与活跃度过滤后捕捉BBI回踩，另含5/20均线520启动信号；超买指标下穿70卖出。",
        "disclaimer": DISCLAIMER,
    }
