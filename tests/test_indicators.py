# -*- coding: utf-8 -*-
"""qsys.indicators 测试：手工小样本对拍 + 值域 + 边界（空/3行/h==l）。"""

import math

import numpy as np
import pandas as pd
import pytest

from qsys import indicators as ind


# ---------------------------------------------------------------------------
# 均线族 / BBI —— 手工对拍
# ---------------------------------------------------------------------------

class TestMA:
    def test_ma5_hand_calc(self, ohlcv_factory):
        df = ohlcv_factory([10, 11, 12, 13, 14, 15, 16])
        out = ind.ma(df, periods=(5,))
        assert list(out.columns) == ["MA5"]
        assert out["MA5"].iloc[:4].isna().all()  # 不足窗口期 NaN
        assert out["MA5"].iloc[4] == pytest.approx(12.0)   # (10+..+14)/5
        assert out["MA5"].iloc[5] == pytest.approx(13.0)
        assert out["MA5"].iloc[6] == pytest.approx(14.0)

    def test_default_columns_and_alignment(self, ohlcv_factory):
        df = ohlcv_factory(np.linspace(10, 20, 70))
        out = ind.ma(df)
        assert list(out.columns) == ["MA5", "MA10", "MA20", "MA60"]
        assert out.index.equals(df.index)
        assert out["MA60"].iloc[:59].isna().all()
        assert out["MA60"].notna().iloc[59:].all()


class TestBBI:
    def test_constant_series(self, ohlcv_factory):
        df = ohlcv_factory([8.0] * 30)
        s = ind.bbi(df)
        assert s.name == "BBI"
        assert s.iloc[:23].isna().all()          # 最长窗口 24
        assert s.iloc[23:].eq(8.0).all()

    def test_hand_calc_linear(self, ohlcv_factory):
        df = ohlcv_factory(np.arange(1.0, 31.0))  # 1..30
        s = ind.bbi(df)
        # 第24行(idx=23, close=24)：MA3=23, MA6=21.5, MA12=18.5, MA24=12.5
        assert s.iloc[23] == pytest.approx((23 + 21.5 + 18.5 + 12.5) / 4.0)


# ---------------------------------------------------------------------------
# MACD
# ---------------------------------------------------------------------------

class TestMACD:
    def test_constant_series_all_zero(self, ohlcv_factory):
        df = ohlcv_factory([10.0] * 60)
        out = ind.macd(df)
        assert list(out.columns) == ["DIF", "DEA", "MACD"]
        assert np.allclose(out.to_numpy(), 0.0)

    def test_uptrend_sign_and_identity(self, ohlcv_factory):
        df = ohlcv_factory(np.linspace(10, 30, 80))
        out = ind.macd(df)
        # 持续上涨：快线在慢线上方 → DIF > 0
        assert (out["DIF"].iloc[30:] > 0).all()
        # 恒等式 MACD = 2*(DIF-DEA)
        assert np.allclose(out["MACD"], 2.0 * (out["DIF"] - out["DEA"]))

    def test_first_bar_values(self, ohlcv_factory):
        # adjust=False 的 ewm 首值 = 首个 close → DIF[0]=0, DEA[0]=0
        df = ohlcv_factory([10.0, 12.0, 11.0])
        out = ind.macd(df)
        assert out["DIF"].iloc[0] == pytest.approx(0.0)
        assert out["MACD"].iloc[0] == pytest.approx(0.0)


# ---------------------------------------------------------------------------
# KDJ —— 值域 + 走平边界
# ---------------------------------------------------------------------------

class TestKDJ:
    def test_flat_window_neutral_50(self, ohlcv_factory):
        # 已知走平边界：hhv==llv → RSV=50 → K=D=J=50
        df = ohlcv_factory([10.0] * 20)
        out = ind.kdj(df)
        assert out.iloc[:8].isna().all().all()   # 不足 n=9 窗口 NaN
        tail = out.iloc[8:]
        assert np.allclose(tail["K"], 50.0)
        assert np.allclose(tail["D"], 50.0)
        assert np.allclose(tail["J"], 50.0)

    def test_value_ranges(self, mock_panel):
        code = mock_panel.codes[0]
        df = pd.DataFrame({
            "open": mock_panel.open[code], "high": mock_panel.high[code],
            "low": mock_panel.low[code], "close": mock_panel.close[code],
            "volume": mock_panel.volume[code], "amount": mock_panel.amount[code],
        })
        out = ind.kdj(df).dropna()
        # K/D 是 [0,100] 内 RSV 的 ewm 平滑，必落在 [0,100]
        assert out["K"].between(0, 100).all()
        assert out["D"].between(0, 100).all()
        # J = 3K-2D 允许出界但有限
        assert np.isfinite(out["J"]).all()

    def test_extreme_up_close_at_high(self, ohlcv_factory):
        # 收盘价持续=区间最高 → RSV=100 → K 趋近 100 且 J>=K
        closes = np.linspace(10, 40, 40)
        df = ohlcv_factory(closes, highs=closes, lows=closes * 0.9)
        out = ind.kdj(df).dropna()
        assert out["K"].iloc[-1] > 95
        assert out["J"].iloc[-1] >= out["K"].iloc[-1]


# ---------------------------------------------------------------------------
# RSI —— 值域 + 单边/走平边界
# ---------------------------------------------------------------------------

class TestRSI:
    def test_all_up_is_100(self, ohlcv_factory):
        df = ohlcv_factory(np.arange(10.0, 40.0))  # 严格上涨
        out = ind.rsi(df, periods=(6,))
        assert list(out.columns) == ["RSI6"]
        assert np.allclose(out["RSI6"].iloc[1:], 100.0)

    def test_all_down_is_0(self, ohlcv_factory):
        df = ohlcv_factory(np.arange(40.0, 10.0, -1.0))
        out = ind.rsi(df, periods=(6,))
        assert np.allclose(out["RSI6"].iloc[1:], 0.0)

    def test_flat_neutral_50(self, ohlcv_factory):
        # 已知走平边界：无任何波动 → RSI=50（首日 diff 为 NaN）
        df = ohlcv_factory([10.0] * 15)
        out = ind.rsi(df)
        assert list(out.columns) == ["RSI6", "RSI12", "RSI24"]
        assert out.iloc[0].isna().all()
        assert np.allclose(out.iloc[1:].to_numpy(), 50.0)

    def test_value_range(self, mock_panel):
        code = mock_panel.codes[1]
        df = pd.DataFrame({
            "open": mock_panel.open[code], "high": mock_panel.high[code],
            "low": mock_panel.low[code], "close": mock_panel.close[code],
            "volume": mock_panel.volume[code], "amount": mock_panel.amount[code],
        })
        out = ind.rsi(df).dropna()
        assert ((out >= 0) & (out <= 100)).all().all()


# ---------------------------------------------------------------------------
# BOLL —— 手工对拍
# ---------------------------------------------------------------------------

class TestBoll:
    def test_hand_calc(self, ohlcv_factory):
        df = ohlcv_factory(np.arange(1.0, 26.0))  # 1..25
        out = ind.boll(df)  # n=20, k=2
        assert list(out.columns) == ["MID", "UPPER", "LOWER"]
        assert out.iloc[:19].isna().all().all()
        # 第20行(1..20)：MID=10.5，样本std=sqrt(35)
        std = math.sqrt(35.0)
        assert out["MID"].iloc[19] == pytest.approx(10.5)
        assert out["UPPER"].iloc[19] == pytest.approx(10.5 + 2 * std)
        assert out["LOWER"].iloc[19] == pytest.approx(10.5 - 2 * std)
        # 第25行(6..25)：MID=15.5
        assert out["MID"].iloc[24] == pytest.approx(15.5)


# ---------------------------------------------------------------------------
# ATR / DMI / VOL_MA
# ---------------------------------------------------------------------------

class TestATRDMIVolMA:
    def test_atr_hand_calc(self, ohlcv_factory):
        # 每日 h-l=1 且无跳空 → TR恒为1 → ATR=1
        closes = np.full(20, 10.0)
        df = ohlcv_factory(closes, highs=closes + 0.5, lows=closes - 0.5)
        s = ind.atr(df, n=5)
        assert s.name == "ATR"
        assert s.iloc[:4].isna().all()
        assert np.allclose(s.iloc[4:], 1.0)

    def test_dmi_flat_no_crash(self, ohlcv_factory):
        # 连续 h==l 走平：除零保护，PDI/MDI 为 0 而非 inf/NaN
        closes = np.full(40, 10.0)
        df = ohlcv_factory(closes, highs=closes, lows=closes)
        out = ind.dmi(df)
        assert list(out.columns) == ["PDI", "MDI", "ADX", "ADXR"]
        tail = out[["PDI", "MDI"]].iloc[14:]
        assert np.allclose(tail.to_numpy(), 0.0)
        assert np.isfinite(out.dropna().to_numpy()).all()

    def test_vol_ma_hand_calc(self, ohlcv_factory):
        vols = np.array([100, 200, 300, 400, 500, 600], dtype=float)
        df = ohlcv_factory(np.full(6, 10.0), volumes=vols)
        out = ind.vol_ma(df)
        assert list(out.columns) == ["VMA5", "VMA10"]
        assert out["VMA5"].iloc[4] == pytest.approx(300.0)
        assert out["VMA5"].iloc[5] == pytest.approx(400.0)
        assert out["VMA10"].isna().all()  # 只有6行


# ---------------------------------------------------------------------------
# compute_indicators —— JSON 安全输出
# ---------------------------------------------------------------------------

class TestComputeIndicators:
    def test_flat_dict_nan_to_none(self, ohlcv_factory):
        df = ohlcv_factory([10, 11, 12, 13, 14, 15, 16])
        out = ind.compute_indicators(df, ["ma", "macd", "bogus"])
        assert set(out) == {"MA5", "MA10", "MA20", "MA60", "DIF", "DEA", "MACD"}
        for key, vals in out.items():
            assert isinstance(vals, list) and len(vals) == len(df)
        assert out["MA5"][0] is None            # NaN → None
        assert out["MA5"][4] == pytest.approx(12.0)
        assert all(v is None for v in out["MA60"])

    def test_series_indicator_uses_name(self, ohlcv_factory):
        df = ohlcv_factory([10.0] * 30)
        out = ind.compute_indicators(df, ["bbi", "atr"])
        assert set(out) == {"BBI", "ATR"}

    def test_empty_inputs(self, ohlcv_factory):
        assert ind.compute_indicators(None, ["ma"]) == {}
        assert ind.compute_indicators(ohlcv_factory([1, 2, 3]).iloc[0:0], ["ma"]) == {}
        assert ind.compute_indicators(ohlcv_factory([1, 2, 3]), None) == {}


# ---------------------------------------------------------------------------
# detect_gaps —— 手工构造缺口 + 边界
# ---------------------------------------------------------------------------

def _gap_df(ohlcv_factory):
    """5日手工K线（日期 01-02,03,04,05,08）：

    day1(01-03) 向上缺口 [10.0, 10.2]（day0.high=10.0 < day1.low=10.2），
        pct=(10.2-10)/10=0.02；day4 区间 [9.92,10.6] 完全覆盖 → 回补于 01-08。
    day3(01-05) 向下缺口 [9.9, 10.5]（day3.high=9.9 < day2.low=10.5），
        pct=(9.9-10.5)/10.5≈-0.0571；day4 low=9.92>9.9 未穿越 → 未回补。
    day3→day4 的微小跳空 (9.92-9.9)/9.9≈0.002 < 0.005 → 被阈值过滤。
    """
    highs = [10.0, 11.0, 11.5, 9.9, 10.6]
    lows = [9.0, 10.2, 10.5, 9.4, 9.92]
    closes = [9.5, 10.5, 11.0, 9.6, 10.3]
    return ohlcv_factory(closes, highs=highs, lows=lows)


class TestDetectGaps:
    def test_hand_calc_up_and_down(self, ohlcv_factory):
        gaps = ind.detect_gaps(_gap_df(ohlcv_factory), min_gap_pct=0.005)
        assert len(gaps) == 2
        up, down = gaps[0], gaps[1]

        assert up["kind"] == "up"
        assert up["date"] == "2024-01-03"
        assert up["low"] == pytest.approx(10.0)
        assert up["high"] == pytest.approx(10.2)
        assert up["pct"] == pytest.approx(0.02)
        assert up["filled"] is True
        assert up["filled_date"] == "2024-01-08"

        assert down["kind"] == "down"
        assert down["date"] == "2024-01-05"
        assert down["low"] == pytest.approx(9.9)
        assert down["high"] == pytest.approx(10.5)
        assert down["pct"] == pytest.approx((9.9 - 10.5) / 10.5, abs=1e-4)
        assert down["filled"] is False
        assert down["filled_date"] is None

    def test_small_gap_filtered(self, ohlcv_factory):
        # 幅度 0.2% < 阈值 0.5% → 不保留
        df = ohlcv_factory([10.0, 10.05], highs=[10.0, 10.1], lows=[9.9, 10.02])
        assert ind.detect_gaps(df) == []
        # 调低阈值则保留
        assert len(ind.detect_gaps(df, min_gap_pct=0.001)) == 1

    def test_edges(self, ohlcv_factory):
        assert ind.detect_gaps(None) == []
        assert ind.detect_gaps(ohlcv_factory([10.0])) == []          # 单行
        flat = ohlcv_factory([10.0, 10.0, 10.0], highs=[10] * 3, lows=[10] * 3)
        assert ind.detect_gaps(flat) == []                            # h==l 走平无缺口

    def test_sorted_and_schema(self, ohlcv_factory):
        gaps = ind.detect_gaps(_gap_df(ohlcv_factory), min_gap_pct=0.005)
        assert [g["date"] for g in gaps] == sorted(g["date"] for g in gaps)
        for g in gaps:
            assert set(g) == {"date", "kind", "low", "high", "pct", "filled", "filled_date"}


# ---------------------------------------------------------------------------
# support_resistance / volume_profile —— 边界
# ---------------------------------------------------------------------------

class TestSupportResistance:
    def test_empty(self):
        out = ind.support_resistance(None)
        assert out == {"supports": [], "resistances": [], "last_close": None}

    def test_three_rows(self, ohlcv_factory):
        df = ohlcv_factory([10.0, 11.0, 10.5],
                           highs=[10.5, 11.5, 11.0], lows=[9.5, 10.5, 10.0])
        out = ind.support_resistance(df)
        assert out["last_close"] == pytest.approx(10.5)
        assert all(s["price"] < 10.5 for s in out["supports"])
        assert all(r["price"] > 10.5 for r in out["resistances"])

    def test_flat_h_eq_l(self, ohlcv_factory):
        # 全程 h==l==close 走平：不得崩溃
        closes = np.full(150, 10.0)
        df = ohlcv_factory(closes, highs=closes, lows=closes)
        out = ind.support_resistance(df)
        assert out["last_close"] == pytest.approx(10.0)
        assert isinstance(out["supports"], list)
        assert isinstance(out["resistances"], list)

    def test_random_walk_invariants(self, mock_panel):
        code = mock_panel.codes[2]
        df = pd.DataFrame({
            "open": mock_panel.open[code], "high": mock_panel.high[code],
            "low": mock_panel.low[code], "close": mock_panel.close[code],
            "volume": mock_panel.volume[code], "amount": mock_panel.amount[code],
        })
        out = ind.support_resistance(df)
        lc = out["last_close"]
        assert len(out["supports"]) <= 8 and len(out["resistances"]) <= 8
        for side, cmp_ok in (("supports", lambda p: p < lc), ("resistances", lambda p: p > lc)):
            items = out[side]
            assert all(cmp_ok(x["price"]) for x in items)
            assert all(1 <= x["strength"] <= 5 for x in items)
            # strength 降序
            assert all(items[i]["strength"] >= items[i + 1]["strength"]
                       for i in range(len(items) - 1))


class TestVolumeProfile:
    def test_amount_conserved(self, ohlcv_factory):
        closes = np.linspace(10, 20, 30)
        amounts = np.full(30, 1000.0)
        df = ohlcv_factory(closes, amounts=amounts)
        out = ind.volume_profile(df, lookback=30, bins=6)
        assert len(out) == 6
        assert sum(b["amount"] for b in out) == pytest.approx(30_000.0, rel=1e-6)
        # 价格桶升序且相邻衔接
        for i in range(len(out) - 1):
            assert out[i]["price_high"] == pytest.approx(out[i + 1]["price_low"])

    def test_flat_degenerate(self, ohlcv_factory):
        closes = np.full(10, 10.0)
        df = ohlcv_factory(closes, highs=closes, lows=closes)
        out = ind.volume_profile(df)  # hi<=lo 退化保护
        assert len(out) == 24
        assert sum(b["amount"] for b in out) > 0

    def test_empty(self):
        assert ind.volume_profile(None) == []
