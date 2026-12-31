"""Unit & HTTP tests for app.main (FastAPI endpoints, LINE webhook, command routing)."""
from __future__ import annotations

import os
import time
from datetime import date
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from linebot.v3.exceptions import InvalidSignatureError

from app import config, main
from app.stock import data, fundamentals, institutional, tw_directory


@pytest.fixture(autouse=True)
def _reset_guardrails():
    main.rate_limiter.reset()
    main.response_cache.clear()
    yield
    main.rate_limiter.reset()
    main.response_cache.clear()


def _event(text: str = "", source_type: str = "user", user_id: str = "U123", postback_data: str = ""):
    return SimpleNamespace(
        reply_token="tok-1",
        source=SimpleNamespace(type=source_type, user_id=user_id),
        message=SimpleNamespace(text=text),
        postback=SimpleNamespace(data=postback_data),
    )


def _sample_df() -> pd.DataFrame:
    idx = pd.date_range("2026-11-18", periods=3, freq="D")
    return pd.DataFrame(
        {"Open": [100.0, 101.0, 102.0], "High": [102.0, 103.0, 104.0], "Low": [99.0, 100.0, 101.0], "Close": [101.0, 102.0, 103.0], "Volume": [1000.0, 2000.0, 3000.0]},
        index=idx,
    )


def test_http_health_charts_and_webhook(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CHART_DIR", str(tmp_path))
    monkeypatch.setattr(main, "_base_url_from_request", "")
    client = TestClient(main.app)

    # Health check
    r = client.get("/")
    assert r.status_code == 200
    assert r.text == "StockV OK"

    # Chart endpoint: invalid name, missing file, valid file
    assert client.get("/charts/not-hex.png").status_code == 404
    valid_name = "a" * 32 + ".png"
    assert client.get(f"/charts/{valid_name}").status_code == 404
    (tmp_path / valid_name).write_bytes(b"\x89PNG\r\n\x1a\n")
    r_png = client.get(f"/charts/{valid_name}")
    assert r_png.status_code == 200
    assert r_png.headers["content-type"] == "image/png"

    # Webhook: valid signature sets _base_url_from_request and returns OK
    monkeypatch.setattr(main.handler, "handle", MagicMock())
    r_ok = client.post("/webhook", content=b"{}", headers={"X-Line-Signature": "sig", "host": "stockv.example.com"})
    assert r_ok.status_code == 200
    assert main._base_url_from_request == "https://stockv.example.com"

    # Webhook: invalid signature returns 400
    monkeypatch.setattr(main.handler, "handle", MagicMock(side_effect=InvalidSignatureError("bad")))
    r_bad = client.post("/webhook", content=b"{}", headers={"X-Line-Signature": "bad"})
    assert r_bad.status_code == 400


def test_cleanup_charts_and_start_loading(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "CHART_DIR", str(tmp_path))
    old_f = tmp_path / "old.png"
    new_f = tmp_path / "new.png"
    old_f.write_bytes(b"old")
    new_f.write_bytes(b"new")
    old_time = time.time() - config.CHART_TTL_SECONDS - 60
    os.utime(old_f, (old_time, old_time))

    main._cleanup_charts()
    assert not old_f.exists()
    assert new_f.exists()

    # Non-existent dir handled gracefully
    monkeypatch.setattr(config, "CHART_DIR", str(tmp_path / "missing"))
    main._cleanup_charts()

    # _start_loading: group chat skips, missing user_id skips, user calls API, error swallowed
    api_mock = MagicMock()
    monkeypatch.setattr(main, "ApiClient", MagicMock())
    monkeypatch.setattr(main, "MessagingApi", MagicMock(return_value=api_mock))

    main._start_loading(_event(source_type="group"))
    main._start_loading(_event(source_type="user", user_id=""))
    assert api_mock.show_loading_animation.call_count == 0

    main._start_loading(_event(source_type="user", user_id="U123"))
    assert api_mock.show_loading_animation.call_count == 1

    api_mock.show_loading_animation.side_effect = RuntimeError("line err")
    main._start_loading(_event(source_type="user", user_id="U123"))


def test_parse_command_empty_and_base_url(monkeypatch):
    assert main._parse_command("   ") is None
    monkeypatch.setattr(config, "BASE_URL", "https://prod.example.com")
    assert main._base_url() == "https://prod.example.com"


def test_handle_command_all_kinds(tmp_path, monkeypatch):
    tw_q = data.StockQuote("2330", "2330.TW", "台積電", True, "TWD", "stock")
    df = _sample_df()
    snap = data.QuickSnapshot(tw_q, 103.0, 102.0, 102.0, 104.0, 101.0, 3000.0, "2026/11/20")
    inst_rep = institutional.InstReport("2330", "台積電", [institutional.InstDay(date(2026, 11, 20), 1000, 200, 50, 1250)])
    div_rep = data.DividendReport(tw_q, 103.0, [data.AnnualDividend(2026, 4.0)], date(2026, 6, 1), 4.0, 4.0, 3.88)
    fund_rep = fundamentals.FundamentalReport(tw_q, valuation=fundamentals.Valuation(20.0, 5.0, 2.0))

    monkeypatch.setattr(config, "CHART_DIR", str(tmp_path))
    monkeypatch.setattr(config, "BASE_URL", "https://example.test")
    monkeypatch.setattr(config, "GCS_CHART_BUCKET", "")
    monkeypatch.setattr(main.charts, "intraday_chart", MagicMock())
    monkeypatch.setattr(main.charts, "candlestick_chart", MagicMock())
    monkeypatch.setattr(main.charts, "institutional_chart", MagicMock())
    monkeypatch.setattr(main.charts, "dividend_chart", MagicMock())

    # FX overview
    monkeypatch.setattr(data, "fx_overview", lambda: [snap])
    assert len(main._handle_command("P", "外匯")) == 1

    # Quick quote (#)
    monkeypatch.setattr(data, "resolve", lambda q: tw_q)
    monkeypatch.setattr(data, "quick_quote", lambda q: snap)
    monkeypatch.setattr(fundamentals, "lookup_valuation", lambda c: fundamentals.Valuation(20.0, 5.0, 2.0))
    assert len(main._handle_command("#", "2330")) == 1

    # T market
    monkeypatch.setattr(institutional, "fetch_market", lambda: inst_rep)
    assert len(main._handle_command("T", "台股")) == 1

    # T digit fallback & non-Taiwan hint
    monkeypatch.setattr(tw_directory, "lookup", lambda q: None)
    monkeypatch.setattr(institutional, "fetch", lambda t, market=None: inst_rep)
    assert len(main._handle_command("T", "2330")) == 1
    non_tw = main._handle_command("T", "AAPL")
    assert "T 指令支援台股" in non_tw[0].text
    with pytest.raises(data.StockNotFoundError):
        main._handle_command("T", "未知公司")

    # D, F, P, K, KW
    monkeypatch.setattr(data, "dividends", lambda q: div_rep)
    assert len(main._handle_command("D", "2330")) == 1

    monkeypatch.setattr(fundamentals, "fetch", lambda q: fund_rep)
    assert len(main._handle_command("F", "2330")) == 1

    monkeypatch.setattr(data, "intraday", lambda q: (df, 102.0))
    assert len(main._handle_command("P", "2330")) == 1

    monkeypatch.setattr(data, "kline_history", lambda q, timeframe="D": df)
    assert len(main._handle_command("K", "2330")) == 1
    assert len(main._handle_command("KW", "2330")) == 1


@pytest.mark.parametrize(
    ("exc", "expected_substr"),
    [
        (institutional.InstitutionalDataUnavailable("2330"), "法人資料"),
        (data.DividendDataUnavailable("2330"), "配息資料"),
        (fundamentals.FundamentalDataBusy("TWSE"), "資料源忙碌中"),
        (fundamentals.FundamentalDataUnavailable("2330"), "基本面資料"),
        (RuntimeError("boom"), "系統忙碌中"),
    ],
)
def test_execute_and_reply_error_handlers(monkeypatch, exc, expected_substr):
    replies = []
    monkeypatch.setattr(main, "_start_loading", MagicMock())
    monkeypatch.setattr(main, "_cleanup_charts", MagicMock())
    monkeypatch.setattr(main, "_handle_command", MagicMock(side_effect=exc))
    monkeypatch.setattr(main, "_reply", lambda tok, msgs: replies.append(msgs))

    main._execute_and_reply(_event(), "P", "2330", is_group=False)
    assert len(replies) == 1
    assert expected_substr in replies[0][0].text


def test_on_message_help_and_invalid_postback(monkeypatch):
    replies = []
    monkeypatch.setattr(main, "_reply", lambda tok, msgs: replies.append(msgs))

    main.on_message(_event(text="help"))
    assert len(replies) == 1
    assert "指令說明" in replies[0][0].alt_text

    # Invalid postback stays quiet
    main.on_postback(_event(postback_data="invalid=1"))
    assert len(replies) == 1


def test_disambiguation_card_and_taifex_canonical_target(monkeypatch):
    replies = []
    monkeypatch.setattr(main, "_start_loading", MagicMock())
    monkeypatch.setattr(main, "_cleanup_charts", MagicMock())
    monkeypatch.setattr(main, "_reply", lambda tok, msgs: replies.append(msgs))
    monkeypatch.setattr(main, "_handle_command", MagicMock(side_effect=data.StockNotFoundError("倍利")))
    monkeypatch.setattr(tw_directory, "lookup", lambda q: None)
    monkeypatch.setattr(
        tw_directory,
        "search_prefix",
        lambda q, limit=6: [tw_directory.TwStock("7822", "倍利科", ".TW", "TWSE")] if q == "倍利" else [],
    )

    # 1-on-1 ambiguous CJK returns interactive disambiguation Flex card
    main._execute_and_reply(_event(), "P", "倍利", is_group=False)
    assert len(replies) == 1
    assert "符合「倍利」" in replies[0][0].alt_text

    # 1-on-1 unknown CJK with no prefix matches returns standard not-found text
    main.rate_limiter.reset()
    main._execute_and_reply(_event(), "P", "不存在公司", is_group=False)
    assert "找不到「不存在公司」" in replies[1][0].text

    # Group chat stays silent on unknown CJK (zero false positives)
    main.rate_limiter.reset()
    main._execute_and_reply(_event(source_type="group"), "P", "倍利", is_group=True)
    assert len(replies) == 2

    # _canonical_target unifies TAIFEX futures queries
    monkeypatch.setattr(
        main.futures,
        "lookup_explicit",
        lambda q: main.futures.FuturesProduct("JBF", "4", "創意期貨", "3443", False) if q in ("創意期", "JBFFF") else None,
    )
    assert main._canonical_target("創意期") == "TAIFEX:JBF"
    assert main._canonical_target("JBFFF") == "TAIFEX:JBF"


def test_ranking_commands_hub_postback_and_errors(monkeypatch):
    from app.stock import rankings

    assert main._parse_command("排行") == ("R", rankings.HUB_KEY)
    assert main._parse_command("R高價") == ("R", "price")
    assert main._parse_command("榜外資買") == ("R", "foreign_buy")
    assert main._parse_command("高殖利率") == ("R", "yield")
    assert main._parse_postback("cmd=R&q=price") == ("R", "price")
    assert main._parse_postback("cmd=R&q=HUB") == ("R", rankings.HUB_KEY)
    assert main._parse_postback("cmd=R&q=nope") is None

    # Opening 排行 / HUB replies immediately without consuming the 4s user cooldown
    replies = []
    monkeypatch.setattr(main, "_reply", lambda tok, msgs: replies.append(msgs))
    monkeypatch.setattr(main, "_start_loading", MagicMock())
    monkeypatch.setattr(main, "_cleanup_charts", MagicMock())

    main.on_message(_event(text="排行"))
    assert len(replies) == 1
    assert "排行榜總覽" in replies[0][0].alt_text

    # Postback HUB also opens directly
    main.on_postback(_event(postback_data="cmd=R&q=HUB"))
    assert len(replies) == 2
    assert "排行榜總覽" in replies[1][0].alt_text

    # Immediately tapping a board after 排行 is NOT throttled
    sample_report = rankings.RankingReport(
        board=rankings.board_spec("price"),
        entries=[rankings.RankingEntry(1, "5274", "信驊", "TPEX", "4,280", "+4.39%", "up")],
        as_of="盤後 2026/12/31",
        is_complete=True,
    )
    monkeypatch.setattr(rankings, "fetch", lambda key: sample_report)
    monkeypatch.setattr(rankings, "is_cache_complete", lambda key: True)
    main.on_message(_event(text="R高價"))
    assert len(replies) == 3
    assert "台股高價股排行" in replies[2][0].alt_text
    assert main.response_cache.get("R", "RANK:PRICE") is not None

    # _handle_command("R", "HUB") works directly too
    assert "排行榜總覽" in main._handle_command("R", rankings.HUB_KEY)[0].alt_text

    # Partial ranking skips 600s cache
    main.rate_limiter.reset()
    main.response_cache.clear()
    monkeypatch.setattr(rankings, "is_cache_complete", lambda key: False)
    main._execute_and_reply(_event(), "R", "price", is_group=False)
    assert main.response_cache.get("R", "RANK:PRICE") is None

    # Error handlers: RankingNotFoundError & RankingDataUnavailable
    main.rate_limiter.reset()
    monkeypatch.setattr(rankings, "fetch", MagicMock(side_effect=rankings.RankingNotFoundError("bad")))
    main._execute_and_reply(_event(), "R", "bad", is_group=False)
    assert "查無此排行榜" in replies[-1][0].text

    main.rate_limiter.reset()
    monkeypatch.setattr(rankings, "fetch", MagicMock(side_effect=rankings.RankingDataUnavailable("empty")))
    main._execute_and_reply(_event(), "R", "price", is_group=False)
    assert "排行榜資料暫時無法取得" in replies[-1][0].text

