import copy
import unittest

import aggregator as a
import dashboard as d
import lab_page as lp
from test_aggregator import FakePmx
from test_dashboard import REJECTED, psf2
from test_printer_page import GOLD, INK, PAPER, fonts, px


def served():
    """The Lab page's object the aggregator serves from the reconstructed replies, on its second poll (with rates)."""
    get, cache = FakePmx(), {}
    a.lab_page(get, cache, 1000.0)
    get.count(None, 20000)
    return a.lab_page(get, cache, 1010.0)


def names(lab):
    return [name for name, _ in lab.screens]


class ParseTest(unittest.TestCase):
    def test_without_data_the_page_is_one_screen_saying_why(self):
        for state in ("no token", "denied", "offline"):
            self.assertEqual(lp.parse({"state": state}).screens, (("state", None),))
        self.assertEqual(lp.parse({"state": "odd"}).state, "offline")

    def test_the_screens_follow_the_design(self):
        lab = lp.parse(served())
        self.assertEqual(names(lab), ["overview", "network", "guests", "storage", "sensors", "alerts"])
        self.assertEqual((lab.page["_screens"], lab.page["_host"]), (6, "pve 9.0.6"))

    def test_more_guests_and_bridges_take_more_screens(self):
        page = served()
        page["guests"] = [dict(page["guests"][0], id=k) for k in range(33)]
        page["net"].append(dict(page["net"][0], name="vmbr1"))
        page["net"].append(dict(page["net"][0], name="vmbr2", guests=[]))  # no guests: no screen
        lab = lp.parse(page)
        self.assertEqual(lab.screens[1:5], (("network", 0), ("network", 1), ("guests", 0), ("guests", 32)))

    def test_odd_values_are_cleaned_and_broken_shapes_rejected(self):
        p = lp.parse({"state": "ok", "cpu": "hot", "disks": [{"name": "sda", "temp": None, "wear": "x"}]}).page
        self.assertEqual((p["cpu"], p["guests"], p["load"]), (0, [], []))
        self.assertEqual(p["disks"], [{"name": "sda", "model": "", "health": "", "smart": "", "hours": 0}])
        self.assertEqual((p["health"], p["summary"]), ("NO DATA", "No recent health data from ProxMenux"))
        for bad in ([], "x", {"state": "ok", "guests": [1]}, {"state": "ok", "net": [{"guests": ["x"]}]}):
            with self.assertRaises(REJECTED, msg=bad):
                d.normalise({"pages": [{"title": "Lab", "proxmox": bad}]})

    def test_values_the_screens_cannot_draw_are_cleaned_so_every_screen_draws(self):
        screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        page = lp.LabPage(screen, *fonts())
        for change in (
            lambda p: p["net"][0]["guests"][0].update(type="lxc"),
            lambda p: p["net"][0]["guests"][0].pop("type"),
            lambda p: p["net"][0]["guests"][0].update(id=1e308),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 1e308, "high": 80, "crit": 100}),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 50, "high": 1e308}),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 50, "crit": 1e-310}),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 50, "crit": -1e-310}),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 1e12, "crit": 1e-300}),
            lambda p: p["temps"].insert(1, {"name": "CPU Core 0", "now": 50, "high": 1e12, "crit": 1e-300}),
        ):
            raw = served()
            change(raw)
            lab = lp.parse(raw)
            for top in range(len(lab.screens)):
                page.reset()
                page.top = top
                page.draw(lab, 0.5)  # raises before the fix
        guest = lp.parse(raw).page["net"][0]["guests"][0]
        self.assertEqual((guest["type"], type(guest["id"])), ("ct", int))
        self.assertEqual(
            lp.parse({"state": "ok", "guests": [{"type": "lxc", "id": 100.0}]}).page["guests"][0]["id"], 100
        )


def canvas():
    screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
    big, small, tiny = fonts()
    glyph = [0b1000, 0b0000, 0b0000, 0b0001]  # A: two pixels of a 4x4 cell
    small = d.Font(psf2([[15] * 4, glyph], 4, 4, {0: "?", 1: "A"}))
    return lp.Canvas(screen, {"B": lp.Glyphs(big), "T": lp.Glyphs(small), "L": lp.Glyphs(tiny)}, lp.load_sprites())


class CanvasTest(unittest.TestCase):
    def test_halftone_follows_the_ordered_dither_in_screen_coordinates(self):
        c = canvas()
        c.tone(3, 5, 9, 6, 8)
        for y in range(5, 11):
            for x in range(3, 12):
                want = INK if lp.BAYER[y & 3][x & 3] < 8 else PAPER
                self.assertEqual(px(c.s, x, y), want, (x, y))
        self.assertEqual(px(c.s, 12, 5), PAPER)  # nothing outside

    def test_text_fills_its_cells_on_its_background_and_leaves_what_the_font_lacks_blank(self):
        c = canvas()
        c.text(0, 0, "AZA", "T", lp.INK, bg=lp.GOLD)
        self.assertEqual((px(c.s, 0, 0), px(c.s, 1, 0), px(c.s, 3, 3)), (INK, GOLD, INK))
        self.assertEqual(px(c.s, 4, 0), GOLD)  # Z is not in the font: a blank cell
        c.text(0, 10, "A", "T", lp.INK)
        self.assertEqual((px(c.s, 0, 10), px(c.s, 1, 10)), (INK, PAPER))  # on paper unless said
        self.assertEqual(c.text(100, 0, "AA", "T", lp.INK, "r"), (92, 8))

    def test_a_sprite_clears_its_mask_then_draws_and_a_bar_fills_at_least_a_pixel(self):
        c = canvas()
        c.rect(0, 0, 60, 60, lp.GOLD)
        sprite = c.sprite("node-host", 0, 0)
        colours = {px(c.s, x, y) for x in range(sprite.w) for y in range(sprite.h)}
        self.assertEqual(colours, {INK, PAPER, GOLD})  # its ink, its masked paper, and the gold outside the mask
        self.assertEqual(c.bar(0, 100, 100, 4, 0.001), 1)
        self.assertEqual(lp.clip("abcdef", 4), "abc…")


class PageTest(unittest.TestCase):
    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.page = lp.LabPage(self.screen, *fonts())
        self.served = served()

    def test_a_screen_paints_once_then_only_the_lines_its_new_data_changes(self):
        lab = lp.parse(self.served)
        self.assertEqual(self.page.draw(lab, 0), [(0, d.H)])
        self.assertEqual(self.page.draw(lab, 1), [])
        self.assertIsNone(self.page.wake)  # the overview does not move
        changed = copy.deepcopy(self.served)
        changed["storages"][0]["pct"] = 99.0
        ((y0, _),) = self.page.draw(lp.parse(changed), 2)
        self.assertGreater(y0, 250)  # the storage bars at the bottom, not the whole screen

    def test_the_network_pulses_move_inside_their_band_and_under_the_nodes(self):
        lab = lp.parse(self.served)
        self.page.top = 1
        self.page.draw(lab, 0.0)
        self.assertEqual(self.page.wake, lp.TICK)
        node = [px(self.screen, x, y) for x in range(72, 112) for y in range(79, 119)]  # the host node
        moved = []
        for k in range(1, 30):
            moved += self.page.draw(lab, k / 10)
        self.assertTrue(moved)
        self.assertTrue(all(lp.BAND[0] <= y0 and y1 <= lp.BAND[1] + 1 for y0, y1 in moved))
        self.assertEqual([px(self.screen, x, y) for x in range(72, 112) for y in range(79, 119)], node)
        self.page.scroll(lab, 1)
        self.page.draw(lab, 3.0)
        self.assertIsNone(self.page.wake)

    def test_scrolling_stays_within_the_first_and_the_last_screen(self):
        lab = lp.parse(self.served)
        for step, top in ((-1, 0), (1, 1), (9, 5), (1, 5), (-2, 3)):
            self.page.scroll(lab, step)
            self.assertEqual(self.page.top, top)

    def test_every_state_draws(self):
        for state in ("no token", "denied", "offline"):
            self.page.reset()
            self.assertEqual(self.page.draw(lp.parse({"state": state}), 0), [(0, d.H)])
            self.assertIsNone(self.page.wake)

    def test_the_dashboard_scrolls_the_lab_page_and_wakes_for_its_pulses(self):
        big, small, tiny = fonts()
        view = lp.LabPage(self.screen, big, small, tiny)
        dash = d.Dashboard(self.screen, big, lab=view)
        dash.set_data(d.normalise({"pages": [{"title": "Lab", "proxmox": self.served}]}), 0)
        self.assertEqual(dash.draw(0), [(0, d.H)])
        self.assertIsNone(dash.next_frame())
        dash.press((200, 250), (200, 100), 1)  # up: the network screen
        dash.draw(1)
        self.assertEqual(view.top, 1)
        self.assertAlmostEqual(dash.next_frame(), 1 + lp.TICK)


if __name__ == "__main__":
    unittest.main()
