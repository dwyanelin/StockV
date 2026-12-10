"""Unit tests for app.stock.futures (TAIFEX day/night quotes & 1M intraday) and data integration."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pandas as pd
import pytest

from app.stock import aliases, data, futures

_TW_TZ = timezone(timedelta(hours=8))


def test_fnum_and_preferred_sessions():
    assert futures._fnum("39,275.00") == 39275.0
    assert futures._fnum(None) is None
    assert futures._fnum("--") is None
    assert futures._fnum("bad") is None

    day_dt = datetime(2026, 11, 26, 10, 30, tzinfo=_TW_TZ)
    assert futures._preferred_sessions(day_dt) == (("0", "日盤"), ("1", "夜盤"))

    night_dt = datetime(2026, 11, 26, 17, 15, tzinfo=_TW_TZ)
    assert futures._preferred_sessions(night_dt) == (("1", "夜盤"), ("0", "日盤"))

    after_midnight = datetime(2026, 11, 27, 2, 0, tzinfo=_TW_TZ)
    assert futures._preferred_sessions(after_midnight) == (("1", "夜盤"), ("0", "日盤"))


def test_post_handles_valid_non_dict_and_error(monkeypatch):
    resp = MagicMock()
    resp.json.return_value = {"RtData": {}}
    monkeypatch.setattr(futures.requests, "post", MagicMock(return_value=resp))
    assert futures._post("getQuoteList", {}) == {"RtData": {}}

    resp.json.return_value = ["not-a-dict"]
    assert futures._post("getQuoteList", {}) is None

    monkeypatch.setattr(futures.requests, "post", MagicMock(side_effect=RuntimeError("net")))
    assert futures._post("getQuoteList", {}) is None


def test_fetch_quote_and_fallback_sessions(monkeypatch):
    sample = {
        "RtData": {
            "QuoteList": [
                {"SymbolID": "TXF-S", "DispCName": "臺指現貨", "CLastPrice": "39151.81"},
                {
                    "SymbolID": "TXFL6-M",
                    "DispCName": "臺指期126",
                    "CLastPrice": "39275.00",
                    "COpenPrice": "39250.00",
                    "CHighPrice": "39559.00",
                    "CLowPrice": "39112.00",
                    "CRefPrice": "39492.00",
                    "CTotalVolume": "7202",
                    "CTime": "171843",
                },
            ]
        }
    }
    monkeypatch.setattr(futures, "_post", MagicMock(return_value=sample))
    now = datetime(2026, 11, 26, 17, 20, tzinfo=_TW_TZ)
    q = futures.fetch_quote("TXF", now=now)
    assert q["symbol_id"] == "TXFL6-M"
    assert q["name"] == "臺指期126 (夜盤)"
    assert q["price"] == 39275.0
    assert q["prev_close"] == 39492.0
    assert q["as_of"] == "2026/11/26 17:18"

    # Non-6-digit CTime fallback
    sample["RtData"]["QuoteList"][1]["CTime"] = ""
    q2 = futures.fetch_quote("TXF", now=now)
    assert q2["as_of"] == "2026/11/26 17:20"

    # Empty QuoteList raises
    monkeypatch.setattr(futures, "_post", MagicMock(return_value={"RtData": {"QuoteList": []}}))
    with pytest.raises(futures.FuturesDataUnavailable):
        futures.fetch_quote("TXF", now=now)


def test_fetch_intraday_handles_night_midnight_wrap_and_errors(monkeypatch):
    q_dict = {
        "symbol_id": "TXFL6-M",
        "name": "臺指期126 (夜盤)",
        "session": "夜盤",
        "price": 39275.0,
        "prev_close": 39492.0,
        "open": 39250.0,
        "high": 39559.0,
        "low": 39112.0,
        "volume": 7202.0,
        "as_of": "2026/11/27 01:05",
    }
    monkeypatch.setattr(futures, "fetch_quote", MagicMock(return_value=q_dict))

    ticks = {
        "RtData": {
            "Ticks": [
                ["150100", "39250", "39273", "39215", "39258", "365"],
                ["000500", "39260", "39280", "39250", "39275", "50"],
                ["bad", "1", "2", "3", "4", "5"],
                ["150200", "", "2", "3", "4", "5"],
                "not-a-list",
            ]
        }
    }
    monkeypatch.setattr(futures, "_post", MagicMock(return_value=ticks))
    after_midnight = datetime(2026, 11, 27, 1, 5, tzinfo=_TW_TZ)
    q_out, df, prev = futures.fetch_intraday("TXF", now=after_midnight)
    assert q_out["symbol_id"] == "TXFL6-M"
    assert prev == 39492.0
    assert len(df) == 2
    assert df.index[0].day == 26  # 15:01 belongs to Nov 26
    assert df.index[1].day == 27  # 00:05 wrapped to Nov 27

    # Empty ticks raises
    monkeypatch.setattr(futures, "_post", MagicMock(return_value={"RtData": {"Ticks": []}}))
    with pytest.raises(futures.FuturesDataUnavailable):
        futures.fetch_intraday("TXF", now=after_midnight)

    # All invalid ticks raises
    monkeypatch.setattr(futures, "_post", MagicMock(return_value={"RtData": {"Ticks": [["bad", "1", "2", "3", "4", "5"]]}}))
    with pytest.raises(futures.FuturesDataUnavailable):
        futures.fetch_intraday("TXF", now=after_midnight)


def test_aliases_and_data_integration_for_taifex_and_us_futures(monkeypatch):
    assert aliases.lookup("台指期").yahoo_symbol == "TAIFEX:TXF"
    assert aliases.lookup("小台").yahoo_symbol == "TAIFEX:MXF"
    assert aliases.lookup("小那").yahoo_symbol == "NQ=F"
    assert aliases.lookup("小標普").yahoo_symbol == "ES=F"
    assert aliases.lookup("小道").yahoo_symbol == "YM=F"

    q = data.resolve("台指期")
    assert q.yahoo_symbol == "TAIFEX:TXF"
    assert q.asset_type == "futures"

    # quick_quote delegates to futures.fetch_quote
    fake_q = {
        "symbol_id": "TXFL6-M",
        "name": "臺指期126 (夜盤)",
        "session": "夜盤",
        "price": 39275.0,
        "prev_close": 39492.0,
        "open": 39250.0,
        "high": 39559.0,
        "low": 39112.0,
        "volume": 7202.0,
        "as_of": "2026/11/26 17:20",
    }
    monkeypatch.setattr(futures, "fetch_quote", MagicMock(return_value=fake_q))
    snap = data.quick_quote(q)
    assert snap.price == 39275.0
    assert snap.quote.name == "臺指期126 (夜盤)"

    # quick_quote error maps to StockNotFoundError
    monkeypatch.setattr(futures, "fetch_quote", MagicMock(side_effect=futures.FuturesDataUnavailable("TXF")))
    with pytest.raises(data.StockNotFoundError):
        data.quick_quote(q)

    # intraday delegates to futures.fetch_intraday
    idx = pd.date_range("2026-11-26 15:01", periods=2, freq="min", tz="Asia/Taipei")
    df_in = pd.DataFrame({"Open": [1.0, 2.0], "High": [2.0, 3.0], "Low": [1.0, 2.0], "Close": [1.5, 2.5], "Volume": [10, 20]}, index=idx)
    monkeypatch.setattr(futures, "fetch_intraday", MagicMock(return_value=(fake_q, df_in, 39492.0)))
    df_out, prev = data.intraday(q)
    assert len(df_out) == 2
    assert prev == 39492.0

    # intraday error maps to StockNotFoundError
    monkeypatch.setattr(futures, "fetch_intraday", MagicMock(side_effect=futures.FuturesDataUnavailable("TXF")))
    with pytest.raises(data.StockNotFoundError):
        data.intraday(q)

    # kline_history falls back to ^TWII cleanly
    fake_tk = MagicMock()
    fake_tk.history.return_value = df_in
    monkeypatch.setattr(data.yf, "Ticker", MagicMock(return_value=fake_tk))
    kdf = data.kline_history(q, "D")
    assert len(kdf) == 2

    # Single-stock future kline_history resolves underlying spot stock
    futures.clear_cache()
    jbf = futures.FuturesProduct("JBF", "4", "創意期貨", "3443", False)
    futures._catalog_cache = futures._build_catalog([jbf])
    monkeypatch.setattr(
        data.tw_directory,
        "lookup_code",
        lambda c: data.tw_directory.TwStock("3443", "創意", ".TW", "TWSE") if c == "3443" else None,
    )
    q_jbf = data.StockQuote("JBF", "TAIFEX:JBF", "創意期貨", True, "TWD", "futures")
    kdf_jbf = data.kline_history(q_jbf, "D")
    assert len(kdf_jbf) == 2
    assert "參考現貨 3443" in q_jbf.name
    futures.clear_cache()


def test_taifex_catalog_lookup_explicit_and_cid_fallback(monkeypatch):
    futures.clear_cache()
    sample_products = [
        futures.FuturesProduct("TXF", "1", "臺指期", "", False),
        futures.FuturesProduct("MXF", "1", "小臺指期", "", True),
        futures.FuturesProduct("MX4", "1", "小臺指期", "", True),  # weekly should not shadow MXF
        futures.FuturesProduct("TMF", "1", "微臺指期", "", True),
        futures.FuturesProduct("EXF", "1", "電子期", "", False),
        futures.FuturesProduct("JBF", "4", "創意期貨", "3443", False),
        futures.FuturesProduct("RWF", "8", "小型創意期貨", "3443", True),
        futures.FuturesProduct("CDF", "4", "台積電期貨", "2330", False),
        futures.FuturesProduct("QFF", "8", "小型台積電期貨", "2330", True),
        futures.FuturesProduct("NYF", "5", "元大台灣50ETF期貨", "0050", False),
    ]
    cat = futures._build_catalog(sample_products)
    futures._catalog_cache = cat

    monkeypatch.setattr(
        futures.tw_directory,
        "lookup",
        lambda q: futures.tw_directory.TwStock("3443", "創意", ".TW", "TWSE") if q in ("創意", "創意電子") else None,
    )

    # Explicit Chinese queries (including 近 / 近月 / 期貨 / 小型 / stock code)
    assert futures.lookup_explicit("創意期").cid == "JBF"
    assert futures.lookup_explicit("創意期近").cid == "JBF"
    assert futures.lookup_explicit("創意期貨近月").cid == "JBF"
    assert futures.lookup_explicit("3443期").cid == "JBF"
    assert futures.lookup_explicit("創意電子期").cid == "JBF"
    assert futures.lookup_explicit("小創意期").cid == "RWF"
    assert futures.lookup_explicit("小型創意期近").cid == "RWF"
    assert futures.lookup_explicit("小3443期").cid == "RWF"
    assert futures.lookup_explicit("小台積電期").cid == "QFF"
    assert futures.lookup_explicit("2330期").cid == "CDF"
    assert futures.lookup_explicit("微台指近").cid == "TMF"
    assert futures.lookup_explicit("電子期").cid == "EXF"
    assert futures.lookup_explicit("小臺指期").cid == "MXF"

    # Explicit contract / front-month codes (no US equity collision)
    assert futures.lookup_explicit("JBFFF").cid == "JBF"
    assert futures.lookup_explicit("JBF00").cid == "JBF"
    assert futures.lookup_explicit("JBF1").cid == "JBF"
    assert futures.lookup_explicit("JBFL6").cid == "JBF"
    assert futures.lookup_explicit("CDFA7").cid == "CDF"

    # Ordinary stocks / non-futures return None without false matches
    assert futures.lookup_explicit("") is None
    assert futures.lookup_explicit("AAPL") is None
    assert futures.lookup_explicit("TMF") is None
    assert futures.lookup_explicit("台積電") is None
    assert futures.lookup_explicit("不存在期") is None

    # Bare CID fallback (post-Yahoo)
    assert futures.lookup_by_cid("JBF").cid == "JBF"
    assert futures.lookup_by_cid("JBFF").cid == "JBF"
    assert futures.lookup_by_cid("INVALID") is None

    # data.resolve routes explicit futures directly, US tickers before CID, and bare CID after Yahoo
    monkeypatch.setattr(data.tw_directory, "lookup", lambda q: None)
    assert data.resolve("創意期近").yahoo_symbol == "TAIFEX:JBF"
    assert data.resolve("JBFFF").yahoo_symbol == "TAIFEX:JBF"

    monkeypatch.setattr(data, "_has_data", lambda sym: sym == "TMF")
    fake_tk = MagicMock()
    fake_tk.info = {"shortName": "Direxion 3x Treasury", "currency": "USD"}
    monkeypatch.setattr(data.yf, "Ticker", MagicMock(return_value=fake_tk))
    assert data.resolve("TMF").yahoo_symbol == "TMF"  # US ETF NOT shadowed!
    assert data.resolve("JBF").yahoo_symbol == "TAIFEX:JBF"  # falls back to TAIFEX CID!
    futures.clear_cache()


def test_catalog_fetch_caching_and_ref_price_fallback(monkeypatch):
    futures.clear_cache()
    calls = []

    def fake_post(endpoint, payload):
        calls.append(payload.get("KindID"))
        if payload.get("KindID") == "4":
            return {
                "RtData": {
                    "QuoteList": [
                        {"SymbolID": "JBF-S", "DispCName": "創意現貨", "SpotID": "3443"},
                        {"SymbolID": "JBFL6/A7-F", "DispCName": "創意期貨126/017", "SpotID": "3443"},
                        {"SymbolID": "JBFL6-F", "DispCName": "創意期貨126", "SpotID": "3443", "CLastPrice": "0.00", "CRefPrice": "6755.00"},
                        {"SymbolID": "JBFL6-F", "DispCName": "創意期貨126", "SpotID": "3443"},  # duplicate CID skipped
                        {"SymbolID": "AB", "DispCName": "Short"},
                    ]
                }
            }
        return {"RtData": {"QuoteList": []}}

    monkeypatch.setattr(futures, "_post", fake_post)
    prod = futures.get_product("JBF")
    assert prod is not None and prod.kind_id == "4" and prod.spot_id == "3443"
    assert futures.get_product("") is None

    # Cache hit
    n_before = len(calls)
    assert futures.get_product("JBF").cid == "JBF"
    assert len(calls) == n_before

    # When CLastPrice is 0.00, fetch_quote falls back cleanly to CRefPrice
    now = datetime(2026, 12, 10, 9, 0, tzinfo=_TW_TZ)
    q = futures.fetch_quote("JBF", now=now)
    assert q["price"] == 6755.0
    assert q["prev_close"] == 6755.0

    # Stale cache fallback when upstream returns empty
    futures._catalog_cache.loaded_at = -999999.0
    monkeypatch.setattr(futures, "_post", lambda ep, pl: {"RtData": {"QuoteList": []}})
    assert futures.get_product("JBF").cid == "JBF"

    # Empty cache + empty upstream
    futures.clear_cache()
    assert futures.get_product("JBF") is None
    assert futures._resolve_kind_id("JBF", None) == "1"
    assert futures._resolve_kind_id("JBF", "4") == "4"
    futures.clear_cache()
