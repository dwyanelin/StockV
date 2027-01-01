"""Post-market Taiwan full-market ranking engine (TWSE + TPEx merged).

Provides 22 zero-DB, stateless ranking boards across three pillars:
- Price & Volume Movers (9): high price, trade value, volume, top gainers/losers
  (with exact TWSE/TPEx tick-size limit-up/down tiering tied-broken by trade value),
  price-change leaders (gain/loss in NTD), and strong-money/weak-money flow momentum.
- Institutional & TDCC Whale Chips (8): foreign/trust/dealer net buy & sell,
  TDCC >= 1,000-lot whale WoW accumulation & distribution.
- Margin & Fundamentals (5): margin buying, short/margin ratio, dividend yield,
  low P/E, monthly revenue YoY growth.

Universe policy:
- TWSE listed + TPEx OTC merged (tagged '市' / '櫃').
- Strictly 4-digit ordinary stocks (excludes 00xxx ETFs, warrants, preferred shares,
  TDRs, and ESB emerging stocks).
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal

import requests

from app.stock import fundamentals, institutional, tdcc, tw_directory

log = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0 (StockV LINE bot)"}
_TWSE_DAY_URL = "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL"
_TPEX_DAY_URL = "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes"

_QUOTE_CACHE_TTL = 600.0
_PARTIAL_CACHE_TTL = 30.0
_FETCH_BUDGET_SECONDS = 6.0
_LOCK_TIMEOUT_SECONDS = 6.0

_MIN_MOVER_LOTS = 100.0
_MIN_SHORT_LOTS = 50.0
_MIN_REV_YI = 0.5
_NO_LIMIT_PCT_THRESHOLD = 10.005

_TICK_TIERS: tuple[tuple[Decimal, Decimal], ...] = (
    (Decimal("10"), Decimal("0.01")),
    (Decimal("50"), Decimal("0.05")),
    (Decimal("100"), Decimal("0.10")),
    (Decimal("500"), Decimal("0.50")),
    (Decimal("1000"), Decimal("1.00")),
)
_TOP_TICK = Decimal("5.00")

HUB_KEY = "HUB"
_HUB_TRIGGERS = frozenset({"排行", "榜", "榜單", "排行榜", "R榜", "R排行", "榜總覽"})


class RankingNotFoundError(Exception):
    """Raised when an unknown ranking board key is requested."""


class RankingDataUnavailable(Exception):
    """Raised when upstream market ranking data cannot be loaded."""


@dataclass(frozen=True)
class BoardSpec:
    key: str
    title: str
    short_label: str
    category: str       # "movers" | "chip" | "fundamental"
    drill_cmd: str      # "#" | "T" | "F"
    metric_label: str
    paired_key: str
    note: str
    cmd_hint: str       # canonical short command for MessageAction buttons


@dataclass(frozen=True)
class DailyQuote:
    code: str
    name: str
    market: str         # "TWSE" | "TPEX"
    close: float
    change: float | None
    change_pct: float | None
    vol_lots: float
    value_yi: float
    date_str: str
    is_limit_up: bool = False
    is_limit_down: bool = False


@dataclass(frozen=True)
class RankingEntry:
    rank: int
    code: str
    name: str
    market: str         # "TWSE" | "TPEX"
    primary_text: str
    secondary_text: str
    tone: str           # "up" | "down" | "neutral" | "accent"


@dataclass(frozen=True)
class RankingReport:
    board: BoardSpec
    entries: list[RankingEntry]
    as_of: str
    is_complete: bool = True


@dataclass
class _QuoteCache:
    quotes: list[DailyQuote]
    as_of: str
    loaded_at: float
    ttl: float
    is_complete: bool


BOARDS: tuple[BoardSpec, ...] = (
    # --- Price & Volume Movers (9) ---
    BoardSpec(
        key="price",
        title="台股高價股排行",
        short_label="高價股",
        category="movers",
        drill_cmd="#",
        metric_label="收盤價",
        paired_key="gain_amt",
        note="上市櫃普通股 · 排除 ETF / 興櫃",
        cmd_hint="R高價",
    ),
    BoardSpec(
        key="value",
        title="台股成交值排行",
        short_label="成交值",
        category="movers",
        drill_cmd="#",
        metric_label="成交值",
        paired_key="volume",
        note="上市櫃普通股 · 市場資金重心",
        cmd_hint="R成交值",
    ),
    BoardSpec(
        key="volume",
        title="台股成交量排行",
        short_label="成交量",
        category="movers",
        drill_cmd="#",
        metric_label="成交量",
        paired_key="value",
        note="上市櫃普通股 · 排除 ETF / 興櫃",
        cmd_hint="R成交量",
    ),
    BoardSpec(
        key="gainers",
        title="台股漲幅排行",
        short_label="漲幅",
        category="movers",
        drill_cmd="#",
        metric_label="漲幅",
        paired_key="losers",
        note="上市櫃普通股 · 漲停並列依成交值 · 量 ≥ 100 張",
        cmd_hint="R漲幅",
    ),
    BoardSpec(
        key="losers",
        title="台股跌幅排行",
        short_label="跌幅",
        category="movers",
        drill_cmd="#",
        metric_label="跌幅",
        paired_key="gainers",
        note="上市櫃普通股 · 跌停並列依成交值 · 量 ≥ 100 張",
        cmd_hint="R跌幅",
    ),
    BoardSpec(
        key="gain_amt",
        title="台股漲價排行",
        short_label="漲價",
        category="movers",
        drill_cmd="#",
        metric_label="上漲元數",
        paired_key="loss_amt",
        note="上市櫃普通股 · 單日上漲金額",
        cmd_hint="R漲價",
    ),
    BoardSpec(
        key="loss_amt",
        title="台股跌價排行",
        short_label="跌價",
        category="movers",
        drill_cmd="#",
        metric_label="下跌元數",
        paired_key="gain_amt",
        note="上市櫃普通股 · 單日下跌金額",
        cmd_hint="R跌價",
    ),
    BoardSpec(
        key="strong_money",
        title="強勢吸金排行",
        short_label="強勢吸金",
        category="movers",
        drill_cmd="#",
        metric_label="漲幅 / 成交值",
        paired_key="weak_money",
        note="上市櫃普通股 · 漲幅 % × 成交值排序",
        cmd_hint="R強勢",
    ),
    BoardSpec(
        key="weak_money",
        title="弱勢殺盤排行",
        short_label="弱勢殺盤",
        category="movers",
        drill_cmd="#",
        metric_label="跌幅 / 成交值",
        paired_key="strong_money",
        note="上市櫃普通股 · 跌幅 % × 成交值排序",
        cmd_hint="R弱勢",
    ),
    # --- Institutional & TDCC Whale Chips (8) ---
    BoardSpec(
        key="foreign_buy",
        title="外資買超排行",
        short_label="外資買",
        category="chip",
        drill_cmd="T",
        metric_label="買超張數",
        paired_key="foreign_sell",
        note="上市櫃普通股 · 單日買超張數",
        cmd_hint="R外資買",
    ),
    BoardSpec(
        key="foreign_sell",
        title="外資賣超排行",
        short_label="外資賣",
        category="chip",
        drill_cmd="T",
        metric_label="賣超張數",
        paired_key="foreign_buy",
        note="上市櫃普通股 · 單日賣超張數",
        cmd_hint="R外資賣",
    ),
    BoardSpec(
        key="trust_buy",
        title="投信買超排行",
        short_label="投信買",
        category="chip",
        drill_cmd="T",
        metric_label="買超張數",
        paired_key="trust_sell",
        note="上市櫃普通股 · 單日買超張數",
        cmd_hint="R投信買",
    ),
    BoardSpec(
        key="trust_sell",
        title="投信賣超排行",
        short_label="投信賣",
        category="chip",
        drill_cmd="T",
        metric_label="賣超張數",
        paired_key="trust_buy",
        note="上市櫃普通股 · 單日賣超張數",
        cmd_hint="R投信賣",
    ),
    BoardSpec(
        key="dealer_buy",
        title="自營商買超排行",
        short_label="自營買",
        category="chip",
        drill_cmd="T",
        metric_label="買超張數",
        paired_key="dealer_sell",
        note="上市櫃普通股 · 單日買超張數",
        cmd_hint="R自營買",
    ),
    BoardSpec(
        key="dealer_sell",
        title="自營商賣超排行",
        short_label="自營賣",
        category="chip",
        drill_cmd="T",
        metric_label="賣超張數",
        paired_key="dealer_buy",
        note="上市櫃普通股 · 單日賣超張數",
        cmd_hint="R自營賣",
    ),
    BoardSpec(
        key="whale_up",
        title="集保大戶週增排行",
        short_label="大戶週增",
        category="chip",
        drill_cmd="T",
        metric_label="千張週增",
        paired_key="whale_down",
        note="TDCC ≥ 1,000 張持股比率週變動",
        cmd_hint="R大戶增",
    ),
    BoardSpec(
        key="whale_down",
        title="集保大戶週減排行",
        short_label="大戶週減",
        category="chip",
        drill_cmd="T",
        metric_label="千張週減",
        paired_key="whale_up",
        note="TDCC ≥ 1,000 張持股比率週變動",
        cmd_hint="R大戶減",
    ),
    # --- Margin & Fundamentals (5) ---
    BoardSpec(
        key="margin_buy",
        title="融資增額排行",
        short_label="融資增",
        category="fundamental",
        drill_cmd="F",
        metric_label="融資日增",
        paired_key="short_ratio",
        note="上市櫃普通股 · 單日融資餘額增加",
        cmd_hint="R融資增",
    ),
    BoardSpec(
        key="short_ratio",
        title="高券資比排行",
        short_label="券資比",
        category="fundamental",
        drill_cmd="F",
        metric_label="券資比",
        paired_key="margin_buy",
        note="上市櫃普通股 · 融券餘額 ≥ 50 張",
        cmd_hint="R券資比",
    ),
    BoardSpec(
        key="yield",
        title="高殖利率排行",
        short_label="高殖利率",
        category="fundamental",
        drill_cmd="F",
        metric_label="殖利率",
        paired_key="low_pe",
        note="上市櫃普通股 · 官方盤後殖利率",
        cmd_hint="R殖利率",
    ),
    BoardSpec(
        key="low_pe",
        title="低本益比排行",
        short_label="低本益比",
        category="fundamental",
        drill_cmd="F",
        metric_label="本益比",
        paired_key="yield",
        note="上市櫃普通股 · 排除負盈餘 (PE > 0)",
        cmd_hint="R本益比",
    ),
    BoardSpec(
        key="rev_yoy",
        title="月營收年增排行",
        short_label="營收年增",
        category="fundamental",
        drill_cmd="F",
        metric_label="營收 YoY",
        paired_key="yield",
        note="上市櫃普通股 · 單月營收 ≥ 0.5 億元",
        cmd_hint="R營收",
    ),
)

BOARD_BY_KEY: dict[str, BoardSpec] = {b.key: b for b in BOARDS}

_CATEGORY_META: tuple[tuple[str, str], ...] = (
    ("movers", "價量動能（點股查 # 報價）"),
    ("chip", "籌碼與集保（點股查 T 籌碼）"),
    ("fundamental", "資券與基本面（點股查 F 估值）"),
)

# Short Chinese stems accepted after `R` / `榜` prefix (strict allowlist; never matches US tickers)
_STEM_ALIASES: dict[str, str] = {
    "高價": "price",
    "高價股": "price",
    "千金": "price",
    "千金股": "price",
    "股價": "price",
    "漲幅": "gainers",
    "漲停": "gainers",
    "跌幅": "losers",
    "跌停": "losers",
    "漲價": "gain_amt",
    "漲點": "gain_amt",
    "上漲金額": "gain_amt",
    "跌價": "loss_amt",
    "跌點": "loss_amt",
    "下跌金額": "loss_amt",
    "強勢": "strong_money",
    "強勢股": "strong_money",
    "強勢吸金": "strong_money",
    "吸金": "strong_money",
    "弱勢": "weak_money",
    "弱勢股": "weak_money",
    "弱勢殺盤": "weak_money",
    "殺盤": "weak_money",
    "成交值": "value",
    "成交金額": "value",
    "金額": "value",
    "成交量": "volume",
    "熱門": "volume",
    "熱門股": "volume",
    "爆量": "volume",
    "外資": "foreign_buy",
    "外資買": "foreign_buy",
    "外資買超": "foreign_buy",
    "外資賣": "foreign_sell",
    "外資賣超": "foreign_sell",
    "投信": "trust_buy",
    "投信買": "trust_buy",
    "投信買超": "trust_buy",
    "投信賣": "trust_sell",
    "投信賣超": "trust_sell",
    "自營": "dealer_buy",
    "自營商": "dealer_buy",
    "自營買": "dealer_buy",
    "自營商買": "dealer_buy",
    "自營買超": "dealer_buy",
    "自營商買超": "dealer_buy",
    "自營賣": "dealer_sell",
    "自營商賣": "dealer_sell",
    "自營賣超": "dealer_sell",
    "自營商賣超": "dealer_sell",
    "大戶": "whale_up",
    "大戶增": "whale_up",
    "大戶週增": "whale_up",
    "集保": "whale_up",
    "集保大戶": "whale_up",
    "集保大戶週增": "whale_up",
    "大戶減": "whale_down",
    "大戶週減": "whale_down",
    "集保大戶週減": "whale_down",
    "融資": "margin_buy",
    "融資增": "margin_buy",
    "融資增額": "margin_buy",
    "融資買超": "margin_buy",
    "券資比": "short_ratio",
    "高券資比": "short_ratio",
    "軋空": "short_ratio",
    "殖利率": "yield",
    "高殖利率": "yield",
    "本益比": "low_pe",
    "低本益比": "low_pe",
    "營收": "rev_yoy",
    "月營收": "rev_yoy",
    "營收成長": "rev_yoy",
    "營收年增": "rev_yoy",
    "月營收成長": "rev_yoy",
    "月營收年增": "rev_yoy",
}

# Exact standalone Chinese phrases accepted without prefix (zero false positives in group chat)
_EXACT_PHRASES: dict[str, str] = {
    "高價股": "price",
    "千金股": "price",
    "高價排行": "price",
    "股價排行": "price",
    "漲幅排行": "gainers",
    "漲幅榜": "gainers",
    "漲停排行": "gainers",
    "跌幅排行": "losers",
    "跌幅榜": "losers",
    "跌停排行": "losers",
    "漲價排行": "gain_amt",
    "漲點排行": "gain_amt",
    "跌價排行": "loss_amt",
    "跌點排行": "loss_amt",
    "強勢吸金": "strong_money",
    "強勢吸金排行": "strong_money",
    "強勢股排行": "strong_money",
    "弱勢殺盤": "weak_money",
    "弱勢殺盤排行": "weak_money",
    "弱勢股排行": "weak_money",
    "成交值排行": "value",
    "成交金額排行": "value",
    "成交量排行": "volume",
    "熱門股排行": "volume",
    "外資買超": "foreign_buy",
    "外資買超排行": "foreign_buy",
    "外資賣超": "foreign_sell",
    "外資賣超排行": "foreign_sell",
    "投信買超": "trust_buy",
    "投信買超排行": "trust_buy",
    "投信賣超": "trust_sell",
    "投信賣超排行": "trust_sell",
    "自營買超": "dealer_buy",
    "自營商買超": "dealer_buy",
    "自營商買超排行": "dealer_buy",
    "自營賣超": "dealer_sell",
    "自營商賣超": "dealer_sell",
    "自營商賣超排行": "dealer_sell",
    "大戶週增": "whale_up",
    "集保大戶週增": "whale_up",
    "集保大戶排行": "whale_up",
    "大戶週減": "whale_down",
    "集保大戶週減": "whale_down",
    "融資增排行": "margin_buy",
    "融資增額排行": "margin_buy",
    "券資比排行": "short_ratio",
    "高券資比": "short_ratio",
    "高殖利率": "yield",
    "殖利率排行": "yield",
    "低本益比": "low_pe",
    "本益比排行": "low_pe",
    "月營收成長": "rev_yoy",
    "月營收年增": "rev_yoy",
    "營收成長排行": "rev_yoy",
    "營收年增排行": "rev_yoy",
}

_quote_lock = threading.Lock()
_quote_cache: _QuoteCache | None = None
_completeness_lock = threading.Lock()
_last_completeness: dict[str, bool] = {}


def is_ordinary_stock(code: str) -> bool:
    """Return True strictly for 4-digit Taiwan ordinary stocks (excludes ETFs/warrants/TDR)."""
    c = code.strip().upper()
    return len(c) == 4 and c.isdigit() and not c.startswith("0")


def resolve_command(text: str) -> str | None:
    """Resolve user text into HUB_KEY or a canonical board key, or None if not a ranking command."""
    s = "".join(text.strip().split())
    if not s:
        return None
    upper = s.upper()
    if upper in _HUB_TRIGGERS:
        return HUB_KEY
    if s in _EXACT_PHRASES:
        return _EXACT_PHRASES[s]
    if upper.startswith("R") and len(s) > 1:
        stem = s[1:]
        if stem in _STEM_ALIASES:
            return _STEM_ALIASES[stem]
    if s.startswith("榜") and len(s) > 1:
        stem = s[1:]
        if stem in _STEM_ALIASES:
            return _STEM_ALIASES[stem]
    return None


def resolve_board_key(raw: str) -> str | None:
    """Resolve either a canonical key (for postbacks) or a user command string."""
    s = raw.strip()
    if not s:
        return None
    if s.upper() == HUB_KEY:
        return HUB_KEY
    low = s.lower()
    if low in BOARD_BY_KEY:
        return low
    return resolve_command(s)


def board_spec(key: str) -> BoardSpec:
    spec = BOARD_BY_KEY.get(key)
    if spec is None:
        raise RankingNotFoundError(key)
    return spec


def boards_by_category() -> list[tuple[str, str, list[BoardSpec]]]:
    """Return ranking boards grouped into the three hub pillars."""
    return [
        (cat, title, [b for b in BOARDS if b.category == cat])
        for cat, title in _CATEGORY_META
    ]


def _fnum(val) -> float | None:
    if val is None:
        return None
    txt = str(val).replace(",", "").strip()
    if not txt or txt in ("-", "--", "---", "----", "N/A", "NaN"):
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def _fmt_roc_date(raw: str) -> str:
    s = str(raw or "").strip()
    digits = s.replace("/", "").replace("-", "")
    if len(digits) == 7 and digits.isdigit():
        return f"{int(digits[:3]) + 1911}/{digits[3:5]}/{digits[5:7]}"
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}/{digits[4:6]}/{digits[6:8]}"
    return s


def _tick_size(price: Decimal) -> Decimal:
    """Official TWSE/TPEx ordinary-stock minimum price tick for a given price level."""
    for upper, tick in _TICK_TIERS:
        if price < upper:
            return tick
    return _TOP_TICK


def tw_limit_up(prev_close: float) -> float:
    """Exact TWSE/TPEx ordinary-stock limit-up price: floor_to_tick(prev_close * 1.10)."""
    raw = Decimal(str(round(prev_close, 4))) * Decimal("1.10")
    tick = _tick_size(raw)
    return float((raw / tick).to_integral_value(rounding=ROUND_FLOOR) * tick)


def tw_limit_down(prev_close: float) -> float:
    """Exact TWSE/TPEx ordinary-stock limit-down price: ceil_to_tick(prev_close * 0.90)."""
    raw = Decimal(str(round(prev_close, 4))) * Decimal("0.90")
    tick = _tick_size(raw)
    return float((raw / tick).to_integral_value(rounding=ROUND_CEILING) * tick)


def _limit_status(close: float, change: float | None, change_pct: float | None) -> tuple[bool, bool]:
    """Return (is_limit_up, is_limit_down) for normal ±10% TWSE/TPEx ordinary stocks."""
    if change is None or change_pct is None:
        return False, False
    prev = close - change
    if prev <= 0:
        return False, False
    if change > 0 and change_pct <= _NO_LIMIT_PCT_THRESHOLD:
        return abs(close - tw_limit_up(prev)) < 1e-4, False
    if change < 0 and change_pct >= -_NO_LIMIT_PCT_THRESHOLD:
        return False, abs(close - tw_limit_down(prev)) < 1e-4
    return False, False


def _fmt_price(val: float) -> str:
    if val >= 1000 and val == int(val):
        return f"{val:,.0f}"
    return f"{val:,.2f}"


def _fmt_signed_delta(val: float) -> str:
    if val == int(val):
        return f"{val:+,.0f}"
    return f"{val:+,.2f}".rstrip("0")


def _fmt_lots(lots: float, signed: bool = False) -> str:
    if abs(lots) >= 10_000:
        val = lots / 10_000.0
        return f"{val:+.2f}萬張" if signed else f"{val:.2f}萬張"
    return f"{lots:+,.0f}張" if signed else f"{lots:,.0f}張"


def _fmt_yi(yi: float) -> str:
    return f"{yi:,.1f}億" if yi >= 100 else f"{yi:,.2f}億"


def _fmt_signed_pct(pct: float | None) -> str:
    if pct is None:
        return "--"
    if abs(pct) < 0.005:
        return "0.00%"
    return f"{pct:+.2f}%"


def _tone_from_change(val: float | None) -> str:
    if val is None or abs(val) < 0.005:
        return "neutral"
    return "up" if val > 0 else "down"


def _parse_daily_quotes(
    twse_rows: list[dict],
    tpex_rows: list[dict],
) -> tuple[list[DailyQuote], str]:
    """Pure parser merging TWSE STOCK_DAY_ALL and TPEx mainboard quotes into ordinary stocks."""
    quotes: list[DailyQuote] = []
    seen: set[str] = set()
    latest_date = ""

    def _add(
        code: str,
        name: str,
        market: str,
        close: float | None,
        change: float | None,
        shares: float | None,
        amount: float | None,
        raw_date: str,
    ) -> None:
        nonlocal latest_date
        if not is_ordinary_stock(code) or code in seen or close is None or close <= 0:
            return
        seen.add(code)
        d_str = _fmt_roc_date(raw_date)
        if d_str > latest_date:
            latest_date = d_str
        pct: float | None = None
        if change is not None:
            prev = close - change
            if prev > 0:
                pct = change / prev * 100.0
        limit_up, limit_down = _limit_status(close, change, pct)
        vol_lots = (shares / 1000.0) if (shares is not None and shares > 0) else 0.0
        val_yi = (amount / 1e8) if (amount is not None and amount > 0) else 0.0
        quotes.append(
            DailyQuote(
                code=code,
                name=name or code,
                market=market,
                close=close,
                change=change,
                change_pct=pct,
                vol_lots=vol_lots,
                value_yi=val_yi,
                date_str=d_str,
                is_limit_up=limit_up,
                is_limit_down=limit_down,
            )
        )

    for row in twse_rows:
        if not isinstance(row, dict):
            continue
        _add(
            code=str(row.get("Code", "")).strip().upper(),
            name=str(row.get("Name", "")).strip(),
            market="TWSE",
            close=_fnum(row.get("ClosingPrice")),
            change=_fnum(row.get("Change")),
            shares=_fnum(row.get("TradeVolume")),
            amount=_fnum(row.get("TradeValue")),
            raw_date=str(row.get("Date", "")),
        )

    for row in tpex_rows:
        if not isinstance(row, dict):
            continue
        _add(
            code=str(row.get("SecuritiesCompanyCode", "")).strip().upper(),
            name=str(row.get("CompanyName", "")).strip(),
            market="TPEX",
            close=_fnum(row.get("Close")),
            change=_fnum(row.get("Change")),
            shares=_fnum(row.get("TradingShares")),
            amount=_fnum(row.get("TransactionAmount")),
            raw_date=str(row.get("Date", "")),
        )

    return quotes, latest_date


def _fetch_json_list(url: str) -> list[dict]:
    try:
        r = requests.get(url, headers=_HEADERS, timeout=(3, 5))
        r.raise_for_status()
        j = r.json()
        return j if isinstance(j, list) else []
    except Exception:
        log.warning("Ranking quote fetch failed: %s", url, exc_info=True)
        return []


def _load_daily_quotes(budget: float | None = None) -> tuple[list[DailyQuote], str, bool]:
    global _quote_cache
    now = time.monotonic()
    if _quote_cache is not None and (now - _quote_cache.loaded_at) < _quote_cache.ttl:
        return _quote_cache.quotes, _quote_cache.as_of, _quote_cache.is_complete

    if not _quote_lock.acquire(timeout=_LOCK_TIMEOUT_SECONDS):
        raise RankingDataUnavailable("daily_quotes_busy")
    try:
        now = time.monotonic()
        if _quote_cache is not None and (now - _quote_cache.loaded_at) < _quote_cache.ttl:
            return _quote_cache.quotes, _quote_cache.as_of, _quote_cache.is_complete

        limit = _FETCH_BUDGET_SECONDS if budget is None else budget
        pool = ThreadPoolExecutor(max_workers=2)
        f_twse = pool.submit(_fetch_json_list, _TWSE_DAY_URL)
        f_tpex = pool.submit(_fetch_json_list, _TPEX_DAY_URL)
        done, not_done = wait({f_twse, f_tpex}, timeout=limit)
        twse_rows = f_twse.result() if f_twse in done else []
        tpex_rows = f_tpex.result() if f_tpex in done else []
        pool.shutdown(wait=False, cancel_futures=True)

        is_complete = (not not_done) and bool(twse_rows) and bool(tpex_rows)
        quotes, latest_date = _parse_daily_quotes(twse_rows, tpex_rows)
        if quotes:
            ttl = _QUOTE_CACHE_TTL if is_complete else _PARTIAL_CACHE_TTL
            _quote_cache = _QuoteCache(quotes, latest_date, time.monotonic(), ttl, is_complete)
            return quotes, latest_date, is_complete
        if _quote_cache is not None:
            return _quote_cache.quotes, _quote_cache.as_of, False
        return [], "", False
    finally:
        _quote_lock.release()


def _gainer_sort_key(q: DailyQuote) -> tuple[int, float, float, float]:
    """Tier 0: no-limit IPO (>10%); Tier 1: exact limit-up (by value_yi); Tier 2: regular gainers."""
    pct = q.change_pct or 0.0
    if pct > _NO_LIMIT_PCT_THRESHOLD:
        return (0, -pct, -q.value_yi, -(q.change or 0.0))
    if q.is_limit_up:
        return (1, 0.0, -q.value_yi, -(q.change or 0.0))
    return (2, -round(pct, 2), -q.value_yi, -(q.change or 0.0))


def _loser_sort_key(q: DailyQuote) -> tuple[int, float, float, float]:
    """Tier 0: no-limit IPO (<-10%); Tier 1: exact limit-down (by value_yi); Tier 2: regular losers."""
    pct = q.change_pct or 0.0
    if pct < -_NO_LIMIT_PCT_THRESHOLD:
        return (0, pct, -q.value_yi, -abs(q.change or 0.0))
    if q.is_limit_down:
        return (1, 0.0, -q.value_yi, -abs(q.change or 0.0))
    return (2, round(pct, 2), -q.value_yi, -abs(q.change or 0.0))


def _pct_or_limit_label(q: DailyQuote) -> str:
    if q.is_limit_up:
        return "漲停"
    if q.is_limit_down:
        return "跌停"
    return _fmt_signed_pct(q.change_pct)


def _rank_movers(
    board: BoardSpec,
    quotes: list[DailyQuote],
    latest_date: str,
    is_complete: bool,
    top_n: int,
) -> RankingReport:
    key = board.key
    if key == "price":
        ranked = sorted(quotes, key=lambda q: (-q.close, -q.value_yi))[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_fmt_price(q.close),
                secondary_text=_pct_or_limit_label(q),
                tone=_tone_from_change(q.change_pct),
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "gainers":
        cands = [
            q for q in quotes
            if q.vol_lots >= _MIN_MOVER_LOTS and q.change_pct is not None and q.change_pct > 0
        ]
        ranked = sorted(cands, key=_gainer_sort_key)[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_pct_or_limit_label(q),
                secondary_text=f"{_fmt_price(q.close)} · {_fmt_yi(q.value_yi)}",
                tone="up",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "losers":
        cands = [
            q for q in quotes
            if q.vol_lots >= _MIN_MOVER_LOTS and q.change_pct is not None and q.change_pct < 0
        ]
        ranked = sorted(cands, key=_loser_sort_key)[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_pct_or_limit_label(q),
                secondary_text=f"{_fmt_price(q.close)} · {_fmt_yi(q.value_yi)}",
                tone="down",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "gain_amt":
        cands = [q for q in quotes if q.vol_lots > 0 and q.change is not None and q.change > 0]
        ranked = sorted(cands, key=lambda q: (-(q.change or 0.0), -q.value_yi))[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_fmt_signed_delta(q.change or 0.0),
                secondary_text=f"{_fmt_price(q.close)} ({_pct_or_limit_label(q)})",
                tone="up",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "loss_amt":
        cands = [q for q in quotes if q.vol_lots > 0 and q.change is not None and q.change < 0]
        ranked = sorted(cands, key=lambda q: ((q.change or 0.0), -q.value_yi))[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_fmt_signed_delta(q.change or 0.0),
                secondary_text=f"{_fmt_price(q.close)} ({_pct_or_limit_label(q)})",
                tone="down",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "strong_money":
        cands = [
            q for q in quotes
            if q.value_yi > 0 and q.change_pct is not None and q.change_pct > 0
        ]
        ranked = sorted(
            cands,
            key=lambda q: (
                -((10.0 if q.is_limit_up else (q.change_pct or 0.0)) * q.value_yi),
                -q.value_yi,
            ),
        )[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_pct_or_limit_label(q),
                secondary_text=f"{_fmt_yi(q.value_yi)} · {_fmt_price(q.close)}",
                tone="up",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "weak_money":
        cands = [
            q for q in quotes
            if q.value_yi > 0 and q.change_pct is not None and q.change_pct < 0
        ]
        ranked = sorted(
            cands,
            key=lambda q: (
                ((-10.0 if q.is_limit_down else (q.change_pct or 0.0)) * q.value_yi),
                -q.value_yi,
            ),
        )[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_pct_or_limit_label(q),
                secondary_text=f"{_fmt_yi(q.value_yi)} · {_fmt_price(q.close)}",
                tone="down",
            )
            for i, q in enumerate(ranked, 1)
        ]
    elif key == "value":
        cands = [q for q in quotes if q.value_yi > 0]
        ranked = sorted(cands, key=lambda q: (-q.value_yi, -q.vol_lots))[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_fmt_yi(q.value_yi),
                secondary_text=f"{_fmt_price(q.close)} ({_pct_or_limit_label(q)})",
                tone=_tone_from_change(q.change_pct),
            )
            for i, q in enumerate(ranked, 1)
        ]
    else:  # volume
        cands = [q for q in quotes if q.vol_lots > 0]
        ranked = sorted(cands, key=lambda q: (-q.vol_lots, -q.value_yi))[:top_n]
        entries = [
            RankingEntry(
                rank=i,
                code=q.code,
                name=q.name,
                market=q.market,
                primary_text=_fmt_lots(q.vol_lots),
                secondary_text=f"{_fmt_price(q.close)} ({_pct_or_limit_label(q)})",
                tone=_tone_from_change(q.change_pct),
            )
            for i, q in enumerate(ranked, 1)
        ]

    as_of = f"盤後 {latest_date}" if latest_date else "盤後日結"
    return RankingReport(board=board, entries=entries, as_of=as_of, is_complete=is_complete)


_INST_COL_SPEC: dict[str, tuple[int, bool]] = {
    "foreign_buy": (1, True),
    "foreign_sell": (1, False),
    "trust_buy": (2, True),
    "trust_sell": (2, False),
    "dealer_buy": (3, True),
    "dealer_sell": (3, False),
}


def _rank_institutional(
    board: BoardSpec,
    twse_day: date | None,
    twse_tbl: dict[str, tuple],
    tpex_day: date | None,
    tpex_tbl: dict[str, tuple],
    top_n: int,
) -> RankingReport:
    col_idx, is_buy = _INST_COL_SPEC[board.key]
    rows: list[tuple[str, str, str, float, float]] = []
    seen: set[str] = set()
    for market, tbl in (("TWSE", twse_tbl), ("TPEX", tpex_tbl)):
        for code, vals in tbl.items():
            if not is_ordinary_stock(code) or code in seen:
                continue
            seen.add(code)
            lots = float(vals[col_idx]) / 1000.0
            total_lots = float(vals[4]) / 1000.0
            if (is_buy and lots > 0) or (not is_buy and lots < 0):
                rows.append((code, str(vals[0] or code), market, lots, total_lots))

    rows.sort(key=lambda r: -r[3] if is_buy else r[3])
    tone = "up" if is_buy else "down"
    entries = [
        RankingEntry(
            rank=i,
            code=code,
            name=name,
            market=market,
            primary_text=_fmt_lots(lots, signed=True),
            secondary_text=f"三大 {_fmt_lots(total_lots, signed=True)}",
            tone=tone,
        )
        for i, (code, name, market, lots, total_lots) in enumerate(rows[:top_n], 1)
    ]

    days = [d for d in (twse_day, tpex_day) if d is not None]
    as_of = f"盤後 {max(days):%Y/%m/%d}" if days else "盤後法人"
    is_complete = bool(twse_tbl) and bool(tpex_tbl)
    return RankingReport(board=board, entries=entries, as_of=as_of, is_complete=is_complete)


def _rank_whale(
    board: BoardSpec,
    summaries: dict[str, tdcc.TdccSummary],
    lookup_fn,
    top_n: int,
) -> RankingReport:
    is_up = board.key == "whale_up"
    rows: list[tuple[str, str, str, tdcc.TdccSummary]] = []
    latest_date = ""

    for code, summary in summaries.items():
        if not is_ordinary_stock(code) or summary.whale_1000_chg is None:
            continue
        if (is_up and summary.whale_1000_chg <= 0) or (not is_up and summary.whale_1000_chg >= 0):
            continue
        stock = lookup_fn(code)
        if stock is None or stock.market not in ("TWSE", "TPEX"):
            continue
        if summary.date_str > latest_date:
            latest_date = summary.date_str
        rows.append((code, stock.name, stock.market, summary))

    rows.sort(
        key=lambda r: (
            -(r[3].whale_1000_chg or 0.0) if is_up else (r[3].whale_1000_chg or 0.0),
            -r[3].whale_1000_pct,
        )
    )
    tone = "up" if is_up else "down"
    entries = [
        RankingEntry(
            rank=i,
            code=code,
            name=name,
            market=market,
            primary_text=_fmt_signed_pct(s.whale_1000_chg),
            secondary_text=f"千張 {s.whale_1000_pct:.1f}%",
            tone=tone,
        )
        for i, (code, name, market, s) in enumerate(rows[:top_n], 1)
    ]
    as_of = f"週更 {latest_date}" if latest_date else "集保週更"
    return RankingReport(board=board, entries=entries, as_of=as_of, is_complete=bool(entries))


def _resolve_name(code: str, lookup_fn) -> str:
    stock = lookup_fn(code)
    return stock.name if stock is not None else code


def _rank_fundamentals(
    board: BoardSpec,
    twse_tables: tuple[dict, dict, dict, bool],
    tpex_tables: tuple[dict, dict, dict, bool],
    lookup_fn,
    top_n: int,
) -> RankingReport:
    twse_val, twse_rev, twse_mgn, twse_ok = twse_tables
    tpex_val, tpex_rev, tpex_mgn, tpex_ok = tpex_tables
    is_complete = twse_ok and tpex_ok
    key = board.key

    if key == "margin_buy":
        cands: list[tuple[str, str, fundamentals.MarginInfo]] = []
        for market, tbl in (("TWSE", twse_mgn), ("TPEX", tpex_mgn)):
            for code, m in tbl.items():
                if is_ordinary_stock(code) and m.margin_change is not None and m.margin_change > 0:
                    cands.append((code, market, m))
        cands.sort(key=lambda x: -(x[2].margin_change or 0.0))
        entries = [
            RankingEntry(
                rank=i,
                code=code,
                name=_resolve_name(code, lookup_fn),
                market=market,
                primary_text=_fmt_lots(m.margin_change or 0.0, signed=True),
                secondary_text=f"餘額 {_fmt_lots(m.margin_balance or 0.0)}",
                tone="up",
            )
            for i, (code, market, m) in enumerate(cands[:top_n], 1)
        ]
        return RankingReport(board=board, entries=entries, as_of="盤後資券", is_complete=is_complete)

    if key == "short_ratio":
        cands_sr: list[tuple[str, str, fundamentals.MarginInfo]] = []
        for market, tbl in (("TWSE", twse_mgn), ("TPEX", tpex_mgn)):
            for code, m in tbl.items():
                if (
                    is_ordinary_stock(code)
                    and m.short_balance is not None
                    and m.short_balance >= _MIN_SHORT_LOTS
                    and m.short_ratio_pct is not None
                    and m.short_ratio_pct > 0
                ):
                    cands_sr.append((code, market, m))
        cands_sr.sort(key=lambda x: -(x[2].short_ratio_pct or 0.0))
        entries = [
            RankingEntry(
                rank=i,
                code=code,
                name=_resolve_name(code, lookup_fn),
                market=market,
                primary_text=f"{m.short_ratio_pct:.1f}%",
                secondary_text=f"融券 {_fmt_lots(m.short_balance or 0.0)}",
                tone="accent",
            )
            for i, (code, market, m) in enumerate(cands_sr[:top_n], 1)
        ]
        return RankingReport(board=board, entries=entries, as_of="盤後資券", is_complete=is_complete)

    if key == "yield":
        cands_y: list[tuple[str, str, fundamentals.Valuation]] = []
        for market, tbl in (("TWSE", twse_val), ("TPEX", tpex_val)):
            for code, v in tbl.items():
                if is_ordinary_stock(code) and v.yield_pct is not None and v.yield_pct > 0:
                    cands_y.append((code, market, v))
        cands_y.sort(key=lambda x: -(x[2].yield_pct or 0.0))
        entries = [
            RankingEntry(
                rank=i,
                code=code,
                name=_resolve_name(code, lookup_fn),
                market=market,
                primary_text=f"{v.yield_pct:.2f}%",
                secondary_text=f"PE {v.pe:.1f}" if (v.pe is not None and v.pe > 0) else "PE --",
                tone="up",
            )
            for i, (code, market, v) in enumerate(cands_y[:top_n], 1)
        ]
        return RankingReport(board=board, entries=entries, as_of="盤後估值", is_complete=is_complete)

    if key == "low_pe":
        cands_pe: list[tuple[str, str, fundamentals.Valuation]] = []
        for market, tbl in (("TWSE", twse_val), ("TPEX", tpex_val)):
            for code, v in tbl.items():
                if is_ordinary_stock(code) and v.pe is not None and v.pe > 0:
                    cands_pe.append((code, market, v))
        cands_pe.sort(key=lambda x: (x[2].pe or 0.0))
        entries = [
            RankingEntry(
                rank=i,
                code=code,
                name=_resolve_name(code, lookup_fn),
                market=market,
                primary_text=f"{v.pe:.1f}倍",
                secondary_text=f"殖 {v.yield_pct:.1f}%" if v.yield_pct is not None else "PB --",
                tone="accent",
            )
            for i, (code, market, v) in enumerate(cands_pe[:top_n], 1)
        ]
        return RankingReport(board=board, entries=entries, as_of="盤後估值", is_complete=is_complete)

    # rev_yoy
    cands_r: list[tuple[str, str, fundamentals.MonthlyRevenue]] = []
    latest_period = ""
    for market, tbl in (("TWSE", twse_rev), ("TPEX", tpex_rev)):
        for code, rev in tbl.items():
            if (
                is_ordinary_stock(code)
                and rev.revenue_yi is not None
                and rev.revenue_yi >= _MIN_REV_YI
                and rev.yoy_pct is not None
                and rev.yoy_pct > 0
            ):
                if rev.period > latest_period:
                    latest_period = rev.period
                cands_r.append((code, market, rev))
    cands_r.sort(key=lambda x: -(x[2].yoy_pct or 0.0))
    entries = [
        RankingEntry(
            rank=i,
            code=code,
            name=_resolve_name(code, lookup_fn),
            market=market,
            primary_text=f"{rev.yoy_pct:+.1f}%",
            secondary_text=_fmt_yi(rev.revenue_yi or 0.0),
            tone="up",
        )
        for i, (code, market, rev) in enumerate(cands_r[:top_n], 1)
    ]
    as_of = f"月營收 {latest_period}" if latest_period else "月營收"
    return RankingReport(board=board, entries=entries, as_of=as_of, is_complete=is_complete)


def _record_completeness(key: str, is_complete: bool) -> None:
    with _completeness_lock:
        _last_completeness[key] = is_complete


def is_cache_complete(board_key: str) -> bool:
    """Return True if the last fetch for `board_key` loaded all required upstream markets."""
    with _completeness_lock:
        return _last_completeness.get(board_key.strip().lower(), True)


def fetch(board_key: str, top_n: int = 10) -> RankingReport:
    """Fetch and build a post-market RankingReport for one of the 18 boards."""
    key = resolve_board_key(board_key)
    if key is None or key == HUB_KEY:
        raise RankingNotFoundError(board_key)
    board = board_spec(key)

    if board.category == "movers":
        quotes, latest_date, is_complete = _load_daily_quotes()
        report = _rank_movers(board, quotes, latest_date, is_complete, top_n)
    elif board.key in _INST_COL_SPEC:
        twse_day, twse_tbl, tpex_day, tpex_tbl = institutional.latest_market_tables()
        report = _rank_institutional(board, twse_day, twse_tbl, tpex_day, tpex_tbl, top_n)
    elif board.key in ("whale_up", "whale_down"):
        summaries = tdcc.all_summaries()
        report = _rank_whale(board, summaries, tw_directory.lookup_code, top_n)
    else:
        with ThreadPoolExecutor(max_workers=2) as pool:
            f_twse = pool.submit(fundamentals.market_tables, "TWSE")
            f_tpex = pool.submit(fundamentals.market_tables, "TPEX")
            twse_tables = f_twse.result()
            tpex_tables = f_tpex.result()
        report = _rank_fundamentals(board, twse_tables, tpex_tables, tw_directory.lookup_code, top_n)

    if not report.entries:
        raise RankingDataUnavailable(board.key)

    _record_completeness(board.key, report.is_complete)
    return report


def clear_cache() -> None:
    """Clear in-memory ranking caches (used by tests)."""
    global _quote_cache
    with _quote_lock:
        _quote_cache = None
    with _completeness_lock:
        _last_completeness.clear()
