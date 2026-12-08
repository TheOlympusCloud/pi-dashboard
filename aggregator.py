#!/usr/bin/env python3
"""Aggregator for the Pi dashboard: polls the sources and serves them as one JSON document (README: JSON contract).

Multica: runs the `multica` CLI, authenticated by MULTICA_TOKEN, MULTICA_SERVER_URL and MULTICA_WORKSPACE_ID in
this process's environment, and only ever reads (agent list, agent tasks, issue get). Of what the CLI returns, only
each agent's name and status, the identifier and title of the issue it runs and of the last one it finished, the
times of both, and counts of its runs are served; instructions, MCP config, run results, errors, comments and
everything else stay in this process. Point it at another Multica instance with those three variables.

Pages that have no source yet (Lab, Printer) come from the static file in AGG_STATIC.
"""

import datetime
import http.server
import json
import os
import re
import shlex
import subprocess
import threading
import time

MAX_TITLE = 200
ISSUE_TTL = 600  # seconds an issue's identifier and title are reused before they are read again
RUNS_PAGE, RUNS_PAGES = 200, 5  # the CLI's largest page; a day of up to 1000 runs per agent is counted
STALE_POLLS = 3  # failed polls in a row after which the last known agents are served as unknown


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


def document(static, agents):
    """The static pages with the live Agents page in place of a static one of that title, or appended."""
    pages = [agents if p.get("title") == agents["title"] else p for p in static]
    return {"pages": pages if agents in pages else [*pages, agents]}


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
    feed["body"] = json.dumps(document(static, stale(page) if feed["failures"] >= STALE_POLLS else page)).encode()
    return error


def make_server(host, port, feed):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.split("?")[0] != "/dashboard.json":
                self.send_error(404)
                return
            body = feed["body"]
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return http.server.ThreadingHTTPServer((host, port), Handler)


def main():
    cmd = shlex.split(os.environ.get("AGG_MULTICA", "multica"))
    poll = float(os.environ.get("AGG_POLL", "30"))
    host, _, port = os.environ.get("AGG_LISTEN", "0.0.0.0:8080").rpartition(":")
    static = []
    if os.environ.get("AGG_STATIC"):
        with open(os.environ["AGG_STATIC"], encoding="utf-8") as f:
            static = json.load(f)["pages"]
    feed = {"body": json.dumps(document(static, {"title": "Agents", "agents": []})).encode()}

    def poll_forever():
        failing = None
        while True:
            e = refresh(feed, static, lambda *args: multica(cmd, *args))
            if (e is not None) != failing:
                failing = e is not None
                if e is None:
                    print("multica: ok", flush=True)
                else:  # stderr only: the CLI's stdout carries the full agent records
                    err = (getattr(e, "stderr", None) or b"").decode(errors="replace").strip()[:200]
                    print(f"multica: {type(e).__name__}: {e} {err}", flush=True)
            time.sleep(poll)

    threading.Thread(target=poll_forever, daemon=True).start()
    make_server(host, int(port), feed).serve_forever()


if __name__ == "__main__":
    main()
