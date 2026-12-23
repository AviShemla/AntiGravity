import email_utils
import subprocess
import sys
import os
import re
import pandas as pd
import json

# ==========================================
# CONFIGURATION
# ==========================================
# Put your target email address here!
RECIPIENT_EMAIL = "avi.shemla@gmail.com"
# ==========================================

import datetime
import os
import sys
try:
    import pandas_market_calendars as mcal
    import pandas as pd
    
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))
    ledger_path = os.path.join(BASE_DIR, 'financial_data', 'Capital_Ledger_Dynamic.csv')
    
    nyse = mcal.get_calendar('NYSE')
    now = pd.Timestamp.now(tz='America/New_York')
    
    # Get recent schedule and find the most recent completed session
    past = now - pd.Timedelta(days=7)
    future = now + pd.Timedelta(days=7)
    schedule = nyse.schedule(start_date=past.strftime('%Y-%m-%d'), end_date=future.strftime('%Y-%m-%d'))
    
    past_sessions = schedule[schedule['market_close'] < now]
    if past_sessions.empty:
        print("No completed market sessions found in the last 7 days. Skipping.")
        import sys; sys.stdout.flush(); os._exit(0)
        
    last_completed_session = past_sessions.iloc[-1]
    
    # The ledger records the PREDICTION date, which is the NEXT valid market session
    next_sessions = schedule[schedule.index > last_completed_session.name]
    if next_sessions.empty:
        prediction_date_str = (last_completed_session.name + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
    else:
        prediction_date_str = next_sessions.iloc[0].name.strftime('%Y-%m-%d')
    
    # Check Ledger State — SOURCE OF TRUTH: Turso DB
    try:
        import database_manager
        df_led = database_manager.get_ledger("Dynamic")
        if not df_led.empty and str(df_led['Date'].iloc[-1]) == prediction_date_str:
            print(f"[IDEMPOTENT RUN] Pipeline already executed for {prediction_date_str}. Proceeding to recalculate and overwrite if Integrity Check passes.")
    except Exception as e_db:
        print(f"[TURSO CHECK WARNING] Could not query Dynamic ledger: {e_db}")

            
except ImportError:
    pass

def send_outlook_email(subject, html_body, attachment_path=None, logo_path=None):
    try:
        import win32com.client
        outlook = email_utils.MockOutlook()
        mail = outlook.CreateItem(0)
        
        for account in outlook.Session.Accounts:
            if "gmail.com" in account.SmtpAddress.lower():
                mail.SendUsingAccount = account
                break
                
        mail.To = RECIPIENT_EMAIL
        mail.Subject = subject
        
        if logo_path and os.path.exists(logo_path):
            attachment = mail.Attachments.Add(logo_path)
            attachment.PropertyAccessor.SetProperty("http://schemas.microsoft.com/mapi/proptag/0x3712001E", "oracle_logo")
            
        mail.HTMLBody = html_body
        if attachment_path:
            for att in attachment_path.split(';'):
                if os.path.exists(att):
                    mail.Attachments.Add(att)
        mail.Send()
        print(f"Summary email successfully sent via Outlook to {RECIPIENT_EMAIL}!")
    except Exception as e:
        print(f"Failed to send email via Outlook. Error: {e}")

if __name__ == '__main__':
    try:
        import laptop_catchup_controller
        laptop_catchup_controller.catchup_master_pipeline()
        laptop_catchup_controller.catchup_etf_pipeline()
        print("\n--- Synchronizing Yahoo Finance Daily Bars to Turso (`yahoo_daily_prices`) ---")
        sync_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sync_yahoo_daily_prices.py")
        if os.path.exists(sync_script):
            subprocess.run([sys.executable, sync_script], cwd=os.path.dirname(os.path.abspath(__file__)), check=False)
        print("\nAll AntiGravity Nightly Single-Stock Protocols Completed Successfully.")
        import sys; sys.stdout.flush(); os._exit(0)
    except Exception as e_fatal:
        import traceback
        traceback.print_exc()
        import sys; sys.stdout.flush(); os._exit(1)


