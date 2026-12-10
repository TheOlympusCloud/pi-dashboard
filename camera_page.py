"""The Camera page: a Thingino camera, live, in the Camera design (its sprite is in assets/camera).

The aggregator reads the camera (README: Camera page) and serves the page's name and state; the frames come next to
the feed, already scaled to the picture area and packed as RGB565 lines, while the page is shown. The page is drawn
by the design's own code (the functions below, ported from its drawing script) through the Lab page's Canvas. A new
frame repaints only the picture's lines that changed and the footer's 16 lines; anything else that changes paints the
page again and sends only the lines that differ. Standard library only; it runs on the Pi.
"""

import collections
import os
import re
import time

from lab_page import BAYER, GOLD, INK, PAPER, Canvas, Glyphs, H, W, clip, load_sprites

ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "camera")
PIC_X, PIC_Y, PIC_W, PIC_H = 0, 24, 480, 270  # the picture: 16:9, nothing cut; the aggregator's frames are this size
FOOT = (299, 315)  # the footer's text row, the only lines besides the picture a frame changes
BEAT_X, BEAT_Y, BEAT = 8, 303, 8
RATE_X, RIGHT = 24, 472
NAME_CHARS = 16
CORNER_INSET, CORNER_LEN, CORNER_T = 12, 24, 2  # the viewfinder corners of a state
CAM_X, SPRITE_Y = (W - 48) // 2, 86  # sprite `camera`, 48 x 56
HEADING_Y, HELP_Y, HELP_STEP, HELP_CHARS = 158, 194, 16, 60
OFF_LEVEL = 6  # the halftone of something that is off, as the Music page's buttons
STALE = 3.0  # seconds without a frame before the picture is taken away, as on the Printer page
WINDOW = 5.0  # seconds the frame rate is measured over
FEED_STATES = ("live", "offline", "denied", "no login")
TOKEN = "sh ~/pi-dashboard/camera-token.sh"
STATES = {
    # state: (header tag, heading, help lines, camera drawn solid?)
    "starting": ("STARTING", "Waiting for the camera", ["Asking {name} for its first frame."], True),
    "no picture": (
        "NO PICTURE",
        "No picture",
        ["{name} answers, but its frames have stopped.", "The picture returns with the next frame."],
        False,
    ),
    "offline": ("OFFLINE", "Camera offline", ["{name} does not answer.", "The picture returns when it does."], False),
    "denied": (
        "DENIED",
        "Login refused",
        ["{name} refuses the login stored on the Pi.", f"Store the right one: {TOKEN}"],
        False,
    ),
    "no login": ("NO LOGIN", "No login stored", ["The Pi has no login for {name} yet.", f"Store one: {TOKEN}"], False),
}

# The page as the aggregator serves it (README: JSON contract); frame is a file next to the feed
Camera = collections.namedtuple("Camera", "name state frame")


def parse(raw):
    """The feed's camera object -> Camera; an unknown state counts as offline, and raises on a broken shape
    (normalise then rejects the document)."""
    state, frame = raw.get("state"), str(raw.get("frame") or "")
    return Camera(
        str(raw.get("name") or "camera")[:40],
        state if state in FEED_STATES else "offline",
        frame if re.fullmatch(r"[A-Za-z0-9_-][A-Za-z0-9_.-]*", frame) else "",
    )


def frame_rows(frame):
    """A frame from the aggregator (the picture area in RGB565, low byte first) -> views of its lines, without a copy:
    on the B+ each copy of a frame costs 5 ms. Raises on anything else."""
    if len(frame) != PIC_W * PIC_H * 2:
        raise ValueError("not a frame of the picture area")
    view = memoryview(frame)
    return [view[o : o + 2 * PIC_W] for o in range(0, len(frame), 2 * PIC_W)]


def toned(sprite, x, y, level):
    """The sprite with only the pixels where the screen's 4x4 halftone is below level, drawn at x, y: something off."""
    runs = [
        [(i, i + 1) for a, b in row for i in range(a, b) if BAYER[(y + k) & 3][(x + i) & 3] < level]
        for k, row in enumerate(sprite.runs)
    ]
    return sprite._replace(runs=runs)


# --- the page, from the design's drawing script ----------------------------------------------------------------------


def corners(c, x, y, w, h):
    """Viewfinder corners just inside a box."""
    i, n, t = CORNER_INSET, CORNER_LEN, CORNER_T
    for cx, sx in ((x + i, 1), (x + w - i, -1)):
        for cy, sy in ((y + i, 1), (y + h - i, -1)):
            c.rect(min(cx, cx + sx * n), min(cy, cy + sy * t), n, t, INK)
            c.rect(min(cx, cx + sx * t), min(cy, cy + sy * n), t, n, INK)


def footer(c, beat, rate, at):
    """The beat, the frames shown per second and the Pi's clock when the last frame was shown."""
    if beat:
        c.rect(BEAT_X, BEAT_Y, BEAT, BEAT, GOLD)
    else:
        c.frame(BEAT_X, BEAT_Y, BEAT, BEAT, GOLD)
    c.text(RATE_X, FOOT[0], f"{rate:.1f} frames/s", "T", INK)
    c.text(RIGHT, FOOT[0], at, "T", INK, "r")


def page(c, name, state, at):
    """The page but the picture and the footer of a live one; at is the time of the last frame shown, or ""."""
    live = state == "live"
    c.rect(8, 3, 56, 18, GOLD)
    c.text(12, 4, "CAMERA", "T", PAPER, bg=GOLD)
    c.text(74, 4, clip(name, NAME_CHARS), "T", INK)
    c.text(RIGHT - 1, 4, "LIVE" if live else STATES[state][0], "T", GOLD if live else INK, "r", inverse=True)
    if live:
        return
    _, heading, lines, solid = STATES[state]
    corners(c, PIC_X, PIC_Y, PIC_W, PIC_H)
    c.sprite("camera" if solid else "camera-off", CAM_X, SPRITE_Y, INK)
    c.text(W // 2, HEADING_Y, heading, "B", INK, "c")
    for i, line in enumerate(lines):
        c.text(
            W // 2, HELP_Y + HELP_STEP * i, clip(line.format(name=clip(name, NAME_CHARS)), HELP_CHARS), "L", INK, "c"
        )
    if at:
        c.text(RIGHT, FOOT[0], f"last frame {at}", "T", INK, "r")


class CameraPage:
    """take(frame, now) keeps a frame the dashboard fetched; draw(camera, data_at, now) paints the page for the feed's
    camera, read at monotonic time data_at: all of it when the state changed, else a new frame's changed lines and the
    footer. It sends only the lines that differ and returns the flushed bands. reset() forgets the frames: the page
    never shows one kept from an earlier visit."""

    def __init__(self, screen, big, small, tiny, sprites=None, wall=time.time):
        fonts = {"B": Glyphs(big), "T": Glyphs(small), "L": Glyphs(tiny)}
        sprites = dict(sprites or load_sprites(ART))
        sprites["camera-off"] = toned(sprites["camera"], CAM_X, SPRITE_Y, OFF_LEVEL)
        self.s, self.c, self.wall = screen, Canvas(screen, fonts, sprites), wall
        self.reset()

    def reset(self):
        self.frame = self.rows = self.last = self.opened = None
        self.at, self.beat = "", False
        self.times = collections.deque()  # when each frame of the last WINDOW s arrived
        self.shown = self.drawn = self.foot = None
        self.wake = None  # the dashboard draws at every frame it asks for; nothing here waits for a time

    def take(self, frame, now):
        """A frame from the aggregator; the same frame again is not a new one. Raises on a broken one."""
        rows = frame_rows(frame)
        if rows == self.rows:
            return
        self.frame, self.rows, self.last, self.beat = memoryview(frame), rows, now, not self.beat
        self.at = time.strftime("%H:%M:%S", time.localtime(self.wall()))
        self.times.append(now)

    def state(self, cam, data_at, now):
        """What the page shows: a fresh frame is live, unless the feed said otherwise after it came."""
        if cam.state == "no login":
            return "no login"
        fresh = self.last is not None and now - self.last < STALE
        if cam.state != "live" and not (fresh and self.last > data_at):
            return cam.state
        if fresh:
            return "live"
        return "starting" if self.last is None else "no picture"

    def rate(self, now):
        """Frames shown per second over the last WINDOW s: the frames after the first over the time since it, so it
        falls while none come; one frame, over the time the page is shown (1 s at least)."""
        while self.times and self.times[0] <= now - WINDOW:
            self.times.popleft()
        n = len(self.times)
        return (n - 1) / max(now - self.times[0], 0.001) if n > 1 else n / max(now - self.opened, 1.0)

    def draw(self, cam, data_at, now):
        if self.opened is None:
            self.opened = now
        state = self.state(cam, data_at, now)
        live, c, done = state == "live", self.c, []
        key = (cam.name, state, "" if live else self.at)
        foot = (self.beat, round(self.rate(now), 1), self.at) if live else None
        if key != self.shown:
            old = bytes(self.s.buf) if self.shown else None
            c.rect(0, 0, W, H, PAPER)
            page(c, cam.name, state, self.at)
            if live:
                self._picture(0, PIC_H)
                footer(c, *foot)
            done = self._flush(0, H, old)
            self.shown, self.drawn, self.foot = key, self.rows if live else None, foot
            return done
        if live and self.rows is not self.drawn:
            changed = [k for k, line in enumerate(self.rows) if line != self.drawn[k]]
            if changed:
                y0, y1 = PIC_Y + changed[0], PIC_Y + changed[-1] + 1
                self._picture(changed[0], changed[-1] + 1)
                self.s.flush(y0, y1)
                done.append((y0, y1))
            self.drawn = self.rows
        if foot != self.foot:
            y0, y1 = FOOT
            old = bytes(self.s.buf[y0 * W * 2 : y1 * W * 2])
            c.rect(0, y0, W, y1 - y0, PAPER)
            footer(c, *foot)
            done += self._flush(y0, y1, old)
            self.foot = foot
        return done

    def _picture(self, k0, k1):
        """Copies the frame's lines k0..k1 into the picture area at once (the picture spans whole screen lines)."""
        line = 2 * PIC_W
        o = PIC_Y * W * 2
        self.s.buf[o + k0 * line : o + k1 * line] = self.frame[k0 * line : k1 * line]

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
