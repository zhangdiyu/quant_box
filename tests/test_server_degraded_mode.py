# -*- coding: utf-8 -*-
"""服务在没有 Panel / 单股本地K线时的降级行为。"""

import pandas as pd

from webapp import server


def test_panel_capability_missing_does_not_build(monkeypatch, tmp_path):
    monkeypatch.setattr(server.data, "PANEL_ROOT", tmp_path / "panel")
    monkeypatch.setattr(server.data, "panel_meta", lambda kind="stock": None)

    status = server._panel_capability()

    assert status["available"] is False
    assert "完整Panel" in status["reason"]


def test_missing_kline_is_fetched_on_demand(monkeypatch):
    dates = pd.to_datetime(["2026-07-02", "2026-07-03"])
    fetched = pd.DataFrame(
        {
            "open": [10.0, 10.2],
            "high": [10.3, 10.5],
            "low": [9.9, 10.1],
            "close": [10.2, 10.4],
            "volume": [100, 120],
            "amount": [1000.0, 1248.0],
        },
        index=dates,
    )
    reads = iter([None, fetched])
    monkeypatch.setattr(server.data, "load_kline", lambda code, adjust="none": next(reads))
    monkeypatch.setattr(
        server.qlive,
        "live_kline_merge",
        lambda code, days=500: {"ok": True, "new_rows": 2},
    )

    result, refresh = server._load_kline_with_live_fallback("600519.SH", "qfq")

    assert result is fetched
    assert refresh["ok"] is True
