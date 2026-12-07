#!/usr/bin/env python3
"""Aggregator for the Pi dashboard: polls the sources and serves them as one JSON document (README: JSON contract).

Multica: runs the `multica` CLI, authenticated by MULTICA_TOKEN, MULTICA_SERVER_URL and MULTICA_WORKSPACE_ID in
this process's environment, and only ever reads (agent list, agent tasks, issue get). Of what the CLI returns,
only each agent's name and status and its running issue's identifier and title are served; instructions,
MCP config, comments and everything else stay in this process.

Pages that have no source yet (Lab, Printer) come from the static file in AGG_STATIC.
"""

import http.server
import json
import os
import shlex
import subprocess
import threading
import time

MAX_TITLE = 200
STALE_POLLS = 3  # failed polls in a row after which the last known agents are served as unknown


def multica(cmd, *args):
    """Runs one CLI read and returns its parsed JSON output."""
    out = subprocess.run([*cmd, *args, "--output", "json"], capture_output=True, timeout=30, check=True).stdout
    return json.loads(out)


def agents_page(run):
    """The Agents page from run(*cli_args) -> parsed JSON; builds every field by hand, so nothing else can leak."""
    agents = []
    for agent in run("agent", "list"):
        if agent.get("archived_at"):
            continue
        out = {"name": str(agent["name"]), "status": str(agent["status"])}
        if out["status"] == "working":
            tasks = run("agent", "tasks", agent["id"], "--limit", "20")
            running = [t for t in tasks if t.get("status") == "running" and t.get("issue_id")]  # chat runs have none
            if running:
                issue = run("issue", "get", max(running, key=lambda t: t.get("started_at") or "")["issue_id"])
                out["issue"], out["title"] = str(issue["identifier"]), str(issue["title"])[:MAX_TITLE]
        agents.append(out)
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
    try:
        feed["agents"], feed["failures"], error = agents_page(run), 0, None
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
