"""
Brown dining daily menu -> Telegram.

Pulls today's menus from Brown Dining's public menu feed (the same one
menus.dining.brown.edu uses), keeps only the stations you care about, removes
clutter (sauces, dressings, garnishes, plain rice, ...) and sends one Telegram
message.

Started every morning by a cron-job.org job that presses "Run workflow"
(see .github/workflows/daily-menu.yml). Standard library only.

Local test (prints instead of sending):
    python3 menu_bot.py --dry-run
    python3 menu_bot.py --dry-run --date 2026-12-07
    python3 menu_bot.py --dry-run --file saved_feed.json --explain
"""

import argparse
import html
import json
import os
import re
import sys
import time
import traceback
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MENU_URL = "https://esb-level1.brown.edu/services/oit/sys/brown-dining/v1/menus"
MENU_PAGE = "https://menus.dining.brown.edu"
TIMEZONE = ZoneInfo("America/New_York")

# ---------------------------------------------------------------------------
# What to send. Edit this block to change the filters.
#
# api_name    exact location name in Brown's feed
# label       what the message calls it
# skip_meals  meals never to send (matched by how the meal name starts)
# mode        "include" = send ONLY the stations listed
#             "exclude" = send everything EXCEPT the stations listed
# stations    station names. A name matches wherever it appears as whole
#             words, ignoring upper/lower case and any serving hours:
#             "Deli" matches "Deli 11a-3p", "Comforts" matches "Lunch
#             Comforts" and "Dinner Comforts", "Bowl" matches "Grain Bowl"
#             and "Burrito Bowl".
# known_other_stations
#             (optional, include mode) stations you've deliberately left
#             out. Any OTHER station that shows up (a new or renamed one)
#             gets a one-line "New station today" note, so nothing
#             disappears silently.
# only_items  (optional) only list dishes containing all the words of one of
#             these (e.g. "Beef Burger" matches "Grilled Beef Burger" but
#             not "Impossible Burger"). If none is on, the message says so.
# skip_items  (optional) per station: hide dishes containing one of these
#             words, unless the dish has a protein in it (chicken, tofu...).
# ---------------------------------------------------------------------------
LOCATIONS = [
    {
        "api_name": "Sharpe Refectory",
        "label": "Ratty",
        "skip_meals": ["Breakfast"],
        "mode": "include",
        "stations": ["Comforts", "Halal", "Allergen Aware", "Kosher"],
        "known_other_stations": ["Soups", "Salad Bar", "Harvest", "Southwest", "Pizza", "Pasta",
                                 "Grill", "Deli", "Sweets", "Special", "Omelet Bar", "Waffles"],
    },
    {
        "api_name": "Verney-Woolley",
        "label": "V-Dub",
        "skip_meals": ["Breakfast"],
        "mode": "include",
        "stations": ["Comforts", "Lunch Sides", "Action Station", "Special"],
        "known_other_stations": ["Salad Bar", "Grill", "Deli", "Sweets", "Pastry", "Soup", "Waffles",
                                 "Condiment", "Accompaniments", "Dinner Sides"],
    },
    {
        "api_name": "Andrews Commons",
        "label": "Andrews",
        "skip_meals": [],
        "mode": "exclude",
        "stations": ["Deli", "Sandwich Bar", "Condiment", "Hot Sandwich", "Breakfast Sandwiches"],
    },
    {
        "api_name": "Ivy Room",
        "label": "Ivy Room",
        "skip_meals": [],
        "mode": "include",
        # "Bowl" covers the Grain Bowl and whatever bowl rotates in
        # (e.g. a Burrito Bowl), even if the station gets renamed.
        "stations": ["Bowl", "Dinner Comforts"],
        # Bowls list the same bases and toppings every day; hide them so only
        # that day's proteins (the bowl "type") show.
        "skip_items": {
            "Bowl": ["Rice", "Quinoa", "Hummus", "Pickled", "Salsa", "Salad", "Dressing",
                     "Beans", "Fajita", "Corn", "Lettuce", "Slaw", "Chips", "Tortilla", "Queso"],
        },
        "known_other_stations": ["Grab and Go", "Smoothie", "Deli"],
    },
    {
        "api_name": "Josiah's",
        "label": "Jo's",
        "skip_meals": [],
        "mode": "exclude",  # look at every station, so a renamed grill still counts
        "stations": [],
        "only_items": ["Beef Burger"],
    },
]

# The feed lists raw ingredients separately from prepared dishes ("Herb
# Cilantro", "Bread Pita"). True hides them, except a protein that no prepared
# dish at that station already covers (e.g. the pho bar's "Beef Shaved").
HIDE_INGREDIENTS = True
# Drop sauces, dressings, garnishes, dips, pickles and plain bases (see below).
REMOVE_CLUTTER = True

MEAL_ORDER = ["breakfast", "brunch", "lunch", "dinner", "late night"]
TELEGRAM_LIMIT = 3800  # Telegram's hard limit is 4096; leave headroom
DIVIDER = "━━━━━━━━━━━━━━"  # line between dining halls

# ---------------------------------------------------------------------------
# Clutter rules. They look at a dish's main noun: the last word before
# "with" / "w/" / "in" (so "Chicken with BBQ Sauce" is chicken, but "Chicken
# Tinga Sauce" is a sauce). Anything not caught here is kept, so new dishes
# always show up.
# ---------------------------------------------------------------------------
# Always clutter, whatever else the name says ("Chicken Tinga Sauce").
CLUTTER_NOUNS = {
    "sauce", "sauces", "dressing", "dressings", "vinaigrette", "gravy", "aioli", "mayo",
    "mayonnaise", "marinade", "glaze", "dip", "dips", "oil", "topping", "toppings",
    "accompaniment", "accompaniments", "condiment", "condiments",
}
# Clutter in short names (max 3 words) without a protein: "Black Bean Salsa",
# "Marinated Olives", "Toasted Sesame Seeds". Longer dishes ("Green Beans
# Roasted Tomato and Black Olives") or ones with a protein ("Fish and Chips")
# are kept.
SHORT_CLUTTER_NOUNS = {
    "salsa", "guacamole", "guac", "hummus", "babaganoush", "ganoush", "ghanoush", "matbucha",
    "tzatziki", "seed", "seeds", "crumb", "crumbs", "sprinkle", "sprinkles", "crouton",
    "croutons", "strip", "strips", "chip", "chips", "pickle", "pickles", "olive", "olives",
    "kimchi", "harissa", "chimichurri", "pesto", "relish", "chutney", "syrup", "jam", "jelly",
    "cilantro", "scallion", "scallions", "parsley", "herbs", "garnish", "queso", "onions",
    "cucumbers",
}
CLUTTER_FIRST_WORDS = {"sauce", "dressing"}  # inventory-style names: "Sauce Marinara Chunky"
SHORT_CLUTTER_FIRST_WORDS = {"salsa", "pickled", "sliced"}  # "Salsa Roja", "Pickled Carrot"
CLUTTER_PHRASES = ("pico de gallo", "chili crisp", "fajita mix")  # unless a protein is named
MEAT_SAUCE_WORDS = {"bolognese", "ragu", "ragù", "meat"}  # these sauces ARE the dish
PROTEIN_WORDS = {
    "chicken", "chick'n", "beef", "pork", "turkey", "lamb", "shrimp", "fish", "salmon", "tuna",
    "cod", "tilapia", "pollock", "haddock", "crab", "scallop", "scallops", "tofu", "tempeh",
    "seitan", "steak", "sausage", "sausages", "meatball", "meatballs", "falafel", "duck", "egg",
    "eggs", "ham", "brisket", "barbacoa", "carnitas", "chorizo", "sofritas", "burger", "burgers",
    "wings", "drumsticks", "shawarma", "gyro", "kebab", "kabob", "herring", "trout", "mackerel",
    "sardine", "sardines", "anchovy", "anchovies", "halibut", "swordfish", "catfish", "mahi", "lobster",
    "clam", "clams", "mussels", "octopus", "squid", "calamari", "lox", "veal", "bison", "venison",
    "goat", "paneer", "halloumi", "jackfruit",
}
FILLER_WORDS = {"house", "made", "housemade", "retail", "aak", "gf"}  # "Ranch Dressing House Made"
PLAIN_BASES = re.compile(r"""^(?:
      (?:(?:steamed|plain|seasoned|white|brown|jasmine|basmati|sticky)\s+)*rice
    | quinoa
    | (?:(?:penne|rigatoni|ziti|spaghetti|fusilli|elbow|whole\s+wheat)\s+)?(?:pasta|noodles)
      (?:\s+(?:penne|rigatoni|ziti))?
    | rice\s+noodles?
    | (?:(?:pita|naan|white|wheat|sliced)\s+)?(?:bread|rolls?|buns?)
    | (?:(?:flour|corn)\s+)?tortillas?
)$""", re.X)
# Raw-ingredient proteins worth showing when no prepared dish covers them.
RESCUE_PROTEINS = {"beef", "chicken", "pork", "turkey", "lamb", "shrimp", "salmon", "tuna",
                   "tofu", "tempeh", "steak", "fish"}
RESCUE_SKIP_WORDS = {"boneless", "skinless", "raw", "patty", "patties", "breaded", "popcorn",
                     "deli", "bun", "buns"}
PROTEIN_SYNONYMS = {"beef": {"burger", "cheeseburger", "hamburger", "steak", "bulgogi", "brisket"}}

WORD_RE = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")
EXPLAIN = []  # filled with (hall, station, dish, reason) when --explain is used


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
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, ConnectionError) as e:
            last_error = e
            print(f"Fetch attempt {attempt} failed: {e!r}", file=sys.stderr)
            if attempt < retries:
                time.sleep(15 * attempt)
    raise RuntimeError(f"Could not download the menu feed: {last_error!r}")


def check_feed(feed):
    if not isinstance(feed, list):
        raise RuntimeError(f"Unexpected feed format: {type(feed).__name__} instead of a list")
    if not any(isinstance(loc, dict) and loc.get("name") for loc in feed):
        raise RuntimeError("Brown's menu feed came back empty")


# --------------------------------------------------------------------------- text helpers

def words_of(text):
    return WORD_RE.findall(str(text).lower())


def _word_pattern(phrase):
    return re.compile(r"(?<![\w'])" + re.escape(phrase.lower()) + r"(?:s|es)?(?![\w'])")


def has_word(text, phrases):
    """True if any phrase appears in text as whole word(s); plurals count."""
    low = str(text).lower()
    return any(_word_pattern(p).search(low) for p in phrases)


def has_protein(text):
    return any(w in PROTEIN_WORDS for w in words_of(text))


def _singular(w):
    return w[:-1] if len(w) > 3 and w.endswith("s") else w


def has_all_words(text, target):
    have = {_singular(w) for w in words_of(text)}
    return all(_singular(w) in have for w in words_of(target))


def station_matches(station_name, pattern):
    """'Deli' matches 'Deli 11a-3p'; 'Comforts' matches 'Lunch Comforts'."""
    return re.search(r"(?:^|[^a-z0-9])" + re.escape(pattern.lower()), str(station_name).lower()) is not None


def clean_name(name, station_name=""):
    """Tidy kitchen codes out of dish names: '*Roasted Zucchini' -> 'Roasted Zucchini',
    'VW - Cheese Pizza' -> 'Cheese Pizza', 'Herb Roasted Potatoes - AAK' -> 'Herb Roasted
    Potatoes', and 'Kosher ...' under a Kosher station -> '...'."""
    original = str(name or "").strip()
    n = re.sub(r"\s+", " ", original).lstrip("*").strip()
    n = re.sub(r"^(?:VW|MDR)\s*-\s*", "", n)
    n = re.sub(r"^IVY\s+(?=\S)", "", n, flags=re.I)
    n = re.sub(r"\s*\((?:dairy|meat)\s+kitchen\)\s*$", "", n, flags=re.I)
    n = re.sub(r"\s*-\s*(?:dairy|meat)\s+kitchen\s*$", "", n, flags=re.I)
    n = re.sub(r"\s*-?\s*\bAAK\b\s*$", "", n)
    n = re.sub(r"\s*-\s*(?:retail|brd/fried)\s*$", "", n, flags=re.I)
    station_first = (str(station_name).split() or [""])[0].lower()
    if station_first in ("kosher", "halal"):
        n = re.sub(rf"^{station_first}\s+", "", n, flags=re.I)
    n = re.sub(r"^(Tenders|Nuggets|Strips|Wings) (Chicken|Tofu|Fish)$", r"\2 \1", n, flags=re.I)
    n = n.strip(" -")
    return n or original


def tidy_inventory_name(name):
    """'Beef Shaved' -> 'Shaved Beef'."""
    parts = name.split()
    if len(parts) == 2 and parts[1].lower() in {"shaved", "sliced", "diced", "ground", "pulled", "grilled", "roasted"}:
        return f"{parts[1].capitalize()} {parts[0].capitalize()}"
    return name


def clutter_reason(name):
    """Why a dish counts as clutter, or None to keep it."""
    low = name.lower()
    head = re.sub(r"\([^)]*\)", " ", low)  # ignore "(Moroccan Salsa)"-style notes
    head = re.split(r"\s(?:with|w/|in)\s", head, maxsplit=1)[0]
    words = words_of(head)
    while words and words[-1] in FILLER_WORDS:
        words.pop()
    if not words:
        return None
    protein = any(w in PROTEIN_WORDS for w in words)
    first, last = words[0], words[-1]
    if PLAIN_BASES.match(" ".join(words)):
        return "plain base"
    if last in CLUTTER_NOUNS or first in CLUTTER_FIRST_WORDS:
        if any(w in MEAT_SAUCE_WORDS for w in words):
            return None
        return f"{last if last in CLUTTER_NOUNS else first}"
    if not protein:
        if any(p in head for p in CLUTTER_PHRASES):
            return "condiment"
        if len(words) <= 3 and (last in SHORT_CLUTTER_NOUNS or first in SHORT_CLUTTER_FIRST_WORDS):
            return f"{last if last in SHORT_CLUTTER_NOUNS else first}"
    return None


# --------------------------------------------------------------------------- reading the feed

def meals_for(feed_loc, day_key):
    """Today's meals for one location, tolerating small changes in the feed's shape."""
    if not isinstance(feed_loc, dict):
        return []
    meals = feed_loc.get("meals")
    if isinstance(meals, dict):
        found = meals.get(day_key) or []
    elif isinstance(meals, list):
        found = [m for m in meals if isinstance(m, dict) and str(m.get("date", "")).startswith(day_key)]
    else:
        found = []
    return [m for m in found if isinstance(m, dict)] if isinstance(found, list) else []


def stations_of(meal):
    menu = meal.get("menu")
    stations = menu.get("stations") if isinstance(menu, dict) else meal.get("stations")
    return [s for s in stations if isinstance(s, dict)] if isinstance(stations, list) else []


def meal_name_of(meal):
    return str(meal.get("meal") or meal.get("name") or "Meal").strip()


def is_skipped_meal(meal_name, loc_cfg):
    return any(meal_name.lower().startswith(s.lower()) for s in loc_cfg.get("skip_meals", []))


def meal_rank(meal):
    name = meal_name_of(meal).lower()
    for i, m in enumerate(MEAL_ORDER):
        if name.startswith(m):
            return i
    return len(MEAL_ORDER)


def hall_status(feed_loc, loc_cfg, day_key):
    """'missing' (not in the feed), 'closed' (no relevant meals) or 'open'."""
    if feed_loc is None:
        return "missing"
    meals = [m for m in meals_for(feed_loc, day_key) if not is_skipped_meal(meal_name_of(m), loc_cfg)]
    return "open" if meals else "closed"


def feed_horizon(feed):
    """Last date the feed has any menu for (any location), or None."""
    last = None
    for loc in feed:
        meals = loc.get("meals") if isinstance(loc, dict) else None
        for key in (meals.keys() if isinstance(meals, dict) else []):
            try:
                d = date.fromisoformat(str(key)[:10])
            except ValueError:
                continue
            last = d if last is None or d > last else last
    return last


# --------------------------------------------------------------------------- filtering

def station_wanted(station_name, loc_cfg):
    hit = any(station_matches(station_name, s) for s in loc_cfg.get("stations", []))
    return hit if loc_cfg.get("mode") == "include" else not hit


def is_known_other(station_name, loc_cfg):
    return any(station_matches(station_name, s) for s in loc_cfg.get("known_other_stations", []))


def short_station_name(station_name, meal):
    """'Lunch Comforts' under the Lunch heading -> 'Comforts'; 'Halal Dinner' -> 'Halal'."""
    cleaned = re.sub(rf"\b{re.escape(meal)}\b", "", station_name, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip(" -,")
    return cleaned or station_name.strip()


def skip_for_station(station_name, loc_cfg):
    for key, words in (loc_cfg.get("skip_items") or {}).items():
        if station_matches(station_name, key):
            return words
    return []


def rescued(name, recipe_names):
    """A raw-ingredient protein ('Beef Shaved') that no prepared dish here covers."""
    words = words_of(name)
    if not words or words[0] not in RESCUE_PROTEINS or any(w in RESCUE_SKIP_WORDS for w in words):
        return False
    covers = {words[0]} | PROTEIN_SYNONYMS.get(words[0], set())
    return not any(has_word(r, covers) for r in recipe_names)


def dishes(station, loc_cfg):
    """The dishes worth listing for one station, cleaned up and de-duplicated."""
    st_name = str(station.get("name") or "")
    items = [it for it in (station.get("items") or []) if isinstance(it, dict)]
    only = loc_cfg.get("only_items") or []
    skip = skip_for_station(st_name, loc_cfg)
    recipes = [str(it.get("item") or "") for it in items if it.get("itemType") != "ingredient"]
    seen, out = set(), []
    for it in items:
        raw = str(it.get("item") or "").strip()
        if not raw:
            continue
        name = clean_name(raw, st_name)
        reason = None
        if only:
            if not any(has_all_words(name, target) for target in only):
                continue  # not what we're looking for; not worth explaining
        else:
            if HIDE_INGREDIENTS and it.get("itemType") == "ingredient":
                if rescued(name, recipes):
                    name = tidy_inventory_name(name)
                else:
                    reason = "raw ingredient"
            if reason is None and REMOVE_CLUTTER:
                reason = clutter_reason(name)
            if reason is None and skip and has_word(name, skip) and not has_protein(name):
                reason = "bowl base/topping"
        if reason:
            EXPLAIN.append((loc_cfg["label"], st_name, raw, reason))
            continue
        if name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


# --------------------------------------------------------------------------- message building

def esc(text):
    return html.escape(str(text), quote=False)


def build_location_block(feed_loc, loc_cfg, day_key):
    """Return the text block for one dining hall."""
    header = f"<b>{esc(loc_cfg['label'].upper())}</b>"
    status = hall_status(feed_loc, loc_cfg, day_key)
    if status == "missing":
        return f"{header}\n<i>Not in Brown's menu feed today.</i>"
    if status == "closed":
        return f"{header}\n<i>Closed today.</i>"

    meals = sorted(meals_for(feed_loc, day_key), key=meal_rank)
    lines, new_stations = [header], []
    for meal in meals:
        meal_name = meal_name_of(meal)
        if is_skipped_meal(meal_name, loc_cfg):
            continue
        station_lines, shown_this_meal = [], set()
        for st in stations_of(meal):
            st_name = str(st.get("name") or "").strip()
            if not station_wanted(st_name, loc_cfg):
                if (loc_cfg.get("mode") == "include" and loc_cfg.get("known_other_stations") is not None
                        and st_name and not is_known_other(st_name, loc_cfg)
                        and st_name not in new_stations):
                    new_stations.append(st_name)
                continue
            items = [d for d in dishes(st, loc_cfg) if d.lower() not in shown_this_meal]
            if not items:
                continue
            shown_this_meal.update(d.lower() for d in items)
            label = esc(short_station_name(st_name or "Station", meal_name))
            # A dish with a comma in its name ("Creole Beans, Corn & Rice") would read
            # as two dishes, so such lines use semicolons between dishes.
            sep = "; " if any("," in d for d in items) else ", "
            station_lines.append(f"• <i>{label}:</i> " + esc(sep.join(items)))
        if station_lines:
            if len(lines) > 1:
                lines.append("")  # blank line between Lunch and Dinner
            if meal_name.lower() != "all day":
                lines.append(f"<b><u>{esc(meal_name)}</u></b>")
            lines.extend(station_lines)

    if len(lines) == 1:
        if loc_cfg.get("only_items"):
            lines.append(f"<i>No {esc(' or '.join(loc_cfg['only_items']))} today.</i>")
        else:
            lines.append("<i>Nothing from your stations today.</i>")
    if new_stations:
        lines.append(f"<i>ℹ️ New station today: {esc(', '.join(new_stations))}</i>")
    return "\n".join(lines)


def day_label(d):
    return f"{d.strftime('%a %b')} {d.day}"


def open_halls(by_name, d):
    return [c["label"] for c in LOCATIONS if hall_status(by_name.get(c["api_name"]), c, d.isoformat()) == "open"]


def build_messages(feed, day):
    """All Telegram messages for the day ([] means: nothing worth sending)."""
    by_name = {str(loc.get("name")): loc for loc in feed if isinstance(loc, dict)}
    title = f"🍽 <b>Brown dining · {day_label(day)}</b>"
    footer = f'<a href="{MENU_PAGE}">Full menus</a>'
    horizon = feed_horizon(feed)
    tomorrow = day + timedelta(days=1)

    def next_open(after):
        d = after
        while horizon and d <= horizon:
            if open_halls(by_name, d):
                return d
            d += timedelta(days=1)
        return None

    if not open_halls(by_name, day):
        # Breaks and holidays: stay quiet, except the day before halls reopen and
        # a short weekly (Monday) check-in so you know the bot is still alive.
        reopen = next_open(tomorrow)
        if reopen == tomorrow:
            note = f"All your dining halls are closed today. They reopen tomorrow ({', '.join(open_halls(by_name, tomorrow))})."
        elif day.weekday() == 0:
            note = ("All your dining halls are closed today. "
                    + (f"Next open: {day_label(reopen)} ({', '.join(open_halls(by_name, reopen))})."
                       if reopen else "None of them has a menu for the coming week yet."))
        else:
            return []
        return [f"{title}\n\n<i>{esc(note)}</i>\n\n{footer}"]

    blocks = [build_location_block(by_name.get(c["api_name"]), c, day.isoformat()) for c in LOCATIONS]
    if horizon and tomorrow <= horizon and not open_halls(by_name, tomorrow):
        back = next_open(tomorrow)
        footer = (f"<i>Heads-up: all your halls are closed tomorrow"
                  + (f" (back {day_label(back)})" if back else "") + ".</i>\n\n" + footer)
    return split_into_messages(title, blocks, footer)


def wrap_long_line(line, limit):
    """Split a station line that alone is longer than a Telegram message."""
    if len(line) <= limit:
        return [line]
    prefix, sep, rest = line.partition("</i> ")
    if not sep:
        prefix, rest = "", line
    else:
        prefix += sep
    out, current = [], prefix
    sep_char = "; " if "; " in rest else ", "
    for part in rest.split(sep_char):
        piece = part if current in ("", prefix) else sep_char + part
        if len(current) + len(piece) > limit and current not in ("", prefix):
            out.append(current)
            current, piece = "   ", part
        while len(current) + len(piece) > limit:  # one absurdly long dish name
            room = limit - len(current)
            cut = piece.rfind(" ", 0, room)
            if cut <= 0:
                cut = room
            out.append(current + piece[:cut])
            current, piece = "   ", piece[cut:].lstrip()
        current += piece
    out.append(current)
    return out


def split_into_messages(title, blocks, footer):
    """Pack blocks into as few messages as possible, each under Telegram's limit.

    Halls are separated by DIVIDER. If a day is too long for one message, it is
    split between halls where possible, and a split never leaves a stray divider.
    """
    pieces = []  # (text, what goes before it when it shares a message with the previous piece)
    for i, block in enumerate(blocks):
        between_halls = "\n\n" if i == 0 else f"\n\n{DIVIDER}\n\n"
        if len(block) <= TELEGRAM_LIMIT:
            pieces.append((block, between_halls))
            continue
        chunk, first = "", True  # a single huge block: split it by lines
        for raw_line in block.split("\n"):
            for line in wrap_long_line(raw_line, TELEGRAM_LIMIT):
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

class TelegramError(Exception):
    def __init__(self, code, description, retry_after=None):
        super().__init__(f"Telegram refused the message ({code}): {description}")
        self.code, self.description, self.retry_after = code, description, retry_after


def _telegram_post(payload):
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            result = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            body = json.loads(e.read().decode("utf-8", "replace"))
        except ValueError:
            body = {}
        raise TelegramError(e.code, body.get("description", "no details"),
                            (body.get("parameters") or {}).get("retry_after")) from None
    if not result.get("ok"):
        raise TelegramError(0, str(result))
    return result


def html_to_plain(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text))


def send_telegram(text, attempts=3):
    """Send one message. Retries network hiccups and rate limits, and falls back to
    plain text if Telegram can't read the formatting."""
    payload = {
        "chat_id": os.environ["TELEGRAM_CHAT_ID"],
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    last = None
    for attempt in range(1, attempts + 1):
        try:
            return _telegram_post(payload)
        except TelegramError as e:
            last = e
            if e.code == 400 and "parse" in e.description.lower() and "parse_mode" in payload:
                payload = {k: v for k, v in payload.items() if k != "parse_mode"}
                payload["text"] = html_to_plain(text)
                continue
            if e.code == 429:
                time.sleep(min(int(e.retry_after or 5), 60))
                continue
            if 400 <= e.code < 500:
                raise  # wrong token, blocked bot, bad chat id: retrying won't help
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            last = e
        if attempt < attempts:
            time.sleep(5 * attempt)
    raise RuntimeError(f"Could not send to Telegram: {last}")


def notify_failure(error):
    """Best effort: tell you on Telegram that today's menu didn't come through."""
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        return
    try:
        send_telegram(
            "⚠️ <b>Menu bot couldn't send today's menu.</b>\n"
            f"<code>{esc(str(error))[:500]}</code>\n"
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
    parser.add_argument("--explain", action="store_true", help="with --dry-run: list what was filtered out and why")
    args = parser.parse_args()

    day = date.fromisoformat(args.date) if args.date else datetime.now(TIMEZONE).date()

    try:
        if args.file:
            with open(args.file, encoding="utf-8") as f:
                feed = json.load(f)
        else:
            feed = fetch_menus()
        check_feed(feed)
        messages = build_messages(feed, day)
    except Exception as e:  # noqa: BLE001 - any surprise should still reach you
        traceback.print_exc()
        if not args.dry_run:
            notify_failure(e)
        return 1

    if args.dry_run:
        if not messages:
            print("(nothing to send today: all halls closed)")
        for i, msg in enumerate(messages, 1):
            print(f"----- message {i}/{len(messages)} ({len(msg)} chars) -----")
            print(msg)
        if args.explain:
            print("\n----- filtered out -----")
            for hall, station, dish, reason in EXPLAIN:
                print(f"{hall} | {station} | {dish}  <- {reason}")
        return 0

    if not messages:
        print(f"All halls closed on {day.isoformat()}; nothing sent.")
        return 0
    try:
        for msg in messages:
            send_telegram(msg)
            time.sleep(1)
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        notify_failure(e)
        return 1
    print(f"Sent {len(messages)} message(s) for {day.isoformat()}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
