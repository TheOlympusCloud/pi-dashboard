#!/usr/bin/env python3
"""Aggregator for the Pi dashboard: polls the sources and serves them as one JSON document (README: JSON contract).

Multica: runs the `multica` CLI, authenticated by MULTICA_TOKEN, MULTICA_SERVER_URL and MULTICA_WORKSPACE_ID in
this process's environment, and only ever reads (agent list, agent tasks, issue get). Of what the CLI returns, only
each agent's name and status, the identifier and title of the issue it runs and of the last one it finished, the
times of both, and counts of its runs are served; instructions, MCP config, run results, errors, comments and
everything else stay in this process. Point it at another Multica instance with those three variables.

Printer: with AGG_PRINTER_URL, the Printer page comes from Moonraker (Klipper, and AFC for the filament lanes), read
with GETs only. Its camera's snapshots are served to the Pi in colour, GET /camera.rgb565, while the Pi asks for
them; that needs Pillow, without it the page has no camera.

Spools: with AGG_SPOOLMAN_URL, a Spools page lists the spools Spoolman holds (not archived), read with GETs only.

Mining: with AGG_POOL_URL and AGG_POOL_WALLET, a Mining page shows the wallet's rigs, balance and earnings from a
luckypool.io pool, with the pool's and the network's figures; read with GETs only, without login.

Music: with AGG_MUSIC_URL and MUSIC_TOKEN, a Music page shows what plays on hades, read from the music bridge there
(music_bridge.py), with its picture dithered for the Pi (GET /cover.rgb565, needs Pillow). It is read every
AGG_MUSIC_POLL seconds, and at once while the Pi asks for GET /music.json. The Pi's commands (POST /music/previous,
/music/play-pause, /music/next, /music/seek?to=<s>) are passed on to the bridge; they are the only requests this
process sends that change something.

Camera: with AGG_CAMERA_URL, a Camera page shows a Thingino camera live: its 640x360 stream's snapshots, read with
the API key in CAMERA_KEY as Thingino's token parameter, are served to the Pi in colour, GET /frame.rgb565, while the
Pi asks for them (needs Pillow). The page's state follows the last snapshot: live, offline, denied (the key refused),
or no login (no key).

Pages that have no live source (Printer without AGG_PRINTER_URL, Lab without AGG_PROXMENUX_URL) come from the static
file in AGG_STATIC.
"""

import contextlib
import datetime
import functools
import http.client
import http.server
import importlib.util
import io
import json
import math
import os
import re
import shlex
import subprocess
import threading
import time
import urllib.parse

MAX_TITLE = 200
ISSUE_TTL = 600  # seconds an issue's identifier and title are reused before they are read again


def runs_page(value):
    """AGG_RUNS_PAGE as a page size between 1 and 200 (the API's largest page); 200 when it is not a number."""
    try:
        return min(max(int(value), 1), 200)
    except (TypeError, ValueError):
        return 200


RUNS_PAGE = runs_page(os.environ.get("AGG_RUNS_PAGE"))
RUNS_PAGES = max(1, 1000 // RUNS_PAGE)  # a day of up to 1000 runs per agent is counted
MAX_BODY = 4 << 20  # bytes of one HTTP response
STALE_POLLS = 3  # failed polls in a row after which the last known agents are served as unknown
PRINTER_STALE_POLLS = 2  # failed printer polls in a row after which the printer is served as offline
PUBLISH = threading.Lock()  # the Multica and printer polls both rebuild the served document

# Moonraker's query: only the objects and fields the Printer page shows
PRINTER_QUERY = (
    "webhooks=state,state_message"
    "&print_stats=state,filename,print_duration,message,info"
    "&display_status=progress"
    "&extruder=temperature,target"
    "&heater_bed=temperature,target"
    "&temperature_sensor%20chamber=temperature"
    "&AFC=lanes,current_load"
)
LANE_FIELDS = "material,color,weight,filament_name,filament_status"
TEMPS = (("nozzle", "extruder"), ("bed", "heater_bed"), ("chamber", "temperature_sensor chamber"))
MAX_LANES = 8
CAMERA = (320, 180)  # the camera's area on the Pi's Printer page, in pixels
CAMERA_FRESH = 2.0  # seconds a camera frame is served as live
CAMERA_PAGE = (480, 270)  # the picture on the Pi's Camera page, in pixels
THINGINO_SNAPSHOT = "/x/ch1.jpg"  # a JPEG of Thingino's second stream, 640x360; needs a session or an API key
COVER, COVER_Y = (200, 200), 30  # the Music page's cover and its top row on the screen
MAX_COVER = 8 << 20  # bytes of one cover picture
MUSIC_STALE_POLLS = 2  # failed bridge reads in a row after which hades is served as offline
MUSIC_COMMANDS = ("previous", "play-pause", "next", "seek")
ENDLESS = 1e6  # s, about 11.5 days: a longer track is a live stream (Brave gives one a near-endless length)
MAX_SNAPSHOT = 2 << 20  # bytes of one camera snapshot
MAX_SPOOLS = 100
MINING_STALE_POLLS = 3  # failed pool polls in a row after which the Mining page is served as offline
WORKER_KEPT = 86400  # seconds after its last share that a worker the pool stopped listing is still served
MAX_WORKERS = 64
# ProxMenux Monitor reads: path -> (seconds between reads, 0: every poll; seconds a reply is kept while reads fail;
# the page's sections it feeds, dropped once it is older than that). /api/storage runs smartctl and upsc in
# /api/hardware/live is uncached, so they are read less often. Never /api/health/full without cached=1,
# /health/details or /health/status: they run ProxMenux's full audit.
LAB_READS = {
    "/api/system": (0, 0, ()),
    "/api/network": (0, 0, ()),
    "/api/vms": (0, 0, ()),
    "/api/hardware/live": (30, 90, ("temps", "fans", "ups")),
    "/api/health/full?cached=1": (0, 900, ("health", "summary", "checks", "alerts")),  # 503 for minutes after a restart
    "/api/proxmox-storage": (60, 180, ("storages",)),
    "/api/events?limit=30": (60, 180, ("tasks",)),
    "/api/notifications/history?limit=10": (60, 180, ("notes",)),
    "/api/storage": (300, 900, ("disks", "pools")),
}
LAB_NEEDED = ("/api/system", "/api/network", "/api/vms")  # without these there is no page; the rest may fail
HEALTH_CATEGORIES = ("services", "storage", "disks", "vms", "network", "cpu", "memory", "logs", "updates", "security")


class MulticaHTTP:
    """Reads Multica's HTTP API directly with the standard library, for a host without the CLI (such as the Pi).

    Called like the CLI (run("agent", "list"), run("agent", "tasks", id, "--limit", n, ...), run("issue", "get",
    id)), so agents_page works with either, and only those three reads exist. It makes the requests the CLI makes:
    a Bearer token, the workspace as a header, and for runs the next page's cursor from X-Agent-Tasks-Next-Cursor.
    Responses are decoded as the CLI decodes them: the lists bare, the issue an object; anything else is an error,
    never a silently empty list. One connection is kept alive between polls, so a poll costs one TLS handshake at
    most.
    """

    def __init__(self, url, token, workspace, timeout=20):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("MULTICA_SERVER_URL must be http(s)://host[:port]")
        if not token or any(c in token + workspace for c in "\r\n"):  # http.client would echo the header
            raise ValueError("MULTICA_TOKEN must be set, and it and MULTICA_WORKSPACE_ID be one line each")
        self.parts, self.workspace, self.timeout, self.conn = parts, workspace, timeout, None
        self.headers = {
            "Authorization": f"Bearer {token}",
            "X-Workspace-ID": workspace,
            "Accept": "application/json",
            "User-Agent": "pi-dashboard-aggregator",
        }

    def __call__(self, *args):
        if args[:2] == ("agent", "list"):
            return self.get("/api/agents", {"workspace_id": self.workspace})
        if args[:2] == ("agent", "tasks") and len(args) >= 3:
            opts = dict(zip(args[3::2], args[4::2]))
            query = {"limit": opts.get("--limit", str(RUNS_PAGE))} | (
                {"before": opts["--before"]} if "--before" in opts else {}
            )
            return self.get(f"/api/agents/{urllib.parse.quote(args[2], safe='')}/tasks", query)
        if args[:2] == ("issue", "get") and len(args) == 3:
            return self.get(f"/api/issues/{urllib.parse.quote(args[2], safe='')}")
        raise ValueError(f"not a read the aggregator makes: {' '.join(args[:2])}")

    def get(self, path, query=None):
        target = self.parts.path.rstrip("/") + path + (f"?{urllib.parse.urlencode(query)}" if query else "")
        for attempt in (1, 2):  # a kept-alive connection the server has closed gets one more try
            if self.conn is None:
                kind = http.client.HTTPSConnection if self.parts.scheme == "https" else http.client.HTTPConnection
                self.conn = kind(self.parts.hostname, self.parts.port, timeout=self.timeout)
            try:
                self.conn.request("GET", target, headers=self.headers)
                reply = self.conn.getresponse()
                body = reply.read(MAX_BODY + 1)
                break
            except (http.client.HTTPException, OSError):
                self.conn.close()
                self.conn = None
                if attempt == 2:
                    raise
        if reply.status != 200 or len(body) > MAX_BODY:
            self.conn.close()
            self.conn = None
            raise OSError(f"GET {path}: HTTP {reply.status}" + (" (too large)" if len(body) > MAX_BODY else ""))
        out = json.loads(body)
        listed = path.endswith(("/agents", "/tasks"))
        if not isinstance(out, list if listed else dict):
            raise ValueError(f"GET {path}: expected a JSON {'list' if listed else 'object'}")  # noqa: TRY004 - bad data
        if listed:
            out = Page(out)
            out.cursor = reply.getheader("X-Agent-Tasks-Next-Cursor") or None  # "time|id", passed back as before=
        return out


class Page(list):
    """A list from the CLI; cursor is the --before value of the next page, None on the last one."""

    cursor = None


def multica(cmd, *args):
    """Runs one CLI read and returns its parsed JSON output (a Page for lists)."""
    done = subprocess.run([*cmd, *args, "--output", "json"], capture_output=True, timeout=30, check=True)
    out = json.loads(done.stdout)
    if isinstance(out, list):
        out = Page(out)
        more = re.search(rb'--before "([^"]+)"', done.stderr)  # "More runs available; use --before ..."
        out.cursor = more.group(1).decode() if more else None
    return out


def epoch(stamp):
    """ISO 8601 time from the CLI -> Unix seconds; 0 when missing."""
    return int(datetime.datetime.fromisoformat(stamp).timestamp()) if stamp else 0


def agents_page(run, cache, now, midnight):
    """The Agents page from run(*cli_args) -> parsed JSON; builds every field by hand, so nothing else can leak.

    Per agent: name and status; for a working agent the issue it runs and since when; runs finished and failed
    since midnight and runs waiting; the last issue it finished and when. Issue identifiers and titles are kept
    in cache (issue id -> (fetched, identifier, title)) for ISSUE_TTL seconds.
    """

    def issue(issue_id):
        hit = cache.get(issue_id)
        if not hit or now - hit[0] > ISSUE_TTL:
            got = run("issue", "get", issue_id)
            hit = cache[issue_id] = (now, str(got["identifier"]), str(got["title"])[:MAX_TITLE])
        return hit[1:]

    def runs(agent_id):
        """The agent's runs, newest first, back past midnight (or RUNS_PAGES pages)."""
        tasks, before = [], ()
        for _ in range(RUNS_PAGES):
            page = run("agent", "tasks", agent_id, "--limit", str(RUNS_PAGE), *before)
            tasks += page
            cursor = getattr(page, "cursor", None)
            if not cursor or not page or epoch(page[-1].get("created_at")) < midnight:
                break
            before = ("--before", cursor)
        return tasks

    agents = []
    for agent in run("agent", "list"):
        if agent.get("archived_at"):
            continue
        out = {"name": str(agent["name"]), "status": str(agent["status"])}
        tasks = runs(agent["id"])
        running = [t for t in tasks if t.get("status") == "running" and t.get("issue_id")]  # chat runs have none
        if out["status"] == "working" and running:
            current = max(running, key=lambda t: epoch(t.get("started_at")))
            out["issue"], out["title"] = issue(current["issue_id"])
            out["since"] = epoch(current.get("started_at"))
        ended = [t for t in tasks if epoch(t.get("completed_at")) >= midnight]
        out["done"] = sum(t.get("status") == "completed" for t in ended)
        out["failed"] = sum(t.get("status") == "failed" for t in ended)
        out["queued"] = sum(t.get("status") not in ("running", "completed", "failed", "cancelled") for t in tasks)
        finished = [t for t in tasks if t.get("status") == "completed" and t.get("issue_id")]
        if finished:
            last = max(finished, key=lambda t: epoch(t.get("completed_at")))
            out["last"], out["last_title"] = issue(last["issue_id"])
            out["last_at"] = epoch(last.get("completed_at"))
        agents.append(out)
    if len(cache) > 500:
        cache.clear()
    return {"title": "Agents", "agents": agents}


def document(static, *live):
    """The static pages with each live page in place of a static one of its title, or appended."""
    unplaced = {p["title"]: p for p in live}
    pages = [unplaced.pop(p.get("title"), p) for p in static]
    return {"pages": [*pages, *unplaced.values()]}


def publish(feed, static):
    """Rebuilds feed["body"] from the latest live pages."""
    with PUBLISH:
        live = [feed.get("served", {"title": "Agents", "agents": []})]
        live += [feed[k] for k in ("printer", "spools", "lab", "mining", "music", "camera_page") if k in feed]
        feed["body"] = json.dumps(document(static, *live)).encode()


def stale(page):
    """The page with every agent's status unknown and no issue, which the Pi draws as blocked."""
    agents = [{"name": a["name"], "status": "unknown", "title": "no update from Multica"} for a in page["agents"]]
    return {"title": page["title"], "agents": agents}


def refresh(feed, static, run):
    """One poll: rebuilds feed["body"] and returns the error, if any.

    A brief outage keeps the last good agents; from the STALE_POLLS-th failed poll in a row they are served as
    unknown, so old work never looks live. Before the first good poll there are no agents, which the Pi draws as
    every agent unknown.
    """
    today = datetime.datetime.now().astimezone().replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        page = agents_page(run, feed.setdefault("issues", {}), time.time(), today.timestamp())
        feed["agents"], feed["failures"], error = page, 0, None
    except Exception as e:  # noqa: BLE001 - any failure only means the data is getting old
        feed["failures"], error = feed.get("failures", 0) + 1, e
    page = feed.get("agents", {"title": "Agents", "agents": []})
    feed["served"] = stale(page) if feed["failures"] >= STALE_POLLS else page
    publish(feed, static)
    return error


def http_get(url, timeout=5, limit=MAX_BODY, headers=None, method="GET"):
    """The body of a GET (or method) on url; raises unless the reply is a 200 of at most limit bytes."""
    parts = urllib.parse.urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = kind(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request(method, (parts.path or "/") + (f"?{parts.query}" if parts.query else ""), headers=headers or {})
        reply = conn.getresponse()
        body = reply.read(limit + 1)
    finally:
        conn.close()
    if reply.status in (401, 403):
        raise PermissionError(f"{method} {parts.path}: HTTP {reply.status}")
    if reply.status == 404:
        raise FileNotFoundError(f"{method} {parts.path}: HTTP 404")
    if reply.status != 200 or len(body) > limit:
        raise OSError(f"{method} {parts.path}: HTTP {reply.status}" + (" (too large)" if len(body) > limit else ""))
    return body


def moonraker(url):
    """get(path) -> the "result" object of a GET on the Moonraker at url. Only ever GETs, so nothing is changed."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("AGG_PRINTER_URL must be http(s)://host[:port]")

    def get(path):
        out = json.loads(http_get(url.rstrip("/") + path)).get("result")
        if not isinstance(out, dict):
            raise ValueError(f"GET {path}: no result object")  # noqa: TRY004 - bad data, like the agents' reads
        return out

    return get


def _number(v):
    """A finite number from the printer, else None."""
    ok = isinstance(v, int | float) and not isinstance(v, bool) and math.isfinite(v)
    return v if ok else None


EMOJI = re.compile("[\u200d\u2600-\u27bf\ufe0f\U0001f000-\U0001faff]")  # the Pi's console fonts have none


def _text(v, limit):
    return "" if v is None else EMOJI.sub("", str(v)).strip()[:limit]


def printer_page(get):
    """The Printer page from Moonraker, read with get(path); builds every field by hand, so nothing else leaks.

    The state; for a job its file, progress, time printing, time left and layer; the nozzle, bed and chamber
    temperatures; and the filament lanes AFC reports (a CANVAS): material, colour, grams left, filament name,
    status and which one is loaded.
    """
    status = get(f"/printer/objects/query?{PRINTER_QUERY}")["status"]
    hooks, job = status.get("webhooks") or {}, status.get("print_stats") or {}
    out = {"state": _text(job.get("state"), 16)}
    if hooks.get("state") != "ready":  # Klipper is starting, shut down or in error: say so, with its reason
        out = {"state": "starting" if hooks.get("state") == "startup" else "error"}
        out["message"] = _text(hooks.get("state_message"), MAX_TITLE)
    elif job.get("message"):
        out["message"] = _text(job["message"], MAX_TITLE)
    if job.get("filename") and job.get("state") != "standby":
        out["file"] = os.path.splitext(os.path.basename(str(job["filename"])))[0][:MAX_TITLE]
        progress = _number((status.get("display_status") or {}).get("progress"))
        elapsed = _number(job.get("print_duration"))
        if progress is not None:
            out["progress"] = progress = round(min(max(progress, 0.0), 1.0), 4)
        if elapsed is not None:
            out["elapsed"] = elapsed = int(max(elapsed, 0))
            if progress and progress < 1 and elapsed:  # Fluidd's file estimate: time so far over share done
                out["left"] = int(elapsed / progress - elapsed)
        info = job.get("info") or {}
        layers = _number(info.get("total_layer"))
        if layers and layers > 0:
            out["layer"], out["layers"] = int(_number(info.get("current_layer")) or 0), int(layers)
    out["temps"] = []
    for name, key in TEMPS:
        if isinstance(status.get(key), dict):
            temp = {"name": name}
            for field, label in (("temperature", "now"), ("target", "target")):
                if (v := _number(status[key].get(field))) is not None:
                    temp[label] = round(v)
            out["temps"].append(temp)
    afc = status.get("AFC") or {}
    names = [str(n) for n in afc.get("lanes") or []][:MAX_LANES]
    out["lanes"] = []
    if names:
        query = "&".join(f"AFC_lane%20{urllib.parse.quote(n, safe='')}={LANE_FIELDS}" for n in names)
        got = get(f"/printer/objects/query?{query}")["status"]
        for n in names:
            raw = got.get(f"AFC_lane {n}") or {}
            lane = {"material": _text(raw.get("material"), 16)}
            if isinstance(raw.get("color"), str) and re.fullmatch(r"#[0-9A-Fa-f]{6}", raw["color"]):
                lane["color"] = raw["color"]
            if (grams := _number(raw.get("weight"))) is not None:
                lane["grams"] = max(round(grams), 0)
            lane["name"], lane["status"] = _text(raw.get("filament_name"), 40), _text(raw.get("filament_status"), 16)
            if n == afc.get("current_load"):
                lane["loaded"] = True
            out["lanes"].append(lane)
    return out


def snapshot_url(get, url):
    """The snapshot URL of the printer's first enabled webcam, as Moonraker lists it; None without one."""
    for cam in get("/server/webcams/list").get("webcams") or []:
        if isinstance(cam, dict) and cam.get("enabled", True) and cam.get("snapshot_url"):
            return urllib.parse.urljoin(url.rstrip("/") + "/", str(cam["snapshot_url"]))
    return None


def printer_refresh(feed, static, get, url, camera):
    """One printer poll: rebuilds the Printer page and returns the error, if any.

    A single failed poll keeps the page (one read in ten can time out); from the PRINTER_STALE_POLLS-th in a row
    the printer is served as offline and nothing else, so old values never look live for long. The camera's
    snapshot URL is looked up again once the printer is back; a failed lookup only leaves the page without it.
    """
    try:
        page, error = printer_page(get), None
    except Exception as e:  # noqa: BLE001 - any failure means the printer is out of reach
        page, error = None, e
    feed["printer_failures"] = 0 if page else feed.get("printer_failures", 0) + 1
    if page and camera is not None:
        try:
            camera.url = camera.url or snapshot_url(get, url)
        except Exception:  # noqa: BLE001 - looked up again next poll
            camera.url = None
        if camera.url:
            page["camera"] = "camera.rgb565"
    elif not page and ("printer" not in feed or feed["printer_failures"] >= PRINTER_STALE_POLLS):
        page = {"state": "offline"}
        if camera is not None:
            camera.url = None
    if page:
        feed["printer"] = {"title": "Printer", "printer": page}
    publish(feed, static)
    return error


def proxmenux(url, token):
    """get(path) -> the parsed JSON of a GET on ProxMenux Monitor at url, with token as a Bearer. Only ever GETs; a
    refused token raises PermissionError."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("AGG_PROXMENUX_URL must be http(s)://host[:port]")
    if not token or any(c in token for c in "\r\n"):  # http.client would echo the header
        raise ValueError("PROXMENUX_TOKEN must be one line")
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = []  # one kept-alive connection: a poll of several reads costs one TLS handshake at most (dear on the B+)

    def get(path):
        for attempt in (1, 2):  # a kept-alive connection the server has closed gets one more try
            if not conn:
                conn.append(kind(parts.hostname, parts.port, timeout=10))
            try:
                conn[0].request("GET", parts.path.rstrip("/") + path, headers=headers)
                reply = conn[0].getresponse()
                body = reply.read(MAX_BODY + 1)
                break
            except (http.client.HTTPException, OSError):
                conn.pop().close()
                if attempt == 2:
                    raise
        if reply.status in (401, 403):
            raise PermissionError(f"GET {path}: HTTP {reply.status}")
        if reply.status != 200 or len(body) > MAX_BODY:
            raise OSError(f"GET {path}: HTTP {reply.status}")
        return json.loads(body)

    return get


def _rates(cache, now, nics):
    """Interface name -> (rx, tx) in B/s from its byte counters since the last poll; absent on the first poll and
    when a counter went back (its guest restarted). ProxMenux's own rates stick at the last non-zero value."""
    last, cache["counters"], out = cache.get("counters", {}), {}, {}
    for nic in nics:
        name, rx, tx = str(nic.get("name")), _number(nic.get("bytes_recv")), _number(nic.get("bytes_sent"))
        if rx is None or tx is None:
            continue
        cache["counters"][name] = (now, rx, tx)
        then = last.get(name)
        if then and now > then[0] and rx >= then[1] and tx >= then[2]:
            out[name] = (round((rx - then[1]) / (now - then[0])), round((tx - then[2]) / (now - then[0])))
    return out


def _dicts(v, limit):
    return [x for x in v if isinstance(x, dict)][:limit] if isinstance(v, list) else []


def _when(stamp):
    """ProxMenux's local "2026-12-07T22:01:12" -> "12-07 22:01"."""
    return str(stamp or "")[5:16].replace("T", " ")


def _put(out, key, v, digits=None):
    """Sets out[key] to v rounded when v is a number."""
    if (v := _number(v)) is not None:
        out[key] = round(v, digits)


def lab_page(get, cache, now):
    """The Lab page's object from ProxMenux Monitor (README: Lab page), read with get(path); builds every field by
    hand, so nothing else leaks (addresses, serials, users, task ids stay here). Reads are spaced as LAB_READS says.
    A read the page needs raises when it fails (PermissionError for a refused token). Any other read that fails,
    refused included, keeps its last reply for a while, then its sections go: no data rather than old data."""
    data = {}
    for path, (period, keep, _) in LAB_READS.items():
        hit = cache.get(path)
        if now >= max(hit[0] + period if hit else 0, cache.get(f"retry {path}", 0)):
            try:
                hit = cache[path] = (now, get(path))
            except Exception:
                if path in LAB_NEEDED:
                    raise
                cache[f"retry {path}"] = now + period  # a failing read is not asked for more often than a working one
        if hit and now - hit[0] > keep:
            hit = cache.pop(path) and None
        data[path] = hit[1] if hit else None

    def obj(path):
        return data[path] if isinstance(data[path], dict) else {}

    system, net = obj("/api/system"), obj("/api/network")
    out = {
        "state": "ok",
        "host": _text(system.get("hostname"), 32),
        "version": _text(system.get("proxmox_version"), 16),
    }
    for key, field, digits in (("cpu", "cpu_usage", 1), ("mem", "memory_usage", 1), ("mem_used", "memory_used", 1)):
        _put(out, key, system.get(field), digits)
    _put(out, "mem_total", system.get("memory_total"), 1)
    out["load"] = [round(v, 2) for v in system.get("load_average") or [] if _number(v) is not None][:3]
    if _number(system.get("temperature")):
        out["temp"] = round(system["temperature"])
    if up := re.match(r"(?:(\d+) days?, )?(\d+):(\d+):(\d+)", str(system.get("uptime") or "")):
        d, h, m, s = (int(x or 0) for x in up.groups())
        out["uptime"] = ((d * 24 + h) * 60 + m) * 60 + s
    _put(out, "updates", system.get("available_updates"))
    health = obj("/api/health/full?cached=1").get("health") or {}
    if health.get("overall"):
        out["health"], out["summary"] = _text(health["overall"], 10), _text(health.get("summary"), 120)
    # the network tree: bridge (and its uplink) -> guests, with their rates
    kinds = ("physical_interfaces", "bridge_interfaces", "bond_interfaces", "vm_lxc_interfaces")
    rates = _rates(cache, now, [n for k in kinds for n in _dicts(net.get(k), 64)])
    speed = {str(n.get("name")): n.get("speed") for n in _dicts(net.get("physical_interfaces"), 16)}
    out["net"], by_name, per_guest = [], {}, {}
    for b in _dicts(net.get("bridge_interfaces"), 16):
        name, uplink = _text(b.get("name"), 16), _text(b.get("bridge_physical_interface"), 16)
        node = {"name": name, "uplink": uplink, "up": b.get("status") == "up", "guests": []}
        _put(node, "speed", speed.get(uplink))
        if r := rates.get(uplink) or rates.get(name):  # a bridge's own counters miss what its guests forward
            node["rx"], node["tx"] = r
        out["net"].append(by_name.setdefault(name, node))
    for g in _dicts(net.get("vm_lxc_interfaces"), 64):
        bridge = by_name.get(str(g.get("bridge_owner"))) or (out["net"][0] if out["net"] else None)
        if bridge is None or _number(g.get("vmid")) is None:
            continue
        vmid = int(g["vmid"])
        node = next((x for x in bridge["guests"] if x["id"] == vmid), None)
        if node is None:
            node = {
                "id": vmid,
                "name": _text(g.get("vm_name"), 24),
                "type": "ct" if g.get("vm_type") == "lxc" else "vm",
            }
            bridge["guests"].append(node)
        if (r := rates.get(str(g.get("name")))) is not None:  # a guest with several NICs: their sum
            node["rx"], node["tx"] = node.get("rx", 0) + r[0], node.get("tx", 0) + r[1]
            total = per_guest.setdefault(vmid, [0, 0])
            total[0], total[1] = total[0] + r[0], total[1] + r[1]
    for bridge in out["net"]:
        bridge["guests"].sort(key=lambda x: x["id"])
    out["guests"] = []
    for v in _dicts(data["/api/vms"], 64):
        if _number(v.get("vmid")) is None:
            continue
        one = {"id": int(v["vmid"]), "name": _text(v.get("name"), 24), "type": "ct" if v.get("type") == "lxc" else "vm"}
        one["status"] = _text(v.get("status"), 12)
        if (cpu := _number(v.get("cpu"))) is not None:
            one["cpu"] = round(cpu * 100, 1)  # ProxMenux: a fraction of the guest's vCPUs
        _put(one, "mem", v.get("mem"))
        _put(one, "maxmem", v.get("maxmem"))
        if one["id"] in per_guest:
            one["rx"], one["tx"] = per_guest[one["id"]]
        out["guests"].append(one)
    out["guests"].sort(key=lambda x: x["id"])
    # storage and sensors
    storage = obj("/api/storage")
    out["disks"] = []
    for dsk in _dicts(storage.get("disks"), 24):
        one = {
            k: _text(dsk.get(f), n)
            for k, f, n in (
                ("name", "name", 16),
                ("model", "model", 32),
                ("health", "health", 10),
                ("smart", "smart_status", 10),
            )
        }
        if _number(dsk.get("temperature")):
            one["temp"] = round(dsk["temperature"])
        wear = _number(dsk.get("percentage_used"))
        if wear is None and _number(dsk.get("ssd_life_left")) is not None:
            wear = 100 - dsk["ssd_life_left"]
        _put(one, "wear", wear)
        _put(one, "hours", dsk.get("power_on_hours"))
        out["disks"].append(one)
    out["pools"] = []
    for pool in _dicts(storage.get("zfs_pools"), 8):
        one = {"name": _text(pool.get("name"), 16), "health": _text(pool.get("health"), 10)}
        _put(one, "cap", pool.get("capacity"))
        _put(one, "frag", pool.get("fragmentation"))
        out["pools"].append(one)
    out["storages"] = []
    for st in _dicts(obj("/api/proxmox-storage").get("storage"), 16):
        one = {k: _text(st.get(k), 16) for k in ("name", "type", "status")}
        _put(one, "pct", st.get("percent"), 1)
        _put(one, "total", st.get("total"), 1)
        out["storages"].append(one)
    hw = obj("/api/hardware/live")
    out["temps"] = []
    for t in _dicts(hw.get("temperatures"), 48):  # every CPU core comes first: room for the disks after them
        one = {"name": _text(t.get("name"), 20)}
        _put(one, "now", t.get("current", t.get("value")))
        for key, field in (("high", "high"), ("crit", "critical")):
            if _number(t.get(field)):  # 0: not reported
                one[key] = round(t[field])
        out["temps"].append(one)
    out["fans"] = []
    for fan in _dicts(hw.get("fans"), 8):
        one = {"name": _text(fan.get("name"), 20)}
        _put(one, "rpm", fan.get("speed"))
        out["fans"].append(one)
    if ups := _dicts(hw.get("ups"), 1):
        out["ups"] = {"name": _text(ups[0].get("name"), 20), "status": _text(ups[0].get("status"), 16)}
        for key, field in (
            ("charge", "battery_charge_raw"),
            ("runtime", "time_left_seconds"),
            ("load", "load_percent_raw"),
        ):
            _put(out["ups"], key, ups[0].get(field))
    # alerts
    details = health.get("details") if isinstance(health.get("details"), dict) else {}
    out["checks"] = []
    for cat in HEALTH_CATEGORIES:
        if isinstance(details.get(cat), dict):
            one = {"name": cat, "status": _text(details[cat].get("status"), 10)}
            if details[cat].get("reason"):
                one["reason"] = _text(details[cat]["reason"], 80)
            out["checks"].append(one)
    errors = _dicts(obj("/api/health/full?cached=1").get("active_errors"), 20)
    out["alerts"] = [
        {
            "severity": _text(e.get("severity"), 10),
            "reason": _text(e.get("reason"), 120),
            "since": _when(e.get("first_seen")),
        }
        for e in errors
    ]
    out["tasks"] = [
        {
            "type": _text(e.get("type"), 16),
            "vmid": _text(e.get("vmid"), 8),
            "status": _text(e.get("status"), 80),
            "end": _when(e.get("endtime")),
        }
        for e in _dicts(obj("/api/events?limit=30").get("events"), 30)
        if e.get("status") != "OK" and e.get("endtime") != "Running"  # ProxMenux labels failed tasks "info"
    ][:10]
    out["notes"] = [
        {"severity": _text(n.get("severity"), 10), "title": _text(n.get("title"), 80), "sent": _when(n.get("sent_at"))}
        for n in _dicts(obj("/api/notifications/history?limit=10").get("history"), 10)
    ]
    for path, (_, _, sections) in LAB_READS.items():
        if data[path] is None:  # no reply, or one too old to show
            for key in sections:
                out.pop(key, None)
    return out


def lab_refresh(feed, static, get):
    """One ProxMenux poll: rebuilds the Lab page and returns the error, if any. Without a token (get is None) the
    page says so; a refused token and an unreachable monitor each have their own state, and nothing else."""
    try:
        page = (
            {"state": "no token"} if get is None else lab_page(get, feed.setdefault("lab_cache", {}), time.monotonic())
        )
        error = None
    except PermissionError as e:
        page, error = {"state": "denied"}, e
    except Exception as e:  # noqa: BLE001 - any other failure means the monitor is out of reach
        page, error = {"state": "offline"}, e
    feed["lab"] = {"title": "Lab", "proxmox": page}
    publish(feed, static)
    return error


def spoolman(url):
    """get() -> the spools Spoolman at url lists (not archived), as parsed JSON. Only ever GETs."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("AGG_SPOOLMAN_URL must be http(s)://host[:port]")

    def get():
        spools = json.loads(http_get(url.rstrip("/") + "/api/v1/spool"))
        if not isinstance(spools, list):
            raise ValueError("GET /api/v1/spool: expected a JSON list")  # noqa: TRY004 - bad data
        return spools

    return get


def spools_page(spools):
    """The Spools page's object from Spoolman's spools; builds every field by hand, so nothing else leaks.

    Per spool: material, vendor, filament name, colour (the first of several), grams left and grams when full,
    and for its details on the Pi: Spoolman's id, grams used, metres left, nozzle and bed temperatures, diameter,
    density, location and when it was last used. Sorted by material, then filament, so spools of one filament sit
    together, the emptiest first.
    """
    out = []
    for raw in spools:
        if not isinstance(raw, dict) or raw.get("archived"):
            continue
        filament = raw.get("filament") or {}
        one = {
            "material": _text(filament.get("material"), 16),
            "vendor": _text((filament.get("vendor") or {}).get("name"), 24),
            "name": _text(filament.get("name"), 40),
        }
        hexes = [str(filament.get("color_hex") or ""), *str(filament.get("multi_color_hexes") or "").split(",")]
        color = next((h[:6] for h in hexes if re.fullmatch(r"[0-9A-Fa-f]{6}(?:[0-9A-Fa-f]{2})?", h)), None)
        if color:
            one["color"] = f"#{color}"
        if (grams := _number(raw.get("remaining_weight"))) is not None:
            one["grams"] = max(round(grams), 0)
        full = _number(raw.get("initial_weight"))
        full = _number(filament.get("weight")) if full is None else full
        one["initial"] = max(round(full or 0), 0)
        whole = {
            "id": raw.get("id"),
            "used": raw.get("used_weight"),
            "length": (_number(raw.get("remaining_length")) or 0) / 1000 if "remaining_length" in raw else None,
            "nozzle": filament.get("settings_extruder_temp"),
            "bed": filament.get("settings_bed_temp"),
        }
        one |= {k: max(round(v), 0) for k, v in whole.items() if _number(v) is not None}
        one |= {k: round(v, 2) for k in ("diameter", "density") if (v := _number(filament.get(k))) is not None}
        if raw.get("location"):
            one["location"] = _text(raw["location"], 40)
        if isinstance(raw.get("last_used"), str):
            with contextlib.suppress(ValueError):
                one["last_used"] = epoch(raw["last_used"])
        out.append(one)
    out.sort(key=lambda s: (s["material"].lower(), s["vendor"].lower(), s["name"].lower(), s.get("grams", 0)))
    return {"state": "ok", "spools": out[:MAX_SPOOLS]}


def spools_refresh(feed, static, get):
    """One Spoolman poll: rebuilds the Spools page and returns the error, if any; unreachable, it is offline."""
    try:
        page, error = spools_page(get()), None
    except Exception as e:  # noqa: BLE001 - any failure means Spoolman is out of reach
        page, error = {"state": "offline"}, e
    feed["spools"] = {"title": "Spools", "spoolman": page}
    publish(feed, static)
    return error


def luckypool(url, wallet):
    """get() -> (the pool's stats, the wallet's stats) from the luckypool.io pool at url, as parsed JSON. Only GETs;
    a wallet the pool does not know is a FileNotFoundError."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("AGG_POOL_URL must be http(s)://host[:port]")
    if not re.fullmatch(r"[0-9A-Za-z+._-]{1,200}", wallet):
        raise ValueError("AGG_POOL_WALLET is not a wallet address")
    base, query = url.rstrip("/"), urllib.parse.urlencode({"address": wallet})

    def get():
        try:
            stats = json.loads(http_get(base + "/api/stats", timeout=15))
        except FileNotFoundError as e:  # a 404 here is the pool's, not an unknown wallet
            raise OSError(str(e)) from e
        mine = json.loads(http_get(f"{base}/api/stats_address?{query}", timeout=15))
        if not isinstance(stats, dict) or not isinstance(mine, dict) or not isinstance(mine.get("stats"), dict):
            raise ValueError("the pool replied without stats")  # noqa: TRY004 - bad data
        return stats, mine

    return get


def _dict(v):
    return v if isinstance(v, dict) else {}


def _num(v):
    """A finite number from the pool, which sends some as strings, else None."""
    if isinstance(v, str):
        with contextlib.suppress(ValueError):
            v = float(v) if any(c in v for c in ".eE") else int(v)
    return _number(v)


def _avg(v):
    """The pool's {"1h": H/s, "6h": ..., "24h": ...}, without what is not a number."""
    return {k: n for k in ("1h", "6h", "24h") if (n := _num(_dict(v).get(k))) is not None}


def _seconds(ms):
    return None if (v := _num(ms)) is None else int(v // 1000)


def mining_page(stats, mine, workers, now, name):
    """The Mining page's object from the luckypool.io pool's stats and the wallet's (README: Mining page); builds
    every field by hand, so neither the wallet nor any hash is served. Amounts are in coins, times in seconds.

    workers keeps the wallet's workers by name across polls: one the pool stops listing is still served, at 0 H/s
    and without averages, until WORKER_KEPT after its last share, so a stalled rig does not just vanish.
    """
    cfg, net, me = _dict(stats.get("config")), _dict(stats.get("network")), _dict(mine.get("stats"))
    pool = _dict(_dict(stats.get("stats")).get("pool"))
    unit = _num(cfg.get("coinUnits")) or 1e8

    def coins(v):
        return None if (n := _num(v)) is None else round(n / unit, 8)

    out = {"state": "ok", "coin": _text(cfg.get("symbol"), 8), "hashrate": _num(me.get("hashrate")) or 0}
    out["avg"] = _avg(me.get("hashrateAvg"))
    _put(out, "price", _num(_dict(stats.get("markets")).get("price")), 6)
    _put(out, "shares", _num(me.get("acceptedShares")))
    _put(out, "last_share", _seconds(me.get("lastShare")))
    balance = {"pending": "unlocked", "locked": "locked", "paid": "paid", "threshold": "paymentThreshold"}
    out["balance"] = {k: v for k, raw in balance.items() if (v := coins(me.get(raw))) is not None}
    out["earned"] = [
        {"period": _text(r.get("period"), 8), "blocks": _num(r.get("blocks")) or 0, "amount": coins(r.get("amount"))}
        for r in _dicts(mine.get("rewardStats"), 12)
        if coins(r.get("amount")) is not None
    ]
    charts = _dict(mine.get("charts")).get("hashrate")
    rows = charts if isinstance(charts, list) else []
    rows = [[_num(x) for x in r[:3]] for r in rows[-200:] if isinstance(r, list)]
    out["history"] = [r for r in rows if len(r) == 3 and None not in r]  # [time, H/s, workers]
    rows = stats.get("charts") if isinstance(stats.get("charts"), list) else []
    rows = [[_num(r[0]), _num(r[5])] for r in rows[-200:] if isinstance(r, list) and len(r) > 5]
    out["prices"] = [r for r in rows if None not in r]  # [time, price]
    payments = [str(p).split(":") for p in mine.get("payments") or []] if isinstance(mine.get("payments"), list) else []
    payments = [{"time": _seconds(p[0]), "amount": coins(p[-1])} for p in payments if len(p) == 3]  # ms:tx:amount
    out["payments"] = [p for p in payments if None not in p.values()][:20]
    out["rewards"] = []
    for r in _dicts(mine.get("rewards"), 30):
        one = {
            "height": _num(r.get("height")),
            "time": _seconds(r.get("timestamp")),
            "amount": coins(r.get("minerReward")),
        }
        if None not in one.values():
            out["rewards"].append(one)
    for w in _dicts(mine.get("workers"), MAX_WORKERS):
        if not (label := _text(w.get("name"), 32)):
            continue
        one = {"name": label, "hashrate": _num(w.get("hashrate")) or 0, "avg": _avg(w.get("hashrateAvg"))}
        for key, raw in (("last_share", "lastShare"), ("since", "firstConnect"), ("login", "loginTime")):
            _put(one, key, _seconds(w.get(raw)))
        for key, raw in (("agent", "minerAgent"), ("region", "region")):
            if text := _text(w.get(raw), 32):
                one[key] = text
        devices = w.get("minerDevices") if isinstance(w.get("minerDevices"), list) else []
        if devices := [t for x in devices if isinstance(x, str) and (t := _text(x, 40))][:16]:
            one["devices"] = devices
        workers[label] = one
    listed = {_text(w.get("name"), 32) for w in _dicts(mine.get("workers"), MAX_WORKERS)}
    for label, one in list(workers.items()):
        if label not in listed:
            if now - one.get("last_share", 0) > WORKER_KEPT:
                del workers[label]
            else:
                workers[label] = {**one, "hashrate": 0, "avg": {}}
    out["workers"] = [workers[k] for k in sorted(workers)][:MAX_WORKERS]
    out["pool"] = {"name": name}
    for key, raw in (("hashrate", "hashrate"), ("miners", "miners"), ("workers", "workers"), ("blocks", "blocksFound")):
        _put(out["pool"], key, _num(pool.get(raw)))
    _put(out["pool"], "last_block", _seconds(pool.get("lastBlockFound")))
    _put(out["pool"], "fee", _num(cfg.get("fee")), 2)
    if (hashes := _num(pool.get("roundHashes"))) is not None and _num(net.get("difficulty")):
        out["pool"]["effort"] = round(hashes / _num(net.get("difficulty")), 3)  # the round so far, 1 = one block's work
    out["network"] = {}
    for key, raw in (("height", "height"), ("difficulty", "difficulty"), ("hashrate", "hashrate")):
        _put(out["network"], key, _num(net.get(raw)))
    _put(out["network"], "reward", coins(net.get("reward")), 8)
    _put(out["network"], "block_time", _num(net.get("blockTime")), 1)
    return out


def mining_refresh(feed, static, get, name):
    """One pool poll: rebuilds the Mining page and returns the error, if any. Failed polls keep the page until the
    MINING_STALE_POLLS-th in a row, which serves it as offline; a wallet the pool does not know has its own state."""
    try:
        stats, mine = get()
        page, error = mining_page(stats, mine, feed.setdefault("workers", {}), time.time(), name), None
    except FileNotFoundError as e:
        page, error = {"state": "unknown wallet"}, e
    except Exception as e:  # noqa: BLE001 - any other failure means the pool is out of reach
        page, error = None, e
    feed["mining_failures"] = 0 if page else feed.get("mining_failures", 0) + 1
    if not page and ("mining" not in feed or feed["mining_failures"] >= MINING_STALE_POLLS):
        page = {"state": "offline"}
    if page:
        feed["mining"] = {"title": "Mining", "mining": page}
    publish(feed, static)
    return error


def colour_frame(jpeg, size=CAMERA):
    """A JPEG snapshot -> the camera area in colour, as the PiTFT takes it: RGB565, low byte first, so the Pi copies
    its lines to the screen as they are."""
    from PIL import Image  # only the camera and the Music page's cover need Pillow

    img = Image.open(io.BytesIO(jpeg), formats=("JPEG",))  # never WebP: see cover_frame
    if img.width * img.height > 4096 * 4096:
        raise ValueError(f"snapshot of {img.width}x{img.height} is too large")
    img.draft("RGB", size)  # libjpeg decodes at 1/2, 1/4 or 1/8 of the size: a quarter of the full decode's CPU
    return rgb565(*img.convert("RGB").resize(size, Image.NEAREST).split())  # 20 ms less than bilinear, same here


def rgb565(r, g, b):
    """Three channel images -> their pixels as the PiTFT takes them: RGB565, low byte first."""
    from PIL import Image, ImageChops

    # RGB565 is rrrrrggg gggbbbbb: its low byte holds the low 3 bits of green and blue, its high one red and the rest
    low = ImageChops.add(g.point(lambda v: (v >> 2 & 7) << 5), b.point(lambda v: v >> 3))
    high = ImageChops.add(r.point(lambda v: v >> 3 << 3), g.point(lambda v: v >> 5))
    return Image.merge("LA", (low, high)).tobytes()


BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))  # the house 4x4 ordered dither


@functools.cache
def _least(size, y0):
    """Two pictures of size, holding per pixel one less than the least channel value that dithers to level 1, and
    to level 2, of the three (0, 128, 255): level = floor(v / 255 * 2 + t), t = (BAYER + 0.5) / 16 at the pixel's
    screen position, for a picture whose top row is screen row y0 and whose left column is a multiple of 4."""
    from PIL import Image

    out = []
    for level in (1, 2):
        least = [
            [
                min(v for v in range(256) if math.floor(v / 255 * 2 + (BAYER[py][px] + 0.5) / 16) >= level) - 1
                for px in range(4)
            ]
            for py in range(4)
        ]
        img = Image.new("L", size)
        img.putdata([least[(y + y0) & 3][x & 3] for y in range(size[1]) for x in range(size[0])])
        out.append(img)
    return out


def cover_frame(data, size=COVER, y0=COVER_Y):
    """A cover picture -> the Music page's cover as the PiTFT takes it: scaled to fill size, cut at the centre, then
    each channel dithered on its own to three levels with the house pattern, in the screen's phase (README: Music)."""
    from PIL import Image, ImageChops, ImageOps

    # never WebP: Raspbian's libwebp needs a newer CPU than the Pi B+'s and kills the process (SIGILL)
    img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "GIF"))
    if img.width * img.height > 4096 * 4096:
        raise ValueError(f"cover of {img.width}x{img.height} is too large")
    img.draft("RGB", size)  # a JPEG decodes at the smallest 1/2^n that still fills size
    img = ImageOps.fit(img.convert("RGB"), size, Image.BICUBIC)
    one, two = _least(size, y0)
    return rgb565(
        *(
            ImageChops.add(  # 128 where the value reaches level 1, plus 127 where it reaches level 2
                ImageChops.subtract(band, one).point(lambda v: 128 if v else 0),
                ImageChops.subtract(band, two).point(lambda v: 127 if v else 0),
            )
            for band in img.split()
        )
    )


def music_bridge(url, token):
    """call(path, method="GET", limit=MAX_BODY) -> the body of a request to hades's music bridge at url, with token
    as a Bearer."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("AGG_MUSIC_URL must be http(s)://host[:port]")
    head = {"Authorization": f"Bearer {token}"}

    def call(path, method="GET", limit=MAX_BODY):
        return http_get(url.rstrip("/") + path, 3, limit, head, method)

    return call


def music_host(url):
    """The name the Music page gives the bridge's computer: its host name's first label (hades.local is hades), or its
    address."""
    host = urllib.parse.urlsplit(url).hostname or ""
    return host if re.fullmatch(r"[\d.]+|.*:.*", host) else host.split(".")[0]


def music_fields(raw, host):
    """The bridge's GET /now -> the Music page's fields, each built by hand; raises on a broken shape."""
    if raw.get("state") not in ("playing", "paused"):
        return {"state": "stopped", "host": host}
    out = {"state": raw["state"], "host": host}
    out |= {k: " ".join(_text(raw.get(k), MAX_TITLE).split()) for k in ("player", "title", "artist", "album")}
    out |= {
        k: None if _number(raw.get(k)) is None else round(min(max(raw[k], 0), 1e7), 3) for k in ("length", "position")
    }
    if out["length"] is not None and out["length"] >= ENDLESS:
        out["length"] = None  # a live stream: the page then shows no times and no bar to seek on
    return out | {k: raw.get(k) is True for k in ("can_previous", "can_next", "can_seek")}


class Music:
    """What plays on hades, read from its music bridge with call, for the Music page.

    page() is the page's object as of now, its position moved on while a track plays. ask() answers the Pi's
    GET /music.json with page() and asks for a fresh read, which the music thread makes at once. read() reads the
    bridge, and its picture when that changed: dithered here once, it is cover (RGB565) while it is the track's, and
    the page names it. command() passes the Pi's command on and takes the bridge's answer as a read.
    """

    def __init__(self, call, host, covers=True):
        self.call, self.host, self.covers, self.clock = call, host, covers, time.monotonic
        self.wanted, self.lock = threading.Event(), threading.Lock()
        self.fields, self.at, self.failures = {"state": "offline", "host": host}, 0.0, 0
        # covers_read names the pictures; it starts anywhere, so a restart never names a new one like an old one
        self.cover, self.cover_id, self.covers_read, self.missed = None, None, int.from_bytes(os.urandom(4)), None

    def page(self):
        with self.lock:
            out, at = dict(self.fields), self.at
        if out["state"] == "playing" and out["position"] is not None:
            out["position"] = round(min(out["position"] + self.clock() - at, out["length"] or 1e7), 3)
        return out

    def ask(self):
        self.wanted.set()
        return self.page()

    def read(self):
        self._take(json.loads(self.call("/now")))

    def failed(self):
        with self.lock:
            self.failures += 1
            if self.failures >= MUSIC_STALE_POLLS:
                self.fields = {"state": "offline", "host": self.host}

    def command(self, what, to=None):
        self._take(json.loads(self.call(f"/{what}" + (f"?to={to:.3f}" if what == "seek" else ""), "POST")))
        return self.page()

    def _take(self, raw):
        fields = music_fields(raw, self.host)
        want = str(raw["cover"])[:64] if fields["state"] != "stopped" and raw.get("cover") else None
        if want != self.cover_id:
            try:
                frame = cover_frame(self.call("/cover", limit=MAX_COVER)) if want and self.covers else None
            except Exception as e:  # noqa: BLE001 - the record shows meanwhile; tried again next read
                if self.missed != want:
                    print(f"music: no picture: {type(e).__name__}: {e}", flush=True)
                frame, self.missed, want = None, want, None  # not the last track's picture either
            with self.lock:
                self.cover, self.cover_id, self.covers_read = frame, want, self.covers_read + 1
        if self.cover is not None and want == self.cover_id:
            fields["cover"] = f"cover.rgb565?{self.covers_read}"
        with self.lock:
            self.fields, self.at, self.failures = fields, self.clock(), 0


def music_refresh(feed, static, music):
    """One read of the music bridge: rebuilds the Music page and returns the error, if any. A failed read keeps the
    page until the MUSIC_STALE_POLLS-th in a row, which serves hades as offline."""
    try:
        music.read()
        error = None
    except Exception as e:  # noqa: BLE001 - any failure means hades is out of reach
        music.failed()
        error = e
    feed["music"] = {"title": "Music", "music": music.page()}
    publish(feed, static)
    return error


class Camera:
    """A camera as frames for the Pi (the printer's, or the Camera page's), grabbed only while the Pi asks for them.

    frame() answers the Pi: the last frame while it is fresh, and it asks for the next one; grab(), on the camera's
    own thread, takes a snapshot when one was asked for. So the Pi gets a frame at once, the frame rate follows its
    requests, and the camera costs nothing while its page is not shown. url is the snapshot URL, None while unknown;
    size the frames' in pixels. reached tells whether the last snapshot was answered.
    """

    def __init__(self, size=CAMERA, label="camera"):
        self.url, self.size, self.label = None, size, label
        self.error, self.reached, self.clock = None, False, time.monotonic
        self.wanted, self.last = threading.Event(), (-math.inf, None)

    def frame(self):
        self.wanted.set()
        at, shot = self.last
        return shot if self.clock() - at <= CAMERA_FRESH else None

    def grab(self):
        """Takes one snapshot if one was asked for since the last; returns whether it did."""
        if not self.wanted.is_set():
            return False
        self.wanted.clear()
        url, shot, self.error, reached = self.url, None, None, False
        try:
            if url:
                snapshot = http_get(url, 3, MAX_SNAPSHOT)
                reached = True
                shot = colour_frame(snapshot, self.size)
        except Exception as e:  # noqa: BLE001 - no frame rather than an old one
            self.error = e
        self.last, self.reached = (self.clock(), shot), reached
        return True

    def run(self, grabbed=None):
        """Grabs a snapshot whenever one is asked for, then calls grabbed(), if given; logs each change between
        working and failing."""
        failing = None
        while True:
            self.wanted.wait()
            self.grab()
            if grabbed:
                grabbed()
            if (self.error is not None) != failing:
                failing = self.error is not None
                why = f"{type(self.error).__name__}: {self.error}" if failing else "ok"
                print(f"{self.label}: {why}", flush=True)


def camera_state(camera):
    """The Camera page's state after the last snapshot: no login without a key, denied when the camera refused the
    key, offline when it did not answer, else live (also before the first snapshot, and when a snapshot could not be
    decoded: the Pi then says the frames stopped)."""
    if not camera.url:
        return "no login"
    if camera.reached or camera.error is None:
        return "live"
    return "denied" if isinstance(camera.error, PermissionError) else "offline"


def thingino_url(url, key):
    """The snapshot URL of the Thingino camera at url with its API key, or None without a key. The key goes as the token
    parameter: Thingino takes an X-API-Key header too, but builds such as the studio's do not pass it on (401)."""
    return f"{url.rstrip('/')}{THINGINO_SNAPSHOT}?token={urllib.parse.quote(key, safe='')}" if key else None


def camera_refresh(feed, static, camera, name):
    """Rebuilds the Camera page, and publishes it only when it changed: called after every snapshot."""
    page = {"name": name, "state": camera_state(camera), "frame": "frame.rgb565"}
    if feed.get("camera_page", {}).get("camera") != page:
        feed["camera_page"] = {"title": "Camera", "camera": page}
        publish(feed, static)


def make_server(host, port, feed):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, music = self.path.split("?")[0], feed.get("music_bridge")
            camera = {"/camera.rgb565": feed.get("camera"), "/frame.rgb565": feed.get("camera_view")}.get(path)
            cover = music and music.cover
            if path == "/dashboard.json":
                body, kind = feed["body"], "application/json"
            elif camera:
                body, kind = camera.frame(), "application/octet-stream"
                if body is None:
                    self.send_error(503)  # no fresh frame yet: one is being grabbed
                    return
            elif path == "/music.json" and music:
                body, kind = json.dumps(music.ask()).encode(), "application/json"
            elif path == "/cover.rgb565" and cover:
                body, kind = cover, "application/octet-stream"
            else:
                self.send_error(404)
                return
            self._reply(body, kind)

        def do_POST(self):
            """A command for hades's player, passed on to its music bridge; answers with the Music page after it."""
            parts, music = urllib.parse.urlsplit(self.path), feed.get("music_bridge")
            what = parts.path.removeprefix("/music/")
            if not music or what == parts.path or what not in MUSIC_COMMANDS:
                self.send_error(404)
                return
            to = None
            if what == "seek":
                try:
                    to = float(urllib.parse.parse_qs(parts.query)["to"][0])
                except (KeyError, ValueError):
                    to = -1.0
                if not 0 <= to < 1e7:
                    self.send_error(400)
                    return
            try:
                body = json.dumps(music.command(what, to)).encode()
            except Exception as e:  # noqa: BLE001 - hades did not take it; the Pi shows what it last knew
                print(f"music: {what}: {type(e).__name__}: {e}", flush=True)
                self.send_error(502)
                return
            self._reply(body, "application/json")

        def _reply(self, body, kind):
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return http.server.ThreadingHTTPServer((host, port), Handler)


def main():
    cmd = shlex.split(os.environ.get("AGG_MULTICA", "multica"))
    if os.environ.get("AGG_SOURCE", "cli") == "http":  # no CLI on this host, the Pi for one: the API directly
        env = os.environ
        run = MulticaHTTP(env["MULTICA_SERVER_URL"], env["MULTICA_TOKEN"], env["MULTICA_WORKSPACE_ID"])
    else:

        def run(*args):
            return multica(cmd, *args)

    poll = float(os.environ.get("AGG_POLL", "30"))
    host, _, port = os.environ.get("AGG_LISTEN", "0.0.0.0:8080").rpartition(":")
    static = []
    if os.environ.get("AGG_STATIC"):
        with open(os.environ["AGG_STATIC"], encoding="utf-8") as f:
            static = json.load(f)["pages"]
    feed = {}
    printer = os.environ.get("AGG_PRINTER_URL")
    if printer:
        get, camera = moonraker(printer), None
        if importlib.util.find_spec("PIL"):
            feed["camera"] = camera = Camera()
            threading.Thread(target=camera.run, daemon=True).start()
        else:
            print("camera: off, Pillow is not installed", flush=True)
        feed["printer"] = {"title": "Printer", "printer": {"state": "offline"}}
    lab, lab_get = os.environ.get("AGG_PROXMENUX_URL"), None
    if lab:
        feed["lab"] = {"title": "Lab", "proxmox": {"state": "offline"}}
        if os.environ.get("PROXMENUX_TOKEN"):
            try:
                lab_get = proxmenux(lab, os.environ["PROXMENUX_TOKEN"])
            except ValueError as e:  # the page then asks for a token again, rather than the aggregator stopping
                print(f"proxmenux: {e}", flush=True)
    spools = os.environ.get("AGG_SPOOLMAN_URL")
    if spools:
        feed["spools"] = {"title": "Spools", "spoolman": {"state": "offline"}}
    pool, wallet = os.environ.get("AGG_POOL_URL"), os.environ.get("AGG_POOL_WALLET")
    if pool and wallet:
        mining = luckypool(pool, wallet)
        feed["mining"] = {"title": "Mining", "mining": {"state": "offline"}}
    music_url = os.environ.get("AGG_MUSIC_URL")
    if music_url:
        call = music_bridge(music_url, os.environ.get("MUSIC_TOKEN", ""))
        covers = importlib.util.find_spec("PIL") is not None
        feed["music_bridge"] = music = Music(call, music_host(music_url), covers)
        feed["music"] = {"title": "Music", "music": music.page()}
    view_url = os.environ.get("AGG_CAMERA_URL")
    if view_url:
        parts, key = urllib.parse.urlsplit(view_url), os.environ.get("CAMERA_KEY", "").strip()
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ValueError("AGG_CAMERA_URL must be http(s)://host[:port]")
        view = Camera(CAMERA_PAGE, "camera page")
        view.url = thingino_url(view_url, key)
        feed["camera_view"] = view
        grabbed = functools.partial(camera_refresh, feed, static, view, os.environ.get("AGG_CAMERA_NAME") or "camera")
        grabbed()
        if not key:
            print("camera page: no CAMERA_KEY, store one with camera-token.sh", flush=True)
        elif importlib.util.find_spec("PIL"):
            threading.Thread(target=view.run, args=(grabbed,), daemon=True).start()
        else:
            print("camera page: off, Pillow is not installed", flush=True)
    publish(feed, static)

    def poll_forever(name, step, every, sleep=time.sleep):
        failing = None
        while True:
            e = step()
            if (e is not None) != failing:
                failing = e is not None
                if e is None:
                    print(f"{name}: ok", flush=True)
                else:  # stderr only: the CLI's stdout carries the full agent records
                    err = (getattr(e, "stderr", None) or b"").decode(errors="replace").strip()[:200]
                    print(f"{name}: {type(e).__name__}: {e} {err}", flush=True)
            sleep(every)

    threading.Thread(
        target=poll_forever, args=("multica", lambda: refresh(feed, static, run), poll), daemon=True
    ).start()
    if printer:
        step = functools.partial(printer_refresh, feed, static, get, printer, camera)
        every = float(os.environ.get("AGG_PRINTER_POLL", "5"))
        threading.Thread(target=poll_forever, args=("printer", step, every), daemon=True).start()
    if lab:
        step = functools.partial(lab_refresh, feed, static, lab_get)
        every = float(os.environ.get("AGG_PROXMENUX_POLL", "10"))
        threading.Thread(target=poll_forever, args=("proxmenux", step, every), daemon=True).start()
    if spools:
        step = functools.partial(spools_refresh, feed, static, spoolman(spools))
        every = float(os.environ.get("AGG_SPOOLMAN_POLL", "60"))
        threading.Thread(target=poll_forever, args=("spoolman", step, every), daemon=True).start()
    if pool and wallet:
        step = functools.partial(mining_refresh, feed, static, mining, urllib.parse.urlsplit(pool).hostname)
        every = float(os.environ.get("AGG_POOL_POLL", "60"))
        threading.Thread(target=poll_forever, args=("pool", step, every), daemon=True).start()
    if music_url:

        def pause(seconds):  # the Pi asking for GET /music.json cuts the wait short
            music.wanted.wait(seconds)
            music.wanted.clear()

        step = functools.partial(music_refresh, feed, static, music)
        every = float(os.environ.get("AGG_MUSIC_POLL", "10"))
        threading.Thread(target=poll_forever, args=("music", step, every, pause), daemon=True).start()
    make_server(host, int(port), feed).serve_forever()


if __name__ == "__main__":
    main()
