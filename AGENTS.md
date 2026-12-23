# AGENTS.md — Engineering Guidelines & SOP

This file is the authoritative engineering rulebook for **StockV**. Every contributor and AI agent MUST follow these rules without exception.

## 1. Project Context & Language Policy
- **Product**: Stateless LINE stock & multi-asset analytics bot (`@564vgteu`) delivering instant dark-mode Flex cards and TradingView-inspired charts inside 1-on-1 and group chats — zero login, zero database, zero paid push-message consumption, and zero context-switching out of LINE.
  - **Commands**: `#` (quick quote card; bare query allowed in 1-on-1 DMs), `P` (intraday chart & `P外匯` FX overview), `K` / `KW` / `KM` (6mo daily / 2y weekly / 5y monthly candlesticks), `T` (TWSE listed, TPEx OTC, and TWSE market institutional net buy/sell + foreign holding % + weekly TDCC whale/shareholder dispersion), `D` (annual dividend policy & yield chart), `F` (valuation, ROE, EV/EBITDA, monthly revenue, and margin balances / FIFO cost / est. maintenance ratio), and `help` / `指令`.
  - **Asset Coverage**: Taiwan equities & ETFs (`TWSE` / `TPEx` / `ESB` by code or Chinese name/short name), full ~380+ TAIFEX futures catalog (index, single-stock, mini-stock, ETF, FX, commodity across `日盤` & `夜盤`), US equities/ETFs, global indices & US index futures, forex (`AAA/BBB` pairs & overview), crypto, and commodities.
- **Documentation**:
  - `README.md`: Command reference, system architecture, local development, Cloud Run / GCS operations, and CI/CD reference.
- **Language**:
  - Communicate with the user in **Traditional Chinese (繁體中文)**.
  - Write user-facing LINE Flex/Text UI copy and `README.md` in **Traditional Chinese (繁體中文)**.
  - Write `AGENTS.md`, source code, identifiers, docstrings, comments, Conventional Commits, and PR descriptions in **English** (preserving Taiwan market domain terms and Chinese query examples where relevant).

## 2. Tech Stack
- **Runtime & Web**: Python `3.12` (`python:3.12-slim` with `fonts-noto-cjk`), FastAPI `0.115`, Uvicorn, `line-bot-sdk` v3 (`WebhookHandler` + `MessagingApi`).
- **Charts & Data Frames**: `matplotlib` (`Agg` backend) + `mplfinance`, `pandas`, `yfinance`.
- **Upstream Market Feeds**:
  - Yahoo Finance (TW/US equities, global indices, FX, crypto, commodities, `.info` ROE / EV/EBITDA / US fundamentals).
  - TWSE & TPEx OpenAPI / RWD endpoints (stock directory, T86 / MI_QFIIS / BFI82U / 3itrade institutional flows, PE/PB/Yield, monthly revenue, margin balances).
  - TAIFEX MIS API (`getQuoteList` + `getChartData1M` across KindIDs `1,3,4,5,6,7,8,9`).
  - FinMind v4 Open API (180-day margin & price history for FIFO VWAP margin buyer cost).
  - TDCC Open Data CSV (`id=1-5`, pre-aggregated weekly into compact GCS JSON).
- **Cloud & CI/CD**: Google Cloud Run (`stockv` in `asia-east1`, `--max-instances=1`), Google Cloud Storage (`gs://stockv-linebot-charts` in `us-west1` with 7-day lifecycle; `gs://stockv-linebot-data/tdcc_latest.json`), Google Cloud Build (`asia-east1`), GitHub Actions with keyless GCP Workload Identity Federation (OIDC).
- **Quality Tooling**: `ruff` (`py312`), `pytest` + `pytest-cov` (`branch = true`), `httpx`.

## 3. Architecture: Stateless Modular Monolith & Decoupled Batch Snapshot

```text
app/main.py                  -> FastAPI entry (/webhook, /charts/{name}, /), command/postback parser, loading cue, error boundary
app/config.py                -> Environment-driven settings (LINE credentials, GCS, cooldowns/quotas, TDCC URL, FinMind token)
app/guardrails.py            -> Thread-safe atomic RateLimiter (user/group cooldowns + TW-time daily cap) & tiered ResponseCache
app/chart_storage.py         -> Dual-mode PNG publisher (GCS public upload + immediate /tmp cleanup, local /charts/* fallback)
app/flex.py                  -> Dark-mode LINE Flex Message cards, MessageAction navigation footers, 1-tap disambiguation & Quick Reply
app/stock/aliases.py         -> Cross-asset alias registry (TW/US index futures, global indices, crypto, commodities, AAA/BBB FX)
app/stock/tw_directory.py    -> Parallel TWSE/TPEx/ESB directory (12h cache), globally unique short-name aliases, prefix search
app/stock/futures.py         -> Dynamic 380+ TAIFEX futures catalog (12h cache), day/night session selector, 1m intraday ticks
app/stock/data.py            -> Ordered multi-asset symbol resolver, Yahoo/TAIFEX quotes, 13:30 TW close capture, K-line backfill, dividends
app/stock/institutional.py   -> TWSE (T86, MI_QFIIS, BFI82U) & TPEx (3itrade) 10-day institutional flows + TDCC dispersion join
app/stock/tdcc.py            -> TDCC CSV parser, WoW delta snapshot merger, and 6h cached runtime GCS JSON loader
app/stock/fundamentals.py    -> Bounded-budget TWSE/TPEx snapshots + parallel Yahoo (.info ROE/EV-EBITDA) & FinMind FIFO margin cost
scripts/sync_tdcc.py         -> Offline weekly TDCC CSV -> compact JSON snapshot builder (executed via Cloud Build in asia-east1)
```

### Hard Architectural Rules
1. **Stateless, Zero-DB, Pure-Reply Autonomy**:
   - Keep runtime execution 100% stateless in memory + static GCS objects (`--max-instances=1`). **NEVER** introduce databases (SQL/NoSQL), Redis, user accounts, or stateful background daemons without explicit Product Owner approval.
   - Respond strictly via free `reply_message` (`reply_token`). **NEVER** send paid LINE `push_message` or `multicast` notifications.
2. **Collision-Free Symbol Resolution Precedence**:
   - `data.resolve()` MUST preserve strict resolution order: `aliases` → `tw_directory` → `futures.lookup_explicit` (Chinese futures queries & explicit contract suffixes like `JBFFF` / `<CID>00`) → direct Yahoo Finance US/TW lookup → `futures.lookup_by_cid` (bare 3-char TAIFEX CIDs run **LAST** so US tickers like `TMF` or `PFF` are never shadowed).
   - Auto-registered corporate-suffix short names and `>=3`-char CJK prefixes in `tw_directory` MUST only register for non-ETF equities when `prefix_counts == 1` across the entire stock + ETF universe (never hijack ambiguous prefixes like `富邦` or `倍利`).
   - Flex footer buttons for TAIFEX futures MUST emit collision-free `<CID>00` queries via `_nav_query()`.
3. **Bounded Latency, Taiwan-IP Batch Offloading & Cache Hygiene**:
   - Live webhook handlers MUST complete well within LINE `reply_token` validity: enforce strict per-upstream time budgets (`3.5s`–`6s` in `fundamentals.py`, `tdcc.py`, `futures.py`) and degrade missing enrichment sections gracefully instead of failing the entire card.
   - Multi-megabyte or geo-sensitive Taiwan open-data feeds (e.g., TDCC weekly CSV) MUST be pre-aggregated offline via scheduled Cloud Build in `asia-east1` (Taiwan egress IP) into compact GCS JSON — **NEVER** download bulk CSVs synchronously on user requests.
   - Never cache incomplete/degraded `F` responses in the `600s` `ResponseCache` (`fundamentals.is_cache_complete()`), and ALWAYS call `rate_limiter.release_group_slot()` when a command fails so transient upstream errors do not lock out a group for 30s.
4. **Pure Logic Extraction, Determinism & Dual-Mode Charts**:
   - Extract non-trivial math, parsing, and geometry (`split_line_at_ref`, `_compute_margin_cost` FIFO VWAP, `parse_tdcc_csv`, `merge_snapshot`) into pure deterministic helpers, and inject explicit `now` timestamps into time-dependent logic (`RateLimiter`, `ResponseCache`, TAIFEX `日盤`/`夜盤` & cross-midnight ticks) so unit tests never sleep or depend on wall-clock time.
   - Publish all chart PNGs via `chart_storage.publish_chart()` (upload to GCS + immediate `/tmp` cleanup when `GCS_CHART_BUCKET` is configured; seamless fallback to local `/charts/{uuid}.png` when unset or on transient GCS failure).

## 4. Product Soul & UX Standards
- **Quiet Group Citizen & Public Accountability**:
  - In group/room chats, stay completely silent unless a message strictly matches a command pattern; silently ignore `StockNotFoundError` on CJK queries (preventing false triggers on casual Chinese conversation) and suppress noisy `daily_limit` replies in groups.
  - All Flex card footer and disambiguation buttons MUST use `MessageAction` (not silent `PostbackAction`) so group members see who triggered each follow-up view, while keeping `PostbackEvent` handling intact for backward compatibility with older cards in chat history.
- **Zero-Friction 1-on-1 Experience**:
  - In 1-on-1 DMs, allow bare stock codes, Chinese names, aliases, and explicit TAIFEX futures directly as `#` quick quotes without a command prefix, display LINE's native `show_loading_animation`, and surface a 1-tap `disambiguation_card` (ranked common equities → preferred → ETFs) when an ambiguous `>=2`-char Chinese prefix matches multiple Taiwan stocks.
- **TradingView-Inspired Dark Craft & Market Fidelity**:
  - Maintain a cohesive dark palette across matplotlib/mplfinance PNGs (`#0f141e` / `#131926`) and Flex cards (`#131926` / `#1c2436`).
  - Enforce regional color conventions everywhere: Taiwan assets (`is_taiwan=True`) use **Red = Up (`#f6465d`) / Green = Down (`#2ebd85`)**; US and international assets use **Green = Up / Red = Down**.
  - Respect Taiwan market microstructure: pass `prepost=True` on Taiwan/index Yahoo intraday queries so the `13:30` closing call auction bar is never dropped; linearly interpolate `prev_close` crossings (`split_line_at_ref`) for seamless dual-color intraday lines; use native units (`張`/`萬張` for TW equities, `口`/`萬口` for TAIFEX futures, `億元` for market institutional flows & monthly revenue); display `金融不適用` instead of meaningless `EV/EBITDA` for `Financial Services`; apply exact margin loan ratios (`60%` TWSE / `50%` TPEx).
- **Free-Tier Cost Immunity**:
  - Guard Cloud Run and upstream free quotas against group button-mashing via atomic `RateLimiter` (`4s` per-user cooldown + in-flight deduplication, `30s` per-group `(kind, canonical_target)` cooldown, `1,500`/day Taiwan-time hard cap) and tiered `ResponseCache` (`10s` for `#`/`P`, `30s` for `K`/`KW`/`KM`, `600s` for `T`/`D`/`F`).

## 5. Quality Gates & Engineering SOP (Non-Negotiable)
- **Mandatory Verification Gate**:
  Before finishing any development task or opening/merging a PR, ALWAYS run and pass:
  1. `.venv/bin/ruff check app tests` (0 lint errors).
  2. `.venv/bin/pytest --cov --cov-report=term-missing --cov-report=json` — all tests pass, `branch = true`, **global branch coverage `>= 90%`, AND every tracked core module individually `>= 90%`** (enforced identically in `.github/workflows/ci.yml`).
- **Testing & Coverage Policy**:
  - Whenever adding features, fixing bugs, or refactoring core logic (`app/main.py`, `app/config.py`, `app/guardrails.py`, `app/chart_storage.py`, `app/flex.py`, `app/stock/{aliases,tw_directory,futures,data,institutional,tdcc,fundamentals}.py`, or any new module under `app/`), ALWAYS add or update unit tests under `tests/`.
  - `[tool.coverage.run]` in `pyproject.toml` tracks `source = ["app"]` with `branch = true`. **NEVER** add core business logic modules to `omit`.
  - For visual chart rendering (`app/stock/charts.py`), do NOT write brittle matplotlib pixel/axes mocks just to chase line coverage; maintain PNG smoke tests (`tests/test_charts_smoke.py`) and extract non-trivial pure logic into unit-tested helper functions.
- **Dependency Hygiene**:
  - Keep production dependencies (`requirements.txt`, used by `Dockerfile`) and development/test dependencies (`requirements-dev.txt`) strictly separated.
- **Git Workflow & CI/CD**:
  - Follow global `~/.gemini/AGENTS.md` (trunk-based short-lived branches, Conventional Commits, green PR CI before squash-merge).
  - **Conditional Cloud Run CD (`.github/workflows/ci.yml`)**: Merging to `main` deploys to Cloud Run (`stockv`, `asia-east1`, `--max-instances=1`) via keyless GCP Workload Identity Federation (OIDC) and verifies `GET /` (`StockV OK`) **only** when runtime files (`app/**`, `Dockerfile`, `requirements.txt`) change; docs/tests/CI-only merges skip redeploy.
  - **Weekly TDCC Snapshot Sync (`.github/workflows/sync-tdcc.yml`)**: Runs every Saturday at `00:30 UTC` (`08:30` Taiwan time) via Cloud Build (`asia-east1`, `scripts/cloudbuild-sync-tdcc.yaml`) to refresh `gs://stockv-linebot-data/tdcc_latest.json`.

## 6. Security & Operational Hard Rules (Public Repository)
- This repository (`dwyanelin/StockV`) is **PUBLIC**. **NEVER** commit, hardcode, or expose in source files, tests, PR descriptions, or workflows:
  - `.env` or API credentials (`LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`, `FINMIND_API_TOKEN`).
  - Static GCP service account JSON keys (authenticate strictly via keyless GCP Workload Identity Federation OIDC).
  - Real personal LINE `user_id` / `group_id` / `room_id` identifiers or generated test/coverage artifacts (`test-output/`, `.coverage`, `coverage.json`, `htmlcov/`).
- **Endpoint Hardening**:
  - Always verify `X-Line-Signature` on `POST /webhook` before processing payloads (reject invalid signatures with HTTP `400`).
  - Keep `GET /charts/{name}` strictly validated against `^[0-9a-f]{32}\.png$` to prevent path traversal.
