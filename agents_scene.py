"""The Agents page: a 1-bit animated scene of a small pet at its computer that acts out what the agents are doing.

The plates (one background per mood) and the parts of the render that move (the halo's glow, the lit keys) come
from assets/agents, see its README. Everything else is drawn here: the eyes, the programs on the monitor, speech
and thought bubbles, particles, the mug's steam and the agents' nameplates on the desk.

Behaviour runs as generators ("tracks") that yield how many ms to wait. The director picks the pet's next act at
random for its mood (working, blocked or idle), never one of its last few; a change in the feed interrupts it with
a reaction. Blinks, the halo, the steam, the monitor's LED and the nameplates run as tracks of their own.

Drawing: layers of 1-bit sprites over the plate, composed line by line as 480-bit ints, with a second 480 bits
above them for the pixels drawn in gold: the halo, the plates of working agents, trophies. Only lines that differ
from the screen are turned into RGB565, and each draw flushes them as one band (fbtft sends one range anyway).
Standard library only; it runs on the Pi.
"""

import bisect
import collections
import functools
import heapq
import itertools
import json
import random
import re
import time
import weakref

W, H = 480, 320
FULL = (1 << W) - 1
BOTH = 1 | 1 << W  # times a line's bits: the same bits in its ink and its gold half
GOLD = (226, 172, 58)  # the accent colour, here and on the Printer page
TICK_MS = 100  # changes due within one tick share a flush: at most 10 draws a second, the panel's own limit
MOODS = ("idle", "working", "blocked")
MOOD = {"working": "working", "idle": "idle"}  # any other Multica status counts as blocked
# One agent as the aggregator serves it (see the README's JSON contract); times are Unix seconds, 0 when unknown
Agent = collections.namedtuple(
    "Agent",
    "name status issue title since done failed queued last last_title last_at",
    defaults=("", "", "", 0, 0, 0, 0, "", "", 0),
)
MAX_PLATES = 16
LOG_LEN = 30  # events the monitor's log keeps
CHECKER = (int("10" * (W // 2), 2), int("01" * (W // 2), 2))  # 50 % dither, by line parity

# Where things are on the 480x320 scene (the render fills lines 0-207, the desk below it is drawn by the plates)
EYES = ((132, 96), (165, 95))  # centres of the left and right eye
TEXT = (292, 62, 13, 5)  # the monitor's text area: x, y, columns, lines of the tiny font
BUBBLE = (186, 3)  # top-left of speech bubbles, right of the pet's head
HEAD = (178, 40)  # where bubbles point and particles start
LED = (374, 146)  # the monitor's power light
MUG_POS = (200, 211)  # on the desk by the pet, so it can float the mug over
PLANT_POS = (16, 190)
PLATES_Y = 258


class Sprite:
    """w x h pixels as rows of w-bit ints, leftmost pixel in the top bit. mask rows say which pixels the sprite
    covers; None means all of them."""

    __slots__ = ("__weakref__", "bits", "h", "mask", "w")

    def __init__(self, w, bits, mask=None):
        self.w, self.h, self.bits, self.mask = w, len(bits), bits, mask


def art(*rows):
    """Pixel art from text: '#' ink, '.' paper, anything else transparent."""
    w = max(map(len, rows))
    bits = [int("".join("1" if c == "#" else "0" for c in r.ljust(w)), 2) for r in rows]
    mask = [int("".join("1" if c in "#." else "0" for c in r.ljust(w)), 2) for r in rows]
    return Sprite(w, bits, mask)


def big(sprite):
    """The sprite at twice the size."""

    def dbl(r):
        return int("".join(c * 2 for c in format(r, f"0{sprite.w}b")), 2)

    bits = [dbl(r) for r in sprite.bits for _ in (0, 1)]
    mask = [dbl(r) for r in sprite.mask for _ in (0, 1)] if sprite.mask else None
    return Sprite(sprite.w * 2, bits, mask)


def on_ink(sprite):
    """The sprite drawn in paper, for an inverted (ink) background."""
    return Sprite(sprite.w, [0] * sprite.h, sprite.mask or sprite.bits)


def ellipse(w, h):
    """Rows of a filled w x h ellipse."""
    rows = []
    for r in range(h):
        y = (r + 0.5) / h * 2 - 1
        half = w / 2 * max(0.0, 1 - y * y) ** 0.5
        a, b = round(w / 2 - half), round(w / 2 + half)
        rows.append(((1 << (b - a)) - 1) << (w - b) if b > a else 0)
    return rows


def read_pbm(path):
    """Binary PBM -> (w, h, rows as w-bit ints)."""
    with open(path, "rb") as f:
        data = f.read()
    head = re.match(rb"P4\s+(\d+)\s+(\d+)\s", data)
    w, h = (int(head[1]), int(head[2])) if head else (0, 0)
    stride = (w + 7) // 8
    if not head or len(data) - head.end() != stride * h:
        raise ValueError(f"{path} is not a binary PBM")
    raster, pad = data[head.end() :], stride * 8 - w
    return w, h, [int.from_bytes(raster[o : o + stride], "big") >> pad for o in range(0, h * stride, stride)]


class Glyphs:
    """1-bit text from a PSF font (the dashboard's Font)."""

    def __init__(self, font):
        self.f, self.w, self.h, self.cache = font, font.w, font.h, {}

    def rows(self, ch):
        f = self.f
        i = f.map.get(ch, f.fallback)
        r = self.cache.get(i)
        if r is None:
            o, rb = f.off + i * f.size, f.rowbytes
            r = self.cache[i] = [
                int.from_bytes(f.raw[o + k * rb : o + (k + 1) * rb], "big") >> (rb * 8 - f.w) for k in range(f.h)
            ]
        return r

    def line(self, text):
        """Rows of one line of text, len(text) * w bits wide; characters the font lacks are drawn as spaces."""
        out = [0] * self.h
        for ch in text:
            ch = ch if ch in self.f.map else " "
            g = self.rows(ch)
            out = [(a << self.w) | b for a, b in zip(out, g)]
        return out

    def sprite(self, text, invert=False):
        rows, w = self.line(text), len(text) * self.w
        return Sprite(w, [r ^ ((1 << w) - 1) for r in rows] if invert else rows)


class Canvas:
    """Layers of sprites over a plate. compose() returns the lines whose pixels changed since the last call.

    A line is an int: its low W bits are ink, the W bits above them the ink drawn in gold.
    """

    def __init__(self, plate):
        self.plate, self.lines, self.layers, self.order = plate, list(plate), {}, []
        self.dirty, self.placed = set(range(H)), weakref.WeakKeyDictionary()  # sprite -> {(x, gold): rows}

    def set_plate(self, plate):
        if plate is not self.plate:
            self.plate = plate
            self.dirty.update(range(H))

    def put(self, name, sprite, x, y, z=0, gold=False):
        """Shows sprite with its top-left corner at x, y (it may stick out of the screen); gold draws its ink in
        gold."""
        at = self.placed.setdefault(sprite, {})
        rows = at.get((x, gold))
        if rows is None:  # the sprite's rows moved to x as screen-wide ints; most sprites come back to the same x
            shift = W - x - sprite.w

            def place(r):
                return (r << shift if shift >= 0 else r >> -shift) & FULL

            mask = sprite.mask or [(1 << sprite.w) - 1] * sprite.h
            rows = [(place(b) * (BOTH if gold else 1), (FULL ^ place(m)) * BOTH) for b, m in zip(sprite.bits, mask)]
            at[x, gold] = rows
        old = self.layers.get(name)
        if old and old[:3] == (z, x, y) and old[4] is rows:
            return
        self._touch(old)
        self.layers[name] = (z, x, y, sprite, rows)
        self._touch(self.layers[name])
        self.order = None

    def drop(self, *names):
        for name in names:
            self._touch(self.layers.pop(name, None))
        self.order = None

    def drop_prefix(self, prefix):
        self.drop(*[n for n in self.layers if n.startswith(prefix)])

    def _touch(self, layer):
        if layer:
            y = layer[2]
            self.dirty.update(range(max(0, y), min(H, y + layer[3].h)))

    def compose(self):
        if not self.dirty:
            return []
        if self.order is None:
            self.order = sorted(self.layers.values(), key=lambda v: v[0])
        ys = sorted(self.dirty)
        self.dirty.clear()
        new = {y: self.plate[y] for y in ys}
        for _, _, ly, sprite, rows in self.order:  # layer by layer, over the dirty lines each one covers
            for y in ys[bisect.bisect_left(ys, ly) : bisect.bisect_left(ys, ly + sprite.h)]:
                bits, keep = rows[y - ly]
                new[y] = new[y] & keep | bits
        lines, changed = self.lines, []
        for y in ys:
            if new[y] != lines[y]:
                lines[y] = new[y]
                changed.append(y)
        return changed


class SceneArt:
    """The scene's assets (assets/agents, version 4 of its manifest), checked and loaded."""

    def __init__(self, root, small, tiny):
        with open(f"{root}/manifest.json", encoding="utf-8") as f:
            m = json.load(f)
        if m.get("version") != 4:
            raise ValueError("the art is not version 4 (fullscreen layers)")
        self.colors = {k: tuple(v) for k, v in m["colors"].items()}
        self.plates = {}
        for mood in MOODS:
            w, h, rows = read_pbm(f"{root}/{m['plates'][mood]}")
            if (w, h) != (W, H):
                raise ValueError(f"plate {mood} is {w}x{h}, not {W}x{H}")
            self.plates[mood] = rows
        self.frames = {}
        for name in ("body", "keys"):
            spec = m["layers"][name]
            w, h, rows = read_pbm(f"{root}/{spec['file']}")
            n, fh = spec["frames"], spec["h"]
            if (w, h) != (spec["w"], fh * n) or not (0 <= spec["x"] <= W - w and 0 <= spec["y"] <= H - fh):
                raise ValueError(f"{name} frames do not match the manifest or leave the screen")
            mask = None
            if "mask" in spec:  # the body is cut out along it, so it can move over the plate
                mw, mh, mask = read_pbm(f"{root}/{spec['mask']}")
                if (mw, mh) != (w, fh):
                    raise ValueError(f"{name} mask is {mw}x{mh}, not {w}x{fh}")
            frames = [rows[f * fh : (f + 1) * fh] for f in range(n)]
            sprites = [Sprite(w, [b & k for b, k in zip(f, mask)], mask) if mask else Sprite(w, f) for f in frames]
            self.frames[name] = (spec["x"], spec["y"], sprites)
        self.body = {mood: m["layers"]["body"]["moods"][mood] for mood in MOODS}
        if not all(
            self.body[mood] and all(0 <= f < len(self.frames["body"][2]) for f in self.body[mood]) for mood in MOODS
        ):
            raise ValueError("every mood needs body frames that exist")
        self.small, self.tiny = Glyphs(small), Glyphs(tiny)
        if self.tiny.w * TEXT[2] > 84 or self.tiny.h * TEXT[3] > 62:
            raise ValueError("the tiny font does not fit the monitor")


# --- the scene's words and pictures ------------------------------------------------------------------------------

TYPOS = "qwertyuiopasdfghjklzxcvbnm"
BIG = {
    "check": art(
        "                 ##",
        "                ###",
        "               ### ",
        "              ###  ",
        "   ##        ###   ",
        "   ###      ###    ",
        "    ###    ###     ",
        "     ###  ###      ",
        "      ######       ",
        "       ####        ",
        "        ##         ",
    ),
    "bang": art(" ### ", " ### ", " ### ", " ### ", " ### ", " ### ", "  #  ", "  #  ", "     ", " ### ", " ### "),
    "cross": art(
        "##       ##",
        " ##     ## ",
        "  ##   ##  ",
        "   ## ##   ",
        "    ###    ",
        "   ## ##   ",
        "  ##   ##  ",
        " ##     ## ",
        "##       ##",
    ),
}
BIG = {k: big(v) for k, v in BIG.items()}
ICON_AT = {"check": (312, 80), "bang": (326, 78)}  # on the monitor, between its first and last line of text
FX = {
    "z": art("###", "  #", " # ", "#  ", "###"),
    "Z": art("#####", "   # ", "  #  ", " #   ", "#####"),
    "drop": art("  #  ", "  #  ", " ### ", " ##.#", "#####", "#####", " ### "),
    "star": art("  #  ", "  #  ", "## ##", "  #  ", "  #  "),
    "spark": art(" # ", "###", " # "),
    "dot": art("#"),
    "note": art("  ##", "  # ", "  # ", "### ", "### "),
    "heart": art(" # # ", "#####", "#####", " ### ", "  #  "),
    "bulb": art(" ### ", "#...#", "#...#", " #.# ", " ### ", " ### "),
    "q": art(" ### ", "#   #", "   # ", "  #  ", "     ", "  #  "),
    "bang": art("#", "#", "#", " ", "#"),
    "bit": art("##"),
    "bar": art("#", "#"),
    "steam": art(" #", "# ", " #", "# "),
}
LED_ART = (art(" # ", "###", " # "), art("###", "###", "###"))  # dim, bright
MUG_ART = big(
    art(
        " ##########   ",
        "#..........#  ",
        "############  ",
        "#.#........###",
        "#.#........# #",
        "#.#........# #",
        "#.#........# #",
        "#.#........###",
        "#.#........#  ",
        "#.#........#  ",
        "#..........#  ",
        " #........#   ",
        "  ########    ",
    )
)
EYE_ART = {
    k: big(v)
    for k, v in {
        "happy": art("  #####  ", " ##   ## ", "##     ##", "#       #"),
        "left": art("##     ", " ###   ", "   ### ", "     ##", "   ### ", " ###   ", "##     "),
        "right": art("     ##", "   ### ", " ###   ", "##     ", " ###   ", "   ### ", "     ##"),
        "x": art("##   ##", " ## ## ", "  ###  ", " ## ## ", "##   ##"),
        "star": art("   #   ", "   #   ", "  ###  ", "#######", "  ###  ", "   #   ", "   #   "),
    }.items()
}
# eye shapes: (w, h) of an ellipse
SHAPES = {"oval": (13, 32), "wide": (17, 34), "round": (19, 19), "slit": (21, 6), "soft": (13, 22)}


ACTS = {mood: [] for mood in MOODS}  # mood -> [(weight, act)], filled by agents_acts.py
REACTIONS = {}  # kind -> reaction


def act(mood, weight=1):
    """Registers a generator function f(scene) as an act the pet may play in mood, picked by weight."""

    def register(f):
        ACTS[mood].append((weight, f))
        return f

    return register


def reaction(kind):
    """Registers a generator function f(scene, who) that plays when the feed changes this way."""

    def register(f):
        REACTIONS[kind] = f
        return f

    return register


def animations():
    """Every act and reaction by name."""
    import agents_acts  # noqa: F401 - registers them

    return {f.__name__: f for acts in ACTS.values() for _, f in acts} | {f.__name__: f for f in REACTIONS.values()}


class Scene:
    """The Agents page. draw(agents, now) repaints what changed and returns the flushed bands; wake is when the next
    change is due (monotonic seconds) or None; reset() makes the next draw paint everything."""

    def __init__(self, screen, art_, seed=None, clock=time.time):
        animations()  # the acts register themselves on import
        self.clock, self.log, self.info, self.names, self.stuck_at = clock, [], {}, [], {}
        self.fail_base = {}  # agent -> its failed count when its current run began
        self.s, self.art = screen, art_
        self.rng = random.Random(seed)
        self.canvas = Canvas(art_.plates["idle"])
        self.queue, self.slots, self.seq = [], {}, itertools.count()
        self.t = 0
        self.agents, self.status, self.mood, self.goal = None, {}, None, None
        self.eye = {"shape": "slit", "lid": 0.0, "dx": 0, "dy": 0, "art": None}
        self.events, self.tasks, self.cursor, self.reacting, self.act = [], [], 0, False, None
        self.halo_ms, self.halo_dir, self.spins, self.next_sweep, self.had_data = 110, 1, 0, 0, False
        self.offset, self.body_frame, self.mug_at = (0, 0), 0, MUG_POS
        self.shown, self.wake, self.np_cache = None, None, {}
        ink, paper = (_rgb565(*art_.colors[k]) for k in ("ink", "paper"))
        self.lut = [b"".join(ink if b >> (7 - i) & 1 else paper for i in range(8)) for b in range(256)]
        self.gold, self.colors = (gold := _rgb565(*GOLD)), (paper, ink)
        self.glut = [b"".join(gold if b >> (7 - i) & 1 else paper for i in range(8)) for b in range(256)]
        self.mixed = {}  # (ink byte, gold byte) -> 8 pixels, for the few bytes that are part gold, part ink
        self.plates, self.plate_font = {}, art_.small

    # --- driving -------------------------------------------------------------------------------------------------

    def reset(self):
        self.shown = None

    def draw(self, agents, now):
        ms = int(now * 1000 + 0.5)  # int() alone turns 1.13 s into 1129 ms and misses what is due at 1130
        self.t = ms
        if agents != self.agents:
            self._feed(agents)
        while self.queue and self.queue[0][0] <= ms:
            due, _, slot, gen = heapq.heappop(self.queue)
            if self.slots.get(slot) is not gen:
                continue
            self.t = due
            try:
                wait = next(gen)
            except StopIteration:
                wait = None
            if wait is None:
                if self.slots.get(slot) is gen:
                    del self.slots[slot]
                continue
            nxt = due + max(wait, 1)
            heapq.heappush(self.queue, (nxt if nxt > ms - 1000 else ms + wait, next(self.seq), slot, gen))
        self.t = ms
        due = self.queue[0][0] if self.queue else None
        self.wake = None if due is None else -(-due // TICK_MS) * TICK_MS / 1000
        return self._paint(self.canvas.compose())

    def start(self, slot, gen, delay=0):
        self.slots[slot] = gen
        heapq.heappush(self.queue, (self.t + delay, next(self.seq), slot, gen))

    def _paint(self, changed):
        lines, shown, buf = self.canvas.lines, self.shown, self.s.buf
        if shown is None:
            changed, shown = range(H), [v ^ FULL for v in lines]  # differs from every line in every pixel
            self.shown = shown
        else:
            changed = [y for y in changed if shown[y] != lines[y]]
        if not changed:
            return []
        for y in changed:  # converts only the bytes from the first to the last pixel that changed
            v = lines[y]
            diff = v ^ shown[y]
            diff = (diff | diff >> W) & FULL  # in ink or in gold
            b0, b1 = (W - diff.bit_length()) // 8, (W - (diff & -diff).bit_length()) // 8 + 1
            o = y * W * 2
            buf[o + b0 * 16 : o + b1 * 16] = self.line_rgb(v, b0, b1)
            shown[y] = v
        y0, y1 = changed[0], changed[-1] + 1
        self.s.flush(y0, y1)
        return [(y0, y1)]

    def line_rgb(self, v, b0=0, b1=W // 8):
        """RGB565 of a canvas line, from its byte b0 to b1 (pixel b0 * 8 to b1 * 8): ink, paper, and gold."""
        ink = (v & FULL).to_bytes(W // 8, "big")[b0:b1]
        if not v >> W:
            return b"".join(map(self.lut.__getitem__, ink))
        # byte by byte: a gold layer's bytes are all gold (the halo is dotted: runs of gold would be 1 or 2 px)
        lut, glut = self.lut, self.glut
        gold = (v >> W).to_bytes(W // 8, "big")[b0:b1]
        return b"".join([lut[i] if not g else glut[i] if g == i else self._mixed(i, g) for i, g in zip(ink, gold)])

    def _mixed(self, i, g):
        out = self.mixed.get((i, g))
        if out is None:
            px = [self.gold if g >> k & 1 else self.colors[i >> k & 1] for k in range(7, -1, -1)]
            out = self.mixed[i, g] = b"".join(px)
        return out

    # --- the feed --------------------------------------------------------------------------------------------------

    def _feed(self, agents):
        agents = tuple(a if isinstance(a, Agent) else Agent(*a) for a in agents)
        first = self.agents is None
        self.agents = agents
        offline = not agents or all(a.status == "unknown" for a in agents)  # no data yet, or the aggregator is stale
        names = [a.name for a in agents][:MAX_PLATES]
        if names != self.names:
            self._layout_plates(names)
        old, old_info, self.status, self.info = self.status, self.info, {}, {a.name: a for a in agents}
        for a in agents:
            self.status[a.name] = (MOOD.get(a.status, "blocked"), a.issue, a.title)
        states = {st for st, _, _ in self.status.values()}
        mood = next((m for m in ("working", "blocked", "idle") if m in states), "blocked")
        self.tasks = [
            (a.name, a.issue, a.title) for a in agents if MOOD.get(a.status) == "working" and (a.issue or a.title)
        ]
        for name in self.names:
            self._plate(name)
        bases = dict(self.fail_base)  # a failure may be counted a poll before the agent stops working
        self.fail_base = {a.name: bases.get(a.name, a.failed) for a in agents if MOOD.get(a.status) == "working"}
        if not offline and not self.log:  # start the log from what the agents finished today
            now = time.localtime(self.clock())
            midnight = self.clock() - now.tm_hour * 3600 - now.tm_min * 60 - now.tm_sec
            self.log = sorted((a.last_at, a.name, "+", a.last) for a in agents if a.last_at >= midnight)[-LOG_LEN:]
        was_online, self.had_data = self.had_data, not offline
        goal, self.goal = self.goal, mood  # the mood once queued reactions have played
        if first:
            self._set_mood(mood)
            for slot, gen in (("blink", self.blinker()), ("halo", self.halo()), ("ambient", self.ambient())):
                self.start(slot, gen, self.rng.randint(0, 400))
            self.start("director", self.director(), 600)
            return
        events = []
        if offline:
            if was_online:
                events.append(("offline", None))
        elif not was_online:
            events.append(("online", mood))
        else:
            for name, (state, issue, _) in self.status.items():
                was = old.get(name, ("idle", "", ""))
                if state != was[0] or (state == "working" and issue != was[1]):
                    kind = {"working": "started", "blocked": "blocked"}.get(state)
                    kind = kind or ("unblocked" if was[0] == "blocked" else "finished")
                    base = bases.get(name, old_info[name].failed if name in old_info else 0)
                    if kind == "finished" and self.info[name].failed > base:
                        kind = "failed"  # the run ended, but in failure
                    events.append((kind, name))
                    mark = {"started": ">", "blocked": "!", "unblocked": "~", "finished": "+", "failed": "x"}[kind]
                    self.note(name, mark, issue if kind == "started" else was[1])
                    if kind == "blocked":
                        self.stuck_at[name] = self.clock()
            events = events[:3]  # a burst plays its first few, the plates show the rest
            if mood != goal:
                kind = {"working": "wake", "idle": "sleep", "blocked": "alarm"}[mood]
                events = events + [(kind, mood)] if kind == "sleep" else [(kind, mood)] + events
        self.events = (self.events + events)[-4:]  # the latest batch (3 agents and a mood) wins over old news
        if self.events and not self.reacting:
            self.reacting = True
            self.start("director", self.react())

    # --- layers ----------------------------------------------------------------------------------------------------

    def _set_mood(self, mood):
        self.mood = mood
        self.canvas.set_plate(self.art.plates[mood])
        self.canvas.drop("keys", "screen", "icon", "cursor", "led")
        self._body(self.art.body[mood][0])
        self.look({"working": "oval", "blocked": "round", "idle": "slit"}[mood], dx=0, dy=0)

    def _body(self, frame):
        """Shows body frame (with the glow where it is on the halo) at the body's offset."""
        x, y, frames = self.art.frames["body"]
        self.body_frame = frame
        self.canvas.put("body", frames[frame], x + self.offset[0], y + self.offset[1], 1, gold=True)  # a gold halo

    def move(self, dx=0, dy=0):
        """Moves the pet by dx, dy px from its place, in steps of 4: on the dither's grid, so it leaves no seam."""
        self.offset = (round(dx / 4) * 4, round(dy / 4) * 4)
        self._body(self.body_frame)
        self.look()

    def look(self, shape=None, lid=None, dx=None, dy=None, art_=False):
        """Sets the eyes; art_ selects a drawn pair (happy, x, star, left/right squint) or False for shapes."""
        e = self.eye
        for k, v in (("shape", shape), ("lid", lid), ("dx", dx), ("dy", dy)):
            if v is not None:
                e[k] = v
        if art_ is not False:
            e["art"] = art_
        for i, (cx, cy) in enumerate(EYES):
            if e["art"]:
                sp = EYE_ART[("left", "right")[i] if e["art"] == "squint" else e["art"]]
                w = sp.w
            else:
                w, h = SHAPES[e["shape"]]
                sp = _eye(w, h, e["lid"], i == 1)
            ox, oy = self.offset
            self.canvas.put(f"eye{i}", sp, cx - w // 2 + e["dx"] + ox, cy - sp.h // 2 + e["dy"] + oy, 5)

    def screen(self, lines=(), invert=False, cursor=False):
        """The monitor shows the last 5 of lines, 13 characters each, with a block cursor after the last."""
        x, y, cols, rows = TEXT
        tiny = self.art.tiny
        w, lines = cols * tiny.w, [str(t)[:cols] for t in lines][-rows:]
        out = []
        for line in lines:
            out += [r << (w - len(line) * tiny.w) for r in tiny.line(line)]
        out += [0] * (rows * tiny.h - len(out))
        if cursor:
            n, col = max(len(lines), 1), min(len(lines[-1]) if lines else 0, cols - 1)
            for k in range(tiny.h - 3, tiny.h - 1):
                out[(n - 1) * tiny.h + k] |= ((1 << tiny.w) - 1) << (w - (col + 1) * tiny.w)
        if invert:
            out = [r ^ ((1 << w) - 1) for r in out]
        self.canvas.put("screen", Sprite(w, out), x - 2, y, 3)

    def say(self, text, ms=2600, think=False):
        """A speech bubble by the pet's head, or a thought bubble with think."""
        tiny = self.art.tiny
        lines = _wrap(text, 28)[:2] or [""]
        w, h = max(map(len, lines)) * tiny.w + 10, len(lines) * tiny.h + 6
        side, inside = (1 << (w - 1)) | 1, ((1 << (w - 2)) - 1) << 1
        rows = [inside] + [side] * (h - 2) + [inside]
        mask = [inside] + [(1 << w) - 1] * (h - 2) + [inside]  # rounded corners
        for k, line in enumerate(lines):
            for r, bits in enumerate(tiny.line(line)):
                rows[3 + k * tiny.h + r] |= bits << (w - 5 - len(line) * tiny.w)
        tail = art("    ##", "  ###", " ##", "#") if not think else art("  ##", "  ##", "", "#")
        for r, bits in enumerate(tail.bits):
            shift = w - tail.w - 2
            rows.append(bits << shift)
            mask.append(tail.mask[r] << shift)
        self.canvas.put("bubble", Sprite(w, rows, mask), BUBBLE[0], BUBBLE[1], 8)
        self.start("bubble", self._expire("bubble", ms))

    def _tidy(self):
        """Clears what an act cut off by a reaction may have left: its icon, lit keys, snore bubble, firefly, the
        eyes it drew or half-closed, and a spin it started."""
        self.canvas.drop("icon", "keys", "snot", "fly")
        self.canvas.drop_prefix("prop:")
        self.spin(0)
        self.move(0, 0)
        self.mug_at = MUG_POS
        self.look(lid=0.0, art_=None)

    def note(self, name, mark, issue=""):
        """Logs what an agent just did: > started, + finished, ! blocked, ~ free again."""
        self.log = (self.log + [(self.clock(), name, mark, issue)])[-LOG_LEN:]

    def working(self):
        """The agents at work, longest running first."""
        return sorted((a for a in self.agents or () if MOOD.get(a.status) == "working"), key=lambda a: a.since or 9e9)

    def towards(self, name):
        """The eye offset that looks at an agent's nameplate."""
        x, w, _ = self.plates.get(name, (240, 0, PLATES_Y))
        return max(-9, min(9, (x + w // 2 - 150) // 25)), 7

    def _expire(self, *names_and_ms):
        *names, ms = names_and_ms
        yield ms
        self.canvas.drop(*names)

    def _layout_plates(self, names):
        """Places a nameplate per agent on the desk: in the big font if they fit in one row, else in the small one,
        else in two rows of it."""
        self.canvas.drop_prefix("np:")
        self.names, self.plates, self.np_cache = names, {}, {}
        for font, rows in ((self.art.small, 1), (self.art.tiny, 1), (self.art.tiny, 2)):
            per = -(-len(names) // rows) if names else 1
            lines = [names[k : k + per] for k in range(0, len(names), per)]
            if all(sum(len(n) * font.w + 12 for n in line) + 4 * (len(line) + 1) <= W for line in lines):
                break
        self.plate_font = font
        for r, line in enumerate(lines):
            widths = [len(n) * font.w + 12 for n in line]
            gap = max(4, (W - sum(widths)) // (len(line) + 1))
            x = (W - sum(widths) - gap * (len(line) - 1)) // 2
            for name, w in zip(line, widths):
                self.plates[name] = (x, w, PLATES_Y + r * (font.h + 8))
                x += w + gap

    def _plate(self, name, look=None, dy=0, dx=0):
        """A nameplate on the desk: lit while its agent works, dim while idle, framed and blinking while blocked."""
        if name not in self.plates:
            return
        x, w, y = self.plates[name]
        if look is None:
            unknown = self.info.get(name, Agent(name)).status == "unknown"
            look = "dim" if unknown else {"working": "lit", "idle": "dim", "blocked": "alert"}[self.status[name][0]]
        sp = self.np_cache.get((name, look))
        if sp is None:
            small = self.plate_font
            h, tw = small.h + 6, len(name) * small.w
            full, inside, side = (1 << w) - 1, ((1 << (w - 2)) - 1) << 1, (1 << (w - 1)) | 1
            pad = w - tw - (w - tw) // 2
            text = [0] * 3 + [r << pad for r in small.line(name.upper())] + [0] * 3
            dots = (CHECKER[0] >> (W - w), CHECKER[1] >> (W - w))
            if look == "lit":
                rows = [inside] + [full & ~t for t in text[1:-1]] + [inside]
            elif look == "alert":  # a double frame
                double = side | 1 << (w - 2) | 2
                rows = [inside, full] + [double | t for t in text[2:-2]] + [full, inside]
            else:  # a dotted frame; the name stays solid, so it reads in the small font too
                rows = [(inside if r in (0, h - 1) else side) & dots[r % 2] | text[r] for r in range(h)]
            sp = self.np_cache[name, look] = Sprite(w, rows + [inside & dots[0]], None)
        self.canvas.put(f"np:{name}", sp, x + dx, y + dy, 4, gold=look == "lit")

    # --- tracks ------------------------------------------------------------------------------------------------------

    def blinker(self):
        rng = self.rng
        while True:
            yield rng.randint(1800, 5200) if self.mood != "idle" else rng.randint(4000, 9000)
            e = self.eye
            if e["art"] or e["lid"] >= 0.9 or self.reacting:
                continue
            for _ in range(2 if rng.random() < 0.2 else 1):
                lid = e["lid"]
                for v in (0.7, 1.0, lid):
                    self.look(lid=v)
                    yield 60
                yield 120

    def halo(self):
        """The glow on the halo rests, runs round the ring now and then, and spins when an act asks for it."""
        frames, f = self.art.body["working"], 0
        while True:
            if self.mood != "working":
                f = self.spins = 0
                yield 500
                continue
            if self.spins <= 0 and self.t >= self.next_sweep:
                self.spin(1)
            if self.spins <= 0:
                self._body(frames[0])  # at rest
                yield 300
                continue
            f = (f + self.halo_dir) % len(frames)
            if f == 0:
                self.spins -= 1
                if self.spins <= 0:  # a full spin is ~100 lines a frame, the scene's dearest move: rest a while
                    self.next_sweep = self.t + self.rng.randint(8000, 20000)
            self._body(frames[f])
            yield self.halo_ms

    def spin(self, turns, ms=110, direction=1):
        self.spins, self.halo_ms, self.halo_dir = turns, ms, direction

    def ambient(self):
        """Puffs of steam from the mug while working, the monitor's breathing power light while idle, blocked
        nameplates blinking."""
        n, puff = 0, 0
        while True:
            n += 1
            mood = self.mood
            self.canvas.put("mug", MUG_ART, *self.mug_at, 6)
            self.canvas.put("plant", plant(min(7, sum(a.done for a in self.agents or ()))), *PLANT_POS, 4)
            if mood == "working" and puff == 0 and self.rng.random() < 0.05:
                puff = 6  # constant steam costs as much as the eyes and the monitor together: it comes in puffs
            if puff:
                puff -= 1
                for k in range(3):
                    x = self.mug_at[0] + 7 + k * 6 + (1 if (n + k) % 4 < 2 else -1)
                    self.canvas.put(f"steam{k}", FX["steam"], x, self.mug_at[1] - 8 - ((n + k * 3) % 9) * 2, 4)
            else:
                self.canvas.drop("steam0", "steam1", "steam2")
            if mood == "idle" and n % 2:
                self.canvas.put("led", LED_ART[n % 8 < 4], *LED, 2)
            else:
                self.canvas.drop("led")
            for name, (state, _, _) in self.status.items():
                if state == "blocked" and self.info[name].status != "unknown":
                    self._plate(name, "alert" if n % 4 < 2 else "dim")
            yield 400

    def director(self):
        last = []
        while True:
            acts = [a for a in ACTS[self.mood] if a[1] not in last] or ACTS[self.mood]
            play = self.rng.choices([a[1] for a in acts], [a[0] for a in acts])[0]
            last = (last + [play])[-3:]
            self.act = play.__name__
            yield from play(self)
            yield self.rng.randint(300, 2200)

    def react(self):
        self._tidy()
        while self.events:
            kind, who = self.events.pop(0)
            self.act = f"react_{kind}"
            yield from REACTIONS[kind](self, who)
        if self.mood != self.goal:  # its mood reaction was cut from a full queue
            self._set_mood(self.goal)
        self.reacting = False
        self.start("director", self.director(), 400)

    # --- shared moves ------------------------------------------------------------------------------------------------

    def typing(self, lines, speed=(120, 260), typos=True):
        """Types lines on the monitor in bursts of 1-3 characters with lit keys, fixing the odd typo. speed is
        the ms between bursts: a draw per burst instead of per character halves what typing costs."""
        rng, keys = self.rng, self.art.frames["keys"]
        done = []
        for line in lines:
            cur = ""
            while len(cur) < len(line):
                if typos and rng.random() < 0.06:
                    self.screen(done + [cur + rng.choice(TYPOS)], cursor=True)
                    yield rng.randint(200, 350)
                    self.screen(done + [cur], cursor=True)
                    yield rng.randint(120, 200)
                cur = line[: len(cur) + rng.randint(1, 3)]
                self.screen(done + [cur], cursor=True)
                self.canvas.put("keys", keys[2][rng.randrange(1, len(keys[2]))], keys[0], keys[1], 2)
                yield rng.randint(*speed)
            done.append(cur)
            if rng.random() < 0.25:
                self.look(dx=rng.choice((4, 6)), dy=rng.choice((2, 4)))
                yield rng.randint(300, 900)
                self.look(dx=7, dy=-1)
        self.canvas.drop("keys")
        self.screen(done, cursor=True)

    def gaze(self, dx, dy, ms):
        self.look(dx=dx, dy=dy)
        yield ms

    def fx(self, slot, gen):
        self.start(f"fx:{slot}", gen)

    def rise(self, name, sprite, x, y, steps=10, dy=-3, wobble=2, ms=120, grow=None):
        """A particle drifting up from x, y, wobbling, then gone."""
        for k in range(steps):
            sp = grow[min(k * len(grow) // steps, len(grow) - 1)] if grow else sprite
            self.canvas.put(name, sp, x + (wobble if k % 4 < 2 else -wobble) * (k > 0), y + k * dy, 7)
            yield ms
        self.canvas.drop(name)

    def burst(self, name, x, y, n=8, sprite=None, steps=8, spread=4, fall=False, ms=90, gold=False):
        """Particles flying out of x, y (or confetti falling when fall is set), in gold when gold is set."""
        rng = self.rng
        parts = [(rng.uniform(-spread, spread), rng.uniform(-spread, 1 if fall else spread)) for _ in range(n)]
        for k in range(steps):
            for i, (vx, vy) in enumerate(parts):
                sp = sprite or (FX["bit"] if i % 2 else FX["bar"])
                py = y + vy * k + (k * k * 0.6 if fall else 0)
                self.canvas.put(f"{name}{i}", sp, int(x + vx * k), int(py), 7, gold)
            yield ms
        self.canvas.drop_prefix(name)

    def blocked_names(self):
        return [n for n, s in self.status.items() if s[0] == "blocked"] or ["?"]


@functools.lru_cache(maxsize=256)
def _eye(w, h, lid, shaded):
    """An eye: a w x h ellipse whose top `lid` part is shut (1.0: closed, a line). The right eye has a dithered
    rim on its right, like the render."""
    pad = 6 if shaded else 0
    rows = [r << pad for r in ellipse(w, h)]
    if shaded:
        rim = ellipse(w + pad, h)
        rows = [r | (o & ~r & (0xAAAAAAAAAAAA if k % 2 else 0x555555555555)) for k, (r, o) in enumerate(zip(rows, rim))]
    cut = round(lid * h)
    if cut >= h - 1:
        rows = [0] * (h - 2) + [((1 << w) - 1) << pad] * 2
    else:
        rows = [0] * cut + rows[cut:]
    return Sprite(w + pad, rows, rows)


def _wrap(text, width):
    words, out, cur = str(text).split(), [], ""
    for word in words:
        word = word[:width]
        if cur and len(cur) + 1 + len(word) > width:
            out.append(cur)
            cur = word
        else:
            cur = f"{cur} {word}".strip()
    return out + [cur] if cur else out


@functools.lru_cache(maxsize=8)
def plant(leaves):
    """A potted plant with a leaf per run finished today (7 at most): the desk shows the day's work."""
    rows = [" " * 15] * 18
    stem = 7
    grid = [list(r) for r in rows]
    for y in range(18 - 2 * leaves - 2, 18):
        grid[y][stem] = "#"
    for k in range(leaves):
        y = 16 - 2 * k
        side = -1 if k % 2 else 1
        for d in (1, 2, 3):
            grid[y - (d == 3)][stem + side * d] = "#"
    pot = ["  ###########  ", "  #.........#  ", "   #.......#   ", "   #.......#   ", "    #######    "]
    return big(art(*("".join(r) for r in grid), *pot))


def hhmm(t):
    """Unix seconds -> local "21:20"; "--:--" for a time the platform cannot convert."""
    try:
        return time.strftime("%H:%M", time.localtime(t))
    except (OverflowError, OSError, ValueError):
        return "--:--"


def took(seconds):
    """A duration as the monitor shows it: 45s, 12m, 2h05, 3d."""
    seconds = max(0, int(seconds))
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m"
    if seconds < 86400:
        return f"{seconds // 3600}h{seconds % 3600 // 60:02d}"
    return f"{seconds // 86400}d"


def num(issue):
    """OLYMPUS-442 -> 442: the short form when space is tight."""
    return issue.rpartition("-")[2] or issue


def _rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")
