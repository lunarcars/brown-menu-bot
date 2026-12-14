# Brown menu bot

Every morning at 8:47 AM (Providence time) a cron-job.org job presses **Run workflow** on
this repo. GitHub Actions then runs `menu_bot.py`, which pulls Brown Dining's menu feed
(the same data menus.dining.brown.edu shows), keeps the stations below, strips out clutter
and sends one Telegram message. No server and no laptop needed. (GitHub's own `schedule:`
trigger never fired for this repo, which is why an outside timer starts it.)

| Hall | Meals | Stations |
|---|---|---|
| Ratty (Sharpe Refectory) | no breakfast | only Comforts, Halal, Allergen Aware, Kosher |
| V-Dub (Verney-Woolley) | no breakfast | only Comforts, Lunch Sides, Action Station, Special |
| Andrews Commons | all | everything except Deli, Sandwich Bar, Condiments, Hot Sandwich, Breakfast Sandwiches |
| Ivy Room | all | only bowl stations (Grain Bowl, Burrito Bowl, ...) and Dinner Comforts; bowls show just the day's proteins |
| Jo's | all | only whether there's a Beef Burger (any station) |

## What gets filtered out

- **Raw ingredients** the feed lists separately (lettuce, buns, "Herb Cilantro"), except a
  protein no prepared dish covers, e.g. the pho bar's shaved beef.
- **Clutter:** sauces, dressings, gravies, mayos, oils, toppings and accompaniments; short
  salsa/dip/pickle/garnish items without a protein (guacamole, hummus, pickled radish,
  sesame seeds, chopped cilantro); plain bases (white/jasmine/brown rice, quinoa, plain
  penne, rice noodles, pita bread).
- Kept on purpose: anything with a protein in it ("Chicken with BBQ Sauce", "Fish and
  Chips"), meat sauces ("Bolognese Sauce"), flavored rice and sides, and noodle-bar broths
  (they're how you can tell it's pho night).
- Kitchen codes are tidied: `*`, `AAK`, `VW -`, `IVY`, and "Kosher"/"Halal" in front of
  dishes already under a Kosher/Halal station.

To see exactly what was removed on a given day and why:
`python3 menu_bot.py --dry-run --date 2026-12-15 --explain`

## Edge cases it handles

- **New or renamed stations:** names match as whole words anywhere ("Comforts" still
  matches "Chef's Comforts"). A station that isn't in your filters *or* the known
  left-out list gets a one-line "ℹ️ New station today" note instead of vanishing silently.
- **Ivy Room bowl rotations:** any station with "Bowl" in its name counts, and its bases and
  toppings are hidden so only that day's proteins show.
- **Closed halls:** "Closed today." per hall. A hall missing from the feed altogether says
  so. If *all* your halls are closed (breaks), the bot stays quiet, except a short Monday
  check-in and a "they reopen tomorrow" note. On the last open day you get a heads-up.
- **Feed problems** (down, empty, changed format) and any unexpected crash: you get a ⚠️
  Telegram message with the error, and GitHub emails you about the failed run.
- **Telegram hiccups:** network errors and rate limits are retried; if Telegram can't read
  the formatting, the message is resent as plain text.
- **Long days** split into several messages between halls, never mid-line or mid-tag.
- A dish name containing a comma switches that line to semicolons, so it doesn't look like
  two dishes.
- Not handled on purpose: if the run is started twice in a day (e.g. a manual test plus
  cron-job.org), you get two messages, because manual test runs must always send.

## Changing things

- **Stations / halls / filters:** edit the `LOCATIONS` block at the top of `menu_bot.py`.
- **Clutter words:** the lists right below it (`CLUTTER_NOUNS`, `SHORT_CLUTTER_NOUNS`, ...).
- **Send time:** change the schedule of the cron-job.org job.
- **Check your change:** `python3 -m unittest -v test_menu_bot` runs the edge-case tests.

## If something breaks

- A failed run sends you a ⚠️ Telegram message with the error, and GitHub emails you.
- The run log is under Actions → the failed run → send-menu.
- cron-job.org emails you if it can't reach GitHub (e.g. the access token was deleted).
