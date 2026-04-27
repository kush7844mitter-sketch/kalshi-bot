import os
from dotenv import load_dotenv
import kalshi_client as kalshi
import ai_advisor as advisor
import prices as pricer
import sheets_logger as sheets
import bankroll as br

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"
MAX_BET = float(os.getenv("MAX_BET_DOLLARS", "5.00"))
MIN_CONFIDENCE = float(os.getenv("MIN_CONFIDENCE", "0.65"))

HORIZON_ORDER = {"15min": 0, "1hr": 1, "long": 2, "unknown": 3}

daily_spent = 0.0

def run():
    global daily_spent
    print("=== Kalshi AI Trading Bot ===")
    print(f"Mode: {'DEMO (no real orders)' if DEMO_MODE else 'LIVE'}")
    print(f"Max bet: ${MAX_BET} | Min confidence: {MIN_CONFIDENCE} | Starting bankroll: ${br.STARTING_BANKROLL}")

    budget, budget_reason = br.get_betting_budget()
    daily_loss_limit = br.get_daily_loss_limit(budget)
    print(f"{budget_reason}")
    if budget <= 0:
        print("Waiting for house money. Not betting.\n")
        return
    print(f"Daily loss limit: ${daily_loss_limit:.2f}\n")

    existing_positions = kalshi.get_open_positions()

    print("Fetching live crypto prices...")
    live_prices = pricer.get_prices()
    if live_prices:
        print("  " + " | ".join(f"{s}: ${p:,.2f}" for s, p in live_prices.items()))
    print()

    print("Fetching markets (crypto, same-day only)...")
    from datetime import date
    today = date.today()

    crypto_markets = kalshi.get_crypto_markets()

    seen = set()
    markets = []
    for m in crypto_markets:
        t = m["ticker"]
        if t in seen or t in existing_positions:
            continue
        # Same-day only
        close_str = m.get("close_time") or m.get("expected_expiration_time", "")
        try:
            from datetime import datetime, timezone
            close_date = datetime.fromisoformat(close_str.replace("Z", "+00:00")).date()
            if close_date != today:
                continue
        except Exception:
            continue
        seen.add(t)
        markets.append(m)

    # Sort: 15min first, then 1hr
    markets.sort(key=lambda m: (HORIZON_ORDER.get(m.get("_horizon", "unknown"), 3), m.get("_minutes_left") or 9999))

    # Filter to strikes near current price
    markets = [m for m in markets if pricer.near_current_price(m, live_prices, pct=0.03)]

    print(f"  {len(markets)} same-day crypto markets found")
    markets_to_analyze = markets[:40]
    print(f"  Sending top {len(markets_to_analyze)} to Claude\n")

    if not markets_to_analyze:
        print("No new markets to analyze.")
        return

    print("Analyzing with Claude...")
    opportunities = advisor.analyze_markets(markets_to_analyze, live_prices)

    if not opportunities:
        print("No opportunities identified.")
        return

    # Sort opportunities: short-term first
    def opp_horizon(opp):
        m = next((m for m in markets if m["ticker"] == opp["ticker"]), None)
        return HORIZON_ORDER.get(m.get("_horizon", "unknown"), 3) if m else 3

    opportunities.sort(key=opp_horizon)

    print(f"\nAI identified {len(opportunities)} opportunities:\n")
    for opp in opportunities:
        ticker = opp["ticker"]
        side = opp["side"]
        confidence = opp["confidence"]
        reasoning = opp["reasoning"]

        market = next((m for m in markets_to_analyze if m["ticker"] == ticker), None)
        horizon = market.get("_horizon", "?") if market else "?"
        mins = market.get("_minutes_left") if market else None
        time_label = f"{mins}min left" if mins else horizon

        print(f"  [{time_label}] {ticker} | {side.upper()} | confidence: {confidence:.0%}")
        print(f"    {reasoning}")

        if confidence < MIN_CONFIDENCE:
            print(f"    → Skipped (below {MIN_CONFIDENCE:.0%} threshold)\n")
            continue

        if daily_spent >= daily_loss_limit:
            print("    → Daily loss limit reached. Stopping.\n")
            break

        if not market:
            print("    → Market not found, skipping.\n")
            continue

        ask_key = "yes_ask_dollars" if side == "yes" else "no_ask_dollars"

        price_dollars = float(market.get(ask_key) or 0)
        if price_dollars <= 0:
            print("    → No ask price available, skipping.\n")
            continue

        price_cents = round(price_dollars * 100)
        contracts = max(1, int((MAX_BET * 100) // price_cents))
        cost = contracts * price_dollars

        if DEMO_MODE:
            print(f"    → [DEMO] Would buy {contracts} {side.upper()} @ ${price_dollars:.2f} = ${cost:.2f}\n")
        else:
            try:
                result = kalshi.place_order(ticker, side, contracts, price_cents)
                daily_spent += cost
                order = result.get("order", {})
                print(f"    → Order placed: {order.get('order_id')}\n")
                sheets.log_trade(ticker, market.get("title",""), side, contracts,
                                 price_dollars, order.get("status","resting"))
            except Exception as e:
                msg = str(e)
                if "insufficient_balance" in msg:
                    print(f"    → Insufficient balance — add funds to Kalshi.\n")
                    break
                print(f"    → Order failed: {e}\n")

    print("Done.")

if __name__ == "__main__":
    run()
