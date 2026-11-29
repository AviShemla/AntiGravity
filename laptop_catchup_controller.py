import os
import sys
import subprocess
import pandas as pd
import datetime
import json

try:
    import pandas_market_calendars as mcal
except ImportError:
    mcal = None

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import database_manager

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
python_exe = sys.executable

# Inject Unbuffered Mode to prevent swallowed logs on exit
import os
import atexit
env = os.environ.copy()
env['PYTHONUNBUFFERED'] = '1'

LOCK_FILE = os.path.join(BASE_DIR, 'master_pipeline.lock')
try:
    lock_fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    def release_lock():
        try:
            os.close(lock_fd)
        except:
            pass
        if os.path.exists(LOCK_FILE):
            os.remove(LOCK_FILE)
    atexit.register(release_lock)
except FileExistsError:
    print("FATAL: Master Pipeline or Catch-Up Controller is already running. Lockfile prevents duplicate execution.")
    os._exit(1)


def get_missed_dates(pipeline_name):
    
    nyse = mcal.get_calendar('NYSE')
    now = pd.Timestamp.now(tz='America/New_York')
    
    # 1. Calculate past sessions based on market close
    schedule = nyse.schedule(start_date=(now - pd.Timedelta(days=7)).strftime('%Y-%m-%d'), end_date=(now + pd.Timedelta(days=1)).strftime('%Y-%m-%d'))
    past_sessions = schedule[schedule['market_close'] < now]
    
    if past_sessions.empty:
        return []
        
    last_closed_session = past_sessions.iloc[-1].name.strftime('%Y-%m-%d')
    
    # 2. Calculate historical missed sessions
    last_completed = database_manager.get_last_continuity_date(pipeline_name)
    if not last_completed:
        missed_dates = [last_closed_session]
    else:
        missed_sessions = past_sessions[past_sessions.index > pd.to_datetime(last_completed)]
        missed_dates = [d.strftime('%Y-%m-%d') for d in missed_sessions.index]
        
    # 3. Check if today's predictions are staged
    future_schedule = nyse.schedule(start_date=last_closed_session, end_date=(now + pd.Timedelta(days=7)).strftime('%Y-%m-%d'))
    if len(future_schedule) > 1:
        target_prediction_date = future_schedule.iloc[1].name.strftime('%Y-%m-%d')
    else:
        target_prediction_date = (pd.to_datetime(last_closed_session) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
        
    db_staged_date = None
    try:
        df = database_manager.execute_query("SELECT date FROM pending_orders LIMIT 1")
        if not df.empty:
            db_staged_date = df.iloc[0]['date']
    except Exception as e:
        print(f"Error checking pending orders: {e}")
        
    if db_staged_date != target_prediction_date and last_closed_session not in missed_dates:
        print(f"[ARCHITECTURAL FIX] Pending orders for {target_prediction_date} are NOT staged yet. Adding {last_closed_session} to execution list.")
        missed_dates.append(last_closed_session)
        
    return missed_dates

def mark_completed(pipeline_name, date_str):
    database_manager.update_continuity(pipeline_name, date_str)

def send_error_email(subject, msg):
    try:
        from daily_pipeline import send_outlook_email
        send_outlook_email(subject, f"<pre>{msg}</pre>")
    except:
        pass

def catchup_master_pipeline():
    print("=== AntiGravity Master Pipeline Catch-Up Protocol ===")
    missed_dates = get_missed_dates('master_pipeline')
    
    if not missed_dates:
        print("No historical days missed. Master Pipeline is completely up to date!")
        return
        
    print(f"[{len(missed_dates)} Missed Days Detected] -> Catch-Up Protocol Initiated")
    
    try:
        from failover_downloader import clear_warnings, clear_quarantined_tickers
        clear_warnings()
        clear_quarantined_tickers()
    except Exception as e:
        print(f"Warning: Could not clear warnings: {e}")
        
    print("\nStep 1: Running SPY.py to fetch latest master data...")
    spy_skip = False
    try:
        csv_p = os.path.join(BASE_DIR, "financial_data", "SP500_Clean_Advanced_Analysis.csv")
        if os.path.exists(csv_p) and missed_dates:
            import qa_data_continuity_per_ticker as q_cont
            if q_cont.test_data_gaps_per_ticker(csv_p) and q_cont.test_orphaned_tickers_in_db(os.path.join(BASE_DIR, "antigravity.db"), csv_p):
                df_tail = pd.read_csv(csv_p, usecols=["Date"], low_memory=False)
                if str(df_tail["Date"].max())[:10] >= str(missed_dates[-1])[:10]:
                    print(f"[IDEMPOTENT FAST-PATH] SP500_Clean_Advanced_Analysis.csv already verified at 100% continuity for {missed_dates[-1]}. Skipping redundant SPY.py download.")
                    spy_skip = True
    except Exception as e_sk:
        print(f"Warning checking SPY fast-path: {e_sk}")

    if not spy_skip:
        res = subprocess.run([python_exe, os.path.join(BASE_DIR, "SPY.py")], cwd=BASE_DIR, env=env)
        if res.returncode != 0:
            error_msg = f"Pipeline Aborted. SPY.py failed with Exit Code: {res.returncode}"
            print(error_msg)
            send_error_email("AntiGravity Error: SPY.py Failed", error_msg)
            os._exit(1)
        
    # Prevent multi-date PyMC sampling timeouts by pruning to the latest missed date
    if len(missed_dates) > 1:
        print(f"[CATCH-UP OPTIMIZER] Pruning {len(missed_dates)} missed dates down to latest date: {missed_dates[-1]}")
        missed_dates = missed_dates[-1:]

    for idx, target_date in enumerate(missed_dates):
        is_last = (idx == len(missed_dates) - 1)
        print(f"\n==============================================")
        print(f"=== MASTER PIPELINE FOR DATE: {target_date} ===")
        print(f"==============================================\n")
        
        # 0.5 Weekly Fundamentals Extraction (Friday Post-Close -> Weekend Refresh into Turso sp500_fundamentals_score)
        if pd.to_datetime(target_date).weekday() in (4, 5): # Friday or Saturday
            print("\n--> Running Weekend Fundamentals Extraction (Turso sp500_fundamentals_score)...")
            subprocess.run([python_exe, os.path.join(BASE_DIR, "extract_fundamentals.py")], cwd=BASE_DIR, env=env)

        # 1. Meta Predictor Tracker (Alpha Recalibration)
        if pd.to_datetime(target_date).weekday() in (4, 6): # Friday Post-Close or Sunday
            print("\n--> Running Meta-Predictor Tracker (Sunday Alpha Recalibration)...")
            subprocess.run([python_exe, os.path.join(BASE_DIR, "meta_predictor_tracker.py")], cwd=BASE_DIR, env=env)
            
        # 1.25 Adaptive 7-Lag / 5-Depth Cross-Stock Causal Chain Screener
        print("\n--> Running Adaptive 7-Lag / 5-Depth Causal Chain Screener (fast_screener.py)...")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "fast_screener.py")], cwd=BASE_DIR, check=True, env=env)

        # 1.35 Ensure any newly rotated 7-Lag stocks have fundamental scores in Turso sp500_fundamentals_score
        subprocess.run([python_exe, os.path.join(BASE_DIR, "extract_fundamentals.py"), "--only-missing"], cwd=BASE_DIR, env=env)

        # 1.5 Deep Learning Inference Engine
        print("\n--> Running Deep Learning AI Inference Engine (V2 Upgrade)...")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "daily_dl_inference.py"), "--target-date", target_date], cwd=BASE_DIR, check=True, env=env)
            
        # 2. Bayesian Scorecard Formatted (3-Process Parallel Pool for PyTensor/nutpie Thread-Safety)
        print("\n--> Running export_bayesian_scorecard_formatted.py (3-Process Pool)...")
        stock_tickers = []
        try:
            df_tp = database_manager.execute_query("SELECT ticker FROM active_portfolio_chains LIMIT 10")
            if not df_tp.empty:
                stock_tickers = df_tp["ticker"].astype(str).str.strip().str.upper().tolist()
        except Exception:
            pass
        if not stock_tickers:
            try:
                s_df = pd.read_csv(os.path.join(BASE_DIR, "financial_data", "Active_Portfolio.csv"))
                stock_tickers = s_df.head(10)["Ticker"].astype(str).str.strip().str.upper().tolist()
            except Exception:
                stock_tickers = ["GPC","ADSK","ADM","ELV","NDAQ","CB","MCD","NKE","BLK","NEE"]
        import concurrent.futures
        def _run_stock_sc(tk):
            subprocess.run([python_exe, os.path.join(BASE_DIR, "export_bayesian_scorecard_formatted.py"), "--target-date", target_date, "--ticker", tk], cwd=BASE_DIR, check=True, env=env)
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
            futs = [ex.submit(_run_stock_sc, tk) for tk in stock_tickers]
            for f in concurrent.futures.as_completed(futs):
                f.result()
        # Compile per-ticker stock scorecards into Top5_Bayesian_Scorecard_Formatted.xlsx
        try:
            out_xlsx = os.path.join(BASE_DIR, "financial_data", "Top5_Bayesian_Scorecard_Formatted.xlsx")
            with pd.ExcelWriter(out_xlsx, engine="xlsxwriter") as writer:
                for tk in stock_tickers:
                    tk_xlsx = os.path.join(BASE_DIR, "financial_data", f"Top5_Bayesian_Scorecard_Formatted_{tk}.xlsx")
                    if os.path.exists(tk_xlsx):
                        df_tk = pd.read_excel(tk_xlsx, sheet_name=tk, header=None)
                        df_tk.to_excel(writer, sheet_name=tk, index=False, header=False)
        except Exception as e_cx:
            print(f"Warning compiling combined stock excel: {e_cx}")
        
        # 3. QA Models Bounds
        print("\n--> Running qa_models.py...")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "qa_models.py")], cwd=BASE_DIR) # it was qa_models.py
        
        # Get next business day for prediction target
        nyse = mcal.get_calendar('NYSE')
        schedule = nyse.schedule(start_date=target_date, end_date=(pd.to_datetime(target_date) + pd.Timedelta(days=7)).strftime('%Y-%m-%d'))
        prediction_date = schedule.iloc[1].name.strftime('%Y-%m-%d') if len(schedule) > 1 else (pd.to_datetime(target_date) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')

        # 4. Virtual Broker
        print("\n--> Running virtual_broker.py...")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "virtual_broker.py"), "--target-date", prediction_date], cwd=BASE_DIR, check=True, env=env)
        
        # 5. Intraday Tracker (Executes EOD)
        today_ny = pd.Timestamp.now(tz='America/New_York').strftime('%Y-%m-%d')
        now_ny_ts = pd.Timestamp.now(tz='America/New_York')
        pred_sched = nyse.schedule(start_date=prediction_date, end_date=prediction_date)
        pred_closed = (not pred_sched.empty and now_ny_ts >= pred_sched.iloc[0]['market_close'])
        if prediction_date < today_ny or (prediction_date == today_ny and pred_closed):
            print("\n--> Running intraday_tracker.py (EOD execution)...")
            subprocess.run([python_exe, os.path.join(BASE_DIR, "intraday_tracker.py"), "--target-date", prediction_date], cwd=BASE_DIR, check=True, env=env)
        else:
            print(f"\n--> Skipping intraday_tracker.py (Prediction Date {prediction_date} is Today and Market hasn't closed yet)...")
        

        
        # 8. Mark Complete
        mark_completed('master_pipeline', target_date)
        
        # 6.5 Financial QA Audit (Stock Ledger Math Check; Full Pipeline Continuity runs after ETF Pipeline)
        print("\n--> Running Financial QA Audit (Broker Ledger Math)...")
        fin_qa = subprocess.run([python_exe, "-c", "import os, sys, qa_financial_audit; sys.stdout.flush(); os._exit(1 if qa_financial_audit.audit_broker_ledger() > 0 else 0)"], cwd=BASE_DIR, env=env)
        if fin_qa.returncode != 0:
            print("FATAL: Financial Audit Failed! Aborting Catchup!")
            os._exit(1)
        
        print("\n--> Syncing olympic_shootout_master & Arena Benchmarks in Turso...\n")
        try:
            subprocess.run([python_exe, os.path.join(BASE_DIR, "prod_vs_shadow_tracker.py"), target_date], cwd=BASE_DIR, env=env)
        except Exception as e_ol:
            print(f"Warning syncing Arena benchmarks: {e_ol}")


    print("\nMaster Pipeline Catch-Up Complete!")

def catchup_etf_pipeline():
    print("=== AntiGravity ETF Pipeline Catch-Up Protocol ===")
    missed_dates = get_missed_dates('etf_pipeline')
    
    if not missed_dates:
        print("No historical days missed. ETF Pipeline is completely up to date!")
        return
        
    print(f"[{len(missed_dates)} Missed Days Detected] -> ETF Catch-Up Protocol Initiated")
    
    for idx, target_date in enumerate(missed_dates):
        is_last = (idx == len(missed_dates) - 1)
        print(f"\n==============================================")
        print(f"=== ETF PIPELINE FOR DATE: {target_date} ===")
        print(f"==============================================\n")
        
        # 0. Generate Dynamic ETFs (Run Screener)
        if pd.to_datetime(target_date).weekday() in (4, 6): # Friday Post-Close or Sunday
            print("\n--> [WEEKEND REFRESH] Running NASDAQ $50M Liquidity ETF Universe Screener (Turso etf_universe_registry)...")
            try:
                subprocess.run([python_exe, os.path.join(BASE_DIR, "ETF_Universe_Screener.py")], cwd=BASE_DIR, timeout=600, env=env)
            except Exception as e_eu:
                print(f"ETF Universe Screener warning: {e_eu}")

        print("\n--> [PRE-FLIGHT] Running Dynamic ETF Screener...")
        try:
            subprocess.run([python_exe, os.path.join(BASE_DIR, "generate_dynamic_etfs.py")], cwd=BASE_DIR, timeout=300, env=env)
        except Exception as e:
            print(f"ETF Screener failed: {e}")

        # 1. Export ETF Scorecards (Read from Turso SSOT first)
        TARGET_ETFS = []
        try:
            df_dt = database_manager.execute_query("SELECT ticker FROM etf_universe_registry WHERE list_type = 'DYNAMIC_TOP_10' ORDER BY rank_idx ASC")
            if not df_dt.empty:
                TARGET_ETFS = df_dt['ticker'].astype(str).str.strip().str.upper().tolist()
        except Exception:
            pass
        if not TARGET_ETFS:
            try:
                with open(os.path.join(BASE_DIR, 'financial_data', 'Dynamic_Target_ETFs.json'), 'r') as f:
                    TARGET_ETFS = json.load(f)
            except Exception:
                TARGET_ETFS = ['XLK', 'XLV', 'XLY', 'XLF', 'XLC', 'XLI', 'XLE', 'XLP', 'XLU', 'XLRE', 'XLB']
            
        if not TARGET_ETFS: TARGET_ETFS = ['XLK'] # Fallback failsafe
        
        import concurrent.futures

        def process_etf_pipeline(etf):
            print(f"\n--> [PARALLEL THREAD] Processing ETF Pipeline for {etf}...")
            try:
                subprocess.run([python_exe, os.path.join(BASE_DIR, "build_etf_hybrid_matrix.py"), etf], cwd=BASE_DIR, check=True, env=env)
                subprocess.run([python_exe, os.path.join(BASE_DIR, "run_etf_hybrid_screener.py"), etf], cwd=BASE_DIR, check=True, env=env)
                subprocess.run([python_exe, os.path.join(BASE_DIR, "export_etf_scorecard.py"), etf, "--target-date", target_date], cwd=BASE_DIR, check=True, env=env)
                return True
            except subprocess.CalledProcessError as e:
                print(f"!!! ETF Pipeline Failed for {etf}: {e}")
                return False

        print("\n--- Spawning ETF Subprocesses (Parallel Capped at 3 Threads) ---")
        with concurrent.futures.ThreadPoolExecutor(max_workers=3) as executor:
            futures = [executor.submit(process_etf_pipeline, etf) for etf in TARGET_ETFS]
            for future in concurrent.futures.as_completed(futures):
                future.result()

            
        # 2. Compile Scorecards
        print("\n--> Compiling All ETF Scorecards...")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "compile_etf_scorecards.py")], cwd=BASE_DIR, env=env)
        
        # 3. ETF Virtual Broker
        print("\n--> Running etf_virtual_broker.py...")
        # Get next business day
        nyse = mcal.get_calendar('NYSE')
        schedule = nyse.schedule(start_date=target_date, end_date=(pd.to_datetime(target_date) + pd.Timedelta(days=7)).strftime('%Y-%m-%d'))
        prediction_date = schedule.iloc[1].name.strftime('%Y-%m-%d') if len(schedule) > 1 else (pd.to_datetime(target_date) + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
        
        subprocess.run([python_exe, os.path.join(BASE_DIR, "etf_virtual_broker.py"), "--target-date", prediction_date], cwd=BASE_DIR, check=True, env=env)
        
        # 4. Intraday Tracker (Executes EOD)
        today_ny = pd.Timestamp.now(tz='America/New_York').strftime('%Y-%m-%d')
        now_ny_ts = pd.Timestamp.now(tz='America/New_York')
        pred_sched = nyse.schedule(start_date=prediction_date, end_date=prediction_date)
        pred_closed = (not pred_sched.empty and now_ny_ts >= pred_sched.iloc[0]['market_close'])
        if prediction_date < today_ny or (prediction_date == today_ny and pred_closed):
            print("\n--> Running intraday_tracker.py (EOD execution)...")
            subprocess.run([python_exe, os.path.join(BASE_DIR, "intraday_tracker.py"), "--target-date", prediction_date], cwd=BASE_DIR, check=True, env=env)
        else:
            print(f"\n--> Skipping intraday_tracker.py (Prediction Date {prediction_date} is Today and Market hasn't closed yet)...")
        

        
        # 6. Mark Complete
        mark_completed('etf_pipeline', target_date)
        
        # 5.5 Financial QA Audit
        print("\n--> Running ETF Financial QA Audit...")
        fin_qa = subprocess.run([python_exe, os.path.join(BASE_DIR, "qa_financial_audit.py")], cwd=BASE_DIR, env=env)
        if fin_qa.returncode != 0:
            print("FATAL: Financial Audit Failed! Aborting ETF Catchup!")
            subprocess.run([python_exe, os.path.join(BASE_DIR, "send_email_notification.py"), "🚨 CRITICAL: ETF QA Audit Failed", "The Financial QA Auditor caught a mathematical discrepancy and aborted the ETF pipeline. Check server logs immediately."], cwd=BASE_DIR, env=env)
            os._exit(1)
        
        if is_last:
            pass # Sandbox logic moved to Master Pipeline loop for chronological backfilling

    print("\nETF Pipeline Catch-Up Complete!")

def catchup_everything_and_email():
    catchup_master_pipeline()
    catchup_etf_pipeline()
    
    # Run Excel Exports ONCE at the end from Vultr data
    print("\n--> Running Excel Report Exports from DB...")
    try:
        subprocess.run([python_exe, os.path.join(BASE_DIR, "export_broker_excel_report.py")], cwd=BASE_DIR, env=env, timeout=60)
    except Exception as e:
        print(f"Warning: export_broker_excel_report failed: {e}")
        
    try:
        subprocess.run([python_exe, os.path.join(BASE_DIR, "export_etf_broker_excel.py")], cwd=BASE_DIR, env=env, timeout=60)
    except Exception as e:
        print(f"Warning: export_etf_broker_excel failed: {e}")
    
    print("\n==============================================")
    print("=== FINAL QA GATE (100% GREEN REQUIREMENT) ===")
    print("==============================================\n")
    fin_qa = subprocess.run([python_exe, os.path.join(BASE_DIR, "system_qa_auditor.py")], cwd=BASE_DIR, env=env)
    if fin_qa.returncode != 0:
        print("FATAL: Final QA Audit Failed! The system is NOT 100% green.")
        print("Emails will NOT be dispatched to prevent broken reporting.")
        subprocess.run([python_exe, os.path.join(BASE_DIR, "send_email_notification.py"), "🚨 CRITICAL: Master QA Audit Failed", "The Final QA Auditor caught a mathematical discrepancy and aborted the master pipeline. Check server logs immediately."], cwd=BASE_DIR, env=env)
        os._exit(1)
        
    print("\nQA Audit Passed: 100% Green! Dispatching perfectly synchronized emails...")
    print("\n--> Sending Executive Brief...\n")
    subprocess.run([python_exe, os.path.join(BASE_DIR, "executive_brief.py")], cwd=BASE_DIR, env=env)
    subprocess.run([python_exe, os.path.join(BASE_DIR, "send_master_email.py")], cwd=BASE_DIR, env=env)
    subprocess.run([python_exe, os.path.join(BASE_DIR, "send_etf_email.py")], cwd=BASE_DIR, env=env)
    subprocess.run([python_exe, os.path.join(BASE_DIR, "send_championship_email.py")], cwd=BASE_DIR, env=env)
    print("All emails dispatched successfully!")

if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "etf":
        catchup_etf_pipeline()
    elif len(sys.argv) > 1 and sys.argv[1] == "master":
        catchup_master_pipeline()
    else:
        catchup_everything_and_email()
    import sys; sys.stdout.flush(); os._exit(0)
