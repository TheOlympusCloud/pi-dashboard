import datetime
import http.server
import json
import sys
import threading
import unittest

import aggregator as a
import dashboard as d

SECRET = "do-not-leak"
AGENTS = [
    {
        "id": "a1",
        "name": "Daedalus",
        "status": "working",
        "archived_at": None,
        "instructions": SECRET,
        "mcp_config": {"token": SECRET},
        "custom_env_key_count": 3,
        "description": SECRET,
    },
    {"id": "a2", "name": "Atlas", "status": "idle", "archived_at": None, "instructions": SECRET},
    {"id": "a3", "name": "Old", "status": "idle", "archived_at": "2026-01-01T00:00:00Z"},
    {"id": "a4", "name": "Talos", "status": "working", "archived_at": None},
]
MIDNIGHT = int(datetime.datetime(2026, 12, 7, tzinfo=datetime.UTC).timestamp())
NOW = MIDNIGHT + 15 * 3600
TASKS = {
    "a1": [
        {"status": "completed", "issue_id": "i0", "completed_at": "2026-12-07T12:00:00Z", "result": SECRET},
        {"status": "completed", "issue_id": "i1", "completed_at": "2026-12-06T23:00:00Z"},  # yesterday
        {"status": "failed", "issue_id": "i1", "completed_at": "2026-12-07T09:00:00+01:00", "error": SECRET},
        {"status": "running", "issue_id": "i1", "started_at": "2026-12-07T11:00:00Z", "handoff_note": SECRET},
        {"status": "running", "issue_id": "i2", "started_at": "2026-12-07T11:30:00Z", "work_dir": SECRET},
    ],
    "a2": [{"status": "completed", "issue_id": None, "completed_at": "2026-12-07T13:00:00Z"}],  # a chat run
    "a4": [{"status": "queued", "issue_id": "i3"}, {"status": "running", "issue_id": None, "chat_session_id": "c1"}],
}
ISSUES = {
    "i0": {"identifier": "OLYMPUS-0", "title": "Done this morning", "description": SECRET},
    "i1": {"identifier": "OLYMPUS-1", "title": "Older run", "description": SECRET},
    "i2": {"identifier": "OLYMPUS-2", "title": "Build it " * 40, "description": SECRET},
}


class FakeMultica:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("agent", "list"):
            return AGENTS
        if args[:2] == ("agent", "tasks"):
            return TASKS.get(args[2], [])
        if args[:2] == ("issue", "get"):
            return ISSUES[args[2]]
        raise AssertionError(args)


def page(run=None, cache=None, now=NOW):
    return a.agents_page(run or FakeMultica(), {} if cache is None else cache, now, MIDNIGHT)


class PagedMultica(FakeMultica):
    """An agent with 450 runs since midnight, served in pages of 200 with a --before cursor, like the CLI."""

    RUNS = [
        {
            "status": "completed",
            "created_at": f"2026-12-07T14:{k // 60:02d}:{k % 60:02d}Z",
            "completed_at": "2026-12-07T14:59:00Z",
        }
        for k in range(450)
    ][::-1]

    def __call__(self, *args):
        if args[:2] == ("agent", "list"):
            self.calls.append(args)
            return [{"id": "busy", "name": "Busy", "status": "idle"}]
        if args[:2] == ("agent", "tasks"):
            self.calls.append(args)
            start = int(args[args.index("--before") + 1]) if "--before" in args else 0
            page = a.Page(self.RUNS[start : start + int(args[args.index("--limit") + 1])])
            page.cursor = str(start + len(page)) if start + len(page) < len(self.RUNS) else None
            return page
        return super().__call__(*args)


class AgentsPageTest(unittest.TestCase):
    def test_only_names_states_issues_times_and_counts_leave(self):
        got = page()
        self.assertNotIn(SECRET, json.dumps(got))
        self.assertEqual(
            got,
            {
                "title": "Agents",
                "agents": [
                    {
                        "name": "Daedalus",
                        "status": "working",
                        "issue": "OLYMPUS-2",
                        "title": ("Build it " * 40)[:200],
                        "since": MIDNIGHT + 11 * 3600 + 1800,
                        "done": 1,
                        "failed": 1,
                        "queued": 0,
                        "last": "OLYMPUS-0",
                        "last_title": "Done this morning",
                        "last_at": MIDNIGHT + 12 * 3600,
                    },
                    {"name": "Atlas", "status": "idle", "done": 1, "failed": 0, "queued": 0},
                    {"name": "Talos", "status": "working", "done": 0, "failed": 0, "queued": 1},
                ],
            },
        )

    def test_counts_cover_the_whole_day_page_by_page(self):
        run = PagedMultica()
        (busy,) = page(run)["agents"]
        self.assertEqual(busy["done"], 450)
        self.assertEqual([c for c in run.calls if c[:2] == ("agent", "tasks")][-1][-2:], ("--before", "400"))

    def test_issues_are_looked_up_once_and_refreshed_after_ten_minutes(self):
        run, cache = FakeMultica(), {}
        page(run, cache)
        page(run, cache, NOW + 60)
        self.assertEqual([c[:2] for c in run.calls].count(("issue", "get")), 2)  # OLYMPUS-2 and OLYMPUS-0
        page(run, cache, NOW + 601)
        self.assertEqual([c[:2] for c in run.calls].count(("issue", "get")), 4)


class DocumentTest(unittest.TestCase):
    def setUp(self):
        self.AGENTS = {"title": "Agents", "agents": [{"name": "Iris", "status": "idle"}]}

    def test_replaces_the_static_agents_page_in_place(self):
        static = [{"title": "Lab", "items": []}, {"title": "Agents", "items": []}, {"title": "Printer", "items": []}]
        doc = a.document(static, self.AGENTS)
        self.assertEqual([p["title"] for p in doc["pages"]], ["Lab", "Agents", "Printer"])
        self.assertIs(doc["pages"][1], self.AGENTS)

    def test_appends_when_there_is_no_static_agents_page(self):
        self.assertEqual(a.document([], self.AGENTS), {"pages": [self.AGENTS]})

    @staticmethod
    def broken(*args):
        raise OSError("no route")

    def served(self, feed):
        return json.loads(feed["body"])["pages"][0]["agents"]

    def test_failed_polls_keep_the_last_agents_then_serve_them_as_unknown(self):
        feed = {}
        self.assertIsNone(a.refresh(feed, [], FakeMultica()))
        live = self.served(feed)
        for _ in range(a.STALE_POLLS - 1):
            self.assertIsInstance(a.refresh(feed, [], self.broken), OSError)
            self.assertEqual(self.served(feed), live)
        a.refresh(feed, [], self.broken)
        unknown = {"status": "unknown", "title": "no update from Multica"}
        self.assertEqual(self.served(feed), [{"name": n, **unknown} for n in ("Daedalus", "Atlas", "Talos")])
        a.refresh(feed, [], FakeMultica())
        self.assertEqual(self.served(feed), live)

    def test_no_agents_before_the_first_good_poll(self):
        feed = {}
        a.refresh(feed, [{"title": "Lab", "items": []}], self.broken)
        self.assertEqual(
            json.loads(feed["body"])["pages"], [{"title": "Lab", "items": []}, self.AGENTS | {"agents": []}]
        )


class CliTest(unittest.TestCase):
    def test_runs_the_cli_with_json_output(self):
        echo = [sys.executable, "-c", "import json, sys; print(json.dumps(sys.argv[1:]))"]
        self.assertEqual(a.multica(echo, "agent", "list"), ["agent", "list", "--output", "json"])

    def test_keeps_the_cursor_for_the_next_page(self):
        cli = 'import sys; print("[1, 2]"); print(\'More runs available; use --before "2026-12-07T00:29:16Z|ab" to fetch\', file=sys.stderr)'
        got = a.multica([sys.executable, "-c", cli], "agent", "tasks")
        self.assertEqual((got, got.cursor), ([1, 2], "2026-12-07T00:29:16Z|ab"))


class FakeMulticaServer:
    """Multica's HTTP API as the CLI uses it (see aggregator.MulticaHTTP), on a local port."""

    TOKEN, WORKSPACE = "mul_test", "ws-1"

    def __init__(self, wrap=False):
        self.requests = []
        fake = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append((self.path, dict(self.headers)))
                if self.headers.get("Authorization") != f"Bearer {fake.TOKEN}":
                    return self.reply(401, {"error": "bad token " + SECRET})
                path, _, query = self.path.partition("?")
                if path == "/api/agents":
                    agents = [{"id": "a1", "name": "Iris", "status": "working", "instructions": SECRET}]
                    return self.reply(200, {"agents": agents} if wrap else agents)
                if path == "/api/agents/a1/tasks":
                    runs = [
                        {
                            "status": "running",
                            "issue_id": "i1",
                            "started_at": "2026-12-07T11:00:00Z",
                            "created_at": "2026-12-07T11:00:00Z",
                        },
                        {
                            "status": "completed",
                            "issue_id": "i1",
                            "completed_at": "2026-12-07T10:00:00Z",
                            "created_at": "2026-12-07T09:00:00Z",
                        },
                    ]
                    if "before=" in query:
                        return self.reply(200, runs[1:])
                    return self.reply(200, runs[:1], {"X-Agent-Tasks-Next-Cursor": "2026-12-07T11:00:00.1Z|r1"})
                if path == "/api/issues/i1":
                    return self.reply(200, {"identifier": "OLY-1", "title": "Case", "description": SECRET})
                return self.reply(404, {"error": "not found"})

            def reply(self, status, body, headers=()):
                data = json.dumps(body).encode()
                self.send_response(status)
                for k, v in dict(headers).items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class HttpSourceTest(unittest.TestCase):
    def setUp(self):
        self.server = FakeMulticaServer()

    def tearDown(self):
        self.server.close()

    def source(self, token=FakeMulticaServer.TOKEN):
        return a.MulticaHTTP(self.server.url, token, FakeMulticaServer.WORKSPACE)

    def test_reads_like_the_cli_with_the_token_and_workspace(self):
        src = self.source()
        self.assertEqual(src("agent", "list")[0]["name"], "Iris")
        self.assertEqual(src("issue", "get", "i1")["identifier"], "OLY-1")
        path, headers = self.server.requests[0]
        self.assertEqual(path, "/api/agents?workspace_id=ws-1")
        self.assertEqual((headers["Authorization"], headers["X-Workspace-ID"]), ("Bearer mul_test", "ws-1"))

    def test_pages_with_the_next_cursor_header(self):
        src = self.source()
        first = src("agent", "tasks", "a1", "--limit", "1")
        self.assertEqual((len(first), first.cursor), (1, "2026-12-07T11:00:00.1Z|r1"))
        second = src("agent", "tasks", "a1", "--limit", "1", "--before", first.cursor)
        self.assertEqual((len(second), second.cursor), (1, None))
        self.assertIn("before=2026-12-07T11%3A00%3A00.1Z%7Cr1", self.server.requests[-1][0])

    def test_an_unexpected_shape_is_an_error(self):
        self.server.close()
        self.server = FakeMulticaServer(wrap=True)  # a list wrapped in an object: the CLI rejects it too
        with self.assertRaises(ValueError):
            self.source()("agent", "list")

    def test_a_token_with_a_line_break_is_refused_without_showing_it(self):
        with self.assertRaises(ValueError) as caught:
            a.MulticaHTTP(self.server.url, "mul_SECRET\rx", "w")
        self.assertNotIn("SECRET", str(caught.exception))

    def test_page_size_is_kept_between_1_and_200(self):
        self.assertEqual([a.runs_page(v) for v in ("50", "0", "-3", "999", "lots", None)], [50, 1, 1, 200, 200, 200])

    def test_errors_raise_without_the_token_or_the_body(self):
        with self.assertRaises(OSError) as caught:
            self.source("mul_wrong")("agent", "list")
        self.assertNotIn("mul_wrong", str(caught.exception))
        self.assertNotIn(SECRET, str(caught.exception))
        with self.assertRaises(ValueError):
            self.source()("agent", "create")  # only the three reads exist
        with self.assertRaises(ValueError):
            a.MulticaHTTP("ftp://example.org", "t", "w")

    def test_builds_the_agents_page_over_http(self):
        got = page(self.source())
        self.assertNotIn(SECRET, json.dumps(got))
        (iris,) = got["agents"]
        self.assertEqual((iris["issue"], iris["title"], iris["done"]), ("OLY-1", "Case", 1))  # on the second page
        self.assertIn("before=2026-12-07T11%3A00%3A00.1Z%7Cr1", self.server.requests[-2][0])


class ServerTest(unittest.TestCase):
    def test_pi_client_reads_the_served_document(self):
        feed = {"body": b""}
        a.refresh(feed, [{"title": "Lab", "items": [{"name": "nas"}]}], FakeMultica())
        srv = a.make_server("127.0.0.1", 0, feed)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            pages = d.normalise(json.loads(d.fetch(f"{url}/dashboard.json", 2)))
            self.assertEqual([p[0] for p in pages], ["Lab", "Agents"])
            daedalus = pages[1][2][0]
            self.assertEqual(daedalus[:4], ("Daedalus", "working", "OLYMPUS-2", ("Build it " * 40)[:200]))
            self.assertEqual(daedalus.since, MIDNIGHT + 11 * 3600 + 1800)
            with self.assertRaises(ValueError):
                d.fetch(f"{url}/other", 2)  # 404
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main()
