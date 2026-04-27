import os
from dotenv import load_dotenv
import kalshi_client as kalshi

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

STARTING_BANKROLL = float(os.getenv("STARTING_BANKROLL", "100.00"))
DAILY_LOSS_LIMIT = float(os.getenv("DAILY_LOSS_LIMIT", "25.00"))

def get_betting_budget():
    """
    Returns (allowed_to_bet, reason).
    Only bet with house money — profit above STARTING_BANKROLL, in $100 increments.
    """
    balance_resp = kalshi.get_balance()
    cash = balance_resp.get("balance", 0) / 100

    house_money = cash - STARTING_BANKROLL
    if house_money <= 0:
        return 0, f"No house money yet (cash=${cash:.2f}, need >${STARTING_BANKROLL:.2f})"

    return house_money, f"House money: ${house_money:.2f} → betting budget: ${house_money:.2f}"

def get_daily_loss_limit(budget):
    """Cap daily loss at DAILY_LOSS_LIMIT or the full budget, whichever is smaller."""
    return min(DAILY_LOSS_LIMIT, budget)
