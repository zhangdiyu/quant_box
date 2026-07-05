# -*- coding: utf-8 -*-

import pandas as pd

from webapp import server


def test_code_search_supports_name_and_pinyin(monkeypatch):
    frame = pd.DataFrame([
        {
            "code": "600519.SH", "type": "stock", "name": "贵州茅台",
            "_initials": "gzmt", "_pinyin": "guizhoumaotai",
        },
        {
            "code": "159516.SZ", "type": "etf", "name": "半导体设备ETF",
            "_initials": "bdtsbetf", "_pinyin": "bandaotishebeietf",
        },
    ])
    monkeypatch.setattr(server, "_code_search_frame", lambda: frame)

    assert server.api_codes.__wrapped__("贵州", "all", 20)[0]["code"] == "600519.SH"
    assert server.api_codes.__wrapped__("gzmt", "all", 20)[0]["code"] == "600519.SH"
    assert server.api_codes.__wrapped__("guizhou", "all", 20)[0]["code"] == "600519.SH"
