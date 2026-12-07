#!/usr/bin/env python3
"""Dashboard for the Adafruit PiTFT 3.5" (fbtft, 480x320 RGB565) with STMPE610 touch.

Standard library only. Draws into a back buffer and copies just the changed
bands into the mmapped framebuffer; fbtft's deferred I/O then sends only those
lines over SPI. Between updates the process sleeps in select().
"""

import json
import mmap
import os
import select
import socket
import struct
import time
import zlib

W, H = 480, 320
STATUS_H, ROW_H, ROWS = 24, 30, 8
TABS_Y = STATUS_H + ROW_H * ROWS
MAX_TABS = 4
FB_NAME, TOUCH_NAME = "fb_hx8357d", "stmpe-ts"
FONTS = "/usr/share/consolefonts/Uni2-TerminusBold{}.psf.gz"
# Adafruit's X11 matrix for the 3.5" resistive PiTFT at rotate=90: raw y -> x, raw x -> inverted y.
TOUCH_CAL = "108,3850,3968,217,1"


def rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")


BG, BAR_BG, ACTIVE = rgb565(12, 12, 14), rgb565(32, 34, 38), rgb565(40, 80, 150)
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
    """Back buffer in the framebuffer's layout; flush() copies whole lines into the framebuffer."""

    def __init__(self, w, h, fb):
        self.w, self.h, self.fb = w, h, fb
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

    def flush(self, y0, y1):
        a, b = y0 * self.w * 2, y1 * self.w * 2
        self.fb[a:b] = self.view[a:b]


def parse_http(raw):
    head, sep, body = raw.partition(b"\r\n\r\n")
    status = head.split(None, 2)
    if not sep or len(status) < 2 or status[1] != b"200":
        raise ValueError(f"bad response: {head[:40]!r}")
    return body


def fetch(url, timeout, limit=1 << 16):
    """Plain HTTP/1.0 GET on a raw socket: http.client costs ~5 MB RSS and 1 s of import on the B+.

    file:// URLs read a local file (the mock contract, before an aggregator exists).
    """
    if url.startswith("file://"):
        return _read(url[7:])
    if not url.startswith("http://"):
        raise ValueError("only http:// and file:// URLs are supported")
    hostport, _, path = url[7:].partition("/")
    host, _, port = hostport.partition(":")
    with socket.create_connection((host, int(port or 80)), timeout) as s:
        s.sendall(f"GET /{path} HTTP/1.0\r\nHost: {hostport}\r\n\r\n".encode())
        raw = b""
        while chunk := s.recv(4096):
            raw += chunk
            if len(raw) > limit:
                raise ValueError("response too large")
    return parse_http(raw)


def _progress(v):
    if v is None:
        return None
    v = float(v)
    return min(max(v, 0.0), 1.0) if v == v else None  # NaN -> no bar


def normalise(doc):
    """Aggregator JSON -> [(title, ((name, value, state, progress), ...)), ...]; raises on a bad shape."""
    pages = []
    for p in doc["pages"][:MAX_TABS]:
        items = tuple(
            (str(i.get("name", "")), str(i.get("value", "")), str(i.get("state", "")), _progress(i.get("progress")))
            for i in p["items"]
        )
        pages.append((str(p["title"]), items))
    if not pages:
        raise ValueError("no pages")
    return pages


class Touch:
    """Turns evdev events from the resistive panel into taps at screen coordinates."""

    def __init__(self, cal, w, h):
        self.cal, self.w, self.h = cal, w, h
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
                # the median drops the noisy first and last samples of a resistive press
                mid = len(samples) // 2
                self.raw = sorted(s[0] for s in samples)[mid], sorted(s[1] for s in samples)[mid]
                return self.map(*self.raw)
        elif etype == EV_SYN and self.samples is not None:
            if code == SYN_DROPPED:
                self.samples = None
            elif code == SYN_REPORT:
                self.samples.append((self.rx, self.ry))
        return None

    def map(self, rx, ry):
        x0, x1, y0, y1, swap = self.cal
        if swap:
            rx, ry = ry, rx
        x = (rx - x0) * self.w // (x1 - x0)
        y = (ry - y0) * self.h // (y1 - y0)
        return min(max(x, 0), self.w - 1), min(max(y, 0), self.h - 1)


def iter_events(data):
    for _, _, etype, code, value in EV.iter_unpack(data):
        yield etype, code, value


_UNDRAWN = object()


class Dashboard:
    """Page state plus banded drawing: a band is repainted only when what it shows has changed."""

    def __init__(self, screen, small, big):
        self.s, self.small, self.big = screen, small, big
        self.pages, self.page = [], 0
        self.ok_at, self.failing = None, False
        self.drawn = {}

    def set_data(self, pages, now):
        self.pages, self.ok_at, self.failing = pages, now, False
        self.page = min(self.page, len(pages) - 1)

    def set_error(self):
        self.failing = True

    def status(self, now):
        if not self.failing:
            return ("live", GREEN) if self.ok_at is not None else ("connecting", AMBER)
        if self.ok_at is None:
            return "offline", RED
        return f"offline {int(now - self.ok_at) // 60}m", RED

    def tap(self, x, y):
        if y >= TABS_Y and self.pages:
            self.page = min(x * len(self.pages) // self.s.w, len(self.pages) - 1)

    def row(self, i):
        items = self.pages[self.page][1] if self.pages else ()
        if i == ROWS - 1 and len(items) > ROWS:
            return f"+{len(items) - ROWS + 1} more", "", "", None
        return items[i] if i < len(items) else None

    def draw(self, now, clock):
        """Repaint and flush the bands whose content changed; returns their (y0, y1)."""
        bands = [(0, STATUS_H, (*self.status(now), clock), self._status)]
        bands += [(STATUS_H + i * ROW_H, STATUS_H + (i + 1) * ROW_H, self.row(i), self._row) for i in range(ROWS)]
        bands.append((TABS_Y, self.s.h, (tuple(t for t, _ in self.pages), self.page), self._tabs))
        done = []
        for y0, y1, key, paint in bands:
            if self.drawn.get(y0, _UNDRAWN) != key:
                paint(y0, y1, key)
                self.s.flush(y0, y1)
                self.drawn[y0] = key
                done.append((y0, y1))
        return done

    def _status(self, y0, y1, key):
        text, color, clock = key
        s, f = self.s, self.small
        top = y0 + (y1 - y0 - f.h) // 2
        s.fill(0, y0, s.w, y1 - y0, BAR_BG)
        s.fill(8, y0 + 8, 8, 8, color)
        s.text(24, top, text, f, color, BAR_BG)
        s.text(s.w - 8 - len(clock) * f.w, top, clock, f, FG, BAR_BG)

    def _row(self, y0, y1, item):
        s, f = self.s, self.big
        s.fill(0, y0, s.w, y1 - y0, BG)
        if item is None:
            return
        name, value, state, progress = item
        color = STATES.get(state, GREY)
        value = value[:16]
        vx = s.w - 10 - len(value) * f.w
        s.fill(0, y0 + 2, 6, y1 - y0 - 5, color)
        s.text(vx, y0 + 2, value, f, color, BG)
        s.text(14, y0 + 2, name[: max(0, (vx - 14 - f.w) // f.w)], f, FG, BG)
        if progress is not None:
            s.fill(14, y1 - 4, s.w - 24, 3, TRACK)
            s.fill(14, y1 - 4, int((s.w - 24) * progress), 3, color)
        s.fill(0, y1 - 1, s.w, 1, LINE)

    def _tabs(self, y0, y1, key):
        titles, active = key
        s, f = self.s, self.big
        s.fill(0, y0, s.w, y1 - y0, BAR_BG)
        for i, title in enumerate(titles):
            x0, x1 = i * s.w // len(titles), (i + 1) * s.w // len(titles)
            bg, fg = (ACTIVE, FG) if i == active else (BAR_BG, GREY)
            title = title[: (x1 - x0 - 8) // f.w]
            s.fill(x0 + 3, y0 + 4, x1 - x0 - 6, y1 - y0 - 8, bg)
            s.text((x0 + x1 - len(title) * f.w) // 2, y0 + (y1 - y0 - f.h) // 2, title, f, fg, bg)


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
    cal = tuple(int(v) for v in os.environ.get("DASH_TOUCH_CAL", TOUCH_CAL).split(","))

    fb_dev = find_dev("/sys/class/graphics", "fb", "name", FB_NAME, "/dev")
    sys_fb = "/sys/class/graphics/" + os.path.basename(fb_dev)
    geometry = [_read(f"{sys_fb}/{n}").decode().strip() for n in ("virtual_size", "bits_per_pixel", "stride")]
    if geometry != [f"{W},{H}", "16", str(W * 2)]:
        raise SystemExit(f"{fb_dev} is {geometry}, expected {W}x{H} RGB565")
    fb = mmap.mmap(os.open(fb_dev, os.O_RDWR), W * H * 2)
    touch_fd = os.open(
        find_dev("/sys/class/input", "event", "device/name", TOUCH_NAME, "/dev/input"), os.O_RDONLY | os.O_NONBLOCK
    )
    small, big = (Font(zlib.decompress(_read(FONTS.format(n)), 31)) for n in ("16", "24x12"))

    dash, touch = Dashboard(Screen(W, H, fb), small, big), Touch(cal, W, H)
    next_poll, was_ok = 0.0, None
    while True:
        now = time.monotonic()
        if now >= next_poll:
            next_poll = now + poll
            # shortcut: the fetch blocks taps for up to 2 s while the aggregator is unreachable; thread it if noticeable
            try:
                dash.set_data(normalise(json.loads(fetch(url, 2))), now)
                ok, why = True, "ok"
            except Exception as e:  # any failed or malformed response only means "offline"
                dash.set_error()
                ok, why = False, f"unreachable: {type(e).__name__}: {e}"
            if ok != was_ok:
                print(f"aggregator {why}", flush=True)
                was_ok = ok
        dash.draw(time.monotonic(), time.strftime("%H:%M"))
        wait = min(next_poll - time.monotonic(), 60.2 - time.time() % 60)
        if select.select([touch_fd], [], [], max(wait, 0))[0]:
            for ev in iter_events(os.read(touch_fd, EV.size * 64)):
                p = touch.feed(*ev)
                if p:
                    dash.tap(*p)
                    print(f"tap raw={touch.raw} screen={p} page={dash.page}", flush=True)


if __name__ == "__main__":
    main()
