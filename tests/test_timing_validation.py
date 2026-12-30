"""合成行情，覆盖留出隔离、按时选参、成交、信号归因和外部入口。"""
import json

import numpy as np
import pandas as pd
import pytest

from qsys import cli, data, timing, timing_validation as tv

CODE = "510300.SH"
WINDOW = dict(train_days=80, test_days=25, holdout_days=30)


@pytest.fixture
def bars(monkeypatch, ohlcv_factory):
    i = np.arange(192)
    df = ohlcv_factory(10 + np.sin(i/4) + i/150, opens=10 + np.sin(i/4-.2) + i/150)
    monkeypatch.setattr(data, "load_kline", lambda code, **kw: df.copy())
    return df


def check(**kw):
    return tv.validate_timing(CODE, **{**WINDOW, **kw})


def test_reserved_prices_do_not_affect_research(bars):
    original = check()
    assert original["holdout"] is None
    assert len(original["sensitivity"]) == 5
    assert original["checks"]["prefix_count"] == 4
    assert original["walk_forward"]["n_days"] == 82
    assert original["holdout_start"] == str(bars.index[-30].date())
    assert original["folds"][-1]["stats"]["n_days"] == 7
    bars.iloc[-30:, :] = np.nan
    assert original == check()  # 留出区间即使损坏也不影响研究
    with pytest.raises(ValueError, match="行情字段"):
        check(evaluate_holdout=True)


@pytest.mark.parametrize("strategy", ["dual_ma", "signal_score"])
def test_grid_is_diagnostic_only(bars, strategy, monkeypatch):
    with_grid = check(strategy=strategy)
    grid = with_grid["surface"]
    assert len(grid) == 9
    assert len({tuple(x["params"].items()) for x in grid}) == 9
    assert grid[0]["total_return"] == with_grid["baseline"]["total_return"]
    assert grid[0]["max_dd"] == with_grid["baseline"]["max_dd"]
    monkeypatch.setattr(tv, "_diagnostics", lambda _, candidates: candidates)
    no_grid = check(strategy=strategy)
    assert {**with_grid, "surface": []} == no_grid


def test_freeze_and_explicit_reveal(bars):
    r = check()
    bars.loc[bars.index[-1] + pd.Timedelta(days=1)] = bars.iloc[-1]
    opts = dict(evaluate_holdout=True, expected_snapshot=r["snapshot"])
    with pytest.raises(ValueError, match="行情或交易日历"):
        check(**opts)
    revealed = check(end=r["holdout_end"], **opts)
    assert revealed["holdout"]["n_days"] == 30
    for key in ("baseline", "walk_forward", "folds", "selected_params", "snapshot"):
        assert revealed[key] == r[key]
    bars.iloc[7, 0] += .1
    with pytest.raises(ValueError, match="行情或交易日历"):
        check(end=r["holdout_end"], **opts)


def test_rolling_is_causal_and_compounds_continuously(bars):
    r = check()
    folds = r["folds"]
    for f in folds:
        assert f["train_end"] < f["start"] <= f["end"] < r["holdout_start"]
    assert np.prod([1 + f["stats"]["total_return"] for f in folds]) == pytest.approx(
        1 + r["walk_forward"]["total_return"])
    assert sum(f["stats"]["n_trades"] for f in folds) == r["walk_forward"]["n_trades"]
    bars.iloc[105:, :4] *= 1.2
    altered = check()
    assert altered["folds"][0] == folds[0]
    assert altered["folds"][1]["params"] == folds[1]["params"]


def test_detect_leakage(monkeypatch, bars):
    def bad(df, params, code):
        return df.close.shift(-1).notna().astype(float)
    monkeypatch.setitem(timing._STRATEGIES["macd"], "func", bad)
    with pytest.raises(ValueError, match="前缀检查失败"):
        check(strategy="macd")


def test_shared_execution_next_open_no_fill_on_suspension(ohlcv_factory):
    df = ohlcv_factory([10, 11, 13, 13, 9], opens=[10, 11, 12, 13, 10],
                       volumes=[100, 0, 200, 0, 200])
    ret, pos, trades = timing._execute(df, [1, 0, -1, 0, 0], .01)
    assert list(pos) == [0, 0, 1, 1, 0]
    assert trades[0]["entry_price"] == 12
    assert trades[0]["exit_price"] == 10
    assert np.prod(1+ret) == pytest.approx(10*.99/(12*1.01))
    assert timing._execute(df, [1, -1, 0, 0, 0], 0)[2] == []


def test_costs_and_one_position_across_folds(bars, monkeypatch):
    monkeypatch.setitem(timing._STRATEGIES["macd"], "func",
                        lambda df, p, code: pd.Series(1., index=df.index))
    r = check(strategy="macd", cost_bps=100, slippage_bps=0)
    assert r["baseline"] == r["walk_forward"]
    assert r["baseline"]["n_trades"] == 1
    gross = bars.close.iloc[-31] / bars.open.iloc[80]
    assert 1 + r["walk_forward"]["total_return"] == pytest.approx(gross/1.01)
    assert 1 + r["stressed"]["total_return"] == pytest.approx(gross/1.02)
    assert tv._growth_dd([-.25, .1])[1] == pytest.approx(.25)


def test_ablation_and_api(bars):
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from webapp.routers.signals import router
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    url = "/api/timing/validate"
    body = dict(code=CODE, strategy="signal_score", **WINDOW)
    rsp = client.post(url, json=body)
    assert rsp.status_code == 200, rsp.text
    result = rsp.json()
    assert len(result["ablation"]) == 7 and result["holdout"] is None
    assert client.post(url, json={**body, "evaluate_holdout": "false"}).status_code == 400
    assert client.post(url, json={**body, "code": ""}).status_code == 400
    bars.drop(columns="volume", inplace=True)
    assert client.post(url, json=body).status_code == 400


@pytest.mark.parametrize("arg", [
    {"cost_bps": -1}, {"slippage_bps": np.nan}, {"cost_bps": 5000},
    {"test_days": 0}, {"train_days": 500}, {"strategy": "factor"},
    {"strategy": "event_trailing"}, {"params": {"fast": 30, "slow": 10}},
    {"params": {"fast": 2.5}}, {"params": {"unsupported": 1}},
])
def test_invalid_options(bars, arg):
    with pytest.raises(ValueError):
        check(**arg)


def test_cli_outputs_one_record_per_code(bars, capsys):
    cli.main(["validate-timing", CODE, "510050.SH", "--train-days", "80",
              "--test-days", "25", "--holdout-days", "30"])
    reports = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [r["code"] for r in reports] == [CODE, "510050.SH"]
    assert all(r["holdout"] is None for r in reports)


def test_no_future_scaling_or_backward_fill(tmp_path, monkeypatch, ohlcv_factory):
    df = ohlcv_factory([10., 10., 10., 10.])
    df["backward_factor"] = [np.nan, np.nan, 3., 3.3]
    s = data.effective_backward_factor(df)
    assert list(s) == pytest.approx([1., 1., 1., 1.1])
    assert data._causal_factor(df[["backward_factor"]]).iloc[:, 0].tolist() == pytest.approx(list(s))
    monkeypatch.setattr(data, "KLINE_DIR", tmp_path)
    df.to_parquet(tmp_path / f"{CODE}.parquet")
    historical = data.load_kline(CODE, adjust="qfq", asof=df.index[2])
    assert list(historical.close) == [10., 10., 10.]
