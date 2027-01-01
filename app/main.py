"""StockV — LINE stock & multi-asset analytics bot.

Commands (case-insensitive):
  #{ticker|name}   fast quote card                 e.g. #2330, #台積電, #BTC
  P{ticker|name}   intraday price chart            e.g. P2330, P玉晶光, P台股, P外匯
  K{ticker|name}   daily candlestick (6 months)    e.g. K2330, K玉晶光, KTSLA
  KW{ticker|name}  weekly candlestick (2 years)    e.g. KW2330, KW台積電
  KM{ticker|name}  monthly candlestick (5 years)   e.g. KM2330, KMAAPL
  T{ticker|name}   institutional net buy/sell      e.g. T2330, T元太 (OTC), T台股 (market)
  D{ticker|name}   annual dividend & yield chart   e.g. D2330, D0050, DAAPL
  F{ticker|name}   fundamentals, revenue & margin  e.g. F2330, F玉晶光, FAAPL
  R{board} / 排行  post-market Taiwan rankings     e.g. 排行, R高價, R外資買, 高殖利率
"""
from __future__ import annotations

import logging
import os
import re
import time
import uuid
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, PlainTextResponse
from linebot.v3 import WebhookHandler
from linebot.v3.exceptions import InvalidSignatureError
from linebot.v3.messaging import (
    ApiClient,
    Configuration,
    MessagingApi,
    ReplyMessageRequest,
    ShowLoadingAnimationRequest,
    TextMessage,
)
from linebot.v3.webhooks import MessageEvent, PostbackEvent, TextMessageContent

from app import chart_storage, config, flex
from app.guardrails import RateLimiter, ResponseCache
from app.stock import aliases, charts, data, fundamentals, futures, institutional, rankings, tw_directory

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("stockv")

app = FastAPI(title="StockV")
handler = WebhookHandler(config.LINE_CHANNEL_SECRET or "placeholder")
line_config = Configuration(access_token=config.LINE_CHANNEL_ACCESS_TOKEN)

os.makedirs(config.CHART_DIR, exist_ok=True)

rate_limiter = RateLimiter(
    user_cooldown=config.USER_COOLDOWN_SECONDS,
    group_cmd_cooldown=config.GROUP_CMD_COOLDOWN_SECONDS,
    daily_limit=config.DAILY_REQUEST_LIMIT,
)
response_cache = ResponseCache()

_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")
_HASH_CMD = re.compile(r"^#\s*([^\s]{1,20})$")
_MULTI_K_CMD = re.compile(
    r"^(KW|KM)(?:\s*([\u4e00-\u9fff][^\s]{0,19})|\s*(\d[0-9A-Za-z]{2,6})|\s+([0-9A-Za-z][^\s]{0,19})|([0-9A-Za-z][^\s]{1,19}))$",
    re.IGNORECASE,
)
_SINGLE_CMD = re.compile(
    r"^([PKTDF])(?:\s*([\u4e00-\u9fff][^\s]{0,19})|\s*(\d[0-9A-Za-z]{2,6})|([0-9A-Za-z][^\s]{0,19}))$",
    re.IGNORECASE,
)
_VALID_POSTBACK_CMDS = {"#", "P", "K", "KW", "KM", "T", "D", "F", "R"}
_HELP_WORDS = {"help", "幫助", "指令", "說明", "使用說明"}

_base_url_from_request: str = ""


def _parse_command(text: str) -> tuple[str, str] | None:
    """Parse a StockV command into (kind, query), or None if not a command."""
    s = text.strip()
    if not s:
        return None

    m = _HASH_CMD.match(s)
    if m:
        return "#", m.group(1)

    m = _MULTI_K_CMD.match(s)
    if m:
        target = m.group(2) or m.group(3) or m.group(4) or m.group(5)
        return m.group(1).upper(), target

    m = _SINGLE_CMD.match(s)
    if m:
        target = m.group(2) or m.group(3) or m.group(4)
        return m.group(1).upper(), target

    rank_key = rankings.resolve_command(s)
    if rank_key is not None:
        return "R", rank_key

    return None


def _parse_postback(raw_data: str) -> tuple[str, str] | None:
    """Parse postback query string like 'cmd=KW&q=7822' into (kind, query)."""
    qs = parse_qs(raw_data or "")
    cmd = (qs.get("cmd") or [""])[0].strip().upper()
    query = (qs.get("q") or [""])[0].strip()
    if cmd == "R":
        rank_key = rankings.resolve_board_key(query)
        return ("R", rank_key) if rank_key is not None else None
    if cmd in _VALID_POSTBACK_CMDS and query:
        return cmd, query
    return None


def _base_url() -> str:
    return config.BASE_URL or _base_url_from_request


def _render_chart(render_fn) -> str:
    """Render a chart PNG to a temp file, publish it (GCS or local), and return its URL."""
    name = f"{uuid.uuid4().hex}.png"
    path = os.path.join(config.CHART_DIR, name)
    render_fn(path)
    return chart_storage.publish_chart(path, name, _base_url())


def _cleanup_charts() -> None:
    cutoff = time.time() - config.CHART_TTL_SECONDS
    try:
        for f in os.listdir(config.CHART_DIR):
            p = os.path.join(config.CHART_DIR, f)
            if os.path.getmtime(p) < cutoff:
                os.remove(p)
    except OSError:
        pass


def _start_loading(event) -> None:
    """Show LINE's native typing/loading animation in 1-on-1 chats."""
    source = getattr(event, "source", None)
    if getattr(source, "type", None) != "user":
        return
    user_id = getattr(source, "user_id", None)
    if not user_id:
        return
    try:
        with ApiClient(line_config) as client:
            MessagingApi(client).show_loading_animation(
                ShowLoadingAnimationRequest(chat_id=user_id, loading_seconds=15)
            )
    except Exception:
        log.debug("show_loading_animation failed", exc_info=True)


def _reply(reply_token: str, messages: list) -> None:
    with ApiClient(line_config) as client:
        MessagingApi(client).reply_message(
            ReplyMessageRequest(reply_token=reply_token, messages=messages)
        )


def _handle_command(kind: str, query: str) -> list:
    """Build LINE Flex reply messages for one command. Raises on data errors."""
    kind = kind.upper()
    query = query.strip()

    # Post-market Taiwan rankings (R / 排行)
    if kind == "R":
        if query == rankings.HUB_KEY:
            return [flex.ranking_hub_card()]
        report = rankings.fetch(query)
        return [flex.ranking_card(report)]

    # Special: FX overview table (P外匯 / #外匯)
    if kind in ("#", "P") and aliases.is_fx_overview(query):
        return [flex.fx_overview_card(data.fx_overview())]

    # Quick quote card (#)
    if kind == "#":
        quote = data.resolve(query)
        snap = data.quick_quote(quote)
        val = fundamentals.lookup_valuation(quote.ticker) if (quote.is_taiwan and quote.asset_type == "stock") else None
        return [flex.quote_card(snap, val)]

    # Institutional net buy/sell (T): TWSE listed, TPEx OTC, and TWSE market
    if kind == "T":
        if aliases.is_taiwan_market(query):
            report = institutional.fetch_market()
            url = _render_chart(lambda p: charts.institutional_chart(report, p))
            return [flex.institutional_card(report, url)]

        tw = tw_directory.lookup(query)
        if tw is not None:
            ticker, market = tw.code, tw.market
        elif query.isdigit():
            ticker, market = query, None
        elif _HAS_CJK.search(query):
            raise data.StockNotFoundError(query)
        else:
            return [TextMessage(text="T 指令支援台股上市/上櫃與大盤，例如 T2330、T元太、T台股")]
        report = institutional.fetch(ticker, market=market)
        url = _render_chart(lambda p: charts.institutional_chart(report, p))
        return [flex.institutional_card(report, url)]

    # Dividend policy chart (D)
    if kind == "D":
        quote = data.resolve(query)
        report = data.dividends(quote)
        url = _render_chart(lambda p: charts.dividend_chart(report, p))
        return [flex.dividend_card(report, url)]

    # Fundamentals / valuation / monthly revenue / margin (F)
    if kind == "F":
        quote = data.resolve(query)
        report = fundamentals.fetch(quote)
        return [flex.fundamental_card(report)]

    # Intraday (P) or Candlesticks (K / KW / KM)
    quote = data.resolve(query)
    if kind == "P":
        df, prev_close = data.intraday(quote)
        url = _render_chart(lambda p: charts.intraday_chart(quote, df, prev_close, p))
        return [flex.intraday_card(quote, df, prev_close, url)]

    tf = "D" if kind == "K" else kind[1]
    _, _, label = data.KLINE_SPECS[tf]
    date_fmt = "%m/%d" if tf == "D" else "%y/%m"
    df = data.kline_history(quote, timeframe=tf)
    url = _render_chart(lambda p: charts.candlestick_chart(quote, df, p, period_label=label, date_fmt=date_fmt))
    return [flex.candlestick_card(quote, df, url, timeframe=tf)]


def _canonical_target(query: str) -> str:
    """Normalize stock name / alias / code / TAIFEX future to a canonical key."""
    q = query.strip()
    if aliases.is_fx_overview(q):
        return "FX_OVERVIEW"
    alias = aliases.lookup(q)
    if alias is not None:
        return alias.ticker.upper()
    tw = tw_directory.lookup(q)
    if tw is not None:
        return tw.code.upper()
    fut = futures.lookup_explicit(q)
    if fut is not None:
        return f"TAIFEX:{fut.cid}"
    return q.upper()


def _execute_and_reply(event, kind: str, query: str, is_group: bool) -> None:
    source = getattr(event, "source", None)
    user_id = getattr(source, "user_id", None)
    group_id = (
        getattr(source, "group_id", None) or getattr(source, "room_id", None)
        if is_group
        else None
    )
    target_key = f"RANK:{query.upper()}" if kind == "R" else _canonical_target(query)

    acq = rate_limiter.try_acquire(user_id, group_id, kind, target_key)
    if not acq.allowed:
        log.info("throttled %s %s (%s)", kind, target_key, acq.reason)
        if acq.reason == "daily_limit" and not is_group:
            _reply(event.reply_token, [TextMessage(text="⚠️ 今日查詢額度已達上限，請明日再試。")])
        return

    cached = response_cache.get(kind, target_key)
    if cached is not None:
        _reply(event.reply_token, cached)
        return

    _start_loading(event)
    try:
        _cleanup_charts()
        messages = _handle_command(kind, query)
        # Skip 600s response cache when a fundamentals or ranking load was only partial
        cacheable = (
            (kind != "F" or fundamentals.is_cache_complete(target_key))
            and (kind != "R" or rankings.is_cache_complete(query))
        )
        if cacheable:
            response_cache.set(kind, target_key, messages)
    except data.StockNotFoundError:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        if is_group and _HAS_CJK.search(query):
            return  # avoid false positives on casual Chinese chat in groups
        if not is_group and _HAS_CJK.search(query):
            matches = tw_directory.search_prefix(query, limit=6)
            if matches:
                messages = [flex.disambiguation_card(kind, query, matches)]
            else:
                messages = [TextMessage(
                    text=f"❓ 找不到「{query}」的報價資料，請確認代號或名稱是否正確。")]
        else:
            messages = [TextMessage(
                text=f"❓ 找不到「{query}」的報價資料，請確認代號或名稱是否正確。")]
    except institutional.InstitutionalDataUnavailable:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text=f"❓ 查不到「{query}」的法人資料（支援台股上市/上櫃股票與 T台股）。")]
    except data.DividendDataUnavailable:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text=f"❓ 查不到「{query}」的歷史配息資料。")]
    except fundamentals.FundamentalDataBusy:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text="⚠️ 基本面資料源忙碌中，請稍後再試一次。")]
    except fundamentals.FundamentalDataUnavailable:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text=f"❓ 查不到「{query}」的基本面資料（僅支援台/美股個股）。")]
    except rankings.RankingNotFoundError:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text=f"❓ 查無此排行榜，請輸入「排行」查看全部 {len(rankings.BOARDS)} 張榜單。")]
    except rankings.RankingDataUnavailable:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        messages = [TextMessage(
            text="⚠️ 排行榜資料暫時無法取得，請稍後再試一次。")]
    except Exception:
        rate_limiter.release_group_slot(group_id, kind, target_key)
        log.exception("command failed: %s %s", kind, query)
        messages = [TextMessage(text="⚠️ 系統忙碌中，請稍後再試一次。")]

    _reply(event.reply_token, messages)


@handler.add(MessageEvent, message=TextMessageContent)
def on_message(event: MessageEvent) -> None:
    text = event.message.text.strip()
    is_group = getattr(getattr(event, "source", None), "type", "user") != "user"

    if text.lower() in _HELP_WORDS:
        _reply(event.reply_token, [flex.help_card()])
        return

    parsed = _parse_command(text)
    if not parsed:
        # In 1-on-1 chats, allow bare stock code/name, alias, or TAIFEX future
        if not is_group and (
            aliases.is_fx_overview(text)
            or aliases.lookup(text) is not None
            or tw_directory.lookup(text) is not None
            or futures.lookup_explicit(text) is not None
        ):
            parsed = ("#", text)
        else:
            return  # not for us — stay quiet in group chats

    kind, query = parsed
    if kind == "R" and query == rankings.HUB_KEY:
        _reply(event.reply_token, [flex.ranking_hub_card()])
        return
    _execute_and_reply(event, kind, query, is_group)


@handler.add(PostbackEvent)
def on_postback(event: PostbackEvent) -> None:
    parsed = _parse_postback(getattr(getattr(event, "postback", None), "data", ""))
    if not parsed:
        return
    is_group = getattr(getattr(event, "source", None), "type", "user") != "user"
    kind, query = parsed
    if kind == "R" and query == rankings.HUB_KEY:
        _reply(event.reply_token, [flex.ranking_hub_card()])
        return
    _execute_and_reply(event, kind, query, is_group)


@app.post("/webhook")
async def webhook(request: Request):
    global _base_url_from_request
    if not _base_url_from_request:
        host = request.headers.get("host", "")
        if host:
            _base_url_from_request = f"https://{host}"

    signature = request.headers.get("X-Line-Signature", "")
    body = (await request.body()).decode("utf-8")
    try:
        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(handler.handle, body, signature)
    except InvalidSignatureError as err:
        raise HTTPException(400, "invalid signature") from err
    return PlainTextResponse("OK")


@app.get("/charts/{name}")
def get_chart(name: str):
    if not re.fullmatch(r"[0-9a-f]{32}\.png", name):
        raise HTTPException(404)
    path = os.path.join(config.CHART_DIR, name)
    if not os.path.exists(path):
        raise HTTPException(404)
    return FileResponse(path, media_type="image/png")


@app.get("/")
def health():
    return PlainTextResponse("StockV OK")
