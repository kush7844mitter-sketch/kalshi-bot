import os
import requests
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

WEBHOOK_URL = os.getenv("DISCORD_WEBHOOK_URL", "")

def send(message: str, urgent=False):
    if not WEBHOOK_URL:
        return
    content = f"@here {message}" if urgent else message
    try:
        requests.post(WEBHOOK_URL, json={"content": content}, timeout=5)
    except Exception:
        pass

def bet_placed(ticker, side, confidence, price, cost, reasoning):
    emoji = "🟢" if side == "yes" else "🔴"
    send(
        f"{emoji} **BET PLACED**\n"
        f"`{ticker}`\n"
        f"Side: **{side.upper()}** | Confidence: **{confidence:.0%}** | Price: **${price:.2f}** | Cost: **${cost:.2f}**\n"
        f"_{reasoning[:120]}_"
    )

def bet_exited(ticker, side, pnl, reason):
    emoji = "✅" if pnl >= 0 else "❌"
    send(
        f"{emoji} **EXIT**\n"
        f"`{ticker}` | {side.upper()}\n"
        f"P&L: **${pnl:+.4f}** | {reason}",
        urgent=(pnl < -1.0)
    )

def bet_settled(ticker, profit):
    emoji = "✅" if profit >= 0 else "❌"
    send(f"{emoji} **SETTLED** `{ticker}` | P&L: **${profit:+.4f}**")

def alert(message: str):
    send(f"⚠️ **ALERT:** {message}", urgent=True)
