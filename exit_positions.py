from dotenv import load_dotenv
import os
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
import kalshi_client as k

to_exit = [
    ("KXNEXTSPEAKER-31-HJEF", "yes", 36),
    ("KXMOONMAN-31-USA",       "yes", 32),
    ("KXWARMING-50",           "yes", 30),
    ("KXTRILLIONAIRE-30-EM",   "yes", 22),
]

for ticker, side, contracts in to_exit:
    try:
        m = k.get_market(ticker).get("market", {})
        bid = float(m.get("yes_bid_dollars") or 0)
        if bid <= 0:
            print(f"  No bid for {ticker}, skipping")
            continue
        price_cents = round(bid * 100)
        body = {
            "ticker": ticker,
            "action": "sell",
            "side": side,
            "type": "limit",
            "count": contracts,
            "yes_price": price_cents,
        }
        r = k.post("/portfolio/orders", body)
        print(f"  SOLD {ticker}: {contracts} @ ${bid:.2f} = ${contracts*bid:.2f} | {r['order']['order_id']}")
    except Exception as e:
        print(f"  FAIL {ticker}: {e}")
