"""
sync_yahoo_daily_prices.py
==========================
Persists raw Yahoo Finance daily OHLCV bars into Turso `yahoo_daily_prices`
so Stage 1 & Stage 7 of `trace_decision.py` (7-Stage Source-to-Target Lineage)
and `daily_dashboard_qa_watchdog.py` are always 100% backed by live Turso bars.

Usage:
  python sync_yahoo_daily_prices.py                # Sync last 10 trading days (nightly)
  python sync_yahoo_daily_prices.py --start 2026-10-29  # Backfill from start date
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from typing import List, Set

import numpy as np
import pandas as pd
import yfinance as yf

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import database_manager


def _get_table_columns() -> List[str]:
    df = database_manager.execute_query("PRAGMA table_info(yahoo_daily_prices)")
    if df.empty or "name" not in df.columns:
        return ["date", "ticker", "open", "high", "low", "close", "volume"]
    return [str(c).strip().lower() for c in df["name"].tolist()]


def _collect_active_tickers() -> List[str]:
    tickers: Set[str] = {"SPY", "QQQ", "IWM", "^VIX", "^TNX"}

    for sql in [
        "SELECT DISTINCT ticker FROM model_lineage",
        "SELECT DISTINCT ticker FROM feature_lineage_audit WHERE target_date >= '2026-10-29'",
        "SELECT DISTINCT ticker FROM dl_shadow_priors WHERE date >= '2026-10-29'",
    ]:
        try:
            df = database_manager.execute_query(sql)
            if not df.empty and "ticker" in df.columns:
                for t in df["ticker"].dropna().astype(str):
                    t = t.strip().upper()
                    if t:
                        tickers.add(t)
        except Exception:
            pass

    for sql, col in [
        ("SELECT holdings_json, daily_pnl_json FROM capital_ledgers WHERE date >= '2026-10-29'", None),
        ("SELECT target_holdings_json FROM pending_orders", "target_holdings_json"),
    ]:
        try:
            df = database_manager.execute_query(sql)
            if not df.empty:
                for _, row in df.iterrows():
                    for c in ([col] if col else ["holdings_json", "daily_pnl_json"]):
                        raw = row.get(c)
                        if raw:
                            try:
                                d = json.loads(raw)
                                if isinstance(d, dict):
                                    for k in d.keys():
                                        k = str(k).strip().upper()
                                        if k:
                                            tickers.add(k)
                            except Exception:
                                pass
        except Exception:
            pass

    return sorted(tickers)


def sync_yahoo_daily_prices(start_date: str | None = None, lookback_days: int = 10) -> int:
    cols = _get_table_columns()
    print(f"[SYNC] yahoo_daily_prices columns: {cols}")

    tickers = _collect_active_tickers()
    if not tickers:
        print("[SYNC] No active tickers found.")
        return 0

    if not start_date:
        start_dt = (datetime.now(timezone.utc) - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    else:
        start_dt = str(start_date)[:10]

    end_dt = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")
    print(f"[SYNC] Downloading {len(tickers)} tickers from {start_dt} to {end_dt} via yfinance...")

    raw = yf.download(
        tickers=tickers,
        start=start_dt,
        end=end_dt,
        interval="1d",
        group_by="ticker",
        auto_adjust=False,
        progress=False,
        threads=True,
    )
    if raw is None or raw.empty:
        print("[SYNC] WARNING: yfinance returned empty DataFrame.")
        return 0

    # Determine which columns to write based on existing Turso schema
    has_ohlc = all(c in cols for c in ["open", "high", "low", "close", "volume"])
    has_adj = "adj_close" in cols
    if has_ohlc and has_adj:
        write_cols = ["date", "ticker", "open", "high", "low", "close", "adj_close", "volume"]
    elif has_ohlc:
        write_cols = ["date", "ticker", "open", "high", "low", "close", "volume"]
    else:
        write_cols = ["date", "ticker", "close", "volume"]

    placeholders = ", ".join(["?"] * len(write_cols))
    col_sql = ", ".join(write_cols)
    insert_sql = f"INSERT OR REPLACE INTO yahoo_daily_prices ({col_sql}) VALUES ({placeholders})"

    stmts_map = {}
    multi = isinstance(raw.columns, pd.MultiIndex)
    for tk in tickers:
        try:
            sub = raw[tk] if multi else raw
        except Exception:
            continue
        if sub is None or sub.empty:
            continue
        sub = sub.dropna(subset=["Close"])
        for idx, r in sub.iterrows():
            dt_str = pd.Timestamp(idx).strftime("%Y-%m-%d")
            c_val = float(r["Close"]) if pd.notna(r.get("Close")) else None
            if c_val is None or not np.isfinite(c_val):
                continue
            v_val = float(r["Volume"]) if pd.notna(r.get("Volume")) and np.isfinite(float(r["Volume"])) else 0.0
            o_val = float(r["Open"]) if pd.notna(r.get("Open")) and np.isfinite(float(r["Open"])) else c_val
            h_val = float(r["High"]) if pd.notna(r.get("High")) and np.isfinite(float(r["High"])) else c_val
            l_val = float(r["Low"]) if pd.notna(r.get("Low")) and np.isfinite(float(r["Low"])) else c_val
            adj_val = float(r["Adj Close"]) if "Adj Close" in r and pd.notna(r.get("Adj Close")) and np.isfinite(float(r["Adj Close"])) else c_val

            if has_ohlc and has_adj:
                params = [dt_str, tk, round(o_val, 4), round(h_val, 4), round(l_val, 4), round(c_val, 4), round(adj_val, 4), round(v_val, 2)]
            elif has_ohlc:
                params = [dt_str, tk, round(o_val, 4), round(h_val, 4), round(l_val, 4), round(c_val, 4), round(v_val, 2)]
            else:
                params = [dt_str, tk, round(c_val, 4), round(v_val, 2)]
            stmts_map[(dt_str, tk)] = (insert_sql, params)

    # Supplement any bars missing from yfinance (e.g., latest session NaN / Tiingo-failover bars)
    # using the pipeline's validated OHLCV CSVs so Stage 1 & Stage 7 lineage never lag.
    ticker_set = set(tickers)
    for rel_csv in [
        os.path.join("financial_data", "SP500_Clean_Advanced_Analysis.csv"),
        os.path.join("financial_data", "ETF_Clean_Advanced_Analysis.csv"),
        os.path.join("financial_data", "etf_daily_prices.csv"),
    ]:
        csv_path = os.path.join(BASE_DIR, rel_csv)
        if not os.path.exists(csv_path):
            continue
        try:
            header_cols = pd.read_csv(csv_path, nrows=0).columns.tolist()
            col_map = {c.lower(): c for c in header_cols}
            if not all(k in col_map for k in ("date", "ticker", "close")):
                continue
            use_cols = [col_map["date"], col_map["ticker"], col_map["close"]]
            for opt in ("open", "high", "low", "volume"):
                if opt in col_map:
                    use_cols.append(col_map[opt])
            cdf = pd.read_csv(csv_path, usecols=use_cols, low_memory=False)
            cdf = cdf.rename(columns={v: k for k, v in col_map.items() if v in use_cols})
            cdf["date"] = cdf["date"].astype(str).str[:10]
            cdf["ticker"] = cdf["ticker"].astype(str).str.strip().str.upper()
            cdf = cdf[(cdf["date"] >= start_dt) & (cdf["ticker"].isin(ticker_set))].dropna(subset=["close"])
            added_csv = 0
            for _, r in cdf.iterrows():
                dt_str = r["date"]
                tk = r["ticker"]
                if (dt_str, tk) in stmts_map:
                    continue
                c_val = float(r["close"])
                if not np.isfinite(c_val) or c_val <= 0:
                    continue
                v_val = float(r["volume"]) if "volume" in r and pd.notna(r["volume"]) and np.isfinite(float(r["volume"])) else 0.0
                o_val = float(r["open"]) if "open" in r and pd.notna(r["open"]) and np.isfinite(float(r["open"])) else c_val
                h_val = float(r["high"]) if "high" in r and pd.notna(r["high"]) and np.isfinite(float(r["high"])) else c_val
                l_val = float(r["low"]) if "low" in r and pd.notna(r["low"]) and np.isfinite(float(r["low"])) else c_val
                if has_ohlc and has_adj:
                    params = [dt_str, tk, round(o_val, 4), round(h_val, 4), round(l_val, 4), round(c_val, 4), round(c_val, 4), round(v_val, 2)]
                elif has_ohlc:
                    params = [dt_str, tk, round(o_val, 4), round(h_val, 4), round(l_val, 4), round(c_val, 4), round(v_val, 2)]
                else:
                    params = [dt_str, tk, round(c_val, 4), round(v_val, 2)]
                stmts_map[(dt_str, tk)] = (insert_sql, params)
                added_csv += 1
            if added_csv:
                print(f"[SYNC] Supplemented {added_csv} missing bars from {rel_csv}.")
        except Exception as e_csv:
            print(f"[SYNC] CSV supplement warning ({rel_csv}): {e_csv}")

    stmts = list(stmts_map.values())
    if not stmts:
        print("[SYNC] No valid rows to upsert.")
        return 0

    # Batch in chunks of 250 for Turso HTTP pipeline stability
    chunk_size = 250
    for i in range(0, len(stmts), chunk_size):
        database_manager.execute_batch(stmts[i:i + chunk_size])

    print(f"[SYNC] Successfully upserted {len(stmts)} rows into Turso `yahoo_daily_prices` ({len(tickers)} tickers).")
    return len(stmts)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Sync Yahoo Finance daily bars to Turso yahoo_daily_prices.")
    parser.add_argument("--start", type=str, default=None, help="Backfill start date YYYY-MM-DD")
    parser.add_argument("--days", type=int, default=14, help="Lookback days if --start not specified")
    args = parser.parse_args()
    try:
        sync_yahoo_daily_prices(start_date=args.start, lookback_days=args.days)
        sys.stdout.flush()
        os._exit(0)
    except Exception as exc:
        print(f"[SYNC] FATAL: {exc}")
        sys.stdout.flush()
        os._exit(1)
