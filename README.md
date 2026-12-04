# Brown menu bot

Every morning, GitHub Actions runs `menu_bot.py`, which pulls Brown Dining's menu feed
(the same data menus.dining.brown.edu shows), keeps only the stations listed below, and
sends one Telegram message. No server and no laptop needed.

| Hall | Meals | Stations |
|---|---|---|
| Ratty (Sharpe Refectory) | no breakfast | only Lunch/Dinner Comforts, Halal, Allergen Aware, Kosher |
| V-Dub (Verney-Woolley) | no breakfast | only Lunch/Dinner Comforts, Lunch Sides, Action Station, Special |
| Andrews Commons | all | everything except Deli, Sandwich Bar, Condiment Station, Hot Sandwich, Breakfast Sandwiches |

Raw ingredients and garnishes (e.g. "Herb Cilantro", "Bread Pita") are hidden; only prepared
dishes are listed. Set `HIDE_INGREDIENTS = False` in `menu_bot.py` to show them.

## Setup

1. **Telegram bot.** In Telegram, message @BotFather, send `/newbot`, pick a name and a
   username ending in `bot`, and copy the token it gives you.
2. **Chat ID.** Open your new bot and press Start. Then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy the number after
   `"chat":{"id":`.
3. **Repo.** Create a private repo on GitHub and add `menu_bot.py`, this README, and
   `.github/workflows/daily-menu.yml`.
4. **Secrets.** Repo → Settings → Secrets and variables → Actions → New repository secret:
   `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`.
5. **Test.** Actions tab → Daily dining menu → Run workflow.

## Changing things

- **Stations / halls:** edit the `LOCATIONS` block at the top of `menu_bot.py`. Names match
  by how they start, ignoring case, so `Halal` covers "Halal Lunch" and "Halal Dinner".
- **Send time:** edit the `cron` line in `.github/workflows/daily-menu.yml`
  (`minute hour * * *`, Providence time). GitHub may start scheduled runs a bit late.
- **Preview locally:** `python3 menu_bot.py --dry-run` (add `--date 2026-12-07` for another
  day within the next week).

## If something breaks

- A failed run sends you a ⚠️ Telegram message with the error, and GitHub emails you.
- The run log is under Actions → the failed run → send-menu.
- If Brown renames a station, it silently drops out. Compare against menus.dining.brown.edu
  and update `LOCATIONS`.
