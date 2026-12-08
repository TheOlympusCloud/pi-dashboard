"""The Lab page: the Proxmox host as ProxMenux Monitor sees it, in the Lab design (its sprites are in assets/lab).

The aggregator reads ProxMenux (README: Lab page) and serves one object; parse() checks it and lists the screens:
an overview with ring gauges, a network tree per bridge with every guest as a node, the guests, storage, sensors and
alerts. A swipe up or down moves a screen. The screens are drawn by the design's own code (the functions below
Canvas, ported from the design's drawing script) through Canvas, its drawing kit on the Pi's RGB565 back buffer:
rectangles, the house halftone, 1-bit sprites and Terminus text. On a network screen, comet-shaped pulses run along
each busy guest's line, faster and longer the more it sends or receives (downloads in ink towards the guest, uploads
in gold back), 5 times a second inside rows 26-210; only the lines they change are repainted. Standard library only;
it runs on the Pi.
"""

import collections
import itertools
import json
import math
import os
import re

from agents_scene import Glyphs, read_pbm

W, H = 480, 320
PAPER, INK, GOLD = 0, 1, 2
RGB = ((0, 0, 0), (222, 214, 204), (226, 172, 58))  # paper and ink as in assets/agents; GOLD as in agents_scene
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))  # the Agents art's 4x4 ordered dither
ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "lab")
TICK = 0.2  # seconds between frames of the network's pulses: 5 a second; 10 would take half the B+ with real traffic


def _rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")


def _runs(rows, w):
    """Each row of w-bit ints (leftmost pixel in the top bit) as its runs of set pixels: [(start, end), ...]."""
    out = []
    for r in rows:
        bits, runs, x = format(r, f"0{w}b"), [], 0
        while (x := bits.find("1", x)) >= 0:
            end = bits.find("0", x)
            end = w if end < 0 else end
            runs.append((x, end))
            x = end
        out.append(runs)
    return out


Sprite = collections.namedtuple("Sprite", "w h runs mask colour")  # mask: runs to clear to paper first, or None


def load_sprites(root=ART):
    """assets/lab/manifest.json -> {name: Sprite}."""
    with open(os.path.join(root, "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    out = {}
    for name, spec in manifest.items():
        w, h, rows = read_pbm(os.path.join(root, spec["file"]))
        if (w, h) != (spec["w"], spec["h"]):
            raise ValueError(f"{name} is {w}x{h}, not {spec['w']}x{spec['h']}")
        mask = _runs(read_pbm(os.path.join(root, spec["mask"]))[2], w) if "mask" in spec else None
        out[name] = Sprite(w, h, _runs(rows, w), mask, GOLD if spec.get("colour") == "gold" else INK)
    return out


class Canvas:
    """The design's drawing kit (rect, frame, tone, sprite, text, bar) on the Pi's RGB565 back buffer, clipped to the
    screen. covering() starts marking the pixels drawn from then on in cover: the network's pulses run under them."""

    def __init__(self, screen, fonts, sprites):
        self.s, self.buf, self.fonts, self.sprites = screen, screen.buf, fonts, sprites
        self.rgb = [_rgb565(*c) for c in RGB]
        self.runs = {}  # (font, character) -> runs of its glyph's rows
        self.cover, self.flows = None, []

    def covering(self):
        self.cover = bytearray(W * H)

    def _span(self, x0, x1, y, colour):
        x0, x1 = max(x0, 0), min(x1, W)
        if 0 <= y < H and x1 > x0:
            o = (y * W + x0) * 2
            self.buf[o : o + 2 * (x1 - x0)] = self.rgb[colour] * (x1 - x0)
            if self.cover is not None:
                self.cover[y * W + x0 : y * W + x1] = b"\1" * (x1 - x0)

    def rect(self, x, y, w, h, colour=INK):
        for r in range(max(y, 0), min(y + h, H)):
            self._span(x, x + w, r, colour)

    def frame(self, x, y, w, h, colour=INK, level=16):
        for a, b, c, d in ((x, y, w, 1), (x, y + h - 1, w, 1), (x, y, 1, h), (x + w - 1, y, 1, h)):
            self.tone(a, b, c, d, level, colour)

    def tone(self, x, y, w, h, level, colour=INK):
        """Halftone fill: only the dither's set pixels are drawn (BAYER[y & 3][x & 3] < level, screen x and y)."""
        x0, x1, lo, hi = max(x, 0), min(x + w, W), self.rgb[colour][:1], self.rgb[colour][1:]
        for r in range(max(y, 0), min(y + h, H)):
            for i in range(4):
                if BAYER[r & 3][i] < level:
                    start = x0 + ((i - x0) & 3)
                    n = len(range(start, x1, 4))
                    if n:
                        o, end = (r * W + start) * 2, (r * W + x1) * 2
                        self.buf[o:end:8], self.buf[o + 1 : end : 8] = lo * n, hi * n
                        if self.cover is not None:
                            self.cover[r * W + start : r * W + x1 : 4] = b"\1" * n

    def _runs(self, x, y, runs, colour):
        for k, row in enumerate(runs):
            for a, b in row:
                self._span(x + a, x + b, y + k, colour)

    def sprite(self, name, x, y, colour=None):
        """Draws a sprite: its mask cleared to paper, then its bits in colour. Each line goes in a few writes, as
        the chunks _chunks made once for this sprite and colour."""
        s = self.sprites[name]
        colour = s.colour if colour is None else colour
        for k, x0, chunk in self._chunks(name, s, colour):
            y1 = y + k
            a, b = max(x + x0, 0), min(x + x0 + len(chunk) // 2, W)
            if 0 <= y1 < H and b > a:
                o = (y1 * W + a) * 2
                self.buf[o : o + (b - a) * 2] = chunk[(a - x - x0) * 2 : (b - x - x0) * 2]
                if self.cover is not None:
                    self.cover[y1 * W + a : y1 * W + b] = b"\1" * (b - a)
        return s

    def _chunks(self, name, s, colour):
        """A sprite in a colour as [(line, x, RGB565 bytes)]: inside its mask's runs ink where set and paper
        elsewhere; its bits outside the mask on their own."""
        key = ("sprite", name, colour)
        if key not in self.runs:
            ink, paper, out = self.rgb[colour], self.rgb[PAPER], []
            for k, bits in enumerate(s.runs):
                on = {x for a, b in bits for x in range(a, b)}
                spans = s.mask[k] if s.mask else bits
                inside = {x for a, b in spans for x in range(a, b)}
                for a, b in spans:
                    out.append((k, a, b"".join(ink if x in on else paper for x in range(a, b))))
                for a, b in bits:
                    if s.mask and not inside.issuperset(range(a, b)):
                        out.append((k, a, ink * (b - a)))  # a bit outside the mask: drawn over whatever is there
            self.runs[key] = out
        return self.runs[key]

    def text(self, x, y, s, font="T", colour=INK, align="l", inverse=False, bg=PAPER):
        """Text on a plain background bg (on paper unless said): each line of its cells goes in one write, the B+
        draws a screen's text five times faster than glyph by glyph. A character the font lacks stays blank."""
        f = self.fonts[font]
        s = str(s)
        if align == "r":
            x -= len(s) * f.w
        elif align == "c":
            x -= len(s) * f.w // 2
        if inverse:
            self.rect(x - 1, y, len(s) * f.w + 2, f.h, colour)
            colour, bg = PAPER, colour
        cells = [self._glyph(font, ch, colour, bg) for ch in s]
        a, b = max(x, 0), min(x + len(s) * f.w, W)
        for r in range(max(y, 0), min(y + f.h, H)):
            if b > a:
                o = (r * W + a) * 2
                self.buf[o : o + (b - a) * 2] = b"".join(cell[r - y] for cell in cells)[(a - x) * 2 : (b - x) * 2]
                if self.cover is not None:
                    self.cover[r * W + a : r * W + b] = b"\1" * (b - a)
        return x, len(s) * f.w

    def _glyph(self, font, ch, colour, bg):
        """A character's cell as its lines of RGB565."""
        key = (font, ch, colour, bg)
        cell = self.runs.get(key)
        if cell is None:
            f = self.fonts[font]
            rows = f.rows(ch) if ch in f.f.map else [0] * f.h
            ink, paper = self.rgb[colour], self.rgb[bg]
            cell = self.runs[key] = [
                b"".join(ink if r >> (f.w - 1 - i) & 1 else paper for i in range(f.w)) for r in rows
            ]
        return cell

    def bar(self, x, y, w, h, frac, colour=INK, track=4):
        """A meter: halftone track, solid fill of ceil(frac * w) pixels."""
        self.tone(x, y, w, h, track, INK)
        fill = math.ceil(min(max(frac, 0.0), 1.0) * w)
        if fill:
            self.rect(x, y, fill, h, colour)
        return fill


def clip(s, n):
    s = str(s)
    return s if len(s) <= n else s[: n - 1] + "…"


# --- the screens, from the design's drawing script -------------------------------------------------------------------

GRID_X, GRID_PITCH, GRID_W = 8, 118, 110  # the four-column grid most screens share

# -- network geometry and motion --------------------------------------------
BAND = (26, 210)  # the only rows the pulses may touch (185 rows)
CHAIN_Y = 98  # pen row of the NIC - host - bridge line
NIC_XY, HOST_XY, BRIDGE_XY = (14, 85), (72, 79), (146, 85)
BUS_X = 196
RAIL_Y0, RAIL_PITCH = 30, 45
NODE_X0, NODE_PITCH, NODE_COLS, NODE_ROWS = 214, 30, 9, 4
NODE_CELLS = NODE_COLS * NODE_ROWS
PULSE_MIN = 2000  # B/s; below it a line has no pulse
PULSE_MAX_GUEST = 12  # guest pulses at once; the uplink adds two
TRIP = [(250e3, 2.5), (300e3, 1.8), (1e6, 1.4), (5e6, 1.0), (20e6, 0.75), (80e6, 0.5), (500e6, 0.3)]
A, B = [0, 1], [0, 0, 0, 1]
COMETS = [  # from this rate: head length, then the tail's pattern (1 = drawn)
    (2e3, 4, []),
    (10e3, 6, A * 2 + B),
    (100e3, 8, A * 3 + B * 2),
    (1e6, 12, A * 4 + B * 3),
]


def trip_time(rate):
    """Seconds a pulse takes to run its line: ProxMenux's table, with a
    straight line in log(rate) between its points."""
    if rate <= TRIP[0][0]:
        return TRIP[0][1]
    for (r0, t0), (r1, t1) in itertools.pairwise(TRIP):
        if rate <= r1:
            return t0 + (t1 - t0) * math.log(rate / r0) / math.log(r1 / r0)
    return TRIP[-1][1]


def comet(rate):
    head, tail = next((h, t) for r, h, t in reversed(COMETS) if rate >= r)
    return [1] * head + tail, head


def rate_parts(b):
    for unit, size in (("B/s", 1), ("kB/s", 1e3), ("MB/s", 1e6), ("GB/s", 1e9)):
        v = b / size
        if v < 999.5 or unit == "GB/s":
            return (f"{v:.0f}" if unit == "B/s" or v >= 99.95 else f"{v:.1f}"), unit


def rate(b):
    return " ".join(rate_parts(b))


def size_g(g):
    return f"{g / 1024:.1f}T" if g >= 1000 else (f"{g:.0f}G" if g >= 100 else f"{g:.1f}G")


def gib(b):
    v = b / 2**30
    return f"{v:.0f}" if v >= 10 else f"{v:.1f}"


def uptime_parts(s):
    if s < 3600:
        return f"{s // 60}m", f"{s % 60} s"
    if s < 86400:
        return f"{s // 3600}h", f"{s % 3600 // 60} min"
    return f"{s // 86400}d", f"{s % 86400 // 3600} h"


def wrap(text, width, lines):
    out, line = [], ""
    for word in text.split():
        if len(line) + len(word) + (1 if line else 0) <= width:
            line += (" " if line else "") + word
        else:
            out.append(line)
            line = word
    out.append(line)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = clip(out[-1] + " …", width) if len(out[-1]) + 2 <= width else out[-1][: width - 1] + "…"
    return out


def bad(status):
    return str(status).upper() in ("WARNING", "CRITICAL")


def severity_icon(status):
    return {"OK": "icon-ok", "INFO": "icon-info", "WARNING": "icon-warning", "CRITICAL": "icon-critical"}.get(
        str(status).upper(), "icon-info"
    )


def header(c, tag, index=None, total=None, host=""):
    c.rect(8, 3, 8 * len(tag) + 8, 18, GOLD)
    c.text(12, 4, tag, "T", PAPER, bg=GOLD)
    c.text(8 * len(tag) + 26, 4, host, "T", INK)
    if index:
        pager = ("↑" if index > 1 else "") + f"{index}/{total}" + ("↓" if index < total else "")
        c.text(472, 4, pager, "T", GOLD, "r")


def col(i):
    return GRID_X + GRID_PITCH * i


def empty(c, x, y, text="no data"):
    c.frame(x, y + 2, 7, 7, INK, 8)
    c.text(x + 12, y, text, "L", INK)


# -- 1 overview -------------------------------------------------------------
def gauge(c, i, frac, figure, label, detail, hot):
    x, y = col(i) + 17, 28
    c.sprite("gauge-track", x, y)
    level = min(24, math.ceil(frac * 24))
    if level > 0:
        c.sprite(f"gauge-{level:02d}", x, y, GOLD if hot else INK)
    c.text(x + 38, y + 24, figure, "B", GOLD if hot else INK, "c")
    c.text(x + 38, y + 60, label, "L", INK, "c")
    c.text(col(i) + 55, 108, clip(detail, 19), "L", INK, "c")


def overview(c, p):
    header(c, "PROXMOX", 1, p["_screens"], p["_host"])
    hottest = max(p["temps"], key=lambda t: t["now"]) if p["temps"] else None
    gauge(
        c,
        0,
        p["cpu"] / 100,
        f"{p['cpu']:.0f}%",
        "CPU",
        "load " + " ".join(f"{v:.2f}" for v in p["load"]),
        p["cpu"] >= 85,
    )
    gauge(
        c, 1, p["mem"] / 100, f"{p['mem']:.0f}%", "MEMORY", f"{p['mem_used']} of {p['mem_total']} GiB", p["mem"] >= 85
    )
    gauge(
        c,
        2,
        p["temp"] / 100,
        f"{p['temp']:.0f}°",
        "CPU TEMP",
        f"max {hottest['now']:.0f}° {hottest['name']}" if hottest else "",
        p["temp"] >= 80,
    )

    health = p["health"].upper()
    ok_checks = sum(1 for k in p["checks"] if k["status"] == "OK")
    emblem = {"OK": "emblem-ok", "WARNING": "emblem-warning", "CRITICAL": "emblem-critical"}.get(
        health, "emblem-warning"
    )
    c.sprite(emblem, col(3) + 31, 28)
    c.text(col(3) + 55, 82, clip(health, 13), "T", INK if health == "OK" else GOLD, "c")
    c.text(col(3) + 55, 108, f"{ok_checks} of {len(p['checks'])} checks OK", "L", INK, "c")

    if health == "OK":
        c.sprite("icon-ok", 8, 126)
        c.text(26, 126, "All health checks passed", "L", INK)
    else:
        c.sprite("icon-critical" if health == "CRITICAL" else "icon-warning", 8, 126)
        for i, line in enumerate(wrap(p["summary"], 74, 2)):
            c.text(26, 126 + 12 * i, line, "L", INK)
    c.tone(8, 156, 464, 1, 8)

    # guests
    guests = p["guests"]
    running = sum(1 for g in guests if g["status"] == "running")
    c.text(8, 162, "GUESTS", "L", GOLD)
    c.text(8, 176, f"{running}/{len(guests)}", "B", INK)
    c.text(8, 202, "running", "L", INK)
    for i, g in enumerate(guests[:32]):
        x, y = 88 + 9 * (i % 16), 179 + 9 * (i // 16)
        if g["status"] != "running":
            c.frame(x, y, 7, 7, INK)
        else:
            c.rect(x, y, 7, 7, GOLD if guest_hot(g) else INK)

    # network
    net = p["net"][0] if p["net"] else None
    c.text(244, 162, "NETWORK", "L", GOLD)
    if net:
        c.text(292, 162, clip(f"{net['name']} · {net['uplink']} {speed(net['speed'])}", 30), "L", INK)
        for x, arrow, key, colour in ((244, "↓", "rx", INK), (364, "↑", "tx", GOLD)):
            value, unit = rate_parts(net[key])
            c.text(x, 176, arrow + value, "B", colour)
            c.text(x + 12 * len(arrow + value) + 4, 186, unit, "L", colour)
        busy = sum(1 for g in net["guests"] if max(g["rx"], g["tx"]) >= PULSE_MIN)
        c.text(244, 202, f"{busy} of {len(net['guests'])} guests above 2 kB/s", "L", INK)
    else:
        empty(c, 244, 180, "no bridge")

    # small tiles
    up_big, up_small = uptime_parts(p["uptime"])
    security = next(
        (re.match(r"(\d+) security", k.get("reason", "")) for k in p["checks"] if k["name"] == "updates"), None
    )
    warn = sum(1 for a in p["alerts"] if bad(a["severity"]))
    look = sum(1 for d in p["disks"] if d["health"] != "healthy" or d["smart"] != "passed")
    tiles = (
        ("UPTIME", up_big, up_small, False, False),
        (
            "UPDATES",
            str(p["updates"]),
            f"{security.group(1)} security" if security else "pending",
            p["updates"] > 0,
            False,
        ),
        ("ALERTS", str(len(p["alerts"])), f"{warn} warning" if p["alerts"] else "none active", warn > 0, False),
        (
            "DISKS",
            str(len(p["disks"])),
            f"{look} need{'s' if look == 1 else ''} a look" if look else "all healthy",
            look > 0,
            look > 0,
        ),
    )
    for i, (label, figure, sub, hot, hot_sub) in enumerate(tiles):
        c.text(col(i), 222, label, "L", GOLD)
        c.text(col(i), 236, figure, "B", GOLD if hot else INK)
        c.text(col(i), 262, sub, "L", GOLD if hot_sub else INK)

    # storages
    c.tone(8, 280, 464, 1, 8)
    for i, s in enumerate(p["storages"][:4]):
        hot = s["pct"] >= 85 or s["status"] != "active"
        c.text(col(i), 286, clip(s["name"], 12), "L", INK)
        c.text(col(i) + GRID_W, 286, f"{s['pct']:.0f}%", "L", GOLD if hot else INK, "r")
        c.bar(col(i), 301, GRID_W, 8, s["pct"] / 100, GOLD if hot else INK)
    if not p["storages"]:
        empty(c, 8, 290, "no storages")


def guest_hot(g):
    return g["status"] == "running" and (g["cpu"] >= 85 or (g["maxmem"] and g["mem"] / g["maxmem"] >= 0.85))


def speed(mbit):
    if not mbit:
        return ""
    return f"{mbit / 1000:g}G" if mbit >= 1000 else f"{mbit}M"


# -- 2 network --------------------------------------------------------------
def pen_path(points):
    """Every pen position along a polyline of horizontal and vertical runs."""
    out = [points[0]]
    for (x0, y0), (x1, y1) in itertools.pairwise(points):
        n = abs(x1 - x0) + abs(y1 - y0)
        out += [(x0 + (x1 - x0) * k // n, y0 + (y1 - y0) * k // n) for k in range(1, n + 1)]
    return out


def shown_guests(net):
    """The guests drawn as nodes, in id order, and those folded into `+M`."""
    guests = sorted(net["guests"], key=lambda g: g["id"])
    if len(guests) <= NODE_CELLS:
        return guests, []
    by_traffic = sorted(guests, key=lambda g: (-(g["rx"] + g["tx"]), g["id"]))
    keep = {g["id"] for g in by_traffic[: NODE_CELLS - 1]}
    return [g for g in guests if g["id"] in keep], [g for g in guests if g["id"] not in keep]


def network_layout(net):
    nodes, rest = shown_guests(net)
    cells = [dict(g) for g in nodes]
    if rest:
        cells.append(
            {
                "id": None,
                "name": f"+{len(rest)}",
                "type": "more",
                "rx": sum(g["rx"] for g in rest),
                "tx": sum(g["tx"] for g in rest),
            }
        )
    for k, cell in enumerate(cells):
        row, column = divmod(k, NODE_COLS)
        cell["cx"], cell["rail"] = NODE_X0 + NODE_PITCH * column, RAIL_Y0 + RAIL_PITCH * row
        cell["path"] = pen_path(
            [
                (174, CHAIN_Y),
                (BUS_X, CHAIN_Y),
                (BUS_X, cell["rail"]),
                (cell["cx"] - 1, cell["rail"]),
                (cell["cx"] - 1, cell["rail"] + 4),
            ]
        )
    return cells


def network_pulses(net, cells):
    """(path, rate, direction, phase): the busiest guest flows, then the uplink."""
    flows = []
    for cell in cells:
        phase = ((cell["id"] or 0) * 37 % 100) / 100
        for key, back in (("rx", False), ("tx", True)):
            if cell[key] >= PULSE_MIN:
                flows.append((cell["path"], cell[key], back, phase + (0.5 if back else 0)))
    flows = sorted(flows, key=lambda f: -f[1])[:PULSE_MAX_GUEST]
    uplink = pen_path([(42, CHAIN_Y), (144, CHAIN_Y)])
    for key, back in (("rx", False), ("tx", True)):
        if net[key] >= PULSE_MIN and net["up"]:
            flows.append((uplink, net[key], back, 0.5 if back else 0.0))
    return flows


def draw_pulse(c, path, rate_bps, back, phase, t):
    pattern, head = comet(rate_bps)
    steps = path[::-1] if back else path
    u = (t / trip_time(rate_bps) + phase) % 1.0
    d = int(u * (len(steps) + len(pattern)))
    colour = GOLD if back else INK
    for k, on in enumerate(pattern):
        i = d - k
        if on and 0 <= i < len(steps):
            x, y = steps[i]
            if k < head:
                c.rect(x - 1, y - 1, 4, 4, colour)
            else:
                c.rect(x, y, 2, 2, colour)


def network(c, p, b=0, index=2):
    net = p["net"][b]
    header(c, "NETWORK", index, p["_screens"], p["_host"])
    cells = network_layout(net)
    active = lambda g: max(g["rx"], g["tx"]) >= PULSE_MIN

    # tracks: the trail of a 2x2 pen, in halftone 8
    last_rail = max(cell["rail"] for cell in cells) if cells else CHAIN_Y
    c.tone(42, CHAIN_Y, BUS_X - 42 + 2, 2, 8)
    if cells:
        c.tone(BUS_X, RAIL_Y0, 2, last_rail - RAIL_Y0 + 2, 8)
    for cell in cells:
        c.tone(BUS_X, cell["rail"], cell["cx"] + 1 - BUS_X, 2, 8)
        c.tone(cell["cx"] - 1, cell["rail"], 2, 6, 8)
    c.flows = network_pulses(net, cells)  # the Pi animates them over this screen
    c.covering()  # what is drawn from here on lies over the pulses

    # nodes over the tracks
    c.sprite("node-nic" if net["up"] else "node-nic-quiet", *NIC_XY)
    c.sprite("node-host", *HOST_XY, INK if p["health"].upper() == "OK" else GOLD)
    c.sprite("node-bridge" if net["up"] else "node-bridge-quiet", *BRIDGE_XY)
    for cell in cells:
        c.sprite(f"node-{cell['type']}" + ("" if active(cell) else "-quiet"), cell["cx"] - 10, cell["rail"] + 6)
        label = str(cell["id"]) if cell["id"] is not None else cell["name"]
        c.text(cell["cx"], cell["rail"] + 28, label, "L", INK, "c")

    c.text(28, 116, clip(net["uplink"] or "no uplink", 9), "L", INK, "c")
    c.text(28, 128, speed(net["speed"]) if net["up"] else "down", "L", INK if net["up"] else GOLD, "c")
    c.text(92, 122, clip(p["host"], 9), "T", INK, "c")
    c.text(160, 116, clip(net["name"], 9), "L", INK, "c")
    c.text(160, 128, f"{len(net['guests'])} guests", "L", INK, "c")
    for y, arrow, key, colour in ((30, "↓", "rx", INK), (150, "↑", "tx", GOLD)):
        value, unit = rate_parts(net[key])
        c.text(8, y, arrow + value, "B", colour)
        c.text(8 + 12 * len(arrow + value) + 4, y + 10, unit, "L", colour)

    c.tone(8, 213, 464, 1, 8)
    busy = sum(1 for g in net["guests"] if active(g))
    c.text(8, 218, "BUSIEST", "L", GOLD)
    c.text(472, 218, f"{busy} of {len(net['guests'])} guests above 2 kB/s", "L", INK, "r")
    top = sorted((g for g in net["guests"] if g["rx"] + g["tx"] > 0), key=lambda g: (-(g["rx"] + g["tx"]), g["id"]))[:4]
    for i, g in enumerate(top):
        y = 233 + 22 * i
        c.text(8, y + 3, f"{g['type'].upper()} {g['id']}", "L", INK)
        c.text(56, y, clip(g["name"], 20), "T", INK)
        c.text(344, y, "↓" + rate(g["rx"]), "T", INK, "r")
        c.text(472, y, "↑" + rate(g["tx"]), "T", GOLD, "r")
    if not top:
        empty(c, 8, 236, "no traffic")


# -- 3 guests ---------------------------------------------------------------
def guests(c, p, first=0, index=3):
    header(c, "GUESTS", index, p["_screens"], p["_host"])
    for k, g in enumerate(sorted(p["guests"], key=lambda g: g["id"])[first : first + 32]):
        x, y = col(k % 4), 28 + 36 * (k // 4)
        hot = guest_hot(g)
        _, w = c.text(x + 1 if g["type"] == "vm" else x, y, str(g["id"]), "L", INK, inverse=g["type"] == "vm")
        c.text(x + w + 6, y, clip(g["name"], (GRID_W - w - 6) // 6), "L", GOLD if hot else INK)
        if g["status"] != "running":
            c.tone(x, y + 14, GRID_W, 6, 2)
            c.text(x, y + 21, g["status"], "L", INK)
            continue
        mem = g["mem"] / g["maxmem"] if g["maxmem"] else 0
        c.bar(x, y + 14, 52, 6, g["cpu"] / 100, GOLD if g["cpu"] >= 85 else INK)
        c.bar(x + 58, y + 14, 52, 6, mem, GOLD if mem >= 0.85 else INK)
        c.text(x, y + 21, f"{g['cpu']:.0f}%", "L", GOLD if g["cpu"] >= 85 else INK)
        c.text(x + GRID_W, y + 21, f"{gib(g['mem'])}/{gib(g['maxmem'])}G", "L", GOLD if mem >= 0.85 else INK, "r")
    if not p["guests"]:
        empty(c, 8, 32, "no guests")


# -- 4 storage --------------------------------------------------------------
def storage(c, p, index=4):
    header(c, "STORAGE", index, p["_screens"], p["_host"])
    disks = sorted(p["disks"], key=lambda d: (d["health"] == "healthy" and d["smart"] == "passed", d["name"]))
    look = sum(1 for d in disks if d["health"] != "healthy" or d["smart"] != "passed")
    c.text(8, 26, "DISKS", "L", GOLD)
    c.text(
        472,
        26,
        f"{len(disks)} disks, {look} need{'s' if look == 1 else ''} a look"
        if look
        else f"{len(disks)} disks, all healthy",
        "L",
        GOLD if look else INK,
        "r",
    )
    shown = disks if len(disks) <= 8 else disks[:7]
    for k, d in enumerate(sorted(shown, key=lambda d: p["disks"].index(d))):
        x, y = col(k % 4), 40 + 48 * (k // 4)
        hot = d["health"] != "healthy" or d["smart"] != "passed"
        c.frame(x, y, GRID_W, 46, GOLD if hot else INK, 16 if hot else 8)
        c.sprite("icon-nvme" if d["name"].startswith("nvme") else "icon-disk", x + 3, y + 3, GOLD if hot else INK)
        c.text(x + 21, y + 3, clip(d["name"], 7), "T", GOLD if hot else INK)
        if d.get("temp") is not None:
            c.text(
                x + 107,
                y + 3,
                f"{d['temp']:.0f}°",
                "T",
                GOLD if d["temp"] >= 55 and not d["name"].startswith("nvme") or d["temp"] >= 70 else INK,
                "r",
            )
        c.text(x + 4, y + 20, clip(d["model"], 17), "L", INK)
        state = d["smart"] if d["health"] == "healthy" or d["smart"] != "passed" else d["health"]
        c.text(x + 4, y + 32, clip(state, 8), "L", GOLD if hot else INK)
        tail = f"{d['wear']}% worn" if d.get("wear") is not None else f"{d['hours']} h"
        c.text(x + 106, y + 32, tail, "L", GOLD if d.get("wear", 0) >= 80 else INK, "r")
    if len(disks) > 8:
        x, y = col(3), 88
        c.frame(x, y, GRID_W, 46, INK, 8)
        c.text(x + 55, y + 15, f"+{len(disks) - 7} more", "T", INK, "c")
    if not disks:
        empty(c, 8, 44, "no disks")

    c.text(8, 140, "ZFS POOLS", "L", GOLD)
    for k, z in enumerate(p["pools"][:2]):
        y = 154 + 20 * k
        hot = z["health"] != "ONLINE" or z["cap"] >= 85
        c.text(8, y, clip(z["name"], 10), "T", INK)
        c.text(96, y + 3, clip(z["health"], 8), "L", GOLD if z["health"] != "ONLINE" else INK)
        c.bar(150, y + 3, 200, 10, z["cap"] / 100, GOLD if hot else INK)
        c.text(404, y, f"{z['cap']:.0f}%", "T", GOLD if hot else INK, "r")
        c.text(472, y + 3, f"frag {z['frag']:.0f}%", "L", INK, "r")
    if not p["pools"]:
        empty(c, 8, 156, "no pools")

    c.text(8, 198, "PVE STORAGE", "L", GOLD)
    for k, s in enumerate(p["storages"][:5]):
        y = 212 + 20 * k
        hot = s["pct"] >= 85 or s["status"] != "active"
        c.text(8, y, clip(s["name"], 10), "T", INK)
        c.text(96, y + 3, clip(s["type"], 8), "L", INK)
        c.bar(150, y + 3, 200, 10, s["pct"] / 100, GOLD if hot else INK)
        c.text(
            404,
            y,
            f"{s['pct']:.0f}%" if s["status"] == "active" else clip(s["status"], 6),
            "T",
            GOLD if hot else INK,
            "r",
        )
        c.text(472, y + 3, "of " + size_g(s["total"]), "L", INK, "r")
    if not p["storages"]:
        empty(c, 8, 214, "no storages")


# -- 5 sensors --------------------------------------------------------------
def sensor_groups(temps):
    """A `CPU Package` opens a group that takes the `CPU Core N` after it."""
    singles, packages = [], []
    for t in temps:
        if t["name"].startswith("CPU Package"):
            packages.append({"package": t, "cores": []})
        elif t["name"].startswith("CPU Core") and packages:
            packages[-1]["cores"].append(t)
        else:
            singles.append(t)
    return singles, packages


def limit(t):
    return t.get("high") or t.get("crit") or 100


def sensors(c, p, index=5):
    header(c, "SENSORS", index, p["_screens"], p["_host"])
    singles, packages = sensor_groups(p["temps"])
    singles = sorted(singles, key=lambda t: -t["now"] / limit(t))
    for i, t in enumerate(singles[:4] if len(singles) <= 4 else singles[:3]):
        x, hot = col(i), t["now"] >= limit(t)
        c.sprite("icon-sensor", x, 28, GOLD if hot else INK)
        c.text(x + 15, 28, clip(t["name"], 15), "L", INK)
        c.text(x, 42, f"{t['now']:.0f}°", "B", GOLD if hot else INK)
        c.bar(x + 42, 46, 68, 8, t["now"] / limit(t), GOLD if hot else INK)
        c.text(x + GRID_W, 56, f"of {limit(t):.0f}°", "L", INK, "r")
    if len(singles) > 4:
        c.text(col(3), 42, f"+{len(singles) - 3}", "B", INK)
        c.text(col(3), 28, "more sensors", "L", INK)
    c.tone(8, 74, 464, 1, 8)

    for k, group in enumerate(packages[:2]):
        x, pk, cores = 8 + 236 * k, group["package"], group["cores"][:32]
        hot = pk["now"] >= limit(pk)
        c.text(x, 80, f"CPU PACKAGE {k + 1}" if len(packages) > 1 else "CPU PACKAGE", "L", GOLD)
        c.text(x, 94, f"{pk['now']:.0f}°", "B", GOLD if hot else INK)
        if cores:
            low, high = min(t["now"] for t in cores), max(t["now"] for t in cores)
            c.text(x + 228, 94, f"{len(cores)} cores {low:.0f}–{high:.0f}°", "L", INK, "r")
        c.text(x + 228, 106, f"high {limit(pk):.0f}°", "L", INK, "r")
        wide = len(cores) <= 16
        pitch, bar_w = (14, 11) if wide else (7, 5)
        top, base = 136, 248
        for j, t in enumerate(cores):
            bx, crit = x + 2 + pitch * j, t.get("crit") or limit(t)
            fill = min(base - top, math.ceil((base - top) * t["now"] / crit))
            core_hot = t["now"] >= limit(t)
            c.tone(bx, top, bar_w, base - top, 3)
            c.rect(bx, base - fill, bar_w, fill, GOLD if core_hot else INK)
            mark = base - round((base - top) * limit(t) / crit)
            c.rect(bx, mark, bar_w, 1, PAPER)
            c.rect(bx, mark + 1, bar_w, 1, INK)
            if wide:
                c.text(bx + 5, 122, f"{t['now']:.0f}", "L", GOLD if core_hot else INK, "c")
                c.text(bx + 5, 252, t["name"].split()[-1], "L", INK, "c")
    if not packages:
        empty(c, 8, 84, "no CPU sensors")
    if len(packages) > 2:
        c.text(472, 80, f"+{len(packages) - 2} packages", "L", INK, "r")

    c.tone(8, 270, 464, 1, 8)
    c.text(8, 276, "FANS", "L", GOLD)
    for i, f in enumerate(p["fans"][:4]):
        c.text(col(i), 290, f"{f['rpm']:.0f}", "T", INK)
        c.text(col(i) + 8 * len(f"{f['rpm']:.0f}") + 4, 293, "RPM", "L", INK)
        c.text(col(i), 306, clip(f["name"], 18), "L", INK)
    if not p["fans"]:
        empty(c, 8, 292, "no fan sensors")


# -- 6 alerts ---------------------------------------------------------------
def row(c, y, status, text, when, chars=46):
    hot = bad(status)
    c.sprite(severity_icon(status), 8, y + 2, GOLD if hot else INK)
    c.text(26, y, clip(text, chars), "T", GOLD if str(status).upper() == "CRITICAL" else INK)
    c.text(472, y + 3, when, "L", INK, "r")


def task_status(task):
    return "OK" if task["status"] == "OK" else "WARNING"


def alerts(c, p, index=6):
    header(c, "ALERTS", index, p["_screens"], p["_host"])
    for k, check in enumerate(p["checks"][:10]):
        x, y, status = 8 + 94 * (k % 5), 26 + 22 * (k // 5), check["status"].upper()
        if bad(status):
            c.rect(x, y, 88, 20, GOLD)
            c.sprite(severity_icon(status), x + 4, y + 4, PAPER)
            c.text(x + 20, y + 4, clip(check["name"], 11), "L", PAPER, bg=GOLD)
        else:
            c.frame(x, y, 88, 20, GOLD if status == "INFO" else INK, 16 if status == "INFO" else 8)
            c.sprite(severity_icon(status), x + 4, y + 4, GOLD if status == "INFO" else INK)
            c.text(x + 20, y + 4, clip(check["name"], 11), "L", GOLD if status == "INFO" else INK)
    if not p["checks"]:
        empty(c, 8, 30, "no health checks")

    order = {"CRITICAL": 0, "WARNING": 1, "INFO": 2}
    active = sorted(p["alerts"], key=lambda a: order.get(a["severity"].upper(), 3))
    sections = (
        (74, "ACTIVE ALERTS", active, 4, lambda a: (a["severity"], a["reason"], a["since"]), "none active"),
        (
            164,
            "FAILED TASKS",
            p["tasks"],
            1,
            lambda t: (task_status(t), f"{t['type']} {t['vmid']}: {t['status']}", t["end"]),
            "none failed",
        ),
        (
            200,
            "NOTIFICATIONS",
            p["notes"],
            6,
            lambda m: (m["severity"], re.sub(rf"^{re.escape(p['host'])}: ", "", m["title"]), m["sent"]),
            "none sent",
        ),
    )
    for y, label, items, rows, cells, none in sections:
        c.text(8, y, label, "L", GOLD)
        if not items:
            empty(c, 8, y + 16, none)
            continue
        shown = items if len(items) <= rows else items[: rows - 1] if rows > 1 else items[:1]
        c.text(472, y, f"{len(items)}" if len(items) == len(shown) else f"{len(shown)} of {len(items)}", "L", INK, "r")
        for i, item in enumerate(shown):
            row(c, y + 14 + 18 * i, *cells(item))
        if len(items) > rows > 1:
            c.text(26, y + 14 + 18 * (rows - 1), f"+{len(items) - len(shown)} more", "T", INK)


# -- states -----------------------------------------------------------------
STATES = {
    "no token": (
        "emblem-no-token",
        GOLD,
        "NO TOKEN",
        ["ProxMenux needs an API token. On the Pi:", "sh ~/pi-dashboard/proxmenux-token.sh --create"],
    ),
    "denied": (
        "emblem-denied",
        GOLD,
        "ACCESS DENIED",
        ["ProxMenux refused the token. On the Pi:", "sh ~/pi-dashboard/proxmenux-token.sh --create"],
    ),
    "offline": ("emblem-offline", INK, "OFFLINE", ["ProxMenux does not answer.", "Trying again every 10 s."]),
}


def state(c, name):
    emblem, colour, title, lines = STATES[name]
    header(c, "PROXMOX")
    c.tone(0, 24, 480, 296, 1)
    c.rect(96, 64, 288, 192, PAPER)
    c.frame(96, 64, 288, 192, INK, 8)
    c.sprite(emblem, 216, 84, colour)
    c.text(240, 144, title, "B", colour, "c")
    for i, line in enumerate(lines):
        c.text(240, 184 + 18 * i, line, "L", INK, "c")


# --- the feed, the screens and the view ------------------------------------------------------------------------------

Lab = collections.namedtuple("Lab", "state page screens")  # screens: (name, argument) for each screen, in order
MAX_ITEMS = 64
NUM_MAX = 1e12  # above any real rate (B/s), size (B) or temperature the feed carries


def _num(v, default=0):
    """A finite number, bounded so the screens' arithmetic on it stays finite, else default."""
    ok = isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    return max(-NUM_MAX, min(NUM_MAX, v)) if ok else default


def _str(v, n=200):  # the feed bounds its texts too; the design cuts them to fit
    return "" if v is None else str(v)[:n]


def _items(raw, key, fields):
    """raw[key] as a list of dicts holding just fields: {name: (kind, default)}, kind str, int, float, bool or a
    tuple of the values allowed (anything else is the default). A missing number takes the default; a default of
    None leaves the key out, so the design draws it as unknown."""
    out = []
    for item in list(raw.get(key) or ())[:MAX_ITEMS]:
        one = {}
        for name, (kind, default) in fields.items():
            v = item.get(name)  # an entry that is not an object raises: normalise rejects the document
            if isinstance(kind, tuple):
                one[name] = v if v in kind else default
            elif kind is str:
                one[name] = _str(v)
            elif kind is bool:
                one[name] = v is True
            elif _num(v, None) is not None or default is not None:
                one[name] = int(_num(v, default)) if kind is int else _num(v, default)
        out.append(one)
    return out


GUEST = {"id": (int, 0), "name": (str, ""), "type": (("vm", "ct"), "vm"), "rx": (int, 0), "tx": (int, 0)}


def clean(raw):
    """The feed's proxmox object as the screens read it: every field there with its type. Sections the
    aggregator has no recent data for are empty, which the design draws as such."""
    p = {k: _str(raw.get(k)) for k in ("host", "version", "summary")}
    p |= {k: _num(raw.get(k)) for k in ("cpu", "mem", "mem_used", "mem_total", "temp", "uptime", "updates")}
    p["uptime"], p["updates"] = int(p["uptime"]), int(p["updates"])
    p["load"] = [_num(v) for v in list(raw.get("load") or ())[:3]]
    p["health"] = _str(raw.get("health")) or "NO DATA"
    if "health" not in raw:
        p["summary"] = "No recent health data from ProxMenux"
    p["guests"] = _items(
        raw, "guests", GUEST | {"status": (str, ""), "cpu": (float, 0), "mem": (int, 0), "maxmem": (int, 0)}
    )
    p["net"] = _items(
        raw,
        "net",
        {
            "name": (str, ""),
            "uplink": (str, ""),
            "speed": (int, 0),
            "up": (bool, False),
            "rx": (int, 0),
            "tx": (int, 0),
        },
    )
    for bridge, item in zip(p["net"], list(raw.get("net") or ())):
        bridge["guests"] = _items(item, "guests", GUEST)
    p["disks"] = _items(
        raw,
        "disks",
        {
            "name": (str, ""),
            "model": (str, ""),
            "health": (str, ""),
            "smart": (str, ""),
            "temp": (int, None),
            "wear": (int, None),
            "hours": (int, 0),
        },
    )
    p["pools"] = _items(raw, "pools", {"name": (str, ""), "health": (str, ""), "cap": (int, 0), "frag": (int, 0)})
    p["storages"] = _items(
        raw,
        "storages",
        {"name": (str, ""), "type": (str, ""), "status": (str, ""), "pct": (float, 0), "total": (float, 0)},
    )
    p["temps"] = _items(
        raw, "temps", {"name": (str, ""), "now": (float, 0), "high": (float, None), "crit": (float, None)}
    )
    for t in p["temps"]:  # the sensors screen divides by these: a limit below 1 °C is drawn as unknown
        for k in ("high", "crit"):
            if t.get(k, 1) < 1:
                del t[k]
    p["fans"] = _items(raw, "fans", {"name": (str, ""), "rpm": (int, 0)})
    p["checks"] = _items(raw, "checks", {"name": (str, ""), "status": (str, ""), "reason": (str, "")})
    p["alerts"] = _items(raw, "alerts", {"severity": (str, ""), "reason": (str, ""), "since": (str, "")})
    p["tasks"] = _items(raw, "tasks", {"type": (str, ""), "vmid": (str, ""), "status": (str, ""), "end": (str, "")})
    p["notes"] = _items(raw, "notes", {"severity": (str, ""), "title": (str, ""), "sent": (str, "")})
    return p


def parse(raw):
    """The feed's proxmox object -> Lab; raises on a broken shape (normalise then rejects the document)."""
    state = _str(raw.get("state"), 16)
    if state != "ok":
        return Lab(state if state in STATES else "offline", {}, (("state", None),))
    p = clean(raw)
    screens = [("overview", None)]
    screens += [("network", b) for b, bridge in enumerate(p["net"]) if bridge["guests"]]
    screens += [("guests", k) for k in range(0, max(len(p["guests"]), 1), 32)]
    screens += [("storage", None), ("sensors", None), ("alerts", None)]
    p["_screens"], p["_host"] = len(screens), f"{p['host']} {p['version']}".strip()
    return Lab(state, p, tuple(screens))


def render(c, lab, k):
    """Draws screen k of lab with c."""
    name, arg = lab.screens[k]
    if name == "state":
        state(c, lab.state)
    elif name == "network":
        network(c, lab.page, arg, k + 1)
    elif name == "guests":
        guests(c, lab.page, arg, k + 1)
    elif name == "overview":
        overview(c, lab.page)
    else:
        {"storage": storage, "sensors": sensors, "alerts": alerts}[name](c, lab.page, k + 1)


FULL = (1 << W) - 1
TO_BITS = bytes.maketrans(b"\0\1", b"01")


class _Pulses:
    """What draw_pulse draws, as a W-bit mask per line for ink and one for gold (leftmost pixel in the top bit); a
    later rectangle covers an earlier one, as on the design's canvas."""

    def __init__(self):
        self.ink, self.gold = {}, {}

    def rect(self, x, y, w, h, colour):
        x0, x1 = max(x, 0), min(x + w, W)
        if x1 <= x0:
            return
        self.lines(
            {r: ((1 << (x1 - x0)) - 1) << (W - x1) for r in range(max(y, BAND[0]), min(y + h, BAND[1] + 1))},
            colour == GOLD,
        )

    def lines(self, masks, gold):
        """Draws masks (line -> mask) in gold or ink over what is there."""
        mine, other = (self.gold, self.ink) if gold else (self.ink, self.gold)
        get = mine.get
        for r, m in masks.items():
            mine[r] = get(r, 0) | m
            if r in other:
                other[r] &= ~m


class LabPage:
    """draw(lab, now) paints the shown screen when its data changed (only the lines that differ are sent) and moves
    the network's pulses; returns the flushed band. scroll(lab, step) moves step screens down (up when negative),
    within the first and the last. wake is when the pulses move next, or None."""

    def __init__(self, screen, big, small, tiny, sprites=None):
        fonts = {"B": Glyphs(big), "T": Glyphs(small), "L": Glyphs(tiny)}
        self.s, self.c = screen, Canvas(screen, fonts, load_sprites() if sprites is None else sprites)
        self.reset()

    def reset(self):
        self.shown, self.top, self.wake, self.flows, self.pulses, self.shapes = None, 0, None, [], {}, {}

    def scroll(self, lab, step):
        self.top = min(max(self.top + step, 0), len(lab.screens) - 1)

    def draw(self, lab, now):
        self.top = min(self.top, len(lab.screens) - 1)
        buf, line, rows = self.s.buf, W * 2, set()
        if self.shown != (lab, self.top):
            old = bytes(buf) if self.shown else None
            c = self.c
            c.cover, c.flows = None, []
            c.rect(0, 0, W, H, PAPER)
            render(c, lab, self.top)
            self.flows, self.pulses, self.shapes = c.flows, {}, {}
            if self.flows:  # the screen without pulses, and per line the pixels that lie over them
                self.static = bytes(buf)
                self.cover = {
                    y: int(bytes(c.cover[y * W : (y + 1) * W]).translate(TO_BITS), 2)
                    for y in range(BAND[0], BAND[1] + 1)
                }
            rows = {
                y for y in range(H) if old is None or buf[y * line : (y + 1) * line] != old[y * line : (y + 1) * line]
            }
            self.shown = (lab, self.top)
        if self.flows:  # the pulses: each line whose pulses changed is the static line with this frame's on it
            frame = _Pulses()
            for k, flow in enumerate(self.flows):  # a pulse's shape depends on where its head is: draw each once
                path, rate, back, phase = flow
                head = int((now / trip_time(rate) + phase) % 1.0 * (len(path) + len(comet(rate)[0])))
                shape = self.shapes.get((k, head))
                if shape is None:
                    one = _Pulses()
                    draw_pulse(one, *flow, now)
                    shape = self.shapes[k, head] = one.gold if back else one.ink
                frame.lines(shape, back)
            new = {}
            for y in frame.ink.keys() | frame.gold.keys():
                free = FULL ^ self.cover[y]
                masks = (frame.ink.get(y, 0) & free, frame.gold.get(y, 0) & free)
                if masks != (0, 0):
                    new[y] = masks
            for y in new.keys() | self.pulses.keys():
                if new.get(y) != self.pulses.get(y):
                    row = bytearray(self.static[y * line : (y + 1) * line])
                    for mask, colour in zip(new.get(y, (0, 0)), (self.c.rgb[INK], self.c.rgb[GOLD])):
                        if mask:
                            for run in re.finditer("1+", format(mask, f"0{W}b")):
                                a, b = run.span()
                                row[a * 2 : b * 2] = colour * (b - a)
                    buf[y * line : (y + 1) * line] = row
                    rows.add(y)
            self.pulses = new
            self.wake = (math.floor(now / TICK) + 1) * TICK
        else:
            self.wake = None
        if not rows:
            return []
        y0, y1 = min(rows), max(rows) + 1
        self.s.flush(y0, y1)
        return [(y0, y1)]
