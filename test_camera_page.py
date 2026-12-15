import http.server
import importlib.util
import json
import threading
import unittest

import aggregator as a
import camera_page as cp
import dashboard as d
from test_aggregator import jpeg
from test_printer_page import GOLD, INK, PAPER, fonts, px

LIVE = {"name": "studio", "state": "live", "frame": "frame.rgb565"}
FRAME = (b"\x1f\x00" * cp.PIC_W) * cp.PIC_H  # blue
NOON = 1796900400.0  # Unix time of 2026-12-10 12:00:00 UTC
BEAT = (cp.BEAT_X + 3, cp.BEAT_Y + 3)  # inside the beat: gold while filled, paper while only its outline is


def cam(**more):
    return cp.parse(LIVE | more)


def frame(colour=b"\x1f\x00", lines=range(cp.PIC_H)):
    """FRAME with the given lines in colour."""
    rows = [colour * cp.PIC_W if k in lines else b"\x1f\x00" * cp.PIC_W for k in range(cp.PIC_H)]
    return b"".join(rows)


def view():
    return cp.CameraPage(d.Screen(d.W, d.H, bytearray(d.W * d.H * 2)), *fonts(), wall=lambda: NOON)


class ParseTest(unittest.TestCase):
    def test_values_are_cleaned(self):
        self.assertEqual(cam(), ("studio", "live", "frame.rgb565"))
        self.assertEqual(cp.parse({"state": "sleeping", "frame": "../etc/passwd"}), ("camera", "offline", ""))
        self.assertEqual(cam(name="n" * 99).name, "n" * 40)
        self.assertEqual(cam(state="no login").state, "no login")
        with self.assertRaises(AttributeError):
            cp.parse([])

    def test_frames_must_be_the_picture_area(self):
        self.assertEqual(len(cp.frame_rows(FRAME)), cp.PIC_H)
        with self.assertRaises(ValueError):
            cp.frame_rows(FRAME[:-2])


class StateTest(unittest.TestCase):
    def test_starting_until_the_first_frame_then_live_then_no_picture_after_3_s(self):
        v = view()
        self.assertEqual(v.state(cam(), 0.0, 10.0), "starting")
        v.take(FRAME, 10.0)
        self.assertEqual(v.state(cam(), 0.0, 12.9), "live")
        self.assertEqual(v.state(cam(), 0.0, 13.0), "no picture")
        v.reset()  # the page was left: nothing of this visit comes back
        self.assertEqual(v.state(cam(), 0.0, 13.0), "starting")

    def test_the_feed_takes_the_picture_away_at_once_and_a_later_frame_brings_it_back(self):
        v = view()
        v.take(FRAME, 10.0)
        self.assertEqual(v.state(cam(state="offline"), 10.5, 11.0), "offline")  # the frame came before the news
        v.take(frame(b"\x00\xf8"), 11.0)
        self.assertEqual(v.state(cam(state="offline"), 10.5, 11.0), "live")  # one came after it: the camera is back
        self.assertEqual(v.state(cam(state="denied"), 12.0, 12.5), "denied")
        self.assertEqual(v.state(cam(state="no login"), 0.0, 11.0), "no login")  # no key: never live

    def test_the_rate_counts_the_frames_of_the_last_5_s_and_the_same_frame_twice_is_one(self):
        v = view()
        v.opened = 0.0
        for k in range(14):
            v.take(frame(bytes([k, 0])), 0.5 * k)
        v.take(frame(bytes([13, 0])), 7.0)  # the aggregator served the last one again
        self.assertEqual(v.rate(6.5), 2.0)
        self.assertAlmostEqual(v.rate(9.5), 3 / 4.5)  # frames stopped: the rate falls
        early = view()
        early.opened = 0.0
        early.take(FRAME, 0.5)
        self.assertEqual(early.rate(0.6), 1.0)  # one frame: over the time the page was shown, 1 s at least
        for k in range(1, 8):
            early.take(frame(bytes([k, 0])), 0.5 + k / 1.5)
        self.assertAlmostEqual(early.rate(0.5 + 7 / 1.5), 1.5)  # not 8 frames in 5 s


class DrawTest(unittest.TestCase):
    def test_states_look_as_designed(self):
        v = view()
        self.assertEqual(v.draw(cam(), 0.0, 10.0), [(0, 320)])
        self.assertEqual(px(v.s, 8, 3), GOLD)  # the tag
        self.assertEqual(px(v.s, cp.CAM_X + 6, cp.SPRITE_Y + 19), INK)  # the camera, solid while starting
        self.assertEqual(px(v.s, cp.PIC_X + 12, cp.PIC_Y + 12), INK)  # a viewfinder corner
        v.draw(cam(state="offline"), 0.0, 10.0)
        self.assertEqual(px(v.s, cp.CAM_X + 6, cp.SPRITE_Y + 19), PAPER)  # dotted, in the screen's phase: off
        self.assertEqual(px(v.s, cp.CAM_X + 5, cp.SPRITE_Y + 19), INK)

    def test_a_frame_paints_the_picture_and_the_next_only_its_changed_lines_and_the_footer(self):
        v = view()
        v.take(FRAME, 10.0)
        self.assertEqual(v.draw(cam(), 0.0, 10.0), [(0, 320)])
        self.assertEqual(px(v.s, 100, cp.PIC_Y), b"\x1f\x00")
        self.assertEqual(px(v.s, *BEAT), GOLD)
        self.assertEqual(v.draw(cam(), 0.0, 10.2), [])  # nothing new
        v.take(frame(b"\x00\xf8", range(10, 20)), 10.5)
        done = v.draw(cam(), 0.0, 10.5)
        self.assertEqual(done[0], (cp.PIC_Y + 10, cp.PIC_Y + 20))
        self.assertTrue(len(done) == 2 and cp.FOOT[0] <= done[1][0] < done[1][1] <= cp.FOOT[1], done)
        self.assertEqual(px(v.s, 100, cp.PIC_Y + 10), b"\x00\xf8")
        self.assertEqual(px(v.s, *BEAT), PAPER)  # the beat flipped to its outline
        fresh = view()
        fresh.take(frame(b"\x00\xf8", range(10, 20)), 10.5)
        fresh.beat, fresh.times, fresh.opened = v.beat, v.times, v.opened
        fresh.draw(cam(), 0.0, 10.5)
        self.assertEqual(bytes(v.s.buf), bytes(fresh.s.buf))  # as a whole repaint draws it

    def test_frames_that_stop_give_no_picture_with_the_last_frame_time(self):
        v = view()
        v.take(FRAME, 10.0)
        v.draw(cam(), 0.0, 10.0)
        self.assertTrue(v.draw(cam(), 0.0, 13.0))
        self.assertEqual(px(v.s, 100, cp.PIC_Y + 100), PAPER)  # the picture is gone
        self.assertEqual(v.shown, ("studio", "no picture", v.at))  # with "last frame HH:MM:SS"
        self.assertRegex(v.at, r"^\d\d:\d\d:\d\d$")


class DashboardTest(unittest.TestCase):
    def dash(self):
        screen = d.Screen(d.W, d.H, bytearray(d.W * d.H * 2))
        page = cp.CameraPage(screen, *fonts(), wall=lambda: NOON)
        dash = d.Dashboard(screen, fonts()[0], camera=page)
        dash.set_data(d.normalise({"pages": [{"title": "Lab", "items": []}, {"title": "Camera", "camera": LIVE}]}), 0)
        return dash

    def test_seven_pages_and_the_camera_page(self):
        doc = {"pages": [{"title": str(k), "items": []} for k in range(6)] + [{"title": "C", "camera": LIVE}]}
        self.assertIsInstance(d.normalise(doc)[6][2], cp.Camera)

    def test_frames_are_fetched_only_while_the_page_is_shown_and_its_camera_has_a_key(self):
        dash = self.dash()
        self.assertIsNone(dash.camera_url("http://p/dashboard.json"))
        dash.page = 1
        self.assertIsNone(dash.agents())
        self.assertEqual(dash.camera_url("http://p/dashboard.json"), "http://p/frame.rgb565")
        dash.set_camera(FRAME, 1.0)
        dash.set_camera(b"broken", 1.2)  # kept the last
        dash.draw(1.2)
        self.assertEqual(px(dash.s, 100, cp.PIC_Y + 1), b"\x1f\x00")
        dash.page = 0
        dash.draw(2.0)
        dash.page = 1
        self.assertEqual(dash.camera_view.state(dash.camera(), 0, 2.0), "starting")  # not the last visit's frame
        dash.set_data(d.normalise({"pages": [{"title": "C", "camera": LIVE | {"state": "no login"}}]}), 3.0)
        self.assertIsNone(dash.camera_url("http://p/dashboard.json"))


class FakeThingino:
    """A Thingino camera on a local port, like the studio's: /x/ch1.jpg for the API key `k/+=` as the token parameter,
    401 otherwise, also for the key in an X-API-Key header, which its build does not pass on."""

    def __init__(self, data):
        self.paths, fake = [], self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fake.paths.append(self.path)
                good = self.path == "/x/ch1.jpg?token=k%2F%2B%3D"
                body = data if good else b'{"error":"Authentication required"}'
                self.send_response(200 if good else 401)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def camera(cam, key="k/+="):
    """The Camera page's camera for the fake one, with key."""
    out = a.Camera(a.CAMERA_PAGE)
    out.url = a.thingino_url(cam.url + "/", key)
    return out


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow, like the camera")
class AggregatorTest(unittest.TestCase):
    def test_the_state_follows_the_last_snapshot(self):
        cam = FakeThingino(jpeg(640, 360))
        good, bad = camera(cam), camera(cam, "wrong")
        try:
            self.assertEqual(a.camera_state(camera(cam, "")), "no login")
            self.assertEqual(a.camera_state(good), "live")  # before the first snapshot
            for c in (good, bad):
                c.frame()
                c.grab()
            self.assertEqual((a.camera_state(good), a.camera_state(bad)), ("live", "denied"))
            self.assertEqual(len(good.frame()), 480 * 270 * 2)
            self.assertEqual(cam.paths, ["/x/ch1.jpg?token=k%2F%2B%3D", "/x/ch1.jpg?token=wrong"])
            self.assertNotIn("wrong", str(bad.error))  # the error is logged: the key must not be in it
            cam.close()
            good.frame()
            good.grab()
            self.assertEqual(a.camera_state(good), "offline")
        finally:
            cam.close()

    def test_a_snapshot_that_does_not_decode_is_live_without_a_frame(self):
        cam = FakeThingino(b"not a jpeg")
        c = camera(cam)
        try:
            c.frame()
            c.grab()
            self.assertEqual((a.camera_state(c), c.frame()), ("live", None))  # the Pi says the frames stopped
        finally:
            cam.close()

    def test_the_page_is_published_after_the_others_and_only_when_it_changes(self):
        feed, c = {"music": {"title": "Music", "music": {}}}, a.Camera(a.CAMERA_PAGE)
        c.url = a.thingino_url("http://cam", "k")
        a.camera_refresh(feed, [], c, "studio")
        body = feed["body"]
        self.assertEqual(json.loads(body)["pages"][-1], {"title": "Camera", "camera": LIVE})
        a.camera_refresh(feed, [], c, "studio")
        self.assertIs(feed["body"], body)
        c.error = PermissionError("401")
        a.camera_refresh(feed, [], c, "studio")
        self.assertEqual(json.loads(feed["body"])["pages"][-1]["camera"]["state"], "denied")

    def test_the_pi_gets_the_frames_from_the_aggregator(self):
        cam = FakeThingino(jpeg(640, 360))
        c = camera(cam)
        agg = a.make_server("127.0.0.1", 0, {"body": b"{}", "camera_view": c})
        threading.Thread(target=agg.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{agg.server_address[1]}/frame.rgb565"
        try:
            with self.assertRaises(ValueError):
                d.fetch(url, 2)  # 503: no frame yet, one is grabbed now
            c.grab()
            self.assertEqual(len(cp.frame_rows(d.fetch(url, 2, d.MAX_FRAME))), cp.PIC_H)
        finally:
            agg.shutdown()
            agg.server_close()
            cam.close()


if __name__ == "__main__":
    unittest.main()
