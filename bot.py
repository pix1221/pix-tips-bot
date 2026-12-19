import os
import threading
import requests
from flask import Flask
from datetime import datetime, timezone
from telegram import Update
from telegram.ext import ApplicationBuilder, CommandHandler, ContextTypes

# 1. Environment variables (with your keys as fallbacks)
TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "9277090366:AAGUZnzI4tgK3Ai3M_zMavfqY1aqDMziVtc").strip()

API_FOOTBALL_KEY = os.environ.get("API_FOOTBALL_KEY", "012de9365e6503c64b696e47cecee89c")
YOUR_CHAT_ID = int(os.environ.get("YOUR_CHAT_ID", "8619268480"))

BASE_URL = "https://v3.football.api-sports.io"
HEADERS = {"x-apisports-key": API_FOOTBALL_KEY}

DAILY_FIXTURES = {}
DAILY_ODDS = {}
LAST_FETCH_DATE = ""
SENT_FIXTURES = set()

MIN_PROB = 60.0
MAX_PROB = 90.0
MIN_ODDS_EXOTIC = 1.30
MAX_ODDS_EXOTIC = 8.50

MAX_PER_MARKET = 5
MARKET_COUNTS = {}

ALLOWED_CORRECT_SCORES = {"1:0", "1:1", "0:0", "1-0", "1-1", "0-0"}
DRAW_REQUIRED_SCORES = {"0:0", "1:1", "0-0", "1-1"}
ALLOWED_OVER_LINES = {"Over 1.5", "Over 2.5", "Over 3.5"}

web_app = Flask(__name__)

@web_app.route("/")
def home():
    return f"Scanner Active! Matches loaded: {len(DAILY_FIXTURES)} | Counts: {MARKET_COUNTS}"

def run_web():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port)

def calc_prob(odd_val):
    return round((1 / odd_val) * 100, 1) if odd_val > 0 else 0

def can_send(market_name):
    return MARKET_COUNTS.get(market_name, 0) < MAX_PER_MARKET

def record_sent(market_name):
    MARKET_COUNTS[market_name] = MARKET_COUNTS.get(market_name, 0) + 1

def refresh_all_global_data(today_str):
    global DAILY_FIXTURES, DAILY_ODDS, LAST_FETCH_DATE
    DAILY_FIXTURES.clear()
    DAILY_ODDS.clear()
    SENT_FIXTURES.clear()
    MARKET_COUNTS.clear()

    # 1. Fetch ALL global fixtures for today
    fix_url = f"{BASE_URL}/fixtures?date={today_str}"
    fix_res = requests.get(fix_url, headers=HEADERS, timeout=30).json()
    for match in fix_res.get("response", []):
        fid = match["fixture"]["id"]
        DAILY_FIXTURES[fid] = match

    # 2. Bulk-fetch ALL global pre-match odds by date (capped to protect free quota)
    page = 1
    while page <= 10:
        odds_url = f"{BASE_URL}/odds?date={today_str}&page={page}"
        odds_res = requests.get(odds_url, headers=HEADERS, timeout=30).json()

        for item in odds_res.get("response", []):
            fid = item["fixture"]["id"]
            if item.get("bookmakers"):
                DAILY_ODDS[fid] = item["bookmakers"][0]["bets"]

        total_pages = odds_res.get("paging", {}).get("total", 1)
        if page >= total_pages:
            break
        page += 1

    LAST_FETCH_DATE = today_str

async def check_matches_job(context: ContextTypes.DEFAULT_TYPE):
    now_utc = datetime.now(timezone.utc)
    today_str = now_utc.strftime("%Y-%m-%d")

    if today_str != LAST_FETCH_DATE:
        refresh_all_global_data(today_str)

    for fid, match in DAILY_FIXTURES.items():
        if fid in SENT_FIXTURES or fid not in DAILY_ODDS:
            continue

        kickoff_ts = match["fixture"]["timestamp"]
        kickoff_dt = datetime.fromtimestamp(kickoff_ts, tz=timezone.utc)
        mins_until_start = (kickoff_dt - now_utc).total_seconds() / 60

        # Alert window: 25 to 40 minutes before kickoff
        if not (25 <= mins_until_start <= 40):
            continue

        home = match["teams"]["home"]["name"]
        away = match["teams"]["away"]["name"]
        league = match["league"]["name"]
        country = match["league"]["country"]

        bets = DAILY_ODDS[fid]

        # Pre-check if match supports 0:0 or 1:1 within @1.30 - @8.50
        has_ft_draw_score = False
        has_ht_draw_score = False

        for bet in bets:
            b_id = bet["id"]
            if b_id in {10, 31}:
                for val in bet["values"]:
                    lbl = str(val["value"])
                    try:
                        o_val = float(val["odd"])
                    except ValueError:
                        continue
                    if lbl in DRAW_REQUIRED_SCORES and (MIN_ODDS_EXOTIC <= o_val <= MAX_ODDS_EXOTIC):
                        if b_id == 10:
                            has_ft_draw_score = True
                        elif b_id == 31:
                            has_ht_draw_score = True

        if not has_ht_draw_score:
            has_ht_draw_score = has_ft_draw_score

        match_picks = []

        for bet in bets:
            bet_id = bet["id"]

            for val in bet["values"]:
                label = str(val["value"])
                try:
                    odd = float(val["odd"])
                except ValueError:
                    continue

                prob = calc_prob(odd)
                in_standard_range = (MIN_PROB <= prob <= MAX_PROB)

                # 1. 1X2 (Full-Time Draw requires 0:0 or 1:1 scoreline support)
                if bet_id == 1 and in_standard_range:
                    if label == "Draw":
                        if has_ft_draw_score and can_send("Draw"):
                            match_picks.append(("Draw", f"• Draw (0:0 / 1:1): *{label}* ({prob}% | @{odd:.2f})"))
                    else:
                        if can_send("1X2"):
                            match_picks.append(("1X2", f"• 1X2: *{label}* ({prob}% | @{odd:.2f})"))

                # 2. Double Chance
                elif bet_id == 12 and in_standard_range and can_send("Double Chance"):
                    match_picks.append(("Double Chance", f"• Double Chance: *{label}* ({prob}% | @{odd:.2f})"))

                # 3. Both Teams to Score
                elif bet_id == 8 and in_standard_range and can_send("BTTS"):
                    match_picks.append(("BTTS", f"• BTTS: *{label}* ({prob}% | @{odd:.2f})"))

                # 4. Over 1.5 / 2.5 / 3.5 Goals
                elif bet_id == 5 and label in ALLOWED_OVER_LINES and in_standard_range:
                    if can_send(label):
                        match_picks.append((label, f"• Goals: *{label}* ({prob}% | @{odd:.2f})"))

                # 5. 1st Half Draw (Requires 0:0 or 1:1 scoreline support)
                elif bet_id == 13 and label == "Draw" and in_standard_range and has_ht_draw_score and can_send("1st Half Draw"):
                    match_picks.append(("1st Half Draw", f"• 1st Half (0:0 / 1:1): *Draw* ({prob}% | @{odd:.2f})"))

                # 6. HT/FT (@1.30 to @8.50)
                elif bet_id == 7 and (MIN_ODDS_EXOTIC <= odd <= MAX_ODDS_EXOTIC) and can_send("HT/FT"):
                    match_picks.append(("HT/FT", f"• HT/FT: *{label}* ({prob}% | @{odd:.2f})"))

                # 7. Correct Score: Only 1-0, 1-1, 0-0 (@1.30 to @8.50)
                elif bet_id == 10 and label in ALLOWED_CORRECT_SCORES and (MIN_ODDS_EXOTIC <= odd <= MAX_ODDS_EXOTIC) and can_send("Correct Score"):
                    match_picks.append(("Correct Score", f"• Correct Score: *{label}* ({prob}% | @{odd:.2f})"))

        SENT_FIXTURES.add(fid)

        if match_picks:
            formatted_lines = []
            for m_key, line_text in match_picks:
                if can_send(m_key):
                    record_sent(m_key)
                    count_now = MARKET_COUNTS[m_key]
                    formatted_lines.append(f"{line_text} `[{count_now}/{MAX_PER_MARKET}]`")

            if formatted_lines:
                alert_msg = (
                    f"⏰ *KICKOFF IN ~{int(mins_until_start)} MINS*\n"
                    f"🌍 *{country} — {league}*\n"
                    f"⚽ *{home} vs {away}*\n\n"
                    + "\n".join(formatted_lines)
                )
                await context.bot.send_message(chat_id=YOUR_CHAT_ID, text=alert_msg, parse_mode="Markdown")

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        f"🌍 *Global Scanner Active!*\n"
        f"• Standard Markets: `{MIN_PROB}%` – `{MAX_PROB}%`\n"
        f"• Draws & 1st Half Draws: Filtered for `0:0` or `1:1` only\n"
        f"• HT/FT & Correct Score (`1-0`, `1-1`, `0-0`): `@{MIN_ODDS_EXOTIC:.2f}` – `@{MAX_ODDS_EXOTIC:.2f}`\n"
        f"• Daily Limit: `{MAX_PER_MARKET}` tips per market\n\n"
        f"Send /counts anytime to check today's remaining tip slots.",
        parse_mode="Markdown"
    )

async def check_counts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not MARKET_COUNTS:
        await update.message.reply_text("No tips sent yet today (0/5 across all markets).")
        return
    lines = [f"• *{k}*: {v}/{MAX_PER_MARKET}" for k, v in MARKET_COUNTS.items()]
    await update.message.reply_text("📊 *Today's Sent Tip Counts:*\n\n" + "\n".join(lines), parse_mode="Markdown")

if __name__ == "__main__":
    import asyncio
    asyncio.set_event_loop(asyncio.new_event_loop())

    threading.Thread(target=run_web, daemon=True).start()

    app = ApplicationBuilder().token(TELEGRAM_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("counts", check_counts))

    app.job_queue.run_repeating(check_matches_job, interval=300, first=5)

    print("Global Bot Running...")
    app.run_polling(stop_signals=None)

