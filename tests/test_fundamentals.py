"""Unit tests for app.stock.fundamentals (split TWSE/TPEx caches, budget timeout, partial TTL, US)."""
from __future__ import annotations

import time
from unittest.mock import MagicMock

import pytest

from app.stock import fundamentals
from app.stock.data import StockQuote


@pytest.fixture(autouse=True)
def _reset_cache():
    fundamentals.clear_cache()
    yield
    fundamentals.clear_cache()


def test_fnum_and_roc_ym():
    assert fundamentals._fnum("1,234.5") == 1234.5
    assert fundamentals._fnum(None) is None
    assert fundamentals._fnum("--") is None
    assert fundamentals._fnum("N/A") is None
    assert fundamentals._fnum("not-a-num") is None

    assert fundamentals._roc_ym("11510") == "2026/10"
    assert fundamentals._roc_ym("2026/10") == "2026/10"


def test_fetch_list_handles_valid_non_list_and_error(monkeypatch):
    resp = MagicMock()
    resp.json.return_value = [{"Code": "2330"}]
    monkeypatch.setattr(fundamentals.requests, "get", MagicMock(return_value=resp))
    assert fundamentals._fetch_list("https://example.test") == [{"Code": "2330"}]

    resp.json.return_value = {"not": "list"}
    assert fundamentals._fetch_list("https://example.test") == []

    monkeypatch.setattr(fundamentals.requests, "get", MagicMock(side_effect=RuntimeError("timeout")))
    assert fundamentals._fetch_list("https://example.test") == []


def test_load_twse_and_tpex_caches_separately(monkeypatch):
    assert fundamentals.lookup_valuation("2330") is None
    assert fundamentals.is_cache_complete("2330") is True

    called_urls: list[str] = []
    payloads = {
        "BWIBBU_ALL": [{"Code": "2330", "PEratio": "25.5", "PBratio": "6.2", "DividendYield": "1.8"}],
        "tpex_mainboard_peratio_analysis": [
            {"SecuritiesCompanyCode": "8069", "PriceEarningRatio": "20.1", "PriceBookRatio": "4.0", "YieldRatio": "3.1"},
        ],
        "t187ap05_L": [
            {
                "公司代號": "2330",
                "資料年月": "11510",
                "營業收入-當月營收": "300,000,000",
                "營業收入-上月比較增減(%)": "5.2",
                "營業收入-去年同月增減(%)": "28.4",
                "累計營業收入-前期比較增減(%)": "31.0",
            },
            {"公司代號": ""},
        ],
        "mopsfin_t187ap05_O": [
            {"公司代號": "8069", "資料年月": "11510", "營業收入-當月營收": "2,500,000"},
        ],
        "MI_MARGN": [
            {
                "股票代號": "2330",
                "融資今日餘額": "10,000",
                "融資前日餘額": "9,500",
                "融資限額": "200,000",
                "融券今日餘額": "500",
                "融券前日餘額": "450",
            },
            {"股票代號": ""},
        ],
        "tpex_mainboard_margin_balance": [
            {
                "SecuritiesCompanyCode": "8069",
                "MarginPurchaseBalance": "2,000",
                "MarginPurchaseBalancePreviousDay": "2,100",
                "MarginPurchaseUtilizationRate": "6.48",
                "ShortSaleBalance": "100",
                "ShortSaleBalancePreviousDay": "90",
            },
            {
                "SecuritiesCompanyCode": "6488",
                "MarginPurchaseBalance": "1,000",
                "MarginPurchaseBalancePreviousDay": "1,000",
                "MarginPurchaseQuota": "10,000",
                "ShortSaleBalance": "50",
                "ShortSaleBalancePreviousDay": "50",
            },
            {"SecuritiesCompanyCode": ""},
        ],
    }

    def fake_fetch_list(url: str):
        called_urls.append(url)
        for key, val in payloads.items():
            if key in url:
                return val
        return []

    monkeypatch.setattr(fundamentals, "_fetch_list", fake_fetch_list)

    # Loading TWSE only calls TWSE endpoints (never TPEx)
    twse = fundamentals._load_market_cache("TWSE")
    assert all("twse.com.tw" in u for u in called_urls)
    assert twse.is_complete is True
    assert twse.ttl == fundamentals._CACHE_TTL
    assert twse.valuation["2330"].pe == 25.5
    assert twse.revenue["2330"].period == "2026/10"
    assert twse.revenue["2330"].revenue_yi == pytest.approx(3000.0)
    assert twse.margin["2330"].margin_change == 500.0
    assert twse.margin["2330"].short_ratio_pct == pytest.approx(5.0)
    assert twse.margin["2330"].margin_usage_pct == pytest.approx(5.0)
    assert fundamentals.lookup_valuation(" 2330 ").pb == 6.2
    assert fundamentals.is_cache_complete("2330") is True

    # Cache hit
    assert fundamentals._load_market_cache("TWSE") is twse

    # Loading TPEx independently
    called_urls.clear()
    tpex = fundamentals._load_market_cache("TPEX")
    assert all("tpex.org.tw" in u for u in called_urls)
    assert tpex.is_complete is True
    assert tpex.valuation["8069"].pe == 20.1
    assert tpex.margin["8069"].margin_change == -100.0
    assert tpex.margin["8069"].margin_usage_pct == pytest.approx(6.48)
    assert tpex.margin["6488"].margin_usage_pct == pytest.approx(10.0)
    assert fundamentals.lookup_valuation("8069").yield_pct == 3.1

    # Expire TWSE cache + empty upstream -> falls back to stale cache
    fundamentals._caches["TWSE"].loaded_at = -999999.0
    monkeypatch.setattr(fundamentals, "_fetch_list", lambda url: [])
    assert fundamentals._load_market_cache("TWSE") is twse

    # No cache + empty upstream -> empty cache
    fundamentals.clear_cache()
    empty_cache = fundamentals._load_market_cache("TWSE")
    assert empty_cache.valuation == {}
    assert empty_cache.is_complete is False


def test_partial_timeout_uses_short_ttl_and_marks_incomplete(monkeypatch):
    def fake_fetch(url: str):
        if "MI_MARGN" in url:
            time.sleep(0.3)
            return [{"股票代號": "2330"}]
        if "BWIBBU_ALL" in url:
            return [{"Code": "2330", "PEratio": "20.0", "PBratio": "5.0", "DividendYield": "2.0"}]
        return [{"公司代號": "2330", "資料年月": "11510", "營業收入-當月營收": "100,000"}]

    monkeypatch.setattr(fundamentals, "_fetch_list", fake_fetch)
    monkeypatch.setattr(fundamentals, "_FETCH_BUDGET_SECONDS", 0.05)

    c = fundamentals._load_market_cache("TWSE")
    assert c.is_complete is False
    assert c.ttl == fundamentals._PARTIAL_CACHE_TTL
    assert c.valuation["2330"].pe == 20.0
    assert "2330" not in c.margin
    assert fundamentals.is_cache_complete("2330") is False


def test_lock_timeout_raises_busy(monkeypatch):
    monkeypatch.setattr(fundamentals, "_LOCK_TIMEOUT_SECONDS", 0.01)
    lock = fundamentals._locks["TWSE"]
    lock.acquire()
    try:
        with pytest.raises(fundamentals.FundamentalDataBusy):
            fundamentals._load_market_cache("TWSE")
    finally:
        lock.release()


def test_yf_quality_metrics_cache_timeout_and_financial_guard(monkeypatch):
    # Normal stock extraction
    roe, ev, mcap, is_fin = fundamentals._extract_yf_quality(
        {
            "sector": "Technology",
            "returnOnEquity": 0.4186,
            "enterpriseToEbitda": 14.896,
            "marketCap": 53e12,
        }
    )
    assert roe == pytest.approx(41.86)
    assert ev == pytest.approx(14.896)
    assert mcap == pytest.approx(53e12)
    assert is_fin is False

    # Financial Services sector suppresses EV/EBITDA
    roe_f, ev_f, _, is_fin_f = fundamentals._extract_yf_quality(
        {
            "sector": "Financial Services",
            "returnOnEquity": 0.26,
            "enterpriseToEbitda": 5.2,
            "marketCap": 1.5e12,
        }
    )
    assert roe_f == pytest.approx(26.0)
    assert ev_f is None
    assert is_fin_f is True

    # Fetch + 6h cache hit + eviction
    calls = {"n": 0}

    def fake_info(sym: str):
        calls["n"] += 1
        return {"sector": "Technology", "returnOnEquity": 0.25, "enterpriseToEbitda": 12.0, "marketCap": 1e11}

    monkeypatch.setattr(fundamentals, "_get_yf_info", fake_info)
    monkeypatch.setattr(fundamentals, "_YF_CACHE_MAX_ENTRIES", 1)
    m1, ok1 = fundamentals._fetch_yf_metrics("2330.TW")
    assert ok1 is True and m1.roe_pct == pytest.approx(25.0)
    m1_cached, ok1_cached = fundamentals._fetch_yf_metrics("2330.TW")
    assert ok1_cached is True and m1_cached is m1 and calls["n"] == 1
    # Adding a second symbol evicts oldest
    m2, ok2 = fundamentals._fetch_yf_metrics("3406.TW")
    assert ok2 is True and m2 is not None and "2330.TW" not in fundamentals._yf_cache

    # Timeout degrades gracefully
    fundamentals.clear_cache()

    def slow_info(sym: str):
        time.sleep(0.25)
        return {"returnOnEquity": 0.1}

    monkeypatch.setattr(fundamentals, "_get_yf_info", slow_info)
    m_to, ok_to = fundamentals._fetch_yf_metrics("2330.TW", budget=0.03)
    assert m_to is None and ok_to is False

    # Exception degrades gracefully
    monkeypatch.setattr(fundamentals, "_get_yf_info", MagicMock(side_effect=RuntimeError("429")))
    m_err, ok_err = fundamentals._fetch_yf_metrics("2330.TW")
    assert m_err is None and ok_err is False

    # Empty dict degrades gracefully
    monkeypatch.setattr(fundamentals, "_get_yf_info", lambda sym: {})
    m_empty, ok_empty = fundamentals._fetch_yf_metrics("2330.TW")
    assert m_empty is None and ok_empty is False


def test_fetch_taiwan_us_and_errors(monkeypatch):
    idx_q = StockQuote("台股", "^TWII", "加權指數", True, "TWD", "index")
    with pytest.raises(fundamentals.FundamentalDataUnavailable):
        fundamentals.fetch(idx_q)

    # Taiwan listed stock found + Yahoo .info & FinMind margin cost enriched in parallel
    tw_q = StockQuote("2330", "2330.TW", "台積電", True, "TWD", "stock")
    cached_mgn = fundamentals.MarginInfo(margin_balance=10000.0, margin_change=200.0, margin_usage_pct=5.0)
    fundamentals._caches["TWSE"] = fundamentals._TwFundCache(
        valuation={"2330": fundamentals.Valuation(pe=20.0, pb=5.0, yield_pct=2.0)},
        revenue={},
        margin={"2330": cached_mgn},
        loaded_at=time.monotonic() + 1000,
    )
    monkeypatch.setattr(
        fundamentals,
        "_get_yf_info",
        lambda sym: {"sector": "Technology", "returnOnEquity": 0.42, "enterpriseToEbitda": 15.0, "marketCap": 50e12},
    )
    monkeypatch.setattr(
        fundamentals,
        "_fetch_margin_cost",
        lambda code, market: fundamentals._MarginCostEntry(
            cost=1000.0, pnl_pct=5.0, maintenance_ratio_pct=175.0, loaded_at=time.monotonic()
        ),
    )
    rep_tw = fundamentals.fetch(tw_q)
    assert rep_tw.valuation.pe == 20.0
    assert rep_tw.roe_pct == pytest.approx(42.0)
    assert rep_tw.ev_ebitda == pytest.approx(15.0)
    assert rep_tw.market_cap == pytest.approx(50e12)
    assert rep_tw.margin.margin_cost == pytest.approx(1000.0)
    assert rep_tw.margin.margin_pnl_pct == pytest.approx(5.0)
    assert rep_tw.margin.maintenance_ratio_pct == pytest.approx(175.0)
    assert cached_mgn.margin_cost is None  # cached object is not mutated
    assert rep_tw.is_complete is True
    assert fundamentals.is_cache_complete("2330") is True

    # Taiwan stock when market cache has no MarginInfo but FinMind provides margin cost
    fundamentals._caches["TWSE"] = fundamentals._TwFundCache(
        valuation={"2330": fundamentals.Valuation(pe=20.0)},
        revenue={},
        margin={},
        loaded_at=time.monotonic() + 1000,
    )
    rep_mc_only = fundamentals.fetch(tw_q)
    assert rep_mc_only.margin is not None
    assert rep_mc_only.margin.margin_cost == pytest.approx(1000.0)

    # Taiwan stock when Yahoo .info fails -> graceful degradation + marked incomplete
    fundamentals.clear_cache()
    fundamentals._caches["TWSE"] = fundamentals._TwFundCache(
        valuation={"2330": fundamentals.Valuation(pe=20.0, pb=5.0, yield_pct=2.0)},
        revenue={},
        margin={},
        loaded_at=time.monotonic() + 1000,
    )
    monkeypatch.setattr(fundamentals, "_get_yf_info", MagicMock(side_effect=RuntimeError("rate limit")))
    monkeypatch.setattr(fundamentals, "_fetch_margin_cost", lambda code, market: None)
    rep_partial = fundamentals.fetch(tw_q)
    assert rep_partial.valuation.pe == 20.0
    assert rep_partial.roe_pct is None
    assert rep_partial.is_complete is False
    assert fundamentals.is_cache_complete("2330") is False

    # Taiwan stock missing from both market cache and Yahoo
    tw_missing = StockQuote("9999", "9999.TW", "無資料", True, "TWD", "stock")
    with pytest.raises(fundamentals.FundamentalDataUnavailable):
        fundamentals.fetch(tw_missing)

    # US stock found (dividendYield > 0.5 treated as already %, plus ROE & EV/EBITDA)
    us_q = StockQuote("AAPL", "AAPL", "Apple", False, "USD", "stock")
    monkeypatch.setattr(
        fundamentals,
        "_get_yf_info",
        lambda sym: {
            "sector": "Technology",
            "trailingPE": 30.0,
            "priceToBook": 40.0,
            "dividendYield": 0.55,
            "returnOnEquity": 1.42,
            "enterpriseToEbitda": 30.6,
            "marketCap": 3e12,
            "forwardPE": 28.0,
            "revenueGrowth": 0.08,
            "profitMargins": 0.25,
            "fiftyTwoWeekHigh": 250.0,
            "fiftyTwoWeekLow": 170.0,
        },
    )
    rep_us = fundamentals.fetch(us_q)
    assert rep_us.valuation.yield_pct == pytest.approx(0.55)
    assert rep_us.roe_pct == pytest.approx(142.0)
    assert rep_us.ev_ebitda == pytest.approx(30.6)
    assert rep_us.rev_growth_pct == pytest.approx(8.0)

    # US stock with decimal dividendYield (<= 0.5 multiplied by 100)
    monkeypatch.setattr(fundamentals, "_get_yf_info", lambda sym: {"trailingPE": 20.0, "dividendYield": 0.025})
    rep_us2 = fundamentals.fetch(us_q)
    assert rep_us2.valuation.yield_pct == pytest.approx(2.5)

    # US stock with empty info raises
    monkeypatch.setattr(fundamentals, "_get_yf_info", lambda sym: {})
    with pytest.raises(fundamentals.FundamentalDataUnavailable):
        fundamentals.fetch(us_q)

    # US yfinance exception raises
    monkeypatch.setattr(fundamentals, "_get_yf_info", MagicMock(side_effect=RuntimeError("boom")))
    with pytest.raises(fundamentals.FundamentalDataUnavailable):
        fundamentals.fetch(us_q)


def test_finmind_dataset_vwap_and_fifo_margin_cost(monkeypatch):
    # _fetch_finmind_dataset: token included when set, non-list, and exception
    resp = MagicMock()
    resp.json.return_value = {"data": [{"date": "2026-12-01"}]}
    mock_get = MagicMock(return_value=resp)
    monkeypatch.setattr(fundamentals.requests, "get", mock_get)
    monkeypatch.setattr(fundamentals.config, "FINMIND_API_TOKEN", "secret-tok")
    assert fundamentals._fetch_finmind_dataset("TaiwanStockPrice", "2330", "2026-11-01") == [{"date": "2026-12-01"}]
    assert mock_get.call_args.kwargs["params"]["token"] == "secret-tok"

    monkeypatch.setattr(fundamentals.config, "FINMIND_API_TOKEN", "")
    resp.json.return_value = {"data": "not-a-list"}
    assert fundamentals._fetch_finmind_dataset("TaiwanStockPrice", "2330", "2026-11-01") == []

    monkeypatch.setattr(fundamentals.requests, "get", MagicMock(side_effect=RuntimeError("net")))
    assert fundamentals._fetch_finmind_dataset("TaiwanStockPrice", "2330", "2026-11-01") == []

    # _daily_vwap paths: exact VWAP, typical price fallback, close-only fallback, invalid
    assert fundamentals._daily_vwap({"Trading_Volume": 1000, "Trading_money": 105000}) == pytest.approx(105.0)
    assert fundamentals._daily_vwap({"Trading_Volume": 0, "max": 102, "min": 98, "close": 100}) == pytest.approx(100.0)
    assert fundamentals._daily_vwap({"close": 99.5}) == pytest.approx(99.5)
    assert fundamentals._daily_vwap({"close": 0}) is None

    # _compute_margin_cost: exact FIFO backward accumulation with partial boundary day
    # Today balance = 150 lots.
    # 12-02: buy 100 @ VWAP 110 -> take 100 (remaining 50)
    # 12-01: buy 100 @ VWAP 100 -> take 50  (remaining 0 -> stop!)
    # 11-30: buy 500 @ VWAP 50  -> ignored because balance already matched!
    # Expected cost = (100*110 + 50*100) / 150 = 16000 / 150 = 106.6667
    margin_rows = [
        {"date": "2026-11-30", "MarginPurchaseBuy": 500, "MarginPurchaseTodayBalance": 200},
        {"date": "2026-12-01", "MarginPurchaseBuy": 100, "MarginPurchaseTodayBalance": 120},
        {"date": "2026-12-02", "MarginPurchaseBuy": 100, "MarginPurchaseTodayBalance": 150},
    ]
    price_rows = [
        {"date": "", "close": 50},
        {"date": "2026-11-30", "Trading_Volume": 1000, "Trading_money": 50000, "close": 50},
        {"date": "2026-12-01", "Trading_Volume": 1000, "Trading_money": 100000, "close": 100},
        {"date": "2026-12-02", "Trading_Volume": 1000, "Trading_money": 110000, "close": 112},
    ]
    cost, pnl, maint = fundamentals._compute_margin_cost(margin_rows, price_rows, market="TWSE")
    assert cost == pytest.approx(16000.0 / 150.0)
    assert pnl == pytest.approx((112.0 - cost) / cost * 100.0)
    assert maint == pytest.approx(112.0 / (cost * 0.6) * 100.0)

    # TPEx uses 50% loan ratio -> higher maintenance ratio for same price/cost
    _, _, maint_tpex = fundamentals._compute_margin_cost(margin_rows, price_rows, market="TPEX")
    assert maint_tpex == pytest.approx(112.0 / (cost * 0.5) * 100.0)

    # Edge cases: empty, zero balance, no matching buys, missing latest close
    assert fundamentals._compute_margin_cost([], price_rows) == (None, None, None)
    assert fundamentals._compute_margin_cost(
        [{"date": "2026-12-02", "MarginPurchaseBuy": 0, "MarginPurchaseTodayBalance": 0}], price_rows
    ) == (None, None, None)
    assert fundamentals._compute_margin_cost(
        [{"date": "2026-12-02", "MarginPurchaseBuy": 0, "MarginPurchaseTodayBalance": 100}], price_rows
    ) == (None, None, None)
    cost_no_cl, pnl_no_cl, maint_no_cl = fundamentals._compute_margin_cost(
        [{"date": "2026-12-02", "MarginPurchaseBuy": 100, "MarginPurchaseTodayBalance": 100}],
        [{"date": "2026-12-02", "Trading_Volume": 1000, "Trading_money": 100000, "close": 0}],
    )
    assert cost_no_cl == pytest.approx(100.0)
    assert pnl_no_cl is None and maint_no_cl is None


def test_fetch_margin_cost_cache_eviction_and_timeout(monkeypatch):
    calls = {"n": 0}

    def fake_ds(dataset: str, stock_id: str, start_date: str):
        calls["n"] += 1
        if dataset == "TaiwanStockMarginPurchaseShortSale":
            return [{"date": "2026-12-01", "MarginPurchaseBuy": 100, "MarginPurchaseTodayBalance": 100}]
        return [{"date": "2026-12-01", "Trading_Volume": 1000, "Trading_money": 100000, "close": 105}]

    monkeypatch.setattr(fundamentals, "_fetch_finmind_dataset", fake_ds)
    monkeypatch.setattr(fundamentals, "_MC_CACHE_MAX_ENTRIES", 1)

    e1 = fundamentals._fetch_margin_cost("2330", "TWSE")
    assert e1 is not None and e1.cost == pytest.approx(100.0)
    assert e1.pnl_pct == pytest.approx(5.0)
    # Cache hit
    e1_hit = fundamentals._fetch_margin_cost("2330", "TWSE")
    assert e1_hit is e1 and calls["n"] == 2
    # Eviction when exceeding max entries
    e2 = fundamentals._fetch_margin_cost("6488", "TPEX")
    assert e2 is not None and "TWSE:2330" not in fundamentals._mc_cache

    # Empty upstream -> returns None
    fundamentals.clear_cache()
    monkeypatch.setattr(fundamentals, "_fetch_finmind_dataset", lambda ds, sid, sd: [])
    assert fundamentals._fetch_margin_cost("2330", "TWSE") is None

    # Timeout degrades gracefully
    def slow_ds(ds: str, sid: str, sd: str):
        time.sleep(0.25)
        return []

    monkeypatch.setattr(fundamentals, "_fetch_finmind_dataset", slow_ds)
    assert fundamentals._fetch_margin_cost("2330", "TWSE", budget=0.03) is None


def test_market_tables_returns_cached_tuple(monkeypatch):
    fundamentals.clear_cache()
    val = {"2330": fundamentals.Valuation(20.0, 5.0, 2.0)}
    rev = {"2330": fundamentals.MonthlyRevenue("2026/11", 2500.0, 1.0, 30.0, 25.0)}
    mgn = {"2330": fundamentals.MarginInfo(margin_balance=10000, margin_change=500)}
    fundamentals._caches["TWSE"] = fundamentals._TwFundCache(val, rev, mgn, time.monotonic(), is_complete=True)
    v, r, m, ok = fundamentals.market_tables("TWSE")
    assert v == val and r == rev and m == mgn and ok is True

