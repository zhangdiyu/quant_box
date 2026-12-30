"""财报和股本 PIT 回归测试。原始数据、公告和缓存都在临时目录。"""

import importlib.util
import logging
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from qsys import fundamental as fund, neutralize


def _income(rows):
    cols = ["REPORTING_PERIOD", "ANN_DATE", "NET_PRO_EXCL_MIN_INT_INC"]
    return pd.DataFrame(rows, columns=cols).assign(STATEMENT_TYPE=1)


@pytest.fixture
def files(tmp_path, monkeypatch):
    for name in ("INCOME_DIR", "CF_DIR", "BS_DIR", "FUND_DIR"):
        path = tmp_path / name
        path.mkdir()
        monkeypatch.setattr(fund, name, path)
    monkeypatch.setattr(fund, "META_PATH", fund.FUND_DIR / "meta.json")
    monkeypatch.setattr(fund, "_CACHE", {})
    monkeypatch.setattr(fund, "_MKTCAP_CACHE", {})
    monkeypatch.setattr(neutralize, "BS_DIR", fund.BS_DIR)
    monkeypatch.setattr(neutralize, "AUX_DIR", tmp_path / "shares")
    monkeypatch.setattr(neutralize, "AUX_DIR_FALLBACK", tmp_path / "shares_fallback")
    dates = pd.bdate_range("2024-03-01", "2024-05-31")
    panel = SimpleNamespace(codes=["A", "B"], dates=dates)
    monkeypatch.setattr(fund.data, "get_panel", lambda *args, **kwargs: panel)
    return panel


def test_missing_and_late_components_do_not_look_ahead(files):
    # 上年同期累计比当期晚公开，公布前不能拿来算 TTM，也不能把旧年报冒充新一期。
    _income([(20231231, 20240301, 100), (20240331, 20240412, 30),
             (20230331, 20240420, 20)]).to_parquet(fund.INCOME_DIR / "A.parquet")
    # 上年年报晚于当期一季报。
    _income([(20230331, 20230401, 10), (20240331, 20240401, 20),
             (20231231, 20240419, 50)]).to_parquet(fund.INCOME_DIR / "B.parquet")
    daily = fund.get_fund("net_profit_ttm")
    assert daily.loc["2024-04-11", "A"] == 100
    assert daily.loc["2024-04-12":"2024-04-19", "A"].isna().all()
    assert daily.loc["2024-04-22", "A"] == 110  # 周六公告
    assert daily.loc[:"2024-04-18", "B"].isna().all()
    assert daily.loc["2024-04-19", "B"] == 60


def test_revisions_preserve_prefix_and_recompute_both_yoy_terms(files):
    path = fund.INCOME_DIR / "A.parquet"
    rows = [(20220331, 20220420, 10), (20221231, 20230301, 80),
            (20230331, 20230420, 20), (20231231, 20240301, 100),
            (20240331, 20240401, 30)]
    _income(rows).to_parquet(path)
    before = fund.get_fund("net_profit_yoy")
    assert before.loc["2024-04-01", "A"] == pytest.approx(20 / 90)
    # 上年同期更正会同时改变当期 TTM 和同比的基数。旧季度的更正不能造成报告期倒退。
    rows += [(20230331, 20240411, 25), (20240331, 20240416, 40),
             (20220331, 20240418, 105)]
    _income(rows[::-1]).to_parquet(path)
    (fund.INCOME_DIR / ".updated").touch()
    after = fund.get_fund("net_profit_yoy")
    pd.testing.assert_frame_equal(before.loc[:"2024-04-10"], after.loc[:"2024-04-10"])
    assert after.loc["2024-04-11", "A"] == pytest.approx(10 / 95)
    assert after.loc["2024-04-16", "A"] == pytest.approx(20 / 95)
    assert np.isnan(after.loc["2024-04-18", "A"])  # 同比基数为零
    assert fund.get_fund("net_profit_ttm").loc["2024-04-18", "A"] == 115


def test_balance_and_shares_use_actual_announcement_and_revisions(files):
    df = pd.DataFrame({
        "STATEMENT_TYPE": ["2", "1", "2", "1", "1", "1", "1"],
        "REPORTING_PERIOD": [20231231] * 4 + [20240331, 20231231, 20240630],
        "ANN_DATE": [20240301, 20240301, 20240311, 20240312, 20240412, 20240412, 20240416],
        "ACTUAL_ANN_DATE": [None, 20240308, None, None, None, None, None],
        "TOT_SHARE": [9, 10, 99, 11, 12, 80, 100],
        "TOTAL_ASSETS": [90, 100, 990, 110, 120, 800, 1000],
    })
    df.to_parquet(fund.BS_DIR / "A.parquet")
    assets = fund.get_fund("assets")["A"]
    assert assets.loc[:"2024-03-07"].isna().all()
    assert assets.loc["2024-03-08"] == 100
    assert assets.loc["2024-03-12"] == 110
    assert assets.iloc[-1] == 120
    shares = neutralize.build_shares_table()["A"]
    assert shares.loc["2024-03-07"] == 9
    assert shares.loc["2024-03-11"] == 10
    assert shares.loc["2024-03-12"] == 11
    assert shares.iloc[-1] == 12
    files.close = pd.DataFrame(2., index=files.dates, columns=files.codes)
    assert fund.get_mktcap(files)["A"].iloc[-1] == 24
    df.loc[4, "TOT_SHARE"] = 13
    df.to_parquet(fund.BS_DIR / "A.parquet")
    (fund.BS_DIR / ".updated").touch()
    assert neutralize.build_shares_table()["A"].iloc[-1] == 13
    assert fund.get_mktcap(files)["A"].iloc[-1] == 26


def test_legacy_cache_rebuilt_even_without_update_stamp(files):
    historical = pd.DataFrame(999., index=files.dates, columns=files.codes)
    for field in fund.FIELDS:
        historical.to_parquet(fund.FUND_DIR / f"{field}.parquet")
    fund.META_PATH.write_text("{}", encoding="utf-8")
    neutralize.AUX_DIR.mkdir()
    historical.to_parquet(neutralize.AUX_DIR / "shares.parquet")
    df = pd.DataFrame({
        "STATEMENT_TYPE": [1], "REPORTING_PERIOD": ["2023-12-31"],
        "ANN_DATE": ["2024-03-14"], "TOTAL_ASSETS": [120], "TOT_SHARE": [12],
    })
    df.to_parquet(fund.BS_DIR / "A.parquet")
    assets = fund.get_fund("assets")["A"]
    shares = neutralize.build_shares_table()["A"]
    assert assets.loc[:"2024-03-13"].isna().all()
    assert shares.loc[:"2024-03-13"].isna().all()
    assert assets.iloc[-1] == 120
    assert shares.iloc[-1] == 12


def test_incremental_refresh_preserves_versions_and_invalidates_cache(files, monkeypatch):
    # 只模拟 SDK 返回，不登录、不联网。
    monkeypatch.setitem(sys.modules, "AmazingData", SimpleNamespace())
    path = Path(__file__).resolve().parents[1] / "scripts" / "ad_common.py"
    spec = importlib.util.spec_from_file_location("ad_common", path)
    ad = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ad)
    monkeypatch.setattr(ad, "FINANCIAL_TARGETS", {"income": fund.INCOME_DIR})
    initial = _income([(20231231, 20240301, 100)])
    revised = _income([(20231231, 20240308, 150), (20231231, 20240308, 160)])
    target = fund.INCOME_DIR / "A.parquet"
    initial.to_parquet(target)
    assert fund.get_fund("net_profit_ttm")["A"].iloc[-1] == 100
    sdk = SimpleNamespace(get_income=lambda *a, **kw: {"A": revised})
    for _ in range(2):
        ad.pull_financial_batch(sdk, ["A"], logging.getLogger(), ad.upsert_financial_parquet)
    assert len(pd.read_parquet(target)) == 2
    daily = fund.get_fund("net_profit_ttm")["A"]
    assert daily.loc["2024-03-07"] == 100
    assert daily.loc["2024-03-08"] == 160
