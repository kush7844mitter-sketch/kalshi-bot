from dotenv import load_dotenv
import os
load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
import kalshi_client as k

resp = k.get("/portfolio/orders", params={"limit": 100})
orders = resp.get("orders", [])
print(f"Total orders: {len(orders)}\n")

total_spent = 0
for o in orders:
    cost = float(o.get("taker_fill_cost_dollars") or 0) + float(o.get("maker_fill_cost_dollars") or 0)
    count = float(o.get("fill_count_fp") or o.get("initial_count_fp") or 0)
    yes_price = o.get("yes_price_dollars", "?")
    no_price = o.get("no_price_dollars", "?")
    status = o.get("status", "?")
    action = o.get("action", "?")
    side = o.get("side", "?")
    price = yes_price if side == "yes" else no_price
    total_spent += cost
    print(f"{action.upper():4} {side.upper():3} | {int(count):3} contracts @ ${price} | cost=${cost:.2f} | {status} | {o['ticker'][:40]}")

print(f"\nTotal spent: ${total_spent:.2f}")
