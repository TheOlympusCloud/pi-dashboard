#!/usr/bin/env python3
"""Dashboard for the Adafruit PiTFT 3.5" (fbtft, 480x320 RGB565) with STMPE610 touch.

Standard library only. Draws into a back buffer and copies just the changed
bands into the mmapped framebuffer; fbtft's deferred I/O then sends only those
lines over SPI. Between updates the process sleeps in select().

Every page fills the screen; a horizontal swipe moves to the next or previous
page. The Agents page is a 1-bit scene (assets/agents): only the lines that
changed are repainted, at most once per TICK_MS, and only while it is shown.
"""

import json
import math
import mmap
import os
import re
import select
import socket
import struct
import time
import zlib

W, H = 480, 320
ROW_H, ROWS = 32, 10
MAX_PAGES = 4
SWIPE_PX = 80  # horizontal travel that turns a press into a page change
BADGE = (W - 9, 4, 8, 8)  # x, y, w, h of the red mark shown while the aggregator is unreachable, right of row values
FB_NAME, TOUCH_NAME = "fb_hx8357d", "stmpe-ts"
SMALL_FONT, BIG_FONT = (
    f"/usr/share/consolefonts/{n}.psf.gz" for n in ("Uni2-TerminusBold16", "Uni2-TerminusBold24x12")
)
ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "agents")
TICK_MS = 100  # frame budget: fbtft shows at most ~10 Agents loop frames a second (measured), so never draw faster
MAX_AGENTS, MAX_TITLE = 32, 200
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

    def lines(self, y, lines):
        """Sets whole lines from line y on; each line is w RGB565 pixels."""
        o, data = y * self.w * 2, b"".join(lines)
        self.buf[o : o + len(data)] = data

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
    for p in doc["pages"][:MAX_PAGES]:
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
    """Turns evdev events from the resistive panel into presses: (start, end) at screen coordinates."""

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

    def map(self, rx, ry):
        x0, x1, y0, y1, swap = self.cal
        if swap:
            rx, ry = ry, rx
        x = (rx - x0) * self.w // (x1 - x0)
        y = (ry - y0) * self.h // (y1 - y0)
        return min(max(x, 0), self.w - 1), min(max(y, 0), self.h - 1)


def _median(points):
    mid = len(points) // 2
    return sorted(p[0] for p in points)[mid], sorted(p[1] for p in points)[mid]


def iter_events(data):
    for _, _, etype, code, value in EV.iter_unpack(data):
        yield etype, code, value


_UNDRAWN = object()


class Dashboard:
    """Page state plus banded drawing: a band is repainted only when what it shows has changed."""

    def __init__(self, screen, font, panel=None):
        self.s, self.font, self.panel = screen, font, panel
        self.pages, self.page = [], 0
        self.failing, self.badge = False, False
        self.drawn = {}

    def set_data(self, pages, now):
        self.pages, self.failing = pages, False
        self.page = min(self.page, len(pages) - 1)

    def set_error(self):
        self.failing = True

    def swipe(self, start, end):
        """A press from start to end: swiping left shows the next page, right the previous; pages wrap around."""
        dx, dy = end[0] - start[0], end[1] - start[1]
        if self.pages and abs(dx) >= SWIPE_PX and abs(dx) > abs(dy):
            self.page = (self.page + (1 if dx < 0 else -1)) % len(self.pages)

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

    def draw(self, now):
        """Repaint and flush the bands whose content changed; returns their (y0, y1)."""
        agents, done = self.agents(), []
        if self.badge and not self.failing:  # back online: repaint what the mark covers
            self.badge = False
            self.drawn.pop(0, None)
            if self.panel:
                self.panel.reset()
        if agents is None:
            if self.panel:
                self.panel.reset()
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


class Art:
    """Agents scene assets in the format of assets/agents/README.md, turned into RGB565 screen lines.

    The panel spans the screen's width from line y to end; the scene fills its top and the text starts at text_y.
    scenes[state] is the scene as full-width lines; loop is (first line, frames, frame ms) for the part of the
    working scene that moves, each frame the full-width lines it covers. labels are (name, NAME, x, y) and task is
    (x, y, chars, cycle ms), all on screen. Raises ValueError for anything that would draw wrongly.
    """

    def __init__(self, root, font):
        m = json.loads(_read(f"{root}/manifest.json"))
        panel, scene, cell = m["panel"], m["scene"], m["font"]
        if (cell["cell_w"], cell["cell_h"]) != (font.w, font.h):
            raise ValueError(f"the art is laid out in {cell['cell_w']}x{cell['cell_h']} cells, not {font.w}x{font.h}")
        if (panel["x"], panel["w"]) != (0, W) or not 0 <= panel["y"] <= H - panel["h"]:
            raise ValueError(f"the panel {panel} is not the screen's full width on the screen")
        if (scene["x"], scene["y"], scene["w"]) != (0, 0, W) or not 0 < scene["h"] <= panel["h"]:
            raise ValueError("the scene must fill the panel's width from its top")
        colors = {k: rgb565(*v) for k, v in m["colors"].items()}
        paper, ink, h = colors["paper"], colors["ink"], scene["h"]
        self.y, self.end, self.text_y = panel["y"], panel["y"] + panel["h"], panel["y"] + h
        bits = [b"".join(ink if b >> (7 - i) & 1 else paper for i in range(8)) for b in range(256)]

        def lines(path, w, h):
            """A binary PBM of w x h px as RGB565 lines; a set bit is ink."""
            data, stride = _read(f"{root}/{path}"), (w + 7) // 8
            head = re.match(rb"P4\s+(\d+)\s+(\d+)\s", data)
            if not head or (int(head[1]), int(head[2])) != (w, h) or len(data) - head.end() != stride * h:
                raise ValueError(f"{path} is not a {w}x{h} binary PBM")
            px = b"".join(map(bits.__getitem__, data[head.end() :]))
            return [px[o : o + w * 2] for o in range(0, h * stride * 16, stride * 16)]

        states = scene["states"]
        self.scenes = {s: lines(states[s]["image"], W, h) for s in ("idle", "blocked", "working")}
        loop, still = states["working"]["loop"], self.scenes["working"]
        x, y, w, lh, n, ms = (loop[k] for k in ("x", "y", "w", "h", "frames", "frame_ms"))
        if not (0 <= x and x + w <= W and 0 <= y and y + lh <= h and n > 0 and ms >= TICK_MS):
            raise ValueError(f"the working loop leaves the scene or is faster than {TICK_MS} ms a frame")
        raw = lines(loop["file"], w, lh * n)
        frames = [
            [still[y + r][: x * 2] + raw[f * lh + r] + still[y + r][(x + w) * 2 :] for r in range(lh)] for f in range(n)
        ]
        self.loop = (y, frames, ms)

        def place(box, chars, what):
            """Screen position of a text box, which must lie in the panel below the scene."""
            bx, by = box["x"], box["y"] + self.y
            if not (0 <= bx and bx + chars * font.w <= W and self.text_y <= by and by + font.h <= self.end):
                raise ValueError(f"{what} is not in the panel below the scene")
            return bx, by

        self.labels = [
            (a["name"].lower(), a["name"].upper(), *place(a["label"], len(a["name"]), a["name"])) for a in m["agents"]
        ]
        t = m["task"]
        if t["cycle_ms"] < TICK_MS:
            raise ValueError(f"the task line changes faster than every {TICK_MS} ms")
        self.task = (*place(t, t["chars"], "the task line"), t["chars"], t["cycle_ms"])
        looks = {"inverted": (paper, ink), **{k: (c, paper) for k, c in colors.items()}}
        if any(m["labels"].get(s) not in looks for s in ("idle", "working", "blocked")):
            raise ValueError(f"labels {m['labels']} need a colour for idle, working and blocked")
        self.looks = {s: looks[m["labels"][s]] for s in ("idle", "working", "blocked")}
        self.paper, self.ink = paper, ink


def task_line(agent, width):
    """'NAME  ISSUE title' for the task line, cut to width with a '~' at the end."""
    name, _, issue, title = agent
    text = f"{name.upper()}  " + " ".join(p for p in (issue, title) if p)
    return text if len(text) <= width else text[: width - 1] + "~"


SCENE_STATE = {"working": "working", "idle": "idle"}  # any other Multica agent status counts as blocked


class Panel:
    """The Agents page: one scene for all agents (working if any works, else blocked if any is, else idle), their
    names coloured by state, and a task line that cycles through the agents with a task.

    The panel remembers the scene lines on screen, so a draw repaints only the band from the first to the last line
    that differs: the whole scene on a state change, while working the lines of the loop that moved. fbtft sends
    a band as one range of lines anyway. The text under the scene is repainted whole when a colour or the task
    changes. wake says when the next frame or task is due.
    """

    def __init__(self, screen, font, art):
        self.s, self.font, self.art = screen, font, art
        self.reset()

    def reset(self):
        """Forget what is on screen: the next draw paints everything."""
        self.shown, self.text, self.state, self.agents, self.wake = None, None, None, None, None

    def draw(self, agents, now):
        """Repaint what changed by `now` (monotonic seconds); returns the flushed bands."""
        art, ms = self.art, int(now * 1000)
        feed = {a[0].lower(): a[1] for a in agents}
        missing = "idle" if feed else "unknown"  # an empty feed means no data yet, not all idle
        looks = tuple(SCENE_STATE.get(feed.get(name, missing), "blocked") for name, *_ in art.labels)
        states = {*looks, *(SCENE_STATE.get(s, "blocked") for s in feed.values())}
        state = next(s for s in ("working", "blocked", "idle") if s in states)
        if state != self.state:
            self.state, self.loop_epoch = state, ms
        if agents != self.agents:  # the task line starts again from its first agent
            self.agents, self.task_epoch = agents, ms
            self.tasks = [task_line(a, art.task[2]) for a in agents if a[2] or a[3]]
        lines, due = art.scenes[state], []
        if state == "working":
            y, frames, frame_ms = art.loop
            n = (ms - self.loop_epoch) // frame_ms
            lines = lines[:y] + frames[n % len(frames)] + lines[y + len(frames[0]) :]
            due.append(self.loop_epoch + (n + 1) * frame_ms)
        task, cycle_ms = "", art.task[3]
        if self.tasks:
            n = (ms - self.task_epoch) // cycle_ms
            task = self.tasks[n % len(self.tasks)]
            if len(self.tasks) > 1:
                due.append(self.task_epoch + (n + 1) * cycle_ms)
        self.wake = min(due) / 1000 if due else None

        bands = []
        if self.shown is None:  # the screen around the panel
            for y0, y1 in ((0, art.y), (art.end, H)):
                if y0 < y1:
                    self.s.fill(0, y0, W, y1 - y0, art.paper)
                    bands.append((y0, y1))
        changed = [i for i, x in enumerate(lines) if self.shown is None or x != self.shown[i]]
        self.shown = lines
        if changed:
            y0, y1 = changed[0], changed[-1] + 1
            self.s.lines(art.y + y0, lines[y0:y1])
            bands.append((art.y + y0, art.y + y1))
        if (looks, task) != self.text:
            self.text = looks, task
            s, f, (x, y, chars, _) = self.s, self.font, art.task
            s.fill(0, art.text_y, W, art.end - art.text_y, art.paper)
            for (_, name, lx, ly), look in zip(art.labels, looks):
                s.text(lx, ly, name, f, *art.looks[look])
            s.text(x + (chars - len(task)) * f.w // 2, y, task, f, art.ink, art.paper)
            bands.append((art.text_y, art.end))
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

    dash, touch = Dashboard(screen, big, panel), Touch(cal, W, H)
    next_poll, was_ok = 0.0, None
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
        dash.draw(time.monotonic())
        now, frame = time.monotonic(), dash.next_frame()
        wait = min(next_poll - now, 60 if frame is None else frame - now + 0.001)
        if select.select([touch_fd], [], [], max(wait, 0))[0]:
            for ev in iter_events(os.read(touch_fd, EV.size * 64)):
                p = touch.feed(*ev)
                if p:
                    dash.swipe(*p)
                    print(f"press raw={touch.raw} screen={p} page={dash.page}", flush=True)


if __name__ == "__main__":
    main()
