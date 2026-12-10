import json
import threading
import unittest

import aggregator as a
import dashboard as d
import music_bridge as mb
import music_page as mp
from test_dashboard import psf2
from test_music_bridge import FakeBus, player
from test_printer_page import GOLD, INK, PAPER, fonts, px

SAMPLE = {
    "state": "playing",
    "host": "hades",
    "player": "Spotify",
    "title": "Lanterns Over the Harbour",
    "artist": "The Example Quartet",
    "album": "Placeholder Sessions, Vol. 2",
    "length": 245,
    "position": 102,
    "cover": "cover.rgb565?1",
    "can_previous": True,
    "can_next": True,
    "can_seek": True,
}
COVER = [b"\x1f\x00" * 200] * 200  # blue
BUTTON = [(mp.BTN_X + k * 120 + 52, mp.BTN_Y + 25) for k in range(3)]  # each button's middle
BAR = (mp.BAR_X + 176, mp.BAR_Y + 3)


def music(**more):
    return mp.parse(SAMPLE | more)


def view():
    return mp.MusicPage(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), *fonts())


def lines(v, y0=0, y1=320):
    return bytes(v.s.buf[y0 * d.W * 2 : y1 * d.W * 2])


class ParseTest(unittest.TestCase):
    def test_values_are_cleaned(self):
        m = mp.parse(
            {"state": "paused", "length": 0, "position": float("nan"), "cover": "../etc/passwd", "can_next": 1}
        )
        self.assertEqual((m.state, m.length, m.position, m.cover, m.can_next), ("paused", None, 0.0, "", False))
        self.assertEqual(mp.parse({"state": "dancing"}).state, "offline")
        self.assertEqual(mp.parse({"state": "playing", "title": None, "cover": None})[3:9:5], ("", ""))
        self.assertEqual(music(position=1e9).position, 245.0)
        self.assertEqual(music(title="t" * 999).title, "t" * 200)
        self.assertEqual(music().cover, "cover.rgb565?1")
        with self.assertRaises(AttributeError):
            mp.parse([])

    def test_cover_rows(self):
        self.assertEqual(len(mp.cover_rows(b"\0" * 80000)), 200)
        with self.assertRaises(ValueError):
            mp.cover_rows(b"\0" * 79999)


class DrawTest(unittest.TestCase):
    def test_a_moving_position_repaints_only_the_time_bar_and_as_a_full_repaint_would(self):
        v, m = view(), music()
        self.assertEqual(v.draw(m, 0.0, COVER, 0.0), [(0, 320)])
        self.assertEqual(px(v.s, 8, 30), b"\x1f\x00")  # the picture's lines are copied in
        self.assertEqual(v.draw(m, 0.0, COVER, 0.5), [])  # 1:42 still, and the fill has not grown a pixel
        done = v.draw(m, 0.0, COVER, 1.0)
        self.assertTrue(done and mp.TIMES[0] <= done[0][0] and done[0][1] <= mp.TIMES[1], done)
        fresh = view()
        fresh.draw(m._replace(position=103.0), 0.0, COVER, 0.0)
        self.assertEqual(lines(v), lines(fresh))
        v.draw(m._replace(title="Next"), 0.0, COVER, 1.0)  # another track: everything again
        self.assertEqual(px(v.s, mp.TEXT_X, 62), INK)

    def test_it_wakes_when_the_time_or_the_bar_changes_next_and_not_while_paused(self):
        v = view()
        v.draw(music(position=102.75), 0.0, None, 0.0)
        self.assertAlmostEqual(v.wake, 0.25)
        v.draw(music(length=10, position=4.0), 0.0, None, 0.0)  # 35.2 px a second: the bar moves first
        self.assertAlmostEqual(v.wake, (141 + 0.5) * 10 / 352 - 4.0)
        v.draw(music(state="paused"), 0.0, None, 0.0)
        self.assertIsNone(v.wake)
        v.draw(music(position=245), 0.0, None, 0.0)  # at the end: the next read brings the next track
        self.assertIsNone(v.wake)

    def test_states(self):
        v = view()
        v.draw(music(), 0.0, COVER, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X, mp.BAR_Y), GOLD)  # the fill
        self.assertEqual(px(v.s, mp.BTN_X + 120, mp.BTN_Y), GOLD)  # the middle button
        v.draw(music(state="paused"), 0.0, COVER, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X, mp.BAR_Y), INK)
        v.draw(music(cover=""), 0.0, COVER, 0.0)
        self.assertNotEqual(px(v.s, 8, 30), b"\x1f\x00")  # the record instead
        v.draw(music(state="stopped"), 0.0, COVER, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X, mp.BAR_Y), PAPER)  # an empty halftone 2 track
        self.assertEqual(px(v.s, mp.BTN_X + 120, mp.BTN_Y), INK)  # off: a dotted frame
        v.draw(music(state="offline"), 0.0, COVER, 0.0)
        self.assertEqual(px(v.s, 74, 8), PAPER)  # no host in the header

    def test_a_character_the_font_lacks_is_a_question_mark(self):
        q, a_ = [0b10000001] * 16, [0b11111111] * 16
        small = d.Font(psf2([q, a_], 8, 16, {0: "?", 1: "A"}))
        big, _, tiny = fonts()
        v = mp.MusicPage(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), big, small, tiny)
        v.draw(music(artist="Aé"), 0.0, None, 0.0)
        self.assertEqual((px(v.s, 223, 130), px(v.s, 230, 130), px(v.s, 231, 130)), (GOLD, GOLD, PAPER))


class TouchTest(unittest.TestCase):
    def test_buttons_send_their_command_and_show_pressed_until_sent_and_150_ms_are_over(self):
        v, m = view(), music()
        self.assertTrue(all(v.grabs(m, b) for b in BUTTON))
        v.hold(m, BUTTON[2], BUTTON[2])
        v.draw(m, 0.0, None, 0.0)
        self.assertEqual(px(v.s, mp.BTN_X + 260, mp.BTN_Y + 2), INK)  # pressed: solid ink
        self.assertEqual(v.release(m, BUTTON[2], BUTTON[2], 1.0), ("next", None))
        v.confirm()
        v.draw(m, 0.0, None, 1.1)
        self.assertEqual(px(v.s, mp.BTN_X + 260, mp.BTN_Y + 2), INK)
        self.assertAlmostEqual(v.wake, 1.15)
        v.draw(m, 0.0, None, 1.15)
        self.assertEqual(px(v.s, mp.BTN_X + 260, mp.BTN_Y + 2), PAPER)  # back to its frame
        self.assertEqual(v.release(m, BUTTON[0], BUTTON[0], 2.0), ("previous", None))
        self.assertEqual(v.release(m, BUTTON[1], (BUTTON[1][0], 150), 2.0), None)  # let go off the button

    def test_off_buttons_do_nothing_and_do_not_hold_a_swipe(self):
        v, m = view(), music(can_previous=False)
        self.assertFalse(v.grabs(m, BUTTON[0]))
        self.assertIsNone(v.release(m, BUTTON[0], BUTTON[0], 0.0))
        stopped = music(state="stopped")
        self.assertFalse(any(v.grabs(stopped, b) or v.release(stopped, b, b, 0.0) for b in BUTTON))
        self.assertTrue(v.grabs(m, (mp.BTN_X - 8, mp.BTN_Y - 8)))  # the margin around the first button
        self.assertFalse(v.grabs(m, (mp.BTN_X + 52, 120)))

    def test_the_bar_seeks_where_it_is_let_go_and_the_knob_follows_the_finger(self):
        v, m = view(), music()
        self.assertEqual(v.release(m, BAR, BAR, 0.0), ("seek", 122.5))
        v.confirm()
        v.hold(m, BAR, (mp.BAR_X + 352 + 30, 300))
        v.draw(m, 0.0, None, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X + 351, mp.BAR_Y), GOLD)  # dragged to the end
        self.assertIsNone(v.wake)  # nothing moves under the finger
        self.assertEqual(v.release(m, BAR, (0, 300), 0.0), ("seek", 0.0))
        v.draw(m, 0.0, None, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X + 4, mp.BAR_Y), PAPER)  # the knob waits where it was let go...
        v.confirm()
        v.draw(m, 0.0, None, 0.0)
        self.assertEqual(px(v.s, mp.BAR_X + 4, mp.BAR_Y), GOLD)  # ...until the seek is sent
        for nope in (music(can_seek=False), music(length=None), music(state="stopped")):
            self.assertFalse(v.grabs(nope, BAR))


class DashboardTest(unittest.TestCase):
    def dash(self):
        dash = d.Dashboard(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), fonts()[0], music=view())
        doc = {"pages": [{"title": "Lab", "items": []}, {"title": "Music", "music": SAMPLE}]}
        dash.set_data(d.normalise(doc), 10.0)
        dash.page = 1
        return dash

    def test_seven_pages_and_a_music_page(self):
        doc = {"pages": [{"title": str(k), "items": []} for k in range(7)] + [{"title": "M", "music": SAMPLE}]}
        self.assertEqual(len(d.normalise(doc)), 7)
        self.assertIsInstance(d.normalise({"pages": [{"title": "M", "music": SAMPLE}]})[0][2], mp.Music)

    def test_a_press_on_a_button_is_its_command_never_a_swipe(self):
        dash = self.dash()
        dash.press(BUTTON[1], (BUTTON[1][0] - 100, BUTTON[1][1]), 0.0)  # starts on play/pause, ends far left
        self.assertEqual((dash.page, dash.command), (1, None))
        dash.press(BUTTON[1], BUTTON[1], 0.0)
        self.assertEqual((dash.page, dash.command), (1, ("play-pause", None)))
        self.assertEqual(
            dash.command_url("http://127.0.0.1:8080/dashboard.json"), "http://127.0.0.1:8080/music/play-pause"
        )
        dash.sent()
        dash.press(BAR, (300, 250), 0.0)
        self.assertEqual(dash.command_url("http://p/dashboard.json"), "http://p/music/seek?to=164.261")
        dash.press((300, 100), (100, 100), 0.0)  # a swipe on the title changes the page
        self.assertEqual(dash.page, 0)

    def test_the_pages_own_reads_win_over_the_feeds_until_it_is_left(self):
        dash = self.dash()
        self.assertEqual(dash.music()[1], 10.0)
        self.assertEqual(dash.music_url("http://p/dashboard.json"), "http://p/music.json")
        dash.set_music(json.dumps(SAMPLE | {"state": "paused"}).encode(), 11.0)
        dash.set_data(d.normalise({"pages": [{"title": "L", "items": []}, {"title": "M", "music": SAMPLE}]}), 12.0)
        self.assertEqual(dash.music()[0].state, "paused")
        self.assertEqual(dash.cover_url("http://p/dashboard.json"), ("cover.rgb565?1", "http://p/cover.rgb565?1"))
        dash.set_cover("cover.rgb565?1", b"\0" * 80000)
        self.assertIsNone(dash.cover_url("http://p/dashboard.json"))
        dash.draw(12.0)
        dash.page = 0
        dash.draw(12.0)
        self.assertIsNone(dash.music_url("http://p/dashboard.json"))
        dash.page = 1
        self.assertEqual(dash.music()[0].state, "playing")  # back on the page: the feed until the page reads again

    def test_a_held_press_shows_on_the_page(self):
        dash = self.dash()
        dash.hold(BUTTON[2], BUTTON[2], 0.0)
        dash.draw(0.0)
        self.assertEqual(px(dash.music_view.s, mp.BTN_X + 260, mp.BTN_Y + 2), INK)
        dash.let_go()  # its release was lost
        dash.draw(0.0)
        self.assertEqual(px(dash.music_view.s, mp.BTN_X + 260, mp.BTN_Y + 2), PAPER)


class TouchHeldTest(unittest.TestCase):
    def test_a_press_in_progress_has_a_start_and_where_it_is_now(self):
        t = d.Touch((0, 4000, 0, 4000, 0), 480, 320)
        t.feed(d.EV_KEY, d.BTN_TOUCH, 1)
        for k, x in enumerate((100, 1000, 1000, 1000, 2000, 2000, 2000)):
            if k < 4:
                self.assertIsNone(t.held())  # under four samples
            t.feed(d.EV_ABS, d.ABS_X, x)
            t.feed(d.EV_ABS, d.ABS_Y, 2000)
            t.feed(d.EV_SYN, d.SYN_REPORT, 0)
        self.assertEqual(t.held(), ((120, 160), (240, 160)))
        t.feed(d.EV_KEY, d.BTN_TOUCH, 0)
        self.assertIsNone(t.held())


class EndToEndTest(unittest.TestCase):
    def test_a_press_on_the_pi_reaches_the_player_on_hades(self):
        bus = FakeBus(spotify=player(title="Lanterns"))
        settle, mb.SETTLE = mb.SETTLE, (1, 0)
        bridge = mb.make_server("127.0.0.1", 0, mb.Bridge(bus), "t" * 20)
        call = a.music_bridge(f"http://127.0.0.1:{bridge.server_address[1]}", "t" * 20)
        music = a.Music(call, "hades")
        feed = {"body": b"{}", "music_bridge": music}
        agg = a.make_server("127.0.0.1", 0, feed)
        for srv in (bridge, agg):
            threading.Thread(target=srv.serve_forever, daemon=True).start()
        a.music_refresh(feed, [], music)
        url = f"http://127.0.0.1:{agg.server_address[1]}/dashboard.json"
        try:
            dash = d.Dashboard(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), fonts()[0], music=view())
            dash.set_data(d.normalise(json.loads(d.fetch(url, 2))), 0.0)
            dash.page = 1
            self.assertEqual(dash.music()[0][:4], ("playing", "hades", "Spotify", "Lanterns"))
            dash.press(BUTTON[1], BUTTON[1], 0.0)
            dash.set_music(d.fetch(dash.command_url(url), 5, method="POST"), 0.0)
            self.assertEqual(bus.calls, [("spotify", "PlayPause")])
            self.assertEqual(dash.music()[0].state, "paused")
            dash.set_music(d.fetch(dash.music_url(url), 2), 0.0)
            self.assertEqual(dash.music()[0].state, "paused")
        finally:
            mb.SETTLE = settle
            for srv in (bridge, agg):
                srv.shutdown()
                srv.server_close()


if __name__ == "__main__":
    unittest.main()
