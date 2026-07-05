# -*- coding: utf-8 -*-

import numpy as np
import pandas as pd

from qsys import bbi_main


def test_bbi_main_has_no_future_dependency():
    rng = np.random.default_rng(7)
    idx = pd.date_range("2024-01-01", periods=300, freq="B")
    close = pd.Series(10 * np.exp(np.cumsum(rng.normal(0.001, 0.018, len(idx)))), index=idx)
    df = pd.DataFrame({
        "open": close * (1 + rng.normal(0, 0.004, len(idx))),
        "high": close * 1.02,
        "low": close * 0.98,
        "close": close,
        "volume": rng.integers(1000, 5000, len(idx)),
    }, index=idx)
    full = bbi_main.compute(df)
    cut = bbi_main.compute(df.iloc[:240])
    pd.testing.assert_frame_equal(full.iloc[:240], cut)
