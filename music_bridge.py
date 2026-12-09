#!/usr/bin/env python3
"""The music bridge: what plays on this computer, for the Pi dashboard's Music page (README: Music page).

It runs on the computer that plays (hades), as a user service (deploy/music-bridge.nix). It reads the MPRIS media
players on the user's session bus through systemd's busctl, and passes on four commands to the player it shows; it
does nothing else. Standard library, plus Pillow when there is one, to send WebP pictures as JPEG.

Every request needs the token in MUSIC_BRIDGE_TOKEN_FILE (~/.config/music-bridge/token unless set) as a Bearer; the
file is made, mode 600, on the first start. MUSIC_BRIDGE_LISTEN is the address and port (0.0.0.0:8765).

GET /now      what plays: {"state": "playing" | "paused" | "stopped", "player", "title", "artist", "album",
              "length", "position" (seconds, null when unknown), "cover" (an id that changes with the picture, or
              null), "can_previous", "can_next", "can_seek"}
GET /cover    the picture of what plays, as the player gives it (a JPEG, PNG or GIF; a WebP goes out as a JPEG when
              Pillow is there, since the Pi B+ cannot decode WebP), 404 without one
POST /previous, /play-pause, /next, /seek?to=<seconds>   the command to the shown player, then answers as GET /now;
              409 when nothing is loaded
"""

import hashlib
import hmac
import http.server
import importlib.util
import io
import json
import math
import os
import secrets
import stat
import subprocess
import sys
import time
import urllib.parse
import urllib.request

MPRIS, PATH, PLAYER = "org.mpris.MediaPlayer2", "/org/mpris/MediaPlayer2", "org.mpris.MediaPlayer2.Player"
SKIP = {f"{MPRIS}.playerctld"}  # a proxy of the other players: they would show twice
COMMANDS = {"previous": "Previous", "play-pause": "PlayPause", "next": "Next"}
MAX_COVER = 8 << 20  # bytes
IMAGES = (b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n", b"GIF8")  # and WebP: only pictures are ever served
SETTLE = (10, 0.05)  # after a command: up to 10 reads 50 ms apart until the player shows it


def busctl(*args, wait=3):
    """busctl --user --json=short args -> the parsed reply, or None for a call without one; raises after wait s.
    args come after "--", so a negative number is a value, not an option."""
    out = subprocess.run(
        ("busctl", "--user", "--json=short", "--", *args), capture_output=True, timeout=wait, check=True
    )
    return json.loads(out.stdout) if out.stdout.strip() else None


def _picture(data):
    return data.startswith(IMAGES) or data[:4] == b"RIFF" and data[8:12] == b"WEBP"


def _jpeg(webp):
    """A WebP picture -> the same picture as a JPEG, which the Pi can decode, at most 800 px wide or high; as it is
    without Pillow here."""
    try:
        from PIL import Image
    except ImportError:
        return webp
    img = Image.open(io.BytesIO(webp), formats=("WEBP",))
    if img.width * img.height > 4096 * 4096:  # checked from the header, before anything is decoded
        raise ValueError(f"cover of {img.width}x{img.height} is too large")
    img.thumbnail((800, 800))  # the Pi shows 200 x 200; a JPEG of a large one could pass the aggregator's 8 MB
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=95)
    return out.getvalue()


def _plain(v):
    """busctl's {"type": ..., "data": ...} values, unwrapped all the way down."""
    if isinstance(v, dict) and set(v) == {"type", "data"}:
        return _plain(v["data"])
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    return v


def _seconds(us):
    ok = isinstance(us, int | float) and not isinstance(us, bool) and math.isfinite(us) and us >= 0
    return round(us / 1e6, 3) if ok else None


class Bridge:
    """The players on the session bus, read through bus (busctl). The one shown is the one that plays, the one that
    played last first; else the last one shown while it still has a track; else one that is paused with a track."""

    def __init__(self, bus=busctl):
        self.bus, self.names, self.last = bus, {}, None

    def _props(self, name):
        reply = self.bus("call", name, PATH, "org.freedesktop.DBus.Properties", "GetAll", "s", PLAYER, wait=1)
        return _plain(reply)[0]  # 1 s: a hung player must not make the whole read time out

    def _name(self, name):
        if name not in self.names:
            try:
                reply = self.bus("call", name, PATH, "org.freedesktop.DBus.Properties", "Get", "ss", MPRIS, "Identity")
                self.names[name] = str(_plain(reply)[0])
            except Exception:  # noqa: BLE001 - the bus name's last part will do
                self.names[name] = name.rsplit(".", 1)[-1]
        return self.names[name]

    def players(self):
        """{bus name: Player properties} of every player that answers."""
        names = _plain(
            self.bus("call", "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "ListNames")
        )[0]
        out = {}
        for name in sorted(n for n in names if n.startswith(MPRIS + ".") and n not in SKIP):
            try:
                out[name] = self._props(name)
            except (subprocess.SubprocessError, ValueError, LookupError, TypeError):
                pass  # it went away, or hangs: the others still show
        return out

    def shown(self):
        """(bus name, properties) of the player to show, or (None, None)."""
        players = self.players()

        def loaded(n):
            meta = players[n].get("Metadata") or {}
            track = str(meta.get("mpris:trackid") or "").rpartition("/")[2]
            return players[n].get("PlaybackStatus") in ("Playing", "Paused") and bool(
                meta.get("xesam:title") or track not in ("", "NoTrack")
            )

        playing = [n for n in players if players[n].get("PlaybackStatus") == "Playing" and loaded(n)]
        group = playing or [n for n in players if loaded(n)]
        if not group:
            return None, None
        name = self.last if self.last in group else group[0]
        if playing:
            self.last = name
        return name, players[name]

    def now(self):
        """What plays, as GET /now answers."""
        name, p = self.shown()
        if name is None:
            return {"state": "stopped"}
        meta = p.get("Metadata") or {}
        artist = meta.get("xesam:artist") or ""
        art = meta.get("mpris:artUrl") or ""
        length = _seconds(meta.get("mpris:length"))
        return {
            "state": "playing" if p.get("PlaybackStatus") == "Playing" else "paused",
            "player": self._name(name),
            "title": str(meta.get("xesam:title") or ""),
            "artist": ", ".join(map(str, artist)) if isinstance(artist, list) else str(artist),
            "album": str(meta.get("xesam:album") or ""),
            "length": length,
            "position": _seconds(p.get("Position")),
            "cover": hashlib.sha256(f"{art} {_version(art)}".encode()).hexdigest()[:16] if art else None,
            "can_previous": p.get("CanGoPrevious") is True,
            "can_next": p.get("CanGoNext") is True,
            "can_seek": p.get("CanSeek") is True and length is not None,
        }

    def cover(self):
        """The shown track's picture as bytes, or None."""
        _, p = self.shown()
        url = str(((p or {}).get("Metadata") or {}).get("mpris:artUrl") or "")
        parts = urllib.parse.urlsplit(url)
        if parts.scheme == "file":
            path = urllib.parse.unquote(parts.path)
            if not stat.S_ISREG(os.stat(path).st_mode):  # a FIFO or a device would hold the bridge
                return None
            with open(path, "rb") as f:
                data = f.read(MAX_COVER + 1)
        elif parts.scheme in ("http", "https"):
            with urllib.request.urlopen(url, timeout=5) as r:  # the scheme is checked above
                data = r.read(MAX_COVER + 1)
        else:
            return None
        if len(data) > MAX_COVER or not _picture(data):
            return None
        return _jpeg(data) if data.startswith(b"RIFF") else data

    def command(self, what, to=None):
        """Sends what ("previous", "play-pause", "next", "seek" to second to) to the shown player; returns GET /now once
        the player shows it (or after SETTLE), or None when no player has a track."""
        name, p = self.shown()
        if name is None:
            return None
        if what == "seek":
            meta = p.get("Metadata") or {}
            track = meta.get("mpris:trackid")
            if track:
                self.bus("call", name, PATH, PLAYER, "SetPosition", "ox", track, str(int(to * 1e6)))
            else:  # without a track id only a relative seek is possible
                self.bus("call", name, PATH, PLAYER, "Seek", "x", str(int(to * 1e6) - int(p.get("Position") or 0)))
            return self.now()
        before = self._key(self.now())
        self.bus("call", name, PATH, PLAYER, COMMANDS[what])
        tries, pause = SETTLE
        for _ in range(tries):
            time.sleep(pause)
            now = self.now()
            if self._key(now) != before:
                break
        return now

    @staticmethod
    def _key(now):
        return tuple(now.get(k) for k in ("state", "title", "artist", "album", "cover"))


def _version(url):
    """What changes when the file a file:// picture names is rewritten for the next track: its time and size."""
    parts = urllib.parse.urlsplit(url)
    try:
        st = os.stat(urllib.parse.unquote(parts.path)) if parts.scheme == "file" else None
    except OSError:
        return ""
    return f"{st.st_mtime_ns} {st.st_size}" if st else ""


def token(path):
    """The token in path; made there, mode 600, when there is none."""
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except FileNotFoundError:
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        new = secrets.token_urlsafe(32)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(new + "\n")
        print(f"new token in {path}", flush=True)
        return new


def make_server(host, port, bridge, secret):
    want = f"Bearer {secret}".encode()

    class Handler(http.server.BaseHTTPRequestHandler):
        timeout = 5  # a connection that sends nothing is dropped; meanwhile others are served on their own threads

        def _allowed(self):
            if hmac.compare_digest(self.headers.get("Authorization", "").encode(), want):
                return True
            self.send_error(401)
            return False

        def _send(self, body, kind="application/json"):
            if body is None:
                self.send_error(409 if kind == "application/json" else 404)
                return
            if kind == "application/json":
                body = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _run(self, act, kind="application/json"):
            if self._allowed():
                try:
                    body = act()
                except Exception as e:  # noqa: BLE001 - the bus or the player failed: say so, keep serving
                    print(f"{self.command} {self.path}: {type(e).__name__}: {e}", flush=True)
                    self.send_error(502)
                    return
                self._send(body, kind)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/now":
                self._run(bridge.now)
            elif path == "/cover":
                self._run(bridge.cover, "application/octet-stream")
            else:
                self.send_error(404)

        def do_POST(self):
            parts = urllib.parse.urlsplit(self.path)
            what, query = parts.path.lstrip("/"), urllib.parse.parse_qs(parts.query)
            if what in COMMANDS:
                self._run(lambda: bridge.command(what))
            elif what == "seek":
                try:
                    to = float(query["to"][0])
                    if not 0 <= to < 1e7:
                        raise ValueError(to)
                except (KeyError, ValueError):
                    self.send_error(400)
                    return
                self._run(lambda: bridge.command("seek", to))
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def main():
    path = os.environ.get("MUSIC_BRIDGE_TOKEN_FILE") or os.path.expanduser("~/.config/music-bridge/token")
    host, _, port = os.environ.get("MUSIC_BRIDGE_LISTEN", "0.0.0.0:8765").rpartition(":")
    secret = token(path)
    if len(secret) < 16:
        sys.exit(f"the token in {path} is too short; delete the file to make a new one")
    webp = "as JPEG" if importlib.util.find_spec("PIL") else "as they are (no Pillow)"
    print(f"listening on {host}:{port}; WebP pictures go out {webp}", flush=True)
    make_server(host, int(port), Bridge(), secret).serve_forever()


if __name__ == "__main__":
    main()
