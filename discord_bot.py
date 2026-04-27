"""
Discord bot — runs as a systemd service on EC2.
Listens for commands in the configured channel and controls the bot remotely.

Commands:
  !status   — current state, daily P&L, positions
  !pause    — stop new bets immediately
  !resume   — resume betting
  !config   — show current bot_config.json settings
  !help     — list commands
"""
import os
import json
import discord
from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

TOKEN      = os.getenv("DISCORD_BOT_TOKEN", "")
CHANNEL_ID = int(os.getenv("DISCORD_CHANNEL_ID", "0"))
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_config.json")
STATE_FILE  = os.path.join(os.path.dirname(os.path.abspath(__file__)), "state.json")

intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)


def load_config():
    with open(CONFIG_FILE) as f:
        return json.load(f)

def save_config(config):
    with open(CONFIG_FILE, "w") as f:
        json.dump(config, f, indent=2)

def load_state():
    if not os.path.exists(STATE_FILE):
        return {}
    with open(STATE_FILE) as f:
        return json.load(f)


@client.event
async def on_ready():
    print(f"[discord] Bot ready as {client.user}")
    channel = client.get_channel(CHANNEL_ID)
    if channel:
        await channel.send("🤖 Kalshi bot online and monitoring.")


@client.event
async def on_message(message):
    if message.channel.id != CHANNEL_ID:
        return
    if message.author == client.user:
        return

    cmd = message.content.strip().lower()

    if cmd == "!status":
        state  = load_state()
        config = load_config()
        spent  = state.get("daily_spent", 0.0)
        losses = state.get("consecutive_losses", 0)
        daily_losses = state.get("daily_losses", 0)
        paused = state.get("pause_until")
        manual = config.get("manual_pause", False)

        status_lines = [
            "**📊 Bot Status**",
            f"Daily spent: **${spent:.2f}**",
            f"Bets today: **{len(state.get('bet_tickers', {}))}**",
            f"Daily losses: **{daily_losses}** | Consecutive: **{losses}**",
            f"Manual pause: **{'ON ⏸️' if manual else 'OFF ▶️'}**",
            f"Loss pause: **{'enabled' if config.get('loss_pause_enabled', True) else 'disabled'}**",
            f"Confidence floor: **{config.get('min_confidence', 0.65):.0%}**",
            f"Max price: **${config.get('max_price', 0.72):.2f}**",
        ]
        if paused:
            status_lines.append(f"⏸️ Auto-paused until: **{paused}**")

        await message.channel.send("\n".join(status_lines))

    elif cmd == "!pause":
        config = load_config()
        config["manual_pause"] = True
        save_config(config)
        await message.channel.send("⏸️ **Bot paused.** No new bets will be placed. Send `!resume` to unpause.")

    elif cmd == "!resume":
        config = load_config()
        config["manual_pause"] = False
        save_config(config)
        await message.channel.send("▶️ **Bot resumed.** Back to hunting.")

    elif cmd == "!config":
        config = load_config()
        lines = ["**⚙️ Current Config**"]
        for k, v in config.items():
            if k != "review_history":
                lines.append(f"`{k}`: **{v}**")
        await message.channel.send("\n".join(lines))

    elif cmd == "!help":
        await message.channel.send(
            "**🤖 Kalshi Bot Commands**\n"
            "`!status` — current state, spend, losses\n"
            "`!pause` — stop new bets immediately\n"
            "`!resume` — resume betting\n"
            "`!config` — show bot_config settings\n"
            "`!help` — this message"
        )


if __name__ == "__main__":
    if not TOKEN:
        print("DISCORD_BOT_TOKEN not set in .env")
    else:
        client.run(TOKEN)
