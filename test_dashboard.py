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

    def test_lines_set_whole_lines(self):
        s = d.Screen(2, 3, bytearray(2 * 3 * 2))
        s.lines(1, [FG + BG, BG + FG])
        self.assertEqual(s.buf, BG * 2 + FG + BG + BG + FG)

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

    def test_press_gives_start_and_end_without_the_noisy_first_and_last_samples(self):
        # swap axes, raw y 0..1000 -> x 0..100, raw x 1000..0 -> y 0..50
        touch = d.Touch((0, 1000, 1000, 0, 1), 100, 50)
        presses = self.press(touch, [(1000, 0), (900, 500), (880, 520), (870, 510), (860, 530), (0, 999)])
        self.assertEqual(presses, [((50, 5), (53, 7))])

    def test_long_press_takes_the_median_of_each_quarter(self):
        touch = d.Touch((0, 100, 0, 100, 0), 100, 100)
        samples = [(0, 0)] + [(10, 50), (12, 50), (90, 50), (11, 50), (60, 50), (80, 50), (5, 50), (81, 50)] + [(0, 0)]
        self.assertEqual(self.press(touch, samples), [((12, 50), (81, 50))])

    def test_press_of_two_samples_is_a_tap(self):
        touch = d.Touch((0, 100, 0, 100, 0), 100, 100)
        ((start, end),) = self.press(touch, [(10, 50), (90, 50)])  # both ends of a short press can be glitches
        self.assertEqual(start, end)

    def test_press_is_clamped_to_screen(self):
        touch = d.Touch((100, 200, 100, 200, 0), 100, 50)
        self.assertEqual(self.press(touch, [(0, 4095)]), [((0, 49), (0, 49))])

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
        self.dash = d.Dashboard(self.screen, font)

    def test_first_draw_covers_the_whole_screen(self):
        bands = self.dash.draw(0)
        self.assertEqual(bands[0][0], 0)
        self.assertEqual(bands[-1][1], d.H)
        self.assertEqual(sum(b - a for a, b in bands), d.H)
        self.assertEqual(d.ROWS * d.ROW_H, d.H)  # rows fill the screen: no status bar, no tabs

    def test_nothing_redraws_when_nothing_changed(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0)
        self.dash.set_data(self.PAGES, 10)
        self.assertEqual(self.dash.draw(10), [])

    def test_changed_item_redraws_only_its_row(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0)
        changed = [("Lab", (("nas", "up", "ok", None), ("db", "up", "ok", None)), None), self.PAGES[1]]
        self.dash.set_data(changed, 10)
        self.assertEqual(self.dash.draw(10), [(d.ROW_H, 2 * d.ROW_H)])

    def test_swipe_left_shows_the_next_page_and_wraps_around(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0)
        self.dash.swipe((400, 100), (100, 120))
        self.assertEqual(self.dash.page, 1)
        self.assertIn((0, d.ROW_H), self.dash.draw(0))
        self.dash.swipe((400, 100), (100, 120))
        self.assertEqual(self.dash.page, 0)

    def test_swipe_right_shows_the_previous_page(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.swipe((100, 100), (100 + d.SWIPE_PX, 100))
        self.assertEqual(self.dash.page, 1)

    def test_taps_short_and_vertical_swipes_do_nothing(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0)
        for start, end in (((200, 100), (200, 100)), ((200, 100), (200 - d.SWIPE_PX + 1, 100)), ((200, 0), (100, 300))):
            self.dash.swipe(start, end)
        self.assertEqual(self.dash.page, 0)
        self.assertEqual(self.dash.draw(0), [])

    def test_swipe_without_data_does_nothing(self):
        self.dash.swipe((400, 100), (100, 100))
        self.assertEqual(self.dash.page, 0)

    def badge_pixel(self):
        x, y, _, _ = d.BADGE
        return self.fb[(y * d.W + x) * 2 : (y * d.W + x + 1) * 2]

    def test_offline_keeps_last_data_and_marks_the_corner(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(5)
        self.dash.set_error()
        _, y, _, h = d.BADGE
        self.assertEqual(self.dash.draw(130), [(y, y + h)])
        self.assertEqual(self.badge_pixel(), d.RED)
        self.assertEqual(self.dash.pages, self.PAGES)
        self.assertEqual(self.dash.draw(131), [])

    def test_mark_is_cleared_when_data_comes_back(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.draw(0)
        self.dash.set_error()
        self.dash.draw(10)
        self.dash.set_data(self.PAGES, 20)
        self.assertEqual(self.dash.draw(20), [(0, d.ROW_H)])
        self.assertNotEqual(self.badge_pixel(), d.RED)

    def test_mark_survives_a_repaint_under_it(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.set_error()
        self.dash.draw(0)
        self.dash.swipe((400, 100), (100, 100))
        _, y, _, h = d.BADGE
        self.assertIn((y, y + h), self.dash.draw(1))  # row 0 changed, so the mark is painted again
        self.assertEqual(self.badge_pixel(), d.RED)

    def test_mark_leaves_row_values_alone(self):
        self.dash.set_data([("Lab", (("nas", "x" * 16, "ok", None),), None)], 0)
        self.dash.draw(0)
        before = bytes(self.fb)
        self.dash.set_error()
        self.dash.draw(1)
        changed = {
            (i // 2 % d.W, i // 2 // d.W) for i in range(0, len(self.fb), 2) if self.fb[i : i + 2] != before[i : i + 2]
        }
        value_end = d.W - 10  # _row right-aligns values to here
        self.assertTrue(changed and all(px >= value_end for px, _ in changed), sorted(changed)[:3])

    def test_offline_before_first_fetch_is_marked(self):
        self.dash.set_error()
        self.dash.draw(0)
        self.assertEqual(self.badge_pixel(), d.RED)

    def test_overflowing_page_shows_more_row(self):
        items = tuple((f"s{i}", "up", "ok", None) for i in range(d.ROWS + 3))
        self.dash.set_data([("Lab", items, None)], 0)
        self.assertEqual(self.dash.row(d.ROWS - 1), ("+4 more", "", "", None))

    def test_fewer_pages_clamps_current_page(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.swipe((400, 100), (100, 100))
        self.dash.set_data(self.PAGES[:1], 1)
        self.assertEqual(self.dash.page, 0)


ART = pathlib.Path(__file__).resolve().with_name("assets") / "agents"
PAPER, INK, DIM = d.rgb565(0, 0, 0), d.rgb565(255, 255, 255), d.rgb565(128, 128, 128)
PANEL_Y, SCENE_H = 40, 208  # the test art, like the shipped one: a 480x240 panel centred on the screen
TEXT_Y, PANEL_END = PANEL_Y + SCENE_H, PANEL_Y + 240  # screen lines where its text starts and the panel ends


def font16():
    """8x16 font: '?' has its top half set, so any glyph the font lacks shows its fg above its bg."""
    return d.Font(psf2([[0xFF] * 8 + [0] * 8, [0] * 16], 8, 16, {0: "?", 1: " "}))


def pbm(w, rows):
    """Binary PBM of w px wide from rows of bits, given as ints with the leftmost pixel in the top bit."""
    stride = (w + 7) // 8
    return b"P4\n%d %d\n" % (w, len(rows)) + b"".join((r << (stride * 8 - w)).to_bytes(stride, "big") for r in rows)


FULL = (1 << d.W) - 1


def write_art(root, **changes):
    """A small but complete art set for two agents. Scenes: idle is all paper, blocked all ink, working has ink on
    line 10. The working loop is 16x4 px at 8,10 in 3 frames: frame 0 is the still, 1 adds line 12, 2 adds 12 and 13.
    """
    manifest = {
        "panel": {"x": 0, "y": 40, "w": 480, "h": 240},
        "font": {"name": "test", "cell_w": 8, "cell_h": 16},
        "colors": {"paper": [0, 0, 0], "ink": [255, 255, 255], "dim": [128, 128, 128]},
        "scene": {
            "x": 0,
            "y": 0,
            "w": 480,
            "h": SCENE_H,
            "states": {
                "idle": {"image": "idle.pbm"},
                "blocked": {"image": "blocked.pbm"},
                "working": {
                    "image": "working.pbm",
                    "loop": {"file": "loop.pbm", "x": 8, "y": 10, "w": 16, "h": 4, "frames": 3, "frame_ms": 1000},
                },
            },
        },
        "labels": {"idle": "dim", "working": "ink", "blocked": "inverted"},
        "task": {"x": 0, "y": 224, "chars": 20, "cycle_ms": 4000},
        "agents": [
            {"name": "Hermes", "label": {"x": 0, "y": 208, "chars": 6}},
            {"name": "Zeus", "label": {"x": 64, "y": 208, "chars": 4}},
        ],
    }
    for key, value in changes.pop("manifest", {}).items():
        manifest[key] = value
    on = 0xFFFF
    files = {
        "manifest.json": json.dumps(manifest).encode(),
        "idle.pbm": pbm(d.W, [0] * SCENE_H),
        "blocked.pbm": pbm(d.W, [FULL] * SCENE_H),
        "working.pbm": pbm(d.W, [0] * 10 + [FULL] + [0] * (SCENE_H - 11)),
        "loop.pbm": pbm(16, [on, 0, 0, 0] + [on, 0, on, 0] + [on, 0, on, on]),
    }
    files.update(changes)
    for name, data in files.items():
        (root / name).write_bytes(data)
    return root


def line(screen, y):
    return bytes(screen.buf[y * d.W * 2 : (y + 1) * d.W * 2])


def pixel(screen, x, y):
    return bytes(screen.buf[(y * d.W + x) * 2 : (y * d.W + x + 1) * 2])


class ArtTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_shipped_art_loads(self):
        art = d.Art(str(ART), font16())
        self.assertEqual(
            [a[0] for a in art.labels], ["atlas", "daedalus", "iris", "argus", "talos", "ariadne", "janus"]
        )
        self.assertEqual(set(art.scenes), {"idle", "blocked", "working"})
        for lines in art.scenes.values():
            self.assertEqual(len(lines), 208)
            self.assertTrue(all(len(x) == d.W * 2 for x in lines))
        y, frames, _ = art.loop
        self.assertEqual((y, len(frames), len(frames[0])), (23, 12, 185))
        self.assertEqual(frames[0], art.scenes["working"][23:208])  # the loop starts from the still

    def test_set_bits_are_ink_and_clear_bits_paper(self):
        art = d.Art(str(write_art(self.root)), font16())
        self.assertEqual(art.scenes["idle"][0], PAPER * d.W)
        self.assertEqual(art.scenes["blocked"][0], INK * d.W)
        y, frames, ms = art.loop
        self.assertEqual((y, len(frames), ms), (10, 3, 1000))
        self.assertEqual(frames[1][2], PAPER * 8 + INK * 16 + PAPER * (d.W - 24))  # placed at x=8 in the still
        self.assertEqual(frames[0], art.scenes["working"][10:14])

    def test_bad_art_is_rejected(self):
        manifest = json.loads(write_art(self.root).joinpath("manifest.json").read_text())
        scene, loop = manifest["scene"], manifest["scene"]["states"]["working"]["loop"]

        def working(**change):
            states = {**scene["states"], "working": {"image": "working.pbm", "loop": {**loop, **change}}}
            return {"manifest": {"scene": {**scene, "states": states}}}

        cases = {
            "image of the wrong size": {"idle.pbm": pbm(d.W, [0] * (SCENE_H - 1))},
            "truncated image": {"idle.pbm": pbm(d.W, [0] * SCENE_H)[:-1]},
            "plain PBM": {"idle.pbm": b"P1\n1 1\n0\n"},
            "loop of the wrong size": {"loop.pbm": pbm(16, [0] * 11)},
            "loop off the scene": working(y=SCENE_H - 3),
            "loop faster than the frame budget": working(frame_ms=d.TICK_MS - 1),
            "task faster than the frame budget": {"manifest": {"task": {**manifest["task"], "cycle_ms": 0}}},
            "label over the scene": {"manifest": {"agents": [{"name": "Hermes", "label": {"x": 0, "y": 200}}]}},
            "label past the right edge": {"manifest": {"agents": [{"name": "Hermes", "label": {"x": 440, "y": 208}}]}},
            "task below the panel": {"manifest": {"task": {**manifest["task"], "y": 232}}},
            "unknown label colour": {"manifest": {"labels": {**manifest["labels"], "idle": "grey"}}},
            "panel off the screen": {"manifest": {"panel": {**manifest["panel"], "y": 81}}},
            "panel narrower than the screen": {"manifest": {"panel": {**manifest["panel"], "w": 240}}},
            "panel shorter than the scene": {"manifest": {"panel": {**manifest["panel"], "h": 200}}},
            "scene narrower than the panel": {"manifest": {"scene": {**scene, "w": 240}}},
        }
        for why, change in cases.items():
            with self.subTest(why), tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                d.Art(str(write_art(pathlib.Path(tmp), **change)), font16())
        with self.assertRaises(ValueError):
            d.Art(str(write_art(self.root)), d.Font(psf2([[0]], 4, 1, {0: "?"})))  # cell size differs from font


class TaskLineTest(unittest.TestCase):
    def test_name_issue_and_title(self):
        self.assertEqual(d.task_line(("Iris", "working", "X-1", "Fix it"), 60), "IRIS  X-1 Fix it")

    def test_title_without_issue(self):
        self.assertEqual(d.task_line(("Atlas", "unknown", "", "no update"), 60), "ATLAS  no update")

    def test_long_line_is_cut_with_a_tilde(self):
        text = d.task_line(("Iris", "working", "X-1", "word " * 20), 20)
        self.assertEqual(text, "IRIS  X-1 word word~")


class PanelTest(unittest.TestCase):
    WORKING = (("Hermes", "working", "X-1", "fix"),)
    IDLE = (("Hermes", "idle", "", ""), ("Zeus", "idle", "", ""))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.font = font16()
        self.art = d.Art(str(write_art(pathlib.Path(self.tmp.name))), self.font)
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        self.panel = d.Panel(self.screen, self.font, self.art)

    def tearDown(self):
        self.tmp.cleanup()

    def scene_line(self, y):
        return line(self.screen, PANEL_Y + y)

    def test_scene_is_working_then_blocked_then_idle(self):
        cases = [
            ((("Hermes", "working", "", ""), ("Zeus", "offline", "", "")), "working"),
            ((("Apollo", "working", "", ""),), "working"),  # an agent without a label still counts
            ((("Zeus", "error", "", ""),), "blocked"),
            ((("Hermes", "idle", "", ""),), "idle"),  # Zeus is missing from the feed: idle
            ((), "blocked"),  # an empty feed means no data yet, not all idle
        ]
        for agents, state in cases:
            with self.subTest(agents):
                self.panel.draw(agents, 0)
                self.assertEqual(self.panel.state, state)
                self.assertEqual([self.scene_line(y) for y in range(SCENE_H)], self.art.scenes[state])

    def test_first_draw_paints_the_whole_panel(self):
        self.screen.buf[:] = b"\x11" * len(self.screen.buf)
        bands = self.panel.draw(self.IDLE, 0)
        self.assertEqual(bands, [(0, PANEL_Y), (PANEL_END, d.H), (PANEL_Y, TEXT_Y), (TEXT_Y, PANEL_END)])
        self.assertEqual(line(self.screen, 0), PAPER * d.W)  # the screen around the panel is paper
        self.assertEqual(line(self.screen, d.H - 1), PAPER * d.W)

    def test_nothing_repaints_within_a_frame(self):
        self.panel.draw(self.WORKING, 0)
        self.assertEqual(self.panel.draw(self.WORKING, 0.99), [])

    def test_loop_repaints_only_the_lines_that_changed(self):
        self.panel.draw(self.WORKING, 0)
        self.assertEqual(self.panel.draw(self.WORKING, 1.0), [(PANEL_Y + 12, PANEL_Y + 13)])
        self.assertEqual(self.panel.draw(self.WORKING, 2.0), [(PANEL_Y + 13, PANEL_Y + 14)])
        self.assertEqual(self.panel.draw(self.WORKING, 3.0), [(PANEL_Y + 12, PANEL_Y + 14)])  # back to 0
        self.assertEqual(self.scene_line(12), self.art.scenes["working"][12])

    def test_a_late_draw_shows_the_frame_that_is_due(self):
        self.panel.draw(self.WORKING, 0)
        self.panel.draw(self.WORKING, 2.5)  # frame 1 was never drawn
        _, frames, _ = self.art.loop
        self.assertEqual([self.scene_line(y) for y in range(10, 14)], frames[2])

    def test_loop_starts_from_frame_0_when_work_starts(self):
        self.panel.draw(self.IDLE, 0)
        self.panel.draw(self.WORKING, 5.5)
        self.assertEqual([self.scene_line(y) for y in range(SCENE_H)], self.art.scenes["working"])
        self.assertEqual(self.panel.wake, 6.5)

    def test_labels_show_each_agents_state(self):
        self.panel.draw((("Hermes", "working", "", ""), ("Zeus", "offline", "", "")), 0)
        self.assertEqual((pixel(self.screen, 0, TEXT_Y), pixel(self.screen, 0, TEXT_Y + 15)), (INK, PAPER))
        self.assertEqual((pixel(self.screen, 64, TEXT_Y), pixel(self.screen, 64, TEXT_Y + 15)), (PAPER, INK))
        self.panel.draw((("Hermes", "idle", "", ""),), 1)
        self.assertEqual(pixel(self.screen, 0, TEXT_Y), DIM)
        self.assertEqual(pixel(self.screen, 64, TEXT_Y), DIM)  # missing from the feed: idle

    def test_task_line_cycles_through_the_agents_with_a_task(self):
        agents = (("Hermes", "working", "X-1", "fix"), ("Zeus", "idle", "", ""), ("Apollo", "working", "X-2", "go"))
        self.panel.draw(agents, 0)
        self.assertEqual(self.panel.text[1], "HERMES  X-1 fix")
        self.assertEqual(self.panel.draw(agents, 4.0)[-1], (TEXT_Y, PANEL_END))
        self.assertEqual(self.panel.text[1], "APOLLO  X-2 go")
        self.panel.draw(agents, 8.0)
        self.assertEqual(self.panel.text[1], "HERMES  X-1 fix")

    def test_new_feed_starts_the_task_line_from_its_first_agent(self):
        agents = (("Hermes", "working", "X-1", "fix"), ("Zeus", "working", "X-2", "go"))
        self.panel.draw(agents, 0)
        self.panel.draw(agents[::-1], 5.0)
        self.assertEqual(self.panel.text[1], "ZEUS  X-2 go")

    def test_centred_task_line_is_drawn_in_ink(self):
        self.panel.draw(self.WORKING, 0)
        x = (20 - len("HERMES  X-1 fix")) * 8 // 2  # 20 cells wide in the test art
        self.assertEqual(pixel(self.screen, x - 1, TEXT_Y + 16), PAPER)
        self.assertEqual(pixel(self.screen, x, TEXT_Y + 16), INK)

    def test_wake_is_the_next_frame_or_task(self):
        self.panel.draw(self.IDLE, 0)
        self.assertIsNone(self.panel.wake)  # a still scene and at most one task: nothing to wake for
        self.panel.draw(self.WORKING, 0)
        self.assertEqual(self.panel.wake, 1.0)
        stale = (("Hermes", "unknown", "", "no update"), ("Zeus", "unknown", "", "no update"))
        self.panel.draw(stale, 10)
        self.assertEqual(self.panel.wake, 14.0)

    def test_reset_repaints_everything(self):
        self.panel.draw(self.IDLE, 0)
        self.panel.reset()
        self.assertEqual(
            self.panel.draw(self.IDLE, 0), [(0, PANEL_Y), (PANEL_END, d.H), (PANEL_Y, TEXT_Y), (TEXT_Y, PANEL_END)]
        )

    def test_shipped_loop_repaints_only_its_moving_part(self):
        art = d.Art(str(ART), self.font)
        panel = d.Panel(self.screen, self.font, art)
        y, frames, _ = art.loop
        agents = tuple((name.title(), "working", "OLYMPUS-1", "word " * 30) for name, *_ in art.labels)
        panel.draw(agents, 0)
        allowed = (art.y + y, art.y + y + len(frames[0]))
        t = 0.0
        while t < 30:
            t = panel.wake
            for y0, y1 in panel.draw(agents, t):
                self.assertTrue(allowed[0] <= y0 < y1 <= allowed[1] or y0 >= art.text_y, (y0, y1))


class AgentsPageTest(unittest.TestCase):
    AGENTS = (("Hermes", "working", "X-1", "fix"),)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        font = font16()
        self.screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        panel = d.Panel(self.screen, font, d.Art(str(write_art(pathlib.Path(self.tmp.name))), font))
        self.dash = d.Dashboard(self.screen, font, panel)
        pages = d.normalise(
            {"pages": [{"title": "Lab", "items": [{"name": "nas"}]}, {"title": "Agents", "agents": []}]}
        )
        self.dash.set_data([pages[0], ("Agents", (), self.AGENTS)], 0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_agents_page_draws_the_panel_instead_of_rows(self):
        self.dash.draw(0)
        self.dash.swipe((100, 100), (400, 100))
        bands = self.dash.draw(0)
        self.assertEqual(bands, [(0, PANEL_Y), (PANEL_END, d.H), (PANEL_Y, TEXT_Y), (TEXT_Y, PANEL_END)])
        self.assertEqual(self.dash.next_frame(), 1.0)

    def test_back_to_rows_repaints_rows_and_stops_animating(self):
        self.dash.draw(0)
        self.dash.swipe((100, 100), (400, 100))
        self.dash.draw(0)
        self.dash.swipe((100, 100), (400, 100))
        bands = self.dash.draw(1)
        self.assertEqual(len(bands), d.ROWS)
        self.assertIsNone(self.dash.next_frame())
        self.dash.swipe((100, 100), (400, 100))
        self.assertIn((PANEL_Y, TEXT_Y), self.dash.draw(2))  # panel repaints in full

    def test_mark_over_the_panel_is_cleared_when_data_comes_back(self):
        self.dash.swipe((100, 100), (400, 100))
        self.dash.set_error()
        self.dash.draw(0)
        self.dash.set_data(self.dash.pages, 1)
        self.assertIn((0, PANEL_Y), self.dash.draw(1))  # the panel repaints what the mark covered

    def test_without_art_agents_show_as_rows(self):
        dash = d.Dashboard(self.screen, font16())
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
