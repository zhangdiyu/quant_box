# -*- coding: utf-8 -*-
"""qsys.data.load_kline 测试：真实文件（data/kline/000001.SZ.parquet）只读验证。

覆盖：qfq 口径（最后一日 qfq == 原始 close）、hfq 口径、limit 参数、缺失文件。
"""

import pandas as pd
import pytest

from qsys import data

CODE = "000001.SZ"
KLINE_FILE = data.KLINE_DIR / f"{CODE}.parquet"

pytestmark = pytest.mark.skipif(
    not KLINE_FILE.exists(), reason=f"真实数据文件缺失: {KLINE_FILE}"
)


@pytest.fixture(scope="module")
def raw():
    df = data.load_kline(CODE)
    assert df is not None
    return df


class TestLoadKlineRaw:
    def test_structure(self, raw):
        assert isinstance(raw.index, pd.DatetimeIndex)
        assert raw.index.is_monotonic_increasing
        for col in ("open", "high", "low", "close", "volume", "amount", "backward_factor"):
            assert col in raw.columns
        assert "code" not in raw.columns   # code 列被剔除
        assert len(raw) > 0

    def test_price_sanity(self, raw):
        tail = raw.tail(250).dropna(subset=["open", "high", "low", "close"])
        assert (tail["high"] >= tail["low"]).all()
        assert (tail["close"] > 0).all()


class TestAdjust:
    def test_qfq_last_day_equals_raw_close(self, raw):
        """qfq = price*factor/latest_factor → 最后一日 scale=1，qfq==原始价。"""
        qfq = data.load_kline(CODE, adjust="qfq")
        for col in ("open", "high", "low", "close"):
            assert qfq[col].iloc[-1] == pytest.approx(raw[col].iloc[-1], abs=1e-4)

    def test_qfq_ratio_consistency(self, raw):
        """任意一日 qfq/raw == factor/latest_factor（抽查首个有效行）。"""
        qfq = data.load_kline(CODE, adjust="qfq")
        f = raw["backward_factor"].ffill().fillna(1.0)
        scale = f / f.iloc[-1]
        i = raw["close"].first_valid_index()
        expect = raw.loc[i, "close"] * scale.loc[i]
        assert qfq.loc[i, "close"] == pytest.approx(expect, abs=1e-4)

    def test_hfq_equals_price_times_factor(self, raw):
        hfq = data.load_kline(CODE, adjust="hfq")
        f = raw["backward_factor"].ffill().fillna(1.0)
        assert hfq["close"].iloc[-1] == pytest.approx(
            raw["close"].iloc[-1] * f.iloc[-1], abs=1e-4)
        # 全序列不变式抽查：hfq = raw*factor（取首个有效行）
        i = raw["close"].first_valid_index()
        assert hfq.loc[i, "close"] == pytest.approx(
            raw.loc[i, "close"] * f.loc[i], abs=1e-4)

    def test_adjust_none_untouched(self, raw):
        again = data.load_kline(CODE, adjust="none")
        pd.testing.assert_series_equal(raw["close"], again["close"])


class TestLimit:
    def test_limit_returns_tail(self, raw):
        df = data.load_kline(CODE, limit=10)
        assert len(df) == 10
        assert df.index.equals(raw.index[-10:])
        pd.testing.assert_frame_equal(df, raw.iloc[-10:])

    def test_limit_one(self, raw):
        df = data.load_kline(CODE, limit=1)
        assert len(df) == 1
        assert df.index[0] == raw.index[-1]

    def test_limit_larger_than_data(self, raw):
        df = data.load_kline(CODE, limit=10 ** 9)
        assert len(df) == len(raw)

    def test_limit_with_qfq(self, raw):
        """limit 在复权之后截取：qfq+limit 的最后一日仍等于原始 close。"""
        df = data.load_kline(CODE, adjust="qfq", limit=5)
        assert len(df) == 5
        assert df["close"].iloc[-1] == pytest.approx(raw["close"].iloc[-1], abs=1e-4)


class TestMissing:
    def test_missing_code_returns_none(self):
        assert data.load_kline("999999.XX") is None
