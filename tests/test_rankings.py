"""Unit tests for app.stock.rankings (all 18 post-market Taiwan ranking boards)."""
from __future__ import annotations

import threading
import time
from datetime import date
from unittest.mock import MagicMock

import pytest

from app.stock import fundamentals, institutional, rankings, tdcc, tw_directory


@pytest.fixture(autouse=True)
def _clear_ranking_cache():
    rankings.clear_cache()
    yield
    rankings.clear_cache()


def test_ordinary_stock_and_command_resolution():
    # Ordinary 4-digit Taiwan equities only
    assert rankings.is_ordinary_stock("2330") is True
    assert rankings.is_ordinary_stock("5274") is True
    assert rankings.is_ordinary_stock("0050") is False
    assert rankings.is_ordinary_stock("00878") is False
    assert rankings.is_ordinary_stock("2881A") is False
    assert rankings.is_ordinary_stock("910322") is False
    assert rankings.is_ordinary_stock("030001") is False
    assert rankings.is_ordinary_stock("") is False

    # Hub triggers
    for trigger in ("排行", "榜", "榜單", "排行榜", "R榜", "r排行", " 榜 總覽 "):
        assert rankings.resolve_command(trigger) == rankings.HUB_KEY

    # Direct board triggers (R prefix, 榜 prefix, exact Chinese phrases)
    assert rankings.resolve_command("R高價") == "price"
    assert rankings.resolve_command("r 高價") == "price"
    assert rankings.resolve_command("榜高價") == "price"
    assert rankings.resolve_command("千金股") == "price"
    assert rankings.resolve_command("R漲幅") == "gainers"
    assert rankings.resolve_command("漲停排行") == "gainers"
    assert rankings.resolve_command("跌幅排行") == "losers"
    assert rankings.resolve_command("R漲價") == "gain_amt"
    assert rankings.resolve_command("漲點排行") == "gain_amt"
    assert rankings.resolve_command("R跌價") == "loss_amt"
    assert rankings.resolve_command("跌價排行") == "loss_amt"
    assert rankings.resolve_command("R強勢") == "strong_money"
    assert rankings.resolve_command("強勢吸金") == "strong_money"
    assert rankings.resolve_command("R弱勢") == "weak_money"
    assert rankings.resolve_command("弱勢殺盤") == "weak_money"
    assert rankings.resolve_command("R成交值") == "value"
    assert rankings.resolve_command("R成交量") == "volume"
    assert rankings.resolve_command("R外資") == "foreign_buy"
    assert rankings.resolve_command("外資賣超") == "foreign_sell"
    assert rankings.resolve_command("R投信買") == "trust_buy"
    assert rankings.resolve_command("投信賣超") == "trust_sell"
    assert rankings.resolve_command("R自營") == "dealer_buy"
    assert rankings.resolve_command("自營商賣超") == "dealer_sell"
    assert rankings.resolve_command("R大戶") == "whale_up"
    assert rankings.resolve_command("大戶週減") == "whale_down"
    assert rankings.resolve_command("R融資") == "margin_buy"
    assert rankings.resolve_command("券資比排行") == "short_ratio"
    assert rankings.resolve_command("高殖利率") == "yield"
    assert rankings.resolve_command("低本益比") == "low_pe"
    assert rankings.resolve_command("月營收成長") == "rev_yoy"

    # Zero collision with US tickers or casual Chinese chat
    for non_cmd in ("", "   ", "R", "ROKU", "RTX", "RIO", "R2330", "榜未知", "這個排行好酷", "高價股好貴"):
        assert rankings.resolve_command(non_cmd) is None

    # resolve_board_key accepts canonical keys, HUB, and user commands
    assert rankings.resolve_board_key("HUB") == rankings.HUB_KEY
    assert rankings.resolve_board_key("price") == "price"
    assert rankings.resolve_board_key("R高價") == "price"
    assert rankings.resolve_board_key("") is None
    assert rankings.resolve_board_key("unknown_board") is None

    # Every board spec is structurally sound and round-trips cleanly
    assert len(rankings.BOARDS) == 22
    for board in rankings.BOARDS:
        assert rankings.board_spec(board.key) is board
        assert rankings.board_spec(board.paired_key) is not None
        assert rankings.resolve_command(board.cmd_hint) == board.key

    with pytest.raises(rankings.RankingNotFoundError):
        rankings.board_spec("nonexistent")

    grouped = rankings.boards_by_category()
    assert [c for c, _, _ in grouped] == ["movers", "chip", "fundamental"]
    assert sum(len(bs) for _, _, bs in grouped) == 22


def test_formatting_and_date_helpers():
    assert rankings._fnum(None) is None
    assert rankings._fnum("---") is None
    assert rankings._fnum("1,234.5") == pytest.approx(1234.5)
    assert rankings._fnum("X0.00") is None

    assert rankings._fmt_roc_date("1151231") == "2026/12/31"
    assert rankings._fmt_roc_date("115/12/31") == "2026/12/31"
    assert rankings._fmt_roc_date("20261231") == "2026/12/31"
    assert rankings._fmt_roc_date("custom") == "custom"

    assert rankings._fmt_price(4280.0) == "4,280"
    assert rankings._fmt_price(1050.5) == "1,050.50"
    assert rankings._fmt_price(88.25) == "88.25"

    assert rankings._fmt_signed_delta(170.0) == "+170"
    assert rankings._fmt_signed_delta(-120.0) == "-120"
    assert rankings._fmt_signed_delta(20.5) == "+20.5"
    assert rankings._fmt_signed_delta(-4.65) == "-4.65"

    assert rankings._fmt_lots(500) == "500張"
    assert rankings._fmt_lots(12500) == "1.25萬張"
    assert rankings._fmt_lots(-15000, signed=True) == "-1.50萬張"
    assert rankings._fmt_lots(320, signed=True) == "+320張"

    assert rankings._fmt_yi(250.45) == "250.4億"
    assert rankings._fmt_yi(12.345) == "12.35億"

    assert rankings._fmt_signed_pct(None) == "--"
    assert rankings._fmt_signed_pct(0.001) == "0.00%"
    assert rankings._fmt_signed_pct(3.456) == "+3.46%"
    assert rankings._fmt_signed_pct(-2.1) == "-2.10%"

    assert rankings._tone_from_change(None) == "neutral"
    assert rankings._tone_from_change(0.0) == "neutral"
    assert rankings._tone_from_change(1.5) == "up"
    assert rankings._tone_from_change(-1.5) == "down"


def test_tw_tick_size_limit_up_and_down():
    # Official TWSE 6-tier tick sizes & examples
    assert rankings.tw_limit_up(2.10) == pytest.approx(2.31)       # <10: 0.01
    assert rankings.tw_limit_down(2.10) == pytest.approx(1.89)
    assert rankings.tw_limit_up(47.35) == pytest.approx(52.00)     # 50-100: 0.10 floor
    assert rankings.tw_limit_down(47.35) == pytest.approx(42.65)   # 10-50: 0.05 ceil
    assert rankings.tw_limit_up(95.5) == pytest.approx(105.0)      # 100-500: 0.50 floor
    assert rankings.tw_limit_down(95.5) == pytest.approx(86.0)     # 50-100: 0.10 ceil
    assert rankings.tw_limit_up(600.0) == pytest.approx(660.0)     # 500-1000: 1.00
    assert rankings.tw_limit_down(600.0) == pytest.approx(540.0)
    assert rankings.tw_limit_up(1705.0) == pytest.approx(1875.0)   # >=1000: 5.00 (智邦 +9.97%)
    assert rankings.tw_limit_down(1705.0) == pytest.approx(1535.0)

    # _limit_status edge cases
    assert rankings._limit_status(1875.0, 170.0, 9.9707) == (True, False)
    assert rankings._limit_status(2.31, 0.21, 10.0) == (True, False)
    assert rankings._limit_status(1535.0, -170.0, -9.9707) == (False, True)
    assert rankings._limit_status(145.0, 45.0, 45.0) == (False, False)    # no-limit IPO surge
    assert rankings._limit_status(75.0, -25.0, -25.0) == (False, False)   # no-limit IPO plunge
    assert rankings._limit_status(100.0, None, None) == (False, False)
    assert rankings._limit_status(100.0, 100.0, 0.0) == (False, False)    # prev == 0
    assert rankings._limit_status(100.0, 0.0, 0.0) == (False, False)


def test_parse_daily_quotes_and_loader_paths(monkeypatch):
    twse_rows = [
        "not-a-dict",
        {"Date": "1151230", "Code": "0050", "Name": "元大台灣50", "ClosingPrice": "190", "Change": "1", "TradeVolume": "10000000", "TradeValue": "1900000000"},
        {"Date": "1151230", "Code": "2330", "Name": "台積電", "ClosingPrice": "1080", "Change": "20", "TradeVolume": "30000000", "TradeValue": "32400000000"},
        {"Date": "1151230", "Code": "2330", "Name": "重複", "ClosingPrice": "999", "Change": "0", "TradeVolume": "1000", "TradeValue": "1000"},
        {"Date": "1151230", "Code": "2317", "Name": "鴻海", "ClosingPrice": "0", "Change": "0", "TradeVolume": "0", "TradeValue": "0"},
        {"Date": "1151230", "Code": "2454", "Name": "聯發科", "ClosingPrice": "1400", "Change": "1400", "TradeVolume": "5000000", "TradeValue": "7000000000"},
    ]
    tpex_rows = [
        123,
        {"Date": "1151231", "SecuritiesCompanyCode": "5274", "CompanyName": "信驊", "Close": "4280", "Change": "+180", "TradingShares": "500000", "TransactionAmount": "2140000000"},
        {"Date": "1151231", "SecuritiesCompanyCode": "2073", "CompanyName": "停牌股", "Close": "----", "Change": "---", "TradingShares": "0", "TransactionAmount": "0"},
    ]
    quotes, latest_date = rankings._parse_daily_quotes(twse_rows, tpex_rows)
    assert latest_date == "2026/12/31"
    codes = {q.code for q in quotes}
    assert codes == {"2330", "2454", "5274"}
    q_2454 = next(q for q in quotes if q.code == "2454")
    assert q_2454.change_pct is None  # prev == 0 guard

    # _fetch_json_list success, non-list, and exception
    resp = MagicMock()
    resp.json.return_value = [{"Code": "2330"}]
    monkeypatch.setattr(rankings.requests, "get", MagicMock(return_value=resp))
    assert rankings._fetch_json_list("https://example.test") == [{"Code": "2330"}]

    resp.json.return_value = {"not": "list"}
    assert rankings._fetch_json_list("https://example.test") == []

    monkeypatch.setattr(rankings.requests, "get", MagicMock(side_effect=RuntimeError("net")))
    assert rankings._fetch_json_list("https://example.test") == []

    # _load_daily_quotes: complete fetch, cache hit, double-checked hit, partial TTL, stale fallback, busy lock
    calls = {"n": 0}

    def fake_fetch(url: str):
        calls["n"] += 1
        return twse_rows if "twse" in url else tpex_rows

    monkeypatch.setattr(rankings, "_fetch_json_list", fake_fetch)
    qs, dt, ok = rankings._load_daily_quotes()
    assert len(qs) == 3 and dt == "2026/12/31" and ok is True
    # Cache hit
    qs2, dt2, ok2 = rankings._load_daily_quotes()
    assert calls["n"] == 2 and ok2 is True and qs2 == qs

    # Stale cache fallback when both upstream fail
    rankings._quote_cache.loaded_at = time.monotonic() - rankings._QUOTE_CACHE_TTL - 10.0
    monkeypatch.setattr(rankings, "_fetch_json_list", lambda url: [])
    qs_stale, dt_stale, ok_stale = rankings._load_daily_quotes()
    assert len(qs_stale) == 3 and dt_stale == "2026/12/31" and ok_stale is False

    # Complete empty failure when no stale cache exists
    rankings.clear_cache()
    qs_empty, dt_empty, ok_empty = rankings._load_daily_quotes()
    assert qs_empty == [] and dt_empty == "" and ok_empty is False

    # Partial load (TPEx slow/timeout)
    def slow_tpex(url: str):
        if "tpex" in url:
            time.sleep(0.25)
            return tpex_rows
        return twse_rows

    monkeypatch.setattr(rankings, "_fetch_json_list", slow_tpex)
    qs_part, _, ok_part = rankings._load_daily_quotes(budget=0.04)
    assert len(qs_part) == 2 and ok_part is False
    assert rankings._quote_cache.ttl == rankings._PARTIAL_CACHE_TTL

    # Busy lock raises RankingDataUnavailable
    rankings.clear_cache()
    monkeypatch.setattr(rankings, "_LOCK_TIMEOUT_SECONDS", 0.02)
    rankings._quote_lock.acquire()
    try:
        err: list[Exception] = []

        def worker():
            try:
                rankings._load_daily_quotes()
            except Exception as e:
                err.append(e)

        t = threading.Thread(target=worker)
        t.start()
        t.join()
        assert len(err) == 1 and isinstance(err[0], rankings.RankingDataUnavailable)
    finally:
        rankings._quote_lock.release()


def test_double_checked_cache_inside_lock(monkeypatch):
    # Exercise inner cache-hit path after acquiring _quote_lock
    sample = [rankings.DailyQuote("2330", "台積電", "TWSE", 1080.0, 20.0, 1.89, 30000.0, 324.0, "2026/12/31")]
    rankings._quote_cache = rankings._QuoteCache(sample, "2026/12/31", time.monotonic() - 1000, 600.0, True)

    real_lock = rankings._quote_lock

    class RefreshingLock:
        def acquire(self, timeout=None):
            real_lock.acquire()
            rankings._quote_cache.loaded_at = time.monotonic()
            return True

        def release(self):
            real_lock.release()

    monkeypatch.setattr(rankings, "_quote_lock", RefreshingLock())
    qs, dt, ok = rankings._load_daily_quotes()
    assert len(qs) == 1 and dt == "2026/12/31" and ok is True


def test_all_mover_boards(monkeypatch):
    quotes = [
        # No-limit IPO surge (+35%) & plunge (-20%)
        rankings.DailyQuote("7901", "新掛牌", "TPEX", 135.0, 35.0, 35.0, 2000.0, 2.7, "2026/12/31", False, False),
        rankings.DailyQuote("7902", "蜜月殺", "TPEX", 80.0, -20.0, -20.0, 1500.0, 1.2, "2026/12/31", False, False),
        # Limit-up stocks: 智邦 (+9.97%, 110億) must beat 綠河-KY (+10.00%, 0.004億)!
        rankings.DailyQuote("2345", "智邦", "TWSE", 1875.0, 170.0, 9.97, 5858.0, 109.8, "2026/12/31", True, False),
        rankings.DailyQuote("8444", "綠河-KY", "TPEX", 2.31, 0.21, 10.00, 166.0, 0.004, "2026/12/31", True, False),
        # Regular gainer & high-priced stocks
        rankings.DailyQuote("5274", "信驊", "TPEX", 4280.0, 250.0, 6.20, 80.0, 34.2, "2026/12/31", False, False),
        rankings.DailyQuote("2330", "台積電", "TWSE", 1080.0, 50.0, 4.85, 30000.0, 324.0, "2026/12/31", False, False),
        # Limit-down & regular loser
        rankings.DailyQuote("3008", "大立光", "TWSE", 2500.0, -150.0, -5.66, 400.0, 10.0, "2026/12/31", False, False),
        rankings.DailyQuote("8888", "大跌停", "TWSE", 180.0, -20.0, -10.00, 5000.0, 9.0, "2026/12/31", False, True),
        rankings.DailyQuote("8889", "重跌停", "TPEX", 905.0, -100.0, -9.95, 2000.0, 18.1, "2026/12/31", False, True),
        # < 100 lots filtered out of gainers/losers (but still eligible for gain_amt/price!)
        rankings.DailyQuote("9999", "低量飆股", "TPEX", 50.0, 4.5, 9.89, 20.0, 0.01, "2026/12/31", True, False),
    ]
    monkeypatch.setattr(rankings, "_load_daily_quotes", lambda: (quotes, "2026/12/31", True))

    r_price = rankings.fetch("price", top_n=3)
    assert [e.code for e in r_price.entries] == ["5274", "3008", "2345"]
    assert r_price.entries[0].primary_text == "4,280"
    assert r_price.entries[2].secondary_text == "漲停"
    assert r_price.as_of == "盤後 2026/12/31"
    assert rankings.is_cache_complete("price") is True

    # Gainers: Tier 0 IPO (7901) -> Tier 1 limit-up by value_yi (2345 > 8444) -> Tier 2 regular (2330)
    r_gain = rankings.fetch("gainers", top_n=5)
    assert [e.code for e in r_gain.entries] == ["7901", "2345", "8444", "2330"]
    assert r_gain.entries[0].primary_text == "+35.00%"
    assert r_gain.entries[1].primary_text == "漲停"
    assert "109.8億" in r_gain.entries[1].secondary_text
    assert r_gain.entries[2].primary_text == "漲停"

    # Losers: Tier 0 IPO (7902) -> Tier 1 limit-down by value_yi (8889 > 8888) -> Tier 2 regular (3008)
    r_lose = rankings.fetch("losers", top_n=5)
    assert [e.code for e in r_lose.entries] == ["7902", "8889", "8888", "3008"]
    assert r_lose.entries[1].primary_text == "跌停"
    assert r_lose.entries[2].primary_text == "跌停"

    # Gain/Loss amount in NTD (includes 信驊 80 lots since vol_lots > 0)
    r_gamt = rankings.fetch("gain_amt", top_n=3)
    assert [e.code for e in r_gamt.entries] == ["5274", "2345", "2330"]
    assert r_gamt.entries[0].primary_text == "+250"
    assert "(漲停)" in r_gamt.entries[1].secondary_text

    r_lamt = rankings.fetch("loss_amt", top_n=3)
    assert [e.code for e in r_lamt.entries] == ["3008", "8889", "8888"]
    assert r_lamt.entries[0].primary_text == "-150"
    assert "(跌停)" in r_lamt.entries[1].secondary_text

    # Strong money (eff_pct * value_yi): 台積電 4.85*324=1571 > 智邦 10*109.8=1098 > 信驊 6.2*34.2=212
    r_sm = rankings.fetch("strong_money", top_n=3)
    assert [e.code for e in r_sm.entries] == ["2330", "2345", "5274"]
    assert r_sm.entries[1].primary_text == "漲停"
    assert "109.8億" in r_sm.entries[1].secondary_text

    # Weak money: 8889 (-10*18.1=-181) < 8888 (-10*9=-90) < 3008 (-5.66*10=-56.6)
    r_wm = rankings.fetch("weak_money", top_n=3)
    assert [e.code for e in r_wm.entries] == ["8889", "8888", "3008"]
    assert r_wm.entries[0].primary_text == "跌停"

    r_val = rankings.fetch("value", top_n=3)
    assert [e.code for e in r_val.entries] == ["2330", "2345", "5274"]

    r_vol = rankings.fetch("volume", top_n=3)
    assert [e.code for e in r_vol.entries] == ["2330", "2345", "8888"]

    # Empty data raises RankingDataUnavailable
    monkeypatch.setattr(rankings, "_load_daily_quotes", lambda: ([], "", False))
    with pytest.raises(rankings.RankingDataUnavailable):
        rankings.fetch("price")

    # HUB or invalid raises RankingNotFoundError
    with pytest.raises(rankings.RankingNotFoundError):
        rankings.fetch("HUB")
    with pytest.raises(rankings.RankingNotFoundError):
        rankings.fetch("unknown")


def test_all_institutional_and_whale_boards(monkeypatch):
    d1, d2 = date(2026, 12, 30), date(2026, 12, 31)
    twse_tbl = {
        "0050": ("元大台灣50", 99_000_000, 0, 0, 99_000_000),  # ETF excluded
        "2330": ("台積電", 15_000_000, 2_000_000, -1_000_000, 16_000_000),
        "2317": ("鴻海", -12_000_000, -3_000_000, 4_000_000, -11_000_000),
    }
    tpex_tbl = {
        "2330": ("重複略過", 1_000_000, 0, 0, 1_000_000),
        "8069": ("元太", 5_000_000, 6_000_000, -2_000_000, 9_000_000),
    }
    monkeypatch.setattr(institutional, "latest_market_tables", lambda: (d1, twse_tbl, d2, tpex_tbl))

    fb = rankings.fetch("foreign_buy")
    assert [e.code for e in fb.entries] == ["2330", "8069"]
    assert fb.as_of == "盤後 2026/12/31"
    assert fb.is_complete is True

    fs = rankings.fetch("foreign_sell")
    assert [e.code for e in fs.entries] == ["2317"]

    tb = rankings.fetch("trust_buy")
    assert [e.code for e in tb.entries] == ["8069", "2330"]

    ts = rankings.fetch("trust_sell")
    assert [e.code for e in ts.entries] == ["2317"]

    db = rankings.fetch("dealer_buy")
    assert [e.code for e in db.entries] == ["2317"]

    ds = rankings.fetch("dealer_sell")
    assert [e.code for e in ds.entries] == ["8069", "2330"]

    # TDCC whale boards (filters out ETFs, ESB, missing delta, unknown codes)
    tdcc_data = {
        "0050": tdcc.TdccSummary("2026/12/26", 80.0, 85.0, 100000, 5.0, 5.0, 100),
        "2330": tdcc.TdccSummary("2026/12/26", 88.2, 91.0, 1500000, 1.25, 1.3, -2000),
        "5274": tdcc.TdccSummary("2026/12/26", 70.5, 78.0, 12000, 2.40, 2.5, -500),
        "2317": tdcc.TdccSummary("2026/12/26", 65.0, 72.0, 900000, -1.80, -1.9, 5000),
        "7882": tdcc.TdccSummary("2026/12/26", 60.0, 65.0, 5000, 9.99, 9.99, 0),  # ESB excluded
        "3008": tdcc.TdccSummary("2026/12/26", 55.0, 60.0, 40000, None, None, None),
    }
    dir_map = {
        "2330": tw_directory.TwStock("2330", "台積電", ".TW", "TWSE"),
        "5274": tw_directory.TwStock("5274", "信驊", ".TWO", "TPEX"),
        "2317": tw_directory.TwStock("2317", "鴻海", ".TW", "TWSE"),
        "7882": tw_directory.TwStock("7882", "興櫃股", ".TWO", "ESB"),
    }
    monkeypatch.setattr(tdcc, "all_summaries", lambda: tdcc_data)
    monkeypatch.setattr(tw_directory, "lookup_code", lambda c: dir_map.get(c))

    wu = rankings.fetch("whale_up")
    assert [e.code for e in wu.entries] == ["5274", "2330"]
    assert wu.as_of == "週更 2026/12/26"

    wd = rankings.fetch("whale_down")
    assert [e.code for e in wd.entries] == ["2317"]


def test_all_margin_and_fundamental_boards(monkeypatch):
    twse_val = {
        "0050": fundamentals.Valuation(pe=10.0, pb=2.0, yield_pct=15.0),  # ETF excluded
        "2330": fundamentals.Valuation(pe=22.0, pb=6.0, yield_pct=1.8),
        "2603": fundamentals.Valuation(pe=5.2, pb=1.1, yield_pct=12.4),
        "2498": fundamentals.Valuation(pe=-10.0, pb=2.0, yield_pct=0.0),  # negative PE excluded
    }
    tpex_val = {
        "5274": fundamentals.Valuation(pe=45.0, pb=20.0, yield_pct=0.9),
        "6121": fundamentals.Valuation(pe=8.5, pb=1.8, yield_pct=8.2),
    }
    twse_rev = {
        "2330": fundamentals.MonthlyRevenue("2026/11", 2760.5, 2.0, 34.0, 31.0),
        "2603": fundamentals.MonthlyRevenue("2026/11", 360.2, 1.0, 62.5, 40.0),
        "9998": fundamentals.MonthlyRevenue("2026/11", 0.2, 10.0, 500.0, 100.0),  # < 0.5億 excluded
    }
    tpex_rev = {
        "5274": fundamentals.MonthlyRevenue("2026/11", 7.2, 5.0, 120.4, 80.0),
    }
    twse_mgn = {
        "2330": fundamentals.MarginInfo(margin_balance=20000, margin_change=1500, short_balance=200, short_ratio_pct=1.0),
        "2603": fundamentals.MarginInfo(margin_balance=5000, margin_change=-300, short_balance=1500, short_ratio_pct=30.0),
        "2498": fundamentals.MarginInfo(margin_balance=100, margin_change=50, short_balance=30, short_ratio_pct=30.0),  # < 50 short excluded
    }
    tpex_mgn = {
        "5274": fundamentals.MarginInfo(margin_balance=1000, margin_change=2500, short_balance=400, short_ratio_pct=40.0),
    }

    def fake_tables(mkt: str):
        if mkt == "TWSE":
            return twse_val, twse_rev, twse_mgn, True
        return tpex_val, tpex_rev, tpex_mgn, True

    dir_map = {
        "2330": tw_directory.TwStock("2330", "台積電", ".TW", "TWSE"),
        "2603": tw_directory.TwStock("2603", "長榮", ".TW", "TWSE"),
        "5274": tw_directory.TwStock("5274", "信驊", ".TWO", "TPEX"),
    }
    monkeypatch.setattr(fundamentals, "market_tables", fake_tables)
    monkeypatch.setattr(tw_directory, "lookup_code", lambda c: dir_map.get(c))

    r_mb = rankings.fetch("margin_buy")
    assert [e.code for e in r_mb.entries] == ["5274", "2330", "2498"]
    assert r_mb.entries[2].name == "2498"  # fallback to code when absent from directory

    r_sr = rankings.fetch("short_ratio")
    assert [e.code for e in r_sr.entries] == ["5274", "2603", "2330"]

    r_y = rankings.fetch("yield")
    assert [e.code for e in r_y.entries] == ["2603", "6121", "2330", "5274"]

    r_pe = rankings.fetch("low_pe")
    assert [e.code for e in r_pe.entries] == ["2603", "6121", "2330", "5274"]

    r_rev = rankings.fetch("rev_yoy")
    assert [e.code for e in r_rev.entries] == ["5274", "2603", "2330"]
    assert r_rev.as_of == "月營收 2026/11"
