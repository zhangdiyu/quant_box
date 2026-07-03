# -*- coding: utf-8 -*-
"""qsys.journal 测试：FIFO 配对 / 部分成交 / 校验错误。

存储路径常量 JOURNAL_PATH 用 monkeypatch 指到 tmp_path，绝不触碰 data/journal.json；
data.list_codes / data.load_kline 也一并 mock，测试不读真实数据。
"""

import json

import pandas as pd
import pytest

from qsys import journal


CODES = ["600000.SH", "000001.SZ", "300001.SZ"]


@pytest.fixture(autouse=True)
def isolated_journal(tmp_path, monkeypatch):
    """每个用例独立的 journal.json + mock 掉数据层依赖。"""
    monkeypatch.setattr(journal, "JOURNAL_PATH", tmp_path / "journal.json")

    codes_df = pd.DataFrame({
        "code": CODES,
        "type": ["stock"] * len(CODES),
        "name": ["浦发银行", "平安银行", "特锐德"],
    })
    monkeypatch.setattr(journal.data, "list_codes",
                        lambda kind="all": codes_df.copy())

    def fake_load_kline(code, adjust="none", limit=None):
        if code == "300001.SZ":
            return None  # 模拟无K线数据
        idx = pd.DatetimeIndex([pd.Timestamp("2025-06-30")])
        return pd.DataFrame({"close": [12.0]}, index=idx)

    monkeypatch.setattr(journal.data, "load_kline", fake_load_kline)
    return tmp_path / "journal.json"


def _buy(code="600000.SH", date="2025-01-06", price=10.0, shares=100, note=""):
    return {"code": code, "side": "buy", "date": date,
            "price": price, "shares": shares, "note": note}


def _sell(code="600000.SH", date="2025-01-10", price=11.0, shares=100):
    return {"code": code, "side": "sell", "date": date,
            "price": price, "shares": shares}


# ---------------------------------------------------------------------------
# add / list / delete
# ---------------------------------------------------------------------------

class TestAddTrade:
    def test_add_returns_incremental_id(self, isolated_journal):
        r1 = journal.add_trade(_buy())
        r2 = journal.add_trade(_sell())
        assert r1["id"] == 1 and r2["id"] == 2
        assert r1["side"] == "buy" and r1["date"] == "2025-01-06"
        assert r1["price"] == 10.0 and r1["shares"] == 100
        # 落盘到 tmp_path 而非 data/
        saved = json.loads(isolated_journal.read_text(encoding="utf-8"))
        assert len(saved) == 2

    def test_date_normalized(self):
        r = journal.add_trade(_buy(date="2025/01/06"))
        assert r["date"] == "2025-01-06"

    def test_integer_shares_stored_as_int(self):
        r = journal.add_trade(_buy(shares=100.0))
        assert r["shares"] == 100 and isinstance(r["shares"], int)
        r2 = journal.add_trade(_buy(shares=100.5))
        assert r2["shares"] == pytest.approx(100.5)

    @pytest.mark.parametrize("bad", [
        {"code": "999999.XX"},          # 不在标的清单
        {"code": ""},                   # 空 code
        {"side": "hold"},               # 非法 side
        {"date": "not-a-date"},         # 非法日期
        {"price": 0}, {"price": -1}, {"price": "abc"}, {"price": None},
        {"shares": 0}, {"shares": -100}, {"shares": "xyz"},
    ])
    def test_validation_errors(self, bad):
        t = _buy()
        t.update(bad)
        with pytest.raises(ValueError):
            journal.add_trade(t)

    def test_non_dict_rejected(self):
        with pytest.raises(ValueError):
            journal.add_trade("not a dict")


class TestListDelete:
    def test_list_sorted_by_date_then_id(self):
        journal.add_trade(_buy(date="2025-03-03"))
        journal.add_trade(_buy(date="2025-01-06"))
        journal.add_trade(_buy(date="2025-01-06", code="000001.SZ"))
        out = journal.list_trades()
        assert [x["date"] for x in out] == ["2025-01-06", "2025-01-06", "2025-03-03"]
        assert out[0]["id"] < out[1]["id"]  # 同日按 id 升序

    def test_list_filter_by_code(self):
        journal.add_trade(_buy(code="600000.SH"))
        journal.add_trade(_buy(code="000001.SZ"))
        out = journal.list_trades(code="000001.SZ")
        assert len(out) == 1 and out[0]["code"] == "000001.SZ"

    def test_delete(self):
        r = journal.add_trade(_buy())
        assert journal.delete_trade(r["id"]) is True
        assert journal.list_trades() == []
        assert journal.delete_trade(r["id"]) is False   # 已删除
        assert journal.delete_trade("abc") is False     # 非整数
        assert journal.delete_trade(9999) is False      # 不存在


# ---------------------------------------------------------------------------
# stats：FIFO 配对 / 部分成交
# ---------------------------------------------------------------------------

class TestStatsFifo:
    def test_fifo_partial_fill(self):
        """买100@10 + 买100@12，卖150@15 → 两笔平仓(100+50)，剩50@12持仓。"""
        journal.add_trade(_buy(date="2025-01-06", price=10.0, shares=100))
        journal.add_trade(_buy(date="2025-01-07", price=12.0, shares=100))
        journal.add_trade(_sell(date="2025-01-10", price=15.0, shares=150))
        st = journal.stats()

        closed = st["closed"]
        assert len(closed) == 2
        first, second = closed
        # FIFO：先平最早的 100@10
        assert first["entry_price"] == 10.0 and first["shares"] == 100
        assert first["pnl"] == pytest.approx(500.0)          # (15-10)*100
        assert first["pnl_pct"] == pytest.approx(0.5)
        assert first["hold_days"] == 4
        assert first["entry_date"] == "2025-01-06" and first["exit_date"] == "2025-01-10"
        # 部分成交拆分：第二笔只平 50
        assert second["entry_price"] == 12.0 and second["shares"] == 50
        assert second["pnl"] == pytest.approx(150.0)         # (15-12)*50

        open_pos = st["open"]
        assert len(open_pos) == 1
        pos = open_pos[0]
        assert pos["shares"] == 50 and pos["entry_price"] == 12.0
        assert pos["last_close"] == 12.0                     # mock 的最新价
        assert pos["float_pnl"] == pytest.approx(0.0)
        assert pos["name"] == "浦发银行"

    def test_summary_and_cum_series(self):
        journal.add_trade(_buy(date="2025-01-06", price=10.0, shares=100))
        journal.add_trade(_sell(date="2025-01-08", price=11.0, shares=100))  # +100
        journal.add_trade(_buy(code="000001.SZ", date="2025-01-06", price=20.0, shares=100))
        journal.add_trade(_sell(code="000001.SZ", date="2025-01-10", price=19.0, shares=100))  # -100
        st = journal.stats()

        s = st["summary"]
        assert s["n_closed"] == 2
        assert s["win_rate"] == pytest.approx(0.5)
        assert s["total_pnl"] == pytest.approx(0.0)
        assert s["avg_win_pct"] == pytest.approx(0.1)
        assert s["avg_loss_pct"] == pytest.approx(-0.05)
        assert s["profit_factor"] == pytest.approx(1.0)
        assert s["avg_hold_days"] == pytest.approx(3.0)      # (2+4)/2

        cum = st["cum_pnl_series"]
        assert cum["dates"] == ["2025-01-08", "2025-01-10"]
        assert cum["values"] == [100.0, 0.0]

    def test_sell_without_buy_ignored(self):
        journal.add_trade(_sell(shares=100))
        st = journal.stats()
        assert st["closed"] == [] and st["open"] == []
        assert st["summary"]["n_closed"] == 0
        assert st["summary"]["total_pnl"] == 0.0
        assert st["cum_pnl_series"] == {"dates": [], "values": []}

    def test_open_position_missing_kline(self):
        """无K线数据的持仓：last_close/float_pnl 为 None，不崩溃。"""
        journal.add_trade(_buy(code="300001.SZ", price=30.0, shares=200))
        st = journal.stats()
        pos = st["open"][0]
        assert pos["last_close"] is None
        assert pos["float_pnl"] is None and pos["float_pnl_pct"] is None

    def test_empty_journal(self):
        st = journal.stats()
        assert st["closed"] == [] and st["open"] == []
        assert st["summary"]["n_closed"] == 0
        assert st["summary"]["win_rate"] is None
