#!/usr/bin/env python3
"""Dashboard for the Adafruit PiTFT 3.5" (fbtft, 480x320 RGB565) with STMPE610 touch.

Standard library only. Draws into a back buffer and copies just the changed
bands into the mmapped framebuffer; fbtft's deferred I/O then sends only those
lines over SPI. Between updates the process sleeps in select().

The Agents page is a character-cell scene (assets/agents): only rows with
changed cells are repainted, at most once per TICK, and only while it is shown.
"""

import functools
import heapq
import json
import math
import mmap
import os
import select
import socket
import struct
import textwrap
import time
import types
import zlib

W, H = 480, 320
STATUS_H, ROW_H, ROWS = 24, 30, 8
TABS_Y = STATUS_H + ROW_H * ROWS
MAX_TABS = 4
FB_NAME, TOUCH_NAME = "fb_hx8357d", "stmpe-ts"
# FullGreek is the only 8x16 Terminus charset on the Pi with the block glyphs (▀▄▌▐) the agent art uses
SMALL_FONT, BIG_FONT = (
    f"/usr/share/consolefonts/{n}.psf.gz" for n in ("FullGreek-TerminusBold16", "Uni2-TerminusBold24x12")
)
ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "agents")
TICK_MS, PAGE_S = 500, 4  # frame budget: at most 2 panel redraws a second; a long task title shows a page for 4 s
MAX_AGENTS, MAX_TITLE = 32, 200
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
        self.raw, self.map, self.cache, self.row_cache = raw, {}, {}, {}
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

    def rows(self, ch, fg, bg):
        """The glyph as a tuple of pixel rows, so cells of any colours can be painted side by side (Screen.cells)."""
        key = (self.map.get(ch, self.fallback), fg, bg)
        r = self.row_cache.get(key)
        if r is None:
            g, n = self.glyph(ch, fg, bg), self.w * 2
            r = self.row_cache[key] = tuple(g[i : i + n] for i in range(0, len(g), n))
        return r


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

    def cells(self, x, y, glyphs):
        """Paints glyphs given as pixel rows (Font.rows) side by side from (x, y); the joins run in C."""
        n = len(glyphs) * len(glyphs[0][0])
        for r, parts in enumerate(zip(*glyphs)):
            o = ((y + r) * self.w + x) * 2
            self.buf[o : o + n] = b"".join(parts)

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
    return None if math.isnan(v) else min(max(v, 0.0), 1.0)


ROW_STATE = {"working": "busy", "idle": "ok"}  # agent status -> row colour, for when the agent art is missing


def normalise(doc):
    """Aggregator JSON -> [(title, ((name, value, state, progress), ...), agents), ...]; raises on a bad shape.

    agents is None, or ((name, status, issue, title), ...) for an Agents page; its items mirror the agents as rows.
    """
    pages = []
    for p in doc["pages"][:MAX_TABS]:
        agents, raw = None, p.get("items")
        if "agents" in p:
            agents = tuple(
                (
                    str(a.get("name", "")),
                    str(a.get("status", "")),
                    str(a.get("issue", "")),
                    str(a.get("title", ""))[:MAX_TITLE],
                )
                for a in p["agents"][:MAX_AGENTS]
            )
            raw = [
                {"name": n, "value": issue or status, "state": ROW_STATE.get(status, "err")}
                for n, status, issue, _ in agents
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

    def __init__(self, screen, small, big, panel=None):
        self.s, self.small, self.big, self.panel = screen, small, big, panel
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

    def agents(self):
        """The current page's agents when they are drawn as the scene; None when the page draws rows."""
        return self.pages[self.page][2] if self.panel and self.pages else None

    def next_frame(self):
        """Monotonic time of the next scene change, or None when nothing animates."""
        return self.panel.wake if self.agents() is not None else None

    def row(self, i):
        items = self.pages[self.page][1] if self.pages else ()
        if i == ROWS - 1 and len(items) > ROWS:
            return f"+{len(items) - ROWS + 1} more", "", "", None
        return items[i] if i < len(items) else None

    def draw(self, now, clock):
        """Repaint and flush the bands whose content changed; returns their (y0, y1)."""
        agents = self.agents()
        bands = [(0, STATUS_H, (*self.status(now), clock), self._status)]
        if agents is None:
            bands += [(STATUS_H + i * ROW_H, STATUS_H + (i + 1) * ROW_H, self.row(i), self._row) for i in range(ROWS)]
        bands.append((TABS_Y, self.s.h, (tuple(p[0] for p in self.pages), self.page), self._tabs))
        done = []
        for y0, y1, key, paint in bands:
            if self.drawn.get(y0, _UNDRAWN) != key:
                paint(y0, y1, key)
                self.s.flush(y0, y1)
                self.drawn[y0] = key
                done.append((y0, y1))
        if agents is None:
            if self.panel:
                self.panel.reset()
        else:
            for i in range(ROWS):  # the scene covers the rows: repaint them when a rows page comes back
                self.drawn.pop(STATUS_H + i * ROW_H, None)
            done += self.panel.draw(agents, now)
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


class Art:
    """Agents scene assets in the format of assets/agents/README.md, checked and turned into RGB565 cells.

    background[row][col] is (glyph, fg, bg); a sprite frame is rows of (glyph, fg), with None where transparent.
    Raises ValueError for anything that would draw wrongly.
    """

    def __init__(self, root, font):
        m = json.loads(_read(f"{root}/manifest.json"))
        cols, rows = m["grid"]["cols"], m["grid"]["rows"]
        if (m["cell"]["w"], m["cell"]["h"], cols * font.w, rows * font.h) != (font.w, font.h, W, TABS_Y - STATUS_H):
            raise ValueError(f"a {cols}x{rows} grid of {m['cell']} cells does not fill the panel in {font.w}x{font.h}")
        pal = {k: rgb565(*v) for k, v in m["palette"].items()}

        def colour(key, default):
            c = default if key in ". " else pal.get(key)
            if c is None:
                raise ValueError(f"unknown colour key {key!r}")
            return c

        fg0, bg0 = colour(m["default_fg"], None), colour(m["default_bg"], None)
        lines = _read(f"{root}/{m['background']['file']}").decode().split("\n")
        if len(lines) < 3 * rows or any(len(x) > cols for x in lines[: 3 * rows]):
            raise ValueError(f"background must be 3 layers of {rows} lines, each at most {cols} cells")
        g = [x.ljust(cols) for x in lines[:rows]]
        f, b = ([x.ljust(cols, ".") for x in lines[i * rows : (i + 1) * rows]] for i in (1, 2))
        self.background = [
            [(g[r][c], colour(f[r][c], fg0), colour(b[r][c], bg0)) for c in range(cols)] for r in range(rows)
        ]

        sw, sh, clear = m["sprite"]["w"], m["sprite"]["h"], m["sprite"].get("transparent", " ")
        self.sprite_w, self.sprite_h, self.slots = sw, sh, []
        for a in m["agents"]:
            own, frames, text, i = colour(a["color"], None), {}, _read(f"{root}/{a['file']}").decode().split("\n"), 0
            while i < len(text):
                line, i = text[i], i + 1
                if line.startswith("@"):
                    block, i = text[i : i + 2 * sh], i + 2 * sh
                    if len(block) < 2 * sh or any(len(x) > sw for x in block):
                        raise ValueError(f"{a['file']} {line}: frame is not {sw}x{sh} glyphs and colours")
                    frames[line[1:].strip()] = [
                        [
                            None if ch == clear else (ch, colour(k, own))
                            for ch, k in zip(gl.ljust(sw), kl.ljust(sw, "."))
                        ]
                        for gl, kl in zip(block[:sh], block[sh:])
                    ]
                elif line and not line.startswith("#"):
                    raise ValueError(f"{a['file']} line {i}: text outside a frame")
            states = {}
            for state in ("idle", "working", "blocked"):
                names = a["states"].get(state)
                if not names or any(n not in frames for n in names):
                    raise ValueError(f"{a['name']}: state {state!r} has missing frames")
                states[state] = (names, int(m["frame_ms"].get(state, 0)))
                if states[state][1] < 0:
                    raise ValueError(f"frame_ms for {state!r} is negative")
            col, row = a["slot"]["col"], a["slot"]["row"]
            marker, task = (
                (a["marker"]["col"], a["marker"]["row"]),
                (a["task"]["col"], a["task"]["row"], a["task"]["width"]),
            )
            if not (
                0 <= col <= cols - sw
                and 0 <= row <= rows - sh
                and 0 <= marker[0] < cols
                and 0 <= marker[1] < rows
                and 1 <= task[2] <= cols - task[0]
                and 0 <= task[0]
                and 0 <= task[1] < rows
            ):
                raise ValueError(f"{a['name']}: sprite, marker or task is off the grid")
            self.slots.append(
                types.SimpleNamespace(
                    name=a["name"].lower(), col=col, row=row, frames=frames, states=states, marker=marker, task=task
                )
            )
        self.markers = {
            s: (m["markers"][s]["glyph"], colour(m["markers"][s]["fg"], None)) for s in ("idle", "working", "blocked")
        }
        self.ambient = []
        for spot in m.get("ambient", []):
            frames = [(fr["glyph"], colour(fr["fg"], fg0), int(fr["ms"])) for fr in spot["frames"]]
            if (
                not frames
                or min(fr[2] for fr in frames) <= 0
                or not (0 <= spot["col"] < cols and 0 <= spot["row"] < rows)
            ):
                raise ValueError(f"ambient spot {spot.get('name')}: bad frames or off the grid")
            self.ambient.append(types.SimpleNamespace(col=spot["col"], row=spot["row"], frames=frames))


@functools.lru_cache(maxsize=64)
def task_pages(issue, title, width):
    """'ISSUE title' cut at word breaks into pages of at most width cells; the issue id stays on every page.

    Pages instead of a marquee: a marquee repaints the whole line every step, a page flip once every PAGE_S.
    """
    text = f"{issue} {title}".strip()
    if len(text) <= width:
        return (text,)
    head = f"{issue} " if issue and len(issue) < width // 2 else ""
    return tuple(head + line for line in textwrap.wrap(title if head else text, width - len(head))) or (text[:width],)


SCENE_STATE = {"working": "working", "idle": "idle"}  # any other Multica agent status draws the blocked frames


class Panel:
    """The Agents page: Art as a grid of character cells.

    Each element (ambient spot, sprite, marker, task line) has a timeline of frames, and a queue orders the
    elements by when their next frame is due. A draw handles only the due elements, finds the cells that differ
    from the screen, and repaints each touched row from its first to its last changed cell. Time is quantised to
    TICK_MS, so changes that fall in one tick share one flush; wake says when the next change is due.
    """

    def __init__(self, screen, font, art):
        self.s, self.font, self.art, self.composed = screen, font, art, {}
        self.reset()

    def reset(self):
        """Forget what is on screen: the next draw paints every cell."""
        self.cells, self.shown, self.wake, self.agents, self.timeline, self.queue = {}, {}, None, None, [], []

    def draw(self, agents, now):
        """Repaint what changed by tick `now` (monotonic seconds); returns the flushed bands."""
        ms = int(now * 1000) // TICK_MS * TICK_MS
        self.pending = {}
        if not self.cells:
            self._put((c, r, cell) for r, line in enumerate(self.art.background) for c, cell in enumerate(line))
        if agents != self.agents:  # timelines restart, so a new task title starts on its first page
            self.agents, self.timeline, self.epoch = agents, self._timeline(agents), ms
            self.queue = [(ms, i) for i in range(len(self.timeline))]  # (due ms, element index), a heap
        while self.queue and self.queue[0][0] <= ms:
            i = heapq.heappop(self.queue)[1]
            name, frames, cycle = self.timeline[i]
            pos, k = (ms - self.epoch) % cycle if cycle else 0, 0
            while k + 1 < len(frames) and frames[k + 1][0] <= pos:
                k += 1
            _, key, cells, args = frames[k]
            self._show(name, key, cells, *args)
            if cycle:
                heapq.heappush(self.queue, (ms - pos + (frames[k + 1][0] if k + 1 < len(frames) else cycle), i))
        self.wake = -(-self.queue[0][0] // TICK_MS) * TICK_MS / 1000 if self.queue else None
        return self._paint()

    def _timeline(self, agents):
        """(element, frames, cycle ms or 0 when still) per element; a frame is (start ms, key, cells, args)."""
        art, page_ms, out = self.art, PAGE_S * 1000, []
        for i, spot in enumerate(art.ambient):
            under, frames, start = art.background[spot.row][spot.col], [], 0
            for ch, fg, length in spot.frames:
                frames.append((start, (ch, fg), self._one, (spot.col, spot.row, (ch, fg, under[2]))))
                start += length
            out.append((("spot", i), frames, start))
        feed = {a[0].lower(): a for a in agents}
        missing = ("", "idle" if feed else "unknown", "", "")  # an empty feed means no data yet, not all idle
        for slot in art.slots:
            _, status, issue, title = feed.get(slot.name, missing)
            state = SCENE_STATE.get(status, "blocked")
            names, length = slot.states[state]
            names = names if length else names[:1]
            frames = [(i * length, n, self._sprite, (slot, n)) for i, n in enumerate(names)]
            out.append((("sprite", slot.name), frames, length * len(names) if len(names) > 1 else 0))
            mark, under = art.markers[state], art.background[slot.marker[1]][slot.marker[0]]
            out.append((("marker", slot.name), [(0, state, self._one, (*slot.marker, (*mark, under[2])))], 0))
            pages, fg = task_pages(issue, title, slot.task[2]), RED if state == "blocked" else FG
            frames = [(i * page_ms, (p, fg), self._text, (slot.task, p, fg)) for i, p in enumerate(pages)]
            out.append((("task", slot.name), frames, page_ms * len(pages) if len(pages) > 1 else 0))
        return out

    def _show(self, element, key, cells, *args):
        if self.shown.get(element, _UNDRAWN) != key:
            self.shown[element] = key
            self._put(cells(*args))

    @staticmethod
    def _one(col, row, cell):
        return [(col, row, cell)]

    def _put(self, cells):
        for c, r, cell in cells:
            if self.cells.get((c, r)) != cell:
                self.cells[c, r] = cell
                span = self.pending.setdefault(r, [c, c])
                span[0], span[1] = min(span[0], c), max(span[1], c)

    def _sprite(self, slot, frame):
        out = self.composed.get((slot.name, frame))  # the background under a sprite never changes
        if out is None:
            out = self.composed[slot.name, frame] = []
            for r, line in enumerate(slot.frames[frame]):
                for c, cell in enumerate(line):
                    under = self.art.background[slot.row + r][slot.col + c]
                    out.append((slot.col + c, slot.row + r, under if cell is None else (*cell, under[2])))
        return out

    def _text(self, task, text, fg):
        col, row, width = task
        line = self.art.background[row]
        return [
            (col + i, row, (text[i], fg, line[col + i][2]) if i < len(text) else line[col + i]) for i in range(width)
        ]

    def _paint(self):
        """Paints each touched row from its first to its last changed cell, flushes those rows; returns the bands.

        One span per row: on the B+ a Python call per run of cells costs more than repainting a few unchanged ones.
        """
        f, bands = self.font, []
        for r in sorted(self.pending):
            (c0, c1), y = self.pending[r], STATUS_H + r * f.h
            self.s.cells(c0 * f.w, y, [f.rows(*self.cells[c, r]) for c in range(c0, c1 + 1)])
            if bands and bands[-1][1] == y:
                bands[-1] = (bands[-1][0], y + f.h)
            else:
                bands.append((y, y + f.h))
        for y0, y1 in bands:
            self.s.flush(y0, y1)
        return bands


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
    small, big = (Font(zlib.decompress(_read(f), 31)) for f in (SMALL_FONT, BIG_FONT))
    screen = Screen(W, H, fb)
    try:
        panel = Panel(screen, small, Art(ART, small))
    except Exception as e:  # noqa: BLE001 - the Agents page then shows the agents as rows
        print(f"agent art not loaded: {type(e).__name__}: {e}", flush=True)
        panel = None

    dash, touch = Dashboard(screen, small, big, panel), Touch(cal, W, H)
    next_poll, was_ok = 0.0, None
    while True:
        now = time.monotonic()
        if now >= next_poll:
            next_poll = now + poll
            # shortcut: the fetch blocks taps for up to 2 s while the aggregator is unreachable; thread it if noticeable
            try:
                dash.set_data(normalise(json.loads(fetch(url, 2))), now)
                ok, why = True, "ok"
            except Exception as e:  # noqa: BLE001 - any failed or malformed response only means "offline"
                dash.set_error()
                ok, why = False, f"unreachable: {type(e).__name__}: {e}"
            if ok != was_ok:
                print(f"aggregator {why}", flush=True)
                was_ok = ok
        dash.draw(time.monotonic(), time.strftime("%H:%M"))
        now, frame = time.monotonic(), dash.next_frame()
        wait = min(next_poll - now, 60.2 - time.time() % 60, 60 if frame is None else frame - now + 0.001)
        if select.select([touch_fd], [], [], max(wait, 0))[0]:
            for ev in iter_events(os.read(touch_fd, EV.size * 64)):
                p = touch.feed(*ev)
                if p:
                    dash.tap(*p)
                    print(f"tap raw={touch.raw} screen={p} page={dash.page}", flush=True)


if __name__ == "__main__":
    main()
