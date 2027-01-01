# AGENTS.md — Engineering Guidelines & SOP

Authoritative engineering rulebook for **StockV**. Every contributor and AI agent MUST follow these rules without exception.

## 1. Project Context & Language Policy
- **Product**: Stateless LINE stock & multi-asset analytics bot (`@564vgteu`) delivering instant dark-mode Flex cards and TradingView-inspired charts in 1-on-1 DMs and group chats — zero login, zero database, and zero paid push messages.
  - **Commands**: `#` (quick quote; bare query in 1-on-1 DMs), `P` (intraday & `P外匯` FX overview), `K`/`KW`/`KM` (6mo/2y/5y candlesticks), `T` (TWSE/TPEx/market institutional flows + TDCC whale dispersion), `D` (dividend policy & yield), `F` (valuation, ROE, EV/EBITDA, monthly revenue, FIFO margin cost & maintenance ratio), `R`/`排行` (22 post-market Taiwan full-market leaderboards + hub), and `help`/`指令`.
  - **Assets**: Taiwan equities & ETFs (`TWSE`/`TPEx`/`ESB`), 380+ TAIFEX futures (`日盤`/`夜盤`), US equities/ETFs, global indices & US index futures, FX, crypto, and commodities.
- **Language Policy**:
  - Communicate with the user and write user-facing LINE Flex/Text UI copy in **Taiwan Traditional Chinese (`zh-TW`)**, using native Taiwan market terminology (`本益比`, `淨值比`, `殖利率`, `三大法人`, `外資/投信/自營商`, `集保大戶`, `融資/融券`, `維持率`, `日盤/夜盤`, `張`/`口`/`億元`, `金融不適用`).
  - Write all technical documentation (`AGENTS.md`, `README.md`, `ROADMAP.md`, `docs/v*-spec.md`), source code, identifiers, docstrings, comments, Conventional Commits, and PR descriptions in **English** (preserving Taiwan domain terms and `zh-TW` UI/query examples where relevant).

## 2. Documentation Rules (Single Source of Truth)
- **Pre-Implementation Check**: Before coding, review [ROADMAP.md](ROADMAP.md) and relevant `docs/v*-spec.md` files (when specs overlap, the latest active spec — currently [docs/v2.2-spec.md](docs/v2.2-spec.md) — takes precedence).
- **Conditional Sync by Change Scope** (pure bug fixes and internal refactors that do not alter specified behavior require no doc edits):
  - User-visible behavior, domain rules, or acceptance criteria changes → update the latest active `docs/v*-spec.md` (create a new `docs/vX.Y-spec.md` for a new milestone).
  - Adding/adjusting version milestones or completing major capabilities → update [ROADMAP.md](ROADMAP.md).
  - Module structure, dependency boundaries, or core port/adapter changes → update Section 4 of `AGENTS.md` (never create a parallel `docs/ARCHITECTURE.md`).
  - Local setup, build/test commands, or high-level feature highlights changes → update [README.md](README.md).

## 3. Tech Stack
- **Runtime & Web**: Python `3.12` (`python:3.12-slim` + `fonts-noto-cjk`), FastAPI `0.115.12`, Uvicorn `0.34.2`, `line-bot-sdk` `3.17.1`, `requests` `2.32.3`.
- **Data, Charts & Storage**: `pandas` `2.2.3`, `yfinance` `0.2.61`, `matplotlib` `3.10.3` (`Agg` backend) + `mplfinance` `0.12.10b0`, `google-cloud-storage` `3.17.3`.
- **Upstream Market Feeds**:
  - Yahoo Finance (TW/US quotes, OHLCV, `.info` ROE / EV/EBITDA / US fundamentals).
  - TWSE & TPEx OpenAPI/RWD (stock directory, `T86`/`MI_QFIIS`/`BFI82U`/`3itrade` institutional flows, PE/PB/Yield, monthly revenue, margin balances).
  - TAIFEX MIS (`getQuoteList` + `getChartData1M`, KindIDs `1,3,4,5,6,7,8,9`), FinMind v4 (180-day margin & price history), TDCC Open Data CSV (`id=1-5` → weekly GCS JSON).
- **Cloud & CI/CD**: Google Cloud Run (`stockv` in `asia-east1`, `--max-instances=1`), Cloud Storage (7-day chart PNG bucket + TDCC snapshot bucket), Cloud Build (`asia-east1`), GitHub Actions via keyless GCP Workload Identity Federation (OIDC).
- **Quality Tooling**: `ruff` `0.17.6` (`py312`, `E,F,I,UP,B`), `pytest` `9.2.0` + `pytest-cov` `7.1.0` (`branch = true`), `httpx` `0.28.1`.

## 4. Architecture & Hard Rules

```text
app/main.py                -> FastAPI entry (/webhook, /charts/{name}, /), command/postback parser, loading cue, error boundary
app/flex.py                -> Dark-mode LINE Flex builders, MessageAction footers, 1-tap disambiguation & Quick Reply
app/stock/charts.py        -> TradingView-style matplotlib/mplfinance PNG renderers & pure split_line_at_ref geometry
app/chart_storage.py       -> Dual-mode PNG publisher (GCS public upload + immediate /tmp unlink, local /charts/* fallback)
app/guardrails.py          -> Atomic thread-safe RateLimiter (4s user, 30s group, 1,500/day TW-time cap) & tiered ResponseCache
app/stock/data.py          -> 5-stage symbol resolver, Yahoo/TAIFEX quotes, 13:30 TW close capture, K-line backfill, dividends
app/stock/fundamentals.py  -> Bounded-budget TWSE/TPEx snapshots + parallel Yahoo (.info ROE/EV-EBITDA) & FinMind FIFO margin cost
app/stock/institutional.py -> TWSE (T86, MI_QFIIS, BFI82U) & TPEx (3itrade) 10-day institutional flows + TDCC dispersion join
app/stock/rankings.py      -> 22 post-market TWSE+TPEx ordinary-stock leaderboards (tick-exact limit-tiered movers, price/flow leaders, institutional/TDCC whales, margin/fundamentals)
app/stock/futures.py       -> Dynamic 380+ TAIFEX catalog (12h cache), day/night session selector, cross-midnight 1m ticks
app/stock/tdcc.py          -> TDCC CSV parser, idempotent WoW snapshot merger, and 6h cached runtime GCS JSON loader
app/stock/tw_directory.py  -> Parallel TWSE/TPEx/ESB directory (12h cache), globally unique short names, prefix search
app/stock/aliases.py       -> Cross-asset alias registry (TW/US index futures, global indices, crypto, commodities, AAA/BBB FX)
app/config.py              -> Environment-driven settings (zero internal imports)
scripts/sync_tdcc.py       -> Offline weekly TDCC CSV -> compact JSON builder (imports app.stock.tdcc; runs via Cloud Build)
```

- **Acyclic Dependency Flow**: `main` → `{flex, stock/charts, chart_storage, guardrails}` → `stock/rankings` → `stock/{data, fundamentals, institutional}` → `stock/{futures, tdcc, tw_directory, aliases}` → `config`.
- **Hard Architectural & Domain Rules**:
  1. **Stateless, Zero-DB, Free-Reply Autonomy**:
     - Keep runtime 100% stateless in memory + static GCS objects (`--max-instances=1`). **NEVER** introduce databases (SQL/NoSQL), Redis, user accounts, or stateful daemons without explicit Product Owner approval.
     - Reply strictly via free `reply_message` (`reply_token`); **NEVER** invoke paid LINE `push_message` or `multicast` APIs.
  2. **Collision-Free Symbol Resolution**:
     - `data.resolve()` MUST preserve order: `aliases` → `tw_directory` → `futures.lookup_explicit` → direct Yahoo US/TW lookup → `futures.lookup_by_cid` (bare 3-char TAIFEX CIDs run **LAST** so US tickers like `TMF`/`PFF` are never shadowed).
     - Auto-registered corporate-suffix short names and `>=3`-char CJK prefixes in `tw_directory` MUST only register for non-ETF equities when `prefix_counts == 1` across all stocks + ETFs; TAIFEX Flex nav buttons MUST emit `<CID>00`.
  3. **Bounded Latency, Batch Offloading & Cache/Quota Hygiene**:
     - Enforce strict per-upstream budgets (`3.5s`–`6s` in `fundamentals.py`, `tdcc.py`, `futures.py`) and degrade missing sections gracefully.
     - Pre-aggregate bulk/geo-gated Taiwan feeds (TDCC weekly CSV) offline via `asia-east1` Cloud Build into compact GCS JSON — **NEVER** download bulk CSVs synchronously on user requests.
     - Never cache partial `F` or `R` responses in the `600s` `ResponseCache` (`fundamentals.is_cache_complete()`, `rankings.is_cache_complete()`), and ALWAYS call `rate_limiter.release_group_slot()` on command failures.
  4. **Determinism, Dual-Mode Charts & Market/UX Fidelity**:
     - Extract non-trivial math/parsing (`split_line_at_ref`, `_compute_margin_cost`, `parse_tdcc_csv`, `merge_snapshot`) into pure helpers and inject explicit `now` into time-dependent logic (`RateLimiter`, `ResponseCache`, TAIFEX sessions).
     - Publish all PNGs via `chart_storage.publish_chart()` (GCS upload + `/tmp` cleanup, local `/charts/{uuid}.png` fallback).
     - Stay silent on non-commands/CJK misses in groups; use `MessageAction` buttons (keeping `PostbackEvent` compatibility); enforce TW red-up (`#f6465d`) / green-down (`#2ebd85`) vs US/intl green-up / red-down, TW `13:30` auction capture (`prepost=True`), `金融不適用` for `Financial Services` EV/EBITDA, and `60%` TWSE / `50%` TPEx margin loan ratios.

## 5. Quality Gates & Engineering SOP (Non-Negotiable)
- **Mandatory Verification Gate** (no repo-tracked git pre-commit hooks exist; run locally before every PR and enforced identically in [.github/workflows/ci.yml](.github/workflows/ci.yml)):
  1. `.venv/bin/ruff check app tests` (`0` lint errors).
  2. `.venv/bin/pytest --cov --cov-report=term-missing --cov-report=json` — all tests pass, `branch = true`, **global branch coverage `>= 90%`, AND every tracked `app/` module individually `>= 90%`**.
- **Testing & Dependency Policy**:
  - Always add/update `tests/` for core logic changes; **NEVER** add business logic modules to `[tool.coverage.run] omit` in [pyproject.toml](pyproject.toml).
  - Test `app/stock/charts.py` via PNG smoke tests (`tests/test_charts_smoke.py`) + unit-tested pure helpers rather than brittle pixel/axes mocks.
  - Keep production ([requirements.txt](requirements.txt)) and dev/test ([requirements-dev.txt](requirements-dev.txt)) dependencies strictly separated.
- **Git, PR CI & CD Workflow**:
  - Branch from clean `main` (`feat|fix|chore|refactor|docs/<slug>`), use Conventional Commits, and squash-merge only after PR CI passes.
  - `ci.yml` deploys to Cloud Run (`asia-east1`, `--max-instances=1`) via keyless WIF OIDC and verifies `GET /` (`StockV OK`) **only** when `app/**`, `Dockerfile`, or `requirements.txt` change.
  - [.github/workflows/sync-tdcc.yml](.github/workflows/sync-tdcc.yml) refreshes `tdcc_latest.json` every Saturday at `00:30 UTC` (`08:30` Taiwan time) via `asia-east1` Cloud Build.

## 6. Security & Privacy Hard Rules (Public Repository)
- **Secret & Identifier Hygiene**: `dwyanelin/StockV` is **PUBLIC**. **NEVER** commit, hardcode, or expose:
  - `.env` or API credentials/tokens (`LINE_CHANNEL_SECRET`, `LINE_CHANNEL_ACCESS_TOKEN`, `FINMIND_API_TOKEN`).
  - Static GCP service account JSON keys, cloud Billing Account IDs, internal GCP project numbers or LINE numeric channel IDs in docs, or payment/credit card details.
  - Personal privacy data, real LINE `user_id`/`group_id`/`room_id` identifiers, or local test/coverage outputs (`test-output/`, `.coverage`, `coverage.json`, `htmlcov/`).
- **Endpoint Hardening**:
  - Always verify `X-Line-Signature` on `POST /webhook` (reject invalid signatures with HTTP `400`).
  - Keep `GET /charts/{name}` strictly validated against `^[0-9a-f]{32}\.png$` to prevent path traversal.
