"""Unit tests for app.flex (formatting helpers and LINE Flex Message builders)."""
from __future__ import annotations

import json
from datetime import date

import pandas as pd

from app import flex
from app.stock.data import AnnualDividend, DividendReport, QuickSnapshot, StockQuote
from app.stock.fundamentals import FundamentalReport, MarginInfo, MonthlyRevenue, Valuation
from app.stock.institutional import InstDay, InstReport
from app.stock.tdcc import TdccSummary


def _tw_quote() -> StockQuote:
    return StockQuote("2330", "2330.TW", "台積電", True, "TWD", "stock")


def _us_quote() -> StockQuote:
    return StockQuote("AAPL", "AAPL", "Apple", False, "USD", "stock")


def _ohlcv_df(n: int = 5, base: float = 100.0) -> pd.DataFrame:
    idx = pd.date_range("2026-11-01", periods=n, freq="D")
    closes = [base + i for i in range(n)]
    return pd.DataFrame(
        {
            "Open": [c - 0.5 for c in closes],
            "High": [c + 1.0 for c in closes],
            "Low": [c - 1.0 for c in closes],
            "Close": closes,
            "Volume": [10_000.0] * n,
        },
        index=idx,
    )


def test_formatting_helpers():
    assert flex._up_down(True) == (flex._UP_TW, flex._DOWN_TW)
    assert flex._up_down(False) == (flex._DOWN_TW, flex._UP_TW)

    assert flex._fmt_px(None) == "--"
    assert flex._fmt_px(0.2145) == "0.2145"
    assert flex._fmt_px(1050.5) == "1,050.50"

    assert flex._fmt_vol(0, True) == "--"
    assert flex._fmt_vol(5_000, True) == "5張"
    assert flex._fmt_vol(25_000_000, True) == "2.50萬張"
    assert flex._fmt_vol(480, True, "futures") == "480口"
    assert flex._fmt_vol(15_000, True, "futures") == "1.50萬口"
    assert flex._fmt_vol(2_500_000, False) == "2.50M"
    assert flex._fmt_vol(2_500, False) == "2.5K"
    assert flex._fmt_vol(500, False) == "500"

    assert flex._nav_query(StockQuote("JBF", "TAIFEX:JBF", "創意期貨", True, "TWD", "futures")) == "JBF00"
    assert flex._nav_query(_tw_quote()) == "2330"

    assert flex._fmt_inst(0, 1e8, "億元") == "0.0"
    assert flex._fmt_inst(2.5e8, 1e8, "億元") == "+2.5"
    assert flex._fmt_inst(100, 1000.0, "張") == "0"
    assert flex._fmt_inst(-5000, 1000.0, "張") == "-5"

    assert flex._inst_color(1e8, 1e8, "億元") == flex._UP_TW
    assert flex._inst_color(-1e8, 1e8, "億元") == flex._DOWN_TW
    assert flex._inst_color(0, 1e8, "億元") == flex._MUTED

    assert flex._pct_color(None) == flex._MUTED
    assert flex._pct_color(1.2, True) == flex._UP_TW
    assert flex._pct_color(-1.2, True) == flex._DOWN_TW
    assert flex._pct_color(0.0, True) == flex._MUTED

    assert flex._fmt_pct(None) == "--"
    assert flex._fmt_pct(2.5) == "+2.50%"
    assert flex._fmt_pct(-1.25) == "-1.25%"

    assert flex._fmt_mcap(None) == "--"
    assert flex._fmt_mcap(3.5e12) == "$3.50T"
    assert flex._fmt_mcap(50e9) == "$50.0B"
    assert flex._fmt_mcap(250e6) == "$250M"
    assert flex._fmt_mcap(5000) == "$5,000"
    assert flex._fmt_mcap(53.6e12, is_taiwan=True) == "53.60兆"
    assert flex._fmt_mcap(1471e8, is_taiwan=True) == "1,471億"
    assert flex._fmt_mcap(50e6, is_taiwan=True) == "5,000萬"

    assert flex._roe_color(None) == flex._MUTED
    assert flex._roe_color(20.0) == "#2ebd85"
    assert flex._roe_color(8.5) == flex._TEXT
    assert flex._roe_color(-3.0) == "#f6465d"

    assert flex._fmt_holders(3381152) == "338.1萬"
    assert flex._fmt_holders(3420) == "3,420"
    assert flex._fmt_holders_chg(12500) == "+1.2萬"
    assert flex._fmt_holders_chg(-350) == "-350"

    assert flex._margin_pnl_sub(None) == (None, flex._MUTED)
    assert flex._margin_pnl_sub(3.24) == ("獲利 +3.2%", flex._UP_TW)
    assert flex._margin_pnl_sub(-4.81) == ("套牢 -4.8%", flex._DOWN_TW)
    assert flex._margin_pnl_sub(0.01) == ("持平 0.0%", flex._MUTED)

    assert flex._maint_ratio_style(None) == ("--", flex._MUTED, None, flex._MUTED)
    assert flex._maint_ratio_style(132.4) == ("132.4%", "#f6465d", "近追繳", "#f6465d")
    assert flex._maint_ratio_style(142.0) == ("142.0%", "#f59e0b", "警戒區", "#f59e0b")
    assert flex._maint_ratio_style(171.2) == ("171.2%", "#2ebd85", "安全", "#2ebd85")

    assert flex._margin_usage_style(None, False) == ("--", flex._MUTED, "上市6成", flex._MUTED)
    assert flex._margin_usage_style(0.42, False) == ("0.42%", flex._TEXT, "上市6成", flex._MUTED)
    assert flex._margin_usage_style(32.5, True) == ("32.5%", "#f59e0b", "偏熱 · 上櫃5成", "#f59e0b")


def test_footer_nav_variants():
    from app import main

    tw_nav = flex._footer_nav("2330", "K", True, "stock", kline_tf="D")
    assert len(tw_nav["contents"]) == 2  # timeframe row + primary row
    # Every card button uses MessageAction so tapping sends a visible chat command
    for row in tw_nav["contents"]:
        for btn in row["contents"]:
            action = btn["action"]
            assert action["type"] == "message"
            assert main._parse_command(action["text"]) is not None

    # 1-letter US ticker with KW/KM includes a space so _parse_command parses cleanly
    one_letter_btn = flex._pill_btn("週K", "KW", "F")
    assert one_letter_btn["action"] == {"type": "message", "label": "週K", "text": "KW F"}
    assert main._parse_command(one_letter_btn["action"]["text"]) == ("KW", "F")

    us_nav = flex._footer_nav("AAPL", "P", False, "stock")
    assert len(us_nav["contents"][0]["contents"]) == 4  # no 法人 button

    mkt_nav = flex._footer_nav("台股", "T", True, "index")
    assert len(mkt_nav["contents"][0]["contents"]) == 3

    crypto_nav = flex._footer_nav("BTC", "#", False, "crypto")
    assert len(crypto_nav["contents"][0]["contents"]) == 3


def test_quote_card_with_and_without_valuation():
    snap = QuickSnapshot(_tw_quote(), 1050.0, 1000.0, 1010.0, 1060.0, 1005.0, 20_000_000.0, "2026/11/20")
    val = Valuation(pe=25.0, pb=6.0, yield_pct=1.8)
    msg = flex.quote_card(snap, val)
    assert "台積電" in msg.alt_text
    assert "+50.00" in msg.alt_text

    # Down / flat without valuation
    snap_flat = QuickSnapshot(_us_quote(), 200.0, 200.0, 200.0, 201.0, 199.0, 1000.0, "2026/11/20")
    msg2 = flex.quote_card(snap_flat, None)
    assert "Apple" in msg2.alt_text


def test_intraday_and_candlestick_cards():
    df = _ohlcv_df(n=65, base=100.0)
    df.attrs["total_volume"] = 1_041_767.0
    p_msg = flex.intraday_card(_tw_quote(), df, 99.0, "https://example.test/p.png")
    assert "台積電" in p_msg.alt_text
    assert "1,042張" in str(p_msg.contents.to_dict())

    k_msg = flex.candlestick_card(_tw_quote(), df, "https://example.test/k.png", timeframe="W")
    assert "週K" in k_msg.alt_text

    # Low-priced asset (< 10) formatting path
    low_df = _ohlcv_df(n=2, base=0.5)
    k_low = flex.candlestick_card(
        StockQuote("JPY/TWD", "JPYTWD=X", "日圓/台幣", False, "TWD", "fx"),
        low_df,
        "https://example.test/fx.png",
        timeframe="M",
    )
    assert "月K" in k_low.alt_text


def test_dividend_and_institutional_cards():
    div_rep = DividendReport(
        quote=_tw_quote(),
        current_price=1000.0,
        years=[AnnualDividend(2025, 16.0), AnnualDividend(2026, 18.0)],
        latest_ex_date=date(2026, 9, 15),
        latest_amount=18.0,
        avg_5y=15.0,
        yield_pct=1.8,
    )
    d_msg = flex.dividend_card(div_rep, "https://example.test/d.png")
    assert "股利政策" in d_msg.alt_text

    inst_rep = InstReport(
        ticker="2330",
        name="台積電",
        days=[InstDay(date(2026, 11, 20), 5000.0, 1000.0, -500.0, 5500.0)],
        foreign_holding_pct=73.5,
        market="TWSE",
        tdcc=TdccSummary(
            date_str="2026/11/27",
            whale_1000_pct=84.09,
            whale_400_pct=86.85,
            shareholders=3381152,
            whale_1000_chg=0.59,
            whale_400_chg=0.85,
            shareholders_chg=-18848,
        ),
    )
    t_msg = flex.institutional_card(inst_rep, "https://example.test/t.png")
    t_json = json.dumps(t_msg.to_dict(), ensure_ascii=False)
    assert "上市三大法人" in t_msg.alt_text
    assert "集保股權（2026/11/27）" in t_json
    assert "84.09%" in t_json
    assert "86.85%" in t_json
    assert "338.1萬" in t_json


def test_fundamental_fx_overview_and_help_cards():
    tw_fund = FundamentalReport(
        quote=_tw_quote(),
        valuation=Valuation(pe=25.0, pb=6.0, yield_pct=1.8),
        revenue=MonthlyRevenue("2026/10", 3000.0, 5.0, 28.0, 31.0),
        margin=MarginInfo(
            margin_balance=10000.0,
            margin_change=500.0,
            short_balance=400.0,
            short_change=-20.0,
            short_ratio_pct=4.0,
            margin_usage_pct=5.25,
            margin_cost=2185.5,
            margin_pnl_pct=5.7,
            maintenance_ratio_pct=176.2,
        ),
        roe_pct=41.86,
        ev_ebitda=14.90,
        market_cap=53.6e12,
    )
    f_tw = flex.fundamental_card(tw_fund)
    tw_json = json.dumps(f_tw.to_dict(), ensure_ascii=False)
    assert "基本面與資券摘要" in f_tw.alt_text
    assert "41.86%" in tw_json
    assert "14.90x" in tw_json
    assert "53.60兆" in tw_json
    assert "融資成本" in tw_json
    assert "2,185.50" in tw_json
    assert "獲利 +5.7%" in tw_json
    assert "176.2%" in tw_json
    assert "5.25%" in tw_json
    assert "FIFO 均價推估" in tw_json

    # MarginInfo without cost (e.g. only usage available) omits FIFO footnote cleanly
    tpex_fund = FundamentalReport(
        quote=StockQuote("6488", "6488.TWO", "環球晶", True, "TWD", "stock"),
        margin=MarginInfo(margin_balance=8566.0, margin_change=131.0, margin_usage_pct=6.48),
    )
    f_tpex = flex.fundamental_card(tpex_fund)
    tpex_json = json.dumps(f_tpex.to_dict(), ensure_ascii=False)
    assert "6.48%" in tpex_json
    assert "上櫃5成" in tpex_json
    assert "FIFO 均價推估" not in tpex_json

    # Financial sector card displays '金融不適用' for EV/EBITDA
    fin_fund = FundamentalReport(
        quote=StockQuote("2881", "2881.TW", "富邦金", True, "TWD", "stock"),
        valuation=Valuation(pe=12.0, pb=1.5, yield_pct=4.2),
        roe_pct=26.06,
        ev_ebitda=None,
        is_financial=True,
        market_cap=1.5e12,
    )
    f_fin = flex.fundamental_card(fin_fund)
    assert "金融不適用" in json.dumps(f_fin.to_dict(), ensure_ascii=False)

    us_fund = FundamentalReport(
        quote=_us_quote(),
        valuation=Valuation(pe=30.0, pb=40.0, yield_pct=0.5),
        roe_pct=142.26,
        ev_ebitda=None,
        market_cap=3e12,
        forward_pe=28.0,
        rev_growth_pct=8.0,
        profit_margin_pct=25.0,
        week52_high=250.0,
        week52_low=170.0,
    )
    f_us = flex.fundamental_card(us_fund)
    assert "Apple" in f_us.alt_text
    assert "142.26%" in f_us.to_json()

    fx_snaps = [
        QuickSnapshot(
            StockQuote("USD/TWD", "TWD=X", "美元/台幣", False, "TWD", "fx"),
            32.5, 32.4, 32.4, 32.6, 32.3, 0.0, "2026/11/20",
        )
    ]
    fx_msg = flex.fx_overview_card(fx_snaps)
    assert "匯率" in fx_msg.alt_text

    h_msg = flex.help_card()
    assert "指令說明" in h_msg.alt_text
    assert h_msg.quick_reply is not None

    from app.stock.tw_directory import TwStock
    dis_msg = flex.disambiguation_card(
        "P",
        "倍利",
        [TwStock("7822", "倍利科", ".TW", "TWSE"), TwStock("7882", "倍利創投", ".TWO", "ESB")],
    )
    dis_json = json.dumps(dis_msg.to_dict(), ensure_ascii=False)
    assert "符合「倍利」" in dis_json
    assert "7822" in dis_json
    assert "倍利創投" in dis_json


def test_ranking_hub_and_ranking_cards():
    from app import main
    from app.stock import rankings

    hub = flex.ranking_hub_card()
    assert "18 張榜單" in hub.alt_text
    assert hub.quick_reply is not None
    hub_dict = hub.contents.to_dict()
    # Every button on the hub must emit a valid MessageAction parsed by main._parse_command
    actions = []

    def _collect(node, out):
        if isinstance(node, dict):
            if "action" in node and isinstance(node["action"], dict):
                out.append(node["action"])
            for v in node.values():
                _collect(v, out)
        elif isinstance(node, list):
            for item in node:
                _collect(item, out)

    _collect(hub_dict, actions)
    assert len(actions) == 18
    for act in actions:
        assert act["type"] == "message"
        parsed = main._parse_command(act["text"])
        assert parsed is not None and parsed[0] == "R"

    # Ranking card with all 4 tones, top-3 + rank-4, TWSE + TPEx, and partial-data warning
    entries = [
        rankings.RankingEntry(1, "5274", "信驊", "TPEX", "4,280", "+4.39%", "up"),
        rankings.RankingEntry(2, "3008", "大立光", "TWSE", "2,500", "-1.96%", "down"),
        rankings.RankingEntry(3, "2330", "台積電", "TWSE", "1,080", "0.00%", "neutral"),
        rankings.RankingEntry(4, "2454", "聯發科", "TWSE", "1,400", "+1.20%", "accent"),
    ]
    report = rankings.RankingReport(
        board=rankings.board_spec("price"),
        entries=entries,
        as_of="盤後 2026/12/31",
        is_complete=False,
    )
    card = flex.ranking_card(report)
    assert "#1 信驊 4,280" in card.alt_text
    card_json = json.dumps(card.to_dict(), ensure_ascii=False)
    assert "部分市場資料延遲" in card_json
    assert "5274 · 櫃" in card_json
    assert "2330 · 市" in card_json

    card_actions = []
    _collect(card.contents.to_dict(), card_actions)
    # 4 stock rows (#code) + 3 footer buttons (paired, 排行總覽, 刷新)
    assert len(card_actions) == 7
    for act in card_actions:
        assert act["type"] == "message"
        assert main._parse_command(act["text"]) is not None

