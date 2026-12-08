import json
import pathlib
import tempfile
import unittest

import agents_scene as sc
import dashboard as d
from test_dashboard import psf2

SHIPPED = pathlib.Path(__file__).resolve().with_name("assets") / "agents"
NAMES = ["Atlas", "Daedalus", "Iris", "Argus", "Talos", "Ariadne", "Janus"]


def fonts():
    """8x16 and 6x12 fonts whose '?' (every glyph) is a solid block."""
    return tuple(d.Font(psf2([[(1 << w) - 1] * h], w, h, {0: "?"})) for w, h in ((8, 16), (6, 12)))


def pbm(w, rows):
    stride = (w + 7) // 8
    return b"P4\n%d %d\n" % (w, len(rows)) + b"".join((r << (stride * 8 - w)).to_bytes(stride, "big") for r in rows)


def write_art(root, **manifest):
    """A small complete art set: plates that differ per mood on line 0, 3-frame halo and keys strips."""
    m = {
        "version": 4,
        "colors": {"paper": [0, 0, 0], "ink": [255, 255, 255]},
        "plates": {k: f"plate_{k}.pbm" for k in sc.MOODS},
        "layers": {
            "body": {
                "file": "body.pbm",
                "mask": "mask.pbm",
                "x": 48,
                "y": 23,
                "w": 16,
                "h": 8,
                "frames": 3,
                "moods": {"working": [0, 1], "idle": [2], "blocked": [2]},
            },
            "keys": {"file": "keys.pbm", "x": 192, "y": 140, "w": 16, "h": 4, "frames": 3},
        },
    }
    m.update(manifest)
    (root / "manifest.json").write_text(json.dumps(m))
    for k, mood in enumerate(sc.MOODS):
        (root / f"plate_{mood}.pbm").write_bytes(pbm(sc.W, [1 << k] + [0] * (sc.H - 1)))
    (root / "body.pbm").write_bytes(pbm(16, [0xFFFF] * 24))
    (root / "mask.pbm").write_bytes(pbm(16, [0x0FF0] * 8))
    (root / "keys.pbm").write_bytes(pbm(16, [0x0F0F] * 12))
    return root


class Screen:
    def __init__(self):
        self.buf, self.flushed = bytearray(sc.W * sc.H * 2), []

    def flush(self, y0, y1):
        self.flushed.append((y0, y1))


def feed(**status):
    return tuple((n, status.get(n, "idle"), "X-1" if status.get(n) == "working" else "", "") for n in NAMES)


class SpriteTest(unittest.TestCase):
    def test_art_has_ink_paper_and_transparent_pixels(self):
        s = sc.art("#. ", " #")
        self.assertEqual((s.w, s.h, s.bits, s.mask), (3, 2, [0b100, 0b010], [0b110, 0b010]))

    def test_big_doubles_every_pixel(self):
        s = sc.big(sc.art("#.", ".#"))
        self.assertEqual((s.w, s.bits), (4, [0b1100, 0b1100, 0b0011, 0b0011]))
        self.assertEqual(s.mask, [0b1111] * 4)

    def test_ellipse_is_symmetric_and_fills_its_middle(self):
        rows = sc.ellipse(9, 7)
        self.assertEqual(rows, rows[::-1])
        self.assertEqual(rows[3], 0b111111111)

    def test_closed_eye_is_a_line_at_the_bottom(self):
        s = sc._eye(13, 32, 1.0, False)
        self.assertEqual(s.bits[:-2], [0] * 30)
        self.assertEqual(s.bits[-2:], [(1 << 13) - 1] * 2)


class CanvasTest(unittest.TestCase):
    def setUp(self):
        self.c = sc.Canvas([0] * sc.H)
        self.c.compose()

    def test_only_changed_lines_are_reported(self):
        self.c.put("a", sc.art("##", "##"), 0, 10)
        self.assertEqual(self.c.compose(), [10, 11])
        self.c.put("a", sc.art("##", "##"), 0, 10)  # the same again
        self.assertEqual(self.c.compose(), [])
        self.c.drop("a")
        self.assertEqual(self.c.compose(), [10, 11])
        self.assertEqual(self.c.lines[10], 0)

    def test_higher_layers_cover_lower_ones_and_transparent_pixels_show_through(self):
        self.c.put("low", sc.art("###"), 0, 0, z=1)
        self.c.put("high", sc.art(". #"), 0, 0, z=2)
        self.c.compose()
        self.assertEqual(self.c.lines[0] >> (sc.W - 3), 0b011)

    def test_gold_layers_mark_their_ink_gold_until_a_plain_layer_covers_it(self):
        self.c.put("halo", sc.art("###"), 0, 0, z=1, gold=True)
        self.c.put("eye", sc.art(" #"), 0, 0, z=2)  # the space is transparent: the halo shows through
        self.c.compose()
        line = self.c.lines[0]
        self.assertEqual((line & sc.FULL) >> (sc.W - 3), 0b111)  # ink
        self.assertEqual((line >> sc.W) >> (sc.W - 3), 0b101)  # of which gold

    def test_sprites_are_clipped_at_the_edges(self):
        self.c.put("l", sc.art("###"), -2, 0)
        self.c.put("r", sc.art("###"), sc.W - 1, 1)
        self.c.put("b", sc.art("#", "#"), 0, sc.H - 1)
        self.c.compose()
        self.assertEqual(self.c.lines[0], 1 << (sc.W - 1))
        self.assertEqual(self.c.lines[1], 1)
        self.assertEqual(len(self.c.lines), sc.H)


class TextTest(unittest.TestCase):
    def test_durations_read_at_a_glance(self):
        self.assertEqual([sc.took(t) for t in (-5, 45, 720, 7500, 3 * 86400)], ["0s", "45s", "12m", "2h05", "3d"])
        self.assertEqual(sc.num("OLYMPUS-442"), "442")

    def test_characters_the_font_lacks_are_blank(self):
        tiny = sc.Glyphs(d.Font(psf2([[0b111111] * 12, [0] * 12], 6, 12, {0: "x", 1: " "})))
        self.assertEqual(tiny.line("x\U0001f4f1x"), tiny.line("x x"))


class SceneArtTest(unittest.TestCase):
    def test_shipped_art_loads(self):
        art = sc.SceneArt(str(SHIPPED), *fonts())
        self.assertTrue(all(len(p) == sc.H for p in art.plates.values()))
        self.assertEqual([len(art.frames[k][2]) for k in ("body", "keys")], [14, 12])

    def test_bad_art_is_rejected(self):
        cases = {
            "old version": {"version": 3},
            "frames larger than the strip": {
                "layers": {
                    "body": {"file": "body.pbm", "x": 48, "y": 23, "w": 16, "h": 8, "frames": 4, "moods": {}},
                    "keys": {"file": "keys.pbm", "x": 192, "y": 140, "w": 16, "h": 4, "frames": 3},
                }
            },
            "frames off the screen": {
                "layers": {
                    "body": {"file": "body.pbm", "x": 470, "y": 23, "w": 16, "h": 8, "frames": 3, "moods": {}},
                    "keys": {"file": "keys.pbm", "x": 192, "y": 140, "w": 16, "h": 4, "frames": 3},
                }
            },
        }
        for why, change in cases.items():
            with self.subTest(why), tempfile.TemporaryDirectory() as tmp, self.assertRaises(ValueError):
                sc.SceneArt(str(write_art(pathlib.Path(tmp), **change)), *fonts())
        with tempfile.TemporaryDirectory() as tmp:
            root = write_art(pathlib.Path(tmp))
            (root / "plate_idle.pbm").write_bytes(pbm(sc.W, [0] * 10))
            with self.assertRaises(ValueError):
                sc.SceneArt(str(root), *fonts())


class SceneTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.art = sc.SceneArt(str(write_art(pathlib.Path(self.tmp.name))), *fonts())
        self.screen = Screen()
        self.scene = sc.Scene(self.screen, self.art, seed=7)

    def tearDown(self):
        self.tmp.cleanup()

    def run_to(self, agents, until, t=0.0):
        """Draws at every wake up to `until`; returns the acts seen and the last time."""
        acts = set()
        while t < until:
            self.scene.draw(agents, t)
            acts.add(self.scene.act)
            t = max(self.scene.wake or until, t + 0.001)
        return acts, t

    def test_first_draw_paints_the_whole_screen_with_the_mood_plate(self):
        self.assertEqual(self.scene.draw(feed(), 0), [(0, sc.H)])
        self.assertEqual(self.scene.mood, "idle")
        self.assertEqual(self.scene.canvas.plate, self.art.plates["idle"])

    def test_mood_is_working_then_blocked_then_idle(self):
        cases = [
            (feed(Iris="working", Argus="error"), "working"),
            (feed(Argus="error"), "blocked"),
            (feed() + (("Apollo", "working", "", ""),), "working"),  # an agent without a nameplate still counts
            ((), "blocked"),  # no data yet
        ]
        for agents, mood in cases:
            with self.subTest(agents):
                scene = sc.Scene(Screen(), self.art, seed=1)
                scene.draw(agents, 0)
                self.assertEqual(scene.mood, mood)

    def test_nothing_repaints_until_the_wake_time(self):
        self.scene.draw(feed(), 0)
        wake = self.scene.wake
        self.assertGreater(wake, 0)
        self.assertEqual(self.scene.draw(feed(), wake - 0.06), [])

    def test_reset_repaints_everything(self):
        self.scene.draw(feed(), 0)
        self.scene.reset()
        self.assertEqual(self.scene.draw(feed(), 0), [(0, sc.H)])

    def test_partial_repaints_keep_the_screen_equal_to_the_scene(self):
        art = sc.SceneArt(str(SHIPPED), *fonts())
        screen = Screen()
        scene, t = sc.Scene(screen, art, seed=2), 0.0
        while t < 60:
            scene.draw(feed(Iris="working") if t < 30 else feed(Argus="error"), t)
            t = scene.wake
        full = b"".join(scene.line_rgb(v) for v in scene.canvas.lines)
        self.assertEqual(bytes(screen.buf), full)
        self.assertIn(sc._rgb565(*sc.GOLD), full)  # the halo, at least

    def test_same_seed_and_feed_give_the_same_frames(self):
        def film(seed):
            scene, out, t = sc.Scene(Screen(), self.art, seed=seed), [], 0.0
            for k in range(300):
                t = k / 10
                scene.draw(feed(Iris="working") if t > 5 else feed(), t)
                out.append(hash(tuple(scene.canvas.lines)))
            return out

        self.assertEqual(film(3), film(3))
        self.assertNotEqual(film(3), film(4))

    def px(self, x, y):
        o = (y * sc.W + x) * 2
        return bytes(self.screen.buf[o : o + 2])

    def test_a_line_is_coloured_ink_paper_and_gold_also_within_one_byte(self):
        gold, ink, paper = sc._rgb565(*sc.GOLD), sc._rgb565(255, 255, 255), sc._rgb565(0, 0, 0)
        v = 0xFFAA << (sc.W - 16) | 0xF0AA << (
            2 * sc.W - 16
        )  # ink: 8 px, then every other; gold: 4 of those 8, the rest
        self.assertEqual(self.scene.line_rgb(v, 0, 2), gold * 4 + ink * 4 + (gold + paper) * 4)
        self.assertEqual(self.scene.line_rgb(0xFF << (sc.W - 8), 0, 1), ink * 8)

    def test_the_halo_and_the_plates_of_working_agents_are_gold(self):
        gold, ink = sc._rgb565(*sc.GOLD), sc._rgb565(*self.art.colors["ink"])
        self.run_to(feed(Iris="working"), 20)
        bx, by, _ = self.art.frames["body"]
        self.assertEqual(self.px(bx + 4 + self.scene.offset[0], by + self.scene.offset[1]), gold)  # the halo
        x, _, y = self.scene.plates["Iris"]
        self.assertEqual(self.px(x, y + 1), gold)  # lit: Iris works
        x, w, y = self.scene.plates["Atlas"]
        self.assertEqual(self.px(x + w // 2, y + 5), ink)  # dim, its name in ink: Atlas is idle

    def test_an_agent_starting_wakes_the_pet_and_lights_its_plate(self):
        self.run_to(feed(), 10)
        self.scene.draw(feed(Iris="working"), 10)
        self.assertEqual(self.scene.events[:1], [("started", "Iris")])  # the wake reaction is already playing
        self.assertEqual(self.scene.act, "react_wake")
        acts, _ = self.run_to(feed(Iris="working"), 20, 10.01)
        self.assertIn("react_started", acts)
        self.assertEqual(self.scene.mood, "working")
        self.assertEqual(self.scene.canvas.layers["np:Iris"][3], self.scene.np_cache["Iris", "lit"])

    def test_finishing_blocking_and_unblocking_get_their_reactions(self):
        self.run_to(feed(Iris="working", Atlas="working"), 20)
        steps = [
            (feed(Iris="working", Atlas="error"), "react_blocked"),
            (feed(Iris="working", Atlas="idle"), "react_unblocked"),
            (feed(Atlas="idle"), "react_finished"),
        ]
        t, seen = 20.0, set()
        for agents, reaction in steps:
            acts, t = self.run_to(agents, t + 15, t)
            self.assertIn(reaction, acts)
            seen |= acts
        self.assertIn("react_sleep", seen)  # nobody works any more
        self.assertEqual(self.scene.mood, "idle")

    def test_a_burst_plays_a_few_reactions_not_one_per_agent(self):
        self.run_to(feed(), 5)
        self.scene.draw(feed(**dict.fromkeys(NAMES, "working")), 5)
        self.assertEqual(len(self.scene.events), 3)  # wake is playing; 3 of the 7 starts follow

    def test_losing_and_regaining_the_feed_is_one_reaction_each(self):
        self.run_to(feed(Iris="working"), 10)
        stale = tuple((n, "unknown", "", "no update from Multica") for n in NAMES)
        self.scene.draw(stale, 10)
        self.assertEqual(self.scene.act, "react_offline")
        self.assertEqual(self.scene.events, [])
        _, t = self.run_to(stale, 25, 10.01)
        self.scene.draw(feed(Iris="working"), t)
        self.assertEqual(self.scene.act, "react_online")

    def test_a_stale_feed_that_keeps_changing_is_still_one_reaction(self):
        self.run_to(feed(Iris="working"), 10)
        self.scene.draw(tuple((n, "unknown", "", "no update") for n in NAMES), 10)
        self.scene.draw(tuple((n, "unknown", "", "still no update") for n in NAMES), 10.5)
        self.assertEqual(self.scene.events, [])

    def test_quick_changes_wake_the_pet_once(self):
        self.run_to(feed(), 10)
        self.scene.draw(feed(Iris="working"), 10)
        self.scene.draw(feed(Iris="working", Talos="working"), 10.1)
        kinds = [k for k, _ in self.scene.events]
        self.assertNotIn("wake", kinds)  # already playing
        self.assertEqual(kinds, ["started", "started"])

    def test_work_starting_before_a_queued_sleep_still_wakes_the_pet(self):
        _, t = self.run_to(feed(Iris="working"), 20)
        self.scene.draw(feed(), t)  # Iris finishes: "finished" plays, "sleep" waits behind it
        self.scene.draw(feed(Talos="working"), t + 0.2)
        self.assertEqual([k for k, _ in self.scene.events], ["sleep", "wake", "started"])
        self.run_to(feed(Talos="working"), t + 20, t + 0.3)
        self.assertEqual(self.scene.mood, "working")

    def test_an_interrupted_act_leaves_nothing_behind(self):
        """Every act, cut off at several of its steps by a reaction, leaves no drawing or state of its own."""
        moods = {f.__name__: mood for mood, acts in sc.ACTS.items() for _, f in acts}
        changes = {
            "working": [(feed(Iris="working"), feed(Iris="working", Talos="working")), (feed(Iris="working"), feed())],
            "blocked": [(feed(Argus="error"), feed(Argus="error", Iris="working")), (feed(Argus="error"), feed())],
            "idle": [(feed(), feed(Iris="working")), (feed(), feed(Argus="error"))],
        }
        for name, mood in sorted(moods.items()):
            for before, after in changes[mood]:
                steps = sum(1 for _ in sc.animations()[name](sc.Scene(Screen(), self.art, seed=1))) if mood else 0
                for cut in sorted({0, 1, 2, steps // 2, max(steps - 1, 0)}):
                    with self.subTest(act=name, cut=cut, after=after[2][1]):
                        scene = sc.Scene(Screen(), self.art, seed=1)
                        scene.draw(before, 0)
                        scene.slots.pop("director")  # the act below stands in for the director
                        act = sc.animations()[name](scene)
                        for _ in range(cut):
                            next(act, None)
                        scene.canvas.compose()
                        t = 1.0
                        scene.draw(after, t)
                        while scene.reacting and t < 60:
                            t = scene.wake
                            scene.draw(after, t)
                        left = {"icon", "keys", "snot", "fly"} | ({"led"} if scene.mood != "idle" else set())
                        self.assertEqual(left & set(scene.canvas.layers), set())
                        self.assertIsNone(scene.eye["art"])
                        self.assertLessEqual(scene.spins, 2)
                        self.assertEqual([n for n in scene.canvas.layers if n.startswith("prop:")], [])
                        self.assertEqual((scene.offset, scene.mug_at), ((0, 0), sc.MUG_POS))

    def test_the_reaction_queue_stays_short(self):
        self.run_to(feed(), 5)
        t = 5.0
        for k in range(12):  # an agent changes every half second
            self.scene.draw(feed(**{NAMES[k % 7]: "working" if k % 2 else "error"}), t)
            t += 0.5
        self.assertLessEqual(len(self.scene.events), 4)

    def test_a_mood_change_cut_from_the_queue_still_lands(self):
        _, t = self.run_to(feed(Iris="working"), 10)
        self.scene.draw(feed(Iris="working", Atlas="error"), t)  # a reaction starts playing
        blocked = dict.fromkeys(("Atlas", "Argus", "Talos", "Janus"), "error")
        self.scene.draw(feed(**blocked), t + 0.5)  # queues alarm + 3 more
        self.scene.draw(feed(**blocked, Ariadne="error"), t + 1)  # pushes alarm out of the queue
        self.assertNotIn("alarm", [k for k, _ in self.scene.events])
        self.run_to(feed(**blocked, Ariadne="error"), t + 40, t + 1.1)
        self.assertEqual(self.scene.mood, "blocked")

    def test_nameplates_follow_the_feed(self):
        self.scene.draw(feed(), 0)
        self.assertEqual(list(self.scene.plates), NAMES)
        self.assertIs(self.scene.plate_font, self.art.small)
        more = feed() + tuple((n, "working", "X-3", "") for n in ("Mnemosyne", "Kairos", "Calliope"))
        self.scene.draw(more, 1)
        self.assertEqual(len(self.scene.plates), 10)
        self.assertIs(self.scene.plate_font, self.art.tiny)  # ten names only fit in the small font
        self.assertIn("np:Kairos", self.scene.canvas.layers)
        many = tuple((f"Agent{k:02d}", "idle", "", "") for k in range(16))
        self.scene.draw(many, 2)
        rows = {y for _, _, y in self.scene.plates.values()}
        self.assertEqual(len(rows), 2)  # sixteen take two rows
        self.assertNotIn("np:Kairos", self.scene.canvas.layers)
        self.assertTrue(all(x >= 0 and x + w <= sc.W for x, w, _ in self.scene.plates.values()))

    def test_the_monitor_shows_real_work(self):
        now = 1_800_000_000
        scene = sc.Scene(Screen(), self.art, seed=1, clock=lambda: now)
        agents = (
            sc.Agent("Iris", "working", "OLY-7", "Case", since=now - 720, done=3, failed=1),
            sc.Agent("Atlas", "working", "OLY-9", "Plan", since=now - 7500, done=1, queued=2),
            sc.Agent("Argus", "idle", last="OLY-5", last_at=now - 600),
        )
        scene.draw(agents, 0)
        shown = []
        scene.screen = lambda lines=(), **_: shown.append(list(lines))
        for name in ("act_board", "act_today", "act_longest", "act_queue"):
            for _ in sc.animations()[name](scene):
                pass
        self.assertIn(["at work:", "ATLAS    2h05", "IRIS      12m"], shown)
        self.assertIn(["today:", "done        4", "failed      1", "queued      2", "busy      2/3"], shown)
        self.assertIn(["longest run:", "ATLAS", "OLY-9", "2h05"], shown)
        self.assertIn(["waiting:", "ATLAS       2"], shown)

    def test_a_failed_run_is_not_celebrated(self):
        now = 1_800_000_000
        scene = sc.Scene(Screen(), self.art, seed=1, clock=lambda: now)
        scene.draw((sc.Agent("Iris", "working", "OLY-7", "x"), sc.Agent("Atlas", "working", "OLY-8", "y")), 0)
        scene.draw((sc.Agent("Iris", "idle", failed=1), sc.Agent("Atlas", "idle", done=1)), 1)
        self.assertEqual(scene.act, "react_failed")  # playing; the finish waits behind it
        self.assertEqual([k for k, _ in scene.events if k in ("failed", "finished")], ["finished"])
        self.assertEqual(scene.log[-2:], [(now, "Iris", "x", "OLY-7"), (now, "Atlas", "+", "OLY-8")])
        said = []
        scene.say = lambda text, *a, **k: said.append(text)
        for _ in sc.animations()["react_failed"](scene, "Iris"):
            pass
        self.assertTrue(said and not any("nice" in t for t in said))
        self.assertNotIn("prop:trophy", scene.canvas.layers)

    def test_a_failure_counted_a_poll_early_is_still_a_failure(self):
        scene = sc.Scene(Screen(), self.art, seed=1, clock=lambda: 1_800_000_000)
        scene.draw((sc.Agent("Iris", "working", "OLY-7", "x"),), 0)
        scene.draw((sc.Agent("Iris", "working", "OLY-7", "x", failed=1),), 1)  # the run failed between two reads
        scene.draw((sc.Agent("Iris", "idle", failed=1),), 2)
        self.assertEqual(scene.log[-1][2], "x")
        scene.draw((sc.Agent("Iris", "working", "OLY-8", "y", failed=1),), 3)
        scene.draw((sc.Agent("Iris", "idle", done=1, failed=1),), 4)  # this run went fine
        self.assertEqual(scene.log[-1][2], "+")

    def test_the_log_starts_from_what_was_finished_and_grows_with_the_feed(self):
        now = 1_800_000_000
        scene = sc.Scene(Screen(), self.art, seed=1, clock=lambda: now)
        weeks_ago = sc.Agent("Talos", "idle", last="OLY-1", last_at=now - 30 * 86400)
        scene.draw((sc.Agent("Iris", "idle", last="OLY-5", last_at=now - 60), sc.Agent("Atlas", "idle"), weeks_ago), 0)
        self.assertEqual(scene.log, [(now - 60, "Iris", "+", "OLY-5")])  # only today's finishes
        scene.draw((sc.Agent("Iris", "working", "OLY-6", "x"), sc.Agent("Atlas", "error")), 1)
        self.assertEqual(scene.log[1:], [(now, "Iris", ">", "OLY-6"), (now, "Atlas", "!", "")])
        self.assertEqual(sc.hhmm(1 << 62), "--:--")

    def test_every_act_and_reaction_plays_to_the_end(self):
        self.scene.draw(feed(Iris="working"), 0)
        for name, play in sc.animations().items():
            with self.subTest(name):
                args = ["working" if name == "react_online" else "Iris"] if name.startswith("react_") else []
                gen = play(self.scene, *args)
                for _ in range(500):
                    try:
                        self.assertGreater(next(gen), 0)
                    except StopIteration:
                        break
                    self.scene.canvas.compose()
                else:
                    self.fail("did not finish")

    def test_more_than_fifty_animations(self):
        self.assertGreater(len(sc.animations()), 50)
        self.assertEqual(len(set(sc.animations())), len(sc.animations()))

    def test_redraws_stay_within_the_budget(self):
        """Ten minutes with the shipped art: draws at most every TICK_MS, and on average well under the panel's
        limit of about 1800 lines a second (10 x 185, measured on the B+)."""
        art = sc.SceneArt(str(SHIPPED), *fonts())
        for agents in (feed(Iris="working", Talos="working"), feed(Argus="error"), feed()):
            with self.subTest(agents[2][1]):
                screen = Screen()
                scene, t, draws, last = sc.Scene(screen, art, seed=5), 0.0, 0, -1.0
                while t < 600:
                    scene.draw(agents, t)
                    self.assertGreaterEqual(round(t - last, 3), sc.TICK_MS / 1000)
                    last, draws = t, draws + 1
                    t = scene.wake
                lines = sum(b - a for a, b in screen.flushed[1:])
                self.assertLess(lines / 600, 1200)
                self.assertLess(draws / 600, 12)


class AgentsPageTest(unittest.TestCase):
    """The scene as a page of the dashboard."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        small, tiny = fonts()
        self.screen = d.Screen(sc.W, sc.H, bytearray(sc.W * sc.H * 2))
        art = sc.SceneArt(str(write_art(pathlib.Path(self.tmp.name))), small, tiny)
        self.dash = d.Dashboard(self.screen, small, sc.Scene(self.screen, art, seed=1))
        pages = d.normalise(
            {"pages": [{"title": "Lab", "items": [{"name": "nas"}]}, {"title": "Agents", "agents": []}]}
        )
        self.dash.set_data([pages[0], ("Agents", (), feed(Iris="working"))], 0)

    def tearDown(self):
        self.tmp.cleanup()

    def test_agents_page_draws_the_scene_fullscreen_and_animates(self):
        self.dash.draw(0)
        self.dash.swipe((400, 100), (100, 100))
        self.assertEqual(self.dash.draw(0), [(0, sc.H)])
        self.assertIsNotNone(self.dash.next_frame())

    def test_back_to_rows_repaints_rows_and_stops_animating(self):
        self.dash.swipe((400, 100), (100, 100))
        self.dash.draw(0)
        self.dash.swipe((400, 100), (100, 100))
        self.assertEqual(len(self.dash.draw(1)), d.ROWS)
        self.assertIsNone(self.dash.next_frame())
        self.dash.swipe((400, 100), (100, 100))
        self.assertIn((0, sc.H), self.dash.draw(2))  # the scene repaints in full

    def test_without_art_agents_show_as_rows(self):
        dash = d.Dashboard(self.screen, fonts()[0])
        pages = d.normalise({"pages": [{"title": "Agents", "agents": [{"name": "Hermes", "status": "working"}]}]})
        dash.set_data(pages, 0)
        self.assertEqual(dash.row(0), ("Hermes", "working", "busy", None))
        self.assertIsNone(dash.next_frame())


if __name__ == "__main__":
    unittest.main()
