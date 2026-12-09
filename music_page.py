"""The Music page: what plays on hades, with its picture, a time bar and three buttons, in the Music design (its
sprites are in assets/music).

The aggregator reads hades's music bridge (README: Music page) and serves one object; parse() cleans it. The page is
drawn by the design's own code (the functions below, ported from its drawing script) through the Lab page's Canvas;
the picture comes from the aggregator already dithered, as RGB565 lines. While a track plays the page moves the
position on by itself: a draw then repaints only the time bar's rows, and only the lines that differ are sent. A tap
on a button, or a tap or drag on the bar, becomes a command the dashboard sends. Standard library only; it runs on
the Pi.
"""

import collections
import math
import os
import re

from lab_page import BAYER, GOLD, INK, PAPER, Canvas, Glyphs, W, clip, load_sprites

ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "music")
COVER_X, COVER_Y, COVER = 8, 30, 200
TEXT_X = 222
TITLE_CHARS, TITLE_LINES = 20, 2
BAR_X, BAR_Y, BAR_W, BAR_H = 64, 243, 352, 6
KNOB_W, KNOB_H = 6, 16
BTN_Y, BTN_W, BTN_H, BTN_GAP = 264, 104, 50, 16
BTN_X = (W - 3 * BTN_W - 2 * BTN_GAP) // 2
ICON = 24
TIMES = (237, 255)  # the rows a moving position repaints: the times, the bar and its knob with its paper edge
BAR_TOUCH = (56, 228, 424, 260)  # x0, y0, x1, y1 (inclusive) where a press seeks
MARGIN = 8  # px around a button that still press it
PRESSED = 0.15  # s a pressed button shows at least
COMMANDS = ("previous", "play-pause", "next")
LIVE = ("playing", "paused")
TAGS = {"playing": ("PLAYING", GOLD), "paused": ("PAUSED", INK), "stopped": ("NOTHING PLAYING", INK)}
TAGS["offline"] = ("OFFLINE", INK)
MAX_TEXT, MAX_SECONDS = 200, 10**7

# The page as the aggregator serves it (README: JSON contract); length None is unknown, cover a file next to the feed
Music = collections.namedtuple(
    "Music", "state host player title artist album length position cover can_previous can_next can_seek"
)


def _seconds(v):
    ok = isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    return min(max(float(v), 0.0), MAX_SECONDS) if ok else None


def parse(raw):
    """The feed's music object -> Music; values that are missing or not what they should be are unknown, and raises
    on a broken shape (normalise then rejects the document)."""
    state = raw.get("state")
    length = _seconds(raw.get("length")) or None  # 0 is no length: the bar then has no fill
    position = min(_seconds(raw.get("position")) or 0.0, length or MAX_SECONDS)
    cover = str(raw.get("cover") or "")
    return Music(
        state if state in TAGS else "offline",
        *(str(raw.get(k) or "")[:MAX_TEXT] for k in ("host", "player", "title", "artist", "album")),
        length,
        position,
        cover if re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*(\?[A-Za-z0-9]+)?", cover) else "",
        *(raw.get(k) is True for k in ("can_previous", "can_next", "can_seek")),
    )


def cover_rows(frame):
    """The aggregator's picture (200 x 200 RGB565, low byte first) -> its lines; raises on anything else."""
    if len(frame) != COVER * COVER * 2:
        raise ValueError("not a cover")
    return [bytes(frame[o : o + 2 * COVER]) for o in range(0, len(frame), 2 * COVER)]


def toned(sprite, level):
    """The sprite with only the pixels where its own 4x4 halftone is below level: an off button's icon."""
    runs = [
        [(i, i + 1) for a, b in row for i in range(a, b) if BAYER[k & 3][i & 3] < level]
        for k, row in enumerate(sprite.runs)
    ]
    return sprite._replace(runs=runs)


# --- the page, from the design's drawing script ----------------------------------------------------------------------


def clock(s):
    s = max(0, int(s))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def wrap(text, width, lines):
    out, line = [], ""
    for word in text.split():
        if len(line) + len(word) + (1 if line else 0) <= width:
            line += (" " if line else "") + word
        else:
            if line:
                out.append(line)
            line = word
    out.append(line)
    if len(out) > lines:
        out = out[:lines]
        out[-1] = clip(out[-1] + " …", width) if len(out[-1]) + 2 <= width else out[-1][: width - 1] + "…"
    return [clip(line, width) for line in out]


def put(c, x, y, s, font="T", colour=INK, align="l"):
    """Text with each character the font lacks drawn as "?", as the design asks."""
    known = c.fonts[font].f.map
    c.text(x, y, "".join(ch if ch in known else "?" for ch in s), font, colour, align)


def fill(m, position):
    """The bar's fill in pixels, or None when there is no bar to fill."""
    if m.state not in LIVE or not m.length:
        return None
    return round(BAR_W * min(max(position / m.length, 0), 1))


def timeline(c, m, position):
    """The times, the bar and its knob: all that a moving position changes."""
    px = fill(m, position)
    if px is None:
        c.tone(BAR_X, BAR_Y, BAR_W, BAR_H, 2)
        return
    colour = GOLD if m.state == "playing" else INK
    put(c, BAR_X - 8, 238, clock(position), "T", INK, "r")
    put(c, BAR_X + BAR_W + 8, 238, clock(m.length))
    c.tone(BAR_X, BAR_Y, BAR_W, BAR_H, 4)
    c.rect(BAR_X, BAR_Y, px, BAR_H, colour)
    if m.can_seek:
        kx = BAR_X + px - KNOB_W // 2
        c.rect(kx - 1, BAR_Y - 6, KNOB_W + 2, KNOB_H + 2, PAPER)
        c.rect(kx, BAR_Y - 5, KNOB_W, KNOB_H, colour)


def button(c, k, icon, enabled=True, primary=False, pressed=False):
    x = BTN_X + k * (BTN_W + BTN_GAP)
    ix, iy = x + (BTN_W - ICON) // 2, BTN_Y + (BTN_H - ICON) // 2
    if not enabled:
        c.frame(x, BTN_Y, BTN_W, BTN_H, INK, 6)
        c.sprite(icon + "-off", ix, iy, INK)
        return
    colour = GOLD if primary else INK
    if pressed or primary:
        c.rect(x, BTN_Y, BTN_W, BTN_H, colour)
        if pressed and primary:
            c.rect(x + 2, BTN_Y + 2, BTN_W - 4, BTN_H - 4, PAPER)
            c.sprite(icon, ix, iy, colour)
        else:
            c.sprite(icon, ix, iy, PAPER)
    else:
        c.frame(x, BTN_Y, BTN_W, BTN_H, colour)
        c.frame(x + 1, BTN_Y + 1, BTN_W - 2, BTN_H - 2, colour)
        c.sprite(icon, ix, iy, colour)


def enabled(m):
    live = m.state in LIVE
    return live and m.can_previous, live, live and m.can_next


def page(c, m, position, cover=None, pressed=None):
    """The whole page; cover is the picture's lines, or None for the record."""
    c.rect(8, 3, 56, 18, GOLD)
    c.text(12, 4, "MUSIC", "T", PAPER, bg=GOLD)
    live = m.state in LIVE
    if m.state != "offline":
        put(c, 74, 4, clip(m.host + (f" · {m.player}" if live and m.player else ""), 40))
    if live and m.cover and cover:
        for k, line in enumerate(cover):
            o = ((COVER_Y + k) * W + COVER_X) * 2
            c.buf[o : o + 2 * COVER] = line
    else:
        c.sprite("disc", COVER_X, COVER_Y, INK)
    label, colour = TAGS[m.state]
    c.text(TEXT_X + 1, 32, label, "T", colour, inverse=True)
    if live:
        for i, line in enumerate(wrap(m.title or "Unknown title", TITLE_CHARS, TITLE_LINES)):
            put(c, TEXT_X, 62 + 28 * i, line, "B")
        put(c, TEXT_X, 126, clip(m.artist or "Unknown artist", 31), "T", GOLD)
        if m.album:
            for i, line in enumerate(wrap(m.album, 41, 2)):
                put(c, TEXT_X, 150 + 14 * i, line, "L")
    else:
        lines = {
            "stopped": [f"No player on {m.host} has a track loaded.", "Start one and it shows up here."],
            "offline": [f"{m.host} cannot be reached.", "The page comes back when it answers."],
        }[m.state]
        for i, line in enumerate(lines):
            put(c, TEXT_X, 64 + 16 * i, line, "L")
    timeline(c, m, position)
    names = ["icon-previous", "icon-pause" if m.state == "playing" else "icon-play", "icon-next"]
    for k, able in enumerate(enabled(m)):
        button(c, k, names[k], able, k == 1, pressed == k)


# --- touch -----------------------------------------------------------------------------------------------------------


def button_at(x, y):
    """The button whose box, or the MARGIN around it, holds x, y; None for none."""
    for k in range(3):
        bx = BTN_X + k * (BTN_W + BTN_GAP)
        if bx - MARGIN <= x < bx + BTN_W + MARGIN and BTN_Y - MARGIN <= y < BTN_Y + BTN_H + MARGIN:
            return k
    return None


def seeks(m):
    return fill(m, 0) is not None and m.can_seek


def on_bar(m, x, y):
    x0, y0, x1, y1 = BAR_TOUCH
    return seeks(m) and x0 <= x <= x1 and y0 <= y <= y1


def seek_to(m, x):
    return m.length * min(max(x - BAR_X, 0), BAR_W) / BAR_W


class MusicPage:
    """draw(music, at, cover, now) paints the page for music as read at monotonic time at: all of it when what it
    shows changed, else only the time bar's rows when the moving position changed them; it sends only the lines that
    differ, returns the flushed band and sets wake to when the next change is due. grabs(music, start) tells whether a
    press starting there is the page's (an enabled button, or the bar when it seeks): those are never a page swipe.
    hold() shows a press in progress, release() ends it and returns the command to send, confirm() is called once it
    was sent."""

    def __init__(self, screen, big, small, tiny, sprites=None):
        fonts = {"B": Glyphs(big), "T": Glyphs(small), "L": Glyphs(tiny)}
        sprites = dict(sprites or load_sprites(ART))
        sprites |= {f"{n}-off": toned(sprites[n], 6) for n in ("icon-previous", "icon-play", "icon-next")}
        self.s, self.c = screen, Canvas(screen, fonts, sprites)
        self.reset()

    def reset(self):
        self.shown = self.times = self.wake = None
        self.touch = None  # ("button", k) while a finger is on it, ("bar", x) while one seeks, until it is sent
        self.pressed = None  # [k, until, sent]: a released button shows pressed until sent and PRESSED s are over

    def grabs(self, m, start):
        k = button_at(*start)
        return (k is not None and enabled(m)[k]) or on_bar(m, *start)

    def hold(self, m, start, at):
        if on_bar(m, *start):
            self.touch = ("bar", at[0])
        else:
            k = button_at(*start)
            self.touch = ("button", k) if k is not None and enabled(m)[k] and button_at(*at) == k else None

    def release(self, m, start, end, now):
        """The command for a press from start to end: ("next", None), ("seek", seconds), ... or None."""
        self.touch = None
        if on_bar(m, *start):
            self.touch = ("bar", end[0])  # the knob stays where it was let go until the seek is sent
            return "seek", seek_to(m, end[0])
        k = button_at(*start)
        if k is None or not enabled(m)[k] or button_at(*end) != k:
            return None
        self.pressed = [k, now + PRESSED, False]
        return COMMANDS[k], None

    def confirm(self):
        if self.pressed:
            self.pressed[2] = True
        if self.touch and self.touch[0] == "bar":
            self.touch = None

    def position(self, m, at, now):
        if self.touch and self.touch[0] == "bar" and seeks(m):
            return seek_to(m, self.touch[1])
        moving = now - at if m.state == "playing" else 0.0
        return min(max(m.position + moving, 0.0), m.length or MAX_SECONDS)

    def draw(self, m, at, cover, now):
        if self.pressed and self.pressed[2] and now >= self.pressed[1]:
            self.pressed = None
        pressed = self.touch[1] if self.touch and self.touch[0] == "button" else self.pressed and self.pressed[0]
        position = self.position(m, at, now)
        key = (m._replace(position=None), cover if m.cover else None, pressed)
        times = (clock(position), fill(m, position))
        c, done = self.c, []
        if key != self.shown:
            old = bytes(self.s.buf) if self.shown else None
            c.rect(0, 0, W, 320, PAPER)
            page(c, m, position, cover, pressed)
            done = self._flush(0, 320, old)
            self.shown = key
        elif times != self.times:
            y0, y1 = TIMES
            old = bytes(self.s.buf[y0 * W * 2 : y1 * W * 2])
            c.rect(0, y0, W, y1 - y0, PAPER)
            timeline(c, m, position)
            done = self._flush(y0, y1, old)
        self.times = times
        self.wake = self.pressed[1] if self.pressed else None
        px = times[1]
        if m.state == "playing" and px is not None and position < m.length and not self.touch:
            step = (px + 0.5) * m.length / BAR_W - position  # when the fill grows by a pixel
            due = now + min(math.floor(position) + 1 - position, step if step > 0 else 0.05)
            self.wake = min(self.wake or due, due)
        return done

    def _flush(self, y0, y1, old):
        """Flushes the band of lines y0..y1 that differ from old (bytes of those lines; None: all of them)."""
        buf, line = self.s.buf, W * 2
        rows = [
            y
            for y in range(y0, y1)
            if old is None or buf[y * line : (y + 1) * line] != old[(y - y0) * line : (y - y0 + 1) * line]
        ]
        if not rows:
            return []
        self.s.flush(rows[0], rows[-1] + 1)
        return [(rows[0], rows[-1] + 1)]
