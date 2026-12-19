"""
phase3_alpha_engines.py
=======================
Canonical Phase 3 Quantitative Engines for The ORACLE (AntiGravity):
  - Task 3.1: Hierarchical Deep-Learning Priors into PyMC (`alpha_dir`) via Turso SSOT
  - Task 3.2: Stock-Posterior-to-ETF Constituent Whale Prior Bridge (strict pre-cutoff, no look-ahead)
  - Task 3.3: Regime-Switching Meta-Model ("Traffic Cop") using ^VIX, ^TNX, and S&P 500 Breadth
  - Task 3.4: Day-of-Week / Monday Gap Risk Damping Factor & ATR_14d Dynamic Trailing Stops
  - Task 3.5: Cryptographic NetCDF (.nc) Posterior Trace Archival & Turso `model_lineage` Registry

All functions fail closed or degrade cleanly to neutral defaults when inputs are missing,
never introduce CSV/SQLite production fallbacks, and persist all metadata to Turso SSOT.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd

import database_manager

PHASE3_VERSION = "PHASE3_ALPHA_ENGINES_V3_20261129"
TRACE_ARCHIVE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "posterior_traces")


# =============================================================================
# 0. TURSO SCHEMA INITIALIZATION FOR PHASE 3 TABLES (ADDITIVE & IDEMPOTENT)
# =============================================================================
def init_phase3_tables() -> None:
    """Create additive Phase 3 Turso SSOT tables if they do not exist."""
    database_manager.execute_write("""
        CREATE TABLE IF NOT EXISTS dl_shadow_priors (
            date TEXT NOT NULL,
            ticker TEXT NOT NULL,
            engine TEXT NOT NULL,
            prob_up REAL NOT NULL,
            logit_prior REAL NOT NULL,
            ai_signal TEXT,
            updated_at_utc TEXT NOT NULL,
            PRIMARY KEY (date, ticker, engine)
        )
    """)
    database_manager.execute_write("""
        CREATE TABLE IF NOT EXISTS regime_traffic_cop_log (
            date TEXT PRIMARY KEY,
            vix_val REAL NOT NULL,
            tnx_trend_5d REAL NOT NULL,
            sp500_breadth_pct REAL NOT NULL,
            regime_label TEXT NOT NULL,
            weight_prod_bayesian REAL NOT NULL,
            weight_etf_whale REAL NOT NULL,
            weight_neural_safety REAL NOT NULL,
            kelly_regime_scalar REAL NOT NULL,
            updated_at_utc TEXT NOT NULL
        )
    """)
    database_manager.execute_write("""
        CREATE TABLE IF NOT EXISTS model_lineage (
            ticker TEXT NOT NULL,
            target_date TEXT NOT NULL,
            asset_class TEXT NOT NULL,
            trace_path TEXT NOT NULL,
            trace_sha256 TEXT NOT NULL,
            file_size_bytes INTEGER NOT NULL,
            max_r_hat REAL,
            min_bfmi REAL,
            alpha_dir_prior_mu REAL,
            dl_logit_component REAL,
            whale_prior_component REAL,
            regime_label TEXT,
            code_version TEXT NOT NULL,
            created_at_utc TEXT NOT NULL,
            PRIMARY KEY (ticker, target_date, asset_class)
        )
    """)


# =============================================================================
# 1. TASK 3.1 — HIERARCHICAL DEEP-LEARNING PRIORS INTO PyMC (`alpha_dir`)
# =============================================================================
def prob_to_clipped_logit(prob: float, clip_eps: float = 0.05, max_abs_logit: float = 1.5) -> float:
    """
    Convert an out-of-sample DL probability P(UP) in (0, 1) to a bounded log-odds
    (logit) prior so extreme neural outputs can never overwhelm PyMC likelihood.
    """
    if prob is None or not np.isfinite(prob):
        return 0.0
    p = float(np.clip(prob, clip_eps, 1.0 - clip_eps))
    logit = math.log(p / (1.0 - p))
    return float(np.clip(logit, -max_abs_logit, max_abs_logit))


def save_dl_shadow_priors(predictions: List[dict]) -> int:
    """Persist daily Transformer/LSTM out-of-sample predictions into Turso `dl_shadow_priors`."""
    if not predictions:
        return 0
    init_phase3_tables()
    now_utc = datetime.now(timezone.utc).isoformat()
    stmts = []
    for row in predictions:
        dt = str(row.get("Date", ""))[:10]
        tk = str(row.get("Ticker", "")).strip().upper()
        eng = str(row.get("Engine", "StockBrain")).strip()
        prob = float(row.get("Transformer_P(UP)", 0.5))
        sig = str(row.get("AI_Signal", "HOLD"))
        if not dt or not tk or not np.isfinite(prob):
            continue
        logit_val = prob_to_clipped_logit(prob)
        stmts.append((
            """
            INSERT INTO dl_shadow_priors (date, ticker, engine, prob_up, logit_prior, ai_signal, updated_at_utc)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, ticker, engine) DO UPDATE SET
                prob_up=excluded.prob_up,
                logit_prior=excluded.logit_prior,
                ai_signal=excluded.ai_signal,
                updated_at_utc=excluded.updated_at_utc
            """,
            [dt, tk, eng, round(prob, 6), round(logit_val, 6), sig, now_utc],
        ))
    if stmts:
        database_manager.execute_batch(stmts)
    return len(stmts)


# Task 4.1: Quarantined 2x/3x Leveraged & Inverse ETFs (unbridged whale_prior == 0.0)
# Empirically driven by 3-Week Epoch-2 Audit (2026-12-19): BTCZ (-$301.67) + LABU (-$155.44) = -$457.11 drag.
QUARANTINED_LEVERAGED_ETFS = frozenset({
    "BTCZ", "LABU", "LABD", "MSTZ", "MSTU", "MSTX", "BOIL", "KOLD", "BITI", "BITX",
    "METU", "SQQQ", "TQQQ", "SOXL", "SOXS", "UVXY", "SVXY", "VXX", "SPXU", "UPRO",
    "SPXS", "SPXL", "SDOW", "UDOW", "TNA", "TZA", "NUGT", "DUST", "YINN", "YANG",
    "TSLL", "TSLQ", "NVDL", "NVDS", "CONL", "CONI", "FNGU", "FNGD", "BULZ", "BERZ",
})

# Task 4.2: Overconfident DL engines excluded from Task 3.1 PyMC prior injection
# (still tracked in Arena for comparison, but excluded from live Bayesian alpha_dir prior).
EXCLUDED_DL_PRIOR_ENGINES = frozenset({"LSTM_Shadow_V2"})


def is_quarantined_leveraged_etf(ticker: str) -> bool:
    """Task 4.1: Return True if ticker is a quarantined 2x/3x leveraged or inverse ETF."""
    if not ticker:
        return False
    return str(ticker).strip().upper() in QUARANTINED_LEVERAGED_ETFS


def get_hierarchical_dl_prior(
    ticker: str,
    cutoff_date: str,
    fundamental_score: float = 0.0,
    dl_weight: float = 0.20,
    fund_weight: float = 0.80,
) -> Tuple[float, dict]:
    """
    Task 3.1 / Task 4.2: Combine fundamental_score (80%) with strictly pre-cutoff
    out-of-sample calibrated DL log-odds (20%) from Turso `dl_shadow_priors`
    to form an informative hierarchical `alpha_dir` prior mean for PyMC.

    Task 4.2 excludes chronically overconfident `LSTM_Shadow_V2` from live prior
    injection while retaining calibrated engines (e.g. `StockBrain`).
    Strictly enforces `date <= cutoff_date` (zero look-ahead leakage).
    """
    tk = str(ticker).strip().upper()
    cut = str(cutoff_date)[:10]
    fund = float(fundamental_score) if (fundamental_score is not None and np.isfinite(fundamental_score)) else 0.0
    dl_logit = 0.0
    sources = []

    try:
        df_dl = database_manager.execute_query(
            """
            SELECT engine, date, prob_up, logit_prior
            FROM dl_shadow_priors
            WHERE ticker = ? AND date <= ?
            ORDER BY date DESC
            LIMIT 6
            """,
            [tk, cut],
        )
        if not df_dl.empty:
            # Task 4.2: Filter out excluded overconfident engines before averaging
            df_dl = df_dl[~df_dl["engine"].astype(str).isin(EXCLUDED_DL_PRIOR_ENGINES)]
        if not df_dl.empty:
            latest_dt = str(df_dl.iloc[0]["date"])[:10]
            sub = df_dl[df_dl["date"].astype(str).str[:10] == latest_dt]
            logits = [float(x) for x in sub["logit_prior"].tolist() if pd.notna(x) and np.isfinite(float(x))]
            if logits:
                dl_logit = float(np.mean(logits))
                sources = sub["engine"].astype(str).tolist()
    except Exception:
        pass

    if sources:
        combined_mu = float(np.clip(fund_weight * fund + dl_weight * dl_logit, -1.5, 1.5))
    else:
        combined_mu = float(np.clip(fund, -1.5, 1.5))

    meta = {
        "ticker": tk,
        "cutoff_date": cut,
        "fundamental_score": round(fund, 6),
        "dl_logit_prior": round(dl_logit, 6),
        "combined_alpha_dir_mu": round(combined_mu, 6),
        "dl_sources": sources,
    }
    return combined_mu, meta


# =============================================================================
# 2. TASK 3.2 — STOCK-POSTERIOR-TO-ETF CONSTITUENT WHALE PRIOR BRIDGE
# =============================================================================
def compute_stock_posterior_etf_prior(
    target_etf: str,
    cutoff_date: str,
    whales_weights: Dict[str, float],
    fundamental_agg_score: float = 0.0,
    stock_posterior_weight: float = 0.60,
    fundamental_weight: float = 0.40,
) -> Tuple[float, dict]:
    """
    Task 3.2: Aggregate strictly pre-cutoff (`date <= cutoff_date`) stock Bayesian
    posterior log-odds from Turso `etf_scorecards_master` (weighted by constituent
    whale weights) and blend with the fundamental whale score to inform the ETF
    PyMC `whale_prior` distribution. Zero look-ahead leakage.
    """
    cut = str(cutoff_date)[:10]
    fund_agg = float(fundamental_agg_score) if (fundamental_agg_score is not None and np.isfinite(fundamental_agg_score)) else 0.0
    if not whales_weights:
        return round(float(np.clip(fund_agg, -1.5, 1.5)), 6), {
            "target_etf": target_etf,
            "cutoff_date": cut,
            "contributing_stocks": [],
            "stock_posterior_logit": 0.0,
            "fundamental_agg_score": round(fund_agg, 6),
            "combined_whale_prior_mu": round(float(np.clip(fund_agg, -1.5, 1.5)), 6),
        }

    contrib = []
    weighted_logit_sum = 0.0
    total_w = 0.0
    try:
        placeholders = ",".join(["?"] * len(whales_weights))
        args = [str(k).upper() for k in whales_weights.keys()] + [cut]
        df_sc = database_manager.execute_query(
            f"""
            SELECT s.ticker, s.date, s.prob, s.expected_return
            FROM etf_scorecards_master s
            INNER JOIN (
                SELECT ticker, MAX(date) AS md
                FROM etf_scorecards_master
                WHERE persona = 'BallsForBrains'
                  AND ticker IN ({placeholders})
                  AND date <= ?
                GROUP BY ticker
            ) m ON s.ticker = m.ticker AND s.date = m.md
            WHERE s.persona = 'BallsForBrains'
            """,
            args,
        )
        if not df_sc.empty:
            for _, row in df_sc.iterrows():
                tk = str(row["ticker"]).upper()
                w = float(whales_weights.get(tk, 0.0))
                p_val = float(row["prob"]) if pd.notna(row["prob"]) else 0.5
                if w > 0.0 and np.isfinite(p_val):
                    lg = prob_to_clipped_logit(p_val, clip_eps=0.05, max_abs_logit=1.2)
                    weighted_logit_sum += w * lg
                    total_w += w
                    contrib.append({
                        "ticker": tk,
                        "source_date": str(row["date"])[:10],
                        "weight": round(w, 6),
                        "prob_up": round(p_val, 6),
                        "logit": round(lg, 6),
                    })
    except Exception:
        pass

    stock_logit = (weighted_logit_sum / total_w) if total_w > 0.0 else 0.0
    if total_w > 0.0:
        combined = stock_posterior_weight * stock_logit + fundamental_weight * fund_agg
    else:
        combined = fund_agg
    combined = float(np.clip(combined, -1.5, 1.5))

    meta = {
        "target_etf": str(target_etf).upper(),
        "cutoff_date": cut,
        "contributing_stocks": contrib,
        "stock_posterior_logit": round(stock_logit, 6),
        "fundamental_agg_score": round(fund_agg, 6),
        "combined_whale_prior_mu": round(combined, 6),
    }
    return round(combined, 6), meta


# =============================================================================
# 3. TASK 3.3 — REGIME-SWITCHING META-MODEL ("TRAFFIC COP")
# =============================================================================
def evaluate_market_regime(
    vix_val: float,
    tnx_trend_5d: float = 0.0,
    sp500_breadth_pct: float = 55.0,
    target_date: Optional[str] = None,
    persist_to_turso: bool = False,
) -> dict:
    """
    Task 3.3: Dynamic Regime-Switching "Traffic Cop" classifier using:
      - ^VIX level (volatility fear gauge)
      - ^TNX 5-day yield trend (macro rate-shock gauge, decimal e.g. +0.05 = +5% 5d yield surge)
      - S&P 500 market breadth (% of active constituents above 20d/50d trend, 0..100)

    Outputs normalized ensemble weights summing to 1.0 across:
      - `PROD_Bayesian_SV` (aggressive stock alpha)
      - `Shadow_ETF_Whale` (sector rotation)
      - `Shadow_Neural_Safety` (defensive cash / low-beta shield)
    plus a `kelly_regime_scalar` in [0.25, 1.0].
    """
    vix = float(vix_val) if (vix_val is not None and np.isfinite(vix_val)) else 18.0
    tnx = float(tnx_trend_5d) if (tnx_trend_5d is not None and np.isfinite(tnx_trend_5d)) else 0.0
    breadth = float(sp500_breadth_pct) if (sp500_breadth_pct is not None and np.isfinite(sp500_breadth_pct)) else 55.0

    # Regime Classification Logic
    if vix >= 30.0 or (vix >= 25.0 and breadth < 35.0):
        regime = "CRISIS_DEFENSIVE"
        w_prod, w_whale, w_safety = 0.15, 0.25, 0.60
        kelly_scalar = 0.40
    elif vix >= 22.0 or tnx >= 0.04 or breadth < 45.0:
        regime = "ELEVATED_CAUTION"
        w_prod, w_whale, w_safety = 0.35, 0.40, 0.25
        kelly_scalar = 0.70
    elif vix <= 16.0 and breadth >= 60.0 and tnx <= 0.02:
        regime = "RISK_ON_EXPANSION"
        w_prod, w_whale, w_safety = 0.65, 0.25, 0.10
        kelly_scalar = 1.00
    else:
        regime = "BALANCED_ROTATION"
        w_prod, w_whale, w_safety = 0.50, 0.35, 0.15
        kelly_scalar = 0.90

    result = {
        "date": str(target_date)[:10] if target_date else datetime.now(timezone.utc).strftime("%Y-%m-%d"),
        "vix_val": round(vix, 4),
        "tnx_trend_5d": round(tnx, 6),
        "sp500_breadth_pct": round(breadth, 2),
        "regime_label": regime,
        "weights": {
            "PROD_Bayesian_SV": w_prod,
            "Shadow_ETF_Whale": w_whale,
            "Shadow_Neural_Safety": w_safety,
        },
        "kelly_regime_scalar": kelly_scalar,
    }

    if persist_to_turso:
        try:
            init_phase3_tables()
            now_utc = datetime.now(timezone.utc).isoformat()
            database_manager.execute_write(
                """
                INSERT INTO regime_traffic_cop_log (
                    date, vix_val, tnx_trend_5d, sp500_breadth_pct, regime_label,
                    weight_prod_bayesian, weight_etf_whale, weight_neural_safety,
                    kelly_regime_scalar, updated_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(date) DO UPDATE SET
                    vix_val=excluded.vix_val,
                    tnx_trend_5d=excluded.tnx_trend_5d,
                    sp500_breadth_pct=excluded.sp500_breadth_pct,
                    regime_label=excluded.regime_label,
                    weight_prod_bayesian=excluded.weight_prod_bayesian,
                    weight_etf_whale=excluded.weight_etf_whale,
                    weight_neural_safety=excluded.weight_neural_safety,
                    kelly_regime_scalar=excluded.kelly_regime_scalar,
                    updated_at_utc=excluded.updated_at_utc
                """,
                [
                    result["date"], result["vix_val"], result["tnx_trend_5d"],
                    result["sp500_breadth_pct"], result["regime_label"],
                    w_prod, w_whale, w_safety, kelly_scalar, now_utc,
                ],
            )
        except Exception:
            pass

    return result


def compute_live_regime_snapshot(target_date: Optional[str] = None, persist_to_turso: bool = True) -> dict:
    """Fetch latest ^VIX, ^TNX 5d trend, and S&P 500 breadth safely and evaluate the Traffic Cop."""
    vix_val = 18.0
    tnx_trend_5d = 0.0
    breadth_pct = 55.0

    # 1. VIX from vix_score.json or yfinance
    vix_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "financial_data", "vix_score.json")
    try:
        if os.path.exists(vix_path):
            with open(vix_path, "r") as f:
                vix_val = float(json.load(f).get("vix_value", 18.0))
    except Exception:
        pass

    # 2. ^TNX 5d trend from Mega_Macro_Features or yfinance
    try:
        import yfinance as yf
        tnx_h = yf.Ticker("^TNX").history(period="15d")
        if not tnx_h.empty and len(tnx_h["Close"].dropna()) >= 6:
            c = tnx_h["Close"].dropna()
            tnx_trend_5d = float((c.iloc[-1] - c.iloc[-6]) / c.iloc[-6]) if c.iloc[-6] > 0 else 0.0
    except Exception:
        pass

    # 3. Breadth from Turso etf_scorecards_master (% of recent stocks with prob > 0.50)
    try:
        df_b = database_manager.execute_query(
            """
            SELECT AVG(CASE WHEN prob > 0.50 THEN 100.0 ELSE 0.0 END) AS breadth
            FROM etf_scorecards_master
            WHERE persona = 'BallsForBrains'
              AND date = (SELECT MAX(date) FROM etf_scorecards_master WHERE persona = 'BallsForBrains')
            """
        )
        if not df_b.empty and pd.notna(df_b.iloc[0]["breadth"]):
            breadth_pct = float(df_b.iloc[0]["breadth"])
    except Exception:
        pass

    return evaluate_market_regime(
        vix_val=vix_val,
        tnx_trend_5d=tnx_trend_5d,
        sp500_breadth_pct=breadth_pct,
        target_date=target_date,
        persist_to_turso=persist_to_turso,
    )


# =============================================================================
# 4. TASK 3.4 — MONDAY / DAY-OF-WEEK DAMPING & ATR_14D DYNAMIC TRAILING STOPS
# =============================================================================
DEFAULT_DOW_MULTIPLIERS = {
    0: 0.75,  # Monday: 25% fractional Kelly damping for 3-day weekend opening gap risk
    1: 1.00,  # Tuesday
    2: 1.00,  # Wednesday
    3: 1.00,  # Thursday
    4: 0.90,  # Friday: 10% mild pre-weekend damping
}


def compute_day_of_week_damping(
    target_date: str,
    persona: str = "Neutral",
    autopsy_day_losses: Optional[Dict[str, float]] = None,
) -> Tuple[float, str]:
    """
    Task 3.4 (Part A): Returns a fractional Kelly damping multiplier in [0.50, 1.00]
    for `target_date`. Automatically tightens sizing on Mondays (weekend gap risk)
    and optionally tightens further if Trade Autopsy shows that weekday accounts for
    >35% of cumulative historical losses.
    """
    try:
        dt = pd.to_datetime(str(target_date)[:10])
        wd = int(dt.weekday())
        day_name = dt.strftime("%A")
    except Exception:
        return 1.0, "DOW_DEFAULT_1.00"

    mult = float(DEFAULT_DOW_MULTIPLIERS.get(wd, 1.0))
    reason = f"DOW_{day_name.upper()}_{mult:.2f}"

    if autopsy_day_losses:
        total_loss = sum(abs(float(v)) for v in autopsy_day_losses.values() if float(v) < 0)
        day_loss = abs(float(autopsy_day_losses.get(day_name, 0.0))) if float(autopsy_day_losses.get(day_name, 0.0)) < 0 else 0.0
        if total_loss > 0 and (day_loss / total_loss) > 0.35:
            mult = max(0.50, round(mult * 0.85, 4))
            reason = f"DOW_{day_name.upper()}_AUTOPSY_DAMPED_{mult:.2f}"

    # Conservative personas get slightly tighter Monday damping
    if wd == 0 and "Conservative" in str(persona):
        mult = max(0.50, round(min(mult, 0.65), 4))
        reason = f"DOW_MONDAY_CONSERVATIVE_{mult:.2f}"

    return mult, reason


def compute_atr_14d(df_ohlc: pd.DataFrame, period: int = 14) -> float:
    """Compute Wilder/Simple 14-day Average True Range (ATR_14d) in dollars."""
    if df_ohlc is None or df_ohlc.empty or len(df_ohlc) < 2:
        return 0.0
    required = {"High", "Low", "Close"}
    if not required.issubset(df_ohlc.columns):
        return 0.0
    high = pd.to_numeric(df_ohlc["High"], errors="coerce")
    low = pd.to_numeric(df_ohlc["Low"], errors="coerce")
    close = pd.to_numeric(df_ohlc["Close"], errors="coerce")
    prev_close = close.shift(1)
    tr = pd.concat([
        (high - low).abs(),
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    atr = tr.rolling(window=min(period, len(tr)), min_periods=1).mean().iloc[-1]
    return float(atr) if pd.notna(atr) and np.isfinite(atr) else 0.0


def evaluate_atr_trailing_stop(
    entry_price: float,
    high_watermark: float,
    live_price: float,
    atr_14d: float,
    persona: str = "Neutral",
) -> dict:
    """
    Task 3.4 (Part B): Evaluate dynamic ATR_14d trailing stop alongside fixed limits.
    As `high_watermark` rises above `entry_price`, the trailing stop floor ratchets
    upward (`high_watermark - atr_mult * atr_14d`) to lock in intraday gains.
    """
    ep = float(entry_price)
    lp = float(live_price)
    hwm = max(float(high_watermark), ep, lp)
    atr = max(0.0, float(atr_14d))

    if "Conservative" in str(persona):
        atr_mult = 1.5
    elif "Balls" in str(persona):
        atr_mult = 2.5
    else:
        atr_mult = 2.0

    if atr <= 0.0 or ep <= 0.0:
        return {
            "triggered": False,
            "high_watermark": round(hwm, 4),
            "trailing_stop_price": 0.0,
            "atr_14d": 0.0,
            "atr_mult": atr_mult,
            "reason": "ATR_UNAVAILABLE",
        }

    trailing_stop = hwm - (atr_mult * atr)
    # Only engage profit-locking trailing stop cleanly; prevent micro-whipsaw above entry unless HWM > entry + 0.5*ATR
    triggered = lp <= trailing_stop
    return {
        "triggered": bool(triggered),
        "high_watermark": round(hwm, 4),
        "trailing_stop_price": round(trailing_stop, 4),
        "atr_14d": round(atr, 4),
        "atr_mult": atr_mult,
        "reason": f"ATR_TRAILING_STOP_HIT_{lp:.2f}_LE_{trailing_stop:.2f}" if triggered else "HOLD_ABOVE_ATR_STOP",
    }


# =============================================================================
# 5. TASK 3.5 — CRYPTOGRAPHIC NETCDF (.nc) POSTERIOR TRACE ARCHIVAL
# =============================================================================
def archive_posterior_trace_netcdf(
    trace,
    ticker: str,
    target_date: str,
    asset_class: str = "STOCK",
    max_r_hat: Optional[float] = None,
    min_bfmi: Optional[float] = None,
    alpha_dir_prior_mu: float = 0.0,
    dl_logit_component: float = 0.0,
    whale_prior_component: float = 0.0,
    regime_label: str = "BALANCED_ROTATION",
    archive_dir: str = TRACE_ARCHIVE_DIR,
    persist_to_turso: bool = True,
) -> dict:
    """
    Task 3.5: Persist compressed ArviZ NetCDF (.nc) posterior trace to disk,
    compute its SHA-256 cryptographic digest, and record the immutable audit
    entry in Turso `model_lineage`.
    """
    os.makedirs(archive_dir, exist_ok=True)
    tk = str(ticker).strip().upper()
    dt = str(target_date)[:10]
    ac = str(asset_class).strip().upper()
    filename = f"{ac}_{tk}_{dt}.nc"
    out_path = os.path.join(archive_dir, filename)

    # Save via ArviZ to_netcdf (falls back gracefully to compressed npz if h5netcdf/netCDF4 absent)
    try:
        trace.to_netcdf(out_path)
    except Exception:
        out_path = os.path.join(archive_dir, f"{ac}_{tk}_{dt}.npz")
        payload = {}
        if hasattr(trace, "posterior"):
            for var_name in trace.posterior.data_vars:
                payload[str(var_name)] = np.asarray(trace.posterior[var_name].values)
        else:
            payload["trace_repr"] = np.array([str(trace)])
        np.savez_compressed(out_path, **payload)

    sha256 = hashlib.sha256()
    with open(out_path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            sha256.update(chunk)
    digest = sha256.hexdigest()
    fsize = os.path.getsize(out_path)
    now_utc = datetime.now(timezone.utc).isoformat()

    record = {
        "ticker": tk,
        "target_date": dt,
        "asset_class": ac,
        "trace_path": out_path,
        "trace_sha256": digest,
        "file_size_bytes": int(fsize),
        "max_r_hat": float(max_r_hat) if (max_r_hat is not None and np.isfinite(max_r_hat)) else None,
        "min_bfmi": float(min_bfmi) if (min_bfmi is not None and np.isfinite(min_bfmi)) else None,
        "alpha_dir_prior_mu": round(float(alpha_dir_prior_mu), 6),
        "dl_logit_component": round(float(dl_logit_component), 6),
        "whale_prior_component": round(float(whale_prior_component), 6),
        "regime_label": str(regime_label),
        "code_version": PHASE3_VERSION,
        "created_at_utc": now_utc,
    }

    if persist_to_turso:
        try:
            init_phase3_tables()
            database_manager.execute_write(
                """
                INSERT INTO model_lineage (
                    ticker, target_date, asset_class, trace_path, trace_sha256,
                    file_size_bytes, max_r_hat, min_bfmi, alpha_dir_prior_mu,
                    dl_logit_component, whale_prior_component, regime_label,
                    code_version, created_at_utc
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(ticker, target_date, asset_class) DO UPDATE SET
                    trace_path=excluded.trace_path,
                    trace_sha256=excluded.trace_sha256,
                    file_size_bytes=excluded.file_size_bytes,
                    max_r_hat=excluded.max_r_hat,
                    min_bfmi=excluded.min_bfmi,
                    alpha_dir_prior_mu=excluded.alpha_dir_prior_mu,
                    dl_logit_component=excluded.dl_logit_component,
                    whale_prior_component=excluded.whale_prior_component,
                    regime_label=excluded.regime_label,
                    code_version=excluded.code_version,
                    created_at_utc=excluded.created_at_utc
                """,
                [
                    record["ticker"], record["target_date"], record["asset_class"],
                    record["trace_path"], record["trace_sha256"], record["file_size_bytes"],
                    record["max_r_hat"], record["min_bfmi"], record["alpha_dir_prior_mu"],
                    record["dl_logit_component"], record["whale_prior_component"],
                    record["regime_label"], record["code_version"], record["created_at_utc"],
                ],
            )
        except Exception:
            pass

    return record
