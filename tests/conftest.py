# -*- coding: utf-8 -*-
"""
pytest 公共 fixture（ARCHITECTURE.md 第35节契约）。

- MockPanel：duck-typing 实现契约第2节 Panel 属性（10股×300日随机游走OHLCV），
  不真实例化 data.Panel（避免依赖 data/panel 缓存文件）。
- patched_panel：monkeypatch qsys.data.get_panel 返回 MockPanel。
- 所有测试不写 data/ 目录、可重复运行（随机数固定种子）。
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DEFAULT_CODES = [
    "600000.SH", "600519.SH", "601001.SH", "000001.SZ", "000002.SZ",
    "002001.SZ", "300001.SZ", "301001.SZ", "688001.SH", "830001.BJ",
]


class MockPanel:
    """契约第2节 Panel 属性的 duck-typing 实现（纯内存，不读盘）。"""

    def __init__(self, close, open_, high, low, volume, amount, factor, names=None):
        self.kind = "stock"
        self.close = close
        self.open = open_
        self.high = high
        self.low = low
        self.volume = volume
        self.amount = amount
        self.factor = factor
        self._names = dict(names or {})

    @property
    def close_adj(self):
        return self.close * self.factor

    @property
    def open_adj(self):
        return self.open * self.factor

    @property
    def returns(self):
        return self.close_adj.pct_change(fill_method=None)

    @property
    def dates(self):
        return self.close.index

    @property
    def codes(self):
        return list(self.close.columns)

    def name_of(self, code):
        return self._names.get(code, "") or ""


def make_mock_panel(codes=None, n_days=300, seed=42, names=None):
    """10股×n_days随机游走OHLCV合成panel（固定种子，可重复）。"""
    codes = list(codes or DEFAULT_CODES)
    n = len(codes)
    dates = pd.bdate_range("2024-01-02", periods=n_days)
    rng = np.random.default_rng(seed)

    rets = rng.normal(0.0, 0.02, size=(n_days, n))
    close = pd.DataFrame(
        10.0 * np.exp(np.cumsum(rets, axis=0)), index=dates, columns=codes
    )
    open_ = close * (1.0 + rng.normal(0.0, 0.005, size=(n_days, n)))
    hi_noise = np.abs(rng.normal(0.0, 0.005, size=(n_days, n)))
    lo_noise = np.abs(rng.normal(0.0, 0.005, size=(n_days, n)))
    high = pd.DataFrame(
        np.maximum(open_.to_numpy(), close.to_numpy()) * (1.0 + hi_noise),
        index=dates, columns=codes,
    )
    low = pd.DataFrame(
        np.minimum(open_.to_numpy(), close.to_numpy()) * (1.0 - lo_noise),
        index=dates, columns=codes,
    )
    volume = pd.DataFrame(
        rng.integers(100_000, 10_000_000, size=(n_days, n)).astype(float),
        index=dates, columns=codes,
    )
    amount = close * volume
    factor = pd.DataFrame(1.0, index=dates, columns=codes)
    return MockPanel(close, open_, high, low, volume, amount, factor, names=names)


@pytest.fixture
def panel_factory():
    """可定制的合成panel工厂：panel_factory(codes=..., n_days=..., seed=...)。"""
    return make_mock_panel


@pytest.fixture
def mock_panel():
    """默认 10股×300日 合成panel（固定种子42）。"""
    return make_mock_panel()


@pytest.fixture
def patched_panel(mock_panel, monkeypatch):
    """monkeypatch qsys.data.get_panel → 返回合成panel（不触碰真实panel缓存）。"""
    from qsys import data

    monkeypatch.setattr(data, "get_panel", lambda kind="stock", refresh=False: mock_panel)
    return mock_panel


def make_ohlcv(closes, opens=None, highs=None, lows=None, volumes=None,
               amounts=None, start="2024-01-02"):
    """由手工数值构造单标的日K df（index=DatetimeIndex升序，OHLCV+amount全列）。"""
    closes = np.asarray(closes, dtype=float)
    n = len(closes)
    idx = pd.bdate_range(start, periods=n)
    o = np.asarray(opens, dtype=float) if opens is not None else closes.copy()
    h = np.asarray(highs, dtype=float) if highs is not None else np.maximum(o, closes)
    lo = np.asarray(lows, dtype=float) if lows is not None else np.minimum(o, closes)
    v = np.asarray(volumes, dtype=float) if volumes is not None else np.full(n, 1000.0)
    a = np.asarray(amounts, dtype=float) if amounts is not None else closes * v
    return pd.DataFrame(
        {"open": o, "high": h, "low": lo, "close": closes, "volume": v, "amount": a},
        index=idx,
    )


@pytest.fixture
def ohlcv_factory():
    """手工小样本单标的K线工厂（对拍指标用）。"""
    return make_ohlcv
