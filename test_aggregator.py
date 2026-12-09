import copy
import datetime
import http.server
import importlib.util
import io
import json
import pathlib
import sys
import threading
import unittest
import urllib.parse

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


# --- the Printer page --------------------------------------------------------------------------------------------

LANE = {"material": "PLA", "color": "#000000", "weight": 644.14, "filament_name": "HF Matte Black"}
MOONRAKER = {  # what Klipper and AFC report, with fields the page must not carry
    "webhooks": {"state": "ready", "state_message": "Printer is ready"},
    "print_stats": {
        "filename": "jobs/Benchy PLA_0.2mm.gcode",
        "state": "printing",
        "print_duration": 1800.0,
        "total_duration": 1900.0,
        "message": "",
        "info": {"current_layer": 51, "total_layer": 102},
    },
    "display_status": {"progress": 0.25, "message": None},
    "extruder": {"temperature": 209.6, "target": 210.0, "power": 0.5},
    "heater_bed": {"temperature": 60.2, "target": 60.0},
    "temperature_sensor chamber": {"temperature": 31.4, "measured_max_temp": 40},
    "AFC": {"lanes": ["CANVAS_1", "CANVAS_2"], "current_load": "CANVAS_2", "spoolman": "http://" + SECRET},
    "AFC_lane CANVAS_1": LANE | {"filament_status": "Ready", "spool_vendor": SECRET, "load": True},
    "AFC_lane CANVAS_2": LANE
    | {"color": "#FFFFFF", "weight": 254.3, "filament_name": "Black", "filament_status": "In Tool", "load": True},
}
WEBCAMS = {"webcams": [{"name": "webcam", "enabled": True, "snapshot_url": "http://10.4.7.1:8080/snapshot"}]}


class FakeMoonraker:
    """get(path) like aggregator.moonraker's: the "result" of a GET, for the objects the query names."""

    def __init__(self, webcams=WEBCAMS, **status):
        self.status, self.webcams, self.paths = {**MOONRAKER, **status}, webcams, []

    def __call__(self, path):
        self.paths.append(path)
        if path == "/server/webcams/list":
            if isinstance(self.webcams, Exception):
                raise self.webcams
            return self.webcams
        route, _, query = path.partition("?")
        assert route == "/printer/objects/query", path
        names = [urllib.parse.unquote(k.split("=")[0]) for k in query.split("&")]
        return {"status": {n: self.status[n] for n in names if self.status.get(n) is not None}}


class PrinterPageTest(unittest.TestCase):
    def test_a_print_is_served_with_its_progress_times_layers_temperatures_and_lanes(self):
        got = a.printer_page(FakeMoonraker())
        self.assertNotIn(SECRET, json.dumps(got))
        self.assertEqual(
            got,
            {
                "state": "printing",
                "file": "Benchy PLA_0.2mm",
                "progress": 0.25,
                "elapsed": 1800,
                "left": 5400,  # file-based estimate: elapsed / progress - elapsed
                "layer": 51,
                "layers": 102,
                "temps": [
                    {"name": "nozzle", "now": 210, "target": 210},
                    {"name": "bed", "now": 60, "target": 60},
                    {"name": "chamber", "now": 31},
                ],
                "lanes": [
                    {"material": "PLA", "color": "#000000", "grams": 644, "name": "HF Matte Black", "status": "Ready"},
                    {
                        "material": "PLA",
                        "color": "#FFFFFF",
                        "grams": 254,
                        "name": "Black",
                        "status": "In Tool",
                        "loaded": True,
                    },
                ],
            },
        )

    def test_an_idle_printer_has_no_job(self):
        idle = {"state": "standby", "filename": "", "print_duration": 0.0, "info": {}}
        got = a.printer_page(FakeMoonraker(print_stats=idle, display_status={"progress": 0.0}))
        self.assertEqual(got["state"], "standby")
        self.assertFalse({"file", "progress", "elapsed", "left", "layer", "layers"} & got.keys())
        self.assertEqual(len(got["lanes"]), 2)

    def test_the_time_left_is_unknown_before_the_print_has_progressed(self):
        stats = MOONRAKER["print_stats"] | {"print_duration": 0.0, "info": {"current_layer": None}}
        got = a.printer_page(FakeMoonraker(print_stats=stats, display_status={"progress": 0.0}))
        self.assertEqual((got["progress"], got["elapsed"]), (0.0, 0))
        self.assertFalse({"left", "layer", "layers"} & got.keys())

    def test_a_finished_print_keeps_its_file_but_has_nothing_left(self):
        stats = MOONRAKER["print_stats"] | {"state": "complete"}
        got = a.printer_page(FakeMoonraker(print_stats=stats, display_status={"progress": 1.0}))
        self.assertEqual((got["state"], got["file"], got["progress"]), ("complete", "Benchy PLA_0.2mm", 1.0))
        self.assertNotIn("left", got)

    def test_klipper_not_ready_is_an_error_with_its_message(self):
        hooks = {"state": "shutdown", "state_message": "MCU 'bed' shutdown: Timer too close\nmore " + "x" * 300}
        got = a.printer_page(FakeMoonraker(webhooks=hooks))
        self.assertEqual(got["state"], "error")
        self.assertTrue(got["message"].startswith("MCU 'bed' shutdown: Timer too close"))
        self.assertLessEqual(len(got["message"]), a.MAX_TITLE)
        starting = a.printer_page(FakeMoonraker(webhooks={"state": "startup", "state_message": "Starting"}))
        self.assertEqual(starting["state"], "starting")

    def test_a_printer_without_afc_or_chamber_has_no_lanes_and_two_temperatures(self):
        got = a.printer_page(FakeMoonraker(AFC=None, **{"temperature_sensor chamber": None}))
        self.assertEqual(got["lanes"], [])
        self.assertEqual([t["name"] for t in got["temps"]], ["nozzle", "bed"])

    def test_bad_values_from_the_printer_are_dropped_not_served(self):
        lane = LANE | {"color": "red; x", "weight": "lots", "material": "P" * 50}
        got = a.printer_page(
            FakeMoonraker(**{"AFC_lane CANVAS_1": lane}, display_status={"progress": "half"}, extruder={})
        )
        first = got["lanes"][0]
        self.assertNotIn("color", first)
        self.assertNotIn("grams", first)
        self.assertLessEqual(len(first["material"]), 16)
        self.assertNotIn("progress", got)
        self.assertEqual(got["temps"][0], {"name": "nozzle"})

    def test_lane_names_are_quoted_in_the_query(self):
        fake = FakeMoonraker(AFC={"lanes": ["CANVAS 1&x=y"], "current_load": None})
        a.printer_page(fake)
        self.assertIn("AFC_lane%20CANVAS%201%26x%3Dy=", fake.paths[-1])


class PrinterRefreshTest(unittest.TestCase):
    def test_an_unreachable_printer_is_served_as_offline_and_nothing_else(self):
        def broken(path):
            raise OSError("no route")

        feed, camera = {}, a.Camera()
        camera.url = "http://cam/snapshot"
        self.assertIsInstance(a.printer_refresh(feed, [], broken, "http://printer", camera), OSError)
        offline = {"title": "Printer", "printer": {"state": "offline"}}
        self.assertEqual(json.loads(feed["body"])["pages"], [{"title": "Agents", "agents": []}, offline])
        self.assertIsNone(camera.url)  # looked up again once the printer is back

    def test_one_failed_poll_keeps_the_page_and_the_next_serves_offline(self):
        def broken(path):
            raise OSError("connect timeout")

        feed, camera = {}, a.Camera()
        a.printer_refresh(feed, [], FakeMoonraker(), "http://printer", camera)
        live = json.loads(feed["body"])["pages"][1]
        self.assertIsInstance(a.printer_refresh(feed, [], broken, "http://printer", camera), OSError)
        self.assertEqual(json.loads(feed["body"])["pages"][1], live)  # a blip: the page stands
        a.printer_refresh(feed, [], broken, "http://printer", camera)
        self.assertEqual(json.loads(feed["body"])["pages"][1]["printer"], {"state": "offline"})
        self.assertIsNone(camera.url)
        a.printer_refresh(feed, [], FakeMoonraker(), "http://printer", camera)
        a.printer_refresh(feed, [], broken, "http://printer", camera)
        self.assertEqual(json.loads(feed["body"])["pages"][1], live)  # the count starts over

    def test_a_failed_webcam_lookup_keeps_the_page_without_a_camera(self):
        feed, camera = {}, a.Camera()
        self.assertIsNone(a.printer_refresh(feed, [], FakeMoonraker(OSError("timeout")), "http://printer", camera))
        printer = json.loads(feed["body"])["pages"][1]["printer"]
        self.assertEqual((printer["state"], "camera" in printer, camera.url), ("printing", False, None))

    def test_the_live_printer_page_replaces_the_static_one_and_names_the_camera(self):
        feed, camera = {}, a.Camera()
        static = [{"title": "Lab", "items": []}, {"title": "Agents", "items": []}, {"title": "Printer", "items": []}]
        self.assertIsNone(a.printer_refresh(feed, static, FakeMoonraker(), "http://10.4.7.1", camera))
        pages = json.loads(feed["body"])["pages"]
        self.assertEqual([p["title"] for p in pages], ["Lab", "Agents", "Printer"])
        self.assertEqual(pages[2]["printer"]["camera"], "camera.rgb565")
        self.assertEqual(camera.url, "http://10.4.7.1:8080/snapshot")

    def test_a_relative_snapshot_url_is_joined_to_the_printer(self):
        cams = [
            {"enabled": False, "snapshot_url": "/off"},
            {"enabled": True, "snapshot_url": "/webcam/?action=snapshot"},
        ]
        camera = a.Camera()
        a.printer_refresh({}, [], FakeMoonraker({"webcams": cams}), "http://printer:7125", camera)
        self.assertEqual(camera.url, "http://printer:7125/webcam/?action=snapshot")

    def test_without_pillow_the_page_names_no_camera(self):
        feed = {}
        a.printer_refresh(feed, [], FakeMoonraker(), "http://printer", None)
        self.assertNotIn("camera", json.loads(feed["body"])["pages"][1]["printer"])

    def test_agents_and_printer_polls_both_keep_the_other_page(self):
        feed = {}
        a.printer_refresh(feed, [], FakeMoonraker(), "http://printer", None)
        a.refresh(feed, [], FakeMultica())
        titles = [p["title"] for p in json.loads(feed["body"])["pages"]]
        self.assertEqual(titles, ["Agents", "Printer"])
        a.printer_refresh(feed, [], FakeMoonraker(), "http://printer", None)
        self.assertEqual(len(json.loads(feed["body"])["pages"][0]["agents"]), 3)


class FakeMoonrakerServer:
    """A printer on a local port: Moonraker's query and webcam list, and a JPEG snapshot; records each method."""

    def __init__(self, jpeg=b""):
        self.methods, fake = [], self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fake.methods.append("GET")
                if self.path == "/snapshot":
                    return self.reply(200, jpeg, "image/jpeg")
                if self.path == "/server/webcams/list":
                    cams = {"webcams": [{"enabled": True, "snapshot_url": "/snapshot"}]}
                    return self.reply(200, json.dumps({"result": cams}).encode())
                if self.path.startswith("/printer/objects/query?"):
                    return self.reply(200, json.dumps({"result": FakeMoonraker()(self.path)}).encode())
                return self.reply(404, b"{}")

            def do_POST(self):
                fake.methods.append("POST")
                self.reply(405, b"")

            def reply(self, status, data, kind="application/json"):
                self.send_response(status)
                self.send_header("Content-Type", kind)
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


class MoonrakerHttpTest(unittest.TestCase):
    def test_reads_the_printer_with_gets_only(self):
        srv = FakeMoonrakerServer()
        try:
            camera = a.Camera()
            self.assertIsNone(a.printer_refresh({}, [], a.moonraker(srv.url), srv.url, camera))
            self.assertEqual(camera.url, f"{srv.url}/snapshot")
            self.assertEqual(set(srv.methods), {"GET"})
            self.assertEqual(len(srv.methods), 3)  # the query, the lanes, the webcam list
        finally:
            srv.close()

    def test_an_http_error_or_a_reply_without_result_is_an_error(self):
        srv = FakeMoonrakerServer(b"\xff\xd8 not JSON")
        try:
            with self.assertRaises(OSError):
                a.moonraker(srv.url)("/missing")  # 404
            with self.assertRaises(ValueError):
                a.moonraker(srv.url)("/snapshot")  # not JSON with a result
        finally:
            srv.close()
        with self.assertRaises(OSError):
            a.moonraker("http://127.0.0.1:9")("/printer/objects/query?webhooks")
        with self.assertRaises(ValueError):
            a.moonraker("ftp://printer")


def jpeg(w=864, h=480):
    """A snapshot, red on the left half and blue on the right."""
    from PIL import Image

    img = Image.new("RGB", (w, h), (0, 0, 255))
    img.paste((255, 0, 0), (0, 0, w // 2, h))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=90)
    return out.getvalue()


def rgb_at(frame, x, y):
    """The (r, g, b) of a camera frame's pixel, back from RGB565 to 0-255."""
    v = int.from_bytes(frame[(y * a.CAMERA[0] + x) * 2 :][:2], "little")
    return (v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow, like the camera")
class CameraTest(unittest.TestCase):
    def test_a_snapshot_becomes_the_camera_area_in_colour(self):
        frame = a.colour_frame(jpeg())
        w, h = a.CAMERA
        self.assertEqual(len(frame), w * h * 2)  # RGB565, as the screen takes it
        for x, want in ((20, (255, 0, 0)), (w - 20, (0, 0, 255))):
            self.assertTrue(all(abs(c - e) <= 24 for c, e in zip(rgb_at(frame, x, h // 2), want)), (x, want))
        with self.assertRaises(OSError):  # JPEG only: a WebP would kill the aggregator on the B+
            a.colour_frame(WEBP)

    def test_frames_are_grabbed_only_when_asked_and_served_only_while_fresh(self):
        srv = FakeMoonrakerServer(jpeg())
        camera, clock = a.Camera(), [100.0]
        camera.url, camera.clock = f"{srv.url}/snapshot", lambda: clock[0]
        try:
            self.assertIsNone(camera.frame())  # nothing yet; this asks for one
            self.assertTrue(camera.grab())
            self.assertFalse(camera.grab())  # nobody asked since
            self.assertEqual(len(camera.frame()), a.CAMERA[0] * a.CAMERA[1] * 2)
            clock[0] += a.CAMERA_FRESH + 1
            self.assertIsNone(camera.frame())  # too old to look live
            srv.close()
            camera.grab()
            clock[0] += 0.1
            self.assertIsNone(camera.frame())  # the camera failed: no frame rather than an old one
        finally:
            srv.close()

    def test_the_pi_gets_the_camera_from_the_aggregator(self):
        srv = FakeMoonrakerServer(jpeg())
        camera = a.Camera()
        camera.url = f"{srv.url}/snapshot"
        feed = {"body": b"{}", "camera": camera}
        agg = a.make_server("127.0.0.1", 0, feed)
        threading.Thread(target=agg.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{agg.server_address[1]}/camera.rgb565"
        try:
            with self.assertRaises(ValueError):
                d.fetch(url, 2)  # 503: no frame yet, one is grabbed now
            camera.grab()
            self.assertEqual(len(d.fetch(url, 2, 1 << 17)), 320 * 180 * 2)
        finally:
            agg.shutdown()
            agg.server_close()
            srv.close()

    def test_no_camera_is_a_404(self):
        agg = a.make_server("127.0.0.1", 0, {"body": b"{}"})
        threading.Thread(target=agg.serve_forever, daemon=True).start()
        try:
            with self.assertRaises(ValueError):
                d.fetch(f"http://127.0.0.1:{agg.server_address[1]}/camera.rgb565", 2)
        finally:
            agg.shutdown()
            agg.server_close()


# --- the Spools page ---------------------------------------------------------------------------------------------


def spool(id_, vendor, name, material, color, grams, **more):
    """A spool as Spoolman's /api/v1/spool lists it, with fields the page must not carry."""
    filament = {
        "name": name,
        "material": material,
        "vendor": {"name": vendor, "extra": {"k": SECRET}},
        "weight": 1000.0,
    }
    filament |= {"color_hex": color, "price": 10.0, "extra": {"orca_settings": SECRET}, "comment": SECRET}
    filament |= {"diameter": 1.75, "density": 1.24, "settings_extruder_temp": 210, "settings_bed_temp": 55}
    raw = {"id": id_, "filament": filament, "remaining_weight": grams, "initial_weight": 1000.0, "comment": SECRET}
    return raw | {"used_weight": 100.0, "remaining_length": 216970.4, "lot_nr": SECRET, "location": None} | more


SPOOLMAN = [
    spool(1, "SUNLU", "Black", "PETG", "000000", 84.4),
    spool(2, "Geeetech", "Marble", "PLA", "B0B0B0", 686.0, location="Shelf"),
    spool(7, "ELEGOO", "Pro Silver", "PLA", "666666CC", 1000.0),  # RGBA
    spool(
        19, "Kingroon", "Black", "PLA", "000000", 254.3, location="Centauri Carbon 1", last_used="2026-12-08T11:16:17Z"
    ),
    spool(18, "Kingroon", "Black", "PLA", "000000", 239.0),
]


CARD = ("material", "vendor", "name", "color", "grams", "initial")  # what a spool's card shows


class SpoolsPageTest(unittest.TestCase):
    def test_each_spool_carries_the_details_its_popup_shows(self):
        spools = {s["id"]: s for s in a.spools_page(SPOOLMAN)["spools"]}
        self.assertEqual(
            {k: v for k, v in spools[19].items() if k not in CARD},
            {
                "id": 19,
                "used": 100,
                "length": 217,  # metres left
                "nozzle": 210,
                "bed": 55,
                "diameter": 1.75,
                "density": 1.24,
                "location": "Centauri Carbon 1",
                "last_used": int(datetime.datetime(2026, 12, 8, 11, 16, 17, tzinfo=datetime.UTC).timestamp()),
            },
        )
        self.assertNotIn("location", spools[1])
        self.assertNotIn("last_used", spools[1])

    def test_spools_are_served_by_material_and_filament_with_what_the_page_shows(self):
        got = a.spools_page(SPOOLMAN)
        self.assertNotIn(SECRET, json.dumps(got))
        self.assertEqual(got["state"], "ok")
        self.assertEqual(
            [{k: s[k] for k in CARD if k in s} for s in got["spools"]],
            [
                {
                    "material": "PETG",
                    "vendor": "SUNLU",
                    "name": "Black",
                    "color": "#000000",
                    "grams": 84,
                    "initial": 1000,
                },
                {
                    "material": "PLA",
                    "vendor": "ELEGOO",
                    "name": "Pro Silver",
                    "color": "#666666",
                    "grams": 1000,
                    "initial": 1000,
                },
                {
                    "material": "PLA",
                    "vendor": "Geeetech",
                    "name": "Marble",
                    "color": "#B0B0B0",
                    "grams": 686,
                    "initial": 1000,
                },
                {
                    "material": "PLA",
                    "vendor": "Kingroon",
                    "name": "Black",
                    "color": "#000000",
                    "grams": 239,
                    "initial": 1000,
                },
                {
                    "material": "PLA",
                    "vendor": "Kingroon",
                    "name": "Black",
                    "color": "#000000",
                    "grams": 254,
                    "initial": 1000,
                },
            ],
        )

    def test_a_spool_of_several_colours_shows_the_first_and_bad_values_are_dropped(self):
        multi = spool(3, "X", "Rainbow", "PLA", None, None, initial_weight=None)
        multi["filament"]["multi_color_hexes"] = "FF0000,00FF00"
        bad = spool(4, None, None, None, "red", "lots", initial_weight=-5)
        bad["filament"]["vendor"] = None
        archived = spool(5, "X", "Old", "PLA", "FFFFFF", 10.0, archived=True)
        got = a.spools_page([multi, bad, archived, "not a spool"])["spools"]
        got = [{k: s[k] for k in CARD if k in s} for s in got]
        self.assertEqual(got[0], {"material": "", "vendor": "", "name": "", "initial": 0})
        self.assertEqual(
            got[1], {"material": "PLA", "vendor": "X", "name": "Rainbow", "color": "#FF0000", "initial": 1000}
        )
        self.assertEqual(len(got), 2)  # neither the archived spool nor the broken entry

    def test_an_unreachable_spoolman_is_offline_and_the_page_follows_the_static_ones(self):
        def broken():
            raise OSError("no route")

        feed = {}
        static = [{"title": "Lab", "items": []}]
        self.assertIsInstance(a.spools_refresh(feed, static, broken), OSError)
        pages = json.loads(feed["body"])["pages"]
        self.assertEqual([p["title"] for p in pages], ["Lab", "Agents", "Spools"])
        self.assertEqual(pages[2], {"title": "Spools", "spoolman": {"state": "offline"}})
        self.assertIsNone(a.spools_refresh(feed, static, lambda: SPOOLMAN))
        self.assertEqual(len(json.loads(feed["body"])["pages"][2]["spoolman"]["spools"]), 5)

    def test_spoolman_is_read_over_http(self):
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                data = json.dumps(SPOOLMAN if self.path == "/api/v1/spool" else {"detail": "no"}).encode()
                self.send_response(200 if self.path == "/api/v1/spool" else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            self.assertEqual(len(a.spoolman(f"http://127.0.0.1:{srv.server_address[1]}/")()), 5)
            with self.assertRaises(OSError):
                a.spoolman(f"http://127.0.0.1:{srv.server_address[1]}/elsewhere")()
        finally:
            srv.shutdown()
            srv.server_close()
        with self.assertRaises(ValueError):
            a.spoolman("ftp://spoolman")


# --- the Lab page, from ProxMenux Monitor -------------------------------------------------------------------------


class FakeProxMenux:
    """ProxMenux Monitor on a local port: answers GETs that carry the token, refuses others with 401."""

    TOKEN = "pmx_test"

    def __init__(self, routes):
        self.requests, fake = [], self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append((self.command, self.path, self.headers.get("Authorization")))
                if self.headers.get("Authorization") != f"Bearer {fake.TOKEN}":
                    return self.reply(401, {"error": "Authentication required"})
                if self.path not in routes:
                    return self.reply(404, {"error": "not found"})
                return self.reply(200, routes[self.path])

            def reply(self, status, body):
                data = json.dumps(body).encode()
                self.send_response(status)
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


class ProxMenuxClientTest(unittest.TestCase):
    def setUp(self):
        self.srv = FakeProxMenux({"/api/system": {"hostname": "pve"}})

    def tearDown(self):
        self.srv.close()

    def test_reads_with_the_token_as_a_bearer_and_gets_only(self):
        get = a.proxmenux(self.srv.url, FakeProxMenux.TOKEN)
        self.assertEqual(get("/api/system"), {"hostname": "pve"})
        self.assertEqual(self.srv.requests, [("GET", "/api/system", "Bearer pmx_test")])

    def test_a_refused_token_is_a_permission_error_without_the_token(self):
        with self.assertRaises(PermissionError) as caught:
            a.proxmenux(self.srv.url, "pmx_wrong")("/api/system")
        self.assertNotIn("pmx_wrong", str(caught.exception))
        with self.assertRaises(OSError):
            a.proxmenux(self.srv.url, FakeProxMenux.TOKEN)("/api/missing")

    def test_a_token_with_a_line_break_or_a_bad_url_is_refused(self):
        with self.assertRaises(ValueError) as caught:
            a.proxmenux(self.srv.url, "pmx_SECRET\r\nX: y")
        self.assertNotIn("SECRET", str(caught.exception))
        with self.assertRaises(ValueError):
            a.proxmenux("ftp://monitor", "t")


class LabStatesTest(unittest.TestCase):
    def served(self, feed):
        return json.loads(feed["body"])["pages"][-1]

    def test_without_a_token_the_page_says_so(self):
        feed = {}
        a.lab_refresh(feed, [], None)
        self.assertEqual(self.served(feed), {"title": "Lab", "proxmox": {"state": "no token"}})

    def test_a_refused_token_and_an_unreachable_monitor_have_their_own_state(self):
        def refused(path):
            raise PermissionError("GET /api/system: HTTP 401")

        def broken(path):
            raise OSError("no route")

        feed = {}
        self.assertIsInstance(a.lab_refresh(feed, [], refused), PermissionError)
        self.assertEqual(self.served(feed)["proxmox"], {"state": "denied"})
        a.lab_refresh(feed, [], broken)
        self.assertEqual(self.served(feed)["proxmox"], {"state": "offline"})

    def test_the_live_page_replaces_the_static_lab_page_in_place(self):
        feed = {}
        static = [{"title": "Lab", "items": [{"name": "nas"}]}, {"title": "Agents", "items": []}]
        a.lab_refresh(feed, static, None)
        pages = json.loads(feed["body"])["pages"]
        self.assertEqual([p["title"] for p in pages], ["Lab", "Agents"])
        self.assertIn("proxmox", pages[0])


# ProxMenux Monitor's replies, reconstructed from its source (mock/proxmenux.json): path -> JSON
PMX = json.loads(pathlib.Path(__file__).with_name("mock").joinpath("proxmenux.json").read_text())


class FakePmx:
    """get(path) like aggregator.proxmenux's, from PMX; a value that is an exception is raised."""

    def __init__(self, **replace):
        self.data, self.paths = {**copy.deepcopy(PMX), **replace}, []

    def __call__(self, path):
        self.paths.append(path)
        reply = self.data.get(path, OSError(f"GET {path}: HTTP 404"))
        if isinstance(reply, Exception):
            raise reply
        return copy.deepcopy(reply)

    def count(self, nics, extra):
        """Adds extra bytes to every counter of the network reply's interfaces."""
        for kind in ("physical_interfaces", "bridge_interfaces", "vm_lxc_interfaces"):
            for nic in self.data["/api/network"][kind]:
                nic["bytes_recv"] += extra
                nic["bytes_sent"] += extra // 2


class LabPageTest(unittest.TestCase):
    def page(self, get=None, cache=None, now=1000.0):
        return a.lab_page(get or FakePmx(), {} if cache is None else cache, now)

    def test_the_overview_is_built_by_hand_from_the_host_and_its_health(self):
        got = self.page()
        self.assertEqual(
            {k: got[k] for k in ("state", "host", "version", "cpu", "mem", "mem_used", "mem_total", "load", "temp")},
            {
                "state": "ok",
                "host": "pve",
                "version": "9.0.6",
                "cpu": 7.4,
                "mem": 41.3,
                "mem_used": 25.9,
                "mem_total": 62.7,
                "load": [0.82, 0.74, 0.69],
                "temp": 46,
            },
        )
        self.assertEqual((got["uptime"], got["updates"]), (12 * 86400 + 3 * 3600 + 4 * 60 + 5, 3))
        self.assertEqual((got["health"], got["summary"]), ("WARNING", "Storage: nas-backup unavailable"))
        dumped = json.dumps(got)
        for private in ("S5GXNX0R000000", "192.168.1.53", "a8:a1:59", "root@pam", "UPID"):
            self.assertNotIn(private, dumped)

    def test_the_network_tree_has_bridges_their_uplink_and_their_guests_with_rates_from_the_counters(self):
        get, cache = FakePmx(), {}
        first = self.page(get, cache, 1000.0)["net"]
        self.assertEqual(
            first,
            [
                {
                    "name": "vmbr0",
                    "uplink": "enp3s0",
                    "speed": 1000,
                    "up": True,
                    "guests": [
                        {"id": 100, "name": "adguard", "type": "ct"},
                        {"id": 101, "name": "homeassistant", "type": "vm"},
                    ],
                }
            ],
        )
        get.count(None, 20000)  # 20 kB in and 10 kB out on every interface over the next 10 s
        net = self.page(get, cache, 1010.0)["net"][0]
        self.assertEqual((net["rx"], net["tx"]), (2000, 1000))
        self.assertEqual([(g["rx"], g["tx"]) for g in net["guests"]], [(2000, 1000), (2000, 1000)])
        get.data["/api/network"]["vm_lxc_interfaces"][0]["bytes_recv"] = 5  # adguard restarted: no rate this time
        guests = self.page(get, cache, 1020.0)["net"][0]["guests"]
        self.assertNotIn("rx", guests[0])

    def test_the_guests_are_every_vm_and_container_with_cpu_memory_and_traffic(self):
        get, cache = FakePmx(), {}
        self.page(get, cache, 1000.0)
        get.count(None, 20000)
        guests = self.page(get, cache, 1010.0)["guests"]
        self.assertEqual(
            [(g["id"], g["type"], g["status"]) for g in guests],
            [(100, "ct", "running"), (101, "vm", "running"), (105, "vm", "stopped")],
        )
        self.assertEqual(
            {k: guests[1][k] for k in ("name", "cpu", "mem", "maxmem", "rx", "tx")},
            {"name": "homeassistant", "cpu": 4.3, "mem": 2952790016, "maxmem": 4294967296, "rx": 2000, "tx": 1000},
        )
        self.assertNotIn("rx", guests[2])

    def test_disks_pools_storages_sensors_and_ups(self):
        got = self.page()
        self.assertEqual(
            got["disks"],
            [
                {
                    "name": "nvme0n1",
                    "model": "Samsung SSD 980 PRO 1TB",
                    "health": "healthy",
                    "smart": "passed",
                    "temp": 41,
                    "wear": 3,
                    "hours": 15123,
                }
            ],
        )
        self.assertEqual(got["pools"], [{"name": "rpool", "health": "ONLINE", "cap": 22, "frag": 4}])
        self.assertEqual(
            [(s["name"], s["status"], s["pct"]) for s in got["storages"]],
            [("local", "active", 22.8), ("local-zfs", "active", 22.9), ("nas-backup", "error", 0.0)],
        )
        self.assertEqual(
            got["temps"],
            [
                {"name": "CPU Package", "now": 46, "high": 80, "crit": 100},
                {"name": "NVMe SSD", "now": 42, "high": 82, "crit": 85},
            ],
        )
        self.assertEqual(got["fans"], [{"name": "CPU Fan", "rpm": 812}])
        self.assertEqual(got["ups"], {"name": "ups", "status": "OL", "charge": 100, "runtime": 2520, "load": 12})

    def test_alerts_are_the_health_checks_the_active_errors_failed_tasks_and_notifications(self):
        got = self.page()
        checks = {c["name"]: (c["status"], c.get("reason")) for c in got["checks"]}
        self.assertEqual(len(checks), 10)
        self.assertEqual(checks["storage"], ("WARNING", "nas-backup unavailable"))
        self.assertEqual(checks["updates"], ("INFO", "3 updates pending"))
        self.assertEqual(
            got["alerts"],
            [{"severity": "WARNING", "reason": "Storage nas-backup (nfs) is not available", "since": "12-07 22:01"}],
        )
        self.assertEqual(
            got["tasks"],
            [
                {
                    "type": "qmstart",
                    "vmid": "105",
                    "status": "start failed: QEMU exited with code 1",
                    "end": "12-07 18:22",
                }
            ],
        )
        self.assertEqual(
            got["notes"], [{"severity": "WARNING", "title": "pve: Storage warning", "sent": "12-07 22:06"}]
        )

    def test_heavy_reads_wait_their_period_and_failed_extras_keep_the_page(self):
        get, cache = FakePmx(), {}
        for now in (1000.0, 1010.0, 1020.0):
            self.page(get, cache, now)
        self.assertEqual(get.paths.count("/api/storage"), 1)  # runs smartctl: every 5 min
        self.assertEqual(get.paths.count("/api/system"), 3)
        get.data["/api/health/full?cached=1"] = OSError("GET /api/health/full: HTTP 503")  # just after a restart
        get.data["/api/storage"] = OSError("timeout")
        got = self.page(get, cache, 1400.0)
        self.assertEqual((got["health"], got["disks"][0]["name"]), ("WARNING", "nvme0n1"))  # the last good ones
        fresh = self.page(FakePmx(**{"/api/storage": OSError("timeout"), "/api/hardware/live": OSError("x")}))
        self.assertFalse({"disks", "pools", "temps", "fans", "ups"} & fresh.keys())  # no data, not "none"
        with self.assertRaises(OSError):
            self.page(FakePmx(**{"/api/network": OSError("down")}))  # a read the page needs

    def test_a_kept_reply_is_dropped_once_too_old_rather_than_shown_as_live(self):
        get, cache = FakePmx(), {}
        self.page(get, cache, 1000.0)
        for path in ("/api/health/full?cached=1", "/api/storage", "/api/hardware/live"):
            get.data[path] = OSError("HTTP 503")  # a stuck health collector, a hung smartctl, a UPS timing out
        soon = self.page(get, cache, 1060.0)
        self.assertEqual(
            (soon["health"], soon["temps"][0]["name"], soon["disks"][0]["name"]), ("WARNING", "CPU Package", "nvme0n1")
        )
        later = self.page(get, cache, 1000.0 + 15 * 60 + 1)
        self.assertFalse({"health", "summary", "checks", "alerts", "temps", "disks", "pools"} & later.keys())

    def test_a_failing_read_is_retried_on_its_own_period_not_every_poll(self):
        get, cache = FakePmx(), {}
        self.page(get, cache, 1000.0)
        get.data["/api/storage"] = OSError("smartctl timed out")  # slow on the host: don't ask 30 times as often
        for now in range(1300, 1600, 10):
            self.page(get, cache, float(now))
        self.assertEqual(get.paths.count("/api/storage"), 2)  # at 1000, then once at 1300
        self.page(get, cache, 1600.0)
        self.assertEqual(get.paths.count("/api/storage"), 3)

    def test_a_refused_extra_read_only_loses_its_part_of_the_page(self):
        got = self.page(FakePmx(**{"/api/events?limit=30": PermissionError("GET /api/events: HTTP 403")}))
        self.assertEqual((got["state"], "tasks" in got, len(got["guests"])), ("ok", False, 3))
        with self.assertRaises(PermissionError):
            self.page(FakePmx(**{"/api/system": PermissionError("GET /api/system: HTTP 401")}))

    def test_emoji_the_screen_fonts_lack_are_left_out(self):
        notes = {
            "history": [
                {"severity": "WARNING", "title": "\U0001f6a8 apollo: Authentication failure", "sent_at": ""},
                {"severity": "WARNING", "title": "\u26a0\ufe0f apollo: LXC rootfs near full", "sent_at": ""},
            ]
        }
        got = self.page(FakePmx(**{"/api/notifications/history?limit=10": notes}))
        self.assertEqual(
            [n["title"] for n in got["notes"]], ["apollo: Authentication failure", "apollo: LXC rootfs near full"]
        )

    def test_odd_values_are_dropped_not_served(self):
        vms = [{"vmid": "x"}, "junk", {"vmid": 7, "name": "n" * 99, "type": "lxc", "cpu": "lots", "status": None}]
        got = self.page(FakePmx(**{"/api/vms": vms, "/api/storage": {"disks": ["junk", {"temperature": 0}]}}))
        self.assertEqual(got["guests"], [{"id": 7, "name": "n" * 24, "type": "ct", "status": ""}])
        self.assertEqual(got["disks"], [{"name": "", "model": "", "health": "", "smart": ""}])

    def test_a_connection_the_monitor_closed_is_opened_again(self):
        ports = []

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"  # promises keep-alive, then hangs up after each reply

            def do_GET(self):
                ports.append(self.client_address[1])
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")
                self.close_connection = True

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            get = a.proxmenux(f"http://127.0.0.1:{srv.server_address[1]}", "t")
            self.assertEqual([get("/api/system") for _ in range(3)], [{}, {}, {}])
            self.assertEqual(len(set(ports)), 3)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_the_monitor_is_read_over_one_connection_with_the_token(self):
        srv = FakeProxMenux({"/api/system": {"hostname": "pve"}, "/api/vms": []})
        try:
            get = a.proxmenux(srv.url, FakeProxMenux.TOKEN)
            self.assertEqual((get("/api/system"), get("/api/vms")), ({"hostname": "pve"}, []))
        finally:
            srv.close()


if __name__ == "__main__":
    unittest.main()


# --- the Mining page, from a luckypool.io pool --------------------------------------------------------------------

POOL = json.loads((pathlib.Path(__file__).parent / "mock" / "luckypool.json").read_text())
LAST_SHARE = 1796737152  # the wallet's last share in the fixture, in seconds


def mined(kept=None, now=LAST_SHARE + 60, **wallet):
    stats, mine = copy.deepcopy(POOL["stats"]), copy.deepcopy(POOL["wallet"])
    mine.update(wallet)
    return a.mining_page(stats, mine, {} if kept is None else kept, now, "pearl.luckypool.io")


class MiningPageTest(unittest.TestCase):
    def test_the_wallet_its_balance_and_earnings_are_served_in_coins_and_seconds(self):
        m = mined()
        self.assertEqual((m["state"], m["coin"], m["price"]), ("ok", "PRL", 1.3099))
        self.assertEqual((m["hashrate"], m["shares"], m["last_share"]), (0, 3926, LAST_SHARE))
        self.assertEqual(m["avg"], {"1h": 0, "6h": 68379502705891, "24h": 98787039099051})
        self.assertEqual(
            m["balance"], {"pending": 1.35583714, "locked": 0.19508819, "paid": 5.00307208, "threshold": 5.0}
        )
        self.assertEqual(m["earned"][0], {"period": "1h", "blocks": 1, "amount": 0.01524638})
        self.assertEqual([e["period"] for e in m["earned"]], ["1h", "6h", "12h", "24h", "48h", "72h"])
        self.assertEqual(m["history"][-1], [1796737299, 89214164046959, 7])
        self.assertEqual(len(m["history"]), 6)
        self.assertEqual(m["payments"], [{"time": 1796608802, "amount": 5.00307208}])
        self.assertEqual(m["rewards"][0], {"height": 154277, "time": 1796741807, "amount": 0.01524638})
        self.assertNotIn("prl1", json.dumps(m))  # nor tx or block hashes: nothing the page does not show

    def test_the_pool_the_network_and_the_price_history(self):
        m = mined()
        self.assertEqual(
            m["pool"],
            {
                "name": "pearl.luckypool.io",
                "hashrate": 6673159415828466000,
                "miners": 4026,
                "workers": 24074,
                "blocks": 6924,
                "last_block": 1796740546,
                "fee": 1,
                "effort": 0.888,
            },
        )
        self.assertEqual(
            m["network"],
            {
                "height": 154296,
                "difficulty": 295501235106612350,
                "hashrate": 95330551765952770000,
                "reward": 2109.9418343,
                "block_time": 212.1,
            },
        )
        self.assertEqual(m["prices"][-1], [1796742098, 1.3])
        self.assertEqual(len(m["prices"]), 6)

    def test_each_worker_is_served_with_its_rig_and_broken_entries_are_dropped(self):
        m = mined()
        self.assertEqual([w["name"] for w in m["workers"]], ["bad", "rig01", "rig02"])
        self.assertEqual(
            m["workers"][1],
            {
                "name": "rig01",
                "hashrate": 9512345678901,
                "avg": {"1h": 9400000000000, "6h": 9300000000000, "24h": 9100000000000},
                "last_share": LAST_SHARE,
                "since": LAST_SHARE - 86400,
                "login": LAST_SHARE - 3600,
                "agent": "SRBMiner-MULTI/2.9.8",
                "region": "EU",
                "devices": ["NVIDIA GeForce RTX 4090", "NVIDIA GeForce RTX 4090"],
            },
        )
        self.assertEqual(m["workers"][0], {"name": "bad", "hashrate": 0, "avg": {}})

    def test_a_worker_the_pool_stops_listing_stays_at_zero_until_a_day_after_its_last_share(self):
        workers = {}
        mined(workers)
        m = mined(workers, LAST_SHARE + 7200, workers=[])
        self.assertEqual([(w["name"], w["hashrate"]) for w in m["workers"]], [("rig01", 0), ("rig02", 0)])
        self.assertEqual(m["workers"][0]["avg"], {})  # its averages are the pool's to say
        self.assertEqual([w["name"] for w in mined(workers, LAST_SHARE + 86401, workers=[])["workers"]], [])

    def test_odd_values_are_dropped_not_served(self):
        m = mined(stats={"hashrate": "fast", "paid": None, "hashrateAvg": [], "lastShare": "soon"}, payments=["x", 3])
        self.assertEqual((m["hashrate"], m["avg"], m["balance"], m["payments"]), (0, {}, {}, []))
        self.assertNotIn("last_share", m)


class MiningRefreshTest(unittest.TestCase):
    def test_one_failed_poll_keeps_the_page_and_the_third_serves_offline(self):
        feed, static = {}, [{"title": "Agents", "agents": []}]

        def broken():
            raise OSError("no route")

        def good():
            return copy.deepcopy(POOL["stats"]), copy.deepcopy(POOL["wallet"])

        self.assertIsNone(a.mining_refresh(feed, static, good, "pearl.luckypool.io"))
        pages = json.loads(feed["body"])["pages"]
        self.assertEqual([p["title"] for p in pages], ["Agents", "Mining"])
        for _ in range(2):
            self.assertIsInstance(a.mining_refresh(feed, static, broken, "pearl.luckypool.io"), OSError)
            self.assertEqual(json.loads(feed["body"])["pages"][1]["mining"]["state"], "ok")
        a.mining_refresh(feed, static, broken, "pearl.luckypool.io")
        self.assertEqual(json.loads(feed["body"])["pages"][1], {"title": "Mining", "mining": {"state": "offline"}})

    def test_a_wallet_the_pool_does_not_know_has_its_own_state(self):
        def unknown():
            raise FileNotFoundError("GET /api/stats_address: HTTP 404")

        feed = {}
        a.mining_refresh(feed, [], unknown, "pearl.luckypool.io")
        self.assertEqual(json.loads(feed["body"])["pages"][1]["mining"], {"state": "unknown wallet"})

    def test_the_pool_is_read_over_http_with_the_wallet_in_the_query(self):
        asked = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(self.path)
                path, _, query = self.path.partition("?")
                known = urllib.parse.parse_qs(query).get("address") == ["prl1abc+NOCKxyz"]
                reply = {"/api/stats": POOL["stats"], "/api/stats_address": POOL["wallet"] if known else None}.get(path)
                data = json.dumps(reply or {"error": "Address not found"}).encode()
                self.send_response(200 if reply else 404)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}/"
        try:
            stats, mine = a.luckypool(url, "prl1abc+NOCKxyz")()
            self.assertEqual((stats["config"]["symbol"], mine["stats"]["acceptedShares"]), ("PRL", "3926"))
            with self.assertRaises(FileNotFoundError):
                a.luckypool(url, "prl1unknown")()
            with self.assertRaises(OSError) as moved:  # the pool's stats gone: the pool's fault, not the wallet's
                a.luckypool(url + "elsewhere/", "prl1abc+NOCKxyz")()
            self.assertNotIsInstance(moved.exception, FileNotFoundError)
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(asked[0], "/api/stats")
        for bad in (("ftp://pool", "prl1abc"), (url, "prl1 abc&x=1"), (url, "")):
            with self.assertRaises(ValueError, msg=bad):
                a.luckypool(*bad)


# --- the Music page ----------------------------------------------------------------------------------------------

NOW_PLAYING = {
    "state": "playing",
    "player": "Spotify",
    "title": "Lanterns  Over\tthe Harbour 🎵",
    "artist": "The Example Quartet",
    "album": "Placeholder Sessions, Vol. 2",
    "length": 245.0,
    "position": 102.0,
    "cover": "abc",
    "can_previous": True,
    "can_next": True,
    "can_seek": True,
    "token": SECRET,
}


WEBP = bytes.fromhex(  # 40x40 green, lossless, made by Pillow
    "5249464622000000574542505650384c150000002f27c0090007d0ff88fe078084f0ffbc1ad1ffd40000"
)


def png(colour=(128, 128, 128), size=(40, 40)):
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "PNG")
    return out.getvalue()


class FakeBridge:
    """call() for a music bridge: answers /now with now, /cover with cover (raises when it is an exception)."""

    def __init__(self, now=None, cover=b""):
        self.now, self.cover, self.asked = dict(now or NOW_PLAYING), cover, []

    def __call__(self, path, method="GET", limit=a.MAX_BODY):
        self.asked.append((method, path))
        if isinstance(self.now, Exception):
            raise self.now
        if path == "/cover":
            if isinstance(self.cover, Exception):
                raise self.cover
            return self.cover
        if method == "POST":
            self.now["state"] = "paused" if path == "/play-pause" else self.now["state"]
        return json.dumps(self.now).encode()


class MusicFieldsTest(unittest.TestCase):
    def test_each_field_is_built_and_cleaned_and_nothing_else_passes(self):
        got = a.music_fields(NOW_PLAYING, "hades")
        self.assertEqual(got["title"], "Lanterns Over the Harbour")
        self.assertEqual((got["length"], got["position"], got["can_seek"]), (245.0, 102.0, True))
        self.assertNotIn("token", got)
        self.assertNotIn("cover", got)  # the aggregator names its own dithered picture
        odd = a.music_fields({"state": "paused", "title": "x" * 999, "length": "1", "position": -5, "can_next": 1}, "h")
        self.assertEqual((len(odd["title"]), odd["length"], odd["position"], odd["can_next"]), (200, None, 0, False))
        self.assertEqual(a.music_fields({"state": "playing", "length": float("inf")}, "h")["length"], None)
        for live in (1e6, 9.2e12):  # a live stream in Brave
            self.assertEqual(a.music_fields({"state": "playing", "length": live}, "h")["length"], None)
        self.assertEqual(a.music_fields({"state": "playing", "length": 40 * 3600.0}, "h")["length"], 144000.0)
        self.assertEqual(a.music_fields({"state": "rm -rf"}, "h"), {"state": "stopped", "host": "h"})
        with self.assertRaises(AttributeError):
            a.music_fields(["not", "an", "object"], "h")


@unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow, like the camera")
class CoverFrameTest(unittest.TestCase):
    def test_each_channel_takes_three_levels_in_the_screens_phase(self):
        from PIL import Image

        img = Image.new("RGB", (8, 8))
        img.putdata([(x * 32, y * 32, 200) for y in range(8) for x in range(8)])
        out = io.BytesIO()
        img.save(out, "PNG")
        got = a.cover_frame(out.getvalue(), (8, 8), 30)
        for y in range(8):
            for x in range(8):
                t = (a.BAYER[(y + 30) & 3][x & 3] + 0.5) / 16
                r, g, b = ((0, 128, 255)[min(max(int(v / 255 * 2 + t), 0), 2)] for v in (x * 32, y * 32, 200))
                want = ((r >> 3) << 11 | (g >> 2) << 5 | b >> 3).to_bytes(2, "little")
                self.assertEqual(got[(y * 8 + x) * 2 : (y * 8 + x + 1) * 2], want, (x, y))

    def test_the_picture_fills_the_square_and_is_cut_at_the_centre(self):
        from PIL import Image

        img = Image.new("RGB", (400, 200), (255, 0, 0))
        img.paste((0, 255, 0), (100, 0, 300, 200))
        out = io.BytesIO()
        img.save(out, "PNG")
        got = a.cover_frame(out.getvalue())
        self.assertEqual(len(got), 200 * 200 * 2)
        self.assertEqual({got[k : k + 2] for k in range(0, len(got), 2)}, {b"\xe0\x07"})  # all green
        with self.assertRaises(OSError):
            a.cover_frame(b"not a picture")

    def test_a_webp_picture_is_refused_unread(self):
        with self.assertRaises(OSError):  # a Pillow that reads WebP here still must not: on the B+ it dies with SIGILL
            a.cover_frame(WEBP)


class MusicTest(unittest.TestCase):
    def music(self, bridge, covers=True):
        m = a.Music(bridge, "hades", covers)
        self.clock = [100.0]
        m.clock = lambda: self.clock[0]
        return m

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow, like the camera")
    def test_a_read_serves_the_track_and_its_picture_moving_the_position_on(self):
        bridge = FakeBridge(cover=png())
        m = self.music(bridge)
        n = m.covers_read
        self.assertEqual(m.page(), {"state": "offline", "host": "hades"})
        m.read()
        self.clock[0] += 2.5
        page = m.page()
        self.assertEqual(
            (page["state"], page["title"], page["position"]), ("playing", "Lanterns Over the Harbour", 104.5)
        )
        self.assertEqual((page["cover"], len(m.cover)), (f"cover.rgb565?{n + 1}", 200 * 200 * 2))
        self.clock[0] += 1000
        self.assertEqual(m.page()["position"], 245.0)  # never past the end
        m.read()
        self.assertEqual(bridge.asked.count(("GET", "/cover")), 1)  # the same picture is not fetched again
        bridge.now |= {"cover": "def", "state": "paused"}
        m.read()
        self.clock[0] += 5
        self.assertEqual((m.page()["cover"], m.page()["position"]), (f"cover.rgb565?{n + 2}", 102.0))

    def test_a_picture_that_fails_shows_the_record_and_is_tried_again(self):
        bridge = FakeBridge(cover=OSError("timed out"))
        m = self.music(bridge)
        m.read()
        self.assertNotIn("cover", m.page())
        m.read()
        self.assertEqual(bridge.asked.count(("GET", "/cover")), 2)
        m = self.music(FakeBridge(cover=b"never fetched"), covers=False)  # without Pillow
        m.read()
        self.assertEqual((m.page().get("cover"), m.cover), (None, None))

    @unittest.skipUnless(importlib.util.find_spec("PIL"), "needs Pillow, like the camera")
    def test_a_track_whose_picture_fails_shows_the_record_not_the_last_tracks_picture(self):
        bridge = FakeBridge(cover=png())
        m = self.music(bridge)
        m.read()
        self.assertIn("cover", m.page())
        bridge.now["cover"], bridge.cover = "def", FileNotFoundError("GET /cover: HTTP 404")
        m.read()
        self.assertNotIn("cover", m.page())
        self.assertIsNone(m.cover)  # GET /cover.rgb565 is then a 404
        m.read()
        self.assertEqual(bridge.asked.count(("GET", "/cover")), 3)  # tried again
        bridge.cover = png((0, 0, 0))
        m.read()
        self.assertIn("cover", m.page())

    def test_pictures_are_named_anew_after_a_restart(self):
        names = {self.music(FakeBridge()).covers_read for _ in range(3)}
        self.assertEqual(len(names), 3)

    def test_nothing_playing_has_no_picture_and_hades_is_offline_from_the_second_failed_read(self):
        bridge = FakeBridge({"state": "stopped", "cover": "abc"})
        m = self.music(bridge)
        m.read()
        self.assertEqual(m.page(), {"state": "stopped", "host": "hades"})
        self.assertEqual(bridge.asked, [("GET", "/now")])
        feed = {}
        bridge.now = OSError("no route to host")
        self.assertIsInstance(a.music_refresh(feed, [], m), OSError)
        self.assertEqual(feed["music"]["music"]["state"], "stopped")  # one failed read keeps the page
        a.music_refresh(feed, [], m)
        self.assertEqual(feed["music"]["music"], {"state": "offline", "host": "hades"})
        self.assertEqual([p["title"] for p in json.loads(feed["body"])["pages"]], ["Agents", "Music"])

    def test_a_command_is_passed_on_and_its_answer_is_the_page(self):
        bridge = FakeBridge(cover=OSError("none"))
        m = self.music(bridge)
        self.assertEqual(m.command("play-pause")["state"], "paused")
        m.command("seek", 61.25)
        self.assertEqual(bridge.asked[0::2], [("POST", "/play-pause"), ("POST", "/seek?to=61.250")])

    def test_bridge_urls_and_token(self):
        seen = []

        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                seen.append((self.command, self.path, self.headers["Authorization"]))
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"{}")

            def log_message(self, *args):
                pass

        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            call = a.music_bridge(f"http://127.0.0.1:{srv.server_address[1]}/", "tok")
            self.assertEqual(call("/next", "POST"), b"{}")
        finally:
            srv.shutdown()
            srv.server_close()
        self.assertEqual(seen, [("POST", "/next", "Bearer tok")])
        with self.assertRaises(ValueError):
            a.music_bridge("hades:8765", "tok")
        hosts = ("http://hades.local:8765", "http://10.2.0.2:8765/", "http://[fd00::2]:8765")
        self.assertEqual([a.music_host(u) for u in hosts], ["hades", "10.2.0.2", "fd00::2"])


class MusicServerTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge(cover=OSError("none"))
        self.music = a.Music(self.bridge, "hades")
        self.music.read()
        self.srv = a.make_server("127.0.0.1", 0, {"body": b"{}", "music_bridge": self.music})
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def test_the_pi_reads_the_page_and_asks_for_a_fresh_read(self):
        self.assertFalse(self.music.wanted.is_set())
        page = json.loads(d.fetch(f"{self.url}/music.json", 2))
        self.assertEqual((page["state"], page["host"]), ("playing", "hades"))
        self.assertTrue(self.music.wanted.is_set())
        with self.assertRaises(ValueError):
            d.fetch(f"{self.url}/cover.rgb565", 2)  # 404: no picture
        self.music.cover = b"\0" * 80000
        self.assertEqual(len(d.fetch(f"{self.url}/cover.rgb565?3", 2, 1 << 17)), 80000)

    def test_commands(self):
        page = json.loads(d.fetch(f"{self.url}/music/play-pause", 2, method="POST"))
        self.assertEqual(page["state"], "paused")
        d.fetch(f"{self.url}/music/seek?to=12.5", 2, method="POST")
        for bad in ("/music/seek", "/music/seek?to=-1", "/music/seek?to=inf", "/music/quit", "/next", "/music/"):
            with self.assertRaises(ValueError, msg=bad):
                d.fetch(self.url + bad, 2, method="POST")
        self.assertEqual([p for m, p in self.bridge.asked if m == "POST"], ["/play-pause", "/seek?to=12.500"])
        self.bridge.now = OSError("hades went away")
        with self.assertRaises(ValueError):
            d.fetch(f"{self.url}/music/next", 2, method="POST")  # 502

    def test_without_a_music_bridge_there_is_nothing_to_command(self):
        srv = a.make_server("127.0.0.1", 0, {"body": b"{}"})
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            for path, method in (("/music/next", "POST"), ("/music.json", "GET"), ("/cover.rgb565", "GET")):
                with self.assertRaises(ValueError):
                    d.fetch(f"http://127.0.0.1:{srv.server_address[1]}{path}", 2, method=method)
        finally:
            srv.shutdown()
            srv.server_close()
