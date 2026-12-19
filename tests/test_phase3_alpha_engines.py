"""
tests/test_phase3_alpha_engines.py
==================================
Focused unit & integration tests proving all 5 active Phase 3 enhancements
(Tasks 3.1, 3.2, 3.3, 3.4, and 3.5) with isolated deterministic fixtures.
"""

import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import phase3_alpha_engines as p3


class TestPhase3AlphaEngines(unittest.TestCase):
    # Task 3.1 / Task 4.2: Hierarchical DL Priors into PyMC (`alpha_dir`) with LSTM_Shadow_V2 excluded (80/20 blend)
    def test_task31_prob_to_clipped_logit_and_hierarchical_prior(self):
        self.assertAlmostEqual(p3.prob_to_clipped_logit(0.5), 0.0, places=6)
        self.assertGreater(p3.prob_to_clipped_logit(0.80), 1.0)
        self.assertLessEqual(p3.prob_to_clipped_logit(0.9999), 1.5)
        self.assertGreaterEqual(p3.prob_to_clipped_logit(0.0001), -1.5)

        mock_df = pd.DataFrame([
            {"engine": "StockBrain", "date": "2026-11-27", "prob_up": 0.75, "logit_prior": 1.0986},
            {"engine": "LSTM_Shadow_V2", "date": "2026-11-27", "prob_up": 0.65, "logit_prior": 0.6190},
        ])
        with patch("database_manager.execute_query", return_value=mock_df):
            mu, meta = p3.get_hierarchical_dl_prior("AAPL", "2026-11-27", fundamental_score=0.40)
        # Task 4.2: LSTM_Shadow_V2 is excluded; only StockBrain (1.0986) is blended at 0.20 weight
        expected = 0.80 * 0.40 + 0.20 * 1.0986
        self.assertAlmostEqual(mu, expected, places=4)
        self.assertEqual(meta["dl_sources"], ["StockBrain"])

    # Task 4.1: Leveraged / Inverse ETF Quarantine Guardrail
    def test_task41_leveraged_etf_quarantine(self):
        for bad_etf in ("BTCZ", "LABU", "MSTZ", "METU", "BOIL", "BITI", "SQQQ", "TQQQ"):
            self.assertTrue(p3.is_quarantined_leveraged_etf(bad_etf), f"{bad_etf} must be quarantined")
        for good_etf in ("BUG", "CIBR", "XLC", "XLI", "XLP", "XLU", "ITA", "SPY"):
            self.assertFalse(p3.is_quarantined_leveraged_etf(good_etf), f"{good_etf} must NOT be quarantined")

    # Task 3.2: Stock-Posterior-to-ETF Constituent Whale Prior Bridge
    def test_task32_stock_posterior_etf_whale_prior(self):
        mock_sc = pd.DataFrame([
            {"ticker": "AAPL", "date": "2026-11-27", "prob": 0.72, "expected_return": 0.012},
            {"ticker": "MSFT", "date": "2026-11-27", "prob": 0.64, "expected_return": 0.008},
        ])
        whales = {"AAPL": 0.6, "MSFT": 0.4}
        with patch("database_manager.execute_query", return_value=mock_sc):
            mu, meta = p3.compute_stock_posterior_etf_prior("XLK", "2026-11-27", whales, fundamental_agg_score=0.25)
        self.assertGreater(mu, 0.25)
        self.assertEqual(len(meta["contributing_stocks"]), 2)
        self.assertEqual(meta["target_etf"], "XLK")

    # Task 3.3: Regime-Switching Meta-Model ("Traffic Cop")
    def test_task33_regime_traffic_cop(self):
        crisis = p3.evaluate_market_regime(vix_val=34.5, tnx_trend_5d=0.02, sp500_breadth_pct=28.0, target_date="2026-11-27")
        self.assertEqual(crisis["regime_label"], "CRISIS_DEFENSIVE")
        self.assertAlmostEqual(sum(crisis["weights"].values()), 1.0, places=6)
        self.assertGreater(crisis["weights"]["Shadow_Neural_Safety"], crisis["weights"]["PROD_Bayesian_SV"])
        self.assertEqual(crisis["kelly_regime_scalar"], 0.40)

        risk_on = p3.evaluate_market_regime(vix_val=13.2, tnx_trend_5d=0.005, sp500_breadth_pct=72.0, target_date="2026-11-27")
        self.assertEqual(risk_on["regime_label"], "RISK_ON_EXPANSION")
        self.assertAlmostEqual(sum(risk_on["weights"].values()), 1.0, places=6)
        self.assertGreater(risk_on["weights"]["PROD_Bayesian_SV"], risk_on["weights"]["Shadow_Neural_Safety"])
        self.assertEqual(risk_on["kelly_regime_scalar"], 1.00)

    # Task 3.4: Monday / Day-of-Week Damping & ATR_14d Dynamic Trailing Stops
    def test_task34_monday_damping_and_atr_trailing_stop(self):
        # 2026-11-30 is Monday; 2026-12-02 is Wednesday
        mon_mult, mon_reason = p3.compute_day_of_week_damping("2026-11-30", persona="Neutral")
        wed_mult, _ = p3.compute_day_of_week_damping("2026-12-02", persona="Neutral")
        cons_mon, _ = p3.compute_day_of_week_damping("2026-11-30", persona="Conservative")
        self.assertEqual(mon_mult, 0.75)
        self.assertEqual(wed_mult, 1.00)
        self.assertEqual(cons_mon, 0.65)
        self.assertIn("MONDAY", mon_reason)

        # ATR_14d calculation + trailing stop ratchet
        df_ohlc = pd.DataFrame({
            "High": [102.0 + i * 0.5 for i in range(20)],
            "Low": [98.0 + i * 0.5 for i in range(20)],
            "Close": [100.0 + i * 0.5 for i in range(20)],
        })
        atr = p3.compute_atr_14d(df_ohlc, period=14)
        self.assertAlmostEqual(atr, 4.0, places=4)

        # Price climbs to HWM 115, pulls back to 110 -> 115 - 2.0*4.0 = 107 -> HOLD
        res_hold = p3.evaluate_atr_trailing_stop(entry_price=100.0, high_watermark=115.0, live_price=110.0, atr_14d=atr, persona="Neutral")
        self.assertFalse(res_hold["triggered"])
        self.assertAlmostEqual(res_hold["trailing_stop_price"], 107.0, places=4)

        # Price drops to 106.5 <= 107.0 -> TRIGGERED (locks in +$6.50 gain!)
        res_hit = p3.evaluate_atr_trailing_stop(entry_price=100.0, high_watermark=115.0, live_price=106.5, atr_14d=atr, persona="Neutral")
        self.assertTrue(res_hit["triggered"])

    # Task 3.5: Cryptographic NetCDF Posterior Trace Archival (`model_lineage`)
    def test_task35_cryptographic_trace_archival(self):
        class _DummyVar:
            def __init__(self, vals):
                self.values = vals

        class _DummyPosterior:
            def __init__(self):
                self.data_vars = {"alpha_dir": None, "beta_dir": None}

            def __getitem__(self, k):
                return _DummyVar(np.array([[0.1, 0.2], [0.15, 0.25]]))

        class _DummyTrace:
            def __init__(self):
                self.posterior = _DummyPosterior()

        with tempfile.TemporaryDirectory() as tmpdir:
            rec = p3.archive_posterior_trace_netcdf(
                trace=_DummyTrace(),
                ticker="NVDA",
                target_date="2026-11-30",
                asset_class="STOCK",
                max_r_hat=1.01,
                min_bfmi=0.88,
                alpha_dir_prior_mu=0.32,
                dl_logit_component=0.45,
                archive_dir=tmpdir,
                persist_to_turso=False,
            )
            self.assertTrue(os.path.exists(rec["trace_path"]))
            self.assertEqual(len(rec["trace_sha256"]), 64)
            self.assertGreater(rec["file_size_bytes"], 0)
            self.assertEqual(rec["ticker"], "NVDA")

    def test_database_manager_select_uses_thread_free_read_pipeline(self):
        import database_manager as dm
        from turso_read_pipeline import PipelineResult

        class _FakeReadClient:
            def __init__(self):
                self.calls = 0

            def execute(self, query, args):
                self.calls += 1
                return PipelineResult(columns=["cnt"], rows=[[42]])

        fake = _FakeReadClient()
        with patch.object(dm, "get_read_connection", return_value=fake), \
             patch.object(dm, "get_connection", side_effect=AssertionError("SELECT must not spawn libsql_client threads")):
            df = dm.execute_query("SELECT COUNT(*) as cnt FROM capital_ledgers")
        self.assertEqual(fake.calls, 1)
        self.assertEqual(int(df.iloc[0]["cnt"]), 42)


if __name__ == "__main__":
    unittest.main()
