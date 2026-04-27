"""
BTC 15-minute market entry bot. Runs every minute via cron.

Entry rules:
- Only KXBTC15M series
- Skip dead zone: YES price $0.45–$0.55 (adjustable via bot_config.json)
- Max price: $0.65 (adjustable)
- Only enter within first 8 minutes of window (adjustable)
- House money rule enforced
- 4 consecutive losses → 30 min pause
- One bet per 15-min window
"""
import os
import json
from datetime import datetime, date, timezone, timedelta
from dotenv import load_dotenv
import kalshi_client as kalshi
import ai_advisor as advisor
import prices as pricer
import sheets_logger as sheets
import bankroll as br
import state as st
import discord_notifier as discord

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"
MAX_BET = float(os.getenv("MAX_BET_DOLLARS", "0.33"))
DAILY_LOSS_LIMIT = float(os.getenv("DAILY_LOSS_LIMIT", "15.00"))

CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_config.json")

DEFAULT_PARAMS = {
    "min_confidence": 0.65,
    "max_price": 0.65,
    "entry_window": 8,
    "dead_zone_low": 0.45,
    "dead_zone_high": 0.55,
    "trading_hours_utc_start": 13,
    "trading_hours_utc_end": 23,
    "adx_min": 22,
    "choppiness_max": 61.8,
    "min_price": 0.12,
}

def load_params():
    """Load entry params from bot_config.json, falling back to defaults."""
    if os.path.exists(CONFIG_FILE):
        try:
            with open(CONFIG_FILE) as f:
                saved = json.load(f)
            params = {**DEFAULT_PARAMS, **saved}
            if params != DEFAULT_PARAMS:
                print(f"[15m bot] Using adjusted params from self-review: {saved}")
            return params
        except Exception:
            pass
    return dict(DEFAULT_PARAMS)

def minutes_into_window(market):
    close_str = market.get("close_time", "")
    if not close_str:
        return 999
    close = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
    window_start = close - timedelta(minutes=15)
    elapsed = (datetime.now(timezone.utc) - window_start).total_seconds() / 60
    return elapsed

def is_valid_entry(market, side, params):
    ask_key = "yes_ask_dollars" if side == "yes" else "no_ask_dollars"
    price = float(market.get(ask_key) or 0)

    if price <= 0 or price >= 1.0:
        return False, "no valid price"
    if price < params.get("min_price", 0.12):
        return False, f"market priced us out (${price:.2f} < ${params.get('min_price', 0.12)})"
    if params["dead_zone_low"] <= price <= params["dead_zone_high"]:
        return False, f"dead zone (${price:.2f})"
    if price > params["max_price"]:
        return False, f"overpriced (${price:.2f} > ${params['max_price']})"

    elapsed = minutes_into_window(market)
    if elapsed < 0:
        return False, "window not started yet"
    if elapsed > params["entry_window"]:
        return False, f"too late in window ({elapsed:.1f} min elapsed)"

    return True, "ok"

def run():
    params = load_params()

    if params.get("manual_pause", False):
        print("[15m bot] Manually paused via Discord.")
        return

    if params.get("loss_pause_enabled", True):
        paused, pause_msg = st.is_paused()
        if paused:
            print(f"[15m bot] {pause_msg}")
            return

    if params.get("daily_loss_limit_enabled", True) and st.get_daily_spent() >= DAILY_LOSS_LIMIT:
        print(f"[15m bot] Daily loss limit hit (${st.get_daily_spent():.2f} >= ${DAILY_LOSS_LIMIT:.2f})")
        return

    utc_hour = datetime.now(timezone.utc).hour
    start_h = int(params.get("trading_hours_utc_start", 13))
    end_h   = int(params.get("trading_hours_utc_end", 23))
    if not (start_h <= utc_hour < end_h):
        return

    live_prices = pricer.get_prices()
    btc_price = live_prices.get("BTC", 0)
    if not btc_price:
        print("[15m bot] Could not fetch BTC price.")
        return

    technicals = pricer.get_btc_technicals()
    if technicals:
        adx      = technicals.get('adx_14', 0)
        chop     = technicals.get('choppiness', 50)
        adx_min  = params.get('adx_min', 22)
        chop_max = params.get('choppiness_max', 61.8)
        regime_ok = adx >= adx_min and chop <= chop_max
        print(f"[15m bot] BTC: ${btc_price:,.0f} | RSI: {technicals.get('rsi_14')} | "
              f"Trend: {technicals.get('trend')} | ADX: {adx} | Chop: {chop} | "
              f"5m: {technicals.get('momentum_5m_pct'):+.2f}% | Vol±${technicals.get('volatility_15m_usd'):,.0f}")
        if not regime_ok:
            print(f"[15m bot] Skipping — choppy market (ADX={adx} < {adx_min} or Chop={chop} > {chop_max})")
            return

    today = date.today()
    markets_resp = kalshi.get_markets_from_events(limit=20, series_ticker="KXBTC15M")
    existing_positions = kalshi.get_open_positions()

    # Also block tickers with open (resting) orders
    try:
        open_orders = kalshi.get_open_orders().get("orders", [])
        for o in open_orders:
            existing_positions.add(o["ticker"])
    except Exception:
        pass

    # Block windows we already bet in today (persisted across cron runs)
    already_bet_tickers = st.get_bet_tickers()
    already_bet_windows = st.get_bet_close_times()
    existing_positions.update(already_bet_tickers)

    bet_windows = set(already_bet_windows)
    for pos_ticker in existing_positions:
        for m in markets_resp:
            if m["ticker"] == pos_ticker:
                bet_windows.add(m.get("close_time", ""))

    candidates = []
    for m in markets_resp:
        if m["ticker"] in existing_positions:
            continue
        close_str = m.get("close_time", "")
        if close_str in bet_windows:
            continue
        try:
            close_date = datetime.fromisoformat(close_str.replace("Z", "+00:00")).date()
            if close_date != today:
                continue
        except Exception:
            continue
        candidates.append(m)

    if not candidates:
        return

    liquidations = pricer.get_btc_liquidations()
    recent_sides = st.get_recent_sides(10)
    opportunities = advisor.analyze_markets(candidates, live_prices, technicals, liquidations, recent_sides)
    if not opportunities:
        for m in candidates:
            elapsed = minutes_into_window(m)
            if 0 <= elapsed <= params["entry_window"]:
                price = float(m.get("yes_ask_dollars") or 0)
                st.log_skip(m["ticker"], "no claude opportunity", price)
        return

    bet_placed = False
    for opp in opportunities:
        if st.get_daily_spent() >= DAILY_LOSS_LIMIT:
            break

        ticker = opp["ticker"]
        side = opp["side"]
        confidence = opp["confidence"]

        market = next((m for m in candidates if m["ticker"] == ticker), None)
        if not market:
            continue

        ask_key = "yes_ask_dollars" if side == "yes" else "no_ask_dollars"
        price_dollars = float(market.get(ask_key) or 0)

        if confidence < params["min_confidence"]:
            st.log_skip(ticker, f"low confidence ({confidence:.0%} < {params['min_confidence']:.0%})", price_dollars, confidence)
            print(f"[15m bot] Skip {ticker} — low confidence ({confidence:.0%})")
            continue

        valid, reason = is_valid_entry(market, side, params)
        if not valid:
            st.log_skip(ticker, reason, price_dollars, confidence)
            print(f"[15m bot] Skip {ticker} — {reason}")
            continue

        # Variable bet sizing by confidence
        if confidence >= 0.75:
            bet_limit = MAX_BET           # $2.50
        elif confidence >= 0.65:
            bet_limit = MAX_BET           # $2.50
        else:
            bet_limit = MAX_BET * 0.60    # $1.50

        price_cents = round(price_dollars * 100)
        contracts = max(1, int((bet_limit * 100) // price_cents))
        cost = contracts * price_dollars

        elapsed = minutes_into_window(market)
        print(f"[15m bot] {ticker} | {side.upper()} | {confidence:.0%} | ${price_dollars:.2f} | {elapsed:.1f}min into window")
        print(f"  {opp['reasoning']}")

        if DEMO_MODE:
            print(f"  → [DEMO] Would bet {contracts} @ ${price_dollars:.2f} = ${cost:.2f}\n")
            bet_placed = True
            break
        else:
            try:
                result = kalshi.place_order(ticker, side, contracts, price_cents)
                st.record_spend(cost)
                order = result.get("order", {})
                print(f"  → Bet placed: {order.get('order_id')} | ${cost:.2f}\n")
                sheets.log_trade(ticker, market.get("title", ""), side, contracts,
                                 price_dollars, order.get("status", "resting"))
                st.record_bet_ticker(ticker, market.get("close_time", ""), side)
                discord.bet_placed(ticker, side, confidence, price_dollars, cost, opp.get("reasoning", ""))
                bet_placed = True
                break
            except Exception as e:
                if "insufficient_balance" in str(e):
                    print("  → Insufficient balance.\n")
                    break
                print(f"  → Failed: {e}\n")

if __name__ == "__main__":
    run()
