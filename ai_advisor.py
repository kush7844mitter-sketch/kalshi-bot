import anthropic
import json
import os
from openai import OpenAI
from dotenv import load_dotenv
import kalshi_client as kalshi

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

claude = anthropic.Anthropic(api_key=os.getenv("ANTHROPIC_API_KEY"))
gpt = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

SYSTEM_PROMPT = """You are a crypto prediction market trader specializing in Kalshi KXBTC15M markets.

WHAT YOU ARE PREDICTING: Each market has a fixed reference line (floor_strike) set by Kalshi at window open — the average BRTI price from the 60 seconds before the window started. Settlement uses CF Benchmarks' BRTI (composite index of major exchanges). YES = BRTI at close ≥ reference line. NO = BRTI at close < reference line. You will be given the exact reference line, current BTC price, and how far BTC is above/below the line.

YOUR JOB: Estimate the probability BRTI closes above the reference line. Find mispricing vs the market-implied probability (yes_ask). Edge = your probability − market probability.

INDICATOR WEIGHTS (apply in this order — higher weight = more decisive):

[W1] MEAN REVERSION (highest weight — best documented edge in binary short-term markets)
- Z-score measures how far price has deviated from its 30-min mean. Sharp moves AWAY from mean tend to revert.
- strong_reversion_down (z≥1.5): BTC is well above mean → high probability of pullback → favor NO
- mild_reversion_down (z 0.75–1.5): moderate upside deviation → lean NO unless other signals disagree
- strong_reversion_up (z≤-1.5): BTC well below mean → high probability of bounce → favor YES
- mild_reversion_up (z -0.75 to -1.5): moderate downside deviation → lean YES unless other signals disagree
- neutral: no reversion edge — defer to other signals

[W2] ORDER BOOK IMBALANCE (real-time smart money signal)
- imbalance = YES bid depth / (YES + NO bid depth). Range 0–1.
- imbalance > 0.65: strong YES buying pressure → bullish, but check if already priced in
- imbalance < 0.35: strong NO buying pressure → bearish
- imbalance 0.45–0.55: balanced book, no edge from order flow
- Key: compare imbalance to yes_ask. If imbalance=0.70 but yes_ask=$0.72, market already reflects it — no edge. If imbalance=0.70 but yes_ask=$0.50, there IS edge.

[W3] VOLUME CONFIRMATION
- volume_ratio ≥ 1.5x: volume spike — confirms directional moves are real
- volume_ratio < 1.0x: thin volume — moves are suspect, reduce confidence
- Always use as a multiplier: strong signal + high volume = high confidence; strong signal + low volume = moderate confidence

[W4] MACD (5-13-8)
- Bullish histogram (positive and growing): upward momentum building → favor YES
- Bearish histogram (negative and widening): downward momentum → favor NO
- Crossing zero: early trend change signal

[W5] RSI(14)
- >75: overbought → reversion risk, supports W1 reversion_down signal
- <25: oversold → bounce likely, supports W1 reversion_up signal
- 40–60: neutral, ignore
- RSI alone is not sufficient — use only to confirm W1

[W6] 5m/15m MOMENTUM
- Strong 5m momentum (>0.2%) in a direction = short-term continuation likely
- Use to confirm or contradict W1. If W1 says reversion_down but momentum is strongly positive, reduce conviction.

[W7] TREND / ADX
- Use to determine regime: strong trend (ADX>30) = momentum signals more reliable; ranging (ADX<22) = mean reversion more reliable
- In strong trends, W1 weight reduces slightly; momentum signals (W4, W6) increase slightly

[W8] BOLLINGER BANDS
- bb_position >0.85 or <0.15: confirms W1 reversion signal — overextension supports reversion
- Use only as confirmation, not standalone

[W9] VWAP (lowest weight — reference only)
- above_vwap: mild bullish lean; below_vwap: mild bearish lean
- Only use as a tiebreaker when all other signals are neutral

REFERENCE LINE LOGIC (always compute first):
- current_vs_line: how far BTC is above(+) or below(-) the floor_strike
- Compare distance to volatility_15m_usd (typical move size)
- If |current_vs_line| > 1.5x volatility: YES/NO is strongly in/out of money — market will price it accurately, edges are rare
- If |current_vs_line| < 0.5x volatility: outcome is genuinely uncertain — need strong W1+W2 edge to bet
- Sweet spot: |current_vs_line| 0.5–1.0x volatility where mispricing is most likely

LOPSIDED MARKET RULE (hard stop — no exceptions):
- If yes_ask > 0.82: market is 82%+ confident YES wins. Do NOT bet NO unless you have extraordinary contradicting evidence across ALL indicators. Return [] instead.
- If yes_ask < 0.18: market is 82%+ confident NO wins. Do NOT bet YES. Return [] instead.
- The market price already reflects real-time BRTI data you cannot see. Respect it.

DIRECTIONAL BIAS CHECK:
- You will be told your recent YES/NO bet ratio. If heavily skewed to one side, actively look harder for opportunities on the other side before concluding there are none. A 90%+ ratio in one direction is a red flag — it likely means you are following one indicator (e.g. mean reversion) too mechanically.

HOW TO DECIDE:
1. Check reference line vs current price and volatility
2. Apply W1 (mean reversion) — this is your primary signal
3. Check W2 (order book) — does smart money agree?
4. Confirm with W3 (volume) — is the move real?
5. Use W4-W9 as supporting evidence only
6. If W1 + W2 agree → high confidence. If they conflict AND price is within 0.5x volatility of the line → return []. Do not bet uncertain zone conflicts.
7. Compare final probability estimate to yes_ask. The 8% edge rule is a hard floor — not a guideline. If |edge| < 8%, return []. Do not rationalize a bet below this threshold.

Do NOT have a directional bias. Objectively apply weights. When in doubt, return [].

Return a JSON array:
  - ticker: market ticker
  - side: "yes" or "no"
  - confidence: float 0.0-1.0
  - reasoning: one sentence citing reference line position, W1 signal, W2 imbalance, and the exact edge vs yes_ask (e.g. "edge = +11% on NO")

Only return JSON array, no other text. Return [] if no clear edge."""


def _parse_json(raw):
    if "```" in raw:
        raw = raw.split("```")[1].lstrip("json").strip().rstrip("```").strip()
    start = raw.find("[")
    end = raw.rfind("]")
    if start != -1 and end != -1:
        raw = raw[start:end+1]
    if not raw:
        return []
    return json.loads(raw)


def _ask_claude(user_content):
    msg = claude.messages.create(
        model="claude-sonnet-4-6",
        max_tokens=2048,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_content + "\n\nRespond with ONLY a JSON array. No explanation, no markdown, no other text."}],
    )
    return _parse_json(msg.content[0].text.strip())


def _ask_gpt(user_content):
    resp = gpt.chat.completions.create(
        model="gpt-4o",
        max_tokens=2048,
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_content + "\n\nRespond with ONLY a JSON array. No explanation, no markdown, no other text."},
        ],
    )
    return _parse_json(resp.choices[0].message.content.strip())


def _get_recent_bias():
    """Returns a string describing recent YES/NO bet ratio from state."""
    try:
        import state as st
        import json, os
        state_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")
        if not os.path.exists(state_file):
            return None
        with open(state_file) as f:
            state = json.load(f)
        tickers = state.get("bet_tickers", {})
        return None  # bet_tickers doesn't store side — skip for now
    except Exception:
        return None


def analyze_markets(markets, live_prices=None, technicals=None, liquidations=None, recent_sides=None):
    liquid = [m for m in markets if 0 < float(m.get("yes_ask_dollars") or 0) < 1.0]
    if not liquid:
        return []

    context_parts = []

    if recent_sides:
        yes_count = recent_sides.count("yes")
        no_count  = recent_sides.count("no")
        total     = yes_count + no_count
        if total > 0:
            no_pct = no_count / total * 100
            context_parts.append(
                f"⚠️  DIRECTIONAL BIAS ALERT: Your last {total} bets were {no_pct:.0f}% NO ({no_count} NO / {yes_count} YES). "
                f"Actively check whether YES opportunities are being overlooked before defaulting to NO."
            )

    if live_prices:
        context_parts.append("Current crypto prices: " + ", ".join(f"{s}=${p:,.2f}" for s, p in live_prices.items()))

    if technicals:
        t = technicals
        vol_spike_str = f"YES ({t.get('volume_ratio', 1.0):.1f}x avg)" if t.get('volume_spike') else f"no ({t.get('volume_ratio', 1.0):.1f}x avg)"
        regime_str = "TRADEABLE" if (t.get('tradeable_trend') and t.get('tradeable_chop')) else "CHOPPY/UNTRADEABLE"
        context_parts.append(
            f"BTC Technical Indicators:\n"
            f"  Price: ${t.get('current_price', 0):,.2f}\n"
            f"  Trend: {t.get('trend', 'unknown')}\n"
            f"  Market Regime: {regime_str} (ADX={t.get('adx_14', 0)}, Choppiness={t.get('choppiness', 0)})\n"
            f"  Momentum 5m: {t.get('momentum_5m_pct', 0):+.3f}%\n"
            f"  Momentum 15m: {t.get('momentum_15m_pct', 0):+.3f}%\n"
            f"  RSI(14): {t.get('rsi_14', 50)} (overbought >75, oversold <25)\n"
            f"  EMA signal: {t.get('ema_signal', 'unknown')} (EMA9={t.get('ema9', 0):,.2f} vs EMA21={t.get('ema21', 0):,.2f})\n"
            f"  MACD (5-13-8): {t.get('macd_signal', 'unknown')} | histogram: {t.get('macd_histogram', 0):+.2f}\n"
            f"  Volume spike: {vol_spike_str}\n"
            f"  Typical 15m move: ±${t.get('volatility_15m_usd', 0):,.0f}\n"
            f"  Bollinger position: {t.get('bb_position', 0.5):.2f} (0=lower band, 1=upper band, extremes at <0.15 or >0.85)\n"
            f"  BB range: ${t.get('bb_lower', 0):,.0f} – ${t.get('bb_upper', 0):,.0f}\n"
            f"  VWAP(30m): ${t.get('vwap_30m', 0):,.2f} — {t.get('vwap_signal', 'unknown')}\n"
            f"  [W1] Mean Reversion Z-score: {t.get('z_score_30m', 0):+.2f} → {t.get('reversion_signal', 'neutral')} (30m mean=${t.get('mean_30m', 0):,.2f})"
        )

    if liquidations:
        context_parts.append(f"Liquidation Data: {liquidations}")

    summaries = []
    for m in liquid:
        floor = m.get("floor_strike")
        current = technicals.get("current_price", 0) if technicals else 0
        vs_line = round(current - float(floor), 2) if floor and current else None
        ob = kalshi.get_orderbook_imbalance(m.get("ticker", ""))
        summaries.append({
            "ticker": m.get("ticker"),
            "title": m.get("title"),
            "yes_bid": m.get("yes_bid_dollars"),
            "yes_ask": m.get("yes_ask_dollars"),
            "volume": m.get("volume_fp"),
            "close_time": m.get("close_time"),
            "_horizon": m.get("_horizon"),
            "_minutes_left": m.get("_minutes_left"),
            "reference_line": floor,
            "current_vs_line": vs_line,
            "W2_orderbook_imbalance": ob["imbalance"],
            "W2_yes_depth": ob["yes_depth"],
            "W2_no_depth": ob["no_depth"],
        })

    user_content = "\n\n".join(context_parts) + "\n\n" + json.dumps(summaries) if context_parts else json.dumps(summaries)

    try:
        claude_picks = _ask_claude(user_content)
    except Exception as e:
        print(f"  [advisor] Claude error: {e}")
        claude_picks = []

    try:
        gpt_picks = _ask_gpt(user_content)
    except Exception as e:
        print(f"  [advisor] GPT error: {e}")
        gpt_picks = []

    claude_map = {p["ticker"]: p for p in claude_picks}
    gpt_map = {p["ticker"]: p for p in gpt_picks}

    results = {}

    for ticker, c in claude_map.items():
        g = gpt_map.get(ticker)
        if g and g["side"] == c["side"]:
            # Both agree — full averaged confidence, strongest signal
            results[ticker] = {
                "ticker": ticker,
                "side": c["side"],
                "confidence": round((c["confidence"] + g["confidence"]) / 2, 3),
                "reasoning": f'[Both agree] Claude: {c["reasoning"]} | GPT: {g["reasoning"]}',
            }
        elif g and g["side"] != c["side"]:
            # Conflict — use whichever has higher confidence, discounted
            winner = c if c["confidence"] >= g["confidence"] else g
            results[ticker] = {
                "ticker": ticker,
                "side": winner["side"],
                "confidence": round(winner["confidence"] * 0.85, 3),
                "reasoning": f'[Models split] Using higher confidence: {winner["reasoning"]}',
            }
        else:
            # Only Claude picked this
            results[ticker] = {
                "ticker": ticker,
                "side": c["side"],
                "confidence": round(c["confidence"] * 0.9, 3),
                "reasoning": f'[Claude only] {c["reasoning"]}',
            }

    for ticker, g in gpt_map.items():
        if ticker not in results:
            # Only GPT picked this
            results[ticker] = {
                "ticker": ticker,
                "side": g["side"],
                "confidence": round(g["confidence"] * 0.9, 3),
                "reasoning": f'[GPT only] {g["reasoning"]}',
            }

    # LLMs are systematically ~3% overconfident — discount before returning
    for r in results.values():
        r["confidence"] = round(max(0.0, r["confidence"] - 0.03), 3)

    both_agree = sum(1 for r in results.values() if r["reasoning"].startswith("[Both agree]"))
    print(f"  [advisor] Claude: {len(claude_picks)} | GPT: {len(gpt_picks)} | Both agree: {both_agree} | Total: {len(results)}")
    return list(results.values())
