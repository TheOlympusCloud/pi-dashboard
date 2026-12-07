"""The Agents page: a 1-bit animated scene of a small pet at its computer that acts out what the agents are doing.

The plates (one background per mood) and the parts of the render that move (the halo's glow, the lit keys) come
from assets/agents, see its README. Everything else is drawn here: the eyes, the programs on the monitor, speech
and thought bubbles, particles, the mug's steam and the agents' nameplates on the desk.

Behaviour runs as generators ("tracks") that yield how many ms to wait. The director picks the pet's next act at
random for its mood (working, blocked or idle), never one of its last few; a change in the feed interrupts it with
a reaction. Blinks, the halo, the steam, the monitor's LED and the nameplates run as tracks of their own.

Drawing: layers of 1-bit sprites over the plate, composed line by line as 480-bit ints. Only lines that differ
from the screen are turned into RGB565, and each draw flushes them as one band (fbtft sends one range anyway).
Standard library only; it runs on the Pi.
"""

import bisect
import functools
import heapq
import itertools
import json
import random
import re
import weakref

W, H = 480, 320
FULL = (1 << W) - 1
TICK_MS = 100  # changes due within one tick share a flush: at most 10 draws a second, the panel's own limit
MOODS = ("idle", "working", "blocked")
MOOD = {"working": "working", "idle": "idle"}  # any other Multica status counts as blocked
CHECKER = (int("10" * (W // 2), 2), int("01" * (W // 2), 2))  # 50 % dither, by line parity

# Where things are on the 480x320 scene (the render fills lines 0-207, the desk below it is drawn by the plates)
EYES = ((132, 96), (165, 95))  # centres of the left and right eye
TEXT = (292, 62, 13, 5)  # the monitor's text area: x, y, columns, lines of the tiny font
BUBBLE = (186, 3)  # top-left of speech bubbles, right of the pet's head
HEAD = (178, 40)  # where bubbles point and particles start
LED = (374, 146)  # the monitor's power light
MUG_POS = (440, 224)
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
        """Rows of one line of text, len(text) * w bits wide."""
        out = [0] * self.h
        for ch in text:
            g = self.rows(ch)
            out = [(a << self.w) | b for a, b in zip(out, g)]
        return out

    def sprite(self, text, invert=False):
        rows, w = self.line(text), len(text) * self.w
        return Sprite(w, [r ^ ((1 << w) - 1) for r in rows] if invert else rows)


class Canvas:
    """Layers of sprites over a plate. compose() returns the lines whose pixels changed since the last call."""

    def __init__(self, plate):
        self.plate, self.lines, self.layers, self.order = plate, list(plate), {}, []
        self.dirty, self.placed = set(range(H)), weakref.WeakKeyDictionary()  # sprite -> {x: rows}

    def set_plate(self, plate):
        if plate is not self.plate:
            self.plate = plate
            self.dirty.update(range(H))

    def put(self, name, sprite, x, y, z=0):
        """Shows sprite with its top-left corner at x, y (it may stick out of the screen)."""
        old = self.layers.get(name)
        if old and old[:4] == (z, x, y, sprite):
            return
        at = self.placed.setdefault(sprite, {})
        rows = at.get(x)
        if rows is None:  # the sprite's rows moved to x as screen-wide ints; most sprites come back to the same x
            shift = W - x - sprite.w

            def place(r):
                return (r << shift if shift >= 0 else r >> -shift) & FULL

            mask = sprite.mask or [(1 << sprite.w) - 1] * sprite.h
            rows = [(place(b), FULL ^ place(m)) for b, m in zip(sprite.bits, mask)]
            at[x] = rows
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
        for name in ("halo", "keys"):
            spec = m["layers"][name]
            w, h, rows = read_pbm(f"{root}/{spec['file']}")
            n, fh = spec["frames"], spec["h"]
            if (w, h) != (spec["w"], fh * n) or not (0 <= spec["x"] <= W - w and 0 <= spec["y"] <= H - fh):
                raise ValueError(f"{name} frames do not match the manifest or leave the screen")
            self.frames[name] = (spec["x"], spec["y"], [Sprite(w, rows[f * fh : (f + 1) * fh]) for f in range(n)])
        self.agents = [str(a) for a in m["agents"]]
        self.small, self.tiny = Glyphs(small), Glyphs(tiny)
        if self.tiny.w * TEXT[2] > 84 or self.tiny.h * TEXT[3] > 62:
            raise ValueError("the tiny font does not fit the monitor")


# --- the scene's words and pictures ------------------------------------------------------------------------------

SNIPPETS = [
    ["def ship(pr):", "  ok = test()", "  if ok:", "    merge(pr)", "  return ok"],
    ["for a in team:", "  a.wake()", "  a.work()", "log('done')"],
    ["fn main() {", " let x = 42;", " run(x)?;", "}"],
    ["$ make build", "cc -O2 app.c", "ld app.o", "ok: 12 kB"],
    ["SELECT name", "FROM agents", "WHERE busy;", "-- 3 rows"],
    ["const go = () =>", " fetch(url)", " .then(ok)", " .catch(e);"],
    ["while True:", "  t = poll()", "  draw(t)", "  sleep(.1)"],
    ["#include <io>", "int main(){", " blink(13);", "}"],
    ["git add -A", "git commit", "git push", "-> origin"],
    ["x = [i*i for", "  i in r(9)]", "print(sum(x))", "> 204"],
    ["if err != nil {", "  return err", "}", "ok()"],
    ["@test", "def it_works():", "  assert 1+1==2", "  # yes"],
    ["led.on()", "wait(500)", "led.off()", "repeat()"],
    ["print('hi')", "> hi", "help(me)", "> try harder"],
]
TYPOS = "qwertyuiopasdfghjklzxcvbnm"
LOG_LINES = ["GET /api 200", "POST /run 201", "tick 0.12s", "cache hit", "GET /agents 200", "worker up", "sync ok"]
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
MUG_ART = art(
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


class Scene:
    """The Agents page. draw(agents, now) repaints what changed and returns the flushed bands; wake is when the next
    change is due (monotonic seconds) or None; reset() makes the next draw paint everything."""

    def __init__(self, screen, art_, seed=None):
        self.s, self.art = screen, art_
        self.rng = random.Random(seed)
        self.canvas = Canvas(art_.plates["idle"])
        self.queue, self.slots, self.seq = [], {}, itertools.count()
        self.t = 0
        self.agents, self.status, self.mood, self.goal = None, {}, None, None
        self.eye = {"shape": "slit", "lid": 0.0, "dx": 0, "dy": 0, "art": None}
        self.events, self.tasks, self.cursor, self.reacting, self.act = [], [], 0, False, None
        self.halo_ms, self.halo_dir, self.spins, self.next_sweep, self.had_data = 110, 1, 0, 0, False
        self.shown, self.wake, self.np_cache = None, None, {}
        ink, paper = (_rgb565(*art_.colors[k]) for k in ("ink", "paper"))
        self.lut = [b"".join(ink if b >> (7 - i) & 1 else paper for i in range(8)) for b in range(256)]
        self.plates = self._layout_plates()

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
        lines, shown, lut, buf = self.canvas.lines, self.shown, self.lut, self.s.buf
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
            b0, b1 = (W - diff.bit_length()) // 8, (W - (diff & -diff).bit_length()) // 8 + 1
            o = y * W * 2
            buf[o + b0 * 16 : o + b1 * 16] = b"".join(map(lut.__getitem__, v.to_bytes(W // 8, "big")[b0:b1]))
            shown[y] = v
        y0, y1 = changed[0], changed[-1] + 1
        self.s.flush(y0, y1)
        return [(y0, y1)]

    # --- the feed --------------------------------------------------------------------------------------------------

    def _feed(self, agents):
        first = self.agents is None
        self.agents = agents
        feed = {a[0].lower(): a for a in agents}
        names = {n.lower() for n in self.art.agents}
        offline = not feed or all(a[1] == "unknown" for a in agents)  # no data yet, or the aggregator is stale
        old, self.status = self.status, {}
        for name in self.art.agents:
            a = feed.get(name.lower(), (name, "idle" if feed else "unknown", "", ""))
            self.status[name] = (MOOD.get(a[1], "blocked"), a[2], a[3])
        others = {MOOD.get(a[1], "blocked") for k, a in feed.items() if k not in names}
        states = {s for s, _, _ in self.status.values()} | others
        mood = next(m for m in ("working", "blocked", "idle") if m in states)
        self.tasks = [(a[0], a[2], a[3]) for a in agents if MOOD.get(a[1]) == "working" and (a[2] or a[3])]
        for name in self.art.agents:
            self._plate(name)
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
                    events.append((kind or ("unblocked" if was[0] == "blocked" else "finished"), name))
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
        self.canvas.drop("halo", "keys", "screen", "icon", "cursor", "led")
        self.look({"working": "oval", "blocked": "round", "idle": "slit"}[mood], dx=0, dy=0)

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
            self.canvas.put(f"eye{i}", sp, cx - w // 2 + e["dx"], cy - sp.h // 2 + e["dy"], 5)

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
        self.spin(0)
        self.look(lid=0.0, art_=None)

    def _expire(self, *names_and_ms):
        *names, ms = names_and_ms
        yield ms
        self.canvas.drop(*names)

    def _layout_plates(self):
        small, names = self.art.small, self.art.agents
        widths = [len(n) * small.w + 12 for n in names]
        gap = max(4, (W - sum(widths)) // (len(names) + 1))
        x, out = (W - sum(widths) - gap * (len(names) - 1)) // 2, {}
        for name, w in zip(names, widths):
            out[name] = (x, w)
            x += w + gap
        return out

    def _plate(self, name, look=None, dy=0, dx=0):
        """A nameplate on the desk: lit while its agent works, dim while idle, framed and blinking while blocked."""
        x, w = self.plates[name]
        look = look or {"working": "lit", "idle": "dim", "blocked": "alert"}[self.status.get(name, ("idle",))[0]]
        sp = self.np_cache.get((name, look))
        if sp is None:
            small = self.art.small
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
            else:
                rows = [(inside if r in (0, h - 1) else side) & dots[r % 2] | text[r] & dots[r % 2] for r in range(h)]
            sp = self.np_cache[name, look] = Sprite(w, rows + [inside & dots[0]], None)
        self.canvas.put(f"np:{name}", sp, x + dx, PLATES_Y + dy, 4)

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
        x, y, frames = self.art.frames["halo"]
        f = 0
        while True:
            if self.mood != "working":
                self.canvas.drop("halo")
                f = self.spins = 0
                yield 500
                continue
            if self.spins <= 0 and self.t >= self.next_sweep:
                self.spin(1)
            if self.spins <= 0:
                self.canvas.put("halo", frames[0], x, y, 1)  # at rest; the plate looks the same
                yield 300
                continue
            f = (f + self.halo_dir) % len(frames)
            if f == 0:
                self.spins -= 1
                if self.spins <= 0:  # a full spin is ~100 lines a frame, the scene's dearest move: rest a while
                    self.next_sweep = self.t + self.rng.randint(8000, 20000)
            self.canvas.put("halo", frames[f], x, y, 1)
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
            self.canvas.put("mug", MUG_ART, *MUG_POS, 4)
            if mood == "working" and puff == 0 and self.rng.random() < 0.05:
                puff = 6  # constant steam costs as much as the eyes and the monitor together: it comes in puffs
            if puff:
                puff -= 1
                for k in range(3):
                    x = MUG_POS[0] + 4 + k * 4 + (1 if (n + k) % 4 < 2 else -1)
                    self.canvas.put(f"steam{k}", FX["steam"], x, MUG_POS[1] - 8 - ((n + k * 3) % 9) * 2, 4)
            else:
                self.canvas.drop("steam0", "steam1", "steam2")
            if mood == "idle" and n % 2:
                self.canvas.put("led", LED_ART[n % 8 < 4], *LED, 2)
            else:
                self.canvas.drop("led")
            for name, (state, _, _) in self.status.items():
                if state == "blocked":
                    self._plate(name, "alert" if n % 4 < 2 else "dim")
            yield 400

    def director(self):
        last = []
        while True:
            acts = [a for a in ACTS[self.mood] if a[1] not in last] or ACTS[self.mood]
            weights = [a[0] for a in acts]
            name = self.rng.choices([a[1] for a in acts], weights)[0]
            last = (last + [name])[-3:]
            self.act = name
            yield from getattr(self, name)()
            yield self.rng.randint(300, 2200)

    def react(self):
        self._tidy()
        while self.events:
            kind, who = self.events.pop(0)
            self.act = f"react_{kind}"
            yield from getattr(self, f"react_{kind}")(who)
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

    def burst(self, name, x, y, n=8, sprite=None, steps=8, spread=4, fall=False, ms=90):
        """Particles flying out of x, y (or confetti falling when fall is set)."""
        rng = self.rng
        parts = [(rng.uniform(-spread, spread), rng.uniform(-spread, 1 if fall else spread)) for _ in range(n)]
        for k in range(steps):
            for i, (vx, vy) in enumerate(parts):
                sp = sprite or (FX["bit"] if i % 2 else FX["bar"])
                py = y + vy * k + (k * k * 0.6 if fall else 0)
                self.canvas.put(f"{name}{i}", sp, int(x + vx * k), int(py), 7)
            yield ms
        self.canvas.drop_prefix(name)

    # --- acts while working ------------------------------------------------------------------------------------------

    def act_type_code(self):
        self.look("oval", dx=7, dy=-1)
        yield from self.typing(self.rng.choice(SNIPPETS))
        yield self.rng.randint(600, 1600)

    def act_fast_typing(self):
        self.look("soft", dx=8, dy=0)
        self.spin(99, 90)
        yield from self.typing(self.rng.choice(SNIPPETS), speed=(70, 140), typos=False)
        self.spin(0)
        self.look("oval")

    def act_read_task(self):
        if not self.tasks:
            return
        who, issue, title = self.tasks[self.cursor % len(self.tasks)]
        self.cursor += 1
        lines = [who.upper()[:13], issue[:13]] + _wrap(title, 13)[:3]
        self.screen(lines)
        for dy in (-2, 0, 2, 4, 6):  # reads line by line
            for dx in (3, 6, 9):
                self.look(dx=dx, dy=dy)
                yield 260
        yield 600

    def act_run_tests(self):
        rng = self.rng
        lines = ["$ make test", ""]
        self.screen(lines, cursor=True)
        yield 500
        for k in range(rng.randint(8, 13)):
            lines[1] += "."
            self.screen(lines)
            self.look(dx=6 + k % 3, dy=1)
            yield rng.randint(90, 260)
        if rng.random() < 0.15:
            self.screen(lines + ["1 FAILED"], invert=True)
            self.look("wide", dx=4, dy=-2)
            self.fx("q", self.rise("q", FX["q"], HEAD[0], HEAD[1] - 6, steps=6, wobble=0, ms=150))
            yield 1400
            self.look("oval", dx=7)
            yield from self.typing(["fix(test)", "  x = x + 1"], speed=(110, 220))
            lines = ["$ make test", "............", "all passed"]
        else:
            lines.append(f"{rng.randint(12, 96)} passed")
        self.screen(lines)
        self.look("oval", art_="happy")
        yield 1100
        self.look(art_=None)

    def act_build(self):
        lines = ["$ build", "[           ]"]
        for k in range(12):
            lines[1] = "[" + "#" * k + " " * (11 - k) + "]"
            self.screen(lines)
            self.look(dx=6, dy=0 if k % 6 else 2)
            yield self.rng.randint(120, 400)
        self.screen(lines + ["ok 3.2 MB"])
        self.fx("sp", self.burst("sp", 330, 60, n=5, sprite=FX["spark"], steps=5, spread=6))
        yield 900

    def act_git(self):
        steps = [
            ["$ git commit"],
            ["$ git commit", "[main 3f2a]"],
            ["$ git commit", "[main 3f2a]", "$ git push"],
            ["$ git commit", "[main 3f2a]", "$ git push", "-> origin ok"],
        ]
        for lines in steps:
            self.screen(lines, cursor=True)
            x, y, keys = self.art.frames["keys"]
            self.canvas.put("keys", keys[self.rng.randrange(1, len(keys))], x, y, 2)
            yield 500
            self.canvas.drop("keys")
            yield self.rng.randint(300, 700)
        self.look(art_="happy")
        yield 900
        self.look(art_=None)

    def act_review_diff(self):
        rng = self.rng
        pool = ["- old = 1", "+ new = 2", "  keep()", "- hack()", "+ fix()", "  return", "+ test()"]
        lines = ["@@ -12 +12 @@"]
        for _ in range(rng.randint(6, 10)):
            lines.append(rng.choice(pool))
            self.screen(lines)
            self.look(dx=rng.choice((3, 6, 9)), dy=rng.choice((-1, 2, 5)))
            yield rng.randint(300, 600)
        self.look(art_="happy" if rng.random() < 0.6 else None)
        yield 700
        self.look(art_=None)

    def act_grep(self):
        lines = ["$ grep TODO"]
        for k in range(self.rng.randint(3, 7)):
            lines.append(f"app.py:{self.rng.randint(10, 400)}")
            self.screen(lines)
            yield 220
        self.look(dx=6, dy=-3, lid=0.3)
        yield 1200
        self.look(lid=0.0)

    def act_tail_logs(self):
        lines = []
        for _ in range(self.rng.randint(12, 20)):
            lines.append(self.rng.choice(LOG_LINES))
            self.screen(lines)
            self.look(dx=7, dy=self.rng.choice((2, 3, 4)))
            yield self.rng.randint(110, 260)

    def act_deploy(self):
        spin = "|/-\\"
        for k in range(16):
            self.screen(["$ deploy", f"pushing {spin[k % 4]}"])
            yield 140
        self.screen(["$ deploy", "", "", "", "    live"])
        self.canvas.put("icon", BIG["check"], *ICON_AT["check"], 6)
        self.look(art_="star")
        self.fx("sp", self.burst("sp", 330, 100, n=6, sprite=FX["star"], steps=6, spread=7))
        yield 1400
        self.canvas.drop("icon")
        self.look(art_=None)

    def act_chart(self):
        rng = self.rng
        heights = [rng.randint(2, 9) for _ in range(6)]
        for k in range(1, 10):
            bars = [min(h, k) for h in heights]
            rows = ["".join("#" if b >= 10 - r else " " for b in bars for _ in (0, 1)) for r in range(1, 10)]
            rows = [r for r in rows if r.strip()] or [""]
            self.screen(["profile:"] + rows[-4:])
            yield 180
        self.look(dx=8, dy=1, lid=0.25)
        yield 1300
        self.look(lid=0.0)

    def act_debug(self):
        self.screen(["Traceback:", " line 42", "TypeError"], invert=True)
        self.look("wide", dx=5, dy=-1)
        self.fx("bang", self.rise("bang", FX["bang"], HEAD[0], HEAD[1] - 4, steps=5, dy=-2, wobble=0, ms=140))
        yield 1200
        self.say("hmm...", 1600, think=True)
        self.look("oval", dx=-6, dy=-6)
        yield 1500
        self.fx("bulb", self.rise("bulb", FX["bulb"], HEAD[0] + 2, HEAD[1] - 10, steps=6, dy=-1, wobble=0, ms=180))
        self.look("wide", dx=0, dy=-4)
        yield 700
        self.look("oval", dx=7)
        yield from self.typing(["int(x) + 1", "# fixed"], speed=(90, 180))

    def act_think(self):
        self.look(dx=-7, dy=-6)
        self.say("...", 2200, think=True)
        yield 900
        self.look(dx=-4, dy=-7)
        yield 1100
        self.fx("bulb", self.rise("bulb", FX["bulb"], HEAD[0], HEAD[1] - 10, steps=6, dy=-1, wobble=0, ms=160))
        self.look("wide", dx=2, dy=-3)
        yield 600
        self.look("oval", dx=7)
        yield from self.typing(self.rng.choice(SNIPPETS)[:2], speed=(70, 130), typos=False)

    def act_glance(self):
        self.look(dx=0, dy=0)
        yield 1300
        if self.rng.random() < 0.4:  # a wink at whoever is watching
            self.canvas.put("eye0", _eye(13, 32, 1.0, False), EYES[0][0] - 6, EYES[0][1] - 16, 5)
            yield 300
            self.look()
        yield 700

    def act_team_check(self):
        working = [n for n, s in self.status.items() if s[0] == "working"] or list(self.plates)[:3]
        for name in working:
            x, w = self.plates[name]
            yield from self.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 700)
            self._plate(name, dy=-2)
            yield 200
            self._plate(name)
        yield from self.gaze(7, 0, 300)

    def act_stretch(self):
        self.look(art_="squint")
        self.spin(2, 70)
        yield 900
        self.look(art_=None, shape="wide")
        yield 300
        self.look("oval")
        yield 500

    def act_coffee(self):
        yield from self.gaze(9, 7, 900)
        self.say("coffee time", 1800)
        for k in range(4):
            self.fx(f"st{k}", self.rise(f"st{k}", FX["steam"], MUG_POS[0] + 4 + k * 3, MUG_POS[1] - 10, steps=8))
            yield 250
        self.look(art_="happy")
        yield 1000
        self.look(art_=None, dx=7, dy=-1)

    def act_hum(self):
        for k in range(4):
            self.fx(f"n{k}", self.rise(f"n{k}", FX["note"], HEAD[0] - 10 + k * 6, HEAD[1] - 4, steps=9, ms=140))
            yield 500
        yield from self.typing(self.rng.choice(SNIPPETS)[:2])

    def act_spin_up(self):
        self.spin(3, 100, -1)
        self.look("soft", dx=6, dy=2)
        yield 3000
        self.look("oval")

    def act_pair_review(self):
        others = [n for n, s in self.status.items() if s[0] == "working"]
        name = self.rng.choice(others) if others else None
        if name:
            x, w = self.plates[name]
            yield from self.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 900)
            self._plate(name, dy=-2)
        self.say(f"looks good, {name}" if name else "solo run today", 1800)
        self.look(art_="happy")
        yield 1400
        if name:
            self._plate(name)
        self.look(art_=None, dx=7, dy=-1)

    def act_benchmark(self):
        rng, ms = self.rng, self.rng.uniform(9, 14)
        lines = ["$ bench"]
        for k in range(1, 5):
            lines.append(f"v{k} {ms:5.1f} ms")
            self.screen(lines)
            ms *= rng.uniform(0.6, 0.85)
            yield 600
        self.look(art_="star")
        self.say("faster!", 1200)
        yield 1200
        self.look(art_=None)

    def act_refactor(self):
        lines = ["a = load()", "b = parse(a)", "c = check(b)", "save(c)", "# tidy"]
        self.screen(lines)
        yield 800
        for _ in range(4):
            i = self.rng.randrange(len(lines) - 1)
            lines[i], lines[i + 1] = lines[i + 1], lines[i]
            self.screen(lines)
            self.look(dx=self.rng.choice((4, 8)), dy=self.rng.choice((-2, 2, 5)))
            yield 500
        self.screen(["x = parse(", "  load())", "save(check(x))"])
        self.look(art_="happy")
        yield 1100
        self.look(art_=None)

    def act_read_docs(self):
        doc = ["README.md", "", "Install:", " make", "Usage:", " run --fast", "Notes:", " be kind", " to the Pi"]
        for k in range(len(doc) - 4):
            self.screen(doc[k : k + 5])
            for dx in (3, 7):
                self.look(dx=dx, dy=self.rng.choice((-2, 1, 4)), lid=0.25)
                yield 350
        self.look(lid=0.0)

    def act_daydream(self):
        self.look(dx=-8, dy=-7)
        self.say(self.rng.choice(["*a beach*", "*0 bugs*", "*more cores*", "*a nap*"]), 2000, think=True)
        yield 2100
        for v in (1.0, 0.0):  # snaps out of it
            self.look(lid=v)
            yield 120
        self.look(dx=7, dy=-1)

    def act_sneeze(self):
        self.look(art_="squint")
        yield 500
        self.say("achoo!", 1000)
        self.spin(1, 40)
        self.fx("sn", self.burst("sn", HEAD[0] - 20, HEAD[1] + 40, n=8, sprite=FX["dot"], steps=5, spread=6))
        yield 700
        self.look(art_=None, shape="wide")
        yield 400
        self.look("oval")

    def act_backup(self):
        for pct in range(0, 101, 10):
            self.screen(["$ backup", f"{pct:3d}%", "[" + "=" * (pct // 10) + " " * (10 - pct // 10) + "]"])
            yield 220
        self.screen(["$ backup", "100% safe"])
        yield 600

    # --- acts while blocked ------------------------------------------------------------------------------------------

    def blocked_names(self):
        return [n for n, s in self.status.items() if s[0] == "blocked"] or ["?"]

    def act_alarm(self):
        for k in range(6):
            self.screen(["", "", "", "", "  BLOCKED"], invert=k % 2 == 0)
            self.canvas.put("icon", on_ink(BIG["bang"]) if k % 2 == 0 else BIG["bang"], *ICON_AT["bang"], 6)
            yield 300
        self.canvas.drop("icon")
        self.fx("drop", self.rise("drop", FX["drop"], 88, 60, steps=8, dy=3, wobble=0, ms=150))
        yield 800

    def act_fret(self):
        for dx in (-8, 8, -8, 8, 0):
            self.look("round", dx=dx, dy=-1)
            yield 220
        self.say("?!", 1200, think=True)
        yield 1200

    def act_who_is_stuck(self):
        names = self.blocked_names()
        self.screen(["waiting on:"] + [n.upper() for n in names][:4])
        for name in names[:3]:
            if name in self.plates:
                x, w = self.plates[name]
                yield from self.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 900)
        yield from self.gaze(0, 0, 600)

    def act_sigh(self):
        self.look(lid=0.5)
        yield 700
        self.say("...", 1500, think=True)
        self.look(lid=1.0)
        yield 900
        self.look(lid=0.0)
        self.fx("drop", self.rise("drop", FX["drop"], 92, 64, steps=7, dy=3, wobble=0, ms=150))
        yield 900

    def act_tremble(self):
        for k in range(10):
            self.look("round", dx=1 if k % 2 else -1, dy=0)
            yield 80
        self.look(dx=0)
        yield 500

    def act_call_help(self):
        self.say("need a hand here", 2200)
        self.look("round", dx=0, dy=0)
        yield 2400

    def act_retry(self):
        spin = "|/-\\"
        for n in (1, 2, 3):
            for k in range(6):
                self.screen([f"retry {n}/3 {spin[k % 4]}"])
                yield 150
        self.screen(["retry 3/3", "still stuck"])
        self.look("round", lid=0.4)
        yield 1200
        self.look(lid=0.0)

    def act_ping(self):
        name = self.blocked_names()[0].lower()[:7]
        lines = [f"$ ping {name}"]
        for _ in range(3):
            lines.append(" ...no reply")
            self.screen(lines)
            yield 700
        self.fx("q", self.rise("q", FX["q"], HEAD[0], HEAD[1] - 6, steps=6, wobble=0, ms=160))
        yield 900

    def act_doodle(self):
        face = ["", "  o     o", "", "   .---.", "  /     \\"]
        for k in range(1, len(face) + 1):
            self.screen(face[:k])
            self.look(dx=7, dy=k - 2)
            yield 450
        yield 1000

    # --- acts while idle ---------------------------------------------------------------------------------------------

    def act_doze(self):
        self.look("slit", lid=0.0, dx=0, dy=2)
        yield 1500
        self.look(lid=1.0)
        for k in range(3):
            big = k % 2
            self.fx(f"z{k}", self.rise(f"z{k}", FX["Z" if big else "z"], HEAD[0] + k * 4, HEAD[1], 12, -3, 2, 200))
            yield 1100
        yield 1500

    def act_deep_sleep(self):
        self.look("slit", lid=1.0, dx=0, dy=3)
        for k in range(5):
            self.fx(f"z{k}", self.rise(f"z{k}", FX["z"], HEAD[0], HEAD[1], 14, -3, 3, 220, grow=[FX["z"], FX["Z"]]))
            yield 1300

    def act_snore_bubble(self):
        self.look("slit", lid=1.0)
        for r in (2, 3, 4, 5, 6, 7, 6, 7, 8):
            d = 2 * r + 1
            inner = [0] + [i << 1 for i in ellipse(d - 2, d - 2)] + [0]
            ring = [o & ~i for o, i in zip(ellipse(d, d), inner)]
            self.canvas.put("snot", Sprite(d, ring, ring), 104 - r, 128 - r, 7)
            yield 260
        self.canvas.drop("snot")
        self.fx("pop", self.burst("pop", 104, 128, n=5, sprite=FX["dot"], steps=4, spread=4))
        self.look(lid=0.0, shape="round")
        yield 500
        self.look("slit", lid=1.0)
        yield 800

    def act_dream(self):
        self.look("slit", lid=1.0)
        self.say(self.rng.choice(["*sheep*", "*stars*", "*green CI*", "*no bugs*", "*more RAM*"]), 2600, think=True)
        yield 2700

    def act_yawn(self):
        self.look("round", lid=0.0)
        yield 300
        self.look(art_="squint")
        self.say("*yawn*", 1400)
        yield 1400
        self.look(art_=None, shape="slit", lid=0.5)
        yield 900
        self.look(lid=1.0)
        yield 600

    def act_look_around(self):
        self.look("slit", lid=0.3)
        for dx, dy in ((-8, 0), (-8, -3), (8, -2), (8, 2), (0, 0)):
            yield from self.gaze(dx, dy, self.rng.randint(500, 1000))
        self.look(lid=1.0)

    def act_firefly(self):
        rng = self.rng
        x, y = 20.0, rng.randint(40, 120)
        self.look("slit", lid=0.4)
        for k in range(30):
            x += 6
            y += rng.uniform(-3, 3)
            self.canvas.put("fly", FX["spark"] if k % 3 else FX["dot"], int(x), int(y), 7)
            self.look(dx=max(-9, min(9, int((x - 150) / 15))), dy=max(-6, min(6, int((y - 96) / 10))))
            yield 160
        self.canvas.drop("fly")
        self.look(lid=1.0, dx=0, dy=0)

    def act_twitch(self):
        self.look("slit", lid=1.0)
        yield 800
        for dx in (2, -2, 0):
            self.look(lid=0.6, dx=dx)
            yield 90
        self.look(lid=1.0)
        yield 1200

    def act_stars(self):
        rng = self.rng
        for k in range(6):
            x, y = rng.randint(200, 270), rng.randint(4, 40)
            self.fx(f"tw{k}", self.burst(f"tw{k}", x, y, n=1, sprite=FX["star"], steps=3, spread=0, ms=300))
            yield 500

    def act_night_watch(self):
        self.look("slit", lid=1.0, dx=0, dy=0)
        yield 600
        x, y = EYES[0]
        for dx in (0, -6, -6, 6, 6, 0):  # one eye opens and checks the room
            self.canvas.put("eye0", _eye(13, 22, 0.0, False), x - 6 + dx, y - 11, 5)
            yield 450
        self.look()
        yield 900

    def act_mumble(self):
        self.look("slit", lid=1.0)
        self.say(self.rng.choice(["mm... merge...", "five more min", "zz... rebase", "no... tabs..."]), 2000)
        yield 2200

    def act_hiccup(self):
        self.look("slit", lid=1.0)
        for _ in range(2):
            yield 900
            self.look(lid=0.0, shape="round", dy=-4)
            self.say("hic!", 500)
            yield 250
            self.look("slit", lid=1.0, dy=0)
        yield 600

    def act_roll_over(self):
        self.look("slit", lid=1.0)
        for dx in (-2, -4, -6, -8, -8, -6, -3, 0):
            self.look(dx=dx, dy=abs(dx) // 3)
            yield 300

    # --- reactions ---------------------------------------------------------------------------------------------------

    def react_started(self, name):
        if self.mood != "working":
            self._set_mood("working")
        _, issue, title = self.status.get(name, ("", "", ""))
        x, w = self.plates.get(name, (240, 0))
        self.look("wide", dy=6, dx=max(-9, min(9, (x + w // 2 - 150) // 25)))
        self.spin(1, 90)
        for dy in (-3, -5, -3, 0):
            self._plate(name, dy=dy)
            yield 70
        self.fx(f"s{name}", self.burst(f"s{name}", x + w // 2, PLATES_Y, n=6, sprite=FX["spark"], steps=6, spread=5))
        self.say(f"{name} on {issue}" if issue else f"{name} is on it", 2400)
        self.screen([name.upper()[:13], issue[:13]] + _wrap(title, 13)[:3])
        yield 1600
        self.look("oval", dx=7, dy=-1)
        yield 700

    def react_finished(self, name):
        x, w = self.plates.get(name, (240, 0))
        self.look(art_="happy")
        self.spin(2, 90)
        self.canvas.put("icon", BIG["check"], *ICON_AT["check"], 6)
        self.screen([name.upper()[:13], "", "", "", "    done"])
        self.say(f"nice work, {name}!", 2400)
        self.fx("conf", self.burst("conf", 150, 10, n=14, steps=12, spread=6, fall=True, ms=110))
        self.fx(f"s{name}", self.burst(f"s{name}", x + w // 2, PLATES_Y, n=6, sprite=FX["star"], steps=6, spread=5))
        for look in ("lit", "dim", "lit", None):
            self._plate(name, look)
            yield 250
        yield 1300
        self.canvas.drop("icon")
        self.look(art_=None)

    def react_blocked(self, name):
        if self.mood == "idle":
            self._set_mood("blocked")
        x, w = self.plates.get(name, (240, 0))
        self.look("round", dx=max(-9, min(9, (x + w // 2 - 150) // 25)), dy=6)
        for dx in (-3, 3, -3, 3, 0):
            self._plate(name, dx=dx)
            yield 60
        self.say(f"{name} is stuck", 2200)
        self.canvas.put("icon", on_ink(BIG["bang"]), *ICON_AT["bang"], 6)
        self.screen([name.upper()[:13], "", "", "", "  BLOCKED"], invert=True)
        self.fx("drop", self.rise("drop", FX["drop"], 90, 62, steps=8, dy=3, wobble=0, ms=150))
        yield 1800
        self.canvas.drop("icon")

    def react_unblocked(self, name):
        self.look(lid=1.0)
        yield 400
        self.look(lid=0.0, art_="happy")
        self.say("phew", 1500)
        x, w = self.plates.get(name, (240, 0))
        self.fx(f"s{name}", self.burst(f"s{name}", x + w // 2, PLATES_Y, n=4, sprite=FX["spark"], steps=5))
        yield 1400
        self.look(art_=None)

    def react_wake(self, _):
        if self.mood == "blocked":  # awake already, with the monitor on: just back to work
            self._set_mood("working")
            self.spin(1, 120)
            self.look(lid=1.0)
            yield 150
            self.look("oval", lid=0.0, dx=7, dy=-1)
            yield 500
            return
        self._set_mood("working")
        self.look("slit", lid=1.0)
        yield 400
        self.look(lid=0.5)
        yield 300
        self.look("round", lid=0.0)
        self.fx("bang", self.rise("bang", FX["bang"], HEAD[0], HEAD[1] - 4, steps=4, dy=-2, wobble=0, ms=120))
        x, y, cols, _ = TEXT
        for k in range(1, 6):  # the monitor powers on: a line that opens up
            h = k * 12
            self.canvas.put(
                "screen", Sprite(cols * 6, [FULL >> (W - cols * 6)] * 2 + [0] * (h - 2)), x - 2, y + 30 - h // 2, 3
            )
            yield 60
        self.screen([], cursor=True)
        self.spin(2, 120)
        self.look("oval", dx=7, dy=-1)
        yield 500

    def react_sleep(self, _):
        x, y, cols, _ = TEXT
        for h in (40, 20, 6, 2):  # the monitor switches off
            self.canvas.put("screen", Sprite(cols * 6, [FULL >> (W - cols * 6)] * h), x - 2, y + 30 - h // 2, 3)
            yield 80
        self._set_mood("idle")
        self.look("round")
        yield 300
        self.look(art_="squint")
        self.say("*yawn*", 1300)
        yield 1300
        self.look(art_=None, shape="slit", lid=0.6)
        yield 900
        self.look(lid=1.0)

    def react_alarm(self, _):
        self._set_mood("blocked")
        yield from self.act_alarm()

    def react_online(self, mood):
        self._set_mood(mood)
        self.look(lid=1.0)
        yield 200
        self.look(lid=0.0)
        self.say("back online", 1800)
        yield 1800

    def react_offline(self, _):
        self.look(art_="x")
        rng = self.rng
        for k in range(8):  # static
            noise = [rng.getrandbits(78) & rng.getrandbits(78) for _ in range(60)]
            self.canvas.put("screen", Sprite(78, noise), TEXT[0] - 2, TEXT[1], 3)
            yield 120
        self.screen(["", " NO SIGNAL"])
        self.say("lost the feed", 2200)
        yield 2200
        self.look(art_=None)
        self._set_mood("blocked")


# acts per mood: (weight, method)
ACTS = {
    "working": [
        (6, "act_type_code"), (2, "act_fast_typing"), (3, "act_read_task"), (3, "act_run_tests"), (2, "act_build"),
        (2, "act_git"), (2, "act_review_diff"), (1, "act_grep"), (2, "act_tail_logs"), (1, "act_deploy"),
        (1, "act_chart"), (1, "act_debug"), (2, "act_think"), (2, "act_glance"), (2, "act_team_check"),
        (1, "act_stretch"), (1, "act_coffee"), (1, "act_hum"), (1, "act_spin_up"), (2, "act_pair_review"),
        (1, "act_benchmark"), (1, "act_refactor"), (2, "act_read_docs"), (1, "act_daydream"), (1, "act_sneeze"),
        (1, "act_backup"),
    ],
    "blocked": [
        (3, "act_alarm"), (2, "act_fret"), (3, "act_who_is_stuck"), (2, "act_sigh"), (1, "act_tremble"),
        (1, "act_call_help"), (1, "act_glance"), (2, "act_retry"), (2, "act_ping"), (1, "act_doodle"),
    ],
    "idle": [
        (4, "act_doze"), (2, "act_deep_sleep"), (2, "act_snore_bubble"), (2, "act_dream"), (2, "act_yawn"),
        (2, "act_look_around"), (1, "act_firefly"), (2, "act_twitch"), (1, "act_stars"), (1, "act_night_watch"),
        (2, "act_mumble"), (1, "act_hiccup"), (2, "act_roll_over"),
    ],
}  # fmt: skip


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


def _rgb565(r, g, b):
    return ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")


ANIMATIONS = sorted({name for acts in ACTS.values() for _, name in acts}) + [
    f"react_{k}" for k in ("started", "finished", "blocked", "unblocked", "wake", "sleep", "alarm", "offline", "online")
]
