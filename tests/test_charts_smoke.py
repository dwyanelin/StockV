"""Smoke tests for app.stock.charts: verify each chart type renders a valid PNG."""
from __future__ import annotations

import math
from datetime import date

import pandas as pd
import pytest

from app.stock import charts
from app.stock.data import AnnualDividend, DividendReport, StockQuote
from app.stock.institutional import InstDay, InstReport

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _tw_quote() -> StockQuote:
    return StockQuote("2330", "2330.TW", "台積電", True, "TWD", "stock")


def _us_quote() -> StockQuote:
    return StockQuote("AAPL", "AAPL", "Apple Inc.", False, "USD", "stock")


def test_split_line_at_ref_crossings_and_edge_cases():
    # Empty and single-point inputs
    assert charts.split_line_at_ref([], [], 100.0) == ([], [], [])
    x1, a1, b1 = charts.split_line_at_ref([1.0], [99.0], 100.0)
    assert x1 == [1.0] and math.isnan(a1[0]) and b1 == [99.0]

    # Crossing up then back down: exact midpoint crossings at x=0.5 and x=1.5
    xs, above, below = charts.split_line_at_ref([0.0, 1.0, 2.0], [90.0, 110.0, 90.0], 100.0)
    assert xs == pytest.approx([0.0, 0.5, 1.0, 1.5, 2.0])
    assert math.isnan(above[0]) and above[1:4] == pytest.approx([100.0, 110.0, 100.0]) and math.isnan(above[4])
    assert below[0:2] == pytest.approx([90.0, 100.0]) and math.isnan(below[2]) and below[3:5] == pytest.approx([100.0, 90.0])

    # Exact touch on baseline does not insert duplicate point
    xs2, above2, below2 = charts.split_line_at_ref([0.0, 1.0, 2.0], [95.0, 100.0, 105.0], 100.0)
    assert xs2 == [0.0, 1.0, 2.0]
    assert math.isnan(above2[0]) and above2[1:] == [100.0, 105.0]
    assert below2[:2] == [95.0, 100.0] and math.isnan(below2[2])


def test_intraday_chart_renders_valid_png(tmp_path):
    idx = pd.date_range("2026-11-20 09:00", periods=10, freq="5min", tz="Asia/Taipei")
    closes = [995.0, 992.0, 998.0, 1002.0, 999.0, 1004.0, 1008.0, 1010.0, 1009.0, 1012.0]
    df = pd.DataFrame(
        {
            "Open": closes,
            "High": [c + 2.0 for c in closes],
            "Low": [c - 2.0 for c in closes],
            "Close": closes,
            "Volume": [1000.0] * 10,
        },
        index=idx,
    )
    out_tw = tmp_path / "intraday_tw.png"
    res_tw = charts.intraday_chart(_tw_quote(), df, 1000.0, str(out_tw))
    assert res_tw == str(out_tw)
    assert out_tw.read_bytes().startswith(_PNG_MAGIC)

    out_us = tmp_path / "intraday_us.png"
    res_us = charts.intraday_chart(_us_quote(), df, 1000.0, str(out_us))
    assert res_us == str(out_us)
    assert out_us.read_bytes().startswith(_PNG_MAGIC)


def test_candlestick_chart_renders_valid_png(tmp_path):
    idx = pd.date_range("2026-10-01", periods=25, freq="B")
    closes = [1000.0 + i * 2 for i in range(25)]
    df = pd.DataFrame(
        {
            "Open": [c - 1 for c in closes],
            "High": [c + 3 for c in closes],
            "Low": [c - 3 for c in closes],
            "Close": closes,
            "Volume": [5000.0] * 25,
        },
        index=idx,
    )
    out = tmp_path / "candle.png"
    res = charts.candlestick_chart(_tw_quote(), df, str(out))
    assert res == str(out)
    assert out.read_bytes().startswith(_PNG_MAGIC)


def test_institutional_chart_renders_valid_png(tmp_path):
    report = InstReport(
        ticker="2330",
        name="台積電",
        days=[
            InstDay(date(2026, 11, 18), 3000.0, 500.0, -200.0, 3300.0),
            InstDay(date(2026, 11, 19), -1000.0, 800.0, 100.0, -100.0),
            InstDay(date(2026, 11, 20), 4000.0, 600.0, 300.0, 4900.0),
        ],
        foreign_holding_pct=73.5,
    )
    out = tmp_path / "inst.png"
    res = charts.institutional_chart(report, str(out))
    assert res == str(out)
    assert out.read_bytes().startswith(_PNG_MAGIC)


def test_dividend_chart_renders_valid_png(tmp_path):
    report = DividendReport(
        quote=_tw_quote(),
        current_price=1000.0,
        years=[AnnualDividend(2024, 14.0), AnnualDividend(2025, 16.0), AnnualDividend(2026, 18.0)],
        latest_ex_date=date(2026, 9, 15),
        latest_amount=18.0,
        avg_5y=16.0,
        yield_pct=1.8,
    )
    out = tmp_path / "div.png"
    res = charts.dividend_chart(report, str(out))
    assert res == str(out)
    assert out.read_bytes().startswith(_PNG_MAGIC)
