"""
Backtest KXBTC15M strategy against last week's real market data.
Simulates the bot exactly as it runs live: fake $10 bankroll, $0.33 bets.
Results saved to backtest_results.json for dashboard display.

Run: python3 backtest.py
"""
import os, sys, json, time, requests
from datetime import datetime, timezone, timedelta
from collections import defaultdict
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import kalshi_client as kalshi
import ai_advisor as advisor
import bot_15m
import daily_report

BACKTEST_DAYS     = 7
STARTING_BALANCE  = 10.0
MAX_BET           = float(os.getenv("MAX_BET_DOLLARS", "0.33"))
FORMULA_SLOPE     = 8.0
MOMENTUM_WEIGHT   = 3.0
RESULTS_FILE      = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backtest_results.json")


# ── Data fetching ─────────────────────────────────────────────────────────────

def fetch_settled_markets(days=7):
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    markets, cursor = [], None
    while True:
        params = {"series_ticker": "KXBTC15M", "status": "settled",
                  "limit": 200, "with_nested_markets": True}
        if cursor:
            params["cursor"] = cursor
        try:
            resp = kalshi.get("/events", params=params)
        except Exception as e:
            print(f"  [kalshi] {e}")
            break
        events = resp.get("events", [])
        if not events:
            break
        done = False
        for event in events:
            for m in event.get("markets", []):
                close_str = m.get("close_time", "")
                try:
                    close_dt = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
                    if close_dt < cutoff:
                        done = True
                        break
                    if m.get("result"):  # only settled markets have a result
                        markets.append(m)
                except Exception:
                    pass
            if done:
                break
        cursor = resp.get("cursor")
        if not cursor or done:
            break
    return markets


def fetch_binance_ohlc(start_dt, end_dt):
    """1-min BTC OHLC from Binance. Returns {unix_seconds: close_price}.
    Binance supports full historical data, 1000 candles per request, no auth needed."""
    ohlc = {}
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms   = int(end_dt.timestamp() * 1000)
    since_ms = start_ms

    while since_ms < end_ms:
        try:
            r = requests.get(
                "https://api.binance.us/api/v3/klines",
                params={"symbol": "BTCUSDT", "interval": "1m",
                        "startTime": since_ms, "endTime": end_ms, "limit": 1000},
                timeout=10,
            )
            r.raise_for_status()
            candles = r.json()
            if not candles:
                break
            for c in candles:
                ts_sec = int(c[0]) // 1000   # open time in seconds
                ohlc[ts_sec] = float(c[4])   # close price
            last_ms = int(candles[-1][0])
            if last_ms <= since_ms:
                break
            since_ms = last_ms + 60_000      # advance 1 minute
            time.sleep(0.2)                  # Binance rate limit is generous
        except Exception as e:
            print(f"  [binance] {e}")
            break
    return ohlc


# ── Price helpers ─────────────────────────────────────────────────────────────

def btc_at(ohlc, dt, tolerance_min=3):
    if not ohlc:
        return None
    target = int(dt.timestamp())
    closest = min(ohlc.keys(), key=lambda ts: abs(ts - target))
    if abs(closest - target) > tolerance_min * 60:
        return None
    return ohlc[closest]


def estimate_yes_price(btc, strike, btc_5m_ago=None):
    pct_diff = (btc - strike) / strike
    raw = 0.5 + (pct_diff * FORMULA_SLOPE)
    if btc_5m_ago and btc_5m_ago > 0:
        momentum = (btc - btc_5m_ago) / btc_5m_ago
        raw += momentum * MOMENTUM_WEIGHT
    return max(0.05, min(0.95, raw))


# ── Simulation ────────────────────────────────────────────────────────────────

def build_market_obj(settled, yes_price, entry_dt):
    close_str = settled.get("close_time", "")
    try:
        close_dt = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
        minutes_left = max(0.1, (close_dt - entry_dt).total_seconds() / 60)
    except Exception:
        minutes_left = 12.0
    no_price = round(1 - yes_price, 4)
    strike = float(settled.get("floor_strike") or 0)
    return {
        "ticker": settled.get("ticker"),
        "title": f"Will BTC be above ${strike:,.0f}?",
        "yes_bid_dollars":  round(yes_price - 0.02, 4),
        "yes_ask_dollars":  round(yes_price, 4),
        "no_bid_dollars":   round(no_price - 0.02, 4),
        "no_ask_dollars":   round(no_price, 4),
        "volume_fp": 50.0,
        "close_time": close_str,
        "_horizon": "15min",
        "_minutes_left": round(minutes_left, 1),
        "_strike": strike,
    }


def simulate_day(day_markets, ohlc, params, balance):
    """Simulate all markets in a single day. Returns (trades, balance, skipped_count)."""
    candidates, candidate_meta = [], {}

    for m in day_markets:
        close_str = m.get("close_time", "")
        try:
            close_dt = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
        except Exception:
            continue

        window_start = close_dt - timedelta(minutes=15)
        entry_dt     = window_start + timedelta(minutes=3)
        strike       = float(m.get("floor_strike") or 0)

        if not strike:
            continue

        btc        = btc_at(ohlc, entry_dt)
        btc_5m_ago = btc_at(ohlc, entry_dt - timedelta(minutes=5))
        if not btc:
            continue

        yes_price = estimate_yes_price(btc, strike, btc_5m_ago)
        no_price  = 1 - yes_price

        # Dead zone: skip if YES sits in the uncertain middle
        if params["dead_zone_low"] <= yes_price <= params["dead_zone_high"]:
            continue

        # Max price: the side we'd buy must be affordable
        if min(yes_price, no_price) > params["max_price"]:
            continue

        market_obj = build_market_obj(m, yes_price, entry_dt)
        candidates.append(market_obj)
        candidate_meta[m["ticker"]] = {
            "entry_dt":      entry_dt,
            "btc_at_entry":  btc,
            "actual_result": m.get("result", ""),
        }

    if not candidates:
        return [], balance, len(day_markets)

    # Representative BTC price for the day (used as live_prices context)
    mid = candidates[len(candidates) // 2]
    try:
        mid_dt  = datetime.fromisoformat(candidate_meta[mid["ticker"]]["entry_dt"].isoformat())
        mid_btc = btc_at(ohlc, mid_dt) or 0
    except Exception:
        mid_btc = 0
    live_prices = {"BTC": mid_btc} if mid_btc else {}

    try:
        opportunities = advisor.analyze_markets(candidates, live_prices)
    except Exception as e:
        print(f"  [advisor] {e}")
        opportunities = []

    opp_map = {o["ticker"]: o for o in opportunities}
    trades  = []

    for market_obj in candidates:
        ticker = market_obj["ticker"]
        opp    = opp_map.get(ticker)
        if not opp:
            continue

        side       = opp["side"]
        confidence = opp["confidence"]
        if confidence < params["min_confidence"]:
            continue

        entry_price = market_obj["yes_ask_dollars"] if side == "yes" else market_obj["no_ask_dollars"]
        if entry_price <= 0 or entry_price >= 1.0:
            continue

        price_cents = round(entry_price * 100)
        contracts   = max(1, int((MAX_BET * 100) // price_cents))
        cost        = round(contracts * entry_price, 4)

        if cost > balance:
            continue

        meta          = candidate_meta[ticker]
        actual_result = meta["actual_result"]
        won           = actual_result == side
        payout        = round(float(contracts), 4) if won else 0.0
        pnl           = round(payout - cost, 4)
        balance       = round(balance + pnl, 4)

        entry_dt_str  = meta["entry_dt"].strftime("%m/%d %H:%M")

        trades.append({
            "ticker":        ticker,
            "time":          entry_dt_str,
            "side":          side,
            "confidence":    confidence,
            "source":        opp["reasoning"][:80],
            "strike":        market_obj["_strike"],
            "btc_at_entry":  meta["btc_at_entry"],
            "yes_price":     market_obj["yes_ask_dollars"],
            "entry_price":   entry_price,
            "contracts":     contracts,
            "cost":          cost,
            "actual_result": actual_result,
            "won":           won,
            "payout":        payout,
            "pnl":           pnl,
            "balance_after": balance,
        })

    skipped = len(day_markets) - len(trades)
    return trades, balance, skipped


# ── Self-review ───────────────────────────────────────────────────────────────

def run_backtest_review(stats, trades, params):
    import anthropic
    client = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))

    daily = {}
    for t in trades:
        day = t["time"][:5]
        if day not in daily:
            daily[day] = {"bets": 0, "wins": 0, "pnl": 0.0}
        daily[day]["bets"] += 1
        if t["won"]:
            daily[day]["wins"] += 1
        daily[day]["pnl"] = round(daily[day]["pnl"] + t["pnl"], 4)

    daily_lines = "\n".join(
        f"  {d}: {v['bets']} bets  {v['wins']}W/{v['bets']-v['wins']}L  "
        f"({v['wins']/v['bets']*100:.0f}%)  P&L ${v['pnl']:+.2f}"
        for d, v in sorted(daily.items())
    ) or "  No trades placed"

    prompt = f"""You are reviewing a {BACKTEST_DAYS}-day backtest of a Kalshi BTC 15-minute prediction market bot.

BACKTEST SUMMARY
  Period:          Last {BACKTEST_DAYS} days
  Starting balance: ${STARTING_BALANCE:.2f} (fake money)
  Final balance:    ${stats['final_balance']:.2f}
  Bets placed:      {stats['bets_made']}
  Win rate:         {stats['win_rate']:.1f}%  ({stats['wins']}W / {stats['losses']}L)
  Total P&L:        ${stats['total_pnl']:+.2f}
  Markets skipped:  {stats['skipped']} (filters + no AI edge)

DAILY BREAKDOWN:
{daily_lines}

CURRENT RULES:
  Dead zone: ${params['dead_zone_low']} – ${params['dead_zone_high']}
  Max price: ${params['max_price']}
  Entry window: first {params['entry_window']} min
  Min confidence: {params['min_confidence']:.0%}

NOTE: YES prices were estimated from BTC vs strike price (formula-based).
A win rate above 55% is good for binary prediction markets.

Based on this data, what specific changes would improve win rate?

Respond with JSON only:
{{
  "verdict": "keep" | "loosen" | "tighten",
  "reasoning": "3-4 sentences of specific observations",
  "key_insight": "the single most important finding from this backtest",
  "suggested_params": {{
    "min_confidence": <new float or null>,
    "max_price": <new float or null>,
    "entry_window": <new int or null>,
    "dead_zone_low": <new float or null>,
    "dead_zone_high": <new float or null>
  }}
}}
Hard limits: max_price ≤ 0.80, min_confidence ≥ 0.50, entry_window ≤ 13."""

    msg = client.messages.create(
        model="claude-sonnet-4-6", max_tokens=800,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = msg.content[0].text.strip()
    s, e = raw.find("{"), raw.rfind("}")
    return json.loads(raw[s:e+1])


# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    print("=" * 60)
    print("KALSHI BTC 15m BACKTESTER  —  DEMO (fake money)")
    print("=" * 60)

    params = bot_15m.load_params()
    config = daily_report.load_config()
    print(f"\nParams: {params}")
    print(f"Balance: ${STARTING_BALANCE:.2f}  |  Max bet: ${MAX_BET:.2f}\n")

    # 1. Settled markets
    print(f"1/4  Fetching last {BACKTEST_DAYS} days of settled KXBTC15M markets...")
    settled = fetch_settled_markets(days=BACKTEST_DAYS)
    settled.sort(key=lambda m: m.get("close_time", ""))
    print(f"     {len(settled)} markets found")
    if not settled:
        print("     Nothing to backtest. Exiting.")
        return

    # 2. Kraken OHLC
    print("2/4  Fetching Kraken 1-min BTC prices (~20 sec)...")
    start_dt = datetime.fromisoformat(settled[0]["close_time"].replace("Z", "+00:00")) - timedelta(minutes=20)
    end_dt   = datetime.fromisoformat(settled[-1]["close_time"].replace("Z", "+00:00")) + timedelta(minutes=5)
    ohlc = fetch_binance_ohlc(start_dt, end_dt)
    expected = int((end_dt - start_dt).total_seconds() / 60)
    print(f"     {len(ohlc):,} candles  ({len(ohlc)/max(expected,1)*100:.1f}% coverage)")

    # 3. Simulate day by day
    print("3/4  Simulating markets through bot + AI analysis...")
    by_day = defaultdict(list)
    for m in settled:
        try:
            day = datetime.fromisoformat(m["close_time"].replace("Z", "+00:00")).strftime("%Y-%m-%d")
            by_day[day].append(m)
        except Exception:
            pass

    all_trades, total_skipped, balance = [], 0, STARTING_BALANCE
    for day in sorted(by_day.keys()):
        trades, balance, skipped = simulate_day(by_day[day], ohlc, params, balance)
        all_trades.extend(trades)
        total_skipped += skipped
        wins = sum(1 for t in trades if t["won"])
        print(f"     {day}: {len(by_day[day])} markets  →  {len(trades)} bets  "
              f"{wins}W/{len(trades)-wins}L  balance=${balance:.2f}")

    # 4. Stats + review
    wins      = sum(1 for t in all_trades if t["won"])
    losses    = len(all_trades) - wins
    total_pnl = round(sum(t["pnl"] for t in all_trades), 4)
    win_rate  = wins / len(all_trades) * 100 if all_trades else 0.0

    stats = {
        "total_markets":   len(settled),
        "bets_made":       len(all_trades),
        "wins":            wins,
        "losses":          losses,
        "win_rate":        round(win_rate, 1),
        "total_pnl":       total_pnl,
        "skipped":         total_skipped,
        "starting_balance": STARTING_BALANCE,
        "final_balance":   round(balance, 4),
    }

    print("\n4/4  Running AI self-review...")
    try:
        review = run_backtest_review(stats, all_trades, params)
    except Exception as e:
        print(f"     Review failed: {e}")
        review = {"verdict": "unknown", "reasoning": str(e), "key_insight": "", "suggested_params": {}}

    # Save results
    with open(RESULTS_FILE, "w") as f:
        json.dump({
            "run_date":    datetime.now(timezone.utc).isoformat(),
            "period_days": BACKTEST_DAYS,
            "params_used": params,
            "stats":       stats,
            "trades":      all_trades,
            "review":      review,
        }, f, indent=2)

    # Print summary
    print("\n" + "=" * 60)
    print("BACKTEST RESULTS")
    print("=" * 60)
    print(f"  Markets:   {stats['total_markets']} analyzed, {total_skipped} skipped")
    print(f"  Bets:      {stats['bets_made']}  ({wins}W / {losses}L  —  {win_rate:.1f}%)")
    print(f"  P&L:       ${total_pnl:+.2f}")
    print(f"  Balance:   ${STARTING_BALANCE:.2f}  →  ${balance:.2f}")
    print()
    print(f"  AI REVIEW: {review.get('verdict','').upper()}")
    print(f"  {review.get('reasoning','')}")
    print(f"  Key insight: {review.get('key_insight','')}")

    suggested = {k: v for k, v in (review.get("suggested_params") or {}).items() if v is not None}
    if suggested:
        print("\n  Suggested changes:")
        for k, v in suggested.items():
            print(f"    {k}: {params.get(k)}  →  {v}")
        try:
            ans = input("\nApply to bot_config.json? [y/N] ").strip().lower()
        except EOFError:
            ans = "n"
        if ans == "y":
            config.update(suggested)
            daily_report.save_config(config)
            print("  Applied.")
        else:
            print("  Not applied.")
    else:
        print("\n  No param changes suggested.")

    print(f"\nResults saved to backtest_results.json")
    print("Refresh dashboard → Backtest tab to view full trade log.\n")


if __name__ == "__main__":
    main()
