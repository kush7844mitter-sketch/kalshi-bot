"""
Runs every Sunday at 11:59pm UTC.
1. Reviews the full week of trades
2. Pulls BTC price history for the week
3. Claude writes a detailed plain-English report + one rule change for next week
4. Writes to Google Sheets: Weekly Report tab + Strategy Log tab
"""
import os
import json
import time
import requests
import anthropic
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
import gspread
import kalshi_client as kalshi
import sheets_logger as sheets

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

SHEET_ID = "1vRtAikbVlR19Ce8N1-xDIvRfbqLxZoqPyxMktEvC6OQ"
CREDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_credentials.json")

WEEKLY_HEADERS = [
    "Week", "Trades", "Wins", "Losses", "Win Rate",
    "Total Spent", "Total P&L", "Best Day", "Worst Day", "Report"
]

STRATEGY_LOG_HEADERS = [
    "Week", "Previous Rule", "New Rule", "Reason", "Win Rate Before", "Win Rate After"
]

client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

def get_week_label():
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=7)
    return f"{start.strftime('%b %d')} – {now.strftime('%b %d, %Y')}"

def get_btc_week_history():
    """Fetch BTC 15-min candles for the past 7 days from Kraken."""
    try:
        since = int(time.time()) - 7 * 86400
        r = requests.get(
            "https://api.kraken.com/0/public/OHLC",
            params={"pair": "XBTUSD", "interval": 15, "since": since},
            timeout=10,
        )
        r.raise_for_status()
        candles = r.json().get("result", {}).get("XXBTZUSD", [])
        return {int(c[0]) * 1000: float(c[4]) for c in candles}
    except Exception as e:
        print(f"  [btc week] Failed: {e}")
        return {}

def btc_price_at(price_history, dt):
    if not price_history:
        return None
    target_ms = int(dt.timestamp() * 1000)
    closest = min(price_history.keys(), key=lambda ts: abs(ts - target_ms))
    return price_history[closest]

def btc_momentum(price_history, dt, minutes=15):
    current = btc_price_at(price_history, dt)
    past = btc_price_at(price_history, dt - timedelta(minutes=minutes))
    if current and past and past > 0:
        return round((current - past) / past * 100, 3)
    return None

def get_week_trades(wb):
    """Pull this week's trades from the Trades sheet."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%Y-%m-%d")
    try:
        ws = wb.worksheet("Trades")
        records = ws.get_all_values()
        if not records:
            return []
        headers = records[0]
        rows = [dict(zip(headers, r)) for r in records[1:]
                if r and r[0] >= cutoff]
        return rows
    except Exception as e:
        print(f"  [sheets] Could not read trades: {e}")
        return []

def get_current_strategy(wb):
    """Pull the most recent strategy from Strategy Log."""
    try:
        ws = wb.worksheet("Strategy Log")
        records = ws.get_all_values()
        if len(records) < 2:
            return "Base strategy: dead zone $0.45-$0.55, max price $0.65, entry within 8 min, $1 max bet."
        last = records[-1]
        return f"Current rule change in effect: {last[2] if len(last) > 2 else 'N/A'}"
    except Exception:
        return "Base strategy: dead zone $0.45-$0.55, max price $0.65, entry within 8 min, $1 max bet."

def analyze_week_with_claude(trades, price_history, current_strategy, week_label):
    """Full week analysis + plain English report + one rule change."""
    if not trades:
        return {
            "report": "No trades this week. Account needs funding.",
            "win_rate": "N/A",
            "total_pnl": "$0.00",
            "best_day": "N/A",
            "worst_day": "N/A",
            "rule_change": {"previous": "N/A", "new": "N/A", "reason": "No data yet"},
        }

    enriched = []
    for t in trades:
        entry_time_str = t.get("Date", "") + " " + t.get("Time", "")
        try:
            entry_dt = datetime.strptime(entry_time_str, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
            btc_entry = btc_price_at(price_history, entry_dt)
            momentum_15 = btc_momentum(price_history, entry_dt, 15)
            momentum_30 = btc_momentum(price_history, entry_dt, 30)
            hour_utc = entry_dt.hour
        except Exception:
            btc_entry = None
            momentum_15 = None
            momentum_30 = None
            hour_utc = None

        pnl = float(t["P&L"]) if t.get("P&L") and t["P&L"] != "" else None
        enriched.append({
            "date": t.get("Date"),
            "hour_utc": hour_utc,
            "side": t.get("Side"),
            "entry_price": t.get("Entry Price"),
            "pnl": pnl,
            "exit_reason": t.get("Exit Reason") or "expired",
            "btc_price_at_entry": btc_entry,
            "btc_momentum_15min": f"{momentum_15}%" if momentum_15 is not None else "unknown",
            "btc_momentum_30min": f"{momentum_30}%" if momentum_30 is not None else "unknown",
            "outcome": "win" if pnl and pnl > 0 else ("loss" if pnl and pnl < 0 else "pending"),
        })

    prompt = f"""You are a trading analyst reviewing a week of BTC 15-minute prediction market trades on Kalshi.

Week: {week_label}
Current strategy: {current_strategy}

Trades data:
{json.dumps(enriched, indent=2)}

Write a detailed weekly report in plain English that the trader can easily understand. Cover:

1. Overall performance (wins, losses, win rate, total P&L)
2. What worked — specific conditions where we won most (time of day, BTC momentum, YES vs NO, entry price range)
3. What didn't work — specific conditions where we lost most
4. The most interesting pattern you noticed
5. How this week compares to what the strategy expected
6. ONE specific rule change for next week with clear reasoning (be specific — exact numbers)
7. What to watch for next week

Write the report conversationally, like you're explaining it to someone who understands betting but not technical trading. Be specific with numbers. Don't be vague.

Then provide a JSON block at the end:
```json
{{
  "win_rate": "X%",
  "total_pnl": "$X.XX",
  "best_day": "YYYY-MM-DD",
  "worst_day": "YYYY-MM-DD",
  "rule_change_previous": "exact current rule being changed",
  "rule_change_new": "exact new rule",
  "rule_change_reason": "one sentence"
}}
```"""

    msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        messages=[{"role": "user", "content": prompt}],
    )
    full_text = msg.content[0].text.strip()

    # Split report from JSON
    report_text = full_text
    rule_change = {"previous": "N/A", "new": "N/A", "reason": "N/A"}
    win_rate = "N/A"
    total_pnl = "$0.00"
    best_day = "N/A"
    worst_day = "N/A"

    if "```json" in full_text:
        parts = full_text.split("```json")
        report_text = parts[0].strip()
        try:
            json_str = parts[1].split("```")[0].strip()
            data = json.loads(json_str)
            win_rate = data.get("win_rate", "N/A")
            total_pnl = data.get("total_pnl", "$0.00")
            best_day = data.get("best_day", "N/A")
            worst_day = data.get("worst_day", "N/A")
            rule_change = {
                "previous": data.get("rule_change_previous", "N/A"),
                "new": data.get("rule_change_new", "N/A"),
                "reason": data.get("rule_change_reason", "N/A"),
            }
        except Exception:
            pass

    return {
        "report": report_text,
        "win_rate": win_rate,
        "total_pnl": total_pnl,
        "best_day": best_day,
        "worst_day": worst_day,
        "rule_change": rule_change,
    }

def write_weekly_report(wb, week_label, trades, win_rate, total_pnl,
                        best_day, worst_day, report_text):
    ws = sheets._ensure_sheet(wb, "Weekly Reports", WEEKLY_HEADERS)
    wins = sum(1 for t in trades if t.get("P&L") and float(t["P&L"]) > 0)
    losses = sum(1 for t in trades if t.get("P&L") and float(t["P&L"]) < 0)
    total_spent = sum(float(t["Total Cost"]) for t in trades if t.get("Total Cost"))
    ws.append_row([
        week_label, len(trades), wins, losses, win_rate,
        round(total_spent, 2), total_pnl, best_day, worst_day, report_text
    ], value_input_option="USER_ENTERED")

def write_strategy_log(wb, week_label, rule_change, win_rate_before):
    ws = sheets._ensure_sheet(wb, "Strategy Log", STRATEGY_LOG_HEADERS)
    ws.append_row([
        week_label,
        rule_change["previous"],
        rule_change["new"],
        rule_change["reason"],
        win_rate_before,
        "",  # Win Rate After — filled next week
    ], value_input_option="USER_ENTERED")

    # Fill in last week's "Win Rate After" if it exists
    records = ws.get_all_values()
    if len(records) >= 3:
        last_row = len(records)
        ws.update_cell(last_row - 1, 6, win_rate_before)

def run():
    week_label = get_week_label()
    print(f"=== Weekly Report: {week_label} ===\n")

    gc = gspread.service_account(filename=CREDS_FILE)
    wb = gc.open_by_key(SHEET_ID)

    trades = get_week_trades(wb)
    current_strategy = get_current_strategy(wb)
    print(f"Trades this week: {len(trades)}")
    print(f"Current strategy: {current_strategy}\n")

    print("Fetching BTC 15-min history for the week...")
    price_history = get_btc_week_history()
    print(f"  Got {len(price_history)} candles\n")

    print("Claude analyzing the week...")
    result = analyze_week_with_claude(trades, price_history, current_strategy, week_label)

    print(f"\nWin rate:   {result['win_rate']}")
    print(f"Total P&L:  {result['total_pnl']}")
    print(f"Rule change: {result['rule_change']['previous']} → {result['rule_change']['new']}")
    print(f"Reason: {result['rule_change']['reason']}\n")
    print("--- Report Preview ---")
    print(result["report"][:500] + "...")

    write_weekly_report(wb, week_label, trades,
                        result["win_rate"], result["total_pnl"],
                        result["best_day"], result["worst_day"], result["report"])

    write_strategy_log(wb, week_label, result["rule_change"], result["win_rate"])

    balance = kalshi.get_balance()
    print(f"\nAccount balance: ${balance.get('balance', 0) / 100:.2f}")
    print("→ Written to Google Sheets (Weekly Reports + Strategy Log tabs).")

if __name__ == "__main__":
    run()
