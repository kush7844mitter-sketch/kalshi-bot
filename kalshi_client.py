import time
import base64
import requests
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from dotenv import load_dotenv
from datetime import datetime, timezone
import os

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

BASE_URL = "https://api.elections.kalshi.com/trade-api/v2"
API_PATH_PREFIX = "/trade-api/v2"

def load_private_key():
    path = os.getenv("KALSHI_PRIVATE_KEY_PATH").strip()
    with open(path, "rb") as f:
        return serialization.load_pem_private_key(f.read(), password=None)

def sign_request(method, path):
    key_id = os.getenv("KALSHI_KEY_ID").strip()
    private_key = load_private_key()
    ts = str(int(time.time() * 1000))
    full_path = API_PATH_PREFIX + path
    message = (ts + method.upper() + full_path).encode("utf-8")
    signature = private_key.sign(
        message,
        padding.PSS(mgf=padding.MGF1(hashes.SHA256()), salt_length=padding.PSS.MAX_LENGTH),
        hashes.SHA256(),
    )
    sig_b64 = base64.b64encode(signature).decode("utf-8")
    return {
        "KALSHI-ACCESS-KEY": key_id,
        "KALSHI-ACCESS-TIMESTAMP": ts,
        "KALSHI-ACCESS-SIGNATURE": sig_b64,
        "Content-Type": "application/json",
    }

def get(path, params=None):
    headers = sign_request("GET", path)
    r = requests.get(BASE_URL + path, headers=headers, params=params)
    r.raise_for_status()
    return r.json()

def post(path, body):
    headers = sign_request("POST", path)
    r = requests.post(BASE_URL + path, headers=headers, json=body)
    r.raise_for_status()
    return r.json()

def minutes_until_close(market):
    close_str = market.get("close_time") or market.get("expected_expiration_time")
    if not close_str:
        return None
    close = datetime.fromisoformat(close_str.replace("Z", "+00:00"))
    delta = (close - datetime.now(timezone.utc)).total_seconds() / 60
    return round(delta, 1)

def tag_market(market):
    mins = minutes_until_close(market)
    if mins is None:
        market["_horizon"] = "unknown"
    elif mins <= 15:
        market["_horizon"] = "15min"
    elif mins <= 60:
        market["_horizon"] = "1hr"
    else:
        market["_horizon"] = "long"
    market["_minutes_left"] = mins
    return market

CRYPTO_PRICE_SERIES = [
    "KXBTC15M",   # Bitcoin 15-min up/down
    "BTCD",       # Bitcoin above/below
    "KXETHD",     # Ethereum above/below
    "KXBNBD",     # BNB directional
    "KXRIPPLED",  # XRP above/below
    "KXSHIBAD",   # Shiba above/below
    "BTCD-B",     # BTC above/below (alt)
    "KXSOLANAATH",# Solana ATH
]

def get_markets_from_events(limit=20, category=None, series_ticker=None):
    params = {"limit": limit, "status": "open", "with_nested_markets": True}
    if category:
        params["category"] = category
    if series_ticker:
        params["series_ticker"] = series_ticker
    resp = get("/events", params=params)
    markets = []
    for event in resp.get("events", []):
        for m in event.get("markets", []):
            if float(m.get("yes_ask_dollars") or 0) > 0:
                markets.append(tag_market(m))
    return markets

def get_crypto_markets():
    """Fetch short-term crypto price markets from known series."""
    markets = []
    seen = set()
    for series in CRYPTO_PRICE_SERIES:
        for m in get_markets_from_events(limit=100, series_ticker=series):
            if m["ticker"] not in seen:
                seen.add(m["ticker"])
                markets.append(m)
    # Sort by time left, shortest first, keep only markets closing within 4 hours
    markets = [m for m in markets if (m.get("_minutes_left") or 9999) > 0]
    markets.sort(key=lambda m: m.get("_minutes_left") or 9999)
    return markets

def get_open_positions():
    resp = get("/portfolio/positions")
    positions = resp.get("market_positions", [])
    return {p["ticker"] for p in positions if float(p.get("position_fp", 0)) != 0}

def get_balance():
    return get("/portfolio/balance")

def get_open_orders():
    return get("/portfolio/orders", params={"status": "resting"})

def cancel_order(order_id):
    headers = sign_request("DELETE", f"/portfolio/orders/{order_id}")
    r = requests.delete(BASE_URL + f"/portfolio/orders/{order_id}", headers=headers)
    r.raise_for_status()
    return r.json()

def get_market(ticker):
    return get(f"/markets/{ticker}")

def get_orderbook_imbalance(ticker):
    """Returns YES bid depth, NO bid depth, and imbalance ratio (0-1, >0.5 = bullish)."""
    try:
        r = get(f"/markets/{ticker}/orderbook")
        book = r.get("orderbook_fp", {})
        yes_depth = sum(float(q) for _, q in book.get("yes_dollars", []))
        no_depth  = sum(float(q) for _, q in book.get("no_dollars", []))
        total = yes_depth + no_depth
        imbalance = round(yes_depth / total, 3) if total > 0 else 0.5
        return {"yes_depth": round(yes_depth, 0), "no_depth": round(no_depth, 0), "imbalance": imbalance}
    except Exception:
        return {"yes_depth": 0, "no_depth": 0, "imbalance": 0.5}

def place_order(ticker, side, contracts, price_cents):
    body = {
        "ticker": ticker,
        "action": "buy",
        "side": side,
        "type": "limit",
        "count": contracts,
        "yes_price" if side == "yes" else "no_price": price_cents,
    }
    return post("/portfolio/orders", body)
