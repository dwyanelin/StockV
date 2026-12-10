"""Taiwan Futures Exchange (TAIFEX) catalog, real-time quotes, and 1-minute intraday charts.

Supports ALL ~380 TAIFEX futures products across index futures (TXF/MXF/TMF/EXF/FXF...),
single stock futures (CDF 台積電期, JBF 創意期, ...), mini stock futures (QFF 小台積電期, ...),
ETF futures (NYF 0050期, ...), FX, and commodity futures — with automatic day (日盤) /
after-hours (夜盤) session selection.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import pandas as pd
import requests

from app.stock import tw_directory

log = logging.getLogger(__name__)

_TW_TZ = timezone(timedelta(hours=8))
_API_BASE = "https://mis.taifex.com.tw/futures/api"
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (StockV LINE bot)",
    "Content-Type": "application/json",
}
_TIMEOUT = (4, 6)
_CATALOG_TTL_SECONDS = 12 * 3600

# TAIFEX KindIDs: 1=domestic index, 3=foreign index, 4=stock futures, 5=ETF futures,
# 6=FX futures, 7=commodity futures, 8=mini stock futures, 9=mini ETF futures.
_ALL_KIND_IDS = ("1", "3", "4", "5", "6", "7", "8", "9")
_CORE_INDEX_CIDS = frozenset({"TXF", "MXF", "TMF", "EXF", "ZEF", "FXF", "ZFF", "XIF", "GTF", "G2F"})

_MONTH_TAIL_RE = re.compile(r"(?:W\d+|\d{3})$")
_CHINESE_FUT_RE = re.compile(r"^(.+?)(?:期貨|期)(?:近月|近|連續|主力|\d{2,4})?$")
_NEAR_ONLY_RE = re.compile(r"^(.+?)(?:近月|近|連續)$")
# Explicit TAIFEX contract/front-month codes that cannot collide with US tickers:
# e.g. JBFFF, JBF00, JBF1, JBFL6, CDFA7, TXF00, TMF00
_EXPLICIT_CODE_RE = re.compile(r"^([A-Z][A-Z0-9]{2})(?:FF|00|1|[A-L][0-9])$")
# Bare 3-char CID or 4-char <CID>F (checked ONLY after Yahoo US stock lookup to avoid collisions)
_BARE_CID_RE = re.compile(r"^([A-Z][A-Z0-9]{2})F?$")

# Natural shorthand names for popular TAIFEX index/sector futures
_EXTRA_INDEX_NAMES: dict[str, tuple[str, ...]] = {
    "TXF": ("台指期", "台指期貨", "大台", "大台指", "大台期"),
    "MXF": ("小台", "小台指", "小台期", "小台指期"),
    "TMF": ("微台", "微台指", "微台期", "微台指期"),
    "EXF": ("電子期", "電子期貨", "電指期"),
    "ZEF": ("小電", "小電子", "小電子期", "小型電子期"),
    "FXF": ("金融期", "金融期貨", "金指期"),
    "ZFF": ("小金", "小金融", "小金融期", "小型金融期"),
    "GTF": ("櫃買期", "櫃買期貨", "OTC期"),
    "SOF": ("半導體期", "半導體30期", "半導體30期貨"),
    "SHF": ("航運期", "航運期貨"),
    "BTF": ("生技期", "台灣生技期", "生技期貨"),
    "XIF": ("非金電期", "非金電期貨"),
    "E4F": ("永續期", "台灣永續期", "永續期貨"),
}


class FuturesDataUnavailable(Exception):
    """Raised when TAIFEX futures data cannot be retrieved."""


@dataclass(frozen=True)
class FuturesProduct:
    cid: str        # 3-char TAIFEX commodity ID, e.g. "JBF", "CDF", "TXF"
    kind_id: str    # TAIFEX KindID, e.g. "4" (stock), "8" (mini stock), "1" (index)
    name: str       # normalized base name, e.g. "創意期貨", "台積電期貨"
    spot_id: str    # underlying TWSE/TPEx code when applicable, e.g. "3443", "2330", ""
    is_mini: bool   # True for mini/micro contracts (小型/微)


@dataclass
class _FuturesCatalog:
    by_cid: dict[str, FuturesProduct]
    by_name: dict[str, FuturesProduct]
    by_spot_std: dict[str, FuturesProduct]
    by_spot_mini: dict[str, FuturesProduct]
    loaded_at: float


_catalog_lock = threading.Lock()
_catalog_cache: _FuturesCatalog | None = None


def _normalize(text: str) -> str:
    s = text.strip().upper().replace("臺", "台")
    return "".join(s.split())


def _fnum(val) -> float | None:
    if val is None:
        return None
    s = str(val).replace(",", "").strip()
    if not s or s in ("-", "--"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _preferred_sessions(now: datetime | None = None) -> tuple[tuple[str, str], ...]:
    """Return ((market_type, label), ...) ordered by active TAIFEX session."""
    dt = datetime.now(_TW_TZ) if now is None else now
    hm = dt.hour * 100 + dt.minute
    if 845 <= hm < 1500:
        return (("0", "日盤"), ("1", "夜盤"))
    return (("1", "夜盤"), ("0", "日盤"))


def _post(endpoint: str, payload: dict) -> dict | None:
    try:
        r = requests.post(f"{_API_BASE}/{endpoint}", json=payload, headers=_HEADERS, timeout=_TIMEOUT)
        r.raise_for_status()
        j = r.json()
        return j if isinstance(j, dict) else None
    except Exception:
        log.warning("TAIFEX request failed: %s", endpoint, exc_info=True)
        return None


def _is_contract_row(row: dict) -> bool:
    """Return True if row is an outright futures contract (not spot, NAV, or spread)."""
    sym_id = str(row.get("SymbolID", "")).strip()
    cname = str(row.get("DispCName", "")).strip()
    if not sym_id or "/" in sym_id or "/" in cname:
        return False
    if sym_id.endswith(("-S", "-E", "-P")) or "現貨" in cname or "淨值" in cname:
        return False
    return True


def _fetch_kind_products(kind_id: str) -> list[FuturesProduct]:
    j = _post(
        "getQuoteList",
        {
            "MarketType": "0",
            "SymbolType": "F",
            "KindID": kind_id,
            "CID": "",
            "ExpireMonth": "",
            "RowSize": "全部",
            "PageNo": "",
            "SortColumn": "",
            "AscDesc": "A",
        },
    )
    qlist = (j or {}).get("RtData", {}).get("QuoteList") or []
    seen: dict[str, FuturesProduct] = {}
    for row in qlist:
        if not _is_contract_row(row):
            continue
        sym_id = str(row.get("SymbolID", "")).strip().upper()
        if len(sym_id) < 3:
            continue
        cid = sym_id[:3]
        if cid in seen:
            continue
        raw_name = str(row.get("DispCName", "")).strip()
        base = _MONTH_TAIL_RE.sub("", raw_name).strip().replace("臺", "台")
        if not base:
            continue
        spot = str(row.get("SpotID") or "").strip().upper()
        is_mini = kind_id in ("8", "9") or base.startswith(("小", "微"))
        seen[cid] = FuturesProduct(
            cid=cid,
            kind_id=kind_id,
            name=base,
            spot_id=spot,
            is_mini=is_mini,
        )
    return list(seen.values())


def _is_standard_cid(cid: str) -> bool:
    """Standard TAIFEX futures CIDs end with a letter (e.g. MXF, SEF), not a digit (MX4, SE1)."""
    return len(cid) == 3 and cid[-1].isalpha()


def _build_catalog(products: list[FuturesProduct]) -> _FuturesCatalog:
    by_cid: dict[str, FuturesProduct] = {}
    by_name: dict[str, FuturesProduct] = {}
    by_spot_std: dict[str, FuturesProduct] = {}
    by_spot_mini: dict[str, FuturesProduct] = {}

    # Register standard CIDs (ending in a letter) before adjusted/weekly ones (e.g. MX4, SE1)
    ordered = sorted(products, key=lambda p: (not _is_standard_cid(p.cid), p.kind_id, p.cid))
    for p in ordered:
        by_cid.setdefault(p.cid, p)
        norm = _normalize(p.name)
        if not _is_standard_cid(p.cid):
            continue

        by_name.setdefault(norm, p)
        if norm.endswith("期貨"):
            short_f = norm[:-1]  # e.g. 創意期貨 -> 創意期
            by_name.setdefault(short_f, p)
            if norm.startswith("小型"):
                mini_short = "小" + norm[2:]  # 小型台積電期貨 -> 小台積電期貨
                by_name.setdefault(mini_short, p)
                by_name.setdefault(mini_short[:-1], p)  # 小台積電期
        elif norm.endswith("期"):
            by_name.setdefault(norm + "貨", p)

        if p.spot_id:
            if p.kind_id in ("8", "9"):
                by_spot_mini.setdefault(p.spot_id, p)
            elif p.kind_id in ("4", "5"):
                by_spot_std.setdefault(p.spot_id, p)

    for cid, extra_names in _EXTRA_INDEX_NAMES.items():
        prod = by_cid.get(cid)
        if prod is not None:
            for nm in extra_names:
                by_name.setdefault(_normalize(nm), prod)

    return _FuturesCatalog(
        by_cid=by_cid,
        by_name=by_name,
        by_spot_std=by_spot_std,
        by_spot_mini=by_spot_mini,
        loaded_at=time.monotonic(),
    )


def _get_catalog() -> _FuturesCatalog:
    global _catalog_cache
    now = time.monotonic()
    if _catalog_cache is not None and (now - _catalog_cache.loaded_at) < _CATALOG_TTL_SECONDS:
        return _catalog_cache

    with _catalog_lock:
        now = time.monotonic()
        if _catalog_cache is not None and (now - _catalog_cache.loaded_at) < _CATALOG_TTL_SECONDS:
            return _catalog_cache

        with ThreadPoolExecutor(max_workers=len(_ALL_KIND_IDS)) as pool:
            futs = [pool.submit(_fetch_kind_products, k) for k in _ALL_KIND_IDS]
            products: list[FuturesProduct] = []
            for f in futs:
                products.extend(f.result())

        if products:
            _catalog_cache = _build_catalog(products)
            log.info(
                "Loaded TAIFEX futures catalog: %d products (%d std stock/ETF, %d mini)",
                len(_catalog_cache.by_cid),
                len(_catalog_cache.by_spot_std),
                len(_catalog_cache.by_spot_mini),
            )
            return _catalog_cache

        if _catalog_cache is not None:
            return _catalog_cache
        return _FuturesCatalog({}, {}, {}, {}, loaded_at=0.0)


def clear_cache() -> None:
    """Clear the in-memory TAIFEX catalog cache (used by tests)."""
    global _catalog_cache
    with _catalog_lock:
        _catalog_cache = None


def get_product(cid: str) -> FuturesProduct | None:
    """Look up TAIFEX product metadata by 3-char CID."""
    key = cid.strip().upper()
    if not key:
        return None
    return _get_catalog().by_cid.get(key)


def _resolve_underlying(cat: _FuturesCatalog, core: str, want_mini: bool) -> FuturesProduct | None:
    """Resolve an underlying stock name or code (e.g. '創意', '3443', '台積電', '2330') to its future."""
    if not core:
        return None
    # 1. Direct futures name match (e.g. '小型創意期' or '創意期')
    cand_name = f"小{core}期" if want_mini else f"{core}期"
    if cand_name in cat.by_name:
        return cat.by_name[cand_name]

    # 2. Direct spot code match (e.g. '3443', '2330', '0050')
    spot_code = core if core in cat.by_spot_std or core in cat.by_spot_mini else ""
    if not spot_code:
        tw = tw_directory.lookup(core)
        if tw is not None:
            spot_code = tw.code

    if spot_code:
        if want_mini:
            return cat.by_spot_mini.get(spot_code)
        return cat.by_spot_std.get(spot_code) or cat.by_spot_mini.get(spot_code)
    return None


def lookup_explicit(query: str) -> FuturesProduct | None:
    """Resolve unambiguous TAIFEX futures queries without risking US equity collisions.

    Matches:
    - Chinese futures names & front-month qualifiers: 創意期, 創意期近, 台積電期貨,
      小台積電期, 3443期, 電子期, 微台指, 微台期, 金融期, 航運期, ...
    - Explicit TAIFEX contract codes: JBFFF, JBF00, JBF1, JBFL6, CDFA7, TXF00, ...
    """
    q = _normalize(query)
    if not q:
        return None

    # Fast check before loading TAIFEX catalog: must either match explicit code suffix
    # or contain Chinese characters indicating a Taiwan futures query.
    m_code = _EXPLICIT_CODE_RE.match(q)
    if m_code:
        return _get_catalog().by_cid.get(m_code.group(1))

    if not any("\u4e00" <= ch <= "\u9fff" for ch in q):
        return None

    # Avoid loading TAIFEX catalog for ordinary Chinese stock names that cannot be futures
    # (must contain 期/台指/微台/小電/小金 or end with 近/近月/連續).
    if not (
        "期" in q
        or q.endswith(("近", "近月", "連續"))
        or q in ("微台", "微台指", "小電", "小電子", "小金", "小金融")
    ):
        return None

    cat = _get_catalog()
    if q in cat.by_name:
        return cat.by_name[q]

    m_zh = _CHINESE_FUT_RE.match(q)
    if m_zh:
        core = m_zh.group(1)
        if f"{core}期" in cat.by_name:
            return cat.by_name[f"{core}期"]
        if core.startswith("小型") and len(core) > 2:
            prod = _resolve_underlying(cat, core[2:], want_mini=True)
            if prod is not None:
                return prod
        if core.startswith("小") and len(core) > 1:
            prod = _resolve_underlying(cat, core[1:], want_mini=True)
            if prod is not None:
                return prod
        return _resolve_underlying(cat, core, want_mini=False)

    m_near = _NEAR_ONLY_RE.match(q)
    if m_near:
        base = m_near.group(1)
        return cat.by_name.get(base) or cat.by_name.get(f"{base}期")

    return None


def lookup_by_cid(query: str) -> FuturesProduct | None:
    """Resolve bare 3-char CID (e.g. 'JBF', 'CDF') or 4-char '<CID>F' ('JBFF').

    Intended to run AFTER Yahoo Finance US stock lookup so US tickers like TMF or PFF
    are never shadowed by TAIFEX CIDs.
    """
    q = _normalize(query)
    m = _BARE_CID_RE.match(q)
    if not m:
        return None
    return _get_catalog().by_cid.get(m.group(1))


def _resolve_kind_id(cid: str, kind_id: str | None) -> str:
    if kind_id:
        return kind_id
    c = cid.upper()
    if c in _CORE_INDEX_CIDS:
        return "1"
    prod = get_product(c)
    return prod.kind_id if prod is not None else "1"


def _pick_front_contract(
    cid: str,
    now: datetime | None = None,
    kind_id: str | None = None,
) -> tuple[dict, str]:
    """Fetch the active front-month futures contract row and session label."""
    kid = _resolve_kind_id(cid, kind_id)
    fallback_row: tuple[dict, str] | None = None

    for mtype, label in _preferred_sessions(now):
        j = _post(
            "getQuoteList",
            {
                "MarketType": mtype,
                "SymbolType": "F",
                "KindID": kid,
                "CID": cid.upper(),
                "ExpireMonth": "",
                "RowSize": "全部",
                "PageNo": "",
                "SortColumn": "",
                "AscDesc": "A",
            },
        )
        qlist = (j or {}).get("RtData", {}).get("QuoteList") or []
        for row in qlist:
            if not _is_contract_row(row):
                continue
            last_px = _fnum(row.get("CLastPrice"))
            if last_px is not None and last_px > 0:
                return row, label
            ref_px = _fnum(row.get("CRefPrice"))
            if fallback_row is None and ref_px is not None and ref_px > 0:
                fallback_row = (row, label)

    if fallback_row is not None:
        return fallback_row
    raise FuturesDataUnavailable(cid)


def _format_quote_row(row: dict, session: str, cid: str, now: datetime | None = None) -> dict:
    last_px = _fnum(row.get("CLastPrice"))
    ref_px = _fnum(row.get("CRefPrice"))
    price = last_px if (last_px is not None and last_px > 0) else ref_px
    if price is None or price <= 0:
        raise FuturesDataUnavailable(cid)

    ctime = str(row.get("CTime", "")).strip()
    dt_now = datetime.now(_TW_TZ) if now is None else now
    if len(ctime) == 6 and ctime.isdigit():
        as_of = f"{dt_now:%Y/%m/%d} {ctime[:2]}:{ctime[2:4]}"
    else:
        as_of = dt_now.strftime("%Y/%m/%d %H:%M")

    cname = str(row.get("DispCName", cid)).strip()
    return {
        "symbol_id": str(row.get("SymbolID", "")).strip(),
        "name": f"{cname} ({session})",
        "session": session,
        "price": price,
        "prev_close": ref_px,
        "open": _fnum(row.get("COpenPrice")),
        "high": _fnum(row.get("CHighPrice")),
        "low": _fnum(row.get("CLowPrice")),
        "volume": _fnum(row.get("CTotalVolume")) or 0.0,
        "as_of": as_of,
    }


def fetch_quote(cid: str, now: datetime | None = None, kind_id: str | None = None) -> dict:
    """Return normalized quote dict for any TAIFEX futures product (e.g. 'TXF', 'JBF', 'CDF')."""
    row, session = _pick_front_contract(cid, now=now, kind_id=kind_id)
    return _format_quote_row(row, session, cid, now=now)


def fetch_intraday(
    cid: str,
    now: datetime | None = None,
    kind_id: str | None = None,
) -> tuple[dict, pd.DataFrame, float | None]:
    """Fetch quote metadata + 1-minute OHLCV DataFrame for a TAIFEX futures contract."""
    q = fetch_quote(cid, now=now, kind_id=kind_id)
    j = _post("getChartData1M", {"SymbolID": q["symbol_id"]})
    ticks = (j or {}).get("RtData", {}).get("Ticks") or []
    if not ticks:
        raise FuturesDataUnavailable(cid)

    dt_now = datetime.now(_TW_TZ) if now is None else now
    base_date = dt_now.date()
    is_night = q["session"] == "夜盤"
    # Night session starts at 15:00 and crosses midnight until 05:00
    if is_night and dt_now.hour < 6:
        start_date = base_date - timedelta(days=1)
    else:
        start_date = base_date

    index: list[pd.Timestamp] = []
    rows: list[tuple[float, float, float, float, float]] = []
    for tick in ticks:
        if not isinstance(tick, list) or len(tick) < 6:
            continue
        tstr = str(tick[0]).strip().zfill(6)
        if not tstr.isdigit():
            continue
        hh, mm, ss = int(tstr[:2]), int(tstr[2:4]), int(tstr[4:6])
        o, h, lo, c = _fnum(tick[1]), _fnum(tick[2]), _fnum(tick[3]), _fnum(tick[4])
        v = _fnum(tick[5]) or 0.0
        if None in (o, h, lo, c):
            continue
        d = start_date + timedelta(days=1) if (is_night and hh < 12) else start_date
        ts = pd.Timestamp(datetime(d.year, d.month, d.day, hh, mm, ss, tzinfo=_TW_TZ))
        index.append(ts)
        rows.append((o, h, lo, c, v))

    if not rows:
        raise FuturesDataUnavailable(cid)

    df = pd.DataFrame(rows, index=pd.DatetimeIndex(index), columns=["Open", "High", "Low", "Close", "Volume"])
    if q["volume"] > 0:
        df.attrs["total_volume"] = q["volume"]
    return q, df, q["prev_close"]
