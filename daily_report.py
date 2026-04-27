"""
Runs at 11:59pm UTC daily.
1. Summarizes today's trades
2. Pulls BTC price history
3. Claude analyzes patterns
4. Claude runs autonomous self-review — questions every decision, adjusts rules to improve win rate
5. Writes everything to Google Sheets
"""
import os
import json
import requests
import anthropic
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
import gspread
import kalshi_client as kalshi
import sheets_logger as sheets
import state as st

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

SHEET_ID = "1vRtAikbVlR19Ce8N1-xDIvRfbqLxZoqPyxMktEvC6OQ"
CREDS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "google_credentials.json")
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_config.json")

DEFAULT_PARAMS = {
    "min_confidence": 0.65,
    "max_price": 0.65,
    "entry_window": 8,
    "dead_zone_low": 0.45,
    "dead_zone_high": 0.55,
}

ANALYSIS_HEADERS = [
    "Date", "Total Bets", "Win Rate", "Total P&L",
    "Best Pattern", "Worst Pattern", "Recommendation", "Full Analysis"
]

client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))


def load_config():
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {}

def save_config(config):
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)

def get_params(config):
    return {**DEFAULT_PARAMS, **{k: config[k] for k in DEFAULT_PARAMS if k in config}}


def get_btc_price_history():
    try:
        import time
        since = int(time.time()) - 86400
        r = requests.get(
            "https://api.kraken.com/0/public/OHLC",
            params={"pair": "XBTUSD", "interval": 5, "since": since},
            timeout=10,
        )
        r.raise_for_status()
        candles = r.json().get("result", {}).get("XXBTZUSD", [])
        return {int(c[0]) * 1000: float(c[4]) for c in candles}
    except Exception as e:
        print(f"  [btc history] Failed: {e}")
        return {}

def btc_price_at(price_history, dt):
    if not price_history:
        return None
    target_ms = int(dt.timestamp() * 1000)
    closest_ts = min(price_history.keys(), key=lambda ts: abs(ts - target_ms))
    return price_history[closest_ts]

def btc_momentum(price_history, dt, lookback_minutes=15):
    if not price_history:
        return None
    current = btc_price_at(price_history, dt)
    past = btc_price_at(price_history, dt - timedelta(minutes=lookback_minutes))
    if current and past and past > 0:
        return round((current - past) / past * 100, 3)
    return None

def btc_day_summary(price_history):
    if not price_history:
        return "unavailable"
    prices = sorted(price_history.items())
    open_p = prices[0][1]
    close_p = prices[-1][1]
    high = max(p for _, p in prices)
    low = min(p for _, p in prices)
    move_pct = (close_p - open_p) / open_p * 100
    return (f"open=${open_p:,.0f} close=${close_p:,.0f} "
            f"high=${high:,.0f} low=${low:,.0f} "
            f"range=${high-low:,.0f} day_move={move_pct:+.2f}%")


def get_todays_trades(wb):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    try:
        ws = wb.worksheet("Trades")
        records = ws.get_all_values()
        if not records:
            return []
        headers = records[0]
        return [dict(zip(headers, r)) for r in records[1:] if r and r[0] == today]
    except Exception as e:
        print(f"  [sheets] Could not read trades: {e}")
        return []

def analyze_with_claude(trades, price_history):
    if not trades:
        return None, None, None, "No trades today."

    enriched = []
    for t in trades:
        entry_time_str = t.get("Date", "") + " " + t.get("Time", "")
        try:
            entry_dt = datetime.strptime(entry_time_str, "%Y-%m-%d %H:%M:%S UTC").replace(tzinfo=timezone.utc)
            btc_at_entry = btc_price_at(price_history, entry_dt)
            momentum = btc_momentum(price_history, entry_dt)
        except Exception:
            btc_at_entry = None
            momentum = None

        enriched.append({
            "ticker": t.get("Ticker"),
            "side": t.get("Side"),
            "entry_price": t.get("Entry Price"),
            "cost": t.get("Total Cost"),
            "pnl": t.get("P&L") or "pending",
            "exit_reason": t.get("Exit Reason") or "pending",
            "btc_price_at_entry": btc_at_entry,
            "btc_momentum_15min_before": f"{momentum}%" if momentum is not None else "unknown",
        })

    prompt = f"""You are analyzing a day of BTC 15-minute prediction market trades on Kalshi.

Trades:
{json.dumps(enriched, indent=2)}

Analyze: win rate, P&L, best pattern, worst pattern, one actionable rule change.

Respond JSON only:
{{
  "win_rate": "X%",
  "total_pnl": "$X.XX",
  "best_pattern": "one sentence",
  "worst_pattern": "one sentence",
  "recommendation": "one specific rule change",
  "full_analysis": "2-3 sentences"
}}"""

    msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=1024,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end != -1:
        raw = raw[start:end+1]
    result = json.loads(raw)
    return (
        result.get("best_pattern"),
        result.get("worst_pattern"),
        result.get("recommendation"),
        result.get("full_analysis"),
    )


def self_review(today, total_bets, win_rate, pnl, skips, price_history, config):
    """
    Claude autonomously reviews today and decides whether to adjust entry rules.
    It has full memory of recent days and consecutive no-bet streaks.
    Its sole goal is improving win rate over time.
    """
    params = get_params(config)
    consecutive_no_bet_days = config.get("consecutive_no_bet_days", 0)
    review_history = config.get("review_history", [])  # last 7 days

    btc = btc_day_summary(price_history)
    skip_sample = skips[:30] if skips else []

    history_text = ""
    if review_history:
        history_text = "Recent self-review history (newest first):\n"
        for r in reversed(review_history[-7:]):
            history_text += f"  {r['date']}: {r['bets']} bets, win_rate={r['win_rate']}, verdict={r['verdict']} — {r['reasoning']}\n"
            if r.get("changes"):
                history_text += f"    Changes made: {r['changes']}\n"

    no_bet_context = ""
    if consecutive_no_bet_days >= 2:
        no_bet_context = f"\n⚠️  The bot has gone {consecutive_no_bet_days} consecutive days WITHOUT placing a single bet."
    elif consecutive_no_bet_days == 1:
        no_bet_context = "\nThe bot placed no bets yesterday either."

    prompt = f"""You are the autonomous self-improvement engine for a BTC 15-minute Kalshi prediction market trading bot.

Your SOLE purpose is to maximize win rate over time. Every day you review performance and decide whether to keep, loosen, or tighten entry rules.

=== TODAY: {today} ===
Bets placed: {total_bets}
Win rate: {win_rate}
P&L: {pnl}
BTC conditions: {btc}
{no_bet_context}

Skipped markets today (reasons):
{json.dumps(skip_sample, indent=2) if skip_sample else "None logged (bot may have had no valid candidates)"}

=== CURRENT RULES ===
Dead zone (skip): ${params['dead_zone_low']} – ${params['dead_zone_high']}
Max price: ${params['max_price']}
Entry window: first {params['entry_window']} min of each 15-min window
Min confidence: {params['min_confidence']:.0%}

=== HISTORY ===
{history_text if history_text else "No history yet — this is day 1."}

=== YOUR JOB ===
Think critically. Ask yourself:
- If we bet today: did we win? What conditions worked or failed?
- If we didn't bet today: was the market genuinely bad, or were our rules too tight?
- If we haven't bet in {consecutive_no_bet_days} days: is this a strategy that's working, or are we being too restrictive and missing opportunities?
- Are the current rules helping or hurting win rate based on recent history?

Then make a decision. You may:
1. Keep rules as-is (market conditions justified inaction, or recent win rate is good)
2. Loosen rules (we're missing too many opportunities, or haven't bet in multiple days)
3. Tighten rules (we're betting too much on bad setups, win rate is suffering)

Be autonomous. Don't ask for permission. Make the call.

Respond with JSON only:
{{
  "verdict": "keep" | "loosen" | "tighten",
  "reasoning": "2-3 sentences — your actual conclusion, not a hedge",
  "changes": {{
    "min_confidence": <new value or null>,
    "max_price": <new value or null>,
    "entry_window": <new value or null>,
    "dead_zone_low": <new value or null>,
    "dead_zone_high": <new value or null>
  }}
}}

Rules for changes:
- Only include a key if you're actually changing it (otherwise null)
- Small moves: max_price changes by ≤0.05 per day, confidence by ≤0.05, window by ≤2 min
- Hard limits: max_price never above 0.80, min_confidence never below 0.50, entry_window never above 13
- If loosening after multiple no-bet days, move 2-3 params at once to actually make a difference"""

    msg = client.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=600,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text.strip()
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end != -1:
        raw = raw[start:end+1]
    result = json.loads(raw)

    verdict = result.get("verdict", "keep")
    reasoning = result.get("reasoning", "")
    changes = {k: v for k, v in result.get("changes", {}).items() if v is not None}

    print(f"\n[self-review] {verdict.upper()} — {reasoning}")

    # Apply changes — min_confidence cannot exceed 0.55 (floor to keep the bot finding trades)
    if changes and verdict in ("loosen", "tighten"):
        if "min_confidence" in changes:
            changes["min_confidence"] = min(changes["min_confidence"], 0.65)
        for key, val in changes.items():
            if key in params:
                print(f"  {key}: {params[key]} → {val}")
        config.update(changes)

    # Update streak
    config["consecutive_no_bet_days"] = 0 if total_bets > 0 else consecutive_no_bet_days + 1

    # Append to history (keep last 14 days)
    review_history.append({
        "date": today,
        "bets": total_bets,
        "win_rate": win_rate,
        "verdict": verdict,
        "reasoning": reasoning,
        "changes": changes if changes else None,
    })
    config["review_history"] = review_history[-14:]

    save_config(config)
    return verdict, reasoning, changes


def write_analysis(wb, today, total_bets, win_rate, total_pnl,
                   best_pattern, worst_pattern, recommendation, full_analysis):
    ws = sheets._ensure_sheet(wb, "Daily Analysis", ANALYSIS_HEADERS)
    records = ws.get_all_values()
    row = [today, total_bets, win_rate, total_pnl,
           best_pattern or "", worst_pattern or "",
           recommendation or "", full_analysis or ""]
    for i in range(1, len(records)):
        if records[i] and records[i][0] == today:
            ws.update(values=[row], range_name=f"A{i+1}:H{i+1}")
            return
    ws.append_row(row, value_input_option="USER_ENTERED")


def run():
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    print(f"=== Daily Report + Analysis {today} ===\n")

    gc = gspread.service_account(filename=CREDS_FILE)
    wb = gc.open_by_key(SHEET_ID)

    trades = get_todays_trades(wb)
    print(f"Trades today: {len(trades)}")

    total_bets = len(trades)
    pnls = [float(t["P&L"]) for t in trades if t.get("P&L") and t["P&L"] != ""]
    total_pnl = sum(pnls)
    wins = sum(1 for p in pnls if p > 0)
    win_rate = f"{wins/len(pnls)*100:.0f}%" if pnls else "N/A"
    total_spent = sum(float(t["Total Cost"]) for t in trades if t.get("Total Cost"))

    print(f"Win rate:    {win_rate}")
    print(f"Total P&L:   ${total_pnl:+.2f}")
    print(f"Total spent: ${total_spent:.2f}")

    print("\nFetching BTC price history...")
    price_history = get_btc_price_history()
    print(f"  Got {len(price_history)} price points")

    print("\nAsking Claude to analyze patterns...")
    best_pattern, worst_pattern, recommendation, full_analysis = analyze_with_claude(trades, price_history)
    print(f"  Best pattern:    {best_pattern}")
    print(f"  Worst pattern:   {worst_pattern}")
    print(f"  Recommendation:  {recommendation}")

    sheets.log_daily_summary(
        total_bets, total_spent, 0, total_pnl,
        sum(1 for t in trades if "Take-profit" in (t.get("Exit Reason") or "")),
        sum(1 for t in trades if "Stop-loss" in (t.get("Exit Reason") or "")),
        sum(1 for t in trades if not t.get("Exit Reason")),
    )
    write_analysis(
        wb, today, total_bets, win_rate, f"${total_pnl:+.2f}",
        best_pattern, worst_pattern, recommendation, full_analysis
    )

    # Autonomous self-review — runs every day, not just on zero-bet days
    print("\nRunning autonomous self-review...")
    skips = st.get_daily_skips()
    config = load_config()
    verdict, reasoning, changes = self_review(
        today, total_bets, win_rate, f"${total_pnl:+.2f}",
        skips, price_history, config
    )
    if changes:
        print(f"  → Rules updated for tomorrow.")
    else:
        print(f"  → No rule changes.")

    print("\nUpdating P&L chart...")
    sheets.update_pnl_chart(wb)

    balance = kalshi.get_balance()
    print(f"\nAccount balance: ${balance.get('balance', 0) / 100:.2f}")
    print("→ Written to Google Sheets.")

if __name__ == "__main__":
    run()
