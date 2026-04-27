"""
Runs every 10 seconds. Handles:
1. Signal-based exit: uses Kalshi's own market price as the primary signal
2. Logs expired positions via settlements API
"""
import os
import json
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
import kalshi_client as kalshi
import sheets_logger as sheets
import state as st
import discord_notifier as discord

TRADE_LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "trade_paths.jsonl")

def log_trade_snapshot(ticker, side, entry_price, current_bid, minutes_left, gain_pct):
    row = {
        "ts": datetime.now(timezone.utc).isoformat(),
        "ticker": ticker,
        "side": side,
        "entry": round(entry_price, 4),
        "price": round(current_bid, 4),
        "gain_pct": round(gain_pct, 4),
        "minutes_left": round(minutes_left, 2),
    }
    with open(TRADE_LOG, "a") as f:
        f.write(json.dumps(row) + "\n")

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

DEMO_MODE = os.getenv("DEMO_MODE", "true").lower() == "true"


def signals_against_position(side, market):
    """
    Returns (against: bool, reason: str).
    Uses Kalshi's own yes_ask/yes_bid — the real-time market-implied probability.
    This is the same price shown in the Kalshi app and is already pricing BRTI.
    """
    yes_ask = float(market.get("yes_ask_dollars") or 0)
    yes_bid = float(market.get("yes_bid_dollars") or 0)
    if not yes_ask:
        return False, ""

    # Mid-price = market's best estimate of YES winning probability right now
    yes_mid = round((yes_ask + yes_bid) / 2, 3) if yes_bid > 0 else yes_ask

    if side == "yes":
        against = yes_mid < 0.35
        reason  = f"Kalshi YES implied prob dropped to {yes_mid:.0%}"
    else:
        against = yes_mid > 0.65
        reason  = f"Kalshi YES implied prob rose to {yes_mid:.0%} (NO losing)"

    return against, reason if against else ""


def load_priced_out_threshold():
    try:
        import json
        config_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_config.json")
        with open(config_path) as f:
            return float(json.load(f).get("priced_out_threshold", 0.15))
    except Exception:
        return 0.15


def should_exit(side, entry_price, current_bid, minutes_left, market):
    """
    Returns (exit: bool, reason: str | None).
    Decision order: market priced-out → signal profit lock → signal loss cut → time safety net.
    All signals derived from Kalshi's own market price — same data as the app.
    """
    if current_bid <= 0:
        return False, None

    gain_pct  = (current_bid - entry_price) / entry_price
    in_profit = gain_pct > 0
    threshold = load_priced_out_threshold()

    against, signal_reason = signals_against_position(side, market)

    # 1. Market priced-out — bid so low the market has declared us a loser
    #    Salvage whatever's left. Never triggers on a winning position.
    if current_bid < threshold:
        return True, f"Market priced-out (bid=${current_bid:.2f} < ${threshold:.2f})"

    # 2. Lock profit — signals reversed and we're up enough to care
    if in_profit and against and gain_pct >= 0.10:
        return True, f"Locking profit ({gain_pct:+.0%}) — {signal_reason}"

    # 3. Cut loss — signals clearly against us, past the midpoint, meaningful loss
    if not in_profit and against and abs(gain_pct) >= 0.25 and minutes_left < 7:
        return True, f"Cutting loss ({gain_pct:+.0%}) — {signal_reason} with {minutes_left:.1f}min left"

    # 4. Time-based safety net — large gains, take them before conditions change
    if minutes_left >= 8 and gain_pct >= 0.50:
        return True, f"Taking 50%+ profit ({gain_pct:+.0%}) with {minutes_left:.1f}min left"
    if 4 <= minutes_left < 8 and gain_pct >= 0.30:
        return True, f"Taking 30%+ profit ({gain_pct:+.0%}) with {minutes_left:.1f}min left"

    return False, None


def cash_out(ticker, side, contracts, price_cents, reason, entry_price, current_bid):
    body = {
        "ticker": ticker,
        "action": "sell",
        "side": side,
        "type": "limit",
        "count": int(contracts),
        f"{'yes' if side == 'yes' else 'no'}_price": price_cents,
    }
    r = kalshi.post("/portfolio/orders", body)
    pnl = (current_bid - entry_price) * contracts
    print(f"  → Cashed out {side.upper()}. P&L: ${pnl:+.4f} | {reason} | {r['order']['order_id']}")
    sheets.log_exit(ticker, current_bid, round(pnl, 4), reason)
    discord.bet_exited(ticker, side, pnl, reason)
    if pnl < 0:
        st.record_loss()
    else:
        st.record_win()
    return pnl


def log_expired_settlements():
    """Check recent settlements and log any that don't have a P&L in the sheet yet."""
    try:
        resp = kalshi.get("/portfolio/settlements", params={"limit": 25})
        settlements = resp.get("settlements", [])
    except Exception as e:
        print(f"  [monitor] settlements fetch failed: {e}")
        return

    for s in settlements:
        ticker      = s.get("ticker", "")
        settled_time = s.get("settled_time", "")

        try:
            settled_dt = datetime.fromisoformat(settled_time.replace("Z", "+00:00"))
            if (datetime.now(timezone.utc) - settled_dt) > timedelta(minutes=30):
                continue
        except Exception:
            continue

        if st.is_settlement_logged(ticker, settled_time):
            continue

        yes_count  = float(s.get("yes_count_fp", 0))
        no_count   = float(s.get("no_count_fp", 0))
        yes_cost   = float(s.get("yes_total_cost_dollars", 0))
        no_cost    = float(s.get("no_total_cost_dollars", 0))
        fee        = float(s.get("fee_cost", 0))
        value      = float(s.get("value", 0))   # 0 = NO won, 100 = YES won
        yes_payout = yes_count * (value / 100)
        no_payout  = no_count  * (1 - value / 100)
        revenue    = yes_payout + no_payout
        profit     = revenue - yes_cost - no_cost - fee
        exit_price = value / 100                 # 0.0 or 1.0

        sheets.log_exit(ticker, exit_price, round(profit, 4), "Expired/settled")
        st.mark_settlement_logged(ticker, settled_time)
        if profit >= 0:
            st.record_win()
        else:
            st.record_loss()
        print(f"  [settled] {ticker} | profit=${profit:+.4f}")
        discord.bet_settled(ticker, profit)


def run():
    log_expired_settlements()

    resp = kalshi.get("/portfolio/positions")
    raw_positions = resp.get("market_positions", [])

    positions = []
    for p in raw_positions:
        fp = float(p.get("position_fp", 0))
        if fp > 0:
            positions.append({**p, "_side": "yes", "_contracts": fp})
        elif fp < 0:
            positions.append({**p, "_side": "no", "_contracts": abs(fp)})

    if not positions:
        return

    now = datetime.now(timezone.utc)
    print(f"[monitor] Checking {len(positions)} position(s)...")

    for p in positions:
        ticker       = p["ticker"]
        side         = p["_side"]
        contracts    = p["_contracts"]
        total_traded = float(p.get("total_traded_dollars", 0))

        if contracts <= 0 or total_traded <= 0:
            continue

        entry_price = total_traded / contracts

        try:
            m           = kalshi.get_market(ticker).get("market", {})
            close_str   = m.get("close_time", "")
            close       = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
            minutes_left = (close - now).total_seconds() / 60

            if minutes_left < -2:
                print(f"  {ticker[:40]} | {side.upper()} | market expired {abs(minutes_left):.0f}min ago — waiting for settlement")
                continue

            if side == "yes":
                current_bid = float(m.get("yes_bid_dollars") or 0)
            else:
                current_bid = float(m.get("no_bid_dollars") or 0)
                if not current_bid:
                    yes_ask = float(m.get("yes_ask_dollars") or 1)
                    current_bid = round(1 - yes_ask, 4)
        except Exception as e:
            print(f"  [monitor] Could not fetch {ticker}: {e}")
            continue

        if current_bid <= 0:
            continue

        gain_pct = (current_bid - entry_price) / entry_price
        floor    = m.get("floor_strike", "?")

        yes_ask = float(m.get("yes_ask_dollars") or 0)
        yes_bid = float(m.get("yes_bid_dollars") or 0)
        yes_mid = round((yes_ask + yes_bid) / 2, 3) if yes_bid > 0 else yes_ask
        print(f"  {ticker[:40]} | {side.upper()} | entry=${entry_price:.4f} | now=${current_bid:.4f} | {gain_pct:+.0%} | {minutes_left:.1f}min left | line=${floor} | mkt={yes_mid:.0%}YES")
        log_trade_snapshot(ticker, side, entry_price, current_bid, minutes_left, gain_pct)

        exit_now, reason = should_exit(side, entry_price, current_bid, minutes_left, m)

        if exit_now:
            price_cents = round(current_bid * 100)
            if DEMO_MODE:
                pnl = (current_bid - entry_price) * contracts
                print(f"  → [DEMO] Would exit {side.upper()}. P&L: ${pnl:+.4f} | {reason}\n")
            else:
                try:
                    cash_out(ticker, side, contracts, price_cents, reason, entry_price, current_bid)
                    print()
                except Exception as e:
                    body = getattr(getattr(e, "response", None), "text", "")
                    print(f"  → Exit failed: {e} | body={body}\n")
        else:
            print(f"  → Holding. Signals OK.\n")


if __name__ == "__main__":
    run()
