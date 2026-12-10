"""Taiwan stock directory (TWSE listed + TPEx OTC + Emerging/ESB).

Maps Chinese stock names (e.g. '玉晶光', '倍利科', '台積電', '世芯') and stock
codes (including alphanumeric ETFs like '00631L') to their ticker and Yahoo
Finance suffix ('.TW' or '.TWO').
"""
from __future__ import annotations

import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

log = logging.getLogger(__name__)

_HEADERS = {"User-Agent": "Mozilla/5.0 (StockV LINE bot)"}
_CACHE_TTL_SECONDS = 12 * 3600

_SOURCES = (
    ("TWSE", ".TW", "https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL", "Code", "Name"),
    ("TPEX", ".TWO", "https://www.tpex.org.tw/openapi/v1/tpex_mainboard_quotes", "SecuritiesCompanyCode", "CompanyName"),
    ("ESB", ".TWO", "https://www.tpex.org.tw/openapi/v1/tpex_esb_latest_statistics", "SecuritiesCompanyCode", "CompanyName"),
)

_ALIAS_SUFFIX_RE = re.compile(r"(?:-KY|-DR|\*)+$", re.IGNORECASE)
_CORP_SUFFIXES = (
    "半導體", "微電子", "零組件", "光通訊",
    "科技", "電子", "生技", "生醫", "醫藥", "醫療", "製藥", "藥品", "基因", "健康",
    "工業", "光電", "光學", "精密", "國際", "材料", "能源", "綠能", "環保",
    "資訊", "通訊", "網通", "軟體", "網路", "系統", "數位", "智慧", "創新", "數據",
    "控股", "金控", "投資", "證券", "銀行", "保險", "人壽", "產險", "租賃", "期貨",
    "企業", "實業", "機械", "電機", "設備", "儀器", "工程", "營造", "建設", "開發",
    "化學", "化工", "塑膠", "紡織", "鋼鐵", "水泥", "橡膠", "造紙", "玻璃", "陶瓷",
    "航運", "航空", "物流", "汽車", "車輛", "貿易", "百貨", "零售", "通路", "電商",
    "食品", "餐飲", "文創", "傳媒", "媒體", "娛樂", "遊戲", "觀光", "飯店", "酒店",
    "雷射", "晶片", "微電",
)
_CORP_SUFFIX_RE = re.compile(r"(?:" + "|".join(_CORP_SUFFIXES) + r")$")
_PURE_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_MARKET_RANK = {"TWSE": 0, "TPEX": 1, "ESB": 2}


@dataclass(frozen=True)
class TwStock:
    code: str
    name: str
    yahoo_suffix: str  # ".TW" or ".TWO"
    market: str        # "TWSE", "TPEX", or "ESB"

    @property
    def yahoo_symbol(self) -> str:
        return f"{self.code}{self.yahoo_suffix}"


@dataclass
class _DirectoryIndex:
    by_code: dict[str, TwStock]
    by_name: dict[str, TwStock]
    by_alias: dict[str, TwStock]
    loaded_at: float


_lock = threading.Lock()
_cache: _DirectoryIndex | None = None


def _normalize(text: str) -> str:
    """Normalize stock name for forgiving lookup (台/臺, fullwidth symbols, case)."""
    s = text.strip().upper()
    s = s.replace("臺", "台")
    s = s.replace("－", "-").replace("＊", "*").replace("＋", "+")
    return "".join(s.split())


def _fetch_source(
    market: str, suffix: str, url: str, code_key: str, name_key: str
) -> list[TwStock]:
    try:
        r = requests.get(url, headers=_HEADERS, timeout=15)
        r.raise_for_status()
        rows = r.json()
        if not isinstance(rows, list):
            return []
        stocks: list[TwStock] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            code = str(row.get(code_key, "")).strip().upper()
            name = str(row.get(name_key, "")).strip()
            if code and name:
                stocks.append(TwStock(code=code, name=name, yahoo_suffix=suffix, market=market))
        return stocks
    except Exception:
        log.warning("Failed to fetch %s stock directory from %s", market, url, exc_info=True)
        return []


def _build_index(stocks: list[TwStock]) -> _DirectoryIndex:
    by_code: dict[str, TwStock] = {}
    by_name: dict[str, TwStock] = {}
    alias_candidates: dict[str, list[TwStock]] = {}
    prefix_counts: dict[str, int] = {}
    stripped_entries: list[tuple[TwStock, str]] = []

    for stock in stocks:
        if stock.code in by_code:
            continue
        by_code[stock.code] = stock
        norm = _normalize(stock.name)
        by_name.setdefault(norm, stock)

        stripped = _ALIAS_SUFFIX_RE.sub("", norm)
        stripped_entries.append((stock, stripped))
        if stripped and stripped != norm:
            alias_candidates.setdefault(stripped, []).append(stock)

        # Count every prefix (len >= 2) across the entire universe (incl. ETFs)
        # so short-name aliases are ONLY registered when globally unambiguous.
        for length in range(2, len(stripped) + 1):
            p = stripped[:length]
            prefix_counts[p] = prefix_counts.get(p, 0) + 1

    # 1. Exact -KY / -DR / * stripped aliases (e.g. '世芯' -> '世芯-KY', '合聖科技' -> '合聖科技*')
    by_alias: dict[str, TwStock] = {}
    for alias, matches in alias_candidates.items():
        if alias not in by_name and len(matches) == 1:
            by_alias[alias] = matches[0]

    # 2. Zero-side-effect corporate-suffix short names & unique >=3-char prefixes
    #    (non-ETF equities only, AND strictly unique across all stocks + ETFs).
    #    e.g. '合聖' -> '合聖科技*', '合聖科' -> '合聖科技*', '星宇' -> '星宇航空',
    #    while '富邦' (matches 50+ tickers) is NEVER hijacked by '富邦科技'.
    for stock, base in stripped_entries:
        if stock.code.startswith("00") or len(base) < 3:
            continue
        corp_short = _CORP_SUFFIX_RE.sub("", base)
        if (
            corp_short
            and corp_short != base
            and len(corp_short) >= 2
            and corp_short not in by_name
            and corp_short not in by_alias
            and prefix_counts.get(corp_short) == 1
        ):
            by_alias[corp_short] = stock

        if _PURE_CJK_RE.match(base) and len(base) >= 4:
            for length in range(3, len(base)):
                pref = base[:length]
                if (
                    pref not in by_name
                    and pref not in by_alias
                    and prefix_counts.get(pref) == 1
                ):
                    by_alias[pref] = stock

    return _DirectoryIndex(
        by_code=by_code,
        by_name=by_name,
        by_alias=by_alias,
        loaded_at=time.monotonic(),
    )


def _get_index() -> _DirectoryIndex:
    global _cache
    now = time.monotonic()
    if _cache is not None and (now - _cache.loaded_at) < _CACHE_TTL_SECONDS:
        return _cache

    with _lock:
        now = time.monotonic()
        if _cache is not None and (now - _cache.loaded_at) < _CACHE_TTL_SECONDS:
            return _cache

        with ThreadPoolExecutor(max_workers=len(_SOURCES)) as pool:
            futures = [pool.submit(_fetch_source, *src) for src in _SOURCES]
            stocks: list[TwStock] = []
            for fut in futures:
                stocks.extend(fut.result())

        if stocks:
            _cache = _build_index(stocks)
            log.info(
                "Loaded Taiwan stock directory: %d codes, %d names, %d aliases",
                len(_cache.by_code),
                len(_cache.by_name),
                len(_cache.by_alias),
            )
            return _cache

        if _cache is not None:
            return _cache
        return _DirectoryIndex(by_code={}, by_name={}, by_alias={}, loaded_at=0.0)


def lookup_code(code: str) -> TwStock | None:
    """Find a Taiwan stock by its code (e.g. '2330', '3406', '00631L')."""
    key = code.strip().upper()
    if not key:
        return None
    return _get_index().by_code.get(key)


def lookup_name(name: str) -> TwStock | None:
    """Find a Taiwan stock by its Chinese/official short name (e.g. '玉晶光', '倍利科')."""
    key = _normalize(name)
    if not key:
        return None
    idx = _get_index()
    return idx.by_name.get(key) or idx.by_alias.get(key)


def lookup(query: str) -> TwStock | None:
    """Find a Taiwan stock by either code or name."""
    return lookup_code(query) or lookup_name(query)


def search_prefix(query: str, limit: int = 6) -> list[TwStock]:
    """Return candidate stocks whose normalized name starts with `query` (len >= 2).

    Used for interactive 1-tap disambiguation when a user types an ambiguous short name
    (e.g. '倍利' -> 倍利科 / 倍利創投, '富邦' -> 富邦金 / 富邦媒 / ...).
    """
    key = _normalize(query)
    if len(key) < 2:
        return []
    idx = _get_index()
    matches = [
        stock
        for stock in idx.by_code.values()
        if _normalize(stock.name).startswith(key)
    ]
    matches.sort(
        key=lambda s: (
            s.code.startswith("00"),
            not s.code.isdigit(),
            _MARKET_RANK.get(s.market, 9),
            len(s.name),
            s.code,
        )
    )
    return matches[:limit]


def clear_cache() -> None:
    """Clear the in-memory directory cache (used by tests)."""
    global _cache
    with _lock:
        _cache = None
