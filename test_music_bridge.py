import http.client
import importlib.util
import io
import json
import os
import pathlib
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

import music_bridge as mb

MPRIS = "org.mpris.MediaPlayer2"
WEBP = bytes.fromhex(  # 40x40 green, lossless, made by Pillow
    "5249464622000000574542505650384c150000002f27c0090007d0ff88fe078084f0ffbc1ad1ffd40000"
)


def wrap(v):
    """v as busctl --json=short shows it: every value as {"type": ..., "data": ...}."""
    if isinstance(v, dict):
        return {"type": "a{sv}", "data": {k: wrap(x) for k, x in v.items()}}
    return {"type": "s", "data": v}  # the bridge never looks at the type


def player(status="Playing", title="Song", artist=("Ann", "Bo"), length=200_000_000, track="/t/1", art="", **more):
    meta = {"mpris:trackid": track, "xesam:title": title, "xesam:artist": list(artist), "xesam:album": "LP"}
    meta |= {"mpris:length": length} if length is not None else {}
    meta |= {"mpris:artUrl": art} if art else {}
    props = {"PlaybackStatus": status, "Metadata": meta, "Position": 50_500_000}
    return props | {"CanGoNext": True, "CanGoPrevious": False, "CanSeek": True} | more


class FakeBus:
    """busctl for a session bus with these players (bus name suffix -> Player properties); logs the methods called."""

    def __init__(self, **players):
        self.players = {f"{MPRIS}.{k}": v for k, v in players.items()}
        self.calls, self.waits = [], {}

    def __call__(self, *args, wait=3):
        _, name, _, _, method, *rest = args
        self.waits[method] = wait
        if method == "ListNames":
            return {"type": "as", "data": [["org.freedesktop.DBus", ":1.4", f"{MPRIS}.playerctld", *self.players]]}
        if name not in self.players:
            raise subprocess.CalledProcessError(1, "busctl")
        if method == "GetAll":
            return {"type": "a{sv}", "data": [{k: wrap(v) for k, v in self.players[name].items()}]}
        if method == "Get":
            return {"type": "v", "data": [{"type": "s", "data": name.rsplit(".", 1)[1].title()}]}
        self.calls.append((name.rsplit(".", 1)[1], method, *rest))
        p = self.players[name]
        if method == "PlayPause":
            p["PlaybackStatus"] = "Paused" if p["PlaybackStatus"] == "Playing" else "Playing"
        return None


class ChoiceTest(unittest.TestCase):
    def test_the_player_that_plays_shows_and_keeps_showing_while_it_plays(self):
        bus = FakeBus(a=player("Paused", "Paused one"), b=player(title="Playing one"))
        bridge = mb.Bridge(bus)
        self.assertEqual(bridge.now()["title"], "Playing one")
        bus.players[f"{MPRIS}.a"]["PlaybackStatus"] = "Playing"
        self.assertEqual(bridge.now()["title"], "Playing one")  # the one that played last, though a sorts first
        bus.players[f"{MPRIS}.b"]["PlaybackStatus"] = "Paused"
        self.assertEqual(bridge.now()["title"], "Paused one")  # now the only one playing
        bus.players[f"{MPRIS}.a"]["PlaybackStatus"] = "Paused"
        self.assertEqual(bridge.now()["title"], "Paused one")  # both paused: the last one shown stays

    def test_without_a_loaded_track_nothing_plays(self):
        bus = FakeBus(
            a=player("Stopped"), b=player("Paused", title="", track="/org/mpris/MediaPlayer2/TrackList/NoTrack")
        )
        self.assertEqual(mb.Bridge(bus).now(), {"state": "stopped"})
        self.assertEqual(mb.Bridge(FakeBus()).now(), {"state": "stopped"})

    def test_a_player_that_does_not_answer_is_skipped(self):
        bus = FakeBus(b=player(title="Fine"))
        bus.players = {f"{MPRIS}.a": None} | bus.players  # GetAll on it fails as busctl would

        def flaky(*args, wait=3):
            if f"{MPRIS}.a" in args and "GetAll" in args:
                raise subprocess.TimeoutExpired("busctl", wait)
            return bus(*args, wait=wait)

        self.assertEqual(mb.Bridge(flaky).now()["title"], "Fine")
        self.assertEqual(bus.waits["GetAll"], 1)  # a hung player costs 1 s, under the aggregator's 3 s

    def test_busctl_takes_every_argument_as_a_value(self):
        with mock.patch.object(mb.subprocess, "run") as run:
            run.return_value.stdout = b""
            self.assertIsNone(mb.busctl("call", "n", "/p", "i", "Seek", "x", "-5000000", wait=1))
        self.assertEqual(
            run.call_args.args[0],
            ("busctl", "--user", "--json=short", "--", "call", "n", "/p", "i", "Seek", "x", "-5000000"),
        )
        self.assertEqual(run.call_args.kwargs["timeout"], 1)


class NowTest(unittest.TestCase):
    def test_fields(self):
        now = mb.Bridge(FakeBus(spotify=player(art="file:///a.png"))).now()
        self.assertEqual(now["state"], "playing")
        self.assertEqual(
            (now["player"], now["title"], now["artist"], now["album"]), ("Spotify", "Song", "Ann, Bo", "LP")
        )
        self.assertEqual((now["length"], now["position"]), (200.0, 50.5))
        self.assertEqual((now["can_previous"], now["can_next"], now["can_seek"]), (False, True, True))
        self.assertRegex(now["cover"], "^[0-9a-f]{16}$")
        other = mb.Bridge(FakeBus(spotify=player(art="file:///b.png"))).now()["cover"]
        self.assertNotEqual(other, now["cover"])

    def test_without_a_length_there_is_no_seeking_and_without_a_picture_no_cover(self):
        now = mb.Bridge(FakeBus(x=player(length=None, Position="odd"))).now()
        self.assertEqual((now["length"], now["position"], now["can_seek"], now["cover"]), (None, None, False, None))


class CommandTest(unittest.TestCase):
    def setUp(self):
        self.settle, mb.SETTLE = mb.SETTLE, (3, 0)

    def tearDown(self):
        mb.SETTLE = self.settle

    def test_buttons_go_to_the_shown_player_and_the_answer_shows_their_effect(self):
        bus = FakeBus(a=player("Paused"), b=player())
        bridge = mb.Bridge(bus)
        self.assertEqual(bridge.command("play-pause")["state"], "paused")
        self.assertEqual(bus.calls, [("b", "PlayPause")])
        bridge.command("next")
        bridge.command("previous")
        self.assertEqual(bus.calls[1:], [("b", "Next"), ("b", "Previous")])

    def test_seek_sets_the_position_of_the_track_or_seeks_by_the_difference_without_one(self):
        bus = FakeBus(a=player())
        mb.Bridge(bus).command("seek", 12.25)
        bus.players[f"{MPRIS}.a"]["Metadata"].pop("mpris:trackid")
        mb.Bridge(bus).command("seek", 10.0)
        self.assertEqual(bus.calls, [("a", "SetPosition", "ox", "/t/1", "12250000"), ("a", "Seek", "x", "-40500000")])

    def test_nothing_to_command(self):
        self.assertIsNone(mb.Bridge(FakeBus()).command("next"))


class CoverTest(unittest.TestCase):
    def test_only_pictures_are_served(self):
        with tempfile.TemporaryDirectory() as tmp:
            png, secret = pathlib.Path(tmp, "a b.png"), pathlib.Path(tmp, "secret")
            png.write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 10)
            secret.write_bytes(b"not a picture")
            self.assertEqual(mb.Bridge(FakeBus(a=player(art=png.as_uri()))).cover(), png.read_bytes())
            self.assertIsNone(mb.Bridge(FakeBus(a=player(art=secret.as_uri()))).cover())
        self.assertIsNone(mb.Bridge(FakeBus(a=player(art="data:image/png;base64,AA=="))).cover())
        self.assertIsNone(mb.Bridge(FakeBus()).cover())

    def test_webp_is_a_picture_but_other_riff_files_and_fifos_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            webp, wav, fifo = (pathlib.Path(tmp, n) for n in ("a.webp", "a.wav", "fifo"))
            webp.write_bytes(WEBP)
            wav.write_bytes(b"RIFF\x10\0\0\0WAVEfmt " + b"x" * 8)
            os.mkfifo(fifo)
            with mock.patch.object(mb, "_jpeg", lambda data: b"JPEG of " + data):
                self.assertEqual(mb.Bridge(FakeBus(a=player(art=webp.as_uri()))).cover(), b"JPEG of " + WEBP)
            self.assertIsNone(mb.Bridge(FakeBus(a=player(art=wav.as_uri()))).cover())
            self.assertIsNone(mb.Bridge(FakeBus(a=player(art=fifo.as_uri()))).cover())  # returns, does not block

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow")
    def test_a_webp_goes_out_as_the_same_picture_in_jpeg(self):
        from PIL import Image

        img = Image.open(io.BytesIO(mb._jpeg(WEBP)))
        self.assertEqual((img.format, img.size), ("JPEG", (40, 40)))
        self.assertTrue(all(abs(v - w) < 8 for v, w in zip(img.getpixel((20, 20)), (0, 255, 0))))
        wide = io.BytesIO()
        Image.new("RGB", (1600, 400), (0, 0, 255)).save(wide, "WEBP")
        self.assertEqual(Image.open(io.BytesIO(mb._jpeg(wide.getvalue()))).size, (800, 200))  # shrunk, same shape
        too_big = bytearray(WEBP)
        too_big[21:25] = (4999 | 4999 << 14).to_bytes(4, "little")  # the header says 5000x5000
        with self.assertRaisesRegex(ValueError, "5000x5000"):
            mb._jpeg(bytes(too_big))

    def test_without_pillow_a_webp_goes_out_as_it_is(self):
        with mock.patch.dict(sys.modules, {"PIL": None}):  # import PIL fails
            self.assertEqual(mb._jpeg(WEBP), WEBP)

    def test_a_file_rewritten_for_the_next_track_is_a_new_cover(self):
        with tempfile.TemporaryDirectory() as tmp:
            art = pathlib.Path(tmp, "art.png")
            art.write_bytes(b"\x89PNG\r\n\x1a\nfirst")
            bridge = mb.Bridge(FakeBus(a=player(art=art.as_uri())))
            first = bridge.now()["cover"]
            art.write_bytes(b"\x89PNG\r\n\x1a\nthe second")
            self.assertNotEqual(bridge.now()["cover"], first)
            self.assertEqual(bridge.now()["cover"], bridge.now()["cover"])


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.bus = FakeBus(a=player())
        self.srv = mb.make_server("127.0.0.1", 0, mb.Bridge(self.bus), "s3cret-s3cret-s3cret")
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.settle, mb.SETTLE = mb.SETTLE, (1, 0)

    def tearDown(self):
        mb.SETTLE = self.settle
        self.srv.shutdown()
        self.srv.server_close()

    def ask(self, method, path, token="s3cret-s3cret-s3cret"):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=2)
        conn.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
        reply = conn.getresponse()
        body = reply.read()
        conn.close()
        return reply.status, body

    def test_every_request_needs_the_token(self):
        for method, path in (("GET", "/now"), ("GET", "/cover"), ("POST", "/next")):
            self.assertEqual(self.ask(method, path, None)[0], 401)
            self.assertEqual(self.ask(method, path, "s3cret-s3cret-s3cre")[0], 401)
        self.assertEqual(self.bus.calls, [])

    def test_requests(self):
        status, body = self.ask("GET", "/now")
        self.assertEqual((status, json.loads(body)["title"]), (200, "Song"))
        self.assertEqual(self.ask("GET", "/cover")[0], 404)
        self.assertEqual(json.loads(self.ask("POST", "/play-pause")[1])["state"], "paused")
        self.assertEqual(self.ask("POST", "/seek?to=3.5")[0], 200)
        for bad in ("/seek", "/seek?to=x", "/seek?to=-1", "/seek?to=nan"):
            self.assertEqual(self.ask("POST", bad)[0], 400, bad)
        self.assertEqual(self.ask("POST", "/quit")[0], 404)
        self.assertEqual(self.ask("GET", "/other")[0], 404)
        self.assertEqual(self.bus.calls, [("a", "PlayPause"), ("a", "SetPosition", "ox", "/t/1", "3500000")])
        self.bus.players.clear()
        self.assertEqual(self.ask("POST", "/next")[0], 409)

    def test_a_connection_that_sends_nothing_does_not_hold_the_bridge(self):
        idle = socket.create_connection(("127.0.0.1", self.srv.server_address[1]))
        try:
            start = time.monotonic()
            self.assertEqual(self.ask("GET", "/now")[0], 200)
            self.assertLess(time.monotonic() - start, 1)
        finally:
            idle.close()

    def test_a_failing_bus_is_a_502(self):
        self.bus.players = None  # ListNames then fails
        self.assertEqual(self.ask("GET", "/now")[0], 502)


class TokenTest(unittest.TestCase):
    def test_made_once_readable_by_the_user_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "music-bridge", "token")
            first = mb.token(path)
            self.assertGreaterEqual(len(first), 40)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            self.assertEqual(mb.token(path), first)


if __name__ == "__main__":
    unittest.main()
