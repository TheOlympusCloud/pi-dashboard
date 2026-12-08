"""The Lab page: the Proxmox host as ProxMenux Monitor sees it, a screen at a time.

The aggregator reads ProxMenux (README: Lab page) and serves one object; parse() checks it and lays it out as
screens: an overview (CPU, memory and temperature in big figures, then one line each for the rest), the network as a
tree of bridges and their VMs and containers with live rates, the guests, storage (disk health, ZFS pools, PVE
storages), sensors (temperatures, fans, UPS) and alerts (health checks, active alerts, failed tasks, notifications).
A section that does not fit takes the next screens; a swipe up or down moves a screen. Each screen is drawn in the
Agents scene's ink and paper with gold for what needs a look, and only its lines that changed are repainted.
Standard library only; it runs on the Pi.
"""

import collections
import math

from agents_scene import took
from printer_page import H, Page, W

HEAD_H, BIG_H, ROW_H = 24, 56, 19
ROWS = (H - HEAD_H - 4) // ROW_H  # rows on a screen without big figures
BIG_ROWS = (H - HEAD_H - BIG_H - 4) // ROW_H
MARKS = {"OK": "ok", "INFO": "info", "WARNING": "warn", "CRITICAL": "crit", "healthy": "ok", "warning": "warn"}
MARKS |= {"critical": "crit", "ONLINE": "ok", "DEGRADED": "warn", "active": "ok", "running": "ok", "stopped": "off"}
HELP = (
    "Create one in ProxMenux Monitor (Security, API Tokens),",
    "then on the Pi: sh ~/pi-dashboard/proxmenux-token.sh",
)
STATES = {
    "no token": ("No ProxMenux API token yet.", *HELP),
    "denied": ("ProxMenux refused the API token.", *HELP),
    "offline": ("no answer from ProxMenux Monitor",),
}

# The page as parse() lays it out: screens are (title, big, rows); big is None or three (label, value, fraction);
# a row is (indent, label, value, mark, fraction or None); mark is "", "ok", "info", "warn", "crit", "off" or "head"
Lab = collections.namedtuple("Lab", "state host screens")


def _num(v):
    return v if isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v) else None


def _str(v, n=40):
    return "" if v is None else str(v)[:n]


def _rate(b):
    """B/s as a few characters: 950B/s, 2.0kB/s, 20kB/s, 1.2MB/s."""
    b = _num(b) or 0
    for unit, size in (("MB/s", 1e6), ("kB/s", 1e3)):
        if b >= size:
            return f"{b / size:.1f}{unit}" if b < size * 10 else f"{b / size:.0f}{unit}"
    return f"{b:.0f}B/s"


def _rates(x):
    return f"↓{_rate(x['rx'])} ↑{_rate(x['tx'])}" if _num(x.get("rx")) is not None else ""


def _guest(g):
    gid = g.get("id")
    return (
        f"{'CT' if g.get('type') == 'ct' else 'VM'} {gid if _num(gid) is not None else '?'} {_str(g.get('name'), 24)}"
    )


def _pages(title, rows):
    """A section's rows as screens of ROWS rows."""
    return [(title, None, tuple(rows[k : k + ROWS])) for k in range(0, len(rows), ROWS)]


def parse(raw):
    """The feed's proxmox object -> Lab; unknown values show as "?" and a broken shape raises (normalise then
    rejects the document)."""
    state = _str(raw.get("state"), 16)
    if state != "ok":
        lines = STATES.get(state, (f"ProxMenux: {state}",))
        rows = tuple((0, line, "", "info" if k == 0 else "", None) for k, line in enumerate(lines))
        return Lab(state, "", (("PROXMOX", None, rows),))
    host = f"{_str(raw.get('host'), 24)} {_str(raw.get('version'), 12)}".strip()
    bridges, guests = list(raw.get("net") or []), list(raw.get("guests") or [])

    def pct(v, label):
        v = _num(v)
        return (label, "?", None) if v is None else (label, f"{v:.0f}%", round(min(max(v / 100, 0), 1), 3))

    temp = _num(raw.get("temp"))
    big = (pct(raw.get("cpu"), "CPU"), pct(raw.get("mem"), "MEMORY"))
    big += (("CPU TEMP", "?", None) if temp is None else ("CPU TEMP", f"{temp:.0f}°", min(max(temp / 100, 0), 1)),)
    running = sum(g.get("status") == "running" for g in guests)
    alerts = list(raw.get("alerts") or [])
    disks = list(raw.get("disks") or [])
    bad = sum(x.get("health") in ("warning", "critical") for x in disks)
    unsure = sum(x.get("health") not in ("healthy", "warning", "critical") for x in disks)  # unknown, in standby
    if "disks" not in raw:  # the aggregator has no recent reply for them
        disk_row = (0, "disks", "no data", "info", None)
    elif bad:
        disk_row = (0, "disks", f"{bad} need a look", "warn", None)
    else:
        disk_row = (
            0,
            "disks",
            f"{len(disks) - unsure} healthy" + (f", {unsure} unknown" if unsure else ""),
            "info" if unsure else "ok",
            None,
        )
    rx = sum(_num(b.get("rx")) or 0 for b in bridges)
    tx = sum(_num(b.get("tx")) or 0 for b in bridges)
    load = " ".join(f"{v:.2f}" for v in raw.get("load") or [] if _num(v) is not None)
    updates = _num(raw.get("updates"))
    mem = (
        f"{raw['mem_used']:.1f} of {raw['mem_total']:.1f} GiB"
        if _num(raw.get("mem_used")) and _num(raw.get("mem_total"))
        else "?"
    )
    overview = [
        (
            0,
            "health",
            _str(raw.get("summary"), 60) or _str(raw.get("health")) or "no data",
            MARKS.get(raw.get("health"), "info"),
            None,
        ),
        (0, "alerts", "no data", "info", None)
        if "alerts" not in raw
        else (0, "alerts", f"{len(alerts)} active" if alerts else "none", "warn" if alerts else "ok", None),
        (0, "guests", f"{running} of {len(guests)} running", "", None),
        (0, "network", f"↓{_rate(rx)} ↑{_rate(tx)}", "", None),
        (0, "memory", mem, "", None),
        (0, "load", load or "?", "", None),
        (0, "uptime", took(raw["uptime"]) if _num(raw.get("uptime")) is not None else "?", "", None),
        (0, "updates", "?" if updates is None else f"{updates:.0f} pending", "info" if updates else "", None),
        disk_row,
    ]
    if isinstance(raw.get("ups"), dict):
        overview.append(_ups(raw["ups"]))
    screens = [("PROXMOX", big, tuple(overview[:BIG_ROWS]))]
    # the network as a tree: bridge (its uplink) -> its guests, each with a bar of its share of the busiest
    busiest = max(
        ((_num(g.get("rx")) or 0) + (_num(g.get("tx")) or 0) for b in bridges for g in b.get("guests") or []), default=0
    )
    net = []
    for b in bridges:
        speed = _num(b.get("speed"))
        uplink = f" · {_str(b.get('uplink'), 16)}" if b.get("uplink") else ""
        uplink += f" {speed / 1000:g}G" if speed and speed >= 1000 else f" {speed:g}M" if speed else ""
        net.append((0, f"{_str(b.get('name'), 16)}{uplink}", _rates(b), "ok" if b.get("up") else "off", None))
        kids = list(b.get("guests") or [])
        for k, g in enumerate(kids):
            share = None
            if _num(g.get("rx")) is not None:
                share = ((_num(g.get("rx")) or 0) + (_num(g.get("tx")) or 0)) / busiest if busiest else 0.0
            net.append((1, f"{'└' if k == len(kids) - 1 else '├'} {_guest(g)}", _rates(g), "", share))
    screens += _pages("NETWORK", net)
    rows = []
    for g in guests:
        cpu, mem, top = (_num(g.get(k)) for k in ("cpu", "mem", "maxmem"))
        if g.get("status") == "running":
            value = f"{cpu:.0f}%" if cpu is not None else "?"
            value += f"  {mem / 2**30:.1f}/{top / 2**30:.1f}G" if mem is not None and top else ""
        else:
            value = _str(g.get("status"), 12) or "?"
        rows.append(
            (0, _guest(g), value, MARKS.get(g.get("status"), "info"), None if cpu is None else min(cpu / 100, 1))
        )
    screens += _pages("GUESTS", rows)
    rows = [(0, "DISKS", "", "head", None)] if disks else []
    for x in disks:
        temp, wear = _num(x.get("temp")), _num(x.get("wear"))
        value = [f"{temp:.0f}°"] if temp is not None else []
        value += [f"{wear:.0f}% worn"] if wear is not None else []
        value += [_str(x.get("smart"), 10)] if x.get("smart") else []
        rows.append(
            (
                0,
                f"{_str(x.get('name'), 16)} {_str(x.get('model'), 32)}",
                "  ".join(value),
                MARKS.get(x.get("health"), "info"),
                None,
            )
        )
    pools = list(raw.get("pools") or [])
    rows += [(0, "ZFS POOLS", "", "head", None)] if pools else []
    for p in pools:
        cap = _num(p.get("cap"))
        value = f"{_str(p.get('health'), 10)}  {cap:.0f}% full" if cap is not None else _str(p.get("health"), 10)
        rows.append(
            (0, _str(p.get("name"), 16), value, MARKS.get(p.get("health"), "crit"), None if cap is None else cap / 100)
        )
    storages = list(raw.get("storages") or [])
    rows += [(0, "PVE STORAGE", "", "head", None)] if storages else []
    for s in storages:
        share, total = _num(s.get("pct")), _num(s.get("total"))
        ok = s.get("status") == "active"
        value = (
            f"{share:.0f}% of {total:.0f}G" if ok and share is not None and total else _str(s.get("status"), 16) or "?"
        )
        rows.append(
            (
                0,
                f"{_str(s.get('name'), 16)} {_str(s.get('type'), 8)}",
                value,
                "ok" if ok else "crit",
                share / 100 if ok and share is not None else None,
            )
        )
    screens += _pages("STORAGE", rows)
    rows = []
    for t in raw.get("temps") or []:
        now, high, crit = (_num(t.get(k)) for k in ("now", "high", "crit"))
        mark = (
            "crit"
            if now is not None and crit and now >= crit
            else "warn"
            if now is not None and high and now >= high
            else "ok"
        )
        value = "?" if now is None else f"{now:.0f}°" + (f" (high {high:.0f}°)" if high else "")
        rows.append(
            (0, _str(t.get("name"), 24), value, mark, None if now is None else min(max(now / (crit or 100), 0), 1))
        )
    for f in raw.get("fans") or []:
        rpm = _num(f.get("rpm"))
        rows.append((0, _str(f.get("name"), 24), "?" if rpm is None else f"{rpm:.0f} rpm", "", None))
    if isinstance(raw.get("ups"), dict):
        rows.append(_ups(raw["ups"]))
    screens += _pages("SENSORS", rows)
    checks = list(raw.get("checks") or [])
    rows = [(0, "HEALTH", _str(raw.get("health"), 10), "head", None)] if checks else []
    rows += [
        (
            0,
            _str(c.get("name"), 16),
            _str(c.get("reason"), 40) or _str(c.get("status"), 10),
            MARKS.get(c.get("status"), "info"),
            None,
        )
        for c in checks
    ]
    sections = (("ACTIVE ALERTS", alerts, "reason", "since"), ("FAILED TASKS", raw.get("tasks") or [], None, "end"))
    for head, items, label, when in sections + (("SENT", raw.get("notes") or [], "title", "sent"),):
        items = list(items)
        rows += [(0, head, "", "head", None)] if items else []
        for x in items:
            text = (
                _str(x.get(label), 80)
                if label
                else f"{_str(x.get('type'), 16)} {_str(x.get('vmid'), 8)}: {_str(x.get('status'), 60)}"
            )
            if label is None:  # a task: failed, or ended with warnings
                mark = "warn" if _str(x.get("status")).startswith("WARNINGS") else "crit"
            else:
                mark = MARKS.get(_str(x.get("severity")).upper(), "info")
            rows.append((0, text, _str(x.get(when), 11), mark, None))
    screens += _pages("ALERTS", rows)
    return Lab(state, host, tuple(screens))


def _ups(u):
    charge, runtime, load = (_num(u.get(k)) for k in ("charge", "runtime", "load"))
    value = [_str(u.get("status"), 16)]
    value += [f"{charge:.0f}%"] if charge is not None else []
    value += [f"{runtime // 60:.0f} min"] if runtime is not None else []
    value += [f"load {load:.0f}%"] if load is not None else []
    return (
        0,
        f"UPS {_str(u.get('name'), 16)}",
        "  ".join(value),
        "ok" if str(u.get("status", "")).startswith("OL") else "warn",
        None,
    )


class LabPage(Page):
    """draw(lab, now) repaints the lines of the shown screen that changed and returns the flushed band; scroll(lab,
    step) moves step screens down (up when negative), within the first and the last."""

    def reset(self):
        self.drawn, self.top = {}, 0

    def scroll(self, lab, step):
        self.top = min(max(self.top + step, 0), len(lab.screens) - 1)

    def draw(self, lab, now):
        self.top = min(self.top, len(lab.screens) - 1)
        title, big, rows = lab.screens[self.top]
        y0 = HEAD_H + 4 + (BIG_H if big else 0)
        ys = []
        if self.drawn.get("screen") != (self.top, title, big is not None):  # another screen: clear and send it all
            self.drawn = {"screen": (self.top, title, big is not None)}
            self.s.fill(0, 0, W, H, self.paper)
            ys = [0, H]
        bands = [(0, HEAD_H, (lab.state, title, lab.host, self.top, len(lab.screens)), self._head)]
        if big:
            bands.append((HEAD_H, y0, big, self._big))
        for i in range((H - y0) // ROW_H):
            y = y0 + i * ROW_H
            bands.append((y, y + ROW_H, rows[i] if i < len(rows) else None, self._row))
        for y, end, key, paint in bands:
            if self.drawn.get(y, ()) != key:  # () is never a band's key: a new screen paints every band
                self.s.fill(0, y, W, end - y, self.paper)
                paint(y, key)
                self.drawn[y] = key
                ys += [y, end]
        if not ys:
            return []
        y0, y1 = min(ys), max(ys)
        self.s.flush(y0, y1)
        return [(y0, y1)]

    def _head(self, y, key):
        state, title, host, top, n = key
        s, f = self.s, self.small
        self._badge(8, 4, title, f, self.gold if state == "ok" else self.ink)
        x = 8 + (len(title) + 1) * f.w + 8
        where = (("▲" if top else " ") + f"{top + 1}/{n}" + ("▼" if top < n - 1 else " ")) if n > 1 else ""
        room = (W - 8 - len(where) * f.w - 8 - x) // f.w
        s.text(x, 5, host[:room], f, self.ink, self.paper)
        s.text(W - 8 - len(where) * f.w, 5, where, f, self.gold, self.paper)
        self._dots(0, HEAD_H - 2, W, 1)

    def _big(self, y, big):
        s, col = self.s, W // len(big)
        for k, (label, value, share) in enumerate(big):
            x = k * col + 8
            s.text(x, y + 4, label, self.tiny, self.ink, self.paper)
            s.text(x, y + 18, value, self.big, self.gold, self.paper)
            self._dots(x, y + 46, col - 16, 4)
            if share is not None:
                s.fill(x, y + 46, round((col - 16) * share), 4, self.gold)

    def _row(self, y, row):
        if row is None:
            return
        indent, label, value, mark, share = row
        s, f = self.s, self.small
        hot = mark in ("crit", "head")
        if mark in ("ok", "off"):
            self._box(6, y + 6, 7, 7, self.ink, 1)
            if mark == "off":
                self._dots(8, y + 8, 3, 3)
        elif mark in ("info", "warn", "crit"):
            s.fill(6, y + 6, 7, 7, self.ink if mark == "info" else self.gold)
        lx = 20 + indent * 12
        room = (W - 8 - lx) // f.w
        value = value[: room - min(len(label), room // 2) - 1]  # a short label leaves its room to the value
        vx = W - 8 - len(value) * f.w
        s.text(vx, y + 1, value, f, self.gold if hot else self.ink, self.paper)
        s.text(lx, y + 1, label[: max(0, (vx - 8 - lx) // f.w)], f, self.gold if hot else self.ink, self.paper)
        if share is not None:
            self._dots(lx, y + ROW_H - 2, vx - 8 - lx, 2)
            s.fill(lx, y + ROW_H - 2, round((vx - 8 - lx) * min(max(share, 0), 1)), 2, self.gold)
