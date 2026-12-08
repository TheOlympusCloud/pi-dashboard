"""The Mining page: a wallet's rigs on a luckypool.io pool, in the Mining design (its sprites are in assets/mining,
and it reuses the Lab design's gauges, emblems and icons from assets/lab).

The aggregator reads the pool (README: Mining page) and serves one object; parse() cleans it and lists the screens:
an overview with ring gauges, the hashrate over 72 h, the rigs 12 to a screen, the earnings and the pool. A swipe up
or down moves a screen; on a Workers screen a tap on a rig opens its details over the other half, and a tap or a
swipe closes them. The screens are drawn by the design's own code (the functions below, ported from its drawing
script) through the Lab page's Canvas. Nothing moves: ages are worked out again every 10 s and only the lines that
changed are repainted. Standard library only; it runs on the Pi.
"""

import collections
import itertools
import math
import os
import re
import time

from lab_page import GOLD, INK, PAPER, Canvas, Glyphs, clip, load_sprites

ART = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "mining")
AGES = 10  # seconds between repaints of the ages
CHART_AGES = 600  # the Hashrate screen's: a pixel of its time axis; it is 1 s of the B+'s CPU to draw

GRID_X, GRID_PITCH, GRID_W = 8, 118, 110  # the four-column grid, as on the Lab page
LATE, OFFLINE = 20 * 60, 30 * 60  # s without a share: the pool's own rule
PLOT_X0, PLOT_X1 = 40, 472  # the 72 h time axis: 1 px = 10 min, now at x 472
PX_SECONDS = 600
MAX_GAP = 2400  # s; two history points further apart are not joined
CARDS = 12  # rigs per Workers screen
STEPS = (1, 2, 2.5, 5)
HS_UNITS = ("H/s", "kH/s", "MH/s", "GH/s", "TH/s", "PH/s", "EH/s")
SI = ("", "k", "M", "G", "T", "P", "E")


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
        return "due"
    if not e or e["amount"] <= 0:
        return "—"
    days = left / e["amount"]
    return f"≈ {days * 24:.0f} h" if days < 1 else f"≈ {days:.1f} d" if days < 99.5 else "> 99 d"


def columns(points, now, key=1):
    """The history as one value per pixel column: points no more than MAX_GAP apart are joined by a straight line;
    a column no line crosses has no value."""
    xs = [(PLOT_X1 - round((now - p[0]) / PX_SECONDS), p[0], p[key]) for p in points]
    xs = [p for p in xs if PLOT_X0 <= p[0] <= PLOT_X1]
    out = {}
    for x, _, v in xs:
        out[x] = v
    for (xa, ta, va), (xb, tb, vb) in itertools.pairwise(xs):
        if tb - ta <= MAX_GAP:
            for x in range(xa, xb + 1):
                out[x] = va + (vb - va) * (x - xa) / (xb - xa) if xb > xa else vb
    return out


def steps(points, now):
    """The rig count per pixel column: each point's count holds until the next point, when that is no more than
    MAX_GAP away."""
    xs = [(PLOT_X1 - round((now - p[0]) / PX_SECONDS), p[0], p[2]) for p in points]
    xs = [p for p in xs if PLOT_X0 <= p[0] <= PLOT_X1]
    out = {}
    for x, _, n in xs:
        out[x] = n
    for (xa, ta, na), (xb, tb, _) in itertools.pairwise(xs):
        if tb - ta <= MAX_GAP:
            for x in range(xa, xb):
                out[x] = na
    return out


# -- shared drawing ----------------------------------------------------------
def col(i):
    return GRID_X + GRID_PITCH * i


def header(c, m, tag, index=None, total=None):
    c.rect(8, 3, 8 * len(tag) + 8, 18, GOLD)
    c.text(12, 4, tag, "T", PAPER, bg=GOLD)
    if m:
        c.text(8 * len(tag) + 26, 4, clip(f"{m['coin']} · {m['pool']['name']}", 30), "T", INK)
    if index:
        pager = ("↑" if index > 1 else "") + f"{index}/{total}" + ("↓" if index < total else "")
        c.text(472, 4, pager, "T", GOLD, "r")


def empty(c, x, y, text="no data"):
    c.frame(x, y + 2, 7, 7, INK, 8)
    c.text(x + 12, y, text, "L", INK)


def figure(c, x, y, value, unit, colour=INK):
    """A big figure with its unit in the label font, 4 px after it."""
    c.text(x, y, value, "B", colour)
    c.text(x + 12 * len(value) + 4, y + 10, unit, "L", colour)


def pair(c, x, y, w, label, value, colour=INK):
    c.text(x, y + 3, label, "L", INK)
    c.text(x + w, y, value, "T", colour, "r")


def cells(c, items):
    """The bottom strip: a rule, then four label / value cells."""
    c.tone(8, 280, 464, 1, 8)
    for i, (label, value, hot) in enumerate(items):
        c.text(col(i), 286, label, "L", INK)
        c.text(col(i), 298, value, "T", GOLD if hot else INK)


def time_axis(c, y):
    for k in range(7):
        c.rect(PLOT_X1 - 72 * k - (1 if k == 0 else 0), y, 1, 3, INK)
    c.text(PLOT_X0, y + 5, "72 h", "L", INK)
    c.text(PLOT_X1 - 288, y + 5, "48 h", "L", INK, "c")
    c.text(PLOT_X1 - 144, y + 5, "24 h", "L", INK, "c")
    c.text(PLOT_X1, y + 5, "now", "L", INK, "r")


def by_rows(spans, draw):
    """Draws 1 px columns, spans of (x, first row, last row, colour) with x rising, as draw(x, row, width, colour)
    once per row and stretch of neighbouring columns of one colour: on the B+ that is several times faster than a
    write per row of each column. The columns are apart, so the order they are drawn in does not matter."""
    for r in range(min((s[1] for s in spans), default=0), max((s[2] for s in spans), default=-1) + 1):
        run = None
        for x, a, b, colour in spans:
            if a <= r <= b:
                if run and run[1] == x and run[2] == colour:
                    run[1] = x + 1
                    continue
                if run:
                    draw(run[0], r, run[1] - run[0], run[2])
                run = [x, x + 1, colour]
        if run:
            draw(run[0], r, run[1] - run[0], run[2])


def plot(c, cols, top, base, lo, hi, level):
    """A halftone area under a 1 px ink line; the line's column also covers the rows up or down to the previous
    column's point."""
    h, last, lines = base - top, None, []
    for x in sorted(cols):
        y = base - round(h * (min(max(cols[x], lo), hi) - lo) / (hi - lo))
        prev = last if (x - 1) in cols else None
        a, b = (y, y) if prev is None or prev == y else (y, prev - 1) if prev > y else (prev + 1, y)
        lines.append((x, a, b))
        last = y
    if level:  # a column's area is its rows under the line
        by_rows([(x, b + 1, base, INK) for x, _, b in lines], lambda x, r, w, _: c.tone(x, r, w, 1, level))
    for x, a, b in lines:
        c.rect(x, a, 1, b - a + 1, INK)


def grid(c, top, base, divisions, labels):
    for k in range(divisions + 1):
        y = base - (base - top) * k // divisions
        n, o = (PLOT_X1 - PLOT_X0) // 4 + 1, (y * 480 + PLOT_X0) * 2  # every fourth pixel, in two strided writes
        c.buf[o : o + 8 * n : 8], c.buf[o + 1 : o + 8 * n : 8] = c.rgb[INK][:1] * n, c.rgb[INK][1:] * n
        c.text(PLOT_X0 - 4, y - 6, labels[k], "L", INK, "r")


# -- 1 overview --------------------------------------------------------------
def gauge(c, i, frac, value, label, detail, hot, hot_detail=False):
    x, y = col(i) + 17, 28
    c.sprite("gauge-track", x, y)
    level = min(24, math.ceil(max(frac, 0) * 24))
    if level > 0:
        c.sprite(f"gauge-{level:02d}", x, y, GOLD if hot else INK)
    c.text(x + 38, y + 24, value, "B", GOLD if hot else INK, "c")
    c.text(x + 38, y + 60, label, "L", INK, "c")
    c.text(col(i) + 55, 108, clip(detail, 19), "L", GOLD if hot_detail else INK, "c")


def overview(c, m, now, index, total):
    header(c, m, "MINING", index, total)
    listed = rigs(m, now)
    online = sum(1 for w in listed if w["status"] == "online")
    late = [w for w in listed if w["status"] == "late"]
    off = [w for w in listed if w["status"] == "offline"]
    known = known_rigs(m, now)
    avg, bal = m["avg"], m["balance"]
    idle = now - m["last_share"]
    stopped = m["hashrate"] <= 0 or online == 0

    value, unit = hs_parts(m["hashrate"])
    ratio = m["hashrate"] / avg["24h"] if avg.get("24h") else (1 if m["hashrate"] else 0)
    gauge(c, 0, min(ratio, 1), value, unit, f"{100 * ratio:.0f}% of 24 h avg", stopped)
    down = " · ".join(t for t in (f"{len(late)} late" if late else "", f"{len(off)} offline" if off else "") if t)
    detail = down or ("none listed" if not listed else "rigs online")
    gauge(
        c,
        1,
        online / known if known else 0,
        str(online),
        f"OF {known}",
        detail,
        online < known,
        bool(down) or not listed,
    )
    due = bal["pending"] / bal["threshold"] if bal["threshold"] else 0
    detail = f"{prl(bal['pending'])} of {bal['threshold']:g} {m['coin']}"
    gauge(c, 2, min(due, 1), f"{min(100 * due, 999):.0f}%", "PAYOUT", detail, False)

    if stopped:
        emblem, word, colour = "emblem-stopped", "STOPPED", GOLD
    elif late or off:
        emblem, word, colour = "emblem-warning", "DEGRADED", GOLD
    else:
        emblem, word, colour = "emblem-mining", "MINING", INK
    c.sprite(emblem, col(3) + 31, 28, colour)
    c.text(col(3) + 55, 82, word, "T", colour, "c")
    c.text(col(3) + 55, 108, f"last share {age(idle)}", "L", GOLD if idle > LATE else INK, "c")

    if stopped:
        icon = "icon-critical"
        text = f"No rigs are mining. The last share came {age(idle)} ago"
        text += f"; {known} rigs were mining in the last 24 h." if not listed and known else "."
    elif late or off:
        icon = "icon-warning"
        text = " · ".join(
            f"{w['name']} {w['status']} {age(w['idle'])}" for w in sorted(off + late, key=lambda w: -w["idle"])
        )
    else:
        icon, text = "icon-ok", f"All {known} rigs are mining."
    c.sprite(icon, 8, 126, INK if icon == "icon-ok" else GOLD)
    for i, line in enumerate(wrap(text, 74, 2)):
        c.text(26, 126 + 12 * i, line, "L", INK)
    c.tone(8, 156, 464, 1, 8)

    top = max([m["hashrate"]] + [avg.get(k) or 0 for k in ("1h", "6h", "24h")])
    for i, key in enumerate(("1h", "6h", "24h")):
        c.text(col(i), 162, f"{key[:-1]} H AVERAGE", "L", GOLD)
        figure(c, col(i), 176, *hs_parts(avg.get(key)))
        c.bar(col(i), 204, GRID_W, 8, (avg.get(key) or 0) / top if top else 0)
    c.text(col(3), 162, "SHARES", "L", GOLD)
    c.text(col(3), 176, str(m["shares"]), "B", INK)
    c.text(col(3), 202, "accepted", "L", INK)

    e24 = earned(m, "24h")
    tiles = (
        ("PENDING", bal["pending"], usd(bal["pending"] * m["price"])),
        ("LOCKED", bal["locked"], usd(bal["locked"] * m["price"])),
        ("PAID", bal["paid"], usd(bal["paid"] * m["price"])),
        (
            "EARNED IN 24 H",
            e24["amount"] if e24 else None,
            f"{usd(e24['amount'] * m['price'])} · {e24['blocks']} blocks" if e24 else "",
        ),
    )
    for i, (label, amount, detail) in enumerate(tiles):
        c.text(col(i), 222, label, "L", GOLD)
        figure(c, col(i), 236, prl(amount) if amount is not None else "—", m["coin"] if amount is not None else "")
        c.text(col(i), 262, detail, "L", INK)

    cells(
        c,
        (
            (f"{m['coin']} price", f"${m['price']:.4f}", False),
            ("next payout", next_payout(m), False),
            ("pending + locked", usd((bal["pending"] + bal["locked"]) * m["price"]), False),
            ("pool round effort", f"{100 * m['pool']['effort']:.0f}%", False),
        ),
    )


# -- 2 hashrate --------------------------------------------------------------
def hashrate(c, m, now, index, total):
    header(c, m, "HASHRATE", index, total)
    hist, avg = m["history"], m["avg"]
    figure(c, 8, 26, *hs_parts(m["hashrate"]), GOLD if m["hashrate"] <= 0 else INK)
    c.text(
        472, 28, "average  " + "   ".join(f"{k[:-1]} h {hs(avg.get(k))}" for k in ("1h", "6h", "24h")), "L", INK, "r"
    )
    span = (now - hist[0][0]) if hist else 0
    size = f"{len(hist)} points over {(hist[-1][0] - hist[0][0]) / 3600:.0f} h" if hist else "no history yet"
    c.text(472, 40, size, "L", INK, "r")

    top, base = 56, 216
    peak = max([p[1] for p in hist] + [m["hashrate"], 1])
    _, k = scaled(peak)
    step = nice_step(peak / 1000**k, 5)
    hi = 5 * step * 1000**k
    grid(c, top, base, 5, [f"{step * j:g}" for j in range(6)])
    cols = columns(hist, now)
    plot(c, cols, top, base, 0, hi, 6)
    c.rect(PLOT_X0 + 2, top + 2, 6 * len(HS_UNITS[k]) + 4, 14, PAPER)
    c.text(PLOT_X0 + 4, top + 3, HS_UNITS[k], "L", INK)
    gaps = [(x, base + 2, base + 4, GOLD) for x in range(PLOT_X0, PLOT_X1 + 1) if x not in cols]
    by_rows(gaps, lambda x, r, w, colour: c.rect(x, r, w, 1, colour))

    counts = steps(hist, now)
    most = max(counts.values(), default=0)
    c.text(8, 226, "RIGS", "L", GOLD)
    c.text(PLOT_X0 - 4, 238, f"{most:g}", "L", INK, "r")
    strip = []
    for x, n_rigs in sorted(counts.items()):
        h = max(1, round(26 * n_rigs / most)) if most and n_rigs else 0
        strip.append((x, 252 - h, 251, INK if n_rigs == most else GOLD))
    by_rows(strip, lambda x, r, w, colour: c.rect(x, r, w, 1, colour))
    c.tone(PLOT_X0, 252, PLOT_X1 - PLOT_X0 + 1, 1, 8)
    time_axis(c, 254)

    joined = sum(b[0] - a[0] for a, b in itertools.pairwise(hist) if b[0] - a[0] <= MAX_GAP)
    values = [p[1] for p in hist]
    cells(
        c,
        (
            ("highest", hs(max(values)) if values else "—", False),
            ("lowest", hs(min(values)) if values else "—", False),
            ("mean", hs(sum(values) / len(values)) if values else "—", False),
            ("time mining", pct(joined / span) if span > 0 else "—", span > 0 and joined / span < 0.9),
        ),
    )


# -- 3 workers ---------------------------------------------------------------
def card_xy(k):
    return 8 + 236 * (k % 2), 28 + 46 * (k // 2 % (CARDS // 2))


def card(c, w, x, y, now):
    state = w["status"]
    hot = state != "online"
    c.sprite("icon-rig-off" if state == "offline" else "icon-rig", x, y + 2, GOLD if hot else INK)
    c.text(x + 20, y, clip(w["name"], 16), "T", GOLD if hot else INK)
    c.text(x + 228, y, hs(w["hashrate"]), "T", GOLD if w["hashrate"] <= 0 else INK, "r")
    base = own_avg(w)
    if base:
        c.bar(x, y + 19, 228, 6, min(w["hashrate"] / base, 1))
    else:
        c.tone(x, y + 19, 228, 6, 2)
    right = age(w["idle"]) if state == "online" else f"{state} {age(w['idle'])}"
    c.text(x + 228, y + 28, right, "L", GOLD if hot else INK, "r")
    c.text(x, y + 28, clip(f"{devices(w)} · {w['agent'] or 'unknown miner'}", 37 - len(right)), "L", INK)


def workers(c, m, now, index, total, part=0, tapped=None):
    header(c, m, "WORKERS", index, total)
    listed = rigs(m, now)
    shown = listed[CARDS * part : CARDS * (part + 1)]
    for k, w in enumerate(shown):
        card(c, w, *card_xy(k), now)
    known = known_rigs(m, now)
    if not listed:
        c.sprite("emblem-stopped", 216, 84, GOLD)
        c.text(240, 144, "NO RIGS LISTED", "B", GOLD, "c")
        lines = [f"The last share came {age(now - m['last_share'])} ago."]
        if known:
            lines.append(f"{known} rigs were mining in the last 24 h.")
        lines.append("The pool lists a rig again with its next share.")
        for i, line in enumerate(lines):
            c.text(240, 184 + 18 * i, line, "L", INK, "c")
    counts = [sum(1 for w in listed if w["status"] == s) for s in ("online", "late", "offline")]
    c.tone(8, 302, 464, 1, 8)
    count = f"{counts[0]} online · {counts[1]} late · {counts[2]} offline" if listed else "0 online"
    c.text(8, 306, count, "L", GOLD if counts[1] or counts[2] or not listed else INK)
    if len(listed) > CARDS:
        c.text(472, 306, f"rigs {CARDS * part + 1}–{CARDS * part + len(shown)} of {len(listed)}", "L", INK, "r")
    elif listed:
        c.text(472, 306, "tap a rig for its details", "L", INK, "r")
    if tapped is not None:
        popup(c, shown[tapped], tapped, now)


def popup(c, w, k, now):
    """A rig's details over the half its card is not in."""
    x, y = card_xy(k)
    c.frame(x - 4, y - 4, 236, 46, GOLD)
    px = 240 if k % 2 == 0 else 0
    c.rect(px, 24, 240, 296, PAPER)
    c.frame(px + 2, 26, 236, 292, GOLD)
    c.frame(px + 3, 27, 234, 290, GOLD)
    left, right = px + 12, px + 228
    hot = w["status"] != "online"
    c.sprite("icon-rig-off" if w["status"] == "offline" else "icon-rig", left, 38, GOLD if hot else INK)
    c.text(left + 20, 36, clip(w["name"], 16), "T", INK)
    c.text(right, 36, w["status"], "T", GOLD if hot else INK, "r")
    figure(c, left, 56, *hs_parts(w["hashrate"]), GOLD if w["hashrate"] <= 0 else INK)
    base = own_avg(w)
    if base:
        c.bar(left, 84, 216, 6, min(w["hashrate"] / base, 1))
    else:
        c.tone(left, 84, 216, 6, 2)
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
        pair(c, left, 98 + 18 * i, 216, label, value, GOLD if gold else INK)
    devs = w["devices"]
    c.text(left, 245, "devices", "L", INK)
    c.text(right, 242, str(len(devs)), "T", INK, "r")
    lines = devs if len(devs) <= 4 else devs[:3]
    for i, d in enumerate(lines):
        c.sprite("icon-gpu", left, 261 + 13 * i)
        c.text(left + 20, 261 + 13 * i, clip(d, 32), "L", INK)
    if len(devs) > 4:
        c.text(left + 20, 261 + 39, f"+{len(devs) - 3} more", "L", INK)


# -- 4 earnings --------------------------------------------------------------
def earnings(c, m, now, index, total):
    header(c, m, "EARNINGS", index, total)
    periods = m["earned"][:6]
    for i, e in enumerate(periods):
        x = 8 + 78 * i
        c.text(x, 26, f"{e['period'][:-1]} H", "L", GOLD)
        c.text(x, 39, prl(e["amount"]), "T", INK)
        c.text(x, 57, usd(e["amount"] * m["price"]), "L", INK)
        c.text(x, 69, f"{e['blocks']} block{'' if e['blocks'] == 1 else 's'}", "L", INK)
    if not periods:
        empty(c, 8, 40, "no earnings yet")
    c.tone(8, 85, 464, 1, 8)

    rewards = sorted(m["rewards"], key=lambda r: -r["time"])[:30]
    c.sprite("icon-block", 8, 90)
    c.text(24, 90, "BLOCK REWARDS", "L", GOLD)
    if rewards:
        amounts = [r["amount"] for r in rewards]
        best = max(amounts)
        mean = prl(sum(amounts) / len(amounts))
        summary = (
            f"{len(rewards)} blocks in {age(now - rewards[-1]['time'])} · mean {mean} · best {prl(best)} {m['coin']}"
        )
        c.text(472, 90, summary, "L", INK, "r")
        for j, r in enumerate(reversed(rewards)):
            x = 472 - 15 * len(rewards) + 15 * j + 1
            h = max(1, round(28 * r["amount"] / best)) if best else 1
            c.rect(x, 134 - h, 13, h, INK)
        c.tone(8, 134, 464, 1, 8)
        for k, r in enumerate(rewards):
            x, y = 8 + 157 * (k // 10), 139 + 12 * (k % 10)
            c.text(x, y, f"{r['height']}", "L", INK)
            c.text(x + 88, y, age(now - r["time"]), "L", INK, "r")
            c.text(x + 138, y, prl(r["amount"]), "L", INK, "r")
    else:
        empty(c, 8, 108, "no blocks have paid this wallet yet")
    c.tone(8, 262, 464, 1, 8)

    pays = sorted(m["payments"], key=lambda p: -p["time"])
    c.sprite("icon-payout", 8, 267)
    c.text(24, 267, "PAYOUTS", "L", GOLD)
    shown = pays[:4]
    if pays:
        many = f"{len(shown)} of {len(pays)} payouts"
        count = f"{len(pays)} payout{'' if len(pays) == 1 else 's'}" if len(pays) <= 4 else many
        c.text(472, 267, f"{count} · {prl(m['balance']['paid'])} {m['coin']} paid in all", "L", INK, "r")
    for k, p in enumerate(shown):
        x, y = 8 + 236 * (k % 2), 281 + 18 * (k // 2)
        c.text(x, y + 3, stamp(p["time"]), "L", INK)
        c.text(x + 78, y + 3, f"{age(now - p['time'])} ago", "L", INK)
        c.text(x + 228, y, f"{prl(p['amount'])} {m['coin']}", "T", INK, "r")
    if not pays:
        empty(c, 8, 284, "no payouts yet")


# -- 5 pool and network ------------------------------------------------------
def pool(c, m, now, index, total):
    header(c, m, "POOL", index, total)
    p, net = m["pool"], m["network"]
    c.text(8, 26, "POOL", "L", GOLD)
    c.text(38, 26, clip(p["name"], 32), "L", INK)
    c.text(248, 26, "NETWORK", "L", GOLD)
    c.text(296, 26, m["coin"], "L", INK)
    left = (
        ("hashrate", hs(p["hashrate"])),
        ("miners", str(p["miners"])),
        ("workers", str(p["workers"])),
        ("blocks found", str(p["blocks"])),
        ("last block", f"{age(now - p['last_block'])} ago"),
        ("fee", f"{p['fee']:g}%"),
        ("round effort", f"{100 * p['effort']:.0f}%"),
    )
    right = (
        ("hashrate", hs(net["hashrate"])),
        ("height", str(net["height"])),
        ("difficulty", si(net["difficulty"])),
        ("block reward", f"{prl(net['reward'])} {m['coin']}"),
        ("block time", f"{net['block_time']:.0f} s"),
        ("pool's share", pct(p["hashrate"] / net["hashrate"]) if net["hashrate"] else "—"),
        ("your share of the pool", pct(m["hashrate"] / p["hashrate"]) if p["hashrate"] else "—"),
    )
    for i, (label, value) in enumerate(left):
        pair(c, 8, 40 + 18 * i, 224, label, value)
    for i, (label, value) in enumerate(right):
        pair(c, 248, 40 + 18 * i, 224, label, value)
    c.tone(8, 170, 464, 1, 8)

    prices = [q for q in m["prices"] if 0 <= now - q[0] <= 72 * 3600]  # a point from the future would stretch the line
    c.sprite("icon-coin", 8, 175)
    c.text(24, 175, f"{m['coin']} PRICE", "L", GOLD)
    c.text(8, 189, f"${m['price']:.4f}", "B", INK)
    top, base = 222, 294
    if prices:
        values = [q[1] for q in prices]
        if prices[0][1]:
            change = m["price"] / prices[0][1] - 1
            c.text(
                100, 199, f"{'↓' if change < 0 else '↑'}{abs(100 * change):.1f}% in {age(now - prices[0][0])}", "L", INK
            )
        c.text(472, 199, f"low ${min(values):.2f} · high ${max(values):.2f}", "L", INK, "r")
        step = nice_step(max(values) - min(values), 3)
        while True:
            lo = math.floor(min(values) / step + 1e-9) * step
            if lo + 3 * step >= max(values) - 1e-9:
                break
            step = nice_step(step * 3.0001, 3)
        hi = lo + 3 * step
        grid(c, top, base, 3, [f"{lo + step * j:.2f}" for j in range(4)])
        cols = {}
        xs = [(PLOT_X1 - round((now - q[0]) / PX_SECONDS), q[1]) for q in prices]
        for (xa, va), (xb, vb) in itertools.pairwise(xs):
            for x in range(xa, xb + 1):
                cols[x] = va + (vb - va) * (x - xa) / (xb - xa) if xb > xa else vb
        plot(c, {x: v for x, v in cols.items() if PLOT_X0 <= x <= PLOT_X1}, top, base, lo, hi, 3)
    else:
        empty(c, 8, 230, "no price history")
    time_axis(c, 298)


# -- states ------------------------------------------------------------------
STATES = {
    "offline": ("emblem-offline", INK, "OFFLINE", ["The pool does not answer.", "Trying again every 60 s."]),
    "unknown wallet": (
        "emblem-wallet",
        GOLD,
        "UNKNOWN WALLET",
        ["The pool has no recent shares from the wallet.", "It comes back when a rig mines again."],
    ),
}


def state(c, name):
    emblem, colour, title, lines = STATES[name]
    header(c, None, "MINING")
    c.tone(0, 24, 480, 296, 1)
    c.rect(96, 64, 288, 192, PAPER)
    c.frame(96, 64, 288, 192, INK, 8)
    c.sprite(emblem, 216, 84, colour)
    c.text(240, 144, title, "B", colour, "c")
    for i, line in enumerate(lines):
        c.text(240, 184 + 18 * i, line, "L", INK, "c")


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
    """The last n rows of a chart that hold at least width numbers, each as those numbers (the time an int)."""
    rows = [r for r in v if isinstance(r, list) and len(r) >= width][-n:] if isinstance(v, list) else []
    return [[_t(r[0]), *(_n(x) for x in r[1:width])] for r in rows]


def _avg(v):
    return {k: _n(n) for k, n in v.items() if k in ("1h", "6h", "24h") and _n(n)} if isinstance(v, dict) else {}


def clean(raw):
    """The feed's mining object with every field the screens use, of its type and in its range: whatever the
    aggregator sends, the screens draw."""
    bal = raw.get("balance") if isinstance(raw.get("balance"), dict) else {}
    pool_, net = (raw.get(k) if isinstance(raw.get(k), dict) else {} for k in ("pool", "network"))
    m = {"coin": _s(raw.get("coin"), 8), "price": _n(raw.get("price")), "hashrate": _n(raw.get("hashrate"))}
    m |= {"shares": int(_n(raw.get("shares"))), "last_share": _t(raw.get("last_share")), "avg": _avg(raw.get("avg"))}
    m["balance"] = {k: _n(bal.get(k)) for k in ("pending", "locked", "paid", "threshold")}
    m["earned"] = [
        {"period": _s(e.get("period"), 8), "blocks": int(_n(e.get("blocks"))), "amount": _n(e.get("amount"))}
        for e in _dicts(raw.get("earned"), 12)
    ]
    m["rewards"] = [
        {"height": int(_n(r.get("height"))), "time": _t(r.get("time")), "amount": _n(r.get("amount"))}
        for r in _dicts(raw.get("rewards"), 30)
    ]
    m["payments"] = [
        {"time": _t(p.get("time")), "amount": _n(p.get("amount"))} for p in _dicts(raw.get("payments"), 20)
    ]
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
    parts = max(1, math.ceil(len(m["workers"]) / CARDS))
    screens = (("overview", 0), ("hashrate", 0), *(("workers", k) for k in range(parts)), ("earnings", 0), ("pool", 0))
    return Mining(state_, m, screens)


def render(c, mining, k, now, tapped=None):
    """Draws screen k of mining with c, at Unix time now; tapped is the rig whose details are open."""
    name, part = mining.screens[k]
    if name == "state":
        state(c, mining.state)
    elif name == "workers":
        workers(c, mining.page, now, k + 1, len(mining.screens), part, tapped)
    else:
        SCREENS[name](c, mining.page, now, k + 1, len(mining.screens))


def shown_rigs(mining, k, now):
    name, part = mining.screens[k]
    return rigs(mining.page, now)[CARDS * part : CARDS * (part + 1)] if name == "workers" else []


class MiningPage:
    """draw(mining, now) paints the shown screen when its data or its ages changed, sending only the lines that
    differ, and returns the flushed band; wake is when the ages are due again. scroll(mining, step) moves step screens
    down (up when negative) and closes a rig's details; tap(mining, x, y) on a rig's card opens them, and any tap
    while they are open closes them."""

    def __init__(self, screen, big, small, tiny, sprites=None, clock=time.time):
        fonts = {"B": Glyphs(big), "T": Glyphs(small), "L": Glyphs(tiny)}
        sprites = sprites or load_sprites() | load_sprites(ART)
        self.s, self.c, self.clock = screen, Canvas(screen, fonts, sprites), clock
        self.reset()

    def reset(self):
        self.shown, self.top, self.wake, self.rig = None, 0, None, None

    def scroll(self, mining, step):
        self.top, self.rig = min(max(self.top + step, 0), len(mining.screens) - 1), None

    def tap(self, mining, x, y):
        if self.rig is not None:
            self.rig = None
            return
        rigs_ = shown_rigs(mining, self.top, self.clock())
        for k, w in enumerate(rigs_):
            cx, cy = card_xy(k)
            if cx <= x < cx + 228 and cy <= y < cy + 40:
                self.rig = w["name"]

    def draw(self, mining, now):
        self.top = min(self.top, len(mining.screens) - 1)  # fewer rigs, fewer screens
        wall = self.clock()
        every = CHART_AGES if mining.screens[self.top][0] == "hashrate" else AGES
        tick = int(wall // every)
        self.wake = now + (tick + 1) * every - wall
        names = [w["name"] for w in shown_rigs(mining, self.top, wall)]
        tapped = names.index(self.rig) if self.rig in names else None
        self.rig = None if tapped is None else self.rig  # the rig left this screen: its details close
        key = (mining, self.top, tapped, tick)
        if key == self.shown:
            return []
        buf, line = self.s.buf, 480 * 2
        old = bytes(buf) if self.shown else None
        self.c.rect(0, 0, 480, 320, PAPER)
        render(self.c, mining, self.top, wall, tapped)
        self.shown = key
        rows = [
            y for y in range(320) if old is None or buf[y * line : (y + 1) * line] != old[y * line : (y + 1) * line]
        ]
        if not rows:
            return []
        y0, y1 = rows[0], rows[-1] + 1
        self.s.flush(y0, y1)
        return [(y0, y1)]
