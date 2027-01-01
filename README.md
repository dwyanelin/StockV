# StockV

Stateless LINE stock, futures, and cross-asset analytics bot (`@564vgteu`) delivering instant dark-mode Flex cards and TradingView-inspired charts inside 1-on-1 DMs and group chats — zero login, zero database, and zero context-switching out of LINE.

## Current Highlights (v2.2)

| Command | Capability | Examples |
| :--- | :--- | :--- |
| `#` + code/name | Instant zero-chart quote card (bare code/name/futures allowed in 1-on-1 DMs) | `#2330`, `#台積電`, `#台指期`, `#BTC` |
| `P` + code/name | Intraday split-color line & volume chart (auto `日盤`/`夜盤` for TAIFEX; `P外匯` FX table) | `P2330`, `P創意期`, `P台股`, `P外匯` |
| `K` / `KW` / `KM` | 6-month daily / 2-year weekly / 5-year monthly candlesticks (`MA5`/`20`/`60` + volume) | `K2330`, `KW台積電`, `KMAAPL` |
| `T` + code/name | 10-day institutional flows (`TWSE` / `TPEx` / `台股`) + foreign holding % + weekly TDCC whale dispersion | `T2330`, `T元太`, `T台股` |
| `D` + code/name | 10-year annual cash dividend policy, 5-year average, and trailing 12-month yield chart | `D2330`, `D0050`, `DAAPL` |
| `F` + code/name | Valuation (`PE`/`PB`/Yield/`ROE`/`EV/EBITDA`/Market Cap), monthly revenue, and FIFO margin cost & maintenance ratio | `F2330`, `F玉晶光`, `FAAPL` |
| `R` / `排行` / `榜` | 22 post-market Taiwan ordinary-stock leaderboards (tick-exact limit-tiered movers, price/flow leaders, institutional/TDCC whales, margin/fundamentals) with 1-tap drill-down | `排行`, `R漲幅`, `R漲價`, `R強勢`, `R外資買` |
| `help` / `指令` | Interactive command guide card with 1-tap Quick Reply chips | `help`, `指令` |

- **Cross-Market Coverage**: Taiwan equities & ETFs (`TWSE` / `TPEx` / `ESB` by code, official Chinese name, or unambiguous short name like `星宇`; 1-tap disambiguation card in DMs for ambiguous prefixes), **380+ TAIFEX futures** across index/stock/mini-stock/ETF/FX/commodity contracts, US equities/ETFs, global indices & US index futures (`SOX`, `SP500`, `NASDAQ`, `NQ`), forex (`USD/TWD`, `日圓`, `P外匯`), commodities (`黃金`, `原油`), and crypto (`BTC`, `ETH`).
- **Group-Friendly & Transparent UX**: 1-tap `MessageAction` navigation footers post visible commands for group accountability while staying completely silent on casual non-command chat.
- **Taiwan Market Fidelity**: Regional color conventions (Taiwan red-up / green-down; US/international green-up / red-down), seamless baseline-interpolated intraday lines, `13:30` Taiwan closing call auction preservation, and sector-aware financial guards (`金融不適用` for bank/financial `EV/EBITDA`).

## Architecture Summary & Documentation Index

```text
LINE Client ──► LINE Messaging API ──► Cloud Run (FastAPI, asia-east1, max-instances=1)
                                         ├─ POST /webhook      Signature check ─► RateLimiter & ResponseCache ─► Flex / PNG reply
                                         ├─ GET  /charts/{id}  Local / fallback PNG endpoint (32-char hex UUID)
                                         └─ GET  /             Health check ("StockV OK")
                                    ├─► Upstream Market Feeds
                                    │    Yahoo Finance · TWSE / TPEx OpenAPI · TAIFEX MIS · FinMind v4
                                    └─► Google Cloud Storage
                                         ├─ Chart PNG bucket (7-day lifecycle; immediate /tmp cleanup)
                                         └─ Weekly TDCC whale dispersion JSON (synced Saturdays via asia-east1 Cloud Build)
```

Documentation follows a strict four-tier Single Source of Truth structure:

- **[AGENTS.md](AGENTS.md)** — Authoritative engineering SOP, module boundaries, dependency rules, quality gates, and security constraints.
- **[ROADMAP.md](ROADMAP.md)** — High-level version milestone index and release status tracker.
- **[docs/v2.2-spec.md](docs/v2.2-spec.md)** — Latest active functional specification, domain formulas, and acceptance criteria (historical specs: [v2.1](docs/v2.1-spec.md), [v2.0](docs/v2.0-spec.md), [v1.0](docs/v1.0-spec.md)).

## Local Development Setup

### Prerequisites
- **Python `3.12+`** (matches production `python:3.12-slim` image)
- **Docker `24+`** (optional, for containerized parity with `fonts-noto-cjk`)

### 1. Virtual Environment & Dependencies
```bash
python3.12 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements-dev.txt
```

### 2. Environment Configuration (`.env`, gitignored)
Create a `.env` file in the repository root using credentials from the [LINE Developers Console](https://developers.line.biz/console/):

```dotenv
# Required for live LINE webhook verification and replies
LINE_CHANNEL_SECRET=<your_line_channel_secret>
LINE_CHANNEL_ACCESS_TOKEN=<your_line_channel_access_token>

# Optional overrides (defaults shown in app/config.py)
FINMIND_API_TOKEN=                  # Optional free FinMind token (raises quota from 300 to 600 req/hr)
BASE_URL=                           # Public HTTPS base URL; auto-derived from Host header when unset
GCS_CHART_BUCKET=                   # GCS bucket for persistent chart PNGs; falls back to /tmp when unset
USER_COOLDOWN_SECONDS=4
GROUP_CMD_COOLDOWN_SECONDS=30
DAILY_REQUEST_LIMIT=1500
```

### 3. Git Hooks (Optional)
No custom git hooks are tracked by default; GitHub Actions CI enforces all lint and coverage checks on every pull request. To optionally run the same checks locally before every commit:

```bash
printf '#!/bin/sh\nset -e\n.venv/bin/ruff check app tests\n.venv/bin/pytest --cov -q\n' > .git/hooks/pre-commit
chmod +x .git/hooks/pre-commit
```

## Build, Run & Quality Commands

```bash
# 1. Lint check (Ruff py312: E, F, I, UP, B)
.venv/bin/ruff check app tests

# 2. Unit tests + global & per-file >= 90% branch coverage gate (matches CI)
.venv/bin/pytest --cov --cov-report=term-missing --cov-report=json
.venv/bin/python -c "import json, sys; d = json.load(open('coverage.json'))['files']; bad = [(f, v['summary']['percent_covered']) for f, v in d.items() if v['summary']['percent_covered'] < 90.0]; print('\n'.join(f'FAIL {f}: {p:.2f}% < 90%' for f, p in bad)) if bad else print('All tracked files >= 90% coverage'); sys.exit(1 if bad else 0)"

# 3. Run FastAPI webhook server locally
.venv/bin/uvicorn app.main:app --reload --port 8080

# 4. Build and run production Docker image (includes Noto Sans CJK fonts)
docker build -t stockv .
docker run --rm -p 8080:8080 --env-file .env stockv

# 5. Live upstream chart smoke test (renders sample PNGs into test-output/, no LINE keys required)
.venv/bin/python tests/manual_test.py
```

## Privacy, Deployment & Operations

- **Privacy & Zero-Persistence Design**: StockV operates with zero user accounts and zero database storage. Incoming webhook events are processed ephemerally in memory and answered exclusively via free LINE `reply_message` tokens. Rendered chart PNGs expire automatically after 7 days in Cloud Storage (or 30 minutes in local `/tmp` fallback).
- **Automated Conditional CD ([.github/workflows/ci.yml](.github/workflows/ci.yml))**: Pull requests must pass Ruff and the `>= 90%` global + per-file branch coverage gate. Merges to `main` authenticate to GCP via keyless Workload Identity Federation (OIDC), deploy to Cloud Run (`asia-east1`, `--max-instances=1`), and verify `GET /` (`StockV OK`) **only** when runtime files (`app/**`, `Dockerfile`, `requirements.txt`) change.
- **Weekly TDCC Snapshot Sync ([.github/workflows/sync-tdcc.yml](.github/workflows/sync-tdcc.yml))**: Runs every Saturday at `00:30 UTC` (`08:30` Taiwan time) via Cloud Build in `asia-east1` ([scripts/sync_tdcc.py](scripts/sync_tdcc.py)) to publish a compact weekly shareholder dispersion JSON snapshot to Cloud Storage.
- **Manual Cloud Run Deploy (Emergency / Bootstrap)**:
  ```bash
  gcloud run deploy stockv --source . --region asia-east1 --project <GCP_PROJECT_ID> --max-instances=1
  ```
