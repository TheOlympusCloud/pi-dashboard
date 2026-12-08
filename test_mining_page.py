import copy
import itertools
import unittest

import aggregator as a
import dashboard as d
import mining_page as mp
from test_aggregator import LAST_SHARE, POOL
from test_dashboard import psf2
from test_printer_page import GOLD, PAPER, fonts, px

NOW = LAST_SHARE + 60


def served(workers=None):
    """The Mining page's object the aggregator serves from the pool fixture; workers replaces its rigs."""
    page = a.mining_page(copy.deepcopy(POOL["stats"]), copy.deepcopy(POOL["wallet"]), {}, NOW, "pearl.luckypool.io")
    if workers is not None:
        page["workers"] = workers
    return page


def rig(name, idle=30, **more):
    return {
        "name": name,
        "hashrate": 9e12,
        "avg": {"24h": 9e12},
        "last_share": NOW - idle,
        "devices": ["RTX 4090"],
    } | more


def huge():
    """A 16x32 font whose every glyph is a solid block."""
    return d.Font(psf2([[(1 << 16) - 1] * 32], 16, 32, {0: "?"}))


def view(clock=lambda: NOW):
    return mp.MiningPage(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), *fonts(), huge(), clock=clock)


class ParseTest(unittest.TestCase):
    def test_without_data_the_page_is_one_screen_saying_why(self):
        for state in ("offline", "unknown wallet"):
            self.assertEqual(mp.parse({"state": state}).screens, (("state", 0),))
        self.assertEqual(mp.parse({"state": "odd"}).state, "offline")

    def test_the_screens_follow_the_design_and_the_rigs_take_a_screen_per_12(self):
        names = [n for n, _ in mp.parse(served()).screens]
        self.assertEqual(names, ["overview", "hashrate", "workers", "earnings", "pool"])
        screens = mp.parse(served([rig(f"rig{k}") for k in range(64)])).screens
        self.assertEqual(screens[2:8], tuple(("workers", k) for k in range(6)))
        self.assertEqual(len(screens), 10)

    def test_rigs_to_look_at_come_first_then_by_name_with_numbers_as_numbers(self):
        page = mp.parse(served([rig("rig10"), rig("rig2"), rig("old", 3600), rig("slow", 1500)])).page
        self.assertEqual([w["name"] for w in mp.rigs(page, NOW)], ["slow", "old", "rig2", "rig10"])
        self.assertEqual([w["status"] for w in mp.rigs(page, NOW)], ["late", "offline", "online", "online"])

    def test_odd_values_are_cleaned_so_every_screen_draws(self):
        page = view()
        odd = (None, "x", -5, 1e308, 1e-310, float("nan"), True, [], {}, 2**70)
        fields = ["price", "hashrate", "shares", "last_share", "coin", "avg", "balance", "earned", "rewards"]
        fields += ["payments", "history", "prices", "workers", "pool", "network"]
        for field, value in itertools.product(fields, odd):
            raw = served([rig("a"), rig("b", 1500, devices=None, avg={"24h": float("inf")})])
            raw[field] = value
            self._draws_every_screen(page, raw, (field, value))
        nested = {
            "balance": ("pending", "threshold"),
            "pool": ("hashrate", "last_block", "name"),
            "network": ("hashrate", "difficulty", "height"),
        }
        for (section, keys), value in itertools.product(nested.items(), odd):
            for key in keys:
                raw = served([rig("a")])
                raw[section][key] = value
                self._draws_every_screen(page, raw, (section, key, value))
        for name in ("rig1²", "①2", "rig٣", "", "\x00\u200b"):  # digits int() refuses, and odd text
            self._draws_every_screen(page, served([rig(name), rig("rig2", 1500)]), name)
        rows = [[NOW + 1e9, 1, 1], ["x", None, 3], [0, 1e308, -1], [NOW, 5], "row"]
        raw = served([rig("a", login=1e308, since=-1), {"name": None}, "not a rig"])
        raw |= {"history": rows, "prices": rows, "rewards": [{"amount": 0}] * 3, "payments": [{"time": 1e308}]}
        self._draws_every_screen(page, raw, "rows")
        tight = [[NOW - 7200, 1e30], [NOW - 60, 1e30 * (1 + 2e-16)]]  # a price range below a float's last digit
        self._draws_every_screen(page, served([rig("a")]) | {"prices": tight, "price": 1e30}, "tight prices")
        self._draws_every_screen(page, served([rig("a")]) | {"prices": [[NOW - 60, 0]]}, "a price of 0")

    def _draws_every_screen(self, page, raw, msg):
        mining = mp.parse(raw)
        for top in range(len(mining.screens)):
            page.reset()
            page.top = top
            with self.subTest(msg=msg, top=top):
                page.draw(mining, 0.0)


class ChartTest(unittest.TestCase):
    def test_slots_are_whole_periods_and_the_last_one_holds_now(self):
        now, hour = 100 * 7200 + 30, 3600
        points = [(now - 72 * hour, 1), (now - 2 * hour, 2), (now - 31, 3), (now - 29, 4), (now + 7200, 5)]
        self.assertEqual(mp.slots(points, float(now), 7200, 36), {34: [2, 3], 35: [4]})

    def test_the_price_change_is_against_the_oldest_price_of_72_h_and_none_against_0(self):
        m = mp.clean(served()) | {"price": 2.0}
        old, recent, future = [NOW - 80 * 3600, 9.0], [NOW - 3600, 1.0], [NOW + 60, 5.0]
        self.assertEqual(mp.price_window(m | {"prices": [old, recent, future]}, NOW), ([recent], 1.0))
        self.assertIsNone(mp.price_window(m | {"prices": [[NOW - 60, 0.0]]}, NOW)[1])

    def test_rewards_and_payments_are_newest_first_and_charts_in_time_order(self):
        raw = served() | {"rewards": [{"height": 1, "time": 10}, {"height": 2, "time": 20}]}
        raw |= {"payments": [{"time": 5}, {"time": 50}], "prices": [[30, 1], [10, 2]]}
        m = mp.clean(raw)
        self.assertEqual([r["height"] for r in m["rewards"]], [2, 1])
        self.assertEqual([p["time"] for p in m["payments"]], [50, 5])
        self.assertEqual(m["prices"], [[10, 2], [30, 1]])


class PageTest(unittest.TestCase):
    def test_a_screen_paints_once_then_only_the_lines_its_ages_change_every_10_s(self):
        clock = [NOW + 0.5]
        page, mining = view(lambda: clock[0]), mp.parse(served([rig("?", 1190)]))  # "?": the test fonts' one glyph
        page.top = 2  # the Workers screen
        self.assertEqual(page.draw(mining, 100.0), [(0, d.H)])
        self.assertEqual(page.wake, 100.0 + 1 / mp.TAPE_HZ)  # the tape moves first
        clock[0] += 60  # a minute later the rig is late: its name turns gold
        ((y0, y1),) = page.draw(mining, 160.0)
        self.assertGreaterEqual(y0, mp.TAPE_Y)  # not the header: only the lines that changed
        self.assertLess(y1 - y0, d.H - mp.TAPE_Y)
        self.assertEqual(px(page.s, 8 + 3, mp.row_y(0) + 5), GOLD)

    def test_the_tape_moves_a_character_at_a_time_sending_only_its_lines(self):
        page, mining = view(), mp.parse(served([rig("a")]) | {"coin": "?"})  # the tape starts "? $…"
        page.draw(mining, 0.0)
        self.assertEqual(px(page.s, 0, mp.TAPE_Y + 8), GOLD)  # the coin's name, gold, in the first cell
        self.assertEqual(page.draw(mining, 0.1), [])  # not due yet
        self.assertEqual(page.draw(mining, 1 / mp.TAPE_HZ), [(mp.TAPE_Y, mp.TAPE_Y + 16)])
        self.assertEqual(page.offset, 1)
        self.assertEqual(px(page.s, 0, mp.TAPE_Y + 8), PAPER)  # one character on: the space after it
        page.offset = len(page.cells) - 1
        page.draw(mining, 1.0)
        self.assertEqual(page.offset, 0)  # it wraps round: the text is endless

    def test_the_tape_stands_still_without_data_and_under_a_rigs_details(self):
        page = view()
        page.draw(mp.parse({"state": "offline"}), 0.0)
        self.assertEqual(page.draw(mp.parse({"state": "offline"}), 5.0), [])
        self.assertEqual(page.wake, 5.0 + 10 - NOW % 10)  # only the ages tick
        mining = mp.parse(served([rig("a")]))
        page.reset()
        page.top = 2
        page.tap(mining, 20, mp.row_y(0) + 5)
        page.draw(mining, 0.0)
        self.assertEqual(page.draw(mining, 5.0), [])
        self.assertEqual(page.offset, 0)

    def test_new_data_rebuilds_the_tape_and_keeps_its_place(self):
        page, mining = view(), mp.parse(served([rig("a")]))
        page.draw(mining, 0.0)
        page.offset = 7
        page.draw(mp.parse(served([rig("a"), rig("b")])), 0.0)
        self.assertEqual(page.offset, 7)
        self.assertEqual(page.cells, mp.tape_cells(mp.parse(served([rig("a"), rig("b")])).page, NOW))

    def test_a_tap_on_a_rig_opens_its_details_on_the_right_half_and_any_tap_closes_them(self):
        page, mining = view(), mp.parse(served([rig("first"), rig("second")]))
        page.top = 2
        page.tap(mining, 300, 10)  # the header: nothing
        self.assertIsNone(page.rig)
        page.tap(mining, 300, mp.row_y(1) + 5)  # the second row, anywhere along it
        self.assertEqual(page.rig, "second")
        page.draw(mining, 0.0)
        self.assertEqual(px(page.s, 242, 49), GOLD)  # the details' frame, over the right half
        self.assertEqual(px(page.s, 4, mp.row_y(1) - 2), GOLD)  # and the tapped row framed
        page.tap(mining, 20, mp.row_y(0) + 5)
        self.assertIsNone(page.rig)
        page.tap(mining, 20, mp.row_y(0) + 5)
        page.scroll(mining, 1)  # a swipe closes them too
        self.assertIsNone(page.rig)

    def test_details_close_when_their_rig_leaves_the_screen(self):
        page = view()
        page.top = 2
        page.tap(mp.parse(served([rig("a")])), 20, mp.row_y(0) + 5)
        page.draw(mp.parse(served([rig("b")])), 0.0)
        self.assertIsNone(page.rig)

    def test_scrolling_stays_within_the_first_and_the_last_screen(self):
        page, mining = view(), mp.parse(served())
        for step, top in ((-1, 0), (1, 1), (9, 4), (-2, 2)):
            page.scroll(mining, step)
            self.assertEqual(page.top, top)

    def test_the_dashboard_shows_the_mining_page_fifth_and_passes_it_swipes_and_taps(self):
        big, small, tiny = fonts()
        screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        page = mp.MiningPage(screen, big, small, tiny, huge(), clock=lambda: NOW)
        dash = d.Dashboard(screen, big, mining=page)
        rows = [{"title": t, "items": []} for t in ("Lab", "Agents", "Printer", "Spools")]
        dash.set_data(d.normalise({"pages": [*rows, {"title": "Mining", "mining": served([rig("a")])}]}), 0)
        dash.page = 4
        self.assertEqual(dash.draw(0), [(0, d.H)])
        self.assertEqual(dash.next_frame(), page.wake)
        dash.press((200, 250), (200, 100), 1)  # up twice: the Workers screen
        dash.press((200, 250), (200, 100), 1)
        dash.press((20, 70), (21, 71), 1)  # a tap on the rig
        self.assertEqual((page.top, page.rig), (2, "a"))


if __name__ == "__main__":
    unittest.main()
