"""The Printer page (the printer's camera as a 1-bit halftone, the print, the temperatures and the filament lanes)
and the Spools page (the spools Spoolman holds).

The aggregator reads the printer, its camera and Spoolman (README: Printer page, Spools page). This module checks
what it serves and draws it in the Agents scene's ink and paper, with gold for what matters most: the state, the
progress, heaters that are on, the loaded lane, what is left on each spool. Each spool shows its filament's real
colour; dark ones get a halftone dot so a black spool still reads as full. Each part of the Printer page is
repainted only when what it shows changed, the camera only on the lines that changed, and a draw flushes one band.
Standard library only; it runs on the Pi.
"""

import collections
import math
import re
import textwrap
import time

from agents_scene import GOLD, took

W, H = 480, 320
INK, PAPER = (222, 214, 204), (0, 0, 0)  # as in assets/agents
CAMERA = (0, 0, 320, 180)  # x, y, w, h: the aggregator's frames are this size
CAMERA_STALE = 3.0  # seconds after which a frame no longer looks live
INFO_X, BADGE_Y, BAR_Y, BAR_W, BAR_H = 328, 6, 100, 144, 6  # the print, right of the camera
LANES_Y, LANE_W, SPOOL_R = 218, 120, 15  # the filament lanes along the bottom; temperatures between
MAX_TEXT, MAX_COUNT, MAX_SECONDS, MAX_LANES, MAX_TEMPS = 200, 99999, 10**7, 4, 3
LABELS = {"printing": "PRINTING", "paused": "PAUSED", "complete": "DONE", "cancelled": "CANCELLED"}
LABELS |= {"standby": "READY", "starting": "STARTING", "error": "ERROR", "offline": "OFFLINE"}
GOLDEN = {"printing", "paused", "complete"}  # states drawn in gold: something is or was printed
NO_JOB = {"standby": "no print", "offline": "no answer from", "starting": "Klipper starting"}

# The page as the aggregator serves it (README: JSON contract); None is unknown
Printer = collections.namedtuple(
    "Printer",
    "state file progress elapsed left layer layers message temps lanes camera",
    defaults=("", None, None, None, None, None, "", (), (), ""),
)
Temp = collections.namedtuple("Temp", "name now target")  # degrees C; target None for a sensor
Lane = collections.namedtuple("Lane", "material color grams name status loaded")  # color: (r, g, b) or None
Spools = collections.namedtuple("Spools", "state spools")
Spool = collections.namedtuple(
    "Spool",
    "material vendor name color grams initial id used length nozzle bed diameter density location last_used",
    defaults=(None,) * 7 + ("", None),
)
GRID_Y, CARD_W, CARD_H, COLS, CARDS, CARD_BAR = 24, 120, 49, 4, 24, 76  # the Spools page: 4 x 6 cards
POPUP = (2 * CARD_W, GRID_Y, 2 * CARD_W, H - GRID_Y)  # a spool's details, over the right half of the cards
POPUP_SPOOL = (POPUP[0] + 12 + SPOOL_R, POPUP[1] + 12 + SPOOL_R)
POPUP_S = 30  # seconds a spool's details stay open
MAX_SPOOLS = 100


def _number(v):
    return v if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) else None


def _whole(v, top):
    """A whole number from the feed between 0 and top, or None when it is not a number."""
    v = _number(v)
    return None if v is None else min(max(int(v), 0), top)


def _color(v):
    return tuple(bytes.fromhex(v[1:])) if isinstance(v, str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", v) else None


def parse(raw):
    """The feed's printer object -> Printer; values that are missing or not what they should be are unknown, and
    raises on a broken shape (normalise then rejects the document). The camera is a file name next to the feed."""
    text = {k: str(raw.get(k, ""))[:n] for k, n in (("state", 16), ("file", MAX_TEXT), ("message", MAX_TEXT))}
    progress = _number(raw.get("progress"))
    camera = str(raw.get("camera", ""))
    return Printer(
        text["state"],
        text["file"],
        None if progress is None else min(max(float(progress), 0.0), 1.0),
        *(_whole(raw.get(k), MAX_SECONDS) for k in ("elapsed", "left")),
        *(_whole(raw.get(k), MAX_COUNT) for k in ("layer", "layers")),
        text["message"],
        tuple(
            Temp(str(t.get("name", ""))[:8], _whole(t.get("now"), 999), _whole(t.get("target"), 999))
            for t in list(raw.get("temps") or ())[:MAX_TEMPS]
        ),
        # shortcut: one CANVAS (4 lanes) fits the screen; a second unit's lanes are not shown
        tuple(
            Lane(
                str(lane.get("material", ""))[:16],
                _color(lane.get("color")),
                _whole(lane.get("grams"), MAX_COUNT),
                str(lane.get("name", ""))[:40],
                str(lane.get("status", ""))[:16],
                lane.get("loaded") is True,
            )
            for lane in list(raw.get("lanes") or ())[:MAX_LANES]
        ),
        camera if re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", camera) else "",
    )


def parse_spools(raw):
    """The feed's spoolman object -> Spools; like parse, unknown values are None and a broken shape raises."""
    return Spools(
        str(raw.get("state", ""))[:16],
        tuple(
            Spool(
                *(str(sp.get(k, ""))[:n] for k, n in (("material", 16), ("vendor", 24), ("name", 40))),
                _color(sp.get("color")),
                *(_whole(sp.get(k), MAX_COUNT) for k in ("grams", "initial")),
                _whole(sp.get("id"), 1 << 40),
                *(_whole(sp.get(k), MAX_COUNT) for k in ("used", "length", "nozzle", "bed")),
                *(
                    None if _number(sp.get(k)) is None else round(min(max(sp[k], 0), 99), 2)
                    for k in ("diameter", "density")
                ),
                str(sp.get("location", ""))[:40],
                _whole(sp.get("last_used"), 1 << 40),
            )
            for sp in list(raw.get("spools") or ())[:MAX_SPOOLS]
        ),
    )


def camera_rows(pgm):
    """A camera frame (binary PGM of the camera's size, 0 paper, anything else ink) -> its lines as bytes; raises
    on anything else."""
    head = re.match(rb"P5\s+(\d+)\s+(\d+)\s+\d+\s", pgm)
    w, h = CAMERA[2:]
    if not head or (int(head[1]), int(head[2])) != (w, h) or len(pgm) - head.end() != w * h:
        raise ValueError("not a camera frame")
    return [pgm[o : o + w] for o in range(head.end(), len(pgm), w)]


def spool_centre(i):
    return i * LANE_W + 8 + SPOOL_R, LANES_Y + 10 + SPOOL_R


def _card(i):
    return i % COLS * CARD_W, GRID_Y + i // COLS * CARD_H


def card_spool(i):
    x, y = _card(i)
    return x + 3 + SPOOL_R, y + 24


def card_bar(i):
    x, y = _card(i)
    return x + 38, y + 45


def _screens(sp):
    return max(1, -(-len(sp.spools) // CARDS))


def _cards(sp, top):
    """The spools on screen top (0 the first) of the page: CARDS a screen."""
    return sp.spools[top * CARDS : (top + 1) * CARDS]


def _date(t):
    try:
        return time.strftime("%Y-%m-%d", time.localtime(t))
    except (OverflowError, OSError, ValueError):
        return "?"


def _rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")


def _info_key(p):
    """What the column right of the camera shows, as text: it is repainted when this changes."""
    rows = []
    if p.file and p.elapsed is not None:
        rows.append(("time", took(p.elapsed)))
    if p.file and p.state in ("printing", "paused"):
        rows.append(("left", "--" if p.left is None else took(p.left)))
    if p.file and p.layers:
        rows.append(("layer", f"{p.layer or 0}/{p.layers}"))
    pct = None if p.progress is None or not p.file else int(p.progress * 100)
    return p.state, p.file, pct, tuple(rows), p.message


class _Page:
    """What the Printer and Spools pages share: the screen, the fonts, the colours and the drawing."""

    def __init__(self, screen, big, small, tiny):
        self.s, self.big, self.small, self.tiny = screen, big, small, tiny
        self.ink, self.paper, self.gold = (_rgb565(*c) for c in (INK, PAPER, GOLD))
        self.reset()

    def reset(self):
        self.drawn = {}  # part -> what it shows

    def _badge(self, x, y, label, font, color):
        self.s.fill(x, y, (len(label) + 1) * font.w, font.h + 2, color)
        self.s.text(x + font.w // 2, y + 1, label, font, self.paper, color)

    def _box(self, x, y, w, h, color, t):
        s = self.s
        s.fill(x, y, w, t, color)
        s.fill(x, y + h - t, w, t, color)
        s.fill(x, y, t, h, color)
        s.fill(x + w - t, y, t, h, color)

    def _dots(self, x, y, w, h):
        """An ink dot on every other pixel of every other line from (x, y): a light halftone grey."""
        line = (self.ink + self.paper) * (w // 2 + 1)
        for r in range(y, y + h, 2):
            o = (r * W + x) * 2
            self.s.buf[o : o + 2 * w] = line[: 2 * w]

    def _disc(self, cx, cy, r, color, dotted=False):
        """A filled circle; dotted puts ink dots on every other line, so a dark colour still shows on paper."""
        for dy in range(-r, r + 1):
            half = int(math.sqrt(r * r - dy * dy) + 0.5)
            if dotted and dy % 2:
                o = ((cy + dy) * W + cx - half) * 2
                self.s.buf[o : o + 4 * half + 2] = ((color + self.ink) * (half + 1))[: 4 * half + 2]
            else:
                self.s.fill(cx - half, cy + dy, 2 * half + 1, 1, color)

    def _spool(self, cx, cy, color, full):
        """A spool seen from the side: an ink rim, the filament in its colour when full (dotted when the colour is
        dark or unknown), the hub."""
        self._disc(cx, cy, SPOOL_R, self.ink)
        fill = _rgb565(*color) if full and color else self.paper
        self._disc(cx, cy, SPOOL_R - 2, fill, bool(full) and (not color or max(color) < 64))
        self._disc(cx, cy, 5, self.ink)
        self._disc(cx, cy, 3, self.paper)


class PrinterPage(_Page):
    """draw(printer, frame, now) repaints what changed and returns the flushed band; frame is the camera's
    (lines, monotonic time it arrived) or None. reset() makes the next draw paint everything."""

    def __init__(self, screen, big, small, tiny):
        super().__init__(screen, big, small, tiny)
        # camera pixel (0 paper, else ink) -> the low and the high byte of its RGB565 colour
        self.lo, self.hi = (bytes([self.paper[k]] + [self.ink[k]] * 255) for k in (0, 1))

    def reset(self):
        self.drawn, self.shown = {}, None  # part -> what it shows; the camera lines on screen

    def draw(self, p, frame, now):
        ys = self._camera(p, frame, now)
        for name, key, paint, y0, y1 in (
            ("info", _info_key(p), self._info, 0, CAMERA[3]),
            ("temps", p.temps, self._temps, CAMERA[3], LANES_Y),
            ("lanes", p.lanes, self._lanes, LANES_Y, H),
        ):
            if self.drawn.get(name) != key:
                paint(key)
                self.drawn[name] = key
                ys += [y0, y1]
        if not ys:
            return []
        y0, y1 = min(ys), max(ys)
        self.s.flush(y0, y1)
        return [(y0, y1)]

    # --- the parts ---------------------------------------------------------------------------------------------

    def _camera(self, p, frame, now):
        """Paints the camera lines that changed, or a placeholder when there is no live picture; returns the
        lines it touched as [first, end] or []."""
        cw, ch = CAMERA[2:]
        if p.state == "offline":
            label = "printer offline"
        elif not p.camera:
            label = "no camera"
        elif frame is None or now - frame[1] > CAMERA_STALE:
            label = "no picture"
        else:
            label = None
        if label is not None:
            if self.drawn.get("camera") == label:
                return []
            self.drawn["camera"], self.shown = label, None
            self.s.fill(0, 0, cw, ch, self.paper)
            self._box(8, 8, cw - 16, ch - 16, self.ink, 1)
            f = self.small
            self.s.text((cw - len(label) * f.w) // 2, (ch - f.h) // 2, label, f, self.ink, self.paper)
            return [0, ch]
        self.drawn["camera"] = None
        if self.shown is None:
            self.shown = [None] * ch
        rows, shown, buf = frame[0], self.shown, self.s.buf
        changed = [y for y in range(ch) if rows[y] != shown[y]]
        for y in changed:
            o = y * W * 2
            buf[o : o + cw * 2 : 2] = rows[y].translate(self.lo)
            buf[o + 1 : o + cw * 2 : 2] = rows[y].translate(self.hi)
            shown[y] = rows[y]
        return [changed[0], changed[-1] + 1] if changed else []

    def _info(self, key):
        state, file, pct, rows, message = key
        s, x, f, ink, paper = self.s, INFO_X, self.small, self.ink, self.paper
        s.fill(CAMERA[2], 0, W - CAMERA[2], CAMERA[3], paper)
        label = LABELS.get(state, state.upper() or "?")
        self._badge(x, BADGE_Y, label, f, self.gold if state in GOLDEN else ink)
        lines = textwrap.wrap(file, BAR_W // f.w, max_lines=2, placeholder="~") if file else [NO_JOB.get(state, "")]
        if state == "offline":
            lines.append("the printer")
        for k, line in enumerate(lines):
            s.text(x, 30 + 18 * k, line, f, ink, paper)
        if pct is not None:
            s.text(x, 70, f"{pct}%", self.big, self.gold, paper)
            self._dots(x, BAR_Y, BAR_W, BAR_H)
            s.fill(x, BAR_Y, BAR_W * pct // 100, BAR_H, self.gold)
        y = 114 if pct is not None or rows else 30 + 18 * len([line for line in lines if line])
        for name, value in rows:
            s.text(x, y + 3, name, self.tiny, ink, paper)
            s.text(x + BAR_W - len(value) * f.w, y, value, f, ink, paper)
            y += 20
        t = self.tiny
        for line in textwrap.wrap(message, BAR_W // t.w)[: max(0, (CAMERA[3] - 2 - y) // t.h)]:
            s.text(x, y, line, t, ink, paper)
            y += t.h

    def _temps(self, temps):
        s, top = self.s, CAMERA[3]
        s.fill(0, top, W, LANES_Y - top, self.paper)
        self._dots(0, top + 1, W, 1)
        self._dots(0, LANES_Y - 3, W, 1)
        for i, (name, now, target) in enumerate(temps):
            x = i * (W // MAX_TEMPS) + 8
            value = ("--" if now is None else str(now)) + (f"/{target}" if target else "") + "°"
            s.text(x, top + 13, name, self.tiny, self.ink, self.paper)
            s.text(x + 48, top + 7, value, self.big, self.gold if target else self.ink, self.paper)

    def _lanes(self, lanes):
        s, ink, paper, t = self.s, self.ink, self.paper, self.tiny
        s.fill(0, LANES_Y, W, H - LANES_Y, paper)
        for i, lane in enumerate(lanes):
            x0 = i * LANE_W
            if i:
                for y in range(LANES_Y + 4, H - 4, 2):
                    s.fill(x0, y, 1, 1, ink)
            cx, cy = spool_centre(i)
            self._spool(cx, cy, lane.color, lane.material)
            tx = cx + SPOOL_R + 6
            material, room = lane.material or "empty", x0 + LANE_W - 4 - tx
            f = self.big if len(material) * self.big.w <= room else self.small
            s.text(tx, cy - f.h // 2, material[: room // f.w], f, ink, paper)
            if lane.grams is not None:
                s.text(x0 + 8, LANES_Y + 48, f"{lane.grams} g", self.small, ink, paper)
            s.text(x0 + 8, LANES_Y + 68, lane.name[: (LANE_W - 12) // t.w], t, ink, paper)
            if lane.loaded:
                self._box(x0 + 2, LANES_Y + 2, LANE_W - 4, H - LANES_Y - 4, self.gold, 2)
                self._badge(x0 + 8, LANES_Y + 82, "LOADED", t, self.gold)
            else:
                s.text(x0 + 8, LANES_Y + 83, lane.status.lower()[: (LANE_W - 12) // t.w], t, ink, paper)


class SpoolsPage(_Page):
    """draw(spools, now) paints the page when what it shows changed and returns the flushed band. The spools come
    CARDS a screen: scroll(spools, step) moves step screens down (up when negative), within the first and the last.
    tap(spools, x, y, now) on a spool's card opens its details over the right half for POPUP_S seconds; on the
    details, or beside the cards, it closes them. wake is when open details close, else None."""

    def reset(self):
        self.drawn, self.chosen, self.until, self.wake, self.top = {}, None, 0, None, 0

    def scroll(self, sp, step):
        top = min(max(self.top + step, 0), _screens(sp) - 1)
        if top != self.top:
            self.top, self.chosen = top, None

    def tap(self, sp, x, y, now):
        cards = _cards(sp, self.top)
        i = (y - GRID_Y) // CARD_H * COLS + x // CARD_W if y >= GRID_Y else -1
        if self.chosen and x >= POPUP[0] or not 0 <= i < len(cards):
            self.chosen = None
        else:
            self.chosen, self.until = (cards[i].id, i), now + POPUP_S

    def _open(self, sp, now):
        """The spool whose details are open, found by Spoolman's id so they follow it when the list changes; None
        once it is gone or POPUP_S seconds have passed."""
        if self.chosen and now < self.until:
            sid, i = self.chosen
            cards = _cards(sp, self.top)
            one = next((c for c in cards if c.id == sid), None) if sid is not None else dict(enumerate(cards)).get(i)
            if one:
                return one
        self.chosen = None
        return None

    def draw(self, sp, now):
        self.top = min(self.top, _screens(sp) - 1)  # the list may have shrunk
        opened = self._open(sp, now)
        self.wake = self.until if opened else None
        if self.drawn.get("page") == (sp, opened, self.top):
            return []
        self.drawn["page"] = (sp, opened, self.top)
        s, ink, paper, f, t = self.s, self.ink, self.paper, self.small, self.tiny
        s.fill(0, 0, W, H, paper)
        ok = sp.state == "ok"
        self._badge(8, 4, "SPOOLS", f, self.gold if ok else ink)
        kg = sum(one.grams or 0 for one in sp.spools) / 1000
        s.text(72, 5, f"{len(sp.spools)} spools, {kg:.1f} kg left" if ok else "no answer from Spoolman", f, ink, paper)
        if (n := _screens(sp)) > 1:  # where this screen is, and which way there are more
            where = ("▲" if self.top else " ") + f"{self.top + 1}/{n}" + ("▼" if self.top < n - 1 else " ")
            s.text(W - 8 - len(where) * f.w, 5, where, f, self.gold, paper)
        self._dots(0, GRID_Y - 2, W, 1)
        for x in range(CARD_W, W, CARD_W):
            for y in range(GRID_Y + 2, H - 2, 2):
                s.fill(x, y, 1, 1, ink)
        for i, one in enumerate(_cards(sp, self.top)):
            x, y = _card(i)
            self._spool(*card_spool(i), one.color, one.grams != 0)
            s.text(x + 38, y + 3, "?" if one.grams is None else f"{one.grams} g", f, ink, paper)
            s.text(x + 38, y + 20, f"{one.material} {one.vendor}"[:13], t, ink, paper)
            s.text(x + 38, y + 32, one.name[:13], t, ink, paper)
            bx, by = card_bar(i)
            self._dots(bx, by, CARD_BAR, 2)
            if one.grams and one.initial:
                s.fill(bx, by, CARD_BAR * min(one.grams, one.initial) // one.initial, 2, self.gold)
        if opened:
            self._details(opened)
        s.flush(0, H)
        return [(0, H)]

    def _details(self, one):
        s, f, t, ink, paper = self.s, self.small, self.tiny, self.ink, self.paper
        x0, y0, w, h = POPUP
        left, right = x0 + 12, x0 + w - 12
        s.fill(x0, y0, w, h, paper)
        self._box(x0, y0, w, h, self.gold, 2)
        self._spool(*POPUP_SPOOL, one.color, one.grams != 0)
        tx = POPUP_SPOOL[0] + SPOOL_R + 10
        s.text(tx, y0 + 10, one.vendor[: (right - tx) // f.w], f, ink, paper)
        s.text(tx, y0 + 28, one.name[: (right - tx) // f.w], f, ink, paper)
        hexa = "#{:02X}{:02X}{:02X}".format(*one.color) if one.color else ""
        s.text(tx, y0 + 46, f"{one.material}  {hexa}"[: (right - tx) // t.w], t, ink, paper)
        y = y0 + 66
        if one.grams is not None:
            s.text(left, y, f"{one.grams} g", self.big, self.gold, paper)
            if one.initial:
                s.text(left + (len(str(one.grams)) + 3) * self.big.w, y + 10, f"of {one.initial} g", t, ink, paper)
                self._dots(left, y + 28, right - left, 4)
                s.fill(left, y + 28, (right - left) * min(one.grams, one.initial) // one.initial, 4, self.gold)
        rows = (
            ("length", None if one.length is None else f"{one.length} m left"),
            ("used", None if one.used is None else f"{one.used} g"),
            ("nozzle", None if one.nozzle is None else f"{one.nozzle}°"),
            ("bed", None if one.bed is None else f"{one.bed}°"),
            ("diameter", None if one.diameter is None else f"{one.diameter} mm"),
            ("density", None if one.density is None else f"{one.density} g/cm³"),
            ("where", one.location or None),
            ("last used", one.last_used and _date(one.last_used)),
            ("spool", None if one.id is None else f"#{one.id}"),
        )
        y += 38
        for label, value in rows:
            if value:
                value = value[: (right - left - 10 * t.w) // f.w]
                s.text(left, y + 3, label, t, ink, paper)
                s.text(right - len(value) * f.w, y, value, f, ink, paper)
                y += 18
