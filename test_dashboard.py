import http.server
import json
import pathlib
import struct
import threading
import unittest

import dashboard as d

FG, BG = b"\xff\xff", b"\x00\x00"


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

    def test_text_is_clipped_at_right_edge(self):
        s = d.Screen(4, 1, bytearray(8))
        font = d.Font(psf2([[0b1111]], 4, 1, {0: "A"}))
        s.text(0, 0, "AAA", font, FG, BG)
        self.assertEqual(len(s.buf), 8)


class ContractTest(unittest.TestCase):
    def test_mock_file_matches_contract(self):
        doc = json.loads(pathlib.Path(__file__).with_name("mock").joinpath("dashboard.json").read_text())
        pages = d.normalise(doc)
        self.assertEqual([t for t, _ in pages], ["Lab", "Agents", "Printer"])
        self.assertTrue(all(len(item) == 4 for _, items in pages for item in items))

    def test_items_are_coerced_and_progress_clamped(self):
        pages = d.normalise({"pages": [{"title": "P", "items": [{"name": 1, "progress": 1.7}, {}]}]})
        self.assertEqual(pages, [("P", (("1", "", "", 1.0), ("", "", "", None)))])

    def test_rejects_bad_documents(self):
        for bad in (
            {},
            {"pages": []},
            {"pages": "x"},
            {"pages": [{"items": []}]},
            [],
            {"pages": [{"title": "t", "items": [{"progress": "half"}]}]},
        ):
            with self.assertRaises(Exception, msg=bad):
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
    PAGES = [
        ("Lab", (("nas", "up", "ok", None), ("db", "down", "err", None))),
        ("Printer", (("job", "42%", "busy", 0.42),)),
    ]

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
        changed = [("Lab", (("nas", "up", "ok", None), ("db", "up", "ok", None))), self.PAGES[1]]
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
        self.dash.set_data([("Lab", items)], 0)
        self.assertEqual(self.dash.row(d.ROWS - 1), ("+4 more", "", "", None))

    def test_fewer_pages_clamps_current_page(self):
        self.dash.set_data(self.PAGES, 0)
        self.dash.tap(d.W - 1, d.H - 5)
        self.dash.set_data(self.PAGES[:1], 1)
        self.assertEqual(self.dash.page, 0)


if __name__ == "__main__":
    unittest.main()
