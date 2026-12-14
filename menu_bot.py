"""
Brown dining daily menu -> Telegram.

Pulls today's menus from Brown Dining's public menu feed (the same one
menus.dining.brown.edu uses), keeps only the stations you care about,
and sends one Telegram message.

Runs on GitHub Actions once a day (see .github/workflows/daily-menu.yml).
Standard library only - nothing to install.

Local test (prints instead of sending):
    python3 menu_bot.py --dry-run
    python3 menu_bot.py --dry-run --date 2026-12-07
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import date, datetime
from zoneinfo import ZoneInfo

MENU_URL = "https://esb-level1.brown.edu/services/oit/sys/brown-dining/v1/menus"
MENU_PAGE = "https://menus.dining.brown.edu"
TIMEZONE = ZoneInfo("America/New_York")

# ---------------------------------------------------------------------------
# What to send. Edit this block to change the filters.
#
# api_name    exact location name in Brown's feed
# label       what the message calls it
# skip_meals  meals never to send
# mode        "include" = send ONLY the stations listed
#             "exclude" = send everything EXCEPT the stations listed
# stations    station names, matched by how the name starts and ignoring
#             upper/lower case. Andrews adds serving hours to its station
#             names ("Deli 11a-3p"), so "Deli" still matches. "Halal"
#             matches both "Halal Lunch" and "Halal Dinner", and "Kosher"
#             matches "Kosher - Dairy" and "Kosher - Meat".
# only_items  (optional) only list dishes whose name contains one of these,
#             ignoring upper/lower case. If none is on today's menu, the
#             message says so (e.g. "No Beef Burger today.").
# skip_items  (optional) per station: hide dishes whose name contains any of
#             these words. Keyed by how the station name starts, e.g.
#             {"Grain Bowl": ["Rice", "Dressing"]}.
# ---------------------------------------------------------------------------
LOCATIONS = [
    {
        "api_name": "Sharpe Refectory",
        "label": "Ratty",
        "skip_meals": ["Breakfast"],
        "mode": "include",
        "stations": ["Lunch Comforts", "Dinner Comforts", "Halal", "Allergen Aware", "Kosher"],
    },
    {
        "api_name": "Verney-Woolley",
        "label": "V-Dub",
        "skip_meals": ["Breakfast"],
        "mode": "include",
        "stations": ["Lunch Comforts", "Dinner Comforts", "Lunch Sides", "Action Station", "Special"],
    },
    {
        "api_name": "Andrews Commons",
        "label": "Andrews",
        "skip_meals": [],
        "mode": "exclude",
        "stations": ["Deli", "Sandwich Bar", "Condiment Station", "Hot Sandwich", "Breakfast Sandwiches"],
    },
    {
        "api_name": "Ivy Room",
        "label": "Ivy Room",
        "skip_meals": [],
        "mode": "include",
        "stations": ["Grain Bowl", "Dinner Comforts"],
        # The Grain Bowl lists the same bases, toppings and dressings every
        # day; hide them so only that day's proteins (the bowl "type") show.
        "skip_items": {
            "Grain Bowl": ["Rice", "Quinoa", "Hummus", "Pickled Red Onion",
                           "Black Bean Salsa", "Cucumber Chickpea Salad", "Dressing"],
        },
    },
    {
        "api_name": "Josiah's",
        "label": "Jo's",
        "skip_meals": [],
        "mode": "include",
        "stations": ["Grill"],
        "only_items": ["Beef Burger"],
    },
]

# The feed lists raw ingredients and garnishes separately from real dishes
# (e.g. "Herb Cilantro", "Scallion Sliced 1/4\"", "Bread Pita" under the halal
# station). True hides those and keeps only prepared dishes.
HIDE_INGREDIENTS = True

MEAL_ORDER = ["Breakfast", "Brunch", "Lunch", "Dinner"]
TELEGRAM_LIMIT = 3800  # Telegram's hard limit is 4096; leave headroom
DIVIDER = "━━━━━━━━━━━━━━"  # line between dining halls


# --------------------------------------------------------------------------- fetching

def fetch_menus(retries=3):
    """Download the full 7-day feed (about 2.5 MB of JSON)."""
    req = urllib.request.Request(
        MENU_URL,
        headers={
            "Accept": "application/json",
            "User-Agent": "Mozilla/5.0 (brown-menu-bot; personal daily digest)",
        },
    )
    last_error = None
    for attempt in range(1, retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last_error = e
            print(f"Fetch attempt {attempt} failed: {e!r}", file=sys.stderr)
            if attempt < retries:
                time.sleep(15 * attempt)
    raise RuntimeError(f"Could not download the menu feed: {last_error!r}")


# --------------------------------------------------------------------------- filtering

def station_wanted(station_name, loc_cfg):
    name = station_name.strip().lower()
    hit = any(name.startswith(s.lower()) for s in loc_cfg["stations"])
    return hit if loc_cfg["mode"] == "include" else not hit


def short_station_name(station_name, meal):
    """'Lunch Comforts' under the Lunch heading -> 'Comforts'; 'Halal Dinner' -> 'Halal'."""
    cleaned = re.sub(rf"\b{re.escape(meal)}\b", "", station_name, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -,")
    return cleaned or station_name.strip()


def skip_for_station(station_name, loc_cfg):
    name = station_name.strip().lower()
    for prefix, words in (loc_cfg.get("skip_items") or {}).items():
        if name.startswith(prefix.lower()):
            return words
    return []


def dishes(station, only_items=None, skip_items=None):
    seen, out = set(), []
    wanted = [w.lower() for w in only_items or []]
    unwanted = [w.lower() for w in skip_items or []]
    for it in station.get("items") or []:
        name = (it.get("item") or "").strip()
        key = name.lower()
        if wanted:
            # Looking for specific dishes: keep only those, whatever their type.
            if not any(w in key for w in wanted):
                continue
        elif HIDE_INGREDIENTS and it.get("itemType") == "ingredient":
            continue
        if any(w in key for w in unwanted):
            continue
        if name and key not in seen:
            seen.add(key)
            out.append(name)
    return out


def build_location_block(feed_loc, loc_cfg, day_key):
    """Return the text block for one dining hall."""
    header = f"<b>{html.escape(loc_cfg['label'].upper(), quote=False)}</b>"
    if feed_loc is None:
        return f"{header}\n<i>Not in today's feed.</i>"

    meals = (feed_loc.get("meals") or {}).get(day_key) or []
    if not meals:
        return f"{header}\n<i>Closed today.</i>"

    meals = sorted(
        meals,
        key=lambda m: MEAL_ORDER.index(m.get("meal")) if m.get("meal") in MEAL_ORDER else 99,
    )
    lines = [header]
    for meal in meals:
        meal_name = meal.get("meal") or meal.get("name") or "Meal"
        if meal_name in loc_cfg["skip_meals"]:
            continue
        station_lines = []
        for st in (meal.get("menu") or {}).get("stations") or []:
            if not station_wanted(st.get("name", ""), loc_cfg):
                continue
            items = dishes(st, loc_cfg.get("only_items"), skip_for_station(st["name"], loc_cfg))
            if not items:
                continue
            label = html.escape(short_station_name(st["name"], meal_name), quote=False)
            station_lines.append(f"• <i>{label}:</i> " + html.escape(", ".join(items), quote=False))
        if station_lines:
            if len(lines) > 1:
                lines.append("")  # blank line between Lunch and Dinner
            lines.append(f"<b><u>{html.escape(meal_name, quote=False)}</u></b>")
            lines.extend(station_lines)

    if len(lines) == 1:
        if loc_cfg.get("only_items"):
            looking_for = " or ".join(loc_cfg["only_items"])
            lines.append(f"<i>No {html.escape(looking_for, quote=False)} today.</i>")
        else:
            lines.append("<i>Nothing from your stations today.</i>")
    return "\n".join(lines)


def build_message(feed, day):
    day_key = day.isoformat()
    by_name = {loc.get("name"): loc for loc in feed}
    title = f"🍽 <b>Brown dining · {day.strftime('%a %b')} {day.day}</b>"
    blocks = [build_location_block(by_name.get(c["api_name"]), c, day_key) for c in LOCATIONS]
    footer = f'<a href="{MENU_PAGE}">Full menus</a>'
    return title, blocks, footer


def split_into_messages(title, blocks, footer):
    """Pack blocks into as few messages as possible, each under Telegram's limit.

    Halls are separated by DIVIDER. If a day is too long for one message, it is
    split between halls where possible, and a split never leaves a stray divider.
    """
    # Each piece is (text, what goes before it when it shares a message with the previous piece).
    pieces = []
    for i, block in enumerate(blocks):
        between_halls = "\n\n" if i == 0 else f"\n\n{DIVIDER}\n\n"
        if len(block) <= TELEGRAM_LIMIT:
            pieces.append((block, between_halls))
            continue
        chunk, first = "", True  # a single huge block: split it by lines
        for line in block.split("\n"):
            if chunk and len(chunk) + len(line) + 1 > TELEGRAM_LIMIT:
                pieces.append((chunk, between_halls if first else "\n"))
                chunk, first = "", False
            chunk = f"{chunk}\n{line}" if chunk else line
        if chunk:
            pieces.append((chunk, between_halls if first else "\n"))
    pieces.append((footer, "\n\n"))

    messages, current = [], title
    for text, sep in pieces:
        if len(current) + len(sep) + len(text) > TELEGRAM_LIMIT:
            messages.append(current)
            current = text
        else:
            current = f"{current}{sep}{text}"
    messages.append(current)
    return messages


# --------------------------------------------------------------------------- sending

def send_telegram(text):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    chat_id = os.environ["TELEGRAM_CHAT_ID"]
    body = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=body,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Telegram refused the message ({e.code}): {detail}") from None
    if not result.get("ok"):
        raise RuntimeError(f"Telegram error: {result}")


def notify_failure(error):
    """Best effort: tell you on Telegram that today's menu didn't come through."""
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        return
    try:
        send_telegram(
            "⚠️ <b>Menu bot couldn't get today's menu.</b>\n"
            f"<code>{html.escape(str(error), quote=False)[:500]}</code>\n"
            f'<a href="{MENU_PAGE}">Open menus</a>'
        )
    except Exception as e:  # noqa: BLE001 - nothing else to do here
        print(f"Also failed to send the failure notice: {e!r}", file=sys.stderr)


# --------------------------------------------------------------------------- main

def main():
    parser = argparse.ArgumentParser(description="Send Brown dining highlights to Telegram.")
    parser.add_argument("--dry-run", action="store_true", help="print the message instead of sending it")
    parser.add_argument("--date", help="YYYY-MM-DD (default: today in Providence)")
    parser.add_argument("--file", help="read the feed from a saved JSON file instead of downloading")
    args = parser.parse_args()

    day = date.fromisoformat(args.date) if args.date else datetime.now(TIMEZONE).date()

    try:
        if args.file:
            with open(args.file, encoding="utf-8") as f:
                feed = json.load(f)
        else:
            feed = fetch_menus()
        if not isinstance(feed, list):
            raise RuntimeError(f"Unexpected feed format: {type(feed).__name__}")
    except Exception as e:  # noqa: BLE001
        print(f"ERROR: {e}", file=sys.stderr)
        if not args.dry_run:
            notify_failure(e)
        return 1

    messages = split_into_messages(*build_message(feed, day))

    if args.dry_run:
        for i, msg in enumerate(messages, 1):
            print(f"----- message {i}/{len(messages)} ({len(msg)} chars) -----")
            print(msg)
        return 0

    for msg in messages:
        send_telegram(msg)
        time.sleep(1)
    print(f"Sent {len(messages)} message(s) for {day.isoformat()}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
