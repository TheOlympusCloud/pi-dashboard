import http.server
import json
import pathlib
import struct
import tempfile
import threading
import unittest

import dashboard as d

FG, BG = b"\xff\xff", b"\x00\x00"
REJECTED = (KeyError, TypeError, ValueError, AttributeError)  # what normalise raises on a bad document


def psf2(glyphs, width, height, table):
    """Tiny PSF2 font: glyphs are lists of row ints, table maps glyph index -> chars."""
    rowbytes = (width + 7) // 8
    size = rowbytes * height
    data = b"".join(b"".join((r << (rowbytes * 8 - width)).to_bytes(rowbytes, "big") for r in g) for g in glyphs)
    uni = b"".join(table.get(i, "").encode() + b"\xff" for i in range(len(glyphs)))
    head = struct.pack("<4s7I", b"\x72\xb5\x4a\x86", 0, 32, 1, len(glyphs), size, height, width)
    return head + data + uni


def psf1(glyph_rows, height, table):
    """PSF1 font with 256 glyphs of 8 pixels width; glyph_rows maps index -> rows."""
    data = b"".join(bytes(glyph_rows.get(i, [0] * height)) for i in range(256))
    uni = b"".join(b"".join(struct.pack("<H", ord(c)) for c in table.get(i, "")) + b"\xff\xff" for i in range(256))
    return b"\x36\x04\x02" + bytes([height]) + data + uni


class ColorTest(unittest.TestCase):
    def test_rgb565_is_little_endian(self):
        self.assertEqual(d.rgb565(255, 255, 255), b"\xff\xff")
        self.assertEqual(d.rgb565(255, 0, 0), b"\x00\xf8")
        self.assertEqual(d.rgb565(0, 255, 0), b"\xe0\x07")
        self.assertEqual(d.rgb565(0, 0, 255), b"\x1f\x00")


class FontTest(unittest.TestCase):
    def test_psf2_glyph_bits_and_unicode_table(self):
        font = d.Font(psf2([[0b1000, 0b0001], [0b0110, 0]], 4, 2, {0: "A", 1: "B"}))
        self.assertEqual((font.w, font.h), (4, 2))
        self.assertEqual(font.glyph("A", FG, BG), FG + BG * 3 + BG * 3 + FG)
        self.assertEqual(font.glyph("B", FG, BG), BG + FG * 2 + BG + BG * 4)

    def test_psf2_ignores_sequences_after_fe(self):
        raw = psf2([[0], [0b1111]], 4, 1, {0: "?"})
        # glyph 1 maps "C", then a combining sequence that must not map "x"
        raw = raw[:-1] + b"C\xfex\xff"
        font = d.Font(raw)
        self.assertEqual(font.glyph("C", FG, BG), FG * 4)
        self.assertEqual(font.glyph("x", FG, BG), BG * 4)

    def test_psf1_glyph_and_table(self):
        font = d.Font(psf1({65: [0b10000001, 0]}, 2, {65: "A"}))
        self.assertEqual((font.w, font.h), (8, 2))
        self.assertEqual(font.glyph("A", FG, BG), FG + BG * 6 + FG + BG * 8)

    def test_unknown_char_falls_back_to_question_mark(self):
        font = d.Font(psf2([[0], [0b1001]], 4, 1, {0: "A", 1: "?"}))
        self.assertEqual(font.glyph("€", FG, BG), FG + BG * 2 + FG)

    def test_glyph_cache_is_bounded_by_font_size(self):
        font = d.Font(psf2([[0], [0b1001]], 4, 1, {0: "A", 1: "?"}))
        for c in "€£¥₿✓✗":
            font.glyph(c, FG, BG)
        self.assertEqual(len(font.cache), 1)


class ScreenTest(unittest.TestCase):
    def test_fill_text_and_flush_only_touch_given_lines(self):
        fb = bytearray(b"\x11" * (4 * 3 * 2))
        s = d.Screen(4, 3, fb)
        font = d.Font(psf2([[0b1000]], 4, 1, {0: "A"}))
        s.fill(0, 1, 4, 1, BG)
        s.text(0, 1, "A", font, FG, BG)
        s.flush(1, 2)
        self.assertEqual(fb[8:16], FG + BG * 3)
        self.assertEqual(fb[:8], b"\x11" * 8)
        self.assertEqual(fb[16:], b"\x11" * 8)

    def test_cells_paint_glyph_rows_side_by_side(self):
        fb = bytearray(4 * 2 * 2)
        s = d.Screen(4, 2, fb)
        font = d.Font(psf2([[0b10, 0b01]], 2, 2, {0: "A"}))
        s.cells(0, 0, [font.rows("A", FG, BG), font.rows("A", BG, FG)])
        self.assertEqual(s.buf, FG + BG + BG + FG + BG + FG + FG + BG)

    def test_text_is_clipped_at_right_edge(self):
        s = d.Screen(4, 1, bytearray(8))
        font = d.Font(psf2([[0b1111]], 4, 1, {0: "A"}))
        s.text(0, 0, "AAA", font, FG, BG)
        self.assertEqual(len(s.buf), 8)


class ContractTest(unittest.TestCase):
    def test_mock_file_matches_contract(self):
        doc = json.loads(pathlib.Path(__file__).with_name("mock").joinpath("dashboard.json").read_text())
        pages = d.normalise(doc)
        self.assertEqual([t for t, _, _ in pages], ["Lab", "Agents", "Printer"])
        self.assertTrue(all(len(item) == 4 for _, items, _ in pages for item in items))
        self.assertEqual([a[0] for a in pages[1][2]][:2], ["Atlas", "Daedalus"])

    def test_items_are_coerced_and_progress_clamped(self):
        pages = d.normalise({"pages": [{"title": "P", "items": [{"name": 1, "progress": 1.7}, {}]}]})
        self.assertEqual(pages, [("P", (("1", "", "", 1.0), ("", "", "", None)), None)])

    def test_rejects_bad_documents(self):
        for bad in (
            {},
            {"pages": []},
            {"pages": "x"},
            {"pages": [{"items": []}]},
            [],
            {"pages": [{"title": "t", "items": [{"progress": "half"}]}]},
        ):
            with self.assertRaises(REJECTED, msg=bad):
                d.normalise(bad)


class HttpTest(unittest.TestCase):
    def test_parse_http_returns_body_on_200(self):
        self.assertEqual(d.parse_http(b"HTTP/1.0 200 OK\r\nA: b\r\n\r\n{}"), b"{}")

    def test_parse_http_rejects_errors_and_garbage(self):
        for raw in (b"HTTP/1.0 500 Oops\r\n\r\n{}", b"garbage", b""):
            with self.assertRaises(ValueError):
                d.parse_http(raw)

    def test_fetch_from_real_server_and_unreachable_port(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = json.dumps({"path": self.path}).encode()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        port = srv.server_address[1]
        try:
            body = d.fetch(f"http://127.0.0.1:{port}/dash.json?x=1", 2)
            self.assertEqual(json.loads(body), {"path": "/dash.json?x=1"})
        finally:
            srv.shutdown()
            srv.server_close()
        with self.assertRaises(OSError):
            d.fetch(f"http://127.0.0.1:{port}/", 2)

    def test_fetch_reads_file_urls(self):
        path = pathlib.Path(__file__).resolve().with_name("mock") / "dashboard.json"
        self.assertEqual(d.fetch(path.as_uri(), 1), path.read_bytes())

    def test_fetch_rejects_non_http_urls(self):
        with self.assertRaises(ValueError):
            d.fetch("https://example.org/", 1)


class TouchTest(unittest.TestCase):
    EV_ABS, EV_KEY, EV_SYN = 3, 1, 0

    def press(self, touch, samples):
        out = []
        for i, (x, y) in enumerate(samples):
            out.append(touch.feed(self.EV_ABS, 0, x))
            out.append(touch.feed(self.EV_ABS, 1, y))
            if i == 0:
                out.append(touch.feed(self.EV_KEY, 330, 1))
            out.append(touch.feed(self.EV_SYN, 0, 0))
        out.append(touch.feed(self.EV_KEY, 330, 0))
        out.append(touch.feed(self.EV_SYN, 0, 0))
        return [p for p in out if p]

    def test_tap_maps_median_sample_with_swap_and_inversion(self):
        # swap axes, raw y 0..1000 -> x 0..100, raw x 1000..0 -> y 0..50
        touch = d.Touch((0, 1000, 1000, 0, 1), 100, 50)
        taps = self.press(touch, [(1000, 0), (900, 500), (880, 520), (870, 510), (0, 999)])
        self.assertEqual(taps, [(51, 6)])

    def test_tap_is_clamped_to_screen(self):
        touch = d.Touch((100, 200, 100, 200, 0), 100, 50)
        self.assertEqual(self.press(touch, [(0, 4095)]), [(0, 49)])

    def test_release_without_samples_is_ignored(self):
        touch = d.Touch((0, 100, 0, 100, 0), 100, 100)
        self.assertIsNone(touch.feed(self.EV_KEY, 330, 1))
        self.assertIsNone(touch.feed(self.EV_KEY, 330, 0))

    def test_dropped_events_cancel_the_touch(self):
        touch = d.Touch((0, 100, 0, 100, 0), 100, 100)
        touch.feed(self.EV_KEY, 330, 1)
        touch.feed(self.EV_SYN, 0, 0)
        touch.feed(self.EV_SYN, 3, 0)  # SYN_DROPPED
        self.assertIsNone(touch.feed(self.EV_KEY, 330, 0))

    def test_iter_events_decodes_native_input_event(self):
        raw = d.EV.pack(1, 2, 3, 0, 77) + d.EV.pack(1, 2, 0, 0, 0)
        self.assertEqual(list(d.iter_events(raw)), [(3, 0, 77), (0, 0, 0)])


class DashboardTest(unittest.TestCase):
    PAGES = (
        ("Lab", (("nas", "up", "ok", None), ("db", "down", "err", None)), None),
        ("Printer", (("job", "42%", "busy", 0.42),), None),
    )

    def setUp(self):
        self.fb = bytearray(d.W * d.H * 2)
        self.screen = d.Screen(d.W, d.H, self.fb)
        font = d.Font(psf2([[0b1111] * 4] * 2, 4, 4, {0: "?", 1: "x"}))
        self.dash = d.Dashboard(self.screen, font, font)

    def test_first_draw_covers_the_whole_screen(self):
        bands = self.dash.draw(0, "12:00")
        self.assertEqual(bands[0][0], 0)
        self.assertEqual(bands[-1][1], d.H)
        self.assertEqual(sum(b - a for a, b in bands), d.H)

    def test_nothing_redraws_when_nothing_changed(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0, "12:00")
        self.dash.set_data(self.PAGES, 10)
        self.assertEqual(self.dash.draw(10, "12:00"), [])

    def test_changed_item_redraws_only_its_row(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0, "12:00")
        changed = [("Lab", (("nas", "up", "ok", None), ("db", "up", "ok", None)), None), self.PAGES[1]]
        self.dash.set_data(changed, 10)
        row1 = d.STATUS_H + d.ROW_H
        self.assertEqual(self.dash.draw(10, "12:00"), [(row1, row1 + d.ROW_H)])

    def test_clock_change_redraws_only_status_bar(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0, "12:00")
        self.assertEqual(self.dash.draw(1, "12:01"), [(0, d.STATUS_H)])

    def test_tap_on_tab_switches_page(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0, "12:00")
        self.dash.tap(d.W - 1, d.H - 5)
        bands = self.dash.draw(0, "12:00")
        self.assertIn((d.TABS_Y, d.H), bands)
        self.assertIn((d.STATUS_H, d.STATUS_H + d.ROW_H), bands)
        self.assertEqual(self.dash.page, 1)

    def test_tap_on_content_does_nothing(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0, "12:00")
        self.dash.tap(d.W - 1, d.STATUS_H + 5)
        self.assertEqual(self.dash.draw(0, "12:00"), [])

    def test_offline_keeps_last_data_and_shows_age(self):
        self.dash.set_data(self.PAGES, 0)
        self.assertEqual(self.dash.status(5), ("live", d.GREEN))
        self.dash.draw(5, "12:00")
        self.dash.set_error()
        self.assertEqual(self.dash.status(130), ("offline 2m", d.RED))
        self.assertEqual(self.dash.draw(130, "12:00"), [(0, d.STATUS_H)])
        self.assertEqual(self.dash.pages, self.PAGES)

    def test_status_before_first_fetch(self):
        self.assertEqual(self.dash.status(0), ("connecting", d.AMBER))
        self.dash.set_error()
        self.assertEqual(self.dash.status(1), ("offline", d.RED))

    def test_overflowing_page_shows_more_row(self):
        items = tuple((f"s{i}", "up", "ok", None) for i in range(d.ROWS + 3))
        self.dash.set_data([("Lab", items, None)], 0)
        self.assertEqual(self.dash.row(d.ROWS - 1), ("+4 more", "", "", None))

    def test_fewer_pages_clamps_current_page(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.tap(d.W - 1, d.H - 5)
        self.dash.set_data(self.PAGES[:1], 1)
        self.assertEqual(self.dash.page, 0)


ART = pathlib.Path(__file__).resolve().with_name("assets") / "agents"


def font16():
    """8x16 font: '?' is solid, so any glyph the font lacks paints the whole cell in its foreground colour."""
    return d.Font(psf2([[0xFF] * 16, [0] * 16], 8, 16, {0: "?", 1: " "}))


def write_art(root, **changes):
    """A tiny but complete art set (one agent, one ambient spot) on the full 60x15 grid."""
    manifest = {
        "cell": {"w": 8, "h": 16},
        "grid": {"cols": 60, "rows": 15, "origin_px": [0, 24]},
        "palette": {"k": [0, 0, 0], "w": [255, 255, 255], "r": [255, 0, 0], "b": [0, 0, 255]},
        "default_fg": "w",
        "default_bg": "k",
        "background": {"file": "bg.txt"},
        "sprite": {"w": 2, "h": 2, "transparent": " "},
        "frame_ms": {"idle": 0, "working": 1000, "blocked": 0},
        "markers": {
            "idle": {"glyph": ".", "fg": "w"},
            "working": {"glyph": ">", "fg": "b"},
            "blocked": {"glyph": "!", "fg": "r"},
        },
        "agents": [
            {
                "name": "Hermes",
                "file": "hermes.txt",
                "color": "b",
                "slot": {"col": 0, "row": 0},
                "states": {"idle": ["i"], "working": ["w1", "w2"], "blocked": ["x"]},
                "marker": {"col": 2, "row": 0},
                "task": {"col": 0, "row": 2, "width": 12},
            }
        ],
        "ambient": [
            {
                "col": 5,
                "row": 0,
                "frames": [{"glyph": ".", "fg": "w", "ms": 1200}, {"glyph": "*", "fg": "w", "ms": 800}],
            }
        ],
    }
    manifest.update(changes.pop("manifest", {}))
    bg = ["######", "#", "------"] + [""] * 12 + ["wwwwww"] + [""] * 14 + ["", "", "rrrrrr"] + [""] * 12
    sprite = "# test\n@i\no\n/\\\n\n\n@w1\no/\n/\\\n.r\n\n@w2\no\\\n/\\\n.r\n\n@x\nx\n\nr\n\n"
    files = {"manifest.json": json.dumps(manifest), "bg.txt": "\n".join(bg), "hermes.txt": sprite}
    files.update(changes)
    for name, text in files.items():
        (root / name).write_text(text, encoding="utf-8")
    return root


class CountingScreen(d.Screen):
    def __init__(self, *a):
        super().__init__(*a)
        self.painted = 0

    def cells(self, x, y, glyphs):
        self.painted += len(glyphs)
        super().cells(x, y, glyphs)


class ArtTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_shipped_art_loads(self):
        art = d.Art(str(ART), font16())
        self.assertEqual(
            [s.name for s in art.slots], ["atlas", "daedalus", "iris", "argus", "talos", "ariadne", "janus"]
        )
        self.assertEqual(len(art.background), 15)
        self.assertTrue(all(len(row) == 60 for row in art.background))
        for slot in art.slots:
            self.assertEqual(set(slot.states), {"idle", "working", "blocked"})

    def test_sprite_layers_and_defaults(self):
        art = d.Art(str(write_art(self.root)), font16())
        (slot,) = art.slots
        blue, red, white, black = (d.rgb565(*c) for c in ((0, 0, 255), (255, 0, 0), (255, 255, 255), (0, 0, 0)))
        self.assertEqual(slot.frames["w1"][0], [("o", blue), ("/", red)])  # '.': the agent's colour
        self.assertEqual(slot.frames["w1"][1], [("/", blue), ("\\", blue)])  # missing colour line: the same
        self.assertEqual(slot.frames["i"][0][1], None)  # space: transparent
        self.assertEqual(art.background[0][0], ("#", white, black))
        self.assertEqual(art.background[2][0], ("-", white, red))

    def test_bad_art_is_rejected(self):
        manifest = json.loads(write_art(self.root).joinpath("manifest.json").read_text())
        slot = manifest["agents"][0]
        cases = {
            "too few background lines": {"bg.txt": "#\n#"},
            "unknown colour key": {"hermes.txt": "@i\no\n\nZ\n\n@w1\n\n\n\n\n@w2\n\n\n\n\n@x\n\n\n\n\n"},
            "frame too wide": {"hermes.txt": "@i\nooo\n\n\n\n@w1\n\n\n\n\n@w2\n\n\n\n\n@x\n\n\n\n\n"},
            "missing frame": {"manifest": {"agents": [{**slot, "states": {**slot["states"], "idle": ["nope"]}}]}},
            "missing state": {"manifest": {"agents": [{**slot, "states": {"idle": ["i"], "working": ["w1"]}}]}},
            "grid does not fill the panel": {"manifest": {"grid": {"cols": 59, "rows": 15, "origin_px": [0, 24]}}},
            "sprite off the grid": {"manifest": {"agents": [{**slot, "slot": {"col": 59, "row": 0}}]}},
            "task off the grid": {"manifest": {"agents": [{**slot, "task": {"col": 50, "row": 2, "width": 12}}]}},
            "task width 0": {"manifest": {"agents": [{**slot, "task": {"col": 0, "row": 2, "width": 0}}]}},
            "negative frame time": {"manifest": {"frame_ms": {"idle": 0, "working": -1, "blocked": 0}}},
        }
        for why, change in cases.items():
            with self.subTest(why), tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                d.Art(str(write_art(pathlib.Path(tmp), **change)), font16())
        with self.assertRaises(ValueError):
            d.Art(str(write_art(self.root)), d.Font(psf2([[0]], 4, 1, {0: "?"})))  # cell size differs from font


class TaskPagesTest(unittest.TestCase):
    def test_short_text_is_one_page(self):
        self.assertEqual(d.task_pages("X-1", "Fix it", 12), ("X-1 Fix it",))
        self.assertEqual(d.task_pages("", "", 12), ("",))

    def test_long_title_pages_by_word_and_keeps_issue_id(self):
        self.assertEqual(d.task_pages("X-1", "hello world again", 12), ("X-1 hello", "X-1 world", "X-1 again"))

    def test_every_page_fits(self):
        pages = d.task_pages("OLYMPUS-440", "Pi Dashboard: Agents panel (Multica feed + animation)" * 3, 50)
        self.assertTrue(all(len(p) <= 50 for p in pages))
        self.assertTrue(all(p.startswith("OLYMPUS-440 ") for p in pages))


class PanelTest(unittest.TestCase):
    WORKING = (("Hermes", "working", "X-1", "hello world again"),)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.font = font16()
        self.art = d.Art(str(write_art(pathlib.Path(self.tmp.name))), self.font)
        self.screen = CountingScreen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.panel = d.Panel(self.screen, self.font, self.art)

    def tearDown(self):
        self.tmp.cleanup()

    def cell(self, col, row):
        return self.panel.cells[col, row]

    def test_first_draw_paints_every_cell_once(self):
        self.assertEqual(self.panel.draw(self.WORKING, 0), [(d.STATUS_H, d.STATUS_H + 240)])
        self.assertEqual(self.screen.painted, 60 * 15)

    def test_nothing_repaints_within_a_tick(self):
        self.panel.draw(self.WORKING, 0)
        self.screen.painted = 0
        self.assertEqual(self.panel.draw(self.WORKING, 0.99), [])
        self.assertEqual(self.screen.painted, 0)

    def test_animation_repaints_only_changed_cells(self):
        self.panel.draw(self.WORKING, 0)
        self.screen.painted = 0
        self.assertEqual(self.panel.draw(self.WORKING, 1.0), [(d.STATUS_H, d.STATUS_H + 16)])
        self.assertEqual(self.screen.painted, 1)  # w1 -> w2 differs in one cell
        self.assertEqual(self.cell(1, 0)[0], "\\")

    def test_transparent_sprite_cells_show_background(self):
        self.panel.draw((("Hermes", "idle", "", ""),), 0)
        self.assertEqual(self.cell(1, 0), self.art.background[0][1])
        self.assertEqual(self.cell(0, 0)[0], "o")
        self.assertEqual(self.cell(0, 0)[2], self.art.background[0][0][2])  # sprite keeps the background colour

    def test_marker_and_task_follow_state(self):
        self.panel.draw(self.WORKING, 0)
        self.assertEqual(self.cell(2, 0), (">", d.rgb565(0, 0, 255), d.rgb565(0, 0, 0)))
        self.assertEqual("".join(self.cell(c, 2)[0] for c in range(9)), "X-1 hello")
        self.assertEqual(self.cell(0, 2)[1], d.FG)
        self.panel.draw((("Hermes", "offline", "", "lost"),), 1)
        self.assertEqual(self.cell(2, 0)[0], "!")
        self.assertEqual(self.cell(0, 0)[0], "x")
        self.assertEqual(self.cell(0, 2), ("l", d.RED, d.rgb565(255, 0, 0)))

    def test_long_task_pages_repaint_only_the_task_row(self):
        self.panel.draw(self.WORKING, 0)
        self.screen.painted = 0
        bands = self.panel.draw(self.WORKING, d.PAGE_S)
        self.assertIn((d.STATUS_H + 32, d.STATUS_H + 48), bands)
        self.assertEqual("".join(self.cell(c, 2)[0] for c in range(9)), "X-1 world")

    def test_cleared_task_restores_background(self):
        self.panel.draw(self.WORKING, 0)
        self.panel.draw((("Zeus", "working", "X-9", "elsewhere"),), 1)  # agent no longer in the feed: idle, no task
        self.assertEqual([self.cell(c, 2) for c in range(12)], self.art.background[2][:12])
        self.assertEqual(self.cell(0, 0)[0], "o")

    def test_empty_feed_draws_every_agent_as_unknown(self):
        self.panel.draw((), 0)  # no data yet: must not look like everyone idle
        self.assertEqual(self.cell(0, 0)[0], "x")
        self.assertEqual(self.cell(2, 0)[0], "!")

    def test_new_title_starts_on_its_first_page_for_a_full_page_time(self):
        self.panel.draw((("Hermes", "idle", "", ""),), 0)
        self.panel.draw(self.WORKING, 3.5)
        self.panel.draw(self.WORKING, 4.0)
        self.assertEqual("".join(self.cell(c, 2)[0] for c in range(9)), "X-1 hello")
        self.panel.draw(self.WORKING, 3.5 + d.PAGE_S)
        self.assertEqual("".join(self.cell(c, 2)[0] for c in range(9)), "X-1 world")

    def test_wake_is_the_next_change_rounded_up_to_the_tick(self):
        idle = (("Hermes", "idle", "", ""),)
        self.panel.draw(idle, 0)
        self.assertEqual(self.panel.wake, 1.5)  # ambient flips at 1.2 s, drawn on the 500 ms grid
        self.panel.draw(idle, 1.5)
        self.assertEqual(self.cell(5, 0)[0], "*")
        self.assertEqual(self.panel.wake, 2.0)
        self.panel.draw(self.WORKING, 2.0)
        self.assertEqual(self.panel.wake, 3.0)

    def test_no_wake_when_nothing_animates(self):
        self.art.ambient = []
        self.panel.draw((("Hermes", "idle", "", ""),), 0)
        self.assertIsNone(self.panel.wake)

    def test_shipped_art_paints_only_inside_its_elements(self):
        art = d.Art(str(ART), self.font)
        panel = d.Panel(self.screen, self.font, art)
        agents = tuple((s.name.title(), "working", "OLYMPUS-1", "word " * 30) for s in art.slots)
        panel.draw(agents, 0)
        allowed = {(a.col, a.row) for a in art.ambient}
        for s in art.slots:
            allowed |= {(s.col + c, s.row + r) for c in range(art.sprite_w) for r in range(art.sprite_h)}
            allowed |= {s.marker, *((s.task[0] + c, s.task[1]) for c in range(s.task[2]))}
        before, t = dict(panel.cells), 0.0
        while t < 60:
            t = panel.wake
            panel.draw(agents, t)
            changed = {k for k, v in panel.cells.items() if before[k] != v}
            self.assertLessEqual(changed, allowed)
            before = dict(panel.cells)


class AgentsPageTest(unittest.TestCase):
    AGENTS = (("Hermes", "working", "X-1", "fix"),)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        font = font16()
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        panel = d.Panel(self.screen, font, d.Art(str(write_art(pathlib.Path(self.tmp.name))), font))
        self.dash = d.Dashboard(self.screen, font, font, panel)
        pages = d.normalise(
            {"pages": [{"title": "Lab", "items": [{"name": "nas"}]}, {"title": "Agents", "agents": []}]}
        )
        self.dash.set_data([pages[0], ("Agents", (), self.AGENTS)], 0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_agents_tab_draws_the_panel_instead_of_rows(self):
        self.dash.draw(0, "12:00")
        self.dash.tap(d.W - 1, d.H - 5)
        bands = self.dash.draw(0, "12:00")
        self.assertEqual(bands, [(d.TABS_Y, d.H), (d.STATUS_H, d.TABS_Y)])
        self.assertEqual(self.dash.next_frame(), 1.0)

    def test_back_to_rows_repaints_rows_and_stops_animating(self):
        self.dash.draw(0, "12:00")
        self.dash.tap(d.W - 1, d.H - 5)
        self.dash.draw(0, "12:00")
        self.dash.tap(0, d.H - 5)
        bands = self.dash.draw(1, "12:00")
        self.assertEqual(len(bands), d.ROWS + 1)
        self.assertIsNone(self.dash.next_frame())
        self.dash.tap(d.W - 1, d.H - 5)
        self.assertIn((d.STATUS_H, d.TABS_Y), self.dash.draw(2, "12:00"))  # panel repaints in full

    def test_without_art_agents_show_as_rows(self):
        dash = d.Dashboard(self.screen, font16(), font16())
        pages = d.normalise({"pages": [{"title": "Agents", "agents": [{"name": "Hermes", "status": "working"}]}]})
        dash.set_data(pages, 0)
        self.assertEqual(dash.row(0), ("Hermes", "working", "busy", None))
        self.assertIsNone(dash.next_frame())


class AgentsContractTest(unittest.TestCase):
    def test_agents_are_coerced_bounded_and_mirrored_as_rows(self):
        doc = {
            "pages": [
                {
                    "title": "Agents",
                    "agents": [
                        {"name": "Iris", "status": "working", "issue": "X-2", "title": "t" * 500},
                        {"name": 7, "status": "idle"},
                        {"name": "Argus", "status": "offline"},
                    ]
                    * 20,
                }
            ]
        }
        ((_, items, agents),) = d.normalise(doc)
        self.assertEqual(len(agents), d.MAX_AGENTS)
        self.assertEqual(agents[0], ("Iris", "working", "X-2", "t" * d.MAX_TITLE))
        self.assertEqual(agents[1], ("7", "idle", "", ""))
        self.assertEqual(
            items[:3], (("Iris", "X-2", "busy", None), ("7", "idle", "ok", None), ("Argus", "offline", "err", None))
        )

    def test_bad_agents_are_rejected(self):
        for bad in ({"title": "A", "agents": "x"}, {"title": "A", "agents": [1]}, {"title": "A", "agents": {"a": 1}}):
            with self.assertRaises(REJECTED, msg=bad):
                d.normalise({"pages": [bad]})


if __name__ == "__main__":
    unittest.main()
