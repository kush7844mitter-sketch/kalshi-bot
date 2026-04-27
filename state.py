"""Tracks consecutive losses, pause state, and daily skips across bot runs."""
import json
import os
from datetime import datetime, timezone

STATE_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
LOSS_PAUSE_THRESHOLD = 4
LOSS_PAUSE_MINUTES = 30

def _load():
    if not os.path.exists(STATE_FILE):
        return {"consecutive_losses": 0, "pause_until": None, "date": None, "daily_skips": []}
    with open(STATE_FILE) as f:
        return json.load(f)

def _save(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)

def _reset_if_new_day(state):
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    if state.get("date") != today:
        state["consecutive_losses"] = 0
        state["daily_losses"] = 0
        state["daily_spent"] = 0.0
        state["pause_until"] = None
        state["date"] = today
        state["daily_skips"] = []
        state["logged_settlements"] = []
        state["bet_tickers"] = {}
    return state

def is_settlement_logged(ticker, settled_time):
    state = _reset_if_new_day(_load())
    key = f"{ticker}|{settled_time}"
    return key in state.get("logged_settlements", [])

def mark_settlement_logged(ticker, settled_time):
    state = _reset_if_new_day(_load())
    key = f"{ticker}|{settled_time}"
    state.setdefault("logged_settlements", []).append(key)
    _save(state)

def is_paused():
    state = _reset_if_new_day(_load())
    if state.get("pause_until"):
        pause_until = datetime.fromisoformat(state["pause_until"])
        if datetime.now(timezone.utc) < pause_until:
            mins_left = (pause_until - datetime.now(timezone.utc)).seconds // 60
            return True, f"Paused after {LOSS_PAUSE_THRESHOLD} consecutive losses. Resuming in {mins_left} min."
        else:
            # Pause expired — reset streak so one more loss doesn't re-trigger immediately
            state["consecutive_losses"] = 0
            state["pause_until"] = None
            _save(state)
    return False, ""

def record_loss():
    state = _reset_if_new_day(_load())
    state["consecutive_losses"] += 1
    state["daily_losses"] = state.get("daily_losses", 0) + 1
    if state["consecutive_losses"] >= LOSS_PAUSE_THRESHOLD:
        from datetime import timedelta
        pause_until = datetime.now(timezone.utc) + timedelta(minutes=LOSS_PAUSE_MINUTES)
        state["pause_until"] = pause_until.isoformat()
        print(f"  [state] {LOSS_PAUSE_THRESHOLD} consecutive losses — pausing for {LOSS_PAUSE_MINUTES} min.")
    _save(state)

def record_win():
    state = _reset_if_new_day(_load())
    state["consecutive_losses"] = 0
    _save(state)

def get_daily_losses():
    state = _reset_if_new_day(_load())
    return state.get("daily_losses", 0)

def get_consecutive_losses():
    state = _reset_if_new_day(_load())
    return state.get("consecutive_losses", 0)

def record_bet_ticker(ticker, close_time, side=None):
    """Persist that we've bet in this window today so no duplicate bets across cron runs."""
    state = _reset_if_new_day(_load())
    state.setdefault("bet_tickers", {})[ticker] = close_time
    if side:
        state.setdefault("recent_sides", []).append(side)
        state["recent_sides"] = state["recent_sides"][-20:]  # keep last 20
    _save(state)

def get_recent_sides(n=10):
    """Return list of the last n bet sides (e.g. ['no','no','yes','no'])."""
    state = _reset_if_new_day(_load())
    return state.get("recent_sides", [])[-n:]

def get_bet_close_times():
    """Return set of close_times we've already bet in today."""
    state = _reset_if_new_day(_load())
    return set(state.get("bet_tickers", {}).values())

def get_bet_tickers():
    """Return set of tickers we've already bet on today."""
    state = _reset_if_new_day(_load())
    return set(state.get("bet_tickers", {}).keys())

def log_skip(ticker, reason, price, confidence=None):
    """Log a skipped market opportunity for end-of-day review."""
    state = _reset_if_new_day(_load())
    state.setdefault("daily_skips", []).append({
        "time": datetime.now(timezone.utc).strftime("%H:%M"),
        "ticker": ticker,
        "reason": reason,
        "price": price,
        "confidence": confidence,
    })
    _save(state)

def record_spend(amount):
    state = _reset_if_new_day(_load())
    state["daily_spent"] = state.get("daily_spent", 0.0) + amount
    _save(state)

def get_daily_spent():
    state = _reset_if_new_day(_load())
    return state.get("daily_spent", 0.0)

def get_daily_skips():
    state = _reset_if_new_day(_load())
    return state.get("daily_skips", [])
