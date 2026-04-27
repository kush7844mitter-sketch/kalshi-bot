"""
Records real Kalshi KXBTC15M market prices every minute.
Add to cron alongside bot_15m.py to build a real price history database.

Run: python3 price_recorder.py
Cron (same schedule as bot): * 13-22 * * * /path/to/venv/bin/python3 /path/to/price_recorder.py

Output: price_history.jsonl — one JSON line per market snapshot.
"""
import os
import json
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

import kalshi_client as kalshi

HISTORY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "price_history.jsonl")


def run():
    try:
        markets = kalshi.get_markets_from_events(limit=20, series_ticker="KXBTC15M")
    except Exception as e:
        print(f"[recorder] fetch failed: {e}")
        return

    now = datetime.now(timezone.utc)
    recorded = 0

    for m in markets:
        close_str = m.get("close_time", "")
        status    = m.get("status", "")
        if status not in ("open", "active"):
            continue

        try:
            close_dt = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
            minutes_left = (close_dt - now).total_seconds() / 60
            if minutes_left < 0 or minutes_left > 16:
                continue
        except Exception:
            continue

        row = {
            "ts":           now.isoformat(),
            "ticker":       m.get("ticker"),
            "close_time":   close_str,
            "minutes_left": round(minutes_left, 2),
            "yes_bid":      m.get("yes_bid_dollars"),
            "yes_ask":      m.get("yes_ask_dollars"),
            "no_bid":       m.get("no_bid_dollars"),
            "no_ask":       m.get("no_ask_dollars"),
            "floor_strike": m.get("floor_strike"),
            "volume":       m.get("volume", 0),
        }

        with open(HISTORY_FILE, "a") as f:
            f.write(json.dumps(row) + "\n")
        recorded += 1

    if recorded:
        print(f"[recorder] {now.strftime('%H:%M:%S')} — saved {recorded} market snapshots")


if __name__ == "__main__":
    run()
