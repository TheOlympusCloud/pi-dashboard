import unittest

import dashboard as d
import printer_page as pp
from test_dashboard import REJECTED, psf2

INK, PAPER, GOLD = (d.rgb565(*c) for c in (pp.INK, pp.PAPER, pp.GOLD))
CW, CH = pp.CAMERA[2], pp.CAMERA[3]
PRINTING = {
    "state": "printing",
    "file": "Benchy PLA_0.2mm",
    "progress": 0.25,
    "elapsed": 1800,
    "left": 5400,
    "layer": 51,
    "layers": 102,
    "temps": [
        {"name": "nozzle", "now": 210, "target": 210},
        {"name": "bed", "now": 60, "target": 60},
        {"name": "chamber", "now": 31},
    ],
    "lanes": [
        {"material": "PLA", "color": "#000000", "grams": 644, "name": "HF Matte Black", "status": "Ready"},
        {"material": "PLA", "color": "#FF0000", "grams": 254, "name": "Red", "status": "In Tool", "loaded": True},
        {"material": "PETG", "color": "#FFFFFF", "grams": 1000, "name": "White", "status": "Ready"},
        {"material": "", "status": "Empty"},
    ],
    "camera": "camera.pgm",
}


def fonts():
    """12x24, 8x16 and 6x12 fonts whose every glyph is a solid block."""
    return tuple(d.Font(psf2([[(1 << w) - 1] * h], w, h, {0: "?"})) for w, h in ((12, 24), (8, 16), (6, 12)))


def frame(rows=None):
    """A camera frame as the aggregator serves it, a PGM of 0 (paper) and 1 (ink): rows of CW-bit ints, leftmost
    pixel in the top bit, all paper by default."""
    rows = rows or [0] * CH
    return b"P5\n%d %d\n1\n" % (CW, CH) + b"".join(bytes(r >> (CW - 1 - x) & 1 for x in range(CW)) for r in rows)


def px(screen, x, y):
    o = (y * d.W + x) * 2
    return bytes(screen.buf[o : o + 2])


class ParseTest(unittest.TestCase):
    def test_a_print_is_read_with_its_lanes_and_temperatures(self):
        p = pp.parse(PRINTING)
        self.assertEqual(p[:7], ("printing", "Benchy PLA_0.2mm", 0.25, 1800, 5400, 51, 102))
        self.assertEqual(p.temps[2], ("chamber", 31, None))
        self.assertEqual(p.lanes[1], ("PLA", (255, 0, 0), 254, "Red", "In Tool", True))
        self.assertEqual(p.lanes[3], ("", None, None, "", "Empty", False))
        self.assertEqual(p.camera, "camera.pgm")

    def test_missing_and_bad_values_are_unknown_and_long_ones_are_cut(self):
        p = pp.parse(
            {
                "state": "x" * 99,
                "file": "f" * 999,
                "progress": 7,
                "elapsed": -5,
                "left": "soon",
                "layer": 1e30,
                "temps": [{"name": "nozzle", "now": "hot"}] * 9,
                "lanes": [{"color": "red", "grams": -3, "loaded": "yes"}] * 9,
                "camera": "../../etc/passwd",
            }
        )
        self.assertEqual((len(p.state), len(p.file), p.progress, p.elapsed, p.left), (16, 200, 1.0, 0, None))
        self.assertEqual(p.layer, pp.MAX_COUNT)
        self.assertEqual((len(p.temps), p.temps[0]), (3, ("nozzle", None, None)))
        self.assertEqual((len(p.lanes), p.lanes[0][1:3], p.lanes[0].loaded), (4, (None, 0), False))
        self.assertEqual(p.camera, "")  # a file name next to the feed, nothing else
        self.assertEqual(pp.parse({"camera": "http://elsewhere/x.pbm"}).camera, "")

    def test_offline_is_just_the_state(self):
        self.assertEqual(pp.parse({"state": "offline"}), pp.Printer("offline"))

    def test_the_feed_page_becomes_a_printer_page(self):
        ((title, items, printer),) = d.normalise({"pages": [{"title": "Printer", "printer": PRINTING}]})
        self.assertEqual((title, items, printer.state), ("Printer", (), "printing"))

    def test_bad_printer_pages_are_rejected(self):
        for bad in ([], "x", {"lanes": ["PLA"]}, {"temps": [3]}):
            with self.assertRaises(REJECTED, msg=bad):
                d.normalise({"pages": [{"title": "Printer", "printer": bad}]})

    def test_camera_frames_must_be_the_camera_area(self):
        self.assertEqual(len(pp.camera_rows(frame())), CH)
        for bad in (b"", b"P5\n8 8\n1\n" + bytes(64), frame()[:-1], b"P4\n320 180\n" + bytes(CW * CH // 8)):
            with self.assertRaises(ValueError):
                pp.camera_rows(bad)


class PageTest(unittest.TestCase):
    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.page = pp.PrinterPage(self.screen, *fonts())
        self.printing = pp.parse(PRINTING)

    def test_first_draw_paints_the_whole_screen_as_one_band(self):
        self.assertEqual(self.page.draw(self.printing, None, 0), [(0, d.H)])
        self.assertEqual(self.page.draw(self.printing, None, 1), [])  # nothing changed

    def test_a_temperature_change_repaints_only_the_temperatures(self):
        self.page.draw(self.printing, None, 0)
        warmer = self.printing._replace(temps=(("nozzle", 211, 210), *self.printing.temps[1:]))
        ((y0, y1),) = self.page.draw(warmer, None, 1)
        self.assertGreaterEqual(y0, CH)
        self.assertLessEqual(y1, pp.LANES_Y)

    def test_a_new_frame_repaints_only_the_camera_lines_that_changed(self):
        rows = [0] * CH
        self.page.draw(self.printing, (pp.camera_rows(frame(rows)), 0), 0)
        rows[7] = 1 << (CW - 1)  # the top-left pixel of line 7
        self.assertEqual(self.page.draw(self.printing, (pp.camera_rows(frame(rows)), 1), 1), [(7, 8)])
        self.assertEqual((px(self.screen, 0, 7), px(self.screen, 1, 7)), (INK, PAPER))

    def test_an_old_frame_or_an_offline_printer_shows_no_picture(self):
        rows = [(1 << CW) - 1] * CH  # all ink
        self.page.draw(self.printing, (pp.camera_rows(frame(rows)), 0), 0)
        self.assertEqual(px(self.screen, CW // 2, 3), INK)
        self.page.draw(self.printing, (pp.camera_rows(frame(rows)), 0), pp.CAMERA_STALE + 1)
        self.assertEqual(px(self.screen, CW // 2, 3), PAPER)  # the placeholder, not the old picture
        self.page.draw(self.printing, (pp.camera_rows(frame(rows)), 9), 9)
        self.page.draw(pp.Printer("offline"), (pp.camera_rows(frame(rows)), 9), 9)
        self.assertEqual(px(self.screen, CW // 2, 3), PAPER)

    def test_the_state_the_progress_and_the_loaded_lane_are_gold(self):
        self.page.draw(self.printing, None, 0)
        x, y = pp.INFO_X, pp.BADGE_Y
        self.assertEqual(px(self.screen, x, y), GOLD)  # the state's badge
        self.assertEqual(px(self.screen, x, pp.BAR_Y), GOLD)  # the progress bar
        self.assertEqual(px(self.screen, x + pp.BAR_W - 1, pp.BAR_Y), PAPER)  # 25 % of it
        lane_w = d.W // 4
        self.assertEqual(px(self.screen, lane_w + 2, pp.LANES_Y + 2), GOLD)  # the loaded lane's frame
        self.assertNotEqual(px(self.screen, 2, pp.LANES_Y + 2), GOLD)
        self.page.draw(pp.Printer("offline"), None, 1)
        self.assertEqual(px(self.screen, x, y), INK)  # not gold: nothing is going on

    def test_a_long_material_name_stays_in_its_lane(self):
        lanes = (pp.Lane("Flexible (TPU)", (255, 255, 255), 900, "95A White", "Ready", False),)
        self.page.draw(self.printing._replace(lanes=lanes), None, 0)
        _, cy = pp.spool_centre(0)
        edge = {px(self.screen, x, y) for x in range(pp.LANE_W - 4, pp.LANE_W) for y in range(cy - 12, cy + 12)}
        self.assertEqual(edge, {PAPER})

    def test_a_spool_shows_its_filament_colour(self):
        self.page.draw(self.printing, None, 0)
        cx, cy = pp.spool_centre(1)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 4, cy), d.rgb565(255, 0, 0))
        cx, cy = pp.spool_centre(3)  # an empty lane: no filament
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 4, cy), PAPER)

    def test_reset_repaints_everything(self):
        self.page.draw(self.printing, None, 0)
        self.page.reset()
        self.assertEqual(self.page.draw(self.printing, None, 1), [(0, d.H)])


class DashboardPrinterTest(unittest.TestCase):
    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        big, small, tiny = fonts()
        self.dash = d.Dashboard(self.screen, big, printer=pp.PrinterPage(self.screen, big, small, tiny))
        self.pages = [("Lab", (("nas", "up", "ok", None),), None), ("Printer", (), pp.parse(PRINTING))]

    def test_the_camera_is_fetched_next_to_the_feed_only_while_the_printer_page_is_shown(self):
        self.dash.set_data(self.pages, 0)
        self.assertIsNone(self.dash.camera_url("http://127.0.0.1:8080/dashboard.json"))
        self.dash.swipe((300, 100), (100, 100))
        self.assertEqual(
            self.dash.camera_url("http://127.0.0.1:8080/dashboard.json"), "http://127.0.0.1:8080/camera.pgm"
        )
        self.assertEqual(
            self.dash.camera_url("file:///home/admin/mock/dashboard.json"), "file:///home/admin/mock/camera.pgm"
        )
        self.dash.set_data([self.pages[0], ("Printer", (), pp.Printer("offline", camera="camera.pgm"))], 1)
        self.assertIsNone(self.dash.camera_url("http://127.0.0.1:8080/dashboard.json"))

    def test_the_printer_page_draws_the_camera_and_rows_come_back_whole(self):
        self.dash.set_data(self.pages, 0)
        self.dash.draw(0)
        self.dash.swipe((300, 100), (100, 100))
        self.dash.set_camera(frame([(1 << CW) - 1] * CH), 0)
        self.assertEqual(self.dash.draw(0), [(0, d.H)])
        self.assertEqual(px(self.screen, 5, 5), INK)
        self.dash.set_camera(b"garbage", 0.5)  # a bad frame keeps the last good one
        self.assertEqual(self.dash.draw(0.5), [])
        self.dash.swipe((100, 100), (300, 100))
        self.assertEqual(sum(b - a for a, b in self.dash.draw(1)), d.H)  # every row repainted over the page


def spools(n, grams=500):
    return {
        "state": "ok",
        "spools": [
            {
                "material": "PLA",
                "vendor": "Kingroon",
                "name": "Black",
                "color": "#FF0000",
                "grams": grams,
                "initial": 1000,
            }
        ]
        * n,
    }


class SpoolsTest(unittest.TestCase):
    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.page = pp.SpoolsPage(self.screen, *fonts())

    def test_spools_are_read_bounded_and_checked(self):
        raw = {"state": "ok", "spools": [{"material": "P" * 40, "color": "#00ff00", "grams": -4, "initial": "x"}] * 200}
        got = pp.parse_spools(raw)
        self.assertEqual((got.state, len(got.spools)), ("ok", pp.MAX_SPOOLS))
        self.assertEqual(got.spools[0][:6], ("P" * 16, "", "", (0, 255, 0), 0, None))
        detail = {"id": 19, "used": 746, "length": 85, "nozzle": 210, "bed": 55, "diameter": 1.75, "density": "x"}
        one = pp.parse_spools({"spools": [detail | {"location": "L" * 99, "last_used": 1796723116}]}).spools[0]
        self.assertEqual(one[6:], (19, 746, 85, 210, 55, 1.75, None, "L" * 40, 1796723116))
        self.assertEqual(pp.parse_spools({"state": "offline"}), pp.Spools("offline", ()))
        ((title, items, scene),) = d.normalise({"pages": [{"title": "Spools", "spoolman": spools(2)}]})
        self.assertEqual((title, items, len(scene.spools)), ("Spools", (), 2))
        with self.assertRaises(REJECTED):
            d.normalise({"pages": [{"title": "Spools", "spoolman": {"spools": ["PLA"]}}]})

    def test_a_card_per_spool_with_its_colour_and_a_gold_bar_of_what_is_left(self):
        self.assertEqual(self.page.draw(pp.parse_spools(spools(3, grams=250)), 0), [(0, d.H)])
        self.assertEqual(self.page.draw(pp.parse_spools(spools(3, grams=250)), 1), [])  # nothing changed
        self.assertEqual(px(self.screen, 8, 4), GOLD)  # the page's badge
        cx, cy = pp.card_spool(2)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 4, cy), d.rgb565(255, 0, 0))
        x, y = pp.card_bar(2)
        self.assertEqual((px(self.screen, x, y + 1), px(self.screen, x + pp.CARD_BAR // 4 + 1, y + 1)), (GOLD, PAPER))
        cx, cy = pp.card_spool(3)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 1, cy), PAPER)  # no fourth spool

    def test_a_full_spool_of_unknown_colour_is_dotted_and_an_empty_one_is_not(self):
        raw = spools(2)
        raw["spools"] = [{"grams": 900}, {"grams": 0}]
        self.page.draw(pp.parse_spools(raw), 0)
        for i, want in ((0, INK), (1, PAPER)):
            cx, cy = pp.card_spool(i)
            self.assertEqual(px(self.screen, cx - 12, cy + 1), want)

    def test_more_spools_than_a_screen_scroll_up_and_down_a_screen_at_a_time(self):
        sp = pp.parse_spools(spools(pp.CARDS + 5))

        def card(i):  # whether card i shows a spool
            cx, cy = pp.card_spool(i)
            return px(self.screen, cx + pp.SPOOL_R - 1, cy) == INK

        self.page.draw(sp, 0)
        self.assertTrue(card(pp.CARDS - 1))  # the first screen is full
        self.page.scroll(sp, 1)
        self.page.draw(sp, 1)
        self.assertEqual((card(4), card(5)), (True, False))  # the second has the other 5
        self.page.scroll(sp, 1)  # there is no third
        self.page.draw(sp, 2)
        self.assertEqual((card(4), card(5)), (True, False))
        self.page.scroll(sp, -1)
        self.page.draw(sp, 3)
        self.assertTrue(card(5))
        self.page.scroll(sp, -1)  # nor one before the first
        self.page.draw(sp, 4)
        self.assertTrue(card(5))

    def test_an_unreachable_spoolman_shows_no_spools(self):
        self.page.draw(pp.parse_spools({"state": "offline"}), 0)
        self.assertEqual(px(self.screen, 8, 4), INK)
        cx, cy = pp.card_spool(0)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 1, cy), PAPER)

    def test_the_dashboard_shows_the_spools_page(self):
        big, small, tiny = fonts()
        dash = d.Dashboard(self.screen, big, spools=pp.SpoolsPage(self.screen, big, small, tiny))
        dash.set_data([("Spools", (), pp.parse_spools(spools(1)))], 0)
        self.assertEqual(dash.draw(0), [(0, d.H)])
        self.assertEqual(px(self.screen, 8, 4), GOLD)
        self.assertIsNone(dash.camera_url("http://127.0.0.1:8080/dashboard.json"))


def coloured(*colors):
    """A Spools page of one spool per colour, Spoolman ids 1, 2, ..."""
    spools = [{"id": k + 1, "material": "PLA", "color": c, "grams": 500, "initial": 1000} for k, c in enumerate(colors)]
    return pp.parse_spools({"state": "ok", "spools": spools})


class SpoolPopupTest(unittest.TestCase):
    RED, BLUE = d.rgb565(255, 0, 0), d.rgb565(0, 0, 255)

    def setUp(self):
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.page = pp.SpoolsPage(self.screen, *fonts())
        self.sp = coloured("#FF0000", "#0000FF", "#00FF00")

    def tap_card(self, i, sp=None, now=0):
        x, y = pp.card_spool(i)
        self.page.tap(sp or self.sp, x, y, now)

    def popup_colour(self):
        cx, cy = pp.POPUP_SPOOL
        return px(self.screen, cx + pp.SPOOL_R - 4, cy)

    def test_a_tap_on_a_spool_opens_its_details_on_the_left_and_a_tap_on_them_closes_them(self):
        self.page.draw(self.sp, 0)
        self.tap_card(2, now=1)
        self.assertEqual(self.page.draw(self.sp, 1), [(0, d.H)])
        self.assertEqual(px(self.screen, pp.POPUP[0], pp.POPUP[1]), GOLD)  # the details' frame
        self.assertEqual(self.popup_colour(), d.rgb565(0, 255, 0))  # of the third spool
        self.page.tap(self.sp, pp.POPUP[0] + 10, 200, 2)  # on the details
        self.page.draw(self.sp, 2)
        self.assertEqual(px(self.screen, pp.POPUP[0], pp.POPUP[1]), PAPER)

    def test_the_details_close_by_themselves(self):
        self.tap_card(1, now=10)
        self.page.draw(self.sp, 10)
        self.assertEqual(self.page.wake, 10 + pp.POPUP_S)
        self.page.draw(self.sp, 10 + pp.POPUP_S)
        self.assertEqual(px(self.screen, pp.POPUP[0], pp.POPUP[1]), PAPER)
        self.assertIsNone(self.page.wake)

    def test_the_details_follow_their_spool_when_the_list_changes(self):
        self.tap_card(1)  # blue, Spoolman id 2
        self.page.draw(self.sp, 0)
        self.assertEqual(self.popup_colour(), self.BLUE)
        reordered = pp.Spools("ok", (self.sp.spools[1]._replace(grams=400), self.sp.spools[0]))
        self.page.draw(reordered, 1)
        self.assertEqual(self.popup_colour(), self.BLUE)
        self.page.draw(pp.Spools("ok", self.sp.spools[:1]), 2)  # gone from Spoolman: the details close
        self.assertEqual(px(self.screen, pp.POPUP[0], pp.POPUP[1]), PAPER)

    def test_the_details_open_on_the_right_and_scrolling_closes_them(self):
        self.assertEqual(pp.POPUP[0] + pp.POPUP[2], d.W)
        many = coloured(*["#FF0000"] * (pp.CARDS + 3))
        self.page.tap(many, *pp.card_spool(0), 0)
        self.page.draw(many, 0)
        self.assertIsNotNone(self.page.wake)
        self.page.scroll(many, 1)
        self.page.draw(many, 1)
        self.assertIsNone(self.page.wake)
        self.page.tap(many, *pp.card_spool(0), 2)
        self.page.scroll(many, 1)  # already the last screen: still a swipe, so the details close
        self.page.draw(many, 2)
        self.assertIsNone(self.page.wake)

    def test_taps_beside_the_spools_do_nothing(self):
        self.page.tap(self.sp, 300, 10, 0)  # the header
        self.assertIsNone(self.page.wake)
        self.page.tap(self.sp, *pp.card_spool(5), 0)  # no sixth spool
        self.page.draw(self.sp, 0)
        self.assertIsNone(self.page.wake)

    def test_the_dashboard_scrolls_the_spools_with_vertical_swipes(self):
        big, small, tiny = fonts()
        dash = d.Dashboard(self.screen, big, spools=pp.SpoolsPage(self.screen, big, small, tiny))
        dash.set_data([("Spools", (), coloured(*["#FF0000"] * (pp.CARDS + 1)))], 0)
        dash.draw(0)
        cx, cy = pp.card_spool(1)
        dash.press((200, 250), (210, 100), 1)  # up: the next screen, one spool on it
        dash.draw(1)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 1, cy), PAPER)
        dash.press((200, 100), (190, 250), 2)  # down: back
        dash.draw(2)
        self.assertEqual(px(self.screen, cx + pp.SPOOL_R - 1, cy), INK)

    def test_the_dashboard_turns_short_presses_into_taps_and_swiping_away_closes_the_details(self):
        big, small, tiny = fonts()
        dash = d.Dashboard(self.screen, big, spools=pp.SpoolsPage(self.screen, big, small, tiny))
        dash.set_data([("Spools", (), self.sp), ("Lab", (), None)], 0)
        x, y = pp.card_spool(0)
        dash.press((x, y), (x + 5, y + 60), 0)  # a drag down: neither a tap nor a swipe
        dash.press((x, y), (x + 3, y - 2), 0)
        dash.draw(0)
        self.assertEqual(dash.next_frame(), pp.POPUP_S)
        dash.press((300, 100), (100, 100), 1)  # swipe to Lab
        dash.draw(1)
        dash.press((100, 100), (300, 100), 2)  # and back
        dash.draw(2)
        self.assertIsNone(dash.next_frame())
        self.assertEqual(px(self.screen, pp.POPUP[0], pp.POPUP[1]), PAPER)


if __name__ == "__main__":
    unittest.main()
