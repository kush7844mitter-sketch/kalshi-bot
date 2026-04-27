import requests
import math
import os

COINGECKO_IDS = {
    "BTC": "bitcoin",
    "ETH": "ethereum",
    "BNB": "binancecoin",
    "XRP": "ripple",
    "SHIB": "shiba-inu",
    "SOL": "solana",
}

def get_prices():
    ids = ",".join(COINGECKO_IDS.values())
    try:
        r = requests.get(
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": ids, "vs_currencies": "usd"},
            timeout=5,
        )
        r.raise_for_status()
        data = r.json()
        return {symbol: data[cg_id]["usd"] for symbol, cg_id in COINGECKO_IDS.items() if cg_id in data}
    except Exception:
        return {}

def get_btc_technicals():
    """
    Fetch last 60 1-min BTC candles from Kraken and compute technical indicators
    used to predict short-term BTC direction for 15-min binary markets.
    """
    try:
        r = requests.get(
            "https://api.kraken.com/0/public/OHLC",
            params={"pair": "XBTUSD", "interval": 1},
            timeout=8,
        )
        r.raise_for_status()
        candles = r.json().get("result", {}).get("XXBTZUSD", [])
        if len(candles) < 25:
            return {}

        closes  = [float(c[4]) for c in candles[-60:]]
        highs   = [float(c[2]) for c in candles[-60:]]
        lows    = [float(c[3]) for c in candles[-60:]]
        volumes = [float(c[6]) for c in candles[-60:]]
        current = closes[-1]

        # ── Momentum ──────────────────────────────────────────────────────────
        mom_5m  = (closes[-1] - closes[-6])  / closes[-6]  * 100 if len(closes) >= 6  else 0
        mom_15m = (closes[-1] - closes[-16]) / closes[-16] * 100 if len(closes) >= 16 else 0

        # ── Log returns ───────────────────────────────────────────────────────
        log_returns = [math.log(closes[i] / closes[i-1]) for i in range(1, len(closes))]

        # ── Volatility (1-min std dev scaled to remaining window) ─────────────
        recent_ret = log_returns[-14:]
        mean_r = sum(recent_ret) / len(recent_ret)
        vol_1m = math.sqrt(sum((x - mean_r) ** 2 for x in recent_ret) / len(recent_ret))
        vol_15m_usd = round(current * vol_1m * math.sqrt(15), 0)

        # ── RSI(14) ───────────────────────────────────────────────────────────
        gains  = [max(0, x) for x in log_returns[-14:]]
        losses = [abs(min(0, x)) for x in log_returns[-14:]]
        avg_gain = sum(gains) / 14
        avg_loss = sum(losses) / 14
        rs  = avg_gain / avg_loss if avg_loss > 0 else 100
        rsi = round(100 - (100 / (1 + rs)), 1)

        # ── EMA(9) and EMA(21) ────────────────────────────────────────────────
        def ema(prices, period):
            k = 2 / (period + 1)
            e = prices[0]
            for p in prices[1:]:
                e = p * k + e * (1 - k)
            return e
        ema9  = round(ema(closes[-30:], 9), 2)
        ema21 = round(ema(closes[-30:], 21), 2)
        ema_signal = "bullish" if ema9 > ema21 else "bearish"

        # ── Bollinger Bands (20-period, 2.5 SD for crypto volatility) ────────
        sma20    = sum(closes[-20:]) / 20
        std20    = math.sqrt(sum((c - sma20) ** 2 for c in closes[-20:]) / 20)
        bb_upper = round(sma20 + 2.5 * std20, 0)
        bb_lower = round(sma20 - 2.5 * std20, 0)
        bb_pos   = round((current - bb_lower) / (bb_upper - bb_lower), 3) if bb_upper != bb_lower else 0.5

        # ── MACD (5-13-8 fast settings for crypto scalping) ──────────────────
        ema5  = ema(closes, 5)
        ema13 = ema(closes, 13)
        macd_line = ema5 - ema13

        # Signal line = 8-period EMA of MACD values over last 21 candles
        macd_history = [ema(closes[:i], 5) - ema(closes[:i], 13) for i in range(14, len(closes) + 1)]
        signal_line  = ema(macd_history, 8) if len(macd_history) >= 8 else macd_line
        macd_hist    = round(macd_line - signal_line, 2)
        macd_signal  = "bullish" if macd_line > signal_line else "bearish"

        # ── Volume confirmation (current vs 20-bar average) ───────────────────
        avg_volume   = sum(volumes[-20:]) / 20
        vol_ratio    = round(volumes[-1] / avg_volume, 2) if avg_volume > 0 else 1.0
        vol_spike    = vol_ratio >= 1.5  # True if current volume is 50%+ above average

        # ── VWAP (30-min rolling) ─────────────────────────────────────────────
        typical_prices = [(highs[i] + lows[i] + closes[i]) / 3 for i in range(len(closes))]
        vwap_window = min(30, len(closes))
        tp_vol = sum(typical_prices[-vwap_window:][i] * volumes[-vwap_window:][i] for i in range(vwap_window))
        vol_sum = sum(volumes[-vwap_window:]) or 1
        vwap = round(tp_vol / vol_sum, 2)
        vwap_signal = "above_vwap" if current > vwap else "below_vwap"

        # ── Recent high/low (30 min) ──────────────────────────────────────────
        recent_high = round(max(highs[-30:]), 2)
        recent_low  = round(min(lows[-30:]), 2)

        # ── ADX(14) — trend strength ──────────────────────────────────────────
        n = 14
        trs, plus_dms, minus_dms = [], [], []
        for i in range(1, len(closes)):
            h, l, pc = highs[i], lows[i], closes[i-1]
            trs.append(max(h - l, abs(h - pc), abs(l - pc)))
            plus_dms.append(max(highs[i] - highs[i-1], 0) if (highs[i] - highs[i-1]) > (lows[i-1] - lows[i]) else 0)
            minus_dms.append(max(lows[i-1] - lows[i], 0) if (lows[i-1] - lows[i]) > (highs[i] - highs[i-1]) else 0)
        def wilder(vals, period):
            result = [sum(vals[:period])]
            for v in vals[period:]:
                result.append(result[-1] - result[-1] / period + v)
            return result
        atr14   = wilder(trs, n)
        pdi14   = wilder(plus_dms, n)
        mdi14   = wilder(minus_dms, n)
        dx_vals = []
        for a, p, m in zip(atr14, pdi14, mdi14):
            if a == 0:
                dx_vals.append(0)
            else:
                pdi = 100 * p / a
                mdi = 100 * m / a
                dx_vals.append(100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0)
        adx = round(sum(dx_vals[-n:]) / n, 1)
        tradeable_trend = adx >= 22  # below 22 = choppy/ranging

        # ── Choppiness Index (14-period) ──────────────────────────────────────
        chop_n = 14
        atr_sum = sum(trs[-chop_n:])
        chop_high = max(highs[-chop_n:])
        chop_low  = min(lows[-chop_n:])
        chop_range = chop_high - chop_low
        if chop_range > 0:
            chop = round(100 * math.log10(atr_sum / chop_range) / math.log10(chop_n), 1)
        else:
            chop = 50.0
        tradeable_chop = chop <= 61.8  # above 61.8 = choppy, above 70 = extreme chop

        # ── Mean Reversion Z-score (30-period) ───────────────────────────────
        mean_30 = sum(closes[-30:]) / 30
        std_30  = math.sqrt(sum((c - mean_30) ** 2 for c in closes[-30:]) / 30) or 1
        z_score = round((current - mean_30) / std_30, 2)
        # Positive z = above mean = overbought = reversion signal toward NO
        # Negative z = below mean = oversold = reversion signal toward YES
        if z_score >= 1.5:
            reversion_signal = "strong_reversion_down"
        elif z_score >= 0.75:
            reversion_signal = "mild_reversion_down"
        elif z_score <= -1.5:
            reversion_signal = "strong_reversion_up"
        elif z_score <= -0.75:
            reversion_signal = "mild_reversion_up"
        else:
            reversion_signal = "neutral"

        # ── Overall trend ─────────────────────────────────────────────────────
        if mom_15m > 0.15 and ema9 > ema21:
            trend = "strong_uptrend"
        elif mom_15m > 0.05:
            trend = "uptrend"
        elif mom_15m < -0.15 and ema9 < ema21:
            trend = "strong_downtrend"
        elif mom_15m < -0.05:
            trend = "downtrend"
        else:
            trend = "sideways"

        return {
            "current_price":      round(current, 2),
            "z_score_30m":        z_score,
            "reversion_signal":   reversion_signal,
            "mean_30m":           round(mean_30, 2),
            "trend":              trend,
            "momentum_5m_pct":    round(mom_5m, 3),
            "momentum_15m_pct":   round(mom_15m, 3),
            "rsi_14":             rsi,
            "ema9":               ema9,
            "ema21":              ema21,
            "ema_signal":         ema_signal,
            "macd_histogram":     macd_hist,
            "macd_signal":        macd_signal,
            "volume_ratio":       vol_ratio,
            "volume_spike":       vol_spike,
            "vwap_30m":           vwap,
            "vwap_signal":        vwap_signal,
            "volatility_15m_usd": vol_15m_usd,
            "bb_upper":           bb_upper,
            "bb_lower":           bb_lower,
            "bb_position":        bb_pos,
            "recent_high_30m":    recent_high,
            "recent_low_30m":     recent_low,
            "adx_14":             adx,
            "tradeable_trend":    tradeable_trend,
            "choppiness":         chop,
            "tradeable_chop":     tradeable_chop,
        }
    except Exception:
        return {}


def get_btc_liquidations():
    """
    Fetch BTC liquidation levels from CoinGlass.
    Returns a summary string for injection into AI prompt, or None if unavailable.
    """
    api_key = os.getenv("COINGLASS_API_KEY", "")
    if not api_key:
        return None
    try:
        r = requests.get(
            "https://open-api-v3.coinglass.com/api/futures/liquidation/coin-list",
            headers={"coinglassSecret": api_key},
            params={"symbol": "BTC"},
            timeout=5,
        )
        r.raise_for_status()
        data = r.json().get("data", [])
        if not data:
            return None
        d = data[0]
        long_liq  = d.get("longLiquidationUsd24h", 0)
        short_liq = d.get("shortLiquidationUsd24h", 0)
        total     = long_liq + short_liq
        dominant  = "longs" if long_liq > short_liq else "shorts"
        return (f"BTC liquidations (24h): ${total/1e6:.0f}M total — "
                f"${long_liq/1e6:.0f}M longs / ${short_liq/1e6:.0f}M shorts liquidated. "
                f"Dominant pressure: {dominant} being squeezed.")
    except Exception:
        return None


def extract_strike(ticker):
    """Pull the price strike from a ticker like KXBNBD-26APR1923-T499.99 → 499.99"""
    parts = ticker.split("-T")
    if len(parts) == 2:
        try:
            return float(parts[1])
        except ValueError:
            pass
    return None

def near_current_price(market, prices, pct=0.05):
    """Return True if this market's strike is within pct% of the current price."""
    ticker = market.get("ticker", "")
    strike = extract_strike(ticker)
    if strike is None:
        return True  # non-price market, keep it

    title = market.get("title", "").upper()
    for symbol, price in prices.items():
        if symbol in title or symbol in ticker.upper():
            return abs(strike - price) / price <= pct
    return True  # unknown symbol, keep it
