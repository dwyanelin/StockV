# StockV Roadmap

High-level milestone index and release status tracker for **StockV**. Detailed functional behavior, domain formulas, and acceptance criteria live in each version's specification under `docs/`.

## Milestone Overview

| Version | Status | Summary | Specification |
| :--- | :--- | :--- | :--- |
| **v2.2** | `Completed` | Post-market Taiwan full-market ranking & discovery chain (22 merged TWSE+TPEx ordinary-stock leaderboards across price/volume movers with exact tick-size limit tiering, institutional & TDCC whale chips, and margin/fundamentals, interactive 1-tap Ranking Hub, and context-aware `#`/`T`/`F` drill-down) | [docs/v2.2-spec.md](docs/v2.2-spec.md) *(Latest Active)* |
| **v2.1** | `Completed` | Enterprise quality metrics (`ROE`, `EV/EBITDA`), weekly TDCC whale dispersion, FinMind FIFO margin cost & maintenance ratio, full 380+ TAIFEX futures catalog, DM disambiguation card, `MessageAction` buttons, GCS 7-day chart hosting, and baseline-interpolated intraday lines | [docs/v2.1-spec.md](docs/v2.1-spec.md) |
| **v2.0** | `Completed` | Multi-asset suite (`#`, `KW`/`KM`, `D`, `F`, `P外匯`, OTC & market `T`), cross-asset aliases, core TAIFEX day/night & US index futures, Taiwan `13:30` closing auction capture, atomic rate-limit & tiered cache guardrails, `>= 90%` branch coverage gate, and keyless OIDC Cloud Run CD | [docs/v2.0-spec.md](docs/v2.0-spec.md) |
| **v1.0** | `Completed` | Stateless FastAPI LINE bot on Cloud Run with `P` / `K` / `T` / `help`, TWSE/TPEx/ESB Chinese stock directory, daily close backfill, dark-mode Flex cards, 1-on-1 loading cue, and TradingView-style CJK charts | [docs/v1.0-spec.md](docs/v1.0-spec.md) |

---

## Milestone Highlights

### v2.2 — Post-Market Taiwan Full-Market Ranking & Discovery Suite (`Completed` — Current)
- **22 Merged TWSE + TPEx Ordinary-Stock Leaderboards (`R` / `排行`)**: Zero-DB post-market ranking engine (`app/stock/rankings.py`) spanning 3 pillars — **Price/Volume Movers** (`高價股`, `成交值`, `成交量`, `漲幅`/`跌幅` with exact TWSE/TPEx tick-size `漲停`/`跌停` tiering tied by trade value, `漲價`/`跌價` in NTD, `強勢吸金`/`弱勢殺盤`), **Institutional & TDCC Whale Chips** (`外資`/`投信`/`自營商`買賣超, `集保大戶週增`/`週減`), and **Margin & Fundamentals** (`融資增`, `券資比`, `高殖利率`, `低本益比`, `月營收年增`) — strictly filtered to 4-digit ordinary stocks with noise thresholds.
- **Interactive Discovery-to-Drill-Down Loop**: Instant `ranking_hub_card` (`排行`/`榜`, zero cooldown cost) and Top-10 `ranking_card` with `市`/`櫃` badges, data freshness stamps, paired-board footer switchers, and context-aware 1-tap row actions (`#` for movers, `T` for chips/whales, `F` for margin/fundamentals).
- **Collision-Free Parsing & Partial-Load Guard**: Strict allowlist matching (`R<stem>`, `榜<stem>`, and exact Chinese phrases) prevents US ticker (`R`/`ROKU`) or group-chat false positives; partial exchange failures display a delay footnote and bypass the `600s` `ResponseCache`.

### v2.1 — Deep Chip/Margin Analytics, Full TAIFEX Catalog & Persistent Charts (`Completed`)
- **Institutional & Whale Chip Analytics (`T`)**: Offline weekly TDCC open-data CSV pipeline via Taiwan-egress (`asia-east1`) Cloud Build into compact Cloud Storage JSON, enriching `T` cards with `1,000+` lot and `400+` lot whale ratios, total shareholder count, and week-over-week deltas.
- **Enterprise Quality & Retail Margin Cost (`F`)**: Parallel `3.5s`-budget Yahoo `.info` (`ROE (TTM)`, `EV/EBITDA` with `Financial Services` `金融不適用` guard, Market Cap) and FinMind 180-day VWAP FIFO margin buyer cost, unrealized PnL %, estimated maintenance ratio (`60%` TWSE / `50%` TPEx), and quota utilization.
- **Full 380+ TAIFEX Catalog & Zero-Side-Effect Naming**: Dynamic 8-category TAIFEX catalog (`日盤`/`夜盤`), 5-stage collision-free symbol resolver, globally unique corporate-suffix/prefix short names (`prefix_counts == 1`), and 1-tap 1-on-1 DM `disambiguation_card`.
- **Group Transparency, Persistent Charts & Visual Precision**: Public `MessageAction` card buttons (with legacy `PostbackEvent` support), dual-mode GCS chart PNG hosting (7-day lifecycle + `/tmp` fallback), and exact linear crossing interpolation (`split_line_at_ref`) on intraday charts.

### v2.0 — Cross-Asset Suite, Free-Tier Guardrails & Keyless CI/CD (`Completed`)
- **Expanded Command & Asset Suite**: Added `#` quick quote (plus prefix-free 1-on-1 DM queries), `KW`/`KM` multi-timeframe candlesticks, `D` 10-year dividend policy & trailing yield, `F` TW/US fundamentals, TPEx OTC & TWSE market-wide `T`, `P外匯` FX overview, indices/crypto/commodities/FX aliases, core TAIFEX (`TXF`/`MXF`/`TMF`) & US (`NQ`/`ES`/`YM`) index futures, and `13:30` Taiwan closing auction bar preservation.
- **Operational Resilience & Automation**: Added thread-safe `RateLimiter` (`4s` user, `30s` group, `1,500`/day Taiwan-time cap), tiered `ResponseCache` (`10s` / `30s` / `600s`), `6s` split TWSE/TPEx fundamentals budgets with partial-cache protection, Ruff + `>= 90%` per-file branch coverage CI, and path-filtered keyless WIF OIDC Cloud Run CD.

### v1.0 — Core LINE Stock Chart Bot (`Completed`)
- **Foundational Bot & Visual Identity**: Delivered `POST /webhook` signature-verified LINE bot with `P` (intraday), `K` (6-month daily candlestick with `MA5`/`20`/`60`), `T` (TWSE `T86` + `MI_QFIIS`), `help` / `指令`, TWSE/TPEx/ESB Chinese stock lookup, Yahoo `NaN` close backfill, dark-mode Flex cards, and Noto Sans CJK charts.

---

## Future Backlog (`Planned` — Unscheduled)

Candidate enhancements that preserve StockV's **Stateless, Zero-DB, Free-Reply** architecture ([AGENTS.md](AGENTS.md)):
- **Stateless LINE Rich Menu**: Persistent 1-tap bottom tray for market overview (`P台股`, `T台股`, `P外匯`, `#台指期`, `help`) in 1-on-1 chats.
- **TAIFEX Institutional Futures Positioning**: Post-market institutional net open-interest summary for major Taiwan index futures using official TAIFEX open data.

> **Architectural Note**: Stateful capabilities such as per-user watchlists or scheduled price alerts require persistent storage and paid LINE `push_message` quota, and remain intentionally out of scope unless explicitly approved by the Product Owner.
