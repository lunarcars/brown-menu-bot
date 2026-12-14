"""Edge-case tests for menu_bot.py.  Run:  python3 -m unittest -v test_menu_bot"""

import io
import json
import os
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stdout, redirect_stderr
from datetime import date, timedelta
from unittest import mock

import menu_bot as mb

DAY = date(2026, 12, 14)  # a Monday


def item(name, kind="recipe"):
    return {"item": name, "itemType": kind, "icons": []}


def station(name, *items):
    return {"name": name, "items": [i if isinstance(i, dict) else item(i) for i in items]}


def meal(name, *stations):
    return {"name": name, "meal": name, "menu": {"stations": list(stations)}}


def location(name, days):
    """days: {date: [meal, ...]}"""
    return {"name": name, "locationId": 1, "meals": {d.isoformat(): m for d, m in days.items()}}


def basic_feed(day=DAY, extra=None, horizon_days=6):
    """A feed where every configured hall is open on `day` with typical stations."""
    feed = [
        location("Sharpe Refectory", {day: [
            meal("Breakfast", station("Breakfast Comforts", "Scrambled Eggs")),
            meal("Lunch", station("Lunch Comforts", "Jerk Chicken", "Jasmine Rice", "Chili Garlic Sauce"),
                 station("Salad Bar", "Romaine")),
        ]}),
        location("Verney-Woolley", {day: [meal("Lunch", station("Lunch Comforts", "Teriyaki Tofu"))]}),
        location("Andrews Commons", {day: [meal("Dinner", station("Wok 4p-8:30p", "General Tso Chicken"),
                                                station("Deli 11a-3p", "Turkey Club"))]}),
        location("Ivy Room", {day: [meal("Lunch", station("Grain Bowl", "Quinoa", "Grilled Salmon Filet"))]}),
        location("Josiah's", {day: [meal("All Day", station("Grill 6pm-2am", "Beef Burger", "Turkey Burger"))]}),
        # another location that keeps the feed's date range realistic (7 days)
        location("Blue Room", {day + timedelta(days=i): [meal("Lunch", station("Soup", "Tomato Soup"))]
                               for i in range(horizon_days + 1)}),
    ]
    for loc in extra or []:
        feed = [f for f in feed if f["name"] != loc["name"]] + [loc]
    return feed


def text_of(feed, day=DAY):
    return "\n".join(mb.build_messages(feed, day))


class ClutterRules(unittest.TestCase):
    CLUTTER = [
        "Yum Yum Sauce", "Chicken Tinga Sauce", "Sauce Marinara Chunky", "Ranch Dressing House Made",
        "Blue Cheese Dressing House", "Lemon Vinaigrette", "Onion Gravy", "Spicy Mayo", "Garlic Oil",
        "Harissa Marinade", "Hot Burger Toppings", "Bacon Topping", "Kosher Fish Taco Bar Accompaniments",
        "Guacamole", "Pico de Gallo", "Salsa Roja", "Black Bean Salsa", "Hot Chili Crisp",
        "Toasted Sesame Seeds", "Pickled Radish - Retail", "Pickled Red Onions", "Marinated Olives",
        "Mediterranean Pickles", "Chopped Cilantro", "Grilled Scallions", "Pita Chips", "Kimchi",
        "Hummus", "Hummus With Harissa", "Babaganoush", "Matbucha (Moroccan Salsa)", "Onion Dip",
        "Sliced American", "Sliced Bacon", "Seasoned Fajita Mix", "Steamed White Rice", "Jasmine Rice",
        "Brown Rice", "Seasoned Rice", "Quinoa", "Penne Pasta", "Pasta Penne", "Rice Noodles", "Pita Bread",
        "Sherry Caramelized Onions", "Marinated Cucumbers",
    ]
    REAL_FOOD = [
        "Bolognese Sauce", "Chicken with Smoked Alabama White BBQ Sauce", "Cauliflower In Dill Mustard Sauce",
        "Stuffed Shells with Chunky Marinara Sauce", "Ravioli with Pink Vodka Sauce",
        "Popcorn Spice Chicken with Lime Aioli", "Grilled Flank Steak with Chimichurri",
        "Fish Of The Day With Basil Pesto", "Green Beans Roasted Tomato and Black Olives", "Fish and Chips",
        "Chicken Strips", "Pesto Pasta", "Herb Roasted Potatoes", "Chili Crisp Chicken", "Apple Crisp",
        "Sour Cream Coffee Cake", "Smoked Salmon and Cream Cheese Spread", "Egg Noodles w/ Olive Oil",
        "Croissants Large Butter", "Coconut Basmati Rice", "Egg Fried Rice", "Rice Pilaf", "Lemon Rice",
        "Spanish Rice", "Garlic Bread Knots", "Chicken Pho Broth", "Tofu", "Shrimp", "Fried Onions Rings",
        "Sauteed Peppers and Onions", "Cucumber Salad", "Kimchi Fried Rice", "Turkey Breast with Gravy",
        "Salsa Verde Chicken", "Sliced Turkey Breast", "Pickled Herring", "Waffle Fries", "Tater Tots",
    ]

    def test_clutter_is_dropped(self):
        for name in self.CLUTTER:
            with self.subTest(name=name):
                self.assertIsNotNone(mb.clutter_reason(mb.clean_name(name)), name)

    def test_real_food_is_kept(self):
        for name in self.REAL_FOOD:
            with self.subTest(name=name):
                self.assertIsNone(mb.clutter_reason(mb.clean_name(name)), name)

    def test_name_cleanup(self):
        cases = {
            ("*Roasted Zucchini", ""): "Roasted Zucchini",
            ("VW - Cheese Pizza", ""): "Cheese Pizza",
            ("IVY Bolognese Sauce", ""): "Bolognese Sauce",
            ("Herb Roasted Pork Loin  AAK", ""): "Herb Roasted Pork Loin",
            ("Herb Roasted Potatoes - AAK", ""): "Herb Roasted Potatoes",
            ("Kosher Caesar Salad-Dairy Kitchen", "Kosher - Dairy"): "Caesar Salad",
            ("Kosher Angry Wings", "Kosher - Meat"): "Angry Wings",
            ("Halal Taco Beef", "Halal Dinner"): "Taco Beef",
            ("Kosher Angry Wings", "Grill"): "Kosher Angry Wings",  # only under a Kosher station
            ("Tenders Chicken - Brd/Fried", ""): "Chicken Tenders",
            ("   ", ""): "",
        }
        for (raw, st), expected in cases.items():
            with self.subTest(raw=raw):
                self.assertEqual(mb.clean_name(raw, st), expected)


class Stations(unittest.TestCase):
    def test_ivy_burrito_bowl_station_is_included_without_bases(self):
        ivy = location("Ivy Room", {DAY: [meal("Lunch", station(
            "Burrito Bowl", "Cilantro Lime Rice", "Black Beans", "Pinto Beans", "Chicken Tinga",
            "Barbacoa Beef", "Sofritas", "Fajita Vegetables", "Pico de Gallo", "Corn Salsa",
            "Guacamole", item("Sour Cream", "ingredient"), "Queso", "Tortilla Chips",
            item("Shredded Lettuce", "ingredient")))]})
        out = text_of(basic_feed(extra=[ivy]))
        self.assertIn("Burrito Bowl:</i> Chicken Tinga, Barbacoa Beef, Sofritas", out)
        for clutter in ["Rice", "Beans", "Fajita", "Pico", "Salsa", "Guacamole", "Queso", "Chips"]:
            ivy_block = out.split("IVY ROOM")[1].split(mb.DIVIDER)[0]
            self.assertNotIn(clutter, ivy_block)
        self.assertNotIn("New station", out)

    def test_burrito_items_inside_grain_bowl_station(self):
        ivy = location("Ivy Room", {DAY: [meal("Lunch", station(
            "Grain Bowl", "Cilantro Lime Rice", "Chicken Fajita", "Black Beans", "Corn Salsa"))]})
        self.assertIn("Grain Bowl:</i> Chicken Fajita", text_of(basic_feed(extra=[ivy])))

    def test_renamed_or_new_station_gets_flagged_not_lost(self):
        ratty = location("Sharpe Refectory", {DAY: [meal("Lunch",
            station("Chef's Comforts", "Jerk Chicken"),          # renamed: still matched
            station("Holiday Carving Station", "Roast Beef"),   # new: flagged
            station("Salad Bar", "Romaine"),                    # known, left out: quiet
            station("Soups", "Tomato Soup"))]})
        out = text_of(basic_feed(extra=[ratty]))
        self.assertIn("Jerk Chicken", out)
        self.assertIn("New station today: Holiday Carving Station", out)
        self.assertNotIn("Salad Bar", out)

    def test_ivy_unknown_station_flagged(self):
        ivy = location("Ivy Room", {DAY: [meal("Lunch", station("Grain Bowl", "Tofu"),
                                                  station("Lunch Comforts", "Mac and Cheese"),
                                                  station("Grab and Go", "Sushi"))]})
        out = text_of(basic_feed(extra=[ivy]))
        self.assertIn("New station today: Lunch Comforts", out)
        self.assertNotIn("Grab and Go", out)

    def test_andrews_exclusions_with_hours_and_plurals(self):
        andrews = location("Andrews Commons", {DAY: [meal("Lunch",
            station("Deli 11a-3p", "Turkey Club"), station("Sandwich Bar 11a-8p", "BLT"),
            station("Condiments", "Ketchup"), station("Hot Sandwich 3:30p-8p", "Panini"),
            station("Breakfast Sandwiches 11a-3p", "Egg Sandwich"), station("Taco Bar 3:30p-9p", "Fish Tacos"))]})
        block = text_of(basic_feed(extra=[andrews])).split("ANDREWS")[1].split(mb.DIVIDER)[0]
        self.assertIn("Fish Tacos", block)
        for gone in ["Turkey Club", "BLT", "Ketchup", "Panini", "Egg Sandwich"]:
            self.assertNotIn(gone, block)


class JosBurger(unittest.TestCase):
    def jos(self, *stations):
        return location("Josiah's", {DAY: [meal("All Day", *stations)]})

    def block(self, jos):
        return text_of(basic_feed(extra=[jos])).split("JO'S")[1].split(mb.DIVIDER)[0]

    def test_name_variants(self):
        for name in ["Beef Burger", "Grilled Beef Burger", "Beef Burgers", "Burger, Beef"]:
            with self.subTest(name=name):
                self.assertIn(name, self.block(self.jos(station("Grill 6pm-2am", name))))

    def test_not_fooled_by_other_burgers(self):
        jos = self.jos(station("Grill 6pm-2am", "Impossible Burger", "Turkey Burger",
                               item("Hamburger Bun Gluten Free", "ingredient")))
        self.assertIn("No Beef Burger today", self.block(jos))

    def test_found_even_if_grill_renamed_and_no_all_day_header(self):
        block = self.block(self.jos(station("Burger Station", "Beef Burger")))
        self.assertIn("Burger Station:</i> Beef Burger", block)
        self.assertNotIn("All Day", block)


class ClosedHallsAndBreaks(unittest.TestCase):
    def test_one_hall_closed_or_missing(self):
        feed = [f for f in basic_feed() if f["name"] not in ("Ivy Room",)]
        feed.append(location("Josiah's", {}))
        out = text_of(feed)
        self.assertIn("IVY ROOM</b>\n<i>Not in Brown's menu feed today.</i>", out)
        self.assertIn("JO'S</b>\n<i>Closed today.</i>", out)

    def test_only_breakfast_counts_as_closed(self):
        ratty = location("Sharpe Refectory", {DAY: [meal("Breakfast", station("Omelet Bar", "Omelet"))]})
        self.assertIn("RATTY</b>\n<i>Closed today.</i>", text_of(basic_feed(extra=[ratty])))

    def break_feed(self, open_on):
        """Every configured hall closed except on the dates in open_on."""
        halls = ["Sharpe Refectory", "Verney-Woolley", "Andrews Commons", "Ivy Room", "Josiah's"]
        feed = [location(h, {d: [meal("Lunch", station("Lunch Comforts", "Jerk Chicken"),
                                       station("Grain Bowl", "Tofu"), station("Grill", "Beef Burger"))]
                             for d in open_on}) for h in halls]
        feed.append(location("Blue Room", {DAY + timedelta(days=i): [] for i in range(7)}))
        return feed

    def test_break_day_is_quiet(self):
        tuesday = DAY + timedelta(days=1)
        self.assertEqual(mb.build_messages(self.break_feed(open_on=[]), tuesday), [])

    def test_monday_check_in_during_break(self):
        msgs = mb.build_messages(self.break_feed(open_on=[]), DAY)
        self.assertEqual(len(msgs), 1)
        self.assertIn("None of them has a menu for the coming week yet", msgs[0])

    def test_day_before_reopening(self):
        tuesday = DAY + timedelta(days=1)
        msgs = mb.build_messages(self.break_feed(open_on=[tuesday + timedelta(days=1)]), tuesday)
        self.assertIn("They reopen tomorrow (Ratty, V-Dub, Andrews, Ivy Room, Jo's)", msgs[0])

    def test_heads_up_before_closure(self):
        msgs = mb.build_messages(self.break_feed(open_on=[DAY]), DAY)
        self.assertIn("Heads-up: all your halls are closed tomorrow", msgs[-1])

    def test_no_heads_up_when_feed_ends_today(self):
        feed = basic_feed(horizon_days=0)
        self.assertNotIn("Heads-up", text_of(feed))


class OddFeedData(unittest.TestCase):
    def test_empty_or_wrong_feed_is_an_error(self):
        for bad in ([], {}, [{}], "html error page", None):
            with self.subTest(bad=bad):
                with self.assertRaises(RuntimeError):
                    mb.check_feed(bad)

    def test_missing_and_odd_fields_do_not_crash(self):
        weird = location("Verney-Woolley", {DAY: [
            {"meal": "Lunch", "menu": None},
            {"meal": None, "name": None, "menu": {"stations": None}},
            {"meal": "Dinner", "menu": {"stations": [None, {"items": None}, {"name": None, "items": [None]},
                                                     {"name": "Dinner Comforts", "items": [{"item": None},
                                                      {"item": "  Jerk   Chicken  "}, {"itemType": "recipe"}]}]}},
            "not a meal",
        ]})
        listy = {"name": "Ivy Room", "meals": [{"date": DAY.isoformat(), "meal": "Lunch",
                                                "menu": {"stations": [station("Grain Bowl", "Tofu")]}}]}
        out = text_of(basic_feed(extra=[weird, listy]))
        self.assertIn("Comforts:</i> Jerk Chicken", out)
        self.assertIn("Grain Bowl:</i> Tofu", out)

    def test_html_characters_are_escaped(self):
        vdub = location("Verney-Woolley", {DAY: [meal("Lunch", station("Lunch Comforts & More",
                                                                       "Mac & Cheese <Spicy>"))]})
        out = text_of(basic_feed(extra=[vdub]))
        self.assertIn("Mac &amp; Cheese &lt;Spicy&gt;", out)
        self.assertIn("Comforts &amp; More", out)

    def test_meal_order_case_and_unknown_meals(self):
        ratty = location("Sharpe Refectory", {DAY: [
            meal("Late Night", station("Lunch Comforts", "Nachos Supreme")),
            meal("DINNER", station("Dinner Comforts", "Jerk Chicken")),
            meal("breakfast", station("Breakfast Comforts", "Pancakes")),
            meal("Brunch", station("Brunch Comforts", "Chicken and Waffles")),
        ]})
        block = text_of(basic_feed(extra=[ratty])).split("RATTY")[1].split(mb.DIVIDER)[0]
        self.assertNotIn("Pancakes", block)
        self.assertLess(block.index("Brunch"), block.index("DINNER"))
        self.assertLess(block.index("DINNER"), block.index("Late Night"))

    def test_same_dish_twice_in_one_meal_listed_once(self):
        ratty = location("Sharpe Refectory", {DAY: [meal("Lunch",
            station("Lunch Comforts", "Jerk Chicken"), station("Allergen Aware", "Jerk Chicken", "Steamed Broccoli"))]})
        block = text_of(basic_feed(extra=[ratty])).split("RATTY")[1].split(mb.DIVIDER)[0]
        self.assertEqual(block.count("Jerk Chicken"), 1)
        self.assertIn("Allergen Aware:</i> Steamed Broccoli", block)

    def test_station_with_only_clutter_is_left_out(self):
        ratty = location("Sharpe Refectory", {DAY: [meal("Lunch",
            station("Lunch Comforts", "Jerk Chicken"), station("Halal Lunch", "Guacamole", "Jasmine Rice"))]})
        self.assertNotIn("Halal", text_of(basic_feed(extra=[ratty])))

    def test_comma_in_dish_name_switches_to_semicolons(self):
        vdub = location("Verney-Woolley", {DAY: [meal("Lunch", station("Lunch Comforts",
            "Creole Beans, Corn & Rice", "Jerk Chicken"))]})
        self.assertIn("Creole Beans, Corn &amp; Rice; Jerk Chicken", text_of(basic_feed(extra=[vdub])))

    def test_raw_protein_rescued_only_when_not_covered(self):
        pho = station("Wok 4p-8:30p", "Rice Noodles", "Chicken Pho Broth", "Tofu", item("Beef Shaved", "ingredient"),
                      item("Chicken Breast Boneless Skinless", "ingredient"), item("Scallion", "ingredient"))
        andrews = location("Andrews Commons", {DAY: [meal("Dinner", pho)]})
        block = text_of(basic_feed(extra=[andrews])).split("ANDREWS")[1].split(mb.DIVIDER)[0]
        self.assertIn("Shaved Beef", block)
        self.assertNotIn("Boneless", block)
        self.assertNotIn("Scallion", block)
        covered = station("Wok", "Beef Bulgogi", item("Beef Shaved", "ingredient"))
        andrews = location("Andrews Commons", {DAY: [meal("Dinner", covered)]})
        self.assertNotIn("Shaved Beef", text_of(basic_feed(extra=[andrews])))


class LongMessages(unittest.TestCase):
    def test_huge_day_splits_cleanly(self):
        dishes = [f"Very Special Roasted Dish Number {i} With Herbs" for i in range(400)]
        vdub = location("Verney-Woolley", {DAY: [meal("Lunch", station("Lunch Comforts", *dishes))]})
        msgs = mb.build_messages(basic_feed(extra=[vdub]), DAY)
        self.assertGreater(len(msgs), 1)
        self.assertTrue(all(len(m) <= mb.TELEGRAM_LIMIT for m in msgs))
        joined = "\n".join(msgs)
        for d in dishes:
            self.assertIn(d, joined)
        for m in msgs:  # formatting tags never cut in half
            self.assertEqual(m.count("<i>"), m.count("</i>"))
            self.assertEqual(m.count("<b>"), m.count("</b>"))
            self.assertFalse(m.strip().startswith(mb.DIVIDER) or m.strip().endswith(mb.DIVIDER))

    def test_real_week_fits_in_one_message_per_day(self):
        path = os.environ.get("MENU_WEEK_JSON")
        if not path:
            self.skipTest("set MENU_WEEK_JSON to a saved feed to run this")
        with open(path) as f:
            feed = json.load(f)
        horizon = mb.feed_horizon(feed)
        d = horizon - timedelta(days=6)
        while d <= horizon:
            self.assertEqual(len(mb.build_messages(feed, d)), 1, d)
            d += timedelta(days=1)


class Sending(unittest.TestCase):
    def setUp(self):
        self.env = mock.patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "1:x", "TELEGRAM_CHAT_ID": "42"})
        self.env.start()
        self.sleep = mock.patch.object(mb.time, "sleep")
        self.sleep.start()

    def tearDown(self):
        self.env.stop()
        self.sleep.stop()

    def test_formatting_error_falls_back_to_plain_text(self):
        calls = []

        def post(payload):
            calls.append(payload)
            if "parse_mode" in payload:
                raise mb.TelegramError(400, "Bad Request: can't parse entities")
            return {"ok": True}

        with mock.patch.object(mb, "_telegram_post", post):
            mb.send_telegram("<b>RATTY</b> Mac &amp; Cheese")
        self.assertEqual(calls[-1]["text"], "RATTY Mac & Cheese")
        self.assertNotIn("parse_mode", calls[-1])

    def test_rate_limit_waits_and_retries(self):
        replies = [mb.TelegramError(429, "Too Many Requests", retry_after=3), {"ok": True}]

        def post(payload):
            r = replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return r

        with mock.patch.object(mb, "_telegram_post", post):
            mb.send_telegram("hi")
        mb.time.sleep.assert_any_call(3)

    def test_bad_token_fails_fast(self):
        with mock.patch.object(mb, "_telegram_post", side_effect=mb.TelegramError(401, "Unauthorized")) as p:
            with self.assertRaises(mb.TelegramError):
                mb.send_telegram("hi")
        self.assertEqual(p.call_count, 1)

    def test_network_errors_retry_then_give_up(self):
        with mock.patch.object(mb, "_telegram_post", side_effect=urllib.error.URLError("down")) as p:
            with self.assertRaises(RuntimeError):
                mb.send_telegram("hi")
        self.assertEqual(p.call_count, 3)

    def run_main(self, *args):
        with mock.patch("sys.argv", ["menu_bot.py", *args]), redirect_stdout(io.StringIO()), \
                redirect_stderr(io.StringIO()):
            return mb.main()

    def test_broken_feed_sends_warning(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"error": "maintenance"}, f)
        with mock.patch.object(mb, "send_telegram") as send:
            self.assertEqual(self.run_main("--file", f.name), 1)
        self.assertIn("couldn't send today's menu", send.call_args[0][0])

    def test_unexpected_crash_while_building_sends_warning(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(basic_feed(), f)
        with mock.patch.object(mb, "build_messages", side_effect=KeyError("surprise")), \
                mock.patch.object(mb, "send_telegram") as send:
            self.assertEqual(self.run_main("--file", f.name, "--date", DAY.isoformat()), 1)
        self.assertIn("surprise", send.call_args[0][0])

    def test_all_closed_day_sends_nothing_and_succeeds(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(ClosedHallsAndBreaks().break_feed(open_on=[]), f)
        tuesday = (DAY + timedelta(days=1)).isoformat()
        with mock.patch.object(mb, "send_telegram") as send:
            self.assertEqual(self.run_main("--file", f.name, "--date", tuesday), 0)
        send.assert_not_called()


if __name__ == "__main__":
    unittest.main()
