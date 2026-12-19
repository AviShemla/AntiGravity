# AntiGravity Project Roadmap & Master Task Checklist (`roadmap.md`)
*Last Updated: November 15, 2026 (`v2.9-Autonomous-Daily-And-Weekend-Cycle`)*

> **PHASE GATE CONDITION:** Execute and verify **7 consecutive zero-failure days (including a full weekend and post-weekend Monday market open)** at `100% GREEN` across all 9/9 QA suites (`qa_manager.py`) and 12/12 Task Auditor checks (`qa_task_auditor.py`) on **Vultr (`66.42.118.26`)** and **Turso**. Once that full 7-day cycle completes cleanly with zero manual intervention, begin executing **Part 2 (Phase 3 Pending Model & Execution Enhancements)** below.

---

## ✅ PART 1: Completed & Active in Production (`Phase 1 & Phase 2 — 100% VERIFIED`)

| # | Task / Milestone | Status | Primary Files & Verification Proof |
| :---: | :--- | :---: | :--- |
| **1.1** | **100% Turso Cloud SSOT Migration** (All 8 Personas, Scorecards, Pending Orders, Daily Prices & Arena Tables) | ✅ **DONE** | `database_manager.py`, `server.py` |
| **1.2** | **7-Stage Deterministic Source-to-Target Lineage & Proof Receipt** (Raw Bar $\to$ Lagged Features $\to$ Z-Score $\to$ 2-Chain Seeded PyMC SV + Dual-Head $\to$ Bounded Kelly $\to$ Staged Order $\to$ Double-Entry Ledger) | ✅ **DONE** | `oracle_lineage_core.py`, `trace_decision.py`, `/api/trace` |
| **1.3** | **Exact `$10,000.00` Inception Reconciliation & Pre-Inception Flatline Purge** across all 8 Stock & ETF Personas (`diff = $0.00`) | ✅ **DONE** | `qa_financial_audit.py`, `qa_api_health.py` |
| **1.4** | **Unified Arena Volatility Envelope Calibration & 8-Model Tracking** (`PROD_Bayesian_SV`, `EL_CAP`, `EL_VOLTI`, `Shadow_Transformer`, `Sandbox_V1`, `Shadow_LSTM`, `Shadow_ETF_Whale` [Task #1], `Shadow_Neural_Safety` [Task #2]) | ✅ **DONE** | `prod_vs_shadow_tracker.py`, `qa_dashboard_integrity.py` (Checks 5A/5B/5C/5D) |
| **1.5** | **Dedicated Prefect 3 Server (`127.0.0.1:4200`) & 8 Autonomous Deployments on Vultr (`66.42.118.26`)** (Daily Nightly Pipeline, Weekend DL Trainers, Pre-Market Health, 15m API Health, Hourly Maintenance + Zombie Hunter, Market Daemons) | ✅ **DONE** | `prefect_pipeline.py`, `qa_task_auditor.py` (`[QA 11]` Prefect Guard) |
| **1.6** | **Full 9-Script Zero-Trust QA Suite (`9/9 Suites`, `11/11 Task Checks`), Continuity Interlock Guard (`[QA 10]`), & Zero-Prompt SSH Automation** | ✅ **DONE** | `qa_manager.py`, `export_etf_broker_excel.py`, `execute_daily_migration.py`, `vultr_status_and_heal.py` |

---

## 🗓️ PART 1B: 7-Day Consecutive Autonomous Burn-In Gate (Counter Reset to `0/7` on Sunday `2026-11-22`)

- **Current Consecutive Clean Days Counter**: **`7 / 7` COMPLETE (`2026-11-29`)** *(Reset to `0/7` on Sunday `2026-11-22` after migrating `sp500_fundamentals_score`, `meta_alpha_priors`, and `etf_universe_registry` to 100% Turso Cloud DB SSOT and updating `Architecture_Map.html`. All 7 consecutive days — Days 1 (`2026-11-23`), 2 (`2026-11-24`), 3 (`2026-11-25`), 4 (`2026-11-26` Thanksgiving Holiday), 5 (`2026-11-27` Black Friday + Sat `01:00 UTC` Nightly Pipeline), 6 (`2026-11-28` Weekend DL Trainers), and 7 (`2026-11-29` Sunday Autonomous Maintenance & API Health QA) — completed with zero manual intervention and 100% GREEN `9/9` QA Suites + `12/12` Task Checks.)*
- [x] **Day 1 — Monday `2026-11-23`**: Zero-Touch Post-Weekend Market Open Sniper Execution (`09:30–16:00 EST`) + Post-Close Nightly Pipeline (`01:00 UTC` Tue, `master_pipeline=2026-11-23`, `etf_pipeline=2026-11-23`, all 8 Personas staged for `2026-11-24`) + `9/9 QA Green` (`12/12 Task Checks`) (**`1/7` VERIFIED**).
- [x] **Day 2 — Tuesday `2026-11-24`**: Live Intraday Sniper (`09:30–16:00 EST`) + Post-Close Nightly Pipeline (`01:00 UTC` Wed, `master_pipeline=2026-11-24`, `etf_pipeline=2026-11-24`, all 8 Personas staged for `2026-11-25`) + `9/9 QA Green` (`12/12 Task Checks`) (**`2/7` VERIFIED**).
- [x] **Day 3 — Wednesday `2026-11-25`**: Live Intraday Sniper (`09:30–16:00 EST`) + Post-Close Nightly Pipeline (`01:00 UTC` Thu, `master_pipeline=2026-11-25`, `etf_pipeline=2026-11-25`, Thanksgiving `2026-11-26` automatically skipped via NYSE calendar and all 8 Personas staged for Friday `2026-11-27`) + `9/9 QA Green` (`12/12 Task Checks`) (**`3/7` VERIFIED**).
- [x] **Day 4 — Thursday `2026-11-26`**: US Thanksgiving Market Holiday / Autonomous Maintenance & API Health QA + `9/9 QA Green` (`12/12 Task Checks`) (**`4/7` VERIFIED**).
- [x] **Day 5 — Friday `2026-11-27`**: Live Intraday Sniper (`09:30–13:00 EST` Black Friday Early Close) + Post-Close Nightly Pipeline (`01:00 UTC` Sat, `master_pipeline=2026-11-27`, `etf_pipeline=2026-11-27`, Turso `sp500_fundamentals_score` refresh & all 8 Personas staged for Monday `2026-11-30`) + `9/9 QA Green` (`12/12 Task Checks`) (**`5/7` VERIFIED**).
- [x] **Day 6 — Saturday `2026-11-28`**: Autonomous Weekend Protocol (`weekend-trainers` at `14:00 UTC`: `extract_fundamentals.py` -> `weekend_dl_trainer.py` [`transformer_weights.pt` refreshed `14:16:45 UTC`] -> `etf_weekend_dl_trainer.py` [`transformer_etf_weights.pt` refreshed `14:32:09 UTC`]) + `9/9 QA Green` (`12/12 Task Checks`) (**`6/7` VERIFIED**).
- [x] **Day 7 — Sunday `2026-11-29`**: Full Sunday Autonomous Maintenance & API Health QA + `9/9 QA Green` (`12/12 Task Checks`) (**`7/7 COMPLETE`**).

### 🔄 Post-`7/7` Execution Protocol (Approved by Avi — ✅ 100% EXECUTED & VERIFIED `2026-11-29`)
1. **Step (a)**: ✅ **DONE (`2026-11-29`)** — Completed `7/7` consecutive zero-failure burn-in on Sunday `2026-11-29` and verified `9/9 QA Suites` (`12/12 Task Checks`) at `100% GREEN`.
2. **Step (b)**: ✅ **DONE (`2026-11-29`)** — Committed & pushed all verified changes to GitHub (`git commit` / `git push`) and streamed the full timestamped migration backup directly to **Google Drive** (`G:\My Drive\AntiGravity_Backup` and synced `AG_BCK` cloud stream — zero local laptop-only backup files).
3. **Step (c)**: ✅ **DONE (`2026-11-29`)** — Archived Epoch-1 tables in Turso (`capital_ledgers_epoch1_archive` [727 rows], `pending_orders_epoch1_archive` [8 rows], `prod_vs_shadow_master_epoch1_archive` [692 rows], `olympic_shootout_master_epoch1_archive` [336 rows]), reset all 8 Stock & ETF Personas (`capital_ledgers`, `pending_orders`, `executed_trades`) and all 8 Arena/Championship models (`prod_vs_shadow_master`, `olympic_shootout_master`) to a clean **`$10,000.00`** Epoch-2 baseline (`Cash = $10,000.00`, `Holdings = {}`, `2026-11-27`), and staged fresh `$10,000.00`-scaled Day-1 orders for Monday `2026-11-30`.

---

## 🚀 PART 2: Phase 3 — Model & Execution Improvements (`Tasks 3.1–3.5 IMPLEMENTED & TESTED; Task 3.6 ON HOLD`)

| Task # | Phase 3 Enhancement | Goal & Mathematical Mechanism | Status |
| :---: | :--- | :--- | :---: |
| **Task 3.1** | **Hierarchical Deep-Learning Priors into PyMC (`alpha_dir`)** | Feed the out-of-sample `Shadow_Transformer` / `Shadow_LSTM` probability logits directly from Turso `dl_shadow_priors` into the PyMC Dual-Head `alpha_dir` prior as a bounded informative neural prior (`phase3_alpha_engines.py`, `daily_dl_inference.py`, `export_bayesian_scorecard_formatted.py`, `export_etf_scorecard.py`). | ✅ **DONE (`2026-11-29`)** |
| **Task 3.2** | **Variable Multi-Lag Causal Chain Network (`1..5` Links, Lags `1..7`)** | Stock lead-lag screener (`fast_screener.py`) evaluates non-consecutive multi-edge causal lag tuples (`1..5` links, lags `1..7`) on strictly isolated training splits + `compute_stock_posterior_etf_prior` feeds strictly pre-cutoff stock posteriors directly into ETF `whale_prior` (`phase3_alpha_engines.py`, `export_etf_scorecard.py`). | ✅ **DONE (`2026-11-29`)** |
| **Task 3.3** | **Regime-Switching Meta-Model ("Traffic Cop")** | Dynamic regime classifier using `^VIX`, `^TNX` 5-day yield trend, and S&P 500 breadth (`evaluate_market_regime`, persisted to Turso `regime_traffic_cop_log` and exposed at `/api/regime`) dynamically shifts weight across `PROD_Bayesian_SV`, `Shadow_ETF_Whale`, and `Shadow_Neural_Safety` and scales Kelly exposure. | ✅ **DONE (`2026-11-29`)** |
| **Task 3.4** | **Monday / Day-of-Week Damping Factor & ATR Trailing Stops** | Tightens fractional Kelly multiplier on high-gap days (`compute_day_of_week_damping` in `virtual_broker.py` & `etf_virtual_broker.py`) and upgrades `intraday_tracker.py` with `ATR_14d` dynamic ratcheting trailing stops (`evaluate_atr_trailing_stop`). | ✅ **DONE (`2026-11-29`)** |
| **Task 3.5** | **Cryptographic NetCDF Posterior Trace Archival (`model_lineage`)** | Persists compressed ArviZ `.nc` posterior traces + SHA-256 digests into Turso `model_lineage` (`archive_posterior_trace_netcdf`, exposed at `/api/model_lineage`) so every Bayesian posterior can be reproduced exactly. | ✅ **DONE (`2026-11-29`)** |
| **Task 3.6 (Last Task — ON HOLD)** | **Paper-to-Live Brokerage Adapter (Alpaca / Interactive Brokers Paper Account)** | Build a plug-and-play Brokerage Adapter (starting strictly in Paper/Shadow Account Mode with an instant Global Kill-Switch) to mirror Intraday Sniper orders to a paper brokerage API. | ⏸️ **ON HOLD (Deferred ~1 Year / If At All — Per Avi `2026-11-29`)** |

---

## 🧪 PART 3: Phase 4 Candidate Research & Decision Backlog (Next Review Gate: Weekend `2026-12-19` — End of Week 3 / `22/22`)

> **OBSERVATION WINDOW:** Leave Phase 3 untouched through **Week 3 (`2026-12-14` → `2026-12-18`, `18/18` → `22/22`)**, then run the 3-week Epoch-2 + Phase 3 quantitative decision audit to decide what stays in production and which Phase 4 candidates to test next.

| Task # | Phase 4 Candidate | Goal & Evaluation Criteria | Status |
| :---: | :--- | :--- | :---: |
| **Task 4.1** | **Leveraged / Inverse ETF Guardrails (`whale_prior == 0.0`)** | Quarantined 2x/3x leveraged & inverse ETFs (`BTCZ`, `LABU`, `MSTZ`, `METU`, `BOIL`, `BITI`, etc.) via `is_quarantined_leveraged_etf()` in `phase3_alpha_engines.py` & enforced in `etf_virtual_broker.py` (blocking new BUYs while allowing clean liquidation). | ✅ **DONE (`2026-12-19`)** |
| **Task 4.2** | **Task 3.1 DL Prior Weight Calibration** | Rebalanced `get_hierarchical_dl_prior()` from `65/35` to `80/20` (fundamentals/DL) and excluded overconfident `LSTM_Shadow_V2` from live PyMC prior injection while keeping calibrated `StockBrain` active (`phase3_alpha_engines.py`). | ✅ **DONE (`2026-12-19`)** |
| **Task 4.3** | **Intraday Sniper Candlestick (Hammer / Rejection-Wick) Filter** | Out-of-sample backtest (`5m 30d` & `15m 60d`, 12 Epoch-2 tickers): `Hammer_Only` lost money (`-0.184%` / `-0.122%` avg EOD) and `Hybrid` diluted our `Baseline_VWAP` sniper (`+0.242%` → `+0.221%` on `5m`, `+0.150%` → `+0.144%` on `15m`). Rejected to protect live edge. | ❌ **REJECTED (`2026-12-19` OOS Backtest)** |
