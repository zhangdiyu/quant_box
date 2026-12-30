"""使用小面板验证因子评估的截止日期、成本方向和持有期。"""
import numpy as np
import pandas as pd
import pytest

from qsys import backtest as bt


def run(**kw):
    return bt.run_backtest("synthetic", save=False, universe_filter=False,
                           min_stocks=4, quantiles=2, **kw)


def test_future_prices_cannot_affect_labels_or_factor(patched_panel, monkeypatch):
    p = patched_panel
    end = p.dates[120]
    def synthetic(name, panel):
        assert panel.dates[-1] == panel.close.index[-1] == end
        return panel.close
    monkeypatch.setattr(bt, "compute_factor", synthetic)
    before = run(end=end, horizon=5)
    assert before["dates"][-1] == str(p.dates[119].date())
    assert before["ic"]["series"][-4:] == [None]*4
    assert before["ic"]["series"][-5] is not None
    p.close.iloc[121:, :] *= np.arange(1, 11)
    after = run(end=end, horizon=5)
    for key in ("ic", "quantile_stats", "quantile_cum", "yearly"):
        assert before[key] == after[key]


def test_costs_on_both_legs_and_first_day_drawdown(patched_panel, monkeypatch):
    p = patched_panel
    p.close.loc[:, :] = 10.
    values = np.broadcast_to(np.arange(10), p.close.shape).copy()
    values[1::2] = values[1::2, ::-1]
    f = pd.DataFrame(values, index=p.dates, columns=p.codes)
    monkeypatch.setattr(bt, "compute_factor", lambda *_: f)
    result = run(cost_bps=10)
    curves = result["quantile_cum"]
    assert curves["long_short"][:2] == pytest.approx([.998, .998 * .996])
    assert curves["Q1"][0] == curves["Q2"][0] == .999
    assert bt._perf_stats(pd.Series([-.2, .1]))["max_dd"] == pytest.approx(-.2)
    with pytest.raises(ValueError):
        run(cost_bps=-10)


def test_missing_future_quote_cannot_rewrite_group(patched_panel, monkeypatch):
    p = patched_panel
    p.close.loc[:, :] = 10.
    p.close.iloc[1, -1] = np.nan
    p.close.iloc[1, -2] = 15.
    f = pd.DataFrame(np.broadcast_to(np.arange(10), p.close.shape), index=p.dates, columns=p.codes)
    monkeypatch.setattr(bt, "compute_factor", lambda *_: f)
    r = run()
    # 5 个等权成员中 1 个次日无报价，另 1 个涨 50%，该组收益仍为 10%。
    assert r["quantile_cum"]["Q2"][0] == pytest.approx(1.1)


def test_suspended_position_keeps_its_weight_until_resumption(patched_panel, monkeypatch):
    p = patched_panel
    p.close.loc[:, :] = 10.
    p.close.iloc[1:3, -1] = np.nan
    p.close.iloc[3:, -1] = 15.
    f = pd.DataFrame(np.broadcast_to(np.arange(10), p.close.shape).copy(), index=p.dates, columns=p.codes)
    f.iloc[1:, -1] = -10.  # 无报价时想调出也无法卖出
    monkeypatch.setattr(bt, "compute_factor", lambda *_: f)
    r = run()
    assert r["quantile_cum"]["Q2"][:4] == pytest.approx([1., 1., 1.1, 1.1])
    assert r["quantile_cum"]["Q1"][:4] == pytest.approx([1.] * 4)


def test_sparse_day_ages_existing_sleeves(patched_panel, monkeypatch):
    p = patched_panel
    p.close.loc[:, :] = 10.
    p.close.iloc[2:, :] = 11.
    f = pd.DataFrame(np.broadcast_to(np.arange(10, dtype=float), p.close.shape).copy(),
                     index=p.dates, columns=p.codes)
    f.iloc[1, :] = np.nan
    monkeypatch.setattr(bt, "compute_factor", lambda *_: f)
    r = run(horizon=2)
    assert r["quantile_cum"]["Q2"][:3] == pytest.approx([1., 1.05, 1.05])
    assert r["ic"]["series"][1] is None


def test_timing_factor_uses_the_same_cutoff(patched_panel, monkeypatch):
    from qsys import factor, timing
    p = patched_panel
    def synthetic(name, panel):
        assert panel.close.index[-1] == p.dates[90]
        return panel.close
    monkeypatch.setattr(factor, "compute_factor", synthetic)
    col = timing._load_factor_column("synthetic", p.codes[0], p.dates[90])
    assert len(col) == 91


def test_multiday_horizon_counts_each_daily_move_once(patched_panel, monkeypatch):
    p = patched_panel
    p.close.loc[:, :] = 10.
    p.close.iloc[10:, :] = 11.
    f = pd.DataFrame(np.broadcast_to(np.arange(10), p.close.shape), index=p.dates, columns=p.codes)
    monkeypatch.setattr(bt, "compute_factor", lambda *_: f)
    r = run(horizon=5)
    assert r["quantile_cum"]["Q2"][-1] == pytest.approx(1.1)
    assert r["quantile_cum"]["long_short"][-1] == 1.
