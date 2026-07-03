# -*- coding: utf-8 -*-
"""qsys.factor 注册框架测试：load_all_factors 数量 / meta 结构 / compute 返回类型校验。"""

import pandas as pd
import pytest

from qsys import factor as factor_mod
from qsys.factor import (
    factor, list_factors, get_factor, compute_factor, load_all_factors,
)


@pytest.fixture(scope="module", autouse=True)
def loaded():
    """整个模块只扫描导入一次因子文件。"""
    return load_all_factors()


@pytest.fixture
def clean_registry(monkeypatch):
    """临时注册用：用例结束后把测试因子从注册表移除。"""
    added = []

    def register(name, func, **kw):
        factor(name, **kw)(func)
        added.append(name)

    yield register
    for name in added:
        factor_mod._REGISTRY.pop(name, None)


class TestLoadAllFactors:
    def test_count_at_least_34(self, loaded):
        # v3 契约累计内置因子：price7 + volume4 + technical5 + wq10 + paper8 = 34
        assert loaded >= 34
        assert len(list_factors()) >= 34

    def test_meta_structure(self):
        metas = list_factors()
        for m in metas:
            assert set(m) == {"name", "category", "description", "builtin", "module"}
            assert isinstance(m["name"], str) and m["name"]
            assert isinstance(m["category"], str) and m["category"]
            assert isinstance(m["description"], str)
            assert isinstance(m["builtin"], bool)
        # builtin 标志与模块名前缀一致
        for m in metas:
            assert m["builtin"] == m["module"].startswith("builtin_")

    def test_sorted_by_category_then_name(self):
        metas = list_factors()
        keys = [(m["category"], m["name"]) for m in metas]
        assert keys == sorted(keys)

    def test_known_builtins_registered(self):
        names = {m["name"] for m in list_factors()}
        for expect in ("mom_20", "reversal_5", "rsi_14", "amount_ratio_5_20",
                       "wq_alpha101"):
            assert expect in names, f"契约内置因子 {expect} 未注册"

    def test_no_duplicate_names(self):
        names = [m["name"] for m in list_factors()]
        assert len(names) == len(set(names))


class TestGetFactor:
    def test_get_known(self):
        fd = get_factor("mom_20")
        assert fd.name == "mom_20"
        assert callable(fd.func)

    def test_get_unknown_raises(self):
        with pytest.raises(KeyError):
            get_factor("__no_such_factor__")


class TestComputeFactor:
    def test_returns_dataframe_with_panel_shape(self, mock_panel):
        out = compute_factor("mom_20", panel=mock_panel)
        assert isinstance(out, pd.DataFrame)
        assert out.index.equals(mock_panel.dates)
        assert list(out.columns) == mock_panel.codes
        # 20日动量 = close_adj.pct_change(20)：前20行全 NaN，之后有值
        assert out.iloc[:20].isna().all().all()
        assert out.iloc[20:].notna().all().all()

    def test_uses_monkeypatched_get_panel_when_none(self, patched_panel, clean_registry):
        clean_registry("__t_echo", lambda p: p.close * 0.0 + 1.0,
                       category="test", description="常数因子")
        out = compute_factor("__t_echo", panel=None)  # 走 mock 的 get_panel
        assert out.shape == patched_panel.close.shape
        assert (out == 1.0).all().all()

    def test_bad_return_type_raises(self, mock_panel, clean_registry):
        clean_registry("__t_bad_list", lambda p: [1, 2, 3],
                       category="test", description="非法返回")
        with pytest.raises(TypeError):
            compute_factor("__t_bad_list", panel=mock_panel)

        clean_registry("__t_bad_series", lambda p: p.close.iloc[:, 0],
                       category="test", description="Series也非法")
        with pytest.raises(TypeError):
            compute_factor("__t_bad_series", panel=mock_panel)

    def test_reregister_overrides(self, clean_registry):
        clean_registry("__t_dup", lambda p: p.close, category="test")
        clean_registry("__t_dup", lambda p: p.open, category="test2")
        assert get_factor("__t_dup").category == "test2"  # 同名覆盖（热重载语义）

    def test_no_lookahead_smoke(self, mock_panel):
        """防未来函数冒烟：截断最后一天重算，历史因子值不得改变（抽查 mom_20）。"""
        full = compute_factor("mom_20", panel=mock_panel)

        import tests.conftest as C
        trunc = C.MockPanel(
            mock_panel.close.iloc[:-1], mock_panel.open.iloc[:-1],
            mock_panel.high.iloc[:-1], mock_panel.low.iloc[:-1],
            mock_panel.volume.iloc[:-1], mock_panel.amount.iloc[:-1],
            mock_panel.factor.iloc[:-1],
        )
        part = compute_factor("mom_20", panel=trunc)
        pd.testing.assert_frame_equal(full.iloc[:-1], part)
