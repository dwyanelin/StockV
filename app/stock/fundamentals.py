"""Fundamentals, valuation, monthly revenue, and margin trading data.

- Taiwan stocks (TWSE / TPEx fetched independently): cached OpenAPI snapshots
  for PE/PB/Yield, monthly revenue (MoM / YoY / cumulative YoY), and margin/short
  balances & quota utilization, enriched in parallel with:
  - Yahoo Finance TTM ROE, EV/EBITDA, and market cap (3.5s budget + 6h cache)
  - FinMind v4 Open API FIFO margin buyer cost & est. maintenance ratio
    (3.5s budget + 6h per-symbol cache + graceful degradation)
- US stocks: Yahoo Finance .info fundamentals snapshot (incl. ROE & EV/EBITDA).
- Financial Services sector guard: EV/EBITDA is intentionally suppressed for
  banks/financials where EBITDA is not a meaningful valuation metric.
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, replace
from datetime import date, timedelta

import requests
import yfinance as yf

from app import config
from app.stock.data import StockQuote

log = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0 (StockV LINE bot)"}
_CACHE_TTL = 6 * 3600.0
_PARTIAL_CACHE_TTL = 30.0
_FETCH_BUDGET_SECONDS = 6.0
_LOCK_TIMEOUT_SECONDS = 6.0
_YF_INFO_BUDGET_SECONDS = 3.5
_YF_CACHE_MAX_ENTRIES = 500
_FINMIND_URL = "https://api.finmindtrade.com/api/v4/data"
_FINMIND_BUDGET_SECONDS = 3.5
_FINMIND_LOOKBACK_DAYS = 180
_MC_CACHE_MAX_ENTRIES = 500
_LOAN_RATIO = {"TWSE": 0.6, "TPEX": 0.5}

_TWSE_URLS = {
    "val": "https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL",
    "rev": "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
    "mgn": "https://openapi.twse.com.tw/v1/exchangeReport/MI_MARGN",
}
_TPEX_URLS = {
    "val": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_peratio_analysis",
    "rev": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
    "mgn": "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_margin_balance",
}


class FundamentalDataUnavailable(Exception):
    """Raised when fundamental data cannot be retrieved for a ticker."""


class FundamentalDataBusy(Exception):
    """Raised when upstream fundamental APIs are busy beyond the lock timeout."""


@dataclass
class Valuation:
    pe: float | None = None
    pb: float | None = None
    yield_pct: float | None = None


@dataclass
class MonthlyRevenue:
    period: str               # e.g. "2026/10"
    revenue_yi: float | None  # 億元
    mom_pct: float | None
    yoy_pct: float | None
    cum_yoy_pct: float | None


@dataclass
class MarginInfo:
    margin_balance: float | None = None        # 融資餘額 (張)
    margin_change: float | None = None         # 融資增減 (張)
    short_balance: float | None = None         # 融券餘額 (張)
    short_change: float | None = None          # 融券增減 (張)
    short_ratio_pct: float | None = None       # 券資比 (%)
    margin_usage_pct: float | None = None      # 融資使用率 (%)
    margin_cost: float | None = None           # 推估融資成本 (元, FIFO 均價)
    margin_pnl_pct: float | None = None        # 融資現價損益 (%)
    maintenance_ratio_pct: float | None = None # 推估融資維持率 (%)


@dataclass
class FundamentalReport:
    quote: StockQuote
    valuation: Valuation | None = None
    revenue: MonthlyRevenue | None = None
    margin: MarginInfo | None = None
    is_complete: bool = True
    # Quality & enterprise valuation (TW + US)
    roe_pct: float | None = None
    ev_ebitda: float | None = None
    is_financial: bool = False
    market_cap: float | None = None
    # US-specific extras
    forward_pe: float | None = None
    rev_growth_pct: float | None = None
    profit_margin_pct: float | None = None
    week52_high: float | None = None
    week52_low: float | None = None


@dataclass
class _TwFundCache:
    valuation: dict[str, Valuation]
    revenue: dict[str, MonthlyRevenue]
    margin: dict[str, MarginInfo]
    loaded_at: float
    ttl: float = _CACHE_TTL
    is_complete: bool = True

    def is_fresh(self, now: float) -> bool:
        return (now - self.loaded_at) < self.ttl


@dataclass
class _YfMetrics:
    roe_pct: float | None
    ev_ebitda: float | None
    market_cap: float | None
    is_financial: bool
    loaded_at: float


@dataclass
class _MarginCostEntry:
    cost: float | None
    pnl_pct: float | None
    maintenance_ratio_pct: float | None
    loaded_at: float


_locks: dict[str, threading.Lock] = {
    "TWSE": threading.Lock(),
    "TPEX": threading.Lock(),
}
_caches: dict[str, _TwFundCache] = {}
_yf_lock = threading.Lock()
_yf_cache: dict[str, _YfMetrics] = {}
_yf_incomplete_codes: set[str] = set()
_mc_lock = threading.Lock()
_mc_cache: dict[str, _MarginCostEntry] = {}


def _fnum(s) -> float | None:
    if s is None:
        return None
    txt = str(s).replace(",", "").strip()
    if not txt or txt in ("-", "--", "N/A", "NaN"):
        return None
    try:
        return float(txt)
    except ValueError:
        return None


def _roc_ym(raw: str) -> str:
    s = str(raw).strip()
    if len(s) == 5 and s.isdigit():
        return f"{int(s[:3]) + 1911}/{s[3:]}"
    return s


def _extract_yf_quality(info: dict) -> tuple[float | None, float | None, float | None, bool]:
    """Extract (roe_pct, ev_ebitda, market_cap, is_financial) from yfinance .info."""
    sector = str(info.get("sector") or "").strip()
    is_financial = sector == "Financial Services"
    raw_roe = _fnum(info.get("returnOnEquity"))
    roe_pct = (raw_roe * 100.0) if raw_roe is not None else None
    ev_ebitda = None if is_financial else _fnum(info.get("enterpriseToEbitda"))
    market_cap = _fnum(info.get("marketCap"))
    return roe_pct, ev_ebitda, market_cap, is_financial


def _get_yf_info(yahoo_symbol: str) -> dict:
    return yf.Ticker(yahoo_symbol).info or {}


def _fetch_yf_metrics(yahoo_symbol: str, budget: float | None = None) -> tuple[_YfMetrics | None, bool]:
    """Fetch per-symbol ROE / EV/EBITDA / market cap with 3.5s budget and 6h cache."""
    now = time.monotonic()
    with _yf_lock:
        cached = _yf_cache.get(yahoo_symbol)
        if cached is not None and (now - cached.loaded_at) < _CACHE_TTL:
            return cached, True

    limit = _YF_INFO_BUDGET_SECONDS if budget is None else budget
    pool = ThreadPoolExecutor(max_workers=1)
    fut = pool.submit(_get_yf_info, yahoo_symbol)
    done, _ = wait({fut}, timeout=limit)
    pool.shutdown(wait=False, cancel_futures=True)

    if not done:
        log.warning("Yahoo .info exceeded %.1fs budget for %s", limit, yahoo_symbol)
        return None, False

    try:
        info = fut.result()
    except Exception:
        log.warning("Yahoo .info failed for %s", yahoo_symbol, exc_info=True)
        return None, False

    if not info:
        return None, False

    roe_pct, ev_ebitda, market_cap, is_financial = _extract_yf_quality(info)
    metrics = _YfMetrics(
        roe_pct=roe_pct,
        ev_ebitda=ev_ebitda,
        market_cap=market_cap,
        is_financial=is_financial,
        loaded_at=time.monotonic(),
    )
    with _yf_lock:
        _yf_cache[yahoo_symbol] = metrics
        if len(_yf_cache) > _YF_CACHE_MAX_ENTRIES:
            oldest = min(_yf_cache.items(), key=lambda kv: kv[1].loaded_at)[0]
            _yf_cache.pop(oldest, None)
    return metrics, True


def _fetch_finmind_dataset(dataset: str, stock_id: str, start_date: str) -> list[dict]:
    """Fetch one dataset from FinMind v4 Open API (free tier; optional token)."""
    params = {
        "dataset": dataset,
        "data_id": stock_id,
        "start_date": start_date,
    }
    if config.FINMIND_API_TOKEN:
        params["token"] = config.FINMIND_API_TOKEN
    try:
        r = requests.get(_FINMIND_URL, params=params, headers=_HEADERS, timeout=(2.5, 3.5))
        r.raise_for_status()
        j = r.json()
        data = j.get("data")
        return data if isinstance(data, list) else []
    except Exception:
        log.warning("FinMind fetch failed: %s %s", dataset, stock_id, exc_info=True)
        return []


def _daily_vwap(row: dict) -> float | None:
    """Compute exact daily VWAP (Trading_money / Trading_Volume), falling back to typical/close."""
    vol = _fnum(row.get("Trading_Volume"))
    money = _fnum(row.get("Trading_money"))
    if vol and money and vol > 0 and money > 0:
        return money / vol
    hi, lo, cl = _fnum(row.get("max")), _fnum(row.get("min")), _fnum(row.get("close"))
    if hi and lo and cl and hi > 0 and lo > 0 and cl > 0:
        return (hi + lo + cl) / 3.0
    return cl if (cl is not None and cl > 0) else None


def _compute_margin_cost(
    margin_rows: list[dict],
    price_rows: list[dict],
    market: str = "TWSE",
) -> tuple[float | None, float | None, float | None]:
    """Estimate open margin buyers' average cost via FIFO backward accumulation.

    Walks backwards from the latest trading day, accumulating daily
    `MarginPurchaseBuy` lots weighted by each day's VWAP until the current
    `MarginPurchaseTodayBalance` is matched. Also returns:
    - `pnl_pct`: (latest_close - cost) / cost * 100
    - `maintenance_ratio_pct`: latest_close / (cost * loan_ratio) * 100
      where loan_ratio is 60% (TWSE) or 50% (TPEx).
    """
    if not margin_rows or not price_rows:
        return None, None, None

    price_by_date: dict[str, float] = {}
    latest_price_date = ""
    latest_close: float | None = None
    for row in price_rows:
        d = str(row.get("date") or "").strip()
        if not d:
            continue
        px = _daily_vwap(row)
        if px is not None:
            price_by_date[d] = px
        cl = _fnum(row.get("close"))
        if cl is not None and cl > 0 and d >= latest_price_date:
            latest_price_date = d
            latest_close = cl

    sorted_margin = sorted(
        margin_rows,
        key=lambda r: str(r.get("date") or ""),
        reverse=True,
    )
    balance = _fnum(sorted_margin[0].get("MarginPurchaseTodayBalance"))
    if balance is None or balance <= 0:
        return None, None, None

    remaining = balance
    weighted_sum = 0.0
    accumulated = 0.0
    for row in sorted_margin:
        d = str(row.get("date") or "").strip()
        buy = _fnum(row.get("MarginPurchaseBuy"))
        px = price_by_date.get(d)
        if buy is None or buy <= 0 or px is None:
            continue
        take = min(buy, remaining)
        weighted_sum += take * px
        accumulated += take
        remaining -= take
        if remaining <= 0:
            break

    if accumulated <= 0:
        return None, None, None

    cost = weighted_sum / accumulated
    if latest_close is None or latest_close <= 0:
        return cost, None, None

    loan_ratio = _LOAN_RATIO.get(market, 0.6)
    pnl_pct = (latest_close - cost) / cost * 100.0
    maint_pct = (latest_close / (cost * loan_ratio)) * 100.0
    return cost, pnl_pct, maint_pct


def _fetch_margin_cost(
    code: str,
    market: str,
    budget: float | None = None,
) -> _MarginCostEntry | None:
    """Fetch FinMind margin & price history in parallel with 3.5s budget and 6h cache."""
    cache_key = f"{market}:{code}"
    now = time.monotonic()
    with _mc_lock:
        cached = _mc_cache.get(cache_key)
        if cached is not None and (now - cached.loaded_at) < _CACHE_TTL:
            return cached

    start_date = (date.today() - timedelta(days=_FINMIND_LOOKBACK_DAYS)).isoformat()
    limit = _FINMIND_BUDGET_SECONDS if budget is None else budget
    pool = ThreadPoolExecutor(max_workers=2)
    f_mgn = pool.submit(_fetch_finmind_dataset, "TaiwanStockMarginPurchaseShortSale", code, start_date)
    f_px = pool.submit(_fetch_finmind_dataset, "TaiwanStockPrice", code, start_date)
    done, not_done = wait({f_mgn, f_px}, timeout=limit)
    pool.shutdown(wait=False, cancel_futures=True)

    if not_done:
        log.warning("FinMind margin cost exceeded %.1fs budget for %s", limit, code)
        return None

    mgn_rows = f_mgn.result()
    px_rows = f_px.result()
    if not mgn_rows or not px_rows:
        return None

    cost, pnl_pct, maint_pct = _compute_margin_cost(mgn_rows, px_rows, market=market)
    entry = _MarginCostEntry(
        cost=cost,
        pnl_pct=pnl_pct,
        maintenance_ratio_pct=maint_pct,
        loaded_at=time.monotonic(),
    )
    with _mc_lock:
        _mc_cache[cache_key] = entry
        if len(_mc_cache) > _MC_CACHE_MAX_ENTRIES:
            oldest = min(_mc_cache.items(), key=lambda kv: kv[1].loaded_at)[0]
            _mc_cache.pop(oldest, None)
    return entry


def _fetch_list(url: str) -> list[dict]:
    try:
        r = requests.get(url, headers=_HEADERS, timeout=(3, 5))
        r.raise_for_status()
        j = r.json()
        return j if isinstance(j, list) else []
    except Exception:
        log.warning("Fundamentals fetch failed: %s", url, exc_info=True)
        return []


def _fetch_parallel(urls: dict[str, str], budget: float | None = None) -> tuple[dict[str, list[dict]], bool]:
    """Fetch endpoints concurrently within a hard wall-clock budget."""
    limit = _FETCH_BUDGET_SECONDS if budget is None else budget
    pool = ThreadPoolExecutor(max_workers=len(urls))
    futs = {pool.submit(_fetch_list, u): k for k, u in urls.items()}
    done, not_done = wait(futs.keys(), timeout=limit)
    raw: dict[str, list[dict]] = {k: [] for k in urls}
    for f in done:
        raw[futs[f]] = f.result()
    if not_done:
        slow = [futs[f] for f in not_done]
        log.warning("Fundamentals endpoints exceeded %.1fs budget: %s", limit, slow)
    pool.shutdown(wait=False, cancel_futures=True)
    is_complete = (not not_done) and all(bool(raw[k]) for k in urls)
    return raw, is_complete


def _parse_market(market: str, raw: dict[str, list[dict]], is_complete: bool) -> _TwFundCache:
    val_map: dict[str, Valuation] = {}
    rev_map: dict[str, MonthlyRevenue] = {}
    mgn_map: dict[str, MarginInfo] = {}

    if market == "TWSE":
        for row in raw["val"]:
            code = str(row.get("Code", "")).strip().upper()
            if code:
                val_map[code] = Valuation(
                    pe=_fnum(row.get("PEratio")),
                    pb=_fnum(row.get("PBratio")),
                    yield_pct=_fnum(row.get("DividendYield")),
                )
        for row in raw["mgn"]:
            code = str(row.get("股票代號", "")).strip().upper()
            if not code:
                continue
            m_cur, m_prev = _fnum(row.get("融資今日餘額")), _fnum(row.get("融資前日餘額"))
            s_cur, s_prev = _fnum(row.get("融券今日餘額")), _fnum(row.get("融券前日餘額"))
            m_limit = _fnum(row.get("融資限額"))
            ratio = (s_cur / m_cur * 100.0) if (m_cur and s_cur is not None and m_cur > 0) else None
            usage = (m_cur / m_limit * 100.0) if (m_cur is not None and m_limit and m_limit > 0) else None
            mgn_map[code] = MarginInfo(
                margin_balance=m_cur,
                margin_change=(m_cur - m_prev) if (m_cur is not None and m_prev is not None) else None,
                short_balance=s_cur,
                short_change=(s_cur - s_prev) if (s_cur is not None and s_prev is not None) else None,
                short_ratio_pct=ratio,
                margin_usage_pct=usage,
            )
    else:
        for row in raw["val"]:
            code = str(row.get("SecuritiesCompanyCode", "")).strip().upper()
            if code:
                val_map[code] = Valuation(
                    pe=_fnum(row.get("PriceEarningRatio")),
                    pb=_fnum(row.get("PriceBookRatio")),
                    yield_pct=_fnum(row.get("YieldRatio")),
                )
        for row in raw["mgn"]:
            code = str(row.get("SecuritiesCompanyCode", "")).strip().upper()
            if not code:
                continue
            m_cur, m_prev = _fnum(row.get("MarginPurchaseBalance")), _fnum(row.get("MarginPurchaseBalancePreviousDay"))
            s_cur, s_prev = _fnum(row.get("ShortSaleBalance")), _fnum(row.get("ShortSaleBalancePreviousDay"))
            ratio = (s_cur / m_cur * 100.0) if (m_cur and s_cur is not None and m_cur > 0) else None
            usage = _fnum(row.get("MarginPurchaseUtilizationRate"))
            if usage is None:
                m_quota = _fnum(row.get("MarginPurchaseQuota"))
                usage = (m_cur / m_quota * 100.0) if (m_cur is not None and m_quota and m_quota > 0) else None
            mgn_map[code] = MarginInfo(
                margin_balance=m_cur,
                margin_change=(m_cur - m_prev) if (m_cur is not None and m_prev is not None) else None,
                short_balance=s_cur,
                short_change=(s_cur - s_prev) if (s_cur is not None and s_prev is not None) else None,
                short_ratio_pct=ratio,
                margin_usage_pct=usage,
            )

    for row in raw["rev"]:
        code = str(row.get("公司代號", "")).strip().upper()
        if not code or code in rev_map:
            continue
        rev_k = _fnum(row.get("營業收入-當月營收"))
        rev_map[code] = MonthlyRevenue(
            period=_roc_ym(row.get("資料年月", "")),
            revenue_yi=(rev_k / 100_000.0) if rev_k is not None else None,
            mom_pct=_fnum(row.get("營業收入-上月比較增減(%)")),
            yoy_pct=_fnum(row.get("營業收入-去年同月增減(%)")),
            cum_yoy_pct=_fnum(row.get("累計營業收入-前期比較增減(%)")),
        )

    ttl = _CACHE_TTL if is_complete else _PARTIAL_CACHE_TTL
    return _TwFundCache(val_map, rev_map, mgn_map, time.monotonic(), ttl=ttl, is_complete=is_complete)


def _load_market_cache(market: str) -> _TwFundCache:
    market = "TPEX" if market == "TPEX" else "TWSE"
    now = time.monotonic()
    existing = _caches.get(market)
    if existing is not None and existing.is_fresh(now):
        return existing

    lock = _locks[market]
    if not lock.acquire(timeout=_LOCK_TIMEOUT_SECONDS):
        raise FundamentalDataBusy(market)
    try:
        now = time.monotonic()
        existing = _caches.get(market)
        if existing is not None and existing.is_fresh(now):
            return existing

        urls = _TWSE_URLS if market == "TWSE" else _TPEX_URLS
        raw, is_complete = _fetch_parallel(urls)
        parsed = _parse_market(market, raw, is_complete)
        if parsed.valuation or parsed.revenue or parsed.margin:
            _caches[market] = parsed
            return parsed
        if existing is not None:
            return existing
        return _TwFundCache({}, {}, {}, 0.0, ttl=0.0, is_complete=False)
    finally:
        lock.release()


def clear_cache() -> None:
    """Clear all in-memory fundamentals caches (used by tests)."""
    _caches.clear()
    with _yf_lock:
        _yf_cache.clear()
        _yf_incomplete_codes.clear()
    with _mc_lock:
        _mc_cache.clear()


def is_cache_complete(code: str) -> bool:
    """Return True if both market cache and per-symbol Yahoo metrics are complete."""
    c_key = code.strip().upper()
    with _yf_lock:
        if c_key in _yf_incomplete_codes:
            return False
    for cache in _caches.values():
        if c_key in cache.valuation or c_key in cache.revenue or c_key in cache.margin:
            return cache.is_complete
    return True


def lookup_valuation(code: str) -> Valuation | None:
    """Quick cached lookup of Taiwan PE/PB/Yield for quote cards."""
    c_key = code.strip().upper()
    for market in ("TWSE", "TPEX"):
        cache = _caches.get(market)
        if cache is not None and c_key in cache.valuation:
            return cache.valuation[c_key]
    return None


def market_tables(
    market: str,
) -> tuple[dict[str, Valuation], dict[str, MonthlyRevenue], dict[str, MarginInfo], bool]:
    """Return cached (valuation, revenue, margin, is_complete) snapshots for TWSE or TPEX."""
    c = _load_market_cache(market)
    return c.valuation, c.revenue, c.margin, c.is_complete


def fetch(quote: StockQuote) -> FundamentalReport:
    """Fetch fundamentals/valuation/revenue/margin for Taiwan or US stocks."""
    if quote.asset_type != "stock":
        raise FundamentalDataUnavailable(quote.ticker)

    if quote.is_taiwan:
        market = "TPEX" if quote.yahoo_symbol.endswith(".TWO") else "TWSE"
        code = quote.ticker.upper()

        # Fetch TWSE/TPEx tables, Yahoo .info (ROE/EV), and FinMind margin cost in parallel
        with ThreadPoolExecutor(max_workers=3) as pool:
            mkt_fut = pool.submit(_load_market_cache, market)
            yf_fut = pool.submit(_fetch_yf_metrics, quote.yahoo_symbol)
            mc_fut = pool.submit(_fetch_margin_cost, code, market)
            c = mkt_fut.result()
            yf_metrics, yf_ok = yf_fut.result()
            mc = mc_fut.result()

        with _yf_lock:
            if yf_ok:
                _yf_incomplete_codes.discard(code)
            else:
                _yf_incomplete_codes.add(code)

        val = c.valuation.get(code)
        rev = c.revenue.get(code)
        mgn = c.margin.get(code)
        if mc is not None and mc.cost is not None:
            if mgn is not None:
                mgn = replace(
                    mgn,
                    margin_cost=mc.cost,
                    margin_pnl_pct=mc.pnl_pct,
                    maintenance_ratio_pct=mc.maintenance_ratio_pct,
                )
            else:
                mgn = MarginInfo(
                    margin_cost=mc.cost,
                    margin_pnl_pct=mc.pnl_pct,
                    maintenance_ratio_pct=mc.maintenance_ratio_pct,
                )
        if not any((val, rev, mgn, yf_metrics)):
            raise FundamentalDataUnavailable(quote.ticker)
        return FundamentalReport(
            quote=quote,
            valuation=val,
            revenue=rev,
            margin=mgn,
            is_complete=(c.is_complete and yf_ok),
            roe_pct=yf_metrics.roe_pct if yf_metrics else None,
            ev_ebitda=yf_metrics.ev_ebitda if yf_metrics else None,
            is_financial=yf_metrics.is_financial if yf_metrics else False,
            market_cap=yf_metrics.market_cap if yf_metrics else None,
        )

    # US stock fundamentals via yfinance .info (zero extra roundtrips)
    try:
        info = _get_yf_info(quote.yahoo_symbol)
    except Exception:
        raise FundamentalDataUnavailable(quote.ticker) from None

    val = Valuation(
        pe=_fnum(info.get("trailingPE")),
        pb=_fnum(info.get("priceToBook")),
        yield_pct=(
            float(info["dividendYield"])
            if info.get("dividendYield") is not None and float(info["dividendYield"]) > 0.5
            else (float(info["dividendYield"]) * 100.0 if info.get("dividendYield") else None)
        ),
    )
    roe_pct, ev_ebitda, market_cap, is_financial = _extract_yf_quality(info)
    rev_g = info.get("revenueGrowth")
    pm = info.get("profitMargins")
    report = FundamentalReport(
        quote=quote,
        valuation=val,
        roe_pct=roe_pct,
        ev_ebitda=ev_ebitda,
        is_financial=is_financial,
        market_cap=market_cap,
        forward_pe=_fnum(info.get("forwardPE")),
        rev_growth_pct=(float(rev_g) * 100.0) if rev_g is not None else None,
        profit_margin_pct=(float(pm) * 100.0) if pm is not None else None,
        week52_high=_fnum(info.get("fiftyTwoWeekHigh")),
        week52_low=_fnum(info.get("fiftyTwoWeekLow")),
    )
    if not any((val.pe, val.pb, report.market_cap, report.week52_high)):
        raise FundamentalDataUnavailable(quote.ticker)
    return report
