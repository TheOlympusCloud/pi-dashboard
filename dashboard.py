#!/usr/bin/env python3
"""Dashboard for the Adafruit PiTFT 3.5" (fbtft, 480x320 RGB565) with STMPE610 touch.

Standard library only. Draws into a back buffer and copies just the changed
bands into the mmapped framebuffer; fbtft's deferred I/O then sends only those
lines over SPI. Between updates the process sleeps in select().

Every page fills the screen; a horizontal swipe moves to the next or previous
page. The Agents page is an animated 1-bit scene (agents_scene.py, assets/agents):
only the lines that changed are repainted, and only while it is shown. The Printer
page (printer_page.py) shows the printer's camera, fetched next to the feed only
while that page is shown; the Spools page, the spools Spoolman holds; the Lab page
(lab_page.py), the Proxmox host as ProxMenux sees it; the Mining page (mining_page.py),
a wallet's rigs and earnings on its pool; the Music page (music_page.py), what plays on hades, with buttons
and a time bar that send commands back through the aggregator; the Camera page (camera_page.py), a camera live, its
frames fetched next to the feed only while that page is shown. A swipe up or down scrolls a page of several screens.
"""

import array
import json
import math
import mmap
import os
import select
import socket
import struct
import time
import zlib

import agents_scene
import camera_page
import lab_page
import mining_page
import music_page
import printer_page

W, H = 480, 320
ROW_H, ROWS = 32, 10
MAX_PAGES = 7
MAX_FRAME = 1 << 19  # bytes of a camera frame: the Camera page's is 259,200
SWIPE_PX = 80  # horizontal travel that turns a press into a page change
TAP_PX = 30  # a press that travels less than this either way is a tap
BADGE = (W - 9, 4, 8, 8)  # x, y, w, h of the red mark shown while the aggregator is unreachable, right of row values
FB_NAME, TOUCH_NAME = "fb_hx8357d", "stmpe-ts"
SMALL_FONT, BIG_FONT, TINY_FONT, HUGE_FONT = (
    f"/usr/share/consolefonts/{n}.psf.gz"
    for n in ("Uni2-TerminusBold16", "Uni2-TerminusBold24x12", "Uni2-Terminus12x6", "Uni2-TerminusBold32x16")
)
ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "agents")
MAX_AGENTS, MAX_TITLE, MAX_NAME, MAX_TIME, MAX_RUNS = 32, 200, 40, 1 << 40, 9999
# Adafruit's X11 matrix for the 3.5" resistive PiTFT at rotate=90: raw y -> x, raw x -> inverted y.
TOUCH_CAL = "108,3850,3968,217,1"


def rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")


BG = rgb565(12, 12, 14)
LINE, TRACK = rgb565(36, 36, 40), rgb565(60, 60, 66)
FG, GREY = rgb565(235, 235, 235), rgb565(130, 130, 136)
GREEN, BLUE, AMBER, RED = rgb565(76, 175, 80), rgb565(66, 150, 243), rgb565(255, 179, 0), rgb565(244, 67, 54)
STATES = {"ok": GREEN, "busy": BLUE, "warn": AMBER, "err": RED}

EV = struct.Struct("llHHi")  # struct input_event; C long matches the kernel's timeval on armhf and x86_64
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED, BTN_TOUCH, ABS_X, ABS_Y = 0, 3, 330, 0, 1


class Font:
    """PSF1/PSF2 console font (Terminus from console-setup); glyphs are rendered to RGB565 on first use."""

    def __init__(self, raw):
        self.raw, self.map, self.cache = raw, {}, {}
        if raw[:2] == b"\x36\x04":
            mode, self.h = raw[2], raw[3]
            self.w, self.off, self.size, n = 8, 4, raw[3], 512 if mode & 1 else 256
            if mode & 6:
                table = raw[4 + n * self.size :]
                i, seq = 0, False
                for (v,) in struct.iter_unpack("<H", table[: len(table) // 2 * 2]):
                    if v == 0xFFFF:
                        i, seq = i + 1, False
                    elif v == 0xFFFE:
                        seq = True
                    elif not seq:
                        self.map.setdefault(chr(v), i)
        elif raw[:4] == b"\x72\xb5\x4a\x86":
            self.off, flags, n, self.size, self.h, self.w = struct.unpack_from("<6I", raw, 8)
            if flags & 1:
                for i, entry in enumerate(raw[self.off + n * self.size :].split(b"\xff")[:n]):
                    for c in entry.split(b"\xfe")[0].decode("utf-8", "replace"):
                        self.map.setdefault(c, i)
        else:
            raise ValueError("not a PSF font")
        if not self.map:
            self.map = {chr(i): i for i in range(n)}
        self.rowbytes = (self.w + 7) // 8
        self.fallback = self.map.get("?", 0)

    def glyph(self, ch, fg, bg):
        index = self.map.get(ch, self.fallback)
        key = (index, fg, bg)  # by glyph index, so unknown characters can't grow the cache
        g = self.cache.get(key)
        if g is None:
            o = self.off + index * self.size
            rb, top = self.rowbytes, self.rowbytes * 8 - 1
            px = []
            for r in range(self.h):
                bits = int.from_bytes(self.raw[o + r * rb : o + (r + 1) * rb], "big")
                px += [fg if bits >> (top - x) & 1 else bg for x in range(self.w)]
            g = self.cache[key] = b"".join(px)
        return g


class Screen:
    """Back buffer in the framebuffer's layout; flush() copies whole lines into the framebuffer, turned half a turn
    when flip is set (a panel mounted upside down)."""

    def __init__(self, w, h, fb, flip=False):
        self.w, self.h, self.fb, self.flip = w, h, fb, flip
        self.buf = bytearray(w * h * 2)
        self.view = memoryview(self.buf)

    def fill(self, x, y, w, h, color):
        line = color * w
        for r in range(y, y + h):
            o = (r * self.w + x) * 2
            self.buf[o : o + 2 * w] = line

    def text(self, x, y, s, font, fg, bg):
        glyphs = [font.glyph(c, fg, bg) for c in s[: max(0, (self.w - x) // font.w)]]
        rw = font.w * 2
        for r in range(font.h):
            line = b"".join(g[r * rw : (r + 1) * rw] for g in glyphs)
            o = ((y + r) * self.w + x) * 2
            self.buf[o : o + len(line)] = line

    def lines(self, y, lines):
        """Sets whole lines from line y on; each line is w RGB565 pixels."""
        o, data = y * self.w * 2, b"".join(lines)
        self.buf[o : o + len(data)] = data

    def flush(self, y0, y1):
        a, b = y0 * self.w * 2, y1 * self.w * 2
        if self.flip:  # its bytes reversed are the band turned half a turn, each pixel's two bytes swapped
            band = array.array("H", self.view[a:b].tobytes()[::-1])
            band.byteswap()  # twice as fast on the B+ as reversing the pixels: 9 ms for 185 lines
            end = len(self.buf)
            self.fb[end - b : end - a] = band
        else:
            self.fb[a:b] = self.view[a:b]


def parse_http(raw):
    head, sep, body = raw.partition(b"\r\n\r\n")
    status = head.split(None, 2)
    if not sep or len(status) < 2 or status[1] != b"200":
        raise ValueError(f"bad response: {head[:40]!r}")
    return body


def fetch(url, timeout, limit=1 << 16, method="GET"):
    """Plain HTTP/1.0 GET (or a bodiless method) on a raw socket: http.client costs ~5 MB RSS and 1 s of import on
    the B+.

    file:// URLs read a local file (the mock contract, before an aggregator exists).
    """
    if url.startswith("file://") and method == "GET":
        return _read(url[7:])
    if not url.startswith("http://"):
        raise ValueError("only http:// and file:// URLs are supported")
    hostport, _, path = url[7:].partition("/")
    host, _, port = hostport.partition(":")
    with socket.create_connection((host, int(port or 80)), timeout) as s:
        length = "" if method == "GET" else "Content-Length: 0\r\n"
        s.sendall(f"{method} /{path} HTTP/1.0\r\nHost: {hostport}\r\n{length}\r\n".encode())
        raw = bytearray()  # a camera frame is 115 kB: appending to bytes would copy it over and over
        while chunk := s.recv(65536):
            raw += chunk
            if len(raw) > limit:
                raise ValueError("response too large")
    return parse_http(raw)


def _count(v, top):
    """A whole number from the feed (a count or a Unix time): 0 when missing or not a number, never below 0 or
    above top, so a broken feed cannot make the Pi build huge strings."""
    try:
        return min(max(int(float(v)), 0), top)
    except (TypeError, ValueError, OverflowError):
        return 0


def _progress(v):
    if v is None:
        return None
    v = float(v)
    return None if math.isnan(v) else min(max(v, 0.0), 1.0)


ROW_STATE = {"working": "busy", "idle": "ok"}  # agent status -> row colour, for when the agent art is missing


def normalise(doc):
    """Aggregator JSON -> [(title, ((name, value, state, progress), ...), scene), ...]; raises on a bad shape.

    scene is what draws the page instead of rows: None, a tuple of agents_scene.Agent for an Agents page (its
    items mirror the agents as rows), or for the pages without items a printer_page.Printer (Printer page),
    printer_page.Spools (Spools page), lab_page.Lab (Lab page), mining_page.Mining (Mining page),
    music_page.Music (Music page) or camera_page.Camera (Camera page).
    """
    pages = []
    for p in doc["pages"][:MAX_PAGES]:
        agents, raw = None, p.get("items")
        if "printer" in p:
            agents, raw = printer_page.parse(p["printer"]), ()
        elif "spoolman" in p:
            agents, raw = printer_page.parse_spools(p["spoolman"]), ()
        elif "proxmox" in p:
            agents, raw = lab_page.parse(p["proxmox"]), ()
        elif "mining" in p:
            agents, raw = mining_page.parse(p["mining"]), ()
        elif "music" in p:
            agents, raw = music_page.parse(p["music"]), ()
        elif "camera" in p:
            agents, raw = camera_page.parse(p["camera"]), ()
        elif "agents" in p:
            agents = tuple(
                agents_scene.Agent(
                    *(str(a.get(k, ""))[:MAX_NAME] for k in ("name", "status", "issue")),
                    str(a.get("title", ""))[:MAX_TITLE],
                    _count(a.get("since"), MAX_TIME),
                    *(_count(a.get(k), MAX_RUNS) for k in ("done", "failed", "queued")),
                    str(a.get("last", ""))[:MAX_NAME],
                    str(a.get("last_title", ""))[:MAX_TITLE],
                    _count(a.get("last_at"), MAX_TIME),
                )
                for a in p["agents"][:MAX_AGENTS]
            )
            raw = [
                {"name": a.name, "value": a.issue or a.status, "state": ROW_STATE.get(a.status, "err")} for a in agents
            ]
        items = tuple(
            (str(i.get("name", "")), str(i.get("value", "")), str(i.get("state", "")), _progress(i.get("progress")))
            for i in raw
        )
        pages.append((str(p["title"]), items, agents))
    if not pages:
        raise ValueError("no pages")
    return pages


class Touch:
    """Turns evdev events from the resistive panel into presses: (start, end) at screen coordinates."""

    def __init__(self, cal, w, h, flip=False):
        self.cal, self.w, self.h, self.flip = cal, w, h, flip
        self.rx = self.ry = 0  # evdev only reports axes that changed, so keep the last values
        self.samples = None  # list while pressed
        self.raw = None

    def feed(self, etype, code, value):
        if etype == EV_ABS and code == ABS_X:
            self.rx = value
        elif etype == EV_ABS and code == ABS_Y:
            self.ry = value
        elif etype == EV_KEY and code == BTN_TOUCH:
            samples, self.samples = self.samples, ([] if value else None)
            if not value and samples:
                if len(samples) > 2:  # a resistive press is noisy at both ends: drop them, take each quarter's median
                    inner = samples[1:-1]
                    k = max(1, len(inner) // 4)
                    self.raw = _median(inner[:k]), _median(inner[-k:])
                else:  # too short to tell a swipe from two glitches: a tap
                    self.raw = (_median(samples),) * 2
                return self.map(*self.raw[0]), self.map(*self.raw[1])
        elif etype == EV_SYN and self.samples is not None:
            if code == SYN_DROPPED:
                self.samples = None
            elif code == SYN_REPORT:
                self.samples.append((self.rx, self.ry))
        return None

    def held(self):
        """While pressed, from its fourth sample on: (start, now) at screen coordinates, the medians of its second to
        fourth samples and of its last three; else None."""
        s = self.samples
        return (self.map(*_median(s[1:4])), self.map(*_median(s[-3:]))) if s and len(s) >= 4 else None

    def map(self, rx, ry):
        x0, x1, y0, y1, swap = self.cal
        if swap:
            rx, ry = ry, rx
        x = (rx - x0) * self.w // (x1 - x0)
        y = (ry - y0) * self.h // (y1 - y0)
        x, y = min(max(x, 0), self.w - 1), min(max(y, 0), self.h - 1)
        return (self.w - 1 - x, self.h - 1 - y) if self.flip else (x, y)


def _median(points):
    mid = len(points) // 2
    return sorted(p[0] for p in points)[mid], sorted(p[1] for p in points)[mid]


def iter_events(data):
    for _, _, etype, code, value in EV.iter_unpack(data):
        yield etype, code, value


_UNDRAWN = object()


class Dashboard:
    """Page state plus banded drawing: a band is repainted only when what it shows has changed."""

    def __init__(
        self, screen, font, panel=None, printer=None, spools=None, lab=None, mining=None, music=None, camera=None
    ):
        self.s, self.font, self.panel, self.printer_view, self.spools_view = screen, font, panel, printer, spools
        self.lab_view, self.mining_view, self.music_view, self.camera_view = lab, mining, music, camera
        self.pages, self.page, self.data_at = [], 0, 0.0
        self.failing, self.badge = False, False
        self.drawn, self.frame = {}, None  # frame: the camera's (lines, time it arrived)
        self.live, self.cover, self.command = None, ("", None), None  # the Music page's own reads, picture, command

    def set_data(self, pages, now):
        self.pages, self.failing, self.data_at = pages, False, now
        self.page = min(self.page, len(pages) - 1)

    def set_error(self):
        self.failing = True

    def press(self, start, end, now):
        """A press from start to end: a sideways swipe changes the page; on the Spools, Lab and Mining pages, an upward
        or downward swipe moves a screen, and on the Spools and Mining pages a tap opens or closes a spool's or a
        rig's details. On the Music page a press that starts on a button or on the time bar is its command, which
        waits in self.command for the loop to send. Any other press does nothing."""
        dx, dy = end[0] - start[0], end[1] - start[1]
        sp, mi, mu = self.spools(), self.mining(), self.music()
        if mu is not None and self.music_view.grabs(mu[0], start):  # a button or the bar: never a page swipe
            self.command = self.music_view.release(mu[0], start, end, now)
        elif abs(dx) < TAP_PX and abs(dy) < TAP_PX:
            if sp is not None:
                self.spools_view.tap(sp, *end, now)
            elif mi is not None:
                self.mining_view.tap(mi, *end)
        elif abs(dy) > abs(dx):
            for view, scene in ((self.spools_view, sp), (self.lab_view, self.lab()), (self.mining_view, mi)):
                if scene is not None and abs(dy) >= SWIPE_PX:
                    view.scroll(scene, 1 if dy < 0 else -1)  # swiping up brings the next screen up
        else:
            self.swipe(start, end)

    def hold(self, start, at, now):
        """A press still in progress, from start to where the finger is now: the Music page shows a pressed button
        or the knob it drags."""
        mu = self.music()
        if mu is not None:
            self.music_view.hold(mu[0], start, at)

    def let_go(self):
        """No finger on the panel and no command waiting: nothing on the Music page stays held."""
        if self.music_view:
            self.music_view.touch = None

    def swipe(self, start, end):
        """A press from start to end: swiping left shows the next page, right the previous; pages wrap around."""
        dx, dy = end[0] - start[0], end[1] - start[1]
        if self.pages and abs(dx) >= SWIPE_PX and abs(dx) > abs(dy):
            self.page = (self.page + (1 if dx < 0 else -1)) % len(self.pages)

    def agents(self):
        """The current page's agents when they are drawn as the scene; None when the page draws rows."""
        scene = self.pages[self.page][2] if self.panel and self.pages else None
        pages = printer_page.Printer | printer_page.Spools | lab_page.Lab | mining_page.Mining | music_page.Music
        return None if isinstance(scene, pages | camera_page.Camera) else scene

    def _shown(self, kind, view):
        scene = self.pages[self.page][2] if view and self.pages else None
        return scene if isinstance(scene, kind) else None

    def printer(self):
        """The current page's printer when the Printer page is shown; None otherwise."""
        return self._shown(printer_page.Printer, self.printer_view)

    def spools(self):
        """The current page's spools when the Spools page is shown; None otherwise."""
        return self._shown(printer_page.Spools, self.spools_view)

    def lab(self):
        """The current page's Proxmox host when the Lab page is shown; None otherwise."""
        return self._shown(lab_page.Lab, self.lab_view)

    def mining(self):
        """The current page's wallet when the Mining page is shown; None otherwise."""
        return self._shown(mining_page.Mining, self.mining_view)

    def camera(self):
        """The current page's camera when the Camera page is shown; None otherwise."""
        return self._shown(camera_page.Camera, self.camera_view)

    def music(self):
        """(track, monotonic time it was read) for the shown Music page: its own latest read once it has one, else
        the feed's; None when the Music page is not shown."""
        m = self._shown(music_page.Music, self.music_view)
        return None if m is None else self.live or (m, self.data_at)

    def music_url(self, feed_url):
        """Where the shown Music page reads what plays, next to the feed; None when it is not shown."""
        return f"{feed_url.rpartition('/')[0]}/music.json" if self.music() else None

    def set_music(self, body, now):
        """A read of what plays (GET /music.json, or a command's answer); raises on a broken one."""
        self.live = music_page.parse(json.loads(body)), now

    def cover_url(self, feed_url):
        """(name, URL) of the shown track's picture when it is not the one loaded; else None."""
        mu = self.music()
        name = mu[0].cover if mu else ""
        return (name, f"{feed_url.rpartition('/')[0]}/{name}") if name and name != self.cover[0] else None

    def set_cover(self, name, frame):
        """The picture name names; raises on a broken one, keeping the last."""
        self.cover = name, music_page.cover_rows(frame)

    def command_url(self, feed_url):
        what, to = self.command
        return f"{feed_url.rpartition('/')[0]}/music/{what}" + (f"?to={to:.3f}" if what == "seek" else "")

    def sent(self):
        """The command was sent, and answered or not: the page lets the button or the knob go."""
        self.command = None
        self.music_view.confirm()

    def camera_url(self, feed_url):
        """Where the shown Printer or Camera page's frames are, next to the feed; None when none are wanted. The Camera
        page asks while its camera is offline or refuses the login too: each ask is a try, and a frame is the news."""
        p, cam = self.printer(), self.camera()
        if cam is not None:
            name = cam.frame if cam.state != "no login" else ""
        else:
            name = p.camera if p and p.state != "offline" else ""
        return f"{feed_url.rpartition('/')[0]}/{name}" if name else None

    def set_camera(self, frame, now):
        """A camera frame from the aggregator; a broken one keeps the last, which then goes stale."""
        try:
            if self.camera() is not None:
                self.camera_view.take(frame, now)
            else:
                self.frame = printer_page.camera_rows(frame), now
        except ValueError:
            pass

    def next_frame(self):
        """Monotonic time of the next scene change (open spool details closing, the network's pulses, the mining
        ages), or None."""
        if self.agents() is not None:
            return self.panel.wake
        if self.lab() is not None:
            return self.lab_view.wake
        if self.mining() is not None:
            return self.mining_view.wake
        if self.music() is not None:
            return self.music_view.wake
        return self.spools_view.wake if self.spools() is not None else None

    def row(self, i):
        items = self.pages[self.page][1] if self.pages else ()
        if i == ROWS - 1 and len(items) > ROWS:
            return f"+{len(items) - ROWS + 1} more", "", "", None
        return items[i] if i < len(items) else None

    def draw(self, now):
        """Repaint and flush the bands whose content changed; returns their (y0, y1)."""
        agents, printer, spools, lab, mining, music, camera, done = (
            self.agents(),
            self.printer(),
            self.spools(),
            self.lab(),
            self.mining(),
            self.music(),
            self.camera(),
            [],
        )
        views = (
            (self.panel, agents),
            (self.printer_view, printer),
            (self.spools_view, spools),
            (self.lab_view, lab),
            (self.mining_view, mining),
            (self.music_view, music),
            (self.camera_view, camera),
        )
        if music is None:
            self.live = None  # back on the page, the feed's read shows until the page's own comes
        for view, shown in views:  # a view not shown, or back online (repaint what the mark covers): paint it all
            if view and (shown is None or self.badge and not self.failing):
                view.reset()
        if self.badge and not self.failing:
            self.badge = False
            self.drawn.pop(0, None)
        if any(v is not None for v in (printer, spools, lab, mining, music, camera)):
            self.drawn.clear()  # the page covers the rows: repaint them when a rows page comes back
            if printer is not None:
                done += self.printer_view.draw(printer, self.frame, now)
            elif spools is not None:
                done += self.spools_view.draw(spools, now)
            elif lab is not None:
                done += self.lab_view.draw(lab, now)
            elif mining is not None:
                done += self.mining_view.draw(mining, now)
            elif camera is not None:
                done += self.camera_view.draw(camera, self.data_at, now)
            else:
                m, at = music
                done += self.music_view.draw(m, at, self.cover[1] if self.cover[0] == m.cover else None, now)
        elif agents is None:
            for i in range(ROWS):
                y0, y1, key = i * ROW_H, (i + 1) * ROW_H, self.row(i)
                if self.drawn.get(y0, _UNDRAWN) != key:
                    self._row(y0, y1, key)
                    self.s.flush(y0, y1)
                    self.drawn[y0] = key
                    done.append((y0, y1))
        else:
            self.drawn.clear()  # the scene covers the rows: repaint them when a rows page comes back
            done += self.panel.draw(agents, now)
        x, y, w, h = BADGE
        if self.failing and (not self.badge or any(y0 < y + h and y < y1 for y0, y1 in done)):
            self.s.fill(x, y, w, h, RED)
            self.s.flush(y, y + h)
            self.badge = True
            done.append((y, y + h))
        return done

    def _row(self, y0, y1, item):
        s, f = self.s, self.font
        s.fill(0, y0, s.w, y1 - y0, BG)
        if item is None:
            return
        name, value, state, progress = item
        color = STATES.get(state, GREY)
        value = value[:16]
        vx = s.w - 10 - len(value) * f.w
        s.fill(0, y0 + 2, 6, y1 - y0 - 5, color)
        s.text(vx, y0 + 3, value, f, color, BG)
        s.text(14, y0 + 3, name[: max(0, (vx - 14 - f.w) // f.w)], f, FG, BG)
        if progress is not None:
            s.fill(14, y1 - 4, s.w - 24, 3, TRACK)
            s.fill(14, y1 - 4, int((s.w - 24) * progress), 3, color)
        s.fill(0, y1 - 1, s.w, 1, LINE)


def _read(path):
    with open(path, "rb") as f:
        return f.read()


def find_dev(sysdir, prefix, name_file, want, devdir):
    for d in sorted(os.listdir(sysdir)):
        try:
            if d.startswith(prefix) and _read(f"{sysdir}/{d}/{name_file}").strip() == want.encode():
                return f"{devdir}/{d}"
        except OSError:
            pass
    raise SystemExit(f"no {prefix}* device named {want!r} in {sysdir}")


def main():
    url = os.environ.get("DASH_URL", "http://127.0.0.1:8080/dashboard.json")
    poll = float(os.environ.get("DASH_POLL", "10"))
    camera_every = float(os.environ.get("DASH_CAMERA", "0.5"))
    camera_page_every = float(os.environ.get("DASH_CAMERA_PAGE", "0.67"))
    music_every = float(os.environ.get("DASH_MUSIC", "2"))
    cal = tuple(int(v) for v in os.environ.get("DASH_TOUCH_CAL", TOUCH_CAL).split(","))
    flip = os.environ.get("DASH_ROTATE", "0") == "180"

    fb_dev = find_dev("/sys/class/graphics", "fb", "name", FB_NAME, "/dev")
    sys_fb = "/sys/class/graphics/" + os.path.basename(fb_dev)
    geometry = [_read(f"{sys_fb}/{n}").decode().strip() for n in ("virtual_size", "bits_per_pixel", "stride")]
    if geometry != [f"{W},{H}", "16", str(W * 2)]:
        raise SystemExit(f"{fb_dev} is {geometry}, expected {W}x{H} RGB565")
    fb = mmap.mmap(os.open(fb_dev, os.O_RDWR), W * H * 2)
    touch_fd = os.open(
        find_dev("/sys/class/input", "event", "device/name", TOUCH_NAME, "/dev/input"), os.O_RDONLY | os.O_NONBLOCK
    )
    small, big, tiny, huge = (Font(zlib.decompress(_read(f), 31)) for f in (SMALL_FONT, BIG_FONT, TINY_FONT, HUGE_FONT))
    screen = Screen(W, H, fb, flip)
    try:
        panel = agents_scene.Scene(screen, agents_scene.SceneArt(ART, small, tiny))
    except Exception as e:  # noqa: BLE001 - the Agents page then shows the agents as rows
        print(f"agent art not loaded: {type(e).__name__}: {e}", flush=True)
        panel = None

    fonts = (screen, big, small, tiny)
    pages = (
        printer_page.PrinterPage(*fonts),
        printer_page.SpoolsPage(*fonts),
        lab_page.LabPage(*fonts),
        mining_page.MiningPage(*fonts, huge),
        music_page.MusicPage(*fonts),
        camera_page.CameraPage(*fonts),
    )
    dash = Dashboard(screen, big, panel, *pages)
    touch = Touch(cal, W, H, flip)
    next_poll, next_camera, next_music, was_ok = 0.0, 0.0, 0.0, None

    def take_music(body):
        """A read of what plays, then its picture when it is not the one loaded."""
        dash.set_music(body, time.monotonic())
        cover = dash.cover_url(url)
        if cover:
            dash.set_cover(cover[0], fetch(cover[1], 1, 1 << 17))

    while True:
        now = time.monotonic()
        if now >= next_poll:
            next_poll = now + poll
            # shortcut: the fetch blocks swipes for up to 2 s while the aggregator is unreachable; thread it if noticeable
            try:
                dash.set_data(normalise(json.loads(fetch(url, 2))), now)
                ok, why = True, "ok"
            except Exception as e:  # noqa: BLE001 - any failed or malformed response only means "offline"
                dash.set_error()
                ok, why = False, f"unreachable: {type(e).__name__}: {e}"
            if ok != was_ok:
                print(f"aggregator {why}", flush=True)
                was_ok = ok
        camera = dash.camera_url(url)
        if camera and now >= next_camera:
            next_camera = now + (camera_page_every if dash.camera() else camera_every)
            try:  # the aggregator answers at once with the latest frame: this blocks swipes ~20 ms (~40 on the Camera page)
                dash.set_camera(fetch(camera, 1, MAX_FRAME), time.monotonic())
            except Exception:  # noqa: BLE001, S110 - no new frame: the picture goes stale and the page says so
                pass
        music = dash.music_url(url)
        if not music:
            next_music = 0.0  # coming to the Music page reads at once
        elif now >= next_music:
            next_music = now + music_every
            try:  # the aggregator answers at once with what it last read, and reads again
                take_music(fetch(music, 1))
            except Exception:  # noqa: BLE001, S110 - the page keeps what it last read and moves it on
                pass
        dash.draw(time.monotonic())
        if dash.command:
            # shortcut: the loop waits for hades to take the command (under 1 s, 5 s at most); nothing moves meanwhile
            try:
                take_music(fetch(dash.command_url(url), 5, method="POST"))
            except Exception:  # noqa: BLE001, S110 - not taken: the page shows what it last read
                pass
            dash.sent()
            dash.draw(time.monotonic())
        now, frame = time.monotonic(), dash.next_frame()
        wait = min(next_poll - now, 60 if frame is None else frame - now + 0.001)
        if camera:
            wait = min(wait, next_camera - now)
        if music:
            wait = min(wait, next_music - now)
        if select.select([touch_fd], [], [], max(wait, 0))[0]:
            for ev in iter_events(os.read(touch_fd, EV.size * 64)):
                p = touch.feed(*ev)
                if p:
                    dash.press(*p, time.monotonic())
                    print(f"press raw={touch.raw} screen={p} page={dash.page}", flush=True)
            held = touch.held()
            if held:
                dash.hold(*held, time.monotonic())
            elif not dash.command:
                dash.let_go()  # a press lost to dropped events must not stay pressed


if __name__ == "__main__":
    main()
