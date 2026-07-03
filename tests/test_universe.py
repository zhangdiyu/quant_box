# -*- coding: utf-8 -*-
"""qsys.universe.tradeable_mask 三开关逻辑测试（合成panel + monkeypatch list_codes）。"""

import numpy as np
import pandas as pd
import pytest

from qsys import universe


CODES = ["600000.SH", "000001.SZ", "300001.SZ", "688001.SH"]
ST_CODE = "000001.SZ"      # 名称含 *ST
LATE_CODE = "300001.SZ"    # 晚上市（前50日无数据）
HALT_CODE = "600000.SH"    # 中途停牌一天


@pytest.fixture
def small_panel(panel_factory):
    """4股×200日：一只ST、一只晚上市50日、一只在第150日停牌（close NaN+volume 0）。"""
    p = panel_factory(codes=CODES, n_days=200, seed=7)
    p.close.iloc[:50, p.close.columns.get_loc(LATE_CODE)] = np.nan
    p.volume.iloc[:50, p.volume.columns.get_loc(LATE_CODE)] = np.nan
    p.close.iloc[150, p.close.columns.get_loc(HALT_CODE)] = np.nan
    p.volume.iloc[150, p.volume.columns.get_loc(HALT_CODE)] = 0.0
    return p


@pytest.fixture(autouse=True)
def patched_list_codes(monkeypatch):
    df = pd.DataFrame({
        "code": CODES,
        "type": ["stock"] * len(CODES),
        "name": ["浦发银行", "*ST平安", "特锐德", "华兴源创"],
    })
    monkeypatch.setattr(universe.data, "list_codes", lambda kind="all": df.copy())
    return df


class TestRiskCodes:
    def test_st_detected(self):
        assert universe.risk_codes() == {ST_CODE}

    def test_codes_subset(self):
        assert universe.risk_codes(codes=["600000.SH", "300001.SZ"]) == set()
        assert universe.risk_codes(codes=[ST_CODE]) == {ST_CODE}


class TestTradeableMask:
    def test_shape_and_dtype(self, small_panel):
        m = universe.tradeable_mask(panel=small_panel)
        assert m.shape == small_panel.close.shape
        assert m.index.equals(small_panel.dates)
        assert list(m.columns) == small_panel.codes
        assert m.dtypes.eq(bool).all()

    def test_exclude_st_switch(self, small_panel):
        m_on = universe.tradeable_mask(panel=small_panel, exclude_st=True,
                                       min_list_days=0, require_volume=False)
        assert not m_on[ST_CODE].any()           # ST 整列 False
        assert m_on["600000.SH"].all()

        m_off = universe.tradeable_mask(panel=small_panel, exclude_st=False,
                                        min_list_days=0, require_volume=False)
        assert m_off[ST_CODE].all()              # 关闭后不剔除

    def test_min_list_days_switch(self, small_panel):
        m = universe.tradeable_mask(panel=small_panel, exclude_st=False,
                                    min_list_days=120, require_volume=False)
        # 正常股：前119个交易日 False，第120日起 True
        col = m["600000.SH"]
        assert not col.iloc[:119].any()
        assert col.iloc[119:].all()
        # 晚上市股：从第51日才开始计数 → 第 50+120 日起才 True
        late = m[LATE_CODE]
        assert not late.iloc[:169].any()
        assert late.iloc[169:].all()

        m0 = universe.tradeable_mask(panel=small_panel, exclude_st=False,
                                     min_list_days=0, require_volume=False)
        assert m0["600000.SH"].all()             # 关闭后无次新期限制

    def test_require_volume_switch(self, small_panel):
        m = universe.tradeable_mask(panel=small_panel, exclude_st=False,
                                    min_list_days=0, require_volume=True)
        # 停牌日（close NaN + volume 0）为 False
        assert not m[HALT_CODE].iloc[150]
        assert m[HALT_CODE].iloc[149] and m[HALT_CODE].iloc[151]
        # 晚上市股无数据期为 False
        assert not m[LATE_CODE].iloc[:50].any()
        assert m[LATE_CODE].iloc[50:].all()

        m_off = universe.tradeable_mask(panel=small_panel, exclude_st=False,
                                        min_list_days=0, require_volume=False)
        assert m_off[HALT_CODE].iloc[150]        # 关闭后停牌日不剔除

    def test_all_switches_combined(self, small_panel):
        m = universe.tradeable_mask(panel=small_panel)  # 默认三开关全开
        assert not m[ST_CODE].any()
        assert not m[HALT_CODE].iloc[150]
        assert not m["688001.SH"].iloc[:119].any()
        assert m["688001.SH"].iloc[119:].all()
        # 晚上市股：age>=120 从第 169 行起 & 有行情
        assert m[LATE_CODE].iloc[169:].all()
        assert not m[LATE_CODE].iloc[:169].any()

    def test_default_panel_uses_get_panel(self, small_panel, monkeypatch):
        """panel=None 时走 data.get_panel（monkeypatch 验证注入点）。"""
        monkeypatch.setattr(universe.data, "get_panel",
                            lambda kind="stock", refresh=False: small_panel)
        m = universe.tradeable_mask()
        assert m.shape == small_panel.close.shape
