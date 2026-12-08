#!/usr/bin/env python3
"""Aggregator for the Pi dashboard: polls the sources and serves them as one JSON document (README: JSON contract).

Multica: runs the `multica` CLI, authenticated by MULTICA_TOKEN, MULTICA_SERVER_URL and MULTICA_WORKSPACE_ID in
this process's environment, and only ever reads (agent list, agent tasks, issue get). Of what the CLI returns, only
each agent's name and status, the identifier and title of the issue it runs and of the last one it finished, the
times of both, and counts of its runs are served; instructions, MCP config, run results, errors, comments and
everything else stay in this process. Point it at another Multica instance with those three variables.

Printer: with AGG_PRINTER_URL, the Printer page comes from Moonraker (Klipper, and AFC for the filament lanes), read
with GETs only. Its camera's snapshots are served to the Pi as halftone frames, GET /camera.pgm, while the Pi asks
for them; that needs Pillow, without it the page has no camera.

Spools: with AGG_SPOOLMAN_URL, a Spools page lists the spools Spoolman holds (not archived), read with GETs only.

Pages that have no live source (Lab, and Printer without AGG_PRINTER_URL) come from the static file in AGG_STATIC.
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
MAX_SNAPSHOT = 2 << 20  # bytes of one camera snapshot
BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]  # the Agents art's 4x4 ordered dither
MAX_SPOOLS = 100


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
        live += [feed[k] for k in ("printer", "spools") if k in feed]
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


def http_get(url, timeout=5, limit=MAX_BODY):
    """The body of a GET on url; raises unless the reply is a 200 of at most limit bytes."""
    parts = urllib.parse.urlsplit(url)
    kind = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = kind(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("GET", (parts.path or "/") + (f"?{parts.query}" if parts.query else ""))
        reply = conn.getresponse()
        body = reply.read(limit + 1)
    finally:
        conn.close()
    if reply.status != 200 or len(body) > limit:
        raise OSError(f"GET {parts.path}: HTTP {reply.status}" + (" (too large)" if len(body) > limit else ""))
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


def _text(v, limit):
    return "" if v is None else str(v)[:limit]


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
            page["camera"] = "camera.pgm"
    elif not page and ("printer" not in feed or feed["printer_failures"] >= PRINTER_STALE_POLLS):
        page = {"state": "offline"}
        if camera is not None:
            camera.url = None
    if page:
        feed["printer"] = {"title": "Printer", "printer": page}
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


@functools.lru_cache(maxsize=2)
def _screen(w, h):
    """The ordered dither's thresholds over a w x h area, as a Pillow image."""
    from PIL import Image

    img = Image.new("L", (w, h))
    img.putdata([(BAYER[y % 4][x % 4] * 2 + 1) * 8 for y in range(h) for x in range(w)])
    return img


def halftone(jpeg, size=CAMERA):
    """A JPEG snapshot -> binary PGM of size: grey, equalised (the chamber is dark), then the 4x4 ordered dither
    of the Agents art. A byte a pixel, 1 ink (the light colour) or 0 paper, so the Pi colours a line with two
    bytes.translate calls instead of a Python loop (23 ms a frame on the B+)."""
    from PIL import Image, ImageChops, ImageOps  # only the camera needs Pillow

    img = Image.open(io.BytesIO(jpeg))
    if img.width * img.height > 4096 * 4096:
        raise ValueError(f"snapshot of {img.width}x{img.height} is too large")
    img.draft("L", size)  # libjpeg decodes at 1/2, 1/4 or 1/8 straight to grey: a quarter of the full decode's CPU
    # nearest: 2 ms instead of bilinear's 13 on the B+, and the same picture once dithered
    grey = ImageOps.equalize(img.convert("L").resize(size, Image.NEAREST))
    ink = ImageChops.subtract(grey, _screen(*size)).point(lambda v: 1 if v else 0)
    return b"P5\n%d %d\n1\n" % size + ink.tobytes()


class Camera:
    """The printer's camera as halftone frames for the Pi, grabbed only while the Pi asks for them.

    frame() answers the Pi: the last frame while it is fresh, and it asks for the next one; grab(), on the camera's
    own thread, takes a snapshot when one was asked for. So the Pi gets a frame at once, the frame rate follows its
    requests, and the camera costs nothing while the Printer page is not shown. url is the snapshot URL, None
    while unknown.
    """

    def __init__(self):
        self.url, self.error, self.clock = None, None, time.monotonic
        self.wanted, self.last = threading.Event(), (-math.inf, None)

    def frame(self):
        self.wanted.set()
        at, pgm = self.last
        return pgm if self.clock() - at <= CAMERA_FRESH else None

    def grab(self):
        """Takes one snapshot if one was asked for since the last; returns whether it did."""
        if not self.wanted.is_set():
            return False
        self.wanted.clear()
        url, pgm, self.error = self.url, None, None
        try:
            pgm = halftone(http_get(url, 3, MAX_SNAPSHOT)) if url else None
        except Exception as e:  # noqa: BLE001 - no frame rather than an old one
            self.error = e
        self.last = (self.clock(), pgm)
        return True

    def run(self):
        failing = None
        while True:
            self.wanted.wait()
            self.grab()
            if (self.error is not None) != failing:
                failing = self.error is not None
                print(f"camera: {type(self.error).__name__}: {self.error}" if failing else "camera: ok", flush=True)


def make_server(host, port, feed):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            path, camera = self.path.split("?")[0], feed.get("camera")
            if path == "/dashboard.json":
                body, kind = feed["body"], "application/json"
            elif path == "/camera.pgm" and camera:
                body, kind = camera.frame(), "image/x-portable-graymap"
                if body is None:
                    self.send_error(503)  # no fresh frame yet: one is being grabbed
                    return
            else:
                self.send_error(404)
                return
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
    spools = os.environ.get("AGG_SPOOLMAN_URL")
    if spools:
        feed["spools"] = {"title": "Spools", "spoolman": {"state": "offline"}}
    publish(feed, static)

    def poll_forever(name, step, every):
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
            time.sleep(every)

    threading.Thread(
        target=poll_forever, args=("multica", lambda: refresh(feed, static, run), poll), daemon=True
    ).start()
    if printer:
        step = functools.partial(printer_refresh, feed, static, get, printer, camera)
        every = float(os.environ.get("AGG_PRINTER_POLL", "5"))
        threading.Thread(target=poll_forever, args=("printer", step, every), daemon=True).start()
    if spools:
        step = functools.partial(spools_refresh, feed, static, spoolman(spools))
        every = float(os.environ.get("AGG_SPOOLMAN_POLL", "60"))
        threading.Thread(target=poll_forever, args=("spoolman", step, every), daemon=True).start()
    make_server(host, int(port), feed).serve_forever()


if __name__ == "__main__":
    main()
