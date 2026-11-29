import multiprocessing
try:
    multiprocessing.set_start_method('spawn', force=True)
except RuntimeError:
    pass

import pandas as pd
import numpy as np
import pymc as pm
import os
import sys
import subprocess
import gc
import json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from data_loader import load_predictors
from failover_downloader import is_quarantined, log_warning
from timeout_runner import run_with_timeout
import oracle_lineage_core

BASE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'financial_data')

def run_sv_engine(returns_full, sv_seed=42):
    import pymc as pm
    import numpy as np
    import os
    
    # Force PyTensor to avoid recompiling C headers inside multiprocessing workers
    os.environ["PYTENSOR_FLAGS"] = "cxx="
    
    with pm.Model() as sv_model:
        step_size = pm.Exponential('step_size', 10)
        volatility = pm.GaussianRandomWalk('volatility', sigma=step_size, shape=len(returns_full))
        nu = pm.Exponential('nu', 0.1)
        returns_obs = pm.StudentT('returns_obs', nu=nu, lam=pm.math.exp(-2 * volatility), observed=returns_full)
        try:
            trace_sv = pm.sample(draws=500, tune=500, chains=2, cores=1, random_seed=int(sv_seed), progressbar=False, nuts_sampler="nutpie")
        except Exception:
            trace_sv = pm.sample(draws=500, tune=500, chains=2, cores=1, random_seed=int(sv_seed), progressbar=False, nuts_sampler="pymc")
        
    return np.exp(trace_sv.posterior['volatility'].mean(dim=['chain', 'draw']).values)

def make_quarantined_scorecard(ticker, depth, returns_df, next_biz_day, reason="API Data Failure", lags_list=None):
    dates_t = returns_df.index
    sc_dict = {}
    iter_lags = sorted(lags_list, reverse=True) if lags_list else list(range(depth, 0, -1))
    for d in iter_lags:
        dates_lag = dates_t - pd.offsets.BDay(d)
        sc_dict[f'date (lag{d})'] = dates_lag.date
        
    sc_dict['date'] = dates_t.date
    sc_dict['SV Engine Used'] = [False] * len(dates_t)
    sc_dict['Bayesian Probability P(UP)'] = [0.5] * len(dates_t)
    sc_dict['Expected Return %'] = [0.0] * len(dates_t)
    sc_dict['Expected Risk (Volatility) %'] = [0.0] * len(dates_t)
    sc_dict['actual value daily return %'] = [np.nan] * len(dates_t)
    sc_dict['model predicted direction daily return'] = ["Down"] * len(dates_t)
    sc_dict['actual Direction daily return'] = ["Pending"] * len(dates_t)
    sc_dict['recommendation based on integrated model\n(e.g. "Buy", "Sell", "Hold")'] = ["Hold (QUARANTINED)"] * len(dates_t)
    sc_dict['Kelly Optimal Allocation %'] = [0.0] * len(dates_t)
    sc_dict['Broker Override Note'] = [f"QUARANTINED: {reason}"] * len(dates_t)
    sc_dict['model hit IND integrated model'] = ["Pending"] * len(dates_t)
    sc_dict['Causality Link Used'] = ["None"] * len(dates_t)
    sc_dict['trend_label'] = ["Neutral"] * len(dates_t)
    
    return pd.DataFrame(sc_dict)

os.environ["PYTENSOR_FLAGS"] = "cxx="

def evaluate_ticker(ticker, lags_dict, returns_df, shifted_preds, start_date, next_biz_day, fundamental_score=0.0, oos_accuracy=0.0):
    target_t = returns_df[ticker].rename('Target_t')
    
    target_dir = (target_t > 0).astype(float)
    target_dir.loc[target_t.isna()] = np.nan
    target_dir = target_dir.rename('Target_DIR')
    
    comb = pd.concat([target_t, shifted_preds], axis=1).loc[start_date:next_biz_day].dropna(how='all', axis=1)
    hist_comb = comb.dropna(subset=['Target_t'])
    corrs = hist_comb.drop('Target_t', axis=1).corrwith(hist_comb['Target_t'])
    tech_corrs = corrs[~corrs.index.str.contains('SEC_REG|SEC_MOM|VIX|Market_Fear', case=False, na=False)]
    top_3_tech = tech_corrs.abs().sort_values(ascending=False).head(3).index.tolist()
    
    feat_cols = top_3_tech.copy()
    components = [
        target_dir,
        target_t.rename('Raw_Return_%'),
        shifted_preds[top_3_tech]
    ]
    
    active_lags = sorted(lags_dict.keys(), reverse=True)
    depth = len(active_lags)
    chain_elements = []
    
    import yfinance as yf
    
    for d in active_lags:
        lag_name = lags_dict[d]
        raw_lag = returns_df[lag_name].shift(d) if lag_name in returns_df.columns else pd.Series(0.0, index=returns_df.index)
        
        try:
            hist = yf.Ticker(lag_name).history(period='1y')
            if 'Volume' in hist.columns and not hist.empty:
                vol = hist['Volume']
                vol_ma = vol.rolling(window=30, min_periods=1).mean()
                vol_ratio = vol / vol_ma
                
                if vol_ratio.index.tz is not None:
                    vol_ratio.index = vol_ratio.index.tz_localize(None)
                    
                vol_ratio_aligned = vol_ratio.reindex(returns_df.index).fillna(1.0)
                vol_ratio_shifted = vol_ratio_aligned.shift(d)
                
                chain_col = (raw_lag * vol_ratio_shifted).rename(f'{lag_name}_Lag{d}')
            else:
                chain_col = raw_lag.rename(f'{lag_name}_Lag{d}')
        except:
            chain_col = raw_lag.rename(f'{lag_name}_Lag{d}')
            
        components.append(chain_col)
        feat_cols.append(chain_col.name)
        chain_elements.append(chain_col.name)
        
    actual_chain_str = " -> ".join(chain_elements) + f" -> {ticker}"
    
    sec_reg_name = f'{ticker}_SEC_REG'
    sec_mom_name = f'{ticker}_SEC_MOM'
    
    if sec_reg_name in shifted_preds.columns:
        components.append(shifted_preds[sec_reg_name].rename(f'{sec_reg_name}_t-1'))
        feat_cols.append(f'{sec_reg_name}_t-1')
    if sec_mom_name in shifted_preds.columns:
        components.append(shifted_preds[sec_mom_name].rename(f'{sec_mom_name}_t-1'))
        feat_cols.append(f'{sec_mom_name}_t-1')
        
    ac_name = f'{ticker}_AC'
    if ac_name in shifted_preds.columns:
        components.append(shifted_preds[ac_name].rename(f'{ac_name}_t-1'))
        feat_cols.append(f'{ac_name}_t-1')
        
    upside_name = f'{ticker}_UPSIDE'
    if upside_name in shifted_preds.columns:
        components.append(shifted_preds[upside_name].rename(f'{upside_name}_t-1'))
        feat_cols.append(f'{upside_name}_t-1')
        
    data_with_future = pd.concat(components, axis=1).loc[start_date:next_biz_day]
    # Forward fill any missing predictors (e.g. if Friday's data was NaN from yfinance)
    data_with_future[feat_cols] = data_with_future[feat_cols].ffill()
    data_with_future = data_with_future.dropna(subset=feat_cols)
    
    historical_data = data_with_future.dropna(subset=['Target_DIR'])
    
    if next_biz_day not in data_with_future.index:
        raise ValueError(f"Missing complete feature data for next_biz_day ({next_biz_day}) after ffill.")
        
    future_data = data_with_future.loc[[next_biz_day]]
    
    split_idx = len(historical_data) - 30
    train_data = historical_data.iloc[:split_idx]
    test_data = historical_data.iloc[split_idx:]
    
    test_data = pd.concat([test_data, future_data])
    
    X_train = train_data[feat_cols].values
    y_train = train_data['Target_DIR'].values.astype(np.int32)
    y_mag_train = train_data['Raw_Return_%'].values
    X_test = test_data[feat_cols].values
    y_test = test_data['Target_DIR'].values
    raw_return_test = test_data['Raw_Return_%'].values
    
    Xm = X_train.mean(0); Xs = X_train.std(0)
    Xs[Xs < 1e-5] = 1.0  # Cap zero std to prevent normalization explosion
    X_train_s = (X_train - Xm) / Xs
    X_test_s = (X_test - Xm) / Xs

    # --- PRE-SAMPLING FEATURE COMPLETENESS GATE (ORA-INC-019) ---
    target_date_str = pd.to_datetime(next_biz_day).strftime('%Y-%m-%d')
    source_session_str = pd.to_datetime(historical_data.index[-1]).strftime('%Y-%m-%d')
    ok_feat, feat_issues = oracle_lineage_core.verify_feature_completeness(
        X_train_s, y_train, X_test_s[-1:], feat_cols, target_date_str
    )
    if not ok_feat:
        raise ValueError(f"Feature completeness check failed for {ticker}@{target_date_str}: {feat_issues}")

    sv_seed = oracle_lineage_core.deterministic_mcmc_seed(ticker, target_date_str, "SV")
    main_seed = oracle_lineage_core.deterministic_mcmc_seed(ticker, target_date_str, "MAIN")
    
    # ==========================================
    # V2 STOCHASTIC VOLATILITY ENGINE (RUST)
    # ==========================================
    sv_engine_used = False
    sv_vol_test = None
    is_held = False
    
    try:
        print(f"  => Running Rust-Compiled SV Engine (seed={sv_seed})...")
        # Get full historical returns for SV
        returns_full = data_with_future['Raw_Return_%'].fillna(0.0).values / 100.0
        
        # Run the Rust/nutpie SV math directly in the current thread/process (multiproc spawn inside ThreadPoolExecutor deadlocks on Linux)
        inferred_volatility = run_sv_engine(returns_full, sv_seed)
        
        # Shift forward to prevent lookahead bias (tomorrow's risk is based on today's volatility)
        sv_vol_shifted = np.roll(inferred_volatility, 1)
        sv_vol_shifted[0] = inferred_volatility[0]
        
        sv_vol_test = sv_vol_shifted[-len(test_data):]
        sv_engine_used = True
        print("  => SV Engine SUCCESS.")
        
        # Aggressive garbage collection to prevent RAM leaks in the loop
        gc.collect()
        
    except Exception as e:
        print(f"  => SV Engine FAILED: {e}. Falling back to standard posterior stddev.")
        sv_engine_used = False
        sv_vol_test = np.zeros(len(test_data)) # Dummy array
        
        is_held = False
        try:
            import database_manager
            for p in ["Conservative", "Neutral", "BallsForBrains", "Dynamic"]:
                df_l = database_manager.get_ledger(p)
                if not df_l.empty and 'Holdings_JSON' in df_l.columns:
                    holdings_str = df_l.iloc[-1]['Holdings_JSON']
                    holdings = json.loads(holdings_str)
                    if ticker in holdings:
                        qty = holdings[ticker]
                        if isinstance(qty, dict):
                            qty = qty.get('dollars', qty.get('quantity', 0))
                        if float(qty) > 0:
                            is_held = True
                            break
        except Exception as ex:
            print(f"  Error checking stock holdings: {ex}")
            
        if is_held:
            log_warning(f"🚨 {ticker} model degraded to V1 standard deviation (Rust SV Engine failed). Positions frozen to HOLD.")
        else:
            log_warning(f"⚠️ {ticker} model degraded to V1 standard deviation (Rust SV Engine failed). Standard Kelly risk sizing active.")
    # ==========================================
    
    with pm.Model() as blr_model:
        X_data = pm.Data("X", X_train_s)
        y_data_dir = pm.Data("y_dir", y_train)
        y_data_mag = pm.Data("y_mag", y_mag_train)
        
        # --- Inject Meta-Tracker Hyper-Priors (100% Turso SSOT) ---
        meta_priors = {}
        try:
            df_mp = database_manager.execute_query("SELECT feature_suffix, alpha_coef FROM meta_alpha_priors")
            if not df_mp.empty:
                meta_priors = dict(zip(df_mp['feature_suffix'].astype(str), df_mp['alpha_coef'].astype(float)))
        except Exception:
            pass
        if not meta_priors:
            try:
                prior_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'financial_data', 'Meta_Alpha_Priors.json')
                with open(prior_path, 'r') as f:
                    meta_priors = json.load(f)
            except Exception as e:
                print(f"  => Meta-Priors not found or error ({e}). Defaulting to 0.")
                meta_priors = {}
            
        mu_beta_list = []
        for feat in feat_cols:
            # Map specific feature suffix (e.g. AAPL_RSI -> _RSI) to get its alpha score
            matched = False
            for suffix, alpha_score in meta_priors.items():
                if feat.endswith(suffix):
                    mu_beta_list.append(alpha_score)
                    matched = True
                    break
            if not matched:
                mu_beta_list.append(0.0) # Default if not found
                
        mu_beta_array = np.array(mu_beta_list, dtype=np.float64)
        
        # --- Task 3.1: Hierarchical Deep-Learning Prior into PyMC `alpha_dir` ---
        alpha_dir_mu = float(fundamental_score)
        dl_prior_meta = {"dl_logit_prior": 0.0}
        try:
            import phase3_alpha_engines
            alpha_dir_mu, dl_prior_meta = phase3_alpha_engines.get_hierarchical_dl_prior(
                ticker=ticker,
                cutoff_date=source_session_str,
                fundamental_score=fundamental_score,
            )
            if dl_prior_meta.get("dl_sources"):
                print(f"  => [TASK 3.1 DL PRIOR] {ticker}: alpha_dir mu={alpha_dir_mu:+.4f} (fund={fundamental_score:+.3f}, dl_logit={dl_prior_meta['dl_logit_prior']:+.3f}, sources={dl_prior_meta['dl_sources']})")
        except Exception as e_dl:
            print(f"  => [TASK 3.1 WARNING] DL prior fallback to fundamental_score: {e_dl}")

        alpha_dir = pm.Normal("alpha_dir", mu=alpha_dir_mu, sigma=1)
        # Using the empirical Hyper-Priors as the mu constraint instead of 0
        beta_dir = pm.Normal("beta_dir", mu=mu_beta_array, sigma=0.5, shape=X_train_s.shape[1])
        mu_dir = alpha_dir + pm.math.dot(X_data, beta_dir)
        p = pm.Deterministic("p", pm.math.sigmoid(mu_dir))
        pm.Bernoulli("y_obs_dir", p=p, observed=y_data_dir, shape=X_data.shape[0])
        
        alpha_mag = pm.Normal("alpha_mag", mu=0, sigma=2)
        beta_mag = pm.Normal("beta_mag", mu=0, sigma=1, shape=X_train_s.shape[1])
        mu_mag = alpha_mag + pm.math.dot(X_data, beta_mag)
        sigma_mag = pm.HalfNormal("sigma_mag", sigma=3)
        pm.Normal("y_obs_mag", mu=mu_mag, sigma=sigma_mag, observed=y_data_mag, shape=X_data.shape[0])
        
        try:
            trace = pm.sample(draws=1000, tune=1000, chains=2, cores=1, target_accept=0.9, random_seed=int(main_seed), progressbar=False, nuts_sampler="nutpie")
        except Exception:
            trace = pm.sample(draws=1000, tune=1000, chains=2, cores=1, target_accept=0.9, random_seed=int(main_seed), progressbar=False)
        
        # --- PANDERA/PYMC QA POST-CHECK (Phase 3) ---
        import arviz as az
        summary = az.summary(trace)
        max_r_hat = summary['r_hat'].max()
        
        if float(max_r_hat) > 1.05:
            raise ValueError(f"PyMC Convergence Failure (R-hat = {float(max_r_hat):.3f} > 1.05). Hallucination blocked.")
            
        # E-BFMI (Energy Bayesian Fraction of Missing Information) Check
        energy = az.bfmi(trace)
        
        # Robustly extract numerical values from xarray.DataTree or Dataset
        if hasattr(energy, 'energy'):
            energy_vals = energy.energy.values
        elif hasattr(energy, 'values'):
            energy_vals = energy.values
        else:
            energy_vals = np.array(energy)
            
        # Ensure it's a 1D iterable array of floats
        if energy_vals.ndim == 0:
            energy_vals = [float(energy_vals)]
        else:
            energy_vals = energy_vals.flatten()
            
        low_energy_chains = [chain_idx for chain_idx, e_val in enumerate(energy_vals) if float(e_val) < 0.2]
        
        if low_energy_chains:
            raise ValueError(f"PyMC Convergence Failure (E-BFMI < 0.2 in chains {low_energy_chains}). Severe energy divergence blocked.")

        # --- Task 3.5: Cryptographic NetCDF Posterior Trace Archival (`model_lineage`) ---
        try:
            import phase3_alpha_engines
            min_bfmi_val = float(np.min(energy_vals)) if len(energy_vals) > 0 else None
            phase3_alpha_engines.archive_posterior_trace_netcdf(
                trace=trace,
                ticker=ticker,
                target_date=target_date_str,
                asset_class="STOCK",
                max_r_hat=float(max_r_hat),
                min_bfmi=min_bfmi_val,
                alpha_dir_prior_mu=float(alpha_dir_mu),
                dl_logit_component=float(dl_prior_meta.get("dl_logit_prior", 0.0)),
                whale_prior_component=0.0,
            )
        except Exception as e_nc:
            print(f"  => [TASK 3.5 WARNING] Trace archival skipped for {ticker}: {e_nc}")
        # --------------------------------------------
        
        pm.set_data({"X": X_test_s, "y_dir": np.zeros(len(X_test_s), dtype=int), "y_mag": np.zeros(len(X_test_s))})
        pp = pm.sample_posterior_predictive(trace, var_names=["p", "y_obs_mag"], random_seed=int(main_seed), progressbar=False)
        
    p_pred = pp.posterior_predictive["p"].mean(dim=["chain", "draw"]).values
    mag_pred_mean = pp.posterior_predictive["y_obs_mag"].mean(dim=["chain", "draw"]).values
    mag_pred_std = pp.posterior_predictive["y_obs_mag"].std(dim=["chain", "draw"]).values
    
    dates_t = test_data.index
    
    force_hold = (not sv_engine_used) and is_held

    def get_recommendation(p):
        if force_hold:
            return "Hold"
        if p > 0.65: return "Buy"
        elif p < 0.35: return "Sell"
        else: return "Hold"
        
    recs = [get_recommendation(p) for p in p_pred]
    
    hits = []
    for actual, rec in zip(y_test, recs):
        if np.isnan(actual):
            hits.append("Pending")
        elif rec == "Hold":
            hits.append("Hold")
        elif (rec == "Buy" and actual == 1) or (rec == "Sell" and actual == 0):
            hits.append("On target")
        else:
            hits.append("Miss")
            
    vix_triggered = False
    latest_vix_val = 18.0
    try:
        vix_path = os.path.join(BASE_DIR, "vix_score.json")
        if os.path.exists(vix_path):
            with open(vix_path, 'r') as f:
                latest_vix_val = float(json.load(f).get("vix_value", 18.0))
        else:
            import yfinance as yf
            vix_hist = yf.Ticker('^VIX').history(period='5d')
            if not vix_hist.empty:
                latest_vix_val = float(vix_hist['Close'].iloc[-1])
        if latest_vix_val > 30.0:
            vix_triggered = True
    except:
        pass

    kelly_allocs = []
    override_notes = []
    
    # Kelly Criterion dynamically switching between SV Risk and Standard Risk
    for i, (p, mag, std, rec) in enumerate(zip(p_pred, mag_pred_mean, mag_pred_std, recs)):
        active_risk = sv_vol_test[i] if sv_engine_used else (std / 100.0)
        dec = oracle_lineage_core.evaluate_persona_decision(
            persona="Conservative",
            prob_up=float(p),
            expected_return_pct=float(mag / 100.0),
            expected_risk_pct=float(active_risk),
            vix_val=latest_vix_val,
            is_currently_held=False
        )
        kelly_allocs.append(dec["raw_kelly"] if not force_hold else 0.0)
            
        note = ""
        if force_hold:
            note = "HOLD: V1 Fallback (Held Position Frozen)"
        elif rec == "Buy":
            if vix_triggered:
                note = "Vetoed: Market Panic (VIX > 30)"
            elif kelly_allocs[-1] == 0.0:
                note = f"Vetoed: Win Prob {p*100:.1f}%, but payout too small to justify risk (Kelly=0)"
        override_notes.append(note)
            
    predicted_dir = ["UP" if p > 0.5 else "Down" for p in p_pred]
    actual_dir = []
    for y in y_test:
        if np.isnan(y): actual_dir.append("Pending")
        elif y == 1: actual_dir.append("UP")
        else: actual_dir.append("Down")
    
    sc_dict = {}
    for d in active_lags:
        dates_lag = dates_t - pd.offsets.BDay(d)
        sc_dict[f'date (lag{d})'] = dates_lag.date
        
    sc_dict['date'] = dates_t.date
    sc_dict['SV Engine Used'] = [sv_engine_used] * len(dates_t)
    sc_dict['Bayesian Probability P(UP)'] = p_pred
    sc_dict['Expected Return %'] = mag_pred_mean / 100.0
    sc_dict['Expected Risk (Volatility) %'] = sv_vol_test if sv_engine_used else (mag_pred_std / 100.0)
    sc_dict['actual value daily return %'] = raw_return_test / 100.0
    sc_dict['model predicted direction daily return'] = predicted_dir
    sc_dict['actual Direction daily return'] = actual_dir
    sc_dict['recommendation based on integrated model\n(e.g. "Buy", "Sell", "Hold")'] = recs
    sc_dict['Kelly Optimal Allocation %'] = kelly_allocs
    sc_dict['Broker Override Note'] = override_notes
    sc_dict['model hit IND integrated model'] = hits
    sc_dict['Causality Link Used'] = [actual_chain_str] * len(dates_t)
    sc_dict['trend_label'] = ["Bullish" if p > 0.55 else ("Bearish" if p < 0.45 else "Neutral") for p in p_pred]
    
    sc = pd.DataFrame(sc_dict)
    last_hit = hits[-2] if len(hits) >= 2 else "Pending"

    # Build feature lineage record for target_date_str
    raw_target_vec = [round(float(x), 8) for x in X_test[-1].tolist()]
    z_target_vec = [round(float(x), 8) for x in X_test_s[-1].tolist()]
    xm_vec = [round(float(x), 8) for x in Xm.tolist()]
    xs_vec = [round(float(x), 8) for x in Xs.tolist()]
    active_risk_last = float(sv_vol_test[-1]) if sv_engine_used else float(mag_pred_std[-1] / 100.0)

    lineage_meta = {
        "ticker": ticker,
        "target_date": target_date_str,
        "source_session_date": source_session_str,
        "asset_class": "STOCK",
        "selected_lag": int(depth),
        "lag_accuracy": float(oos_accuracy),
        "selected_features": list(feat_cols),
        "raw_feature_values": dict(zip(feat_cols, raw_target_vec)),
        "train_mean": dict(zip(feat_cols, xm_vec)),
        "train_std": dict(zip(feat_cols, xs_vec)),
        "z_scored_vector": dict(zip(feat_cols, z_target_vec)),
        "sv_seed": int(sv_seed),
        "main_seed": int(main_seed),
        "chains": 2,
        "draws": 1000,
        "tune": 1000,
        "prob_up": float(p_pred[-1]),
        "expected_return": float(mag_pred_mean[-1] / 100.0),
        "expected_risk": float(active_risk_last),
        "vix_val": float(latest_vix_val),
    }
    lineage_meta["source_snapshot_sha256"] = oracle_lineage_core.canonical_json_sha256({
        "ticker": ticker,
        "target_date": target_date_str,
        "source_session_date": source_session_str,
        "raw_feature_values": lineage_meta["raw_feature_values"],
        "train_mean": lineage_meta["train_mean"],
        "train_std": lineage_meta["train_std"],
        "sv_seed": int(sv_seed),
        "main_seed": int(main_seed),
    })
    
    return sc, feat_cols, last_hit, lineage_meta

if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--target-date", type=str, help="Target date to simulate catch-up execution")
    parser.add_argument("--ticker", type=str, help="Optional single ticker filter for fast vertical slice verification")
    args = parser.parse_args()

    print("Loading data for V2 Stochastic Volatility Test...")
    all_predictors_df, return_pivot, std_adj_returns, df, stdev_pivot = load_predictors()
    
    if args.target_date:
        target_ts = pd.to_datetime(args.target_date)
        return_pivot = return_pivot.loc[return_pivot.index <= target_ts]
        all_predictors_df = all_predictors_df.loc[all_predictors_df.index <= target_ts]
    
    last_date = return_pivot.index.max()
    next_biz_day = last_date + pd.offsets.BDay(1)
    return_pivot.loc[next_biz_day] = np.nan
    all_predictors_df.loc[next_biz_day] = np.nan
    
    shifted_preds = all_predictors_df.shift(1)

    portfolio_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'financial_data', 'Active_Portfolio.csv')
    excel_suffix = f"_{args.ticker.strip().upper()}" if args.ticker else ""
    excel_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'financial_data', f'Top5_Bayesian_Scorecard_Formatted{excel_suffix}.xlsx')
    
    top_5 = pd.DataFrame()
    try:
        import database_manager
        df_turso_p = database_manager.execute_query(
            "SELECT ticker as Ticker, oos_accuracy as OOS_Accuracy, depth as Depth, max_lag as Max_Lag, "
            "lag_tuple as Lag_Tuple, lag14 as Lag14, lag13 as Lag13, lag12 as Lag12, lag11 as Lag11, "
            "lag10 as Lag10, lag9 as Lag9, lag8 as Lag8, lag7 as Lag7, lag6 as Lag6, lag5 as Lag5, "
            "lag4 as Lag4, lag3 as Lag3, lag2 as Lag2, lag1 as Lag1 FROM active_portfolio_chains"
        )
        if not df_turso_p.empty:
            top_5 = df_turso_p
            print(f"[TURSO SSOT] Loaded {len(top_5)} causal portfolio chains from Turso `active_portfolio_chains`.")
    except Exception:
        pass
    if top_5.empty:
        if not os.path.exists(portfolio_path):
            print(f"Error: {portfolio_path} not found and Turso `active_portfolio_chains` is empty.")
            os._exit(1)
        top_5 = pd.read_csv(portfolio_path)
    if 'OOS_Accuracy' not in top_5.columns:
        print("Warning: OOS_Accuracy column missing. Defaulting to first 10 rows.")
    top_10 = top_5.head(10) # Enforce strict 10-stock execution limit
    if args.ticker:
        top_10 = top_10[top_10['Ticker'] == args.ticker.strip().upper()]
        if top_10.empty:
            top_10 = top_5[top_5['Ticker'] == args.ticker.strip().upper()].head(1)
    
    start_date = pd.to_datetime('2025-05-01')
    returns_df = return_pivot.loc[(return_pivot.index >= start_date) & (return_pivot.index <= next_biz_day)]

    scorecards = {}
    feat_cols_dict = {}
    lineage_meta_dict = {}

    fund_df = pd.DataFrame()
    try:
        import database_manager
        fund_df = database_manager.execute_query("SELECT ticker as Ticker, fundamental_score as Fundamental_Score FROM sp500_fundamentals_score")
    except Exception as e_f:
        print(f"Warning reading sp500_fundamentals_score from Turso: {e_f}")

    def process_row(idx, row):
        ticker = row['Ticker']
        depth = int(row.get('Depth', 3))
        oos_acc = float(row.get('OOS_Accuracy', 0.0)) if pd.notna(row.get('OOS_Accuracy')) else 0.0
        
        fund_score = 0.0
        if not fund_df.empty and ticker in fund_df['Ticker'].values:
            fund_score = float(fund_df[fund_df['Ticker'] == ticker]['Fundamental_Score'].iloc[0])
            
        lags_dict = {}
        for d in range(7, 0, -1):
            col_name = f'Lag{d}'
            if col_name in row.index:
                val = row[col_name]
                if pd.notna(val) and str(val).strip() != "":
                    lags_dict[d] = str(val).strip()
        is_invalid = (len(lags_dict) == 0)
        depth = len(lags_dict)
            
        print(f"\nProcessing {ticker} (Adaptive Depth: {depth}, Lags: {sorted(lags_dict.keys(), reverse=True)})...")
        if is_quarantined(ticker):
            print(f"[QUARANTINE TRIGGERED] {ticker} is quarantined due to data errors. Building dummy scorecard.")
            sc = make_quarantined_scorecard(ticker, depth, returns_df, next_biz_day, "API Data Failure")
            return ticker, sc, [], None
            
        if is_invalid:
            print(f"!!! {ticker} has broken chain. Skipping in SV Sandbox.")
            return ticker, None, None, None
        
        try:
            sc, feat_cols, last_hit, lin_meta = evaluate_ticker(
                ticker, lags_dict, returns_df, shifted_preds, start_date, next_biz_day,
                fundamental_score=fund_score, oos_accuracy=oos_acc
            )
            return ticker, sc, feat_cols, lin_meta
        except Exception as e:
            print(f"!!! Error evaluating {ticker} for scorecard: {e}")
            import traceback
            traceback.print_exc()
            log_warning(f"🚨 Model crash for {ticker}: {e}. Forcing quarantine and HOLD.")
            sc = make_quarantined_scorecard(ticker, depth, returns_df, next_biz_day, f"Model Crash: {e}")
            return ticker, sc, [], None

    print("\n--- Running PyMC Models Sequentially (Thread-Safe for PyTensor/nutpie) ---")
    for idx, row in top_10.iterrows():
        ticker, sc, feat_cols, lin_meta = process_row(idx, row)
        if sc is not None:
            scorecards[ticker] = sc
        feat_cols_dict[ticker] = feat_cols
        if lin_meta is not None:
            lineage_meta_dict[ticker] = lin_meta

    print("\nWriting formatted Test Excel Scorecard...")
    writer = pd.ExcelWriter(excel_path, engine='xlsxwriter')
    workbook = writer.book

    header_format = workbook.add_format({'bold': True, 'text_wrap': True, 'valign': 'top', 'fg_color': '#1f497d', 'font_color': 'white', 'border': 1})
    meta_format = workbook.add_format({'bold': True, 'fg_color': '#1f497d', 'font_color': 'white', 'border': 1})
    meta_format_light = workbook.add_format({'bold': True, 'fg_color': '#8ea9db', 'font_color': 'white', 'text_wrap': True, 'border': 1})
    green_format = workbook.add_format({'bg_color': '#e2efda', 'font_color': '#375623'})
    red_format = workbook.add_format({'bg_color': '#fce4d6', 'font_color': '#c00000'})
    neutral_format = workbook.add_format({'bg_color': '#fff2cc', 'font_color': '#806000'})
    date_format = workbook.add_format({'num_format': 'dd/mm/yyyy'})
    percent_format = workbook.add_format({'num_format': '0.00%'})

    # Ensure lineage tables exist before writing
    try:
        oracle_lineage_core.init_lineage_tables()
    except Exception as e_init:
        print(f"  [DB INIT WARNING] {e_init}")

    for ticker in scorecards:
        sc = scorecards[ticker]
        feat_cols = feat_cols_dict[ticker]
        lin_meta = lineage_meta_dict.get(ticker)
        sheet_name = ticker
        
        engine_str = 'PyMC Dual-Head + Rust SV Engine'
        try:
            shadow_df = pd.read_csv(os.path.join(BASE_DIR, 'Shadow_Transformer_Scorecard.csv'))
            shadow_df['Date'] = pd.to_datetime(shadow_df['Date']).dt.strftime('%Y-%m-%d')
            target_dt_str = pd.to_datetime(next_biz_day).strftime('%Y-%m-%d')
            match = shadow_df[(shadow_df['Ticker'] == ticker) & (shadow_df['Date'] == target_dt_str)]
            if not match.empty:
                engine_str = 'Deep Learning + SV Volatility (V2 Integrated)'
                dl_prob = float(match['Transformer_P(UP)'].iloc[0])
                if not sc.empty:
                    sc.iloc[-1, sc.columns.get_loc('Bayesian Probability P(UP)')] = dl_prob
                    if lin_meta is not None:
                        lin_meta['prob_up'] = dl_prob
        except Exception as e:
            pass
            
        # [DAY 1 BASELINE ENFORCEMENT] Keep all evaluated test-window rows from Day 1 epoch onwards
        day1_epoch = pd.to_datetime('2026-06-22').date()
        sc['date_ts'] = pd.to_datetime(sc['date']).dt.date
        sc = sc[sc['date_ts'] >= day1_epoch].copy()
        sc = sc.drop(columns=['date_ts'])
            
        sc.to_excel(writer, sheet_name=sheet_name, startrow=2, index=False)

        try:
            import database_manager
            if lin_meta is not None:
                oracle_lineage_core.save_feature_lineage(lin_meta)

            STOCK_PERSONAS = ["Conservative", "Neutral", "BallsForBrains", "Dynamic"]
            rec_col = [c for c in sc.columns if 'recommendation' in c.lower()]
            rec_col = rec_col[0] if rec_col else None
            vix_for_eval = float(lin_meta.get('vix_val', 18.0)) if lin_meta else 18.0
            batch_stmts = []

            for _, r_db in sc.iterrows():
                d_val = str(r_db.get('date', ''))[:10]
                if not d_val or d_val == 'nan':
                    continue
                prob_val = float(r_db['Bayesian Probability P(UP)']) if pd.notna(r_db.get('Bayesian Probability P(UP)')) else 0.5
                ret_val = float(r_db['Expected Return %']) if pd.notna(r_db.get('Expected Return %')) else 0.0
                risk_val = float(r_db['Expected Risk (Volatility) %']) if pd.notna(r_db.get('Expected Risk (Volatility) %')) else 0.01
                actual_ret = float(r_db['actual value daily return %']) if pd.notna(r_db.get('actual value daily return %')) else None
                base_note = str(r_db.get('Broker Override Note', '') or '')
                status_val = 'QUARANTINED' if 'QUARANTINED' in base_note else 'Stable'
                sv_val = str(r_db.get('SV Engine Used', '') or '')
                pred_dir = str(r_db.get('model predicted direction daily return', '') or '')
                act_dir = str(r_db.get('actual Direction daily return', '') or '')
                hit_val = str(r_db.get('model hit IND integrated model', '') or '')

                for persona in STOCK_PERSONAS:
                    p_dec = oracle_lineage_core.evaluate_persona_decision(
                        persona=persona,
                        prob_up=prob_val,
                        expected_return_pct=ret_val,
                        expected_risk_pct=risk_val,
                        vix_val=vix_for_eval,
                        is_currently_held=False
                    )
                    if status_val == 'QUARANTINED' or 'Held Position Frozen' in base_note:
                        p_kelly = 0.0
                        p_rec = "Hold"
                        p_note = base_note
                    else:
                        p_kelly = p_dec["applied_kelly"]
                        p_rec = "Buy" if p_dec["recommendation"] == "BUY" else ("Sell" if p_dec["recommendation"] == "SELL" else "Hold")
                        p_note = f"{p_dec['reason_code']}" if not base_note else f"{base_note} | {p_dec['reason_code']}"

                    batch_stmts.append(oracle_lineage_core.build_decision_lineage_stmt(p_dec, ticker=str(ticker), target_date=d_val, asset_class="STOCK"))

                    batch_stmts.append(("""
                        INSERT INTO etf_scorecards_master
                            (ticker, persona, date, score, prob, expected_return, expected_risk,
                             kelly_allocation, actual_return, recommendation, broker_override_note,
                             retraining_status, sv_engine_used, predicted_direction, actual_direction, model_hit)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(ticker, persona, date) DO UPDATE SET
                            prob=excluded.prob, expected_return=excluded.expected_return,
                            expected_risk=excluded.expected_risk, kelly_allocation=excluded.kelly_allocation,
                            actual_return=excluded.actual_return, recommendation=excluded.recommendation,
                            broker_override_note=excluded.broker_override_note,
                            retraining_status=excluded.retraining_status,
                            sv_engine_used=excluded.sv_engine_used,
                            predicted_direction=excluded.predicted_direction,
                            actual_direction=excluded.actual_direction, model_hit=excluded.model_hit
                    """, [str(ticker), persona, d_val, ret_val, prob_val,
                          ret_val, risk_val, p_kelly, actual_ret, p_rec,
                          p_note, status_val, sv_val, pred_dir, act_dir, hit_val]))
            oracle_lineage_core.execute_turso_batch(batch_stmts)
            print(f"  [DB] Wrote {len(sc)} rows for {ticker} (all 4 Stock personas + lineage) to Turso")
        except Exception as e_db:
            print(f"  [DB WARNING] Failed to write {ticker} to Turso DB: {e_db}")

        worksheet = writer.sheets[sheet_name]
        
        worksheet.merge_range('A1:N1', f'Ticker Predicted: {ticker}', meta_format)
        worksheet.merge_range('A2:F2', f'Model chosen: {engine_str}', meta_format_light)
        worksheet.merge_range('G2:N2', f'Predictors: {", ".join(feat_cols)}', meta_format_light)
        
        for col_num, value in enumerate(sc.columns.values):
            worksheet.write(2, col_num, value, header_format)
            
        depth = len([c for c in sc.columns if 'date (lag' in c])
        worksheet.set_column(0, depth, 12, date_format) 
        base_col = depth + 1
        worksheet.set_column(base_col, base_col, 15) # SV Used
        worksheet.set_column(base_col+1, base_col+1, 25) # Prob
        worksheet.set_column(base_col+2, base_col+3, 25, percent_format) # Exp Ret & Risk
        worksheet.set_column(base_col+4, base_col+4, 25, percent_format) # Actual return
        worksheet.set_column(base_col+5, base_col+6, 20) # Directions
        worksheet.set_column(base_col+7, base_col+7, 35) # Rec
        worksheet.set_column(base_col+8, base_col+8, 25, percent_format) # Kelly
        worksheet.set_column(base_col+9, base_col+9, 35) # Override Note
        worksheet.set_column(base_col+10, base_col+10, 25) # Hit
        worksheet.set_column(base_col+11, base_col+11, 60) # Causality Link
        
        last_row = len(sc) + 3
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"On target"', 'format': green_format})
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"Miss"', 'format': red_format})
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"Pending"', 'format': neutral_format})
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"Hold"', 'format': neutral_format})
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"Buy"', 'format': green_format})
        worksheet.conditional_format(f'A4:Z{last_row}', {'type': 'cell', 'criteria': '==', 'value': '"Sell"', 'format': red_format})

    writer.close()
    print(f"\nSaved Formatted Scorecard to: {excel_path}")
    sys.stdout.flush()
    os._exit(0)
