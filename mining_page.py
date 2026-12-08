"""The Mining page: a wallet's rigs on a luckypool.io pool, in the Mining design's ticker look (its one sprite, the
coin, is in assets/mining).

The aggregator reads the pool (README: Mining page) and serves one object; parse() cleans it and lists the screens:
an overview with the coin, the price and the book, the hashrate as candles, the rigs 12 to a screen, the earnings and
the pool. A swipe up or down moves a screen; on a Workers screen a tap on a rig opens its details over the right half,
and a tap or a swipe closes them. The screens are drawn by the design's own code (the functions below, ported from its
drawing script) through the Lab page's Canvas. A tape of the price, the last block, the pool and the network runs
under the header, one character every 1/TAPE_HZ s, repainting only its own lines; the rest is drawn again when the
data or its ages (every 10 s) change, and only the lines that changed are sent. Standard library only; it runs on the
Pi.
"""

import collections
import itertools
import math
import os
import re
import time

from lab_page import GOLD, INK, PAPER, Canvas, Glyphs, W, clip, load_sprites

ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "mining")
AGES = 10  # seconds between repaints of the ages
TAPE_HZ = 5  # tape moves a second (README: measured cost)

LATE, OFFLINE = 20 * 60, 30 * 60  # s without a share: the pool's own rule
ROWS = 12  # rigs per Workers screen
STEPS = (1, 2, 2.5, 5)
HS_UNITS = ("H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s")
SI = ("", "k", "M", "G", "T", "P", "E")
TAPE_Y = 28  # the tape's text row; its rules are at 25 and 45
SMALL = {"period": 3 * 3600, "count": 24, "pitch": 10, "body": 7}  # the Overview's candles
FULL = {"period": 2 * 3600, "count": 36, "pitch": 12, "body": 9}  # Hashrate and Pool
PLOT_X = 40  # left edge of the full-width charts; they end at 472


# --- the screens, from the design's drawing script -------------------------------------------------------------------


# -- number formats ----------------------------------------------------------
def three(v):
    """Three significant figures of a value below 1000."""
    return f"{v:.2f}" if v < 9.995 else f"{v:.1f}" if v < 99.95 else f"{v:.0f}"


def scaled(v, last=6):
    k = 0
    while v >= 999.5 and k < last:
        v, k = v / 1000, k + 1
    return v, k


def hs_parts(h):
    if not h or h <= 0:
        return "0", "H/s"
    v, k = scaled(h)
    return (f"{v:.0f}" if k == 0 else three(v)), HS_UNITS[k]


def hs(h):
    return " ".join(hs_parts(h))


def si(v):
    v, k = scaled(v)
    return f"{three(v)} {SI[k]}".strip()


def prl(v):
    return f"{v:.4f}" if v < 100 else f"{v:.2f}" if v < 10000 else f"{v:.0f}"


def usd(v):
    return "<$0.01" if 0 < v < 0.005 else f"${v:.2f}"


def age(s):
    s = max(0, int(s))
    if s < 60:
        return "<1 min"
    if s < 3600:
        return f"{s // 60} min"
    if s < 36000:
        return f"{s // 360 / 10:.1f} h"
    if s < 172800:
        return f"{s // 3600} h"
    return f"{s // 8640 / 10:.1f} d"


def pct(f):
    p = 100 * f
    return f"{p:.0f}%" if p >= 9.95 or p == 0 else f"{p:.1f}%" if p >= 0.995 else f"{p:.2g}%"


def move(f, decimals=0):
    """A change as an arrow and a percentage: `↓ 23%`."""
    return f"{'↓' if f < 0 else '↑'} {abs(100 * f):.{decimals}f}%"


def stamp(t):
    return time.strftime("%m-%d %H:%M", time.localtime(t))


def nice_step(span, divisions):
    """The smallest step of 1, 2, 2.5 or 5 times a power of ten that covers `span` in `divisions` steps."""
    k = math.floor(math.log10(span / divisions)) - 1 if span > 0 else 0
    while True:
        for m in STEPS:
            if m * 10**k * divisions >= span * (1 - 1e-9):
                return m * 10**k
        k += 1


# -- what the page derives from the data ------------------------------------
def status(w, now):
    idle = now - w["last_share"]
    return "online" if idle <= LATE else "late" if idle <= OFFLINE else "offline"


def natural(name):
    return [(0, int(p), "") if p.isdecimal() else (1, 0, p.lower()) for p in re.split(r"(\d+)", name)]


def rigs(m, now):
    """The listed rigs, those to look at first, each with its status."""
    rank = {"late": 0, "offline": 1, "online": 2}
    out = [dict(w, status=status(w, now), idle=now - w["last_share"]) for w in m["workers"]]
    return sorted(out, key=lambda w: (rank[w["status"]], natural(w["name"])))


def known_rigs(m, now):
    """How many rigs there are: the listed ones, or with none listed the most the history saw at once in 24 h."""
    if m["workers"]:
        return len(m["workers"])
    return max((int(p[2]) for p in m["history"] if now - p[0] <= 86400), default=0)


def own_avg(w):
    avg = w["avg"]
    return avg.get("24h") or avg.get("6h") or avg.get("1h") or 0


def devices(w):
    """`2×RTX 4090`: the GPU names without their maker, equal ones counted."""
    names = [re.sub(r"^(NVIDIA GeForce|NVIDIA|AMD Radeon|AMD|Intel\(R\)|Intel)\s+", "", d) for d in w["devices"]]
    if not names:
        return "no devices"
    kinds = list(dict.fromkeys(names))
    head = (f"{names.count(kinds[0])}×" if names.count(kinds[0]) > 1 else "") + kinds[0]
    return head if len(kinds) == 1 else f"{head} +{len(names) - names.count(kinds[0])}"


def earned(m, period):
    return next((e for e in m["earned"] if e["period"] == period), None)


def next_payout(m):
    b, e = m["balance"], earned(m, "24h")
    left = b["threshold"] - b["pending"]
    if left <= 0:
        return "payout is due"
    if not e or e["amount"] <= 0:
        return "no earnings in 24 h"
    days = left / e["amount"]
    when = f"≈ {days * 24:.0f} h" if days < 1 else f"≈ {days:.1f} d" if days < 99.5 else "> 99 d"
    return f"next {when} at the 24 h rate"


def facts(m, now):
    listed = rigs(m, now)
    online = sum(1 for w in listed if w["status"] == "online")
    bal = m["balance"]
    return {
        "listed": listed,
        "online": online,
        "known": known_rigs(m, now),
        "idle": now - m["last_share"],
        "stopped": m["hashrate"] <= 0 or online == 0,
        "due": bal["pending"] / bal["threshold"] if bal["threshold"] else 0,
        "day": earned(m, "24h"),
    }


def slots(points, now, period, count):
    """The points of the last `count` periods by slot; slots are whole multiples of `period` since the epoch and the
    last one, k = count - 1, holds `now`."""
    first = int(now) // period - (count - 1)
    out = {}
    for t, v in points:
        k = t // period - first
        if 0 <= k < count:
            out.setdefault(k, []).append(v)
    return out


def price_window(m, now):
    """The prices of the last 72 h and the current price's change against the oldest of them (None without one
    above 0): the same figures on the tape, the Overview and Pool."""
    prices = [p for p in m["prices"] if 0 <= now - p[0] <= 72 * 3600]  # a point from the future has no candle
    change = m["price"] / prices[0][1] - 1 if prices and prices[0][1] > 0 else None
    return prices, change


# -- shared drawing ----------------------------------------------------------
def figure(c, x, y, value, unit, colour=INK, font="H"):
    """A big value with its unit in L, 4 px after it, on the same baseline."""
    h, w = c.fonts[font].h, c.fonts[font].w
    c.text(x, y, value, font, colour)
    if unit:
        c.text(x + len(value) * w + 4, y + h - 12 - h // 8, unit, "L", colour)


def dashes(c, x0, x1, y, colour, on=2, off=3):
    for x in range(x0, x1, on + off):
        c.rect(x, y, min(on, x1 - x), 1, colour)


def dots(c, y):
    """A grid line: a dot every 4 px from PLOT_X to 471, in two strided writes."""
    n, o = len(range(PLOT_X, 472, 4)), (y * W + PLOT_X) * 2
    c.buf[o : o + 8 * n : 8], c.buf[o + 1 : o + 8 * n : 8] = c.rgb[INK][:1] * n, c.rgb[INK][1:] * n


def header(c, m, tag, index=None, total=None):
    c.rect(8, 3, 8 * len(tag) + 8, 18, GOLD)
    c.text(12, 4, tag, "T", PAPER, bg=GOLD)
    if m:
        c.text(8 * len(tag) + 26, 4, clip(f"{m['coin']} · {m['pool']['name']}", 30), "T", INK)
    if index:
        c.text(472, 4, ("↑" if index > 1 else "") + f"{index}/{total}" + ("↓" if index < total else ""), "T", GOLD, "r")


def tape_cells(m, now):
    """The tape's endless text as (character, colour): gold names, ink values."""
    net, pool_ = m["network"], m["pool"]
    change = price_window(m, now)[1]
    parts = [(f"{m['coin']} ", GOLD), (f"${m['price']:.4f} ", INK)]
    if change is not None:
        parts.append((move(change, 1).replace(" ", ""), GOLD if change < 0 else INK))
    if m["rewards"]:
        last = m["rewards"][0]
        parts += [("  ·  ", INK), ("BLOCK ", GOLD)]
        parts.append((f"{last['height']} +{prl(last['amount'])} {age(now - last['time'])} ago", INK))
    parts += [
        ("  ·  ", INK), ("POOL ", GOLD), (f"{hs(pool_['hashrate'])} effort {100 * pool_['effort']:.0f}%", INK),
        ("  ·  ", INK), ("NET ", GOLD), (f"{hs(net['hashrate'])} diff {si(net['difficulty'])}", INK),
        ("  ·  ", INK), ("REWARD ", GOLD), (f"{net['reward']:.2f} {m['coin']}", INK),
        ("  ·  ", INK),
    ]  # fmt: skip
    return [(ch, colour) for text, colour in parts for ch in text]


def band(c, cells, tick):
    """The tape's 60 character cells from offset tick, wrapping round; a run of one colour in one write."""
    shown, x = [cells[(k + tick) % len(cells)] for k in range(W // 8)], 0
    for colour, run in itertools.groupby(shown, key=lambda cell: cell[1]):
        text = "".join(ch for ch, _ in run)
        c.text(x, TAPE_Y, text, "T", colour)
        x += 8 * len(text)


def tape(c, m, now, tick=0):
    c.rect(0, 25, W, 1, INK)
    c.rect(0, 45, W, 1, INK)
    if m:
        band(c, tape_cells(m, now), tick)


def candles(c, by_slot, spec, x0, top, base, lo, hi, gaps=False):
    """Open/close bodies with high/low wicks: hollow when the slot closed higher than it opened, solid otherwise."""

    def y_of(v):
        return base - round((base - top) * (min(max(v, lo), hi) - lo) / (hi - lo)) if hi > lo else base

    for k in range(spec["count"]):
        x = x0 + k * spec["pitch"]
        part = by_slot.get(k)
        if not part:
            if gaps:
                c.rect(x, base - 1, spec["body"], 3, GOLD)
            continue
        ya, yb = sorted((y_of(part[0]), y_of(part[-1])))
        c.rect(x + spec["body"] // 2, y_of(max(part)), 1, y_of(min(part)) - y_of(max(part)) + 1, INK)
        c.rect(x, ya, spec["body"], yb - ya + 1, INK)
        if part[-1] > part[0] and yb - ya >= 2:
            c.rect(x + 1, ya + 1, spec["body"] - 2, yb - ya - 1, PAPER)
    return y_of


def time_axis(c, spec, x0, y):
    hours = spec["period"] // 3600
    for h, label in ((72, "72 h"), (48, "48 h"), (24, "24 h")):
        c.text(x0 + (72 - h) // hours * spec["pitch"], y, label, "L", INK)
    c.text(x0 + spec["count"] * spec["pitch"] - (spec["pitch"] - spec["body"]), y, "now", "L", INK, "r")


def pair(c, x, y, w, label, value, colour=INK):
    c.text(x, y + 3, label, "L", INK)
    c.text(x + w, y, value, "T", colour, "r")


def empty(c, x, y, text="no data"):
    c.frame(x, y + 2, 7, 7, INK, 8)
    c.text(x + 12, y, text, "L", INK)


def coin(c, x, y, mining):
    c.sprite("coin", x, y, GOLD if mining else INK)


# -- 1 overview --------------------------------------------------------------
def overview(c, m, now, index, total, tick=0):
    f = facts(m, now)
    header(c, m, "MINING", index, total)
    tape(c, m, now, tick)
    coin(c, 8, 54, not f["stopped"])
    if f["stopped"]:
        c.text(60, 140, "NOT MINING", "T", GOLD, "c", inverse=True)

    prices, change = price_window(m, now)
    values = [p[1] for p in prices]
    c.text(124, 56, f"{m['coin']} / USD", "L", GOLD)
    c.text(124, 70, clip(f"${m['price']:.4f}", 9), "H", INK)
    if prices:
        if change is not None:
            c.text(124, 106, move(change, 1), "T", GOLD if change < 0 else INK)
            c.text(188, 109, f"in {age(now - prices[0][0])}", "L", INK)
        c.text(124, 128, f"low ${min(values):.2f} · high ${max(values):.2f}", "L", INK)
    else:
        empty(c, 124, 108, "no price history")
    c.text(124, 142, f"{m['shares']} shares accepted", "L", INK)

    top, base, x0 = 168, 250, 8
    if prices:
        lo, hi = min([*values, m["price"]]), max([*values, m["price"]])
        y_of = candles(c, slots(prices, now, SMALL["period"], SMALL["count"]), SMALL, x0, top, base, lo, hi)
        y = y_of(m["price"])
        dashes(c, x0, x0 + 240, y, GOLD)
        c.text(x0 + 243, y - 6, f"{m['price']:.2f}", "L", GOLD, inverse=True)
    time_axis(c, SMALL, x0, base + 3)

    bal, name, price, day = m["balance"], m["coin"], m["price"], f["day"]
    c.text(292, 56, "EARNED IN 24 H", "L", GOLD)
    if day:
        c.text(472, 56, f"{day['blocks']} blocks", "L", INK, "r")
        figure(c, 292, 70, prl(day["amount"]), name, INK, "B")
        c.text(472, 70, usd(day["amount"] * price), "B", GOLD, "r")
    else:
        empty(c, 292, 76, "no earnings yet")
    c.tone(292, 100, 180, 1, 8)
    c.text(412, 106, name, "L", GOLD, "r")
    c.text(472, 106, "USD", "L", GOLD, "r")
    for i, key in enumerate(("pending", "locked", "paid")):
        y = 120 + 20 * i
        c.text(292, y + 3, key, "L", INK)
        c.text(412, y, prl(bal[key]), "T", INK, "r")
        c.text(472, y, usd(bal[key] * price), "T", INK, "r")
    c.text(292, 188, f"PAYOUT AT {bal['threshold']:g} {name}", "L", GOLD)
    c.text(472, 188, f"{min(100 * f['due'], 999):.0f}%", "L", INK, "r")
    c.bar(292, 203, 180, 6, f["due"], GOLD)
    c.text(292, 214, clip(next_payout(m), 30), "L", INK)
    if f["stopped"]:
        c.text(292, 228, "but nothing is mining now", "L", GOLD)

    hot = GOLD if f["stopped"] else INK
    c.rect(0, 266, W, 1, INK)
    c.text(8, 272, "HASHRATE", "L", GOLD)
    figure(c, 8, 286, *hs_parts(m["hashrate"]), hot, "B")
    c.text(150, 272, "24 H AVERAGE", "L", GOLD)
    figure(c, 150, 286, *hs_parts(m["avg"].get("24h")), INK, "B")
    c.text(292, 272, "RIGS", "L", GOLD)
    c.text(292, 286, f"{f['online']}/{f['known']}", "B", GOLD if f["online"] < f["known"] else INK)
    c.text(388, 272, "LAST SHARE", "L", GOLD)
    c.text(388, 286, age(f["idle"]), "B", hot)


# -- 2 hashrate --------------------------------------------------------------
def hashrate(c, m, now, index, total, tick=0):
    f = facts(m, now)
    header(c, m, "HASHRATE", index, total)
    tape(c, m, now, tick)
    avg = m["avg"]
    hot = GOLD if f["stopped"] else INK
    c.text(8, 50, "HASHRATE NOW", "L", GOLD)
    figure(c, 8, 62, *hs_parts(m["hashrate"]), hot, "H")
    if f["stopped"]:
        c.text(136, 62, "no rig is mining", "T", GOLD)
    elif avg.get("24h"):
        change = m["hashrate"] / avg["24h"] - 1
        c.text(136, 62, move(change) + " on 24 h avg", "T", GOLD if change < 0 else INK)
    c.text(136, 82, f"{m['shares']} shares · last {age(f['idle'])} ago", "L", hot)
    for i, key in enumerate(("1h", "6h", "24h")):
        x = 344 + 64 * i
        c.text(x, 50, f"{key[:-1]} H", "L", GOLD, "r")
        value, unit = hs_parts(avg.get(key))  # an average of 0 is a value: 0 H/s
        c.text(x, 62, value, "T", INK, "r")
        c.text(x, 80, unit, "L", INK, "r")

    top, base = 104, 236
    points = [(p[0], p[1]) for p in m["history"]]
    by = slots(points + ([(int(now), m["hashrate"])] if m["hashrate"] > 0 else []), now, FULL["period"], FULL["count"])
    high = max((v for part in by.values() for v in part), default=max(m["hashrate"], 1))
    v, k = scaled(high)
    step = nice_step(v, 4)
    hi = 4 * step * 1000**k
    for g in range(5):
        y = base - (base - top) * g // 4
        dots(c, y)
        c.text(PLOT_X - 4, y - 6, f"{g * step:g}", "L", INK, "r")
    c.text(472, 92, f"· scale {HS_UNITS[k]}", "L", INK, "r")
    if points:
        y_of = candles(c, by, FULL, PLOT_X, top, base, 0, hi, gaps=True)
        if avg.get("24h"):
            y = y_of(avg["24h"])
            dashes(c, PLOT_X + 24 * FULL["pitch"], 472, y, GOLD)
            dashes(c, 322, 336, 98, GOLD)
            c.text(340, 92, "24 h avg", "L", GOLD)
    else:
        empty(c, PLOT_X + 8, top + 8, "no history yet")

    known = max([f["known"]] + [int(p[2]) for p in m["history"]])
    rig_by = slots([(p[0], p[2]) for p in m["history"]], now, FULL["period"], FULL["count"])
    c.text(8, 244, "RIGS", "L", GOLD)
    c.text(8, 256, str(known), "L", INK)
    for k2, part in rig_by.items():
        n = min(part)
        h = round(24 * n / known) if known else 0
        c.rect(PLOT_X + k2 * FULL["pitch"], 268 - h, FULL["body"], h, GOLD if n < known else INK)
    c.rect(PLOT_X, 268, 432, 1, INK)
    time_axis(c, FULL, PLOT_X, 271)

    values = [p[1] for p in points if now - p[0] <= 72 * 3600]
    stats = [("highest", hs(max(values)) if values else "—"), ("lowest", hs(min(values)) if values else "—")]
    stats.append(("mean", hs(sum(values) / len(values)) if values else "—"))
    filled = sum(1 for k2 in range(FULL["count"]) if by.get(k2))
    stats.append(("time mining", pct(filled / FULL["count"])))
    for i, (label, value) in enumerate(stats):
        c.text(8 + 118 * i, 288, label, "L", INK)
        c.text(8 + 118 * i, 300, value, "T", GOLD if label == "time mining" and filled < FULL["count"] else INK)


# -- 3 workers ---------------------------------------------------------------
def row_y(k):
    return 64 + 20 * k


def workers(c, m, now, index, total, part=0, tapped=None, tick=0):
    f = facts(m, now)
    header(c, m, "WORKERS", index, total)
    tape(c, m, now, tick)
    listed = f["listed"]
    shown = listed[ROWS * part : ROWS * (part + 1)]
    if listed:
        c.text(8, 50, "RIG", "L", GOLD)
        c.text(176, 50, "HASHRATE", "L", GOLD, "r")
        c.text(188, 50, "ON OWN AVG", "L", GOLD)
        c.text(262, 50, "LAST SHARE", "L", GOLD)
        c.text(334, 50, "HARDWARE", "L", GOLD)
    for k, w in enumerate(shown):
        y = row_y(k)
        hot = w["status"] != "online"
        c.text(8, y, clip(w["name"], 10), "T", GOLD if hot else INK)
        c.text(176, y, hs(w["hashrate"]), "T", GOLD if w["hashrate"] <= 0 else INK, "r")
        base = own_avg(w)
        if base:
            change = w["hashrate"] / base - 1
            c.text(188, y, move(change), "T", GOLD if change < 0 else INK)
        else:
            c.text(188, y, "—", "T", INK)
        last = f"{'late' if w['status'] == 'late' else 'off'} {age(w['idle'])}" if hot else age(w["idle"])
        c.text(262, y + 3, last, "L", GOLD if hot else INK)
        c.text(334, y + 3, clip(f"{devices(w)} · {w['agent'] or '—'}", 23), "L", INK)
        if k < len(shown) - 1:
            c.tone(8, y + 17, 464, 1, 2)

    if not listed:
        coin(c, 188, 62, False)
        c.text(240, 148, "NOT MINING", "T", GOLD, "c", inverse=True)
        lines = [f"The last share came {age(f['idle'])} ago."]
        if f["known"]:
            lines.append(f"{f['known']} rigs were mining in the last 24 h.")
        lines.append("The pool lists a rig again with its next share.")
        c.text(240, 184, "NO RIGS LISTED", "B", GOLD, "c")
        for i, line in enumerate(lines):
            c.text(240, 220 + 18 * i, line, "L", INK, "c")

    counts = [sum(1 for w in listed if w["status"] == s) for s in ("online", "late", "offline")]
    c.tone(8, 304, 464, 1, 8)
    count = f"{counts[0]} online · {counts[1]} late · {counts[2]} offline" if listed else "0 online"
    c.text(8, 307, count, "L", GOLD if counts[1] or counts[2] or not listed else INK)
    if len(listed) > ROWS:
        c.text(472, 307, f"rigs {ROWS * part + 1}–{ROWS * part + len(shown)} of {len(listed)}", "L", INK, "r")
    elif listed:
        c.text(472, 307, "tap a rig for its details", "L", INK, "r")
    if tapped is not None:
        popup(c, shown[tapped], tapped, now)


def popup(c, w, k, now):
    """A rig's details over the right half; the row's left half stays in view."""
    c.frame(4, row_y(k) - 2, 234, 20, GOLD)
    c.rect(240, 47, 240, 273, PAPER)
    c.frame(242, 49, 236, 269, GOLD)
    c.frame(243, 50, 234, 267, GOLD)
    left, right = 252, 468
    hot = w["status"] != "online"
    c.text(left, 58, clip(w["name"], 16), "T", INK)
    c.text(right, 58, w["status"], "T", GOLD if hot else INK, "r")
    figure(c, left, 78, *hs_parts(w["hashrate"]), GOLD if w["hashrate"] <= 0 else INK, "B")
    base = own_avg(w)
    if base:
        c.bar(left, 106, 216, 6, min(w["hashrate"] / base, 1))
    else:
        c.tone(left, 106, 216, 6, 2)
    avg = w["avg"]
    rows = [(f"average {k_[:-1]} h", hs(avg[k_]) if avg.get(k_) else "—", False) for k_ in ("1h", "6h", "24h")]
    rows += [
        ("last share", f"{age(w['idle'])} ago", hot),
        ("connected", f"{age(now - w['login'])} ago" if w["login"] else "—", False),
        ("first seen", f"{age(now - w['since'])} ago" if w["since"] else "—", False),
        ("miner", clip(w["agent"] or "—", 20), False),
        ("region", clip(w["region"] or "—", 20), False),
    ]
    for i, (label, value, gold) in enumerate(rows):
        c.text(left, 121 + 17 * i, label, "L", INK)
        c.text(right, 118 + 17 * i, value, "T", GOLD if gold else INK, "r")
    devs = w["devices"]
    c.text(left, 259, "devices", "L", INK)
    c.text(right, 256, str(len(devs)), "T", INK, "r")
    for i, d in enumerate(devs if len(devs) <= 3 else devs[:2]):
        c.text(left, 275 + 13 * i, clip(d, 36), "L", INK)
    if len(devs) > 3:
        c.text(left, 275 + 26, f"+{len(devs) - 2} more", "L", INK)


# -- 4 earnings --------------------------------------------------------------
def earnings(c, m, now, index, total, tick=0):
    f = facts(m, now)
    header(c, m, "EARNINGS", index, total)
    tape(c, m, now, tick)
    name, price, bal = m["coin"], m["price"], m["balance"]

    c.text(8, 50, "EARNED", "L", GOLD)
    c.text(132, 50, name, "L", GOLD, "r")
    c.text(188, 50, "USD", "L", GOLD, "r")
    c.text(232, 50, "BLOCKS", "L", GOLD, "r")
    periods = m["earned"][:6]
    for i, e in enumerate(periods):
        y = 64 + 16 * i
        c.text(8, y + 3, f"{e['period'][:-1]} h", "L", INK)
        c.text(132, y, prl(e["amount"]), "T", INK, "r")
        c.text(188, y, usd(e["amount"] * price), "T", INK, "r")
        c.text(232, y + 3, str(e["blocks"]), "L", INK, "r")
    if not periods:
        empty(c, 8, 66, "no earnings yet")
    c.tone(8, 164, 224, 1, 8)
    c.text(8, 170, "BALANCE", "L", GOLD)
    for i, key in enumerate(("pending", "locked", "paid")):
        y = 184 + 16 * i
        c.text(8, y + 3, key, "L", INK)
        c.text(132, y, prl(bal[key]), "T", INK, "r")
        c.text(188, y, usd(bal[key] * price), "T", INK, "r")
    c.text(8, 238, f"PAYOUT AT {bal['threshold']:g} {name}", "L", GOLD)
    c.text(232, 238, f"{min(100 * f['due'], 999):.0f}%", "L", INK, "r")
    c.bar(8, 252, 224, 6, f["due"], GOLD)
    c.text(8, 262, clip(next_payout(m), 37), "L", GOLD if f["stopped"] else INK)
    pays = m["payments"]
    c.text(8, 280, "PAYOUTS", "L", GOLD)
    if pays:
        count = f"{len(pays)} payout{'s' if len(pays) != 1 else ''}" if len(pays) <= 2 else f"2 of {len(pays)} payouts"
        c.text(232, 280, count, "L", INK, "r")
        for i, p in enumerate(pays[:2]):
            y = 293 + 13 * i
            c.text(8, y, stamp(p["time"]), "L", INK)
            c.text(84, y, f"{age(now - p['time'])} ago", "L", INK)
            c.text(232, y, f"{prl(p['amount'])} {name}", "L", INK, "r")
    else:
        empty(c, 8, 293, "no payouts yet")

    rewards, x0 = m["rewards"], 248
    c.text(x0, 50, "BLOCKS THAT PAID YOU", "L", GOLD)
    if rewards:
        amounts = [r["amount"] for r in rewards]
        best = max(amounts)
        c.text(472, 50, f"{len(rewards)} in {age(rewards[0]['time'] - rewards[-1]['time'])}", "L", INK, "r")
        for i, r in enumerate(reversed(rewards[:32])):
            h = max(1, round(28 * r["amount"] / best)) if best else 1
            c.rect(x0 + 7 * i, 92 - h, 5, h, INK)
        c.rect(x0, 92, 224, 1, INK)
        c.text(x0, 96, f"mean {prl(sum(amounts) / len(amounts))} · best {prl(best)} {name}", "L", INK)
        listed = 15 if len(rewards) > 16 else len(rewards)
        for i, r in enumerate(rewards[:listed]):
            y = 112 + 13 * i
            c.text(x0, y, str(r["height"]), "L", INK)
            c.text(384, y, f"{age(now - r['time'])} ago", "L", INK, "r")
            c.text(472, y, f"+{prl(r['amount'])}", "L", INK, "r")
        if len(rewards) > listed:
            c.text(x0, 307, f"+{len(rewards) - listed} older, in the bars", "L", INK)
    else:
        empty(c, x0, 66, "no blocks have paid this wallet yet")


# -- 5 pool ------------------------------------------------------------------
def pool(c, m, now, index, total, tick=0):
    header(c, m, "POOL", index, total)
    tape(c, m, now, tick)
    net, p, name = m["network"], m["pool"], m["coin"]
    c.text(8, 50, f"{name} / USD", "L", GOLD)
    c.text(8, 62, clip(f"${m['price']:.4f}", 9), "H", INK)
    prices, change = price_window(m, now)
    values = [q[1] for q in prices]
    if prices:
        if change is not None:
            c.text(136, 62, move(change, 1), "T", GOLD if change < 0 else INK)
            c.text(200, 65, f"in {age(now - prices[0][0])}", "L", INK)
        c.text(136, 82, f"low ${min(values):.2f} · high ${max(values):.2f}", "L", INK)
    c.text(472, 50, "BLOCK REWARD", "L", GOLD, "r")
    c.text(472, 62, f"{prl(net['reward'])} {name}", "T", INK, "r")
    c.text(472, 82, f"a block every {net['block_time']:.0f} s", "L", INK, "r")

    top, base = 104, 184
    if prices:
        lo, hi = min([*values, m["price"]]), max([*values, m["price"]])
        step = nice_step(hi - lo, 2)
        lo_g = math.floor(lo / step) * step
        hi_g = lo_g + 2 * step
        for _ in range(4):  # two steps nearly always cover it; bounded where floats run out of digits
            if hi_g >= hi - 1e-9:
                break
            hi_g += step
        n = max(round((hi_g - lo_g) / step), 1)
        for g in range(n + 1):
            y = base - (base - top) * g // n
            dots(c, y)
            c.text(PLOT_X - 4, y - 6, f"{lo_g + g * step:.2f}", "L", INK, "r")
        y_of = candles(c, slots(prices, now, FULL["period"], FULL["count"]), FULL, PLOT_X, top, base, lo_g, hi_g)
        dashes(c, PLOT_X, 472, y_of(m["price"]), GOLD)
    else:
        empty(c, PLOT_X + 8, top + 8, "no price history")
    time_axis(c, FULL, PLOT_X, 187)

    c.text(8, 206, "POOL", "L", GOLD)
    c.text(38, 206, clip(p["name"], 32), "L", INK)
    c.text(248, 206, "NETWORK", "L", GOLD)
    c.text(296, 206, name, "L", INK)
    share = p["hashrate"] / net["hashrate"] if net["hashrate"] else None
    mine = m["hashrate"] / p["hashrate"] if p["hashrate"] else None
    left = [
        ("hashrate", hs(p["hashrate"])),
        ("miners · workers", f"{p['miners']} · {p['workers']}"),
        ("blocks found", str(p["blocks"])),
        ("last block", f"{age(now - p['last_block'])} ago"),
        ("fee", f"{p['fee']:g}%"),
        ("round effort", f"{100 * p['effort']:.0f}%"),
    ]
    right = [
        ("hashrate", hs(net["hashrate"])),
        ("height", str(net["height"])),
        ("difficulty", si(net["difficulty"])),
        ("pool's share", pct(share) if share is not None else "—"),
        ("your share of the pool", pct(mine) if mine is not None else "—"),
    ]
    for i, (label, value) in enumerate(left):
        pair(c, 8, 220 + 16 * i, 224, label, value)
    for i, (label, value) in enumerate(right):
        pair(c, 248, 220 + 16 * i, 224, label, value)


# -- states ------------------------------------------------------------------
STATES = {
    "offline": (INK, "OFFLINE", ["The pool cannot be reached.", "The page comes back with the next good read."]),
    "unknown wallet": (
        GOLD,
        "UNKNOWN WALLET",
        ["The pool has no shares from this wallet lately.", "It knows it again once a rig sends a share."],
    ),
}


def state(c, name):
    colour, title, lines = STATES[name]
    header(c, None, "MINING")
    tape(c, None, 0)
    coin(c, 188, 70, False)
    c.text(240, 156, title, "T", colour, "c", inverse=True)
    for i, line in enumerate(lines):
        c.text(240, 204 + 18 * i, line, "L", INK, "c")


# --- the feed, the screens and the view ------------------------------------------------------------------------------

Mining = collections.namedtuple("Mining", "state page screens")  # screens: (name, part) for each screen, in order
NUM_MAX = 1e30  # above any hashrate (the network's is about 1e20 H/s) or difficulty
TIME_MAX = 4e9  # Unix seconds the Pi's localtime() can take
SCREENS = {"overview": overview, "hashrate": hashrate, "earnings": earnings, "pool": pool}


def _n(v):
    """A finite number from 0 to NUM_MAX, else 0: the screens divide, scale and loop over these."""
    ok = isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    return min(max(v, 0), NUM_MAX) if ok else 0


def _t(v):
    return int(min(_n(v), TIME_MAX))


def _s(v, n=40):
    return "" if v is None else str(v)[:n]


def _dicts(v, n):
    return [x for x in v if isinstance(x, dict)][:n] if isinstance(v, list) else []


def _rows(v, n, width):
    """The newest n rows of a chart that hold at least width numbers, each as those numbers (the time an int), in
    time order."""
    rows = [r for r in v if isinstance(r, list) and len(r) >= width] if isinstance(v, list) else []
    return sorted(([_t(r[0]), *(_n(x) for x in r[1:width])] for r in rows), key=lambda r: r[0])[-n:]


def _avg(v):
    return {k: _n(n) for k, n in v.items() if k in ("1h", "6h", "24h") and _n(n)} if isinstance(v, dict) else {}


def clean(raw):
    """The feed's mining object with every field the screens use, of its type and in its range, the rewards and
    payments newest first: whatever the aggregator sends, the screens draw."""
    bal = raw.get("balance") if isinstance(raw.get("balance"), dict) else {}
    pool_, net = (raw.get(k) if isinstance(raw.get(k), dict) else {} for k in ("pool", "network"))
    m = {"coin": _s(raw.get("coin"), 8), "price": _n(raw.get("price")), "hashrate": _n(raw.get("hashrate"))}
    m |= {"shares": int(_n(raw.get("shares"))), "last_share": _t(raw.get("last_share")), "avg": _avg(raw.get("avg"))}
    m["balance"] = {k: _n(bal.get(k)) for k in ("pending", "locked", "paid", "threshold")}
    m["earned"] = [
        {"period": _s(e.get("period"), 8), "blocks": int(_n(e.get("blocks"))), "amount": _n(e.get("amount"))}
        for e in _dicts(raw.get("earned"), 12)
    ]
    rewards = [
        {"height": int(_n(r.get("height"))), "time": _t(r.get("time")), "amount": _n(r.get("amount"))}
        for r in _dicts(raw.get("rewards"), 30)
    ]
    payments = [{"time": _t(p.get("time")), "amount": _n(p.get("amount"))} for p in _dicts(raw.get("payments"), 20)]
    m["rewards"] = sorted(rewards, key=lambda r: -r["time"])
    m["payments"] = sorted(payments, key=lambda p: -p["time"])
    m["history"], m["prices"] = _rows(raw.get("history"), 200, 3), _rows(raw.get("prices"), 200, 2)
    m["workers"] = []
    for w in _dicts(raw.get("workers"), 64):
        devs = w.get("devices") if isinstance(w.get("devices"), list) else []
        one = {"name": _s(w.get("name"), 32), "hashrate": _n(w.get("hashrate")), "avg": _avg(w.get("avg"))}
        one |= {k: _t(w.get(k)) for k in ("last_share", "since", "login")}
        one |= {"agent": _s(w.get("agent")), "region": _s(w.get("region")), "devices": [_s(d) for d in devs[:16]]}
        m["workers"].append(one)
    m["pool"] = {"name": _s(pool_.get("name"), 64)}
    m["pool"] |= {k: _n(pool_.get(k)) for k in ("hashrate", "fee", "effort")}
    m["pool"] |= {k: int(_n(pool_.get(k))) for k in ("miners", "workers", "blocks")} | {
        "last_block": _t(pool_.get("last_block"))
    }
    m["network"] = {k: _n(net.get(k)) for k in ("difficulty", "hashrate", "reward", "block_time")}
    m["network"]["height"] = int(_n(net.get("height")))
    return m


def parse(raw):
    """The feed's mining object -> Mining; raises on a broken shape (normalise then rejects the document)."""
    state_ = _s(raw.get("state"), 16)
    if state_ != "ok":
        return Mining(state_ if state_ in STATES else "offline", {}, (("state", 0),))
    m = clean(raw)
    parts = max(1, math.ceil(len(m["workers"]) / ROWS))
    screens = (("overview", 0), ("hashrate", 0), *(("workers", k) for k in range(parts)), ("earnings", 0), ("pool", 0))
    return Mining(state_, m, screens)


def render(c, mining, k, now, tapped=None, tick=0):
    """Draws screen k of mining with c, at Unix time now, its tape at offset tick; tapped is the rig whose details are
    open."""
    name, part = mining.screens[k]
    if name == "state":
        state(c, mining.state)
    elif name == "workers":
        workers(c, mining.page, now, k + 1, len(mining.screens), part, tapped, tick)
    else:
        SCREENS[name](c, mining.page, now, k + 1, len(mining.screens), tick)


def shown_rigs(mining, k, now):
    name, part = mining.screens[k]
    return rigs(mining.page, now)[ROWS * part : ROWS * (part + 1)] if name == "workers" else []


class MiningPage:
    """draw(mining, now) paints the shown screen when its data or its ages changed, sending only the lines that
    differ, and otherwise moves the tape on when it is due; it returns the flushed bands, and wake is when the next
    change is due. scroll(mining, step) moves step screens down (up when negative) and closes a rig's details;
    tap(mining, x, y) on a rig's row opens them, and any tap while they are open closes them."""

    def __init__(self, screen, big, small, tiny, huge, sprites=None, clock=time.time):
        fonts = {"H": Glyphs(huge), "B": Glyphs(big), "T": Glyphs(small), "L": Glyphs(tiny)}
        self.s, self.c, self.clock = screen, Canvas(screen, fonts, sprites or load_sprites(ART)), clock
        self.offset = 0
        self.reset()

    def reset(self):
        self.shown, self.top, self.wake, self.rig, self.cells, self.due = None, 0, None, None, [], None

    def scroll(self, mining, step):
        self.top, self.rig = min(max(self.top + step, 0), len(mining.screens) - 1), None

    def tap(self, mining, x, y):
        if self.rig is not None:
            self.rig = None
            return
        for k, w in enumerate(shown_rigs(mining, self.top, self.clock())):
            if 4 <= x < 472 and row_y(k) - 2 <= y < row_y(k) + 18:
                self.rig = w["name"]

    def draw(self, mining, now):
        self.top = min(self.top, len(mining.screens) - 1)  # fewer rigs, fewer screens
        wall = self.clock()
        tick = int(wall // AGES)
        names = [w["name"] for w in shown_rigs(mining, self.top, wall)]
        tapped = names.index(self.rig) if self.rig in names else None
        self.rig = None if tapped is None else self.rig  # the rig left this screen: its details close
        moving = mining.state == "ok" and tapped is None  # a still tape under open details reads easier
        key = (mining, self.top, tapped, tick)
        if key != self.shown:
            done = self._paint(mining, key, wall, tapped)
        elif moving and self.cells and now >= self.due:
            self.offset = (self.offset + 1) % len(self.cells)
            band(self.c, self.cells, self.offset)  # its 60 cells fill the width, background and all
            self.s.flush(TAPE_Y, TAPE_Y + 16)
            done = [(TAPE_Y, TAPE_Y + 16)]
        else:
            done = []
        if done or self.due is None:
            self.due = now + 1 / TAPE_HZ
        ages = now + (tick + 1) * AGES - wall
        self.wake = min(ages, self.due) if moving and self.cells else ages
        return done

    def _paint(self, mining, key, wall, tapped):
        """The whole screen again, its tape built anew from the data at its offset; flushes the lines that differ."""
        self.cells = tape_cells(mining.page, wall) if mining.state == "ok" else []
        self.offset %= max(len(self.cells), 1)
        buf, line = self.s.buf, W * 2
        old = bytes(buf) if self.shown else None
        self.c.rect(0, 0, W, 320, PAPER)
        render(self.c, mining, self.top, wall, tapped, self.offset)
        self.shown = key
        rows = [
            y for y in range(320) if old is None or buf[y * line : (y + 1) * line] != old[y * line : (y + 1) * line]
        ]
        if not rows:
            return []
        y0, y1 = rows[0], rows[-1] + 1
        self.s.flush(y0, y1)
        return [(y0, y1)]
