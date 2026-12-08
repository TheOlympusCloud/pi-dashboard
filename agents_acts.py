"""What the pet on the Agents page does: its acts and its reactions to the agents' work.

An act is a generator function of the scene that yields how many ms to wait between its steps. Register it with
@act(mood, weight) for each mood it may play in (working, blocked, idle); the director picks among the acts of the
current mood by weight. A reaction is registered with @reaction(kind) and plays when the feed changes: started,
finished, blocked, unblocked, wake, sleep, alarm, offline, online. Adding an animation is adding one function here.
The scene's drawing helpers (look, screen, say, typing, rise, burst, ...) are documented in agents_scene.py.
"""

from agents_scene import (
    BIG,
    EYES,
    FULL,
    FX,
    HEAD,
    ICON_AT,
    LOG_LINES,
    MUG_POS,
    PLATES_Y,
    SNIPPETS,
    TEXT,
    Sprite,
    W,
    _eye,
    _wrap,
    act,
    ellipse,
    on_ink,
    reaction,
)

# --- acts while working ------------------------------------------------------------------------------------------


@act("working", 6)
def act_type_code(s):
    s.look("oval", dx=7, dy=-1)
    yield from s.typing(s.rng.choice(SNIPPETS))
    yield s.rng.randint(600, 1600)


@act("working", 2)
def act_fast_typing(s):
    s.look("soft", dx=8, dy=0)
    s.spin(99, 90)
    yield from s.typing(s.rng.choice(SNIPPETS), speed=(70, 140), typos=False)
    s.spin(0)
    s.look("oval")


@act("working", 3)
def act_read_task(s):
    if not s.tasks:
        return
    who, issue, title = s.tasks[s.cursor % len(s.tasks)]
    s.cursor += 1
    lines = [who.upper()[:13], issue[:13]] + _wrap(title, 13)[:3]
    s.screen(lines)
    for dy in (-2, 0, 2, 4, 6):  # reads line by line
        for dx in (3, 6, 9):
            s.look(dx=dx, dy=dy)
            yield 260
    yield 600


@act("working", 3)
def act_run_tests(s):
    rng = s.rng
    lines = ["$ make test", ""]
    s.screen(lines, cursor=True)
    yield 500
    for k in range(rng.randint(8, 13)):
        lines[1] += "."
        s.screen(lines)
        s.look(dx=6 + k % 3, dy=1)
        yield rng.randint(90, 260)
    if rng.random() < 0.15:
        s.screen(lines + ["1 FAILED"], invert=True)
        s.look("wide", dx=4, dy=-2)
        s.fx("q", s.rise("q", FX["q"], HEAD[0], HEAD[1] - 6, steps=6, wobble=0, ms=150))
        yield 1400
        s.look("oval", dx=7)
        yield from s.typing(["fix(test)", "  x = x + 1"], speed=(110, 220))
        lines = ["$ make test", "............", "all passed"]
    else:
        lines.append(f"{rng.randint(12, 96)} passed")
    s.screen(lines)
    s.look("oval", art_="happy")
    yield 1100
    s.look(art_=None)


@act("working", 2)
def act_build(s):
    lines = ["$ build", "[           ]"]
    for k in range(12):
        lines[1] = "[" + "#" * k + " " * (11 - k) + "]"
        s.screen(lines)
        s.look(dx=6, dy=0 if k % 6 else 2)
        yield s.rng.randint(120, 400)
    s.screen(lines + ["ok 3.2 MB"])
    s.fx("sp", s.burst("sp", 330, 60, n=5, sprite=FX["spark"], steps=5, spread=6))
    yield 900


@act("working", 2)
def act_git(s):
    steps = [
        ["$ git commit"],
        ["$ git commit", "[main 3f2a]"],
        ["$ git commit", "[main 3f2a]", "$ git push"],
        ["$ git commit", "[main 3f2a]", "$ git push", "-> origin ok"],
    ]
    for lines in steps:
        s.screen(lines, cursor=True)
        x, y, keys = s.art.frames["keys"]
        s.canvas.put("keys", keys[s.rng.randrange(1, len(keys))], x, y, 2)
        yield 500
        s.canvas.drop("keys")
        yield s.rng.randint(300, 700)
    s.look(art_="happy")
    yield 900
    s.look(art_=None)


@act("working", 2)
def act_review_diff(s):
    rng = s.rng
    pool = ["- old = 1", "+ new = 2", "  keep()", "- hack()", "+ fix()", "  return", "+ test()"]
    lines = ["@@ -12 +12 @@"]
    for _ in range(rng.randint(6, 10)):
        lines.append(rng.choice(pool))
        s.screen(lines)
        s.look(dx=rng.choice((3, 6, 9)), dy=rng.choice((-1, 2, 5)))
        yield rng.randint(300, 600)
    s.look(art_="happy" if rng.random() < 0.6 else None)
    yield 700
    s.look(art_=None)


@act("working", 1)
def act_grep(s):
    lines = ["$ grep TODO"]
    for k in range(s.rng.randint(3, 7)):
        lines.append(f"app.py:{s.rng.randint(10, 400)}")
        s.screen(lines)
        yield 220
    s.look(dx=6, dy=-3, lid=0.3)
    yield 1200
    s.look(lid=0.0)


@act("working", 2)
def act_tail_logs(s):
    lines = []
    for _ in range(s.rng.randint(12, 20)):
        lines.append(s.rng.choice(LOG_LINES))
        s.screen(lines)
        s.look(dx=7, dy=s.rng.choice((2, 3, 4)))
        yield s.rng.randint(110, 260)


@act("working", 1)
def act_deploy(s):
    spin = "|/-\\"
    for k in range(16):
        s.screen(["$ deploy", f"pushing {spin[k % 4]}"])
        yield 140
    s.screen(["$ deploy", "", "", "", "    live"])
    s.canvas.put("icon", BIG["check"], *ICON_AT["check"], 6)
    s.look(art_="star")
    s.fx("sp", s.burst("sp", 330, 100, n=6, sprite=FX["star"], steps=6, spread=7))
    yield 1400
    s.canvas.drop("icon")
    s.look(art_=None)


@act("working", 1)
def act_chart(s):
    rng = s.rng
    heights = [rng.randint(2, 9) for _ in range(6)]
    for k in range(1, 10):
        bars = [min(h, k) for h in heights]
        rows = ["".join("#" if b >= 10 - r else " " for b in bars for _ in (0, 1)) for r in range(1, 10)]
        rows = [r for r in rows if r.strip()] or [""]
        s.screen(["profile:"] + rows[-4:])
        yield 180
    s.look(dx=8, dy=1, lid=0.25)
    yield 1300
    s.look(lid=0.0)


@act("working", 1)
def act_debug(s):
    s.screen(["Traceback:", " line 42", "TypeError"], invert=True)
    s.look("wide", dx=5, dy=-1)
    s.fx("bang", s.rise("bang", FX["bang"], HEAD[0], HEAD[1] - 4, steps=5, dy=-2, wobble=0, ms=140))
    yield 1200
    s.say("hmm...", 1600, think=True)
    s.look("oval", dx=-6, dy=-6)
    yield 1500
    s.fx("bulb", s.rise("bulb", FX["bulb"], HEAD[0] + 2, HEAD[1] - 10, steps=6, dy=-1, wobble=0, ms=180))
    s.look("wide", dx=0, dy=-4)
    yield 700
    s.look("oval", dx=7)
    yield from s.typing(["int(x) + 1", "# fixed"], speed=(90, 180))


@act("working", 2)
def act_think(s):
    s.look(dx=-7, dy=-6)
    s.say("...", 2200, think=True)
    yield 900
    s.look(dx=-4, dy=-7)
    yield 1100
    s.fx("bulb", s.rise("bulb", FX["bulb"], HEAD[0], HEAD[1] - 10, steps=6, dy=-1, wobble=0, ms=160))
    s.look("wide", dx=2, dy=-3)
    yield 600
    s.look("oval", dx=7)
    yield from s.typing(s.rng.choice(SNIPPETS)[:2], speed=(70, 130), typos=False)


@act("working", 2)
@act("blocked", 1)
def act_glance(s):
    s.look(dx=0, dy=0)
    yield 1300
    if s.rng.random() < 0.4:  # a wink at whoever is watching
        s.canvas.put("eye0", _eye(13, 32, 1.0, False), EYES[0][0] - 6, EYES[0][1] - 16, 5)
        yield 300
        s.look()
    yield 700


@act("working", 2)
def act_team_check(s):
    working = [n for n, s in s.status.items() if s[0] == "working"] or list(s.plates)[:3]
    for name in working:
        x, w = s.plates[name]
        yield from s.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 700)
        s._plate(name, dy=-2)
        yield 200
        s._plate(name)
    yield from s.gaze(7, 0, 300)


@act("working", 1)
def act_stretch(s):
    s.look(art_="squint")
    s.spin(2, 70)
    yield 900
    s.look(art_=None, shape="wide")
    yield 300
    s.look("oval")
    yield 500


@act("working", 1)
def act_coffee(s):
    yield from s.gaze(9, 7, 900)
    s.say("coffee time", 1800)
    for k in range(4):
        s.fx(f"st{k}", s.rise(f"st{k}", FX["steam"], MUG_POS[0] + 4 + k * 3, MUG_POS[1] - 10, steps=8))
        yield 250
    s.look(art_="happy")
    yield 1000
    s.look(art_=None, dx=7, dy=-1)


@act("working", 1)
def act_hum(s):
    for k in range(4):
        s.fx(f"n{k}", s.rise(f"n{k}", FX["note"], HEAD[0] - 10 + k * 6, HEAD[1] - 4, steps=9, ms=140))
        yield 500
    yield from s.typing(s.rng.choice(SNIPPETS)[:2])


@act("working", 1)
def act_spin_up(s):
    s.spin(3, 100, -1)
    s.look("soft", dx=6, dy=2)
    yield 3000
    s.look("oval")


@act("working", 2)
def act_pair_review(s):
    others = [n for n, s in s.status.items() if s[0] == "working"]
    name = s.rng.choice(others) if others else None
    if name:
        x, w = s.plates[name]
        yield from s.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 900)
        s._plate(name, dy=-2)
    s.say(f"looks good, {name}" if name else "solo run today", 1800)
    s.look(art_="happy")
    yield 1400
    if name:
        s._plate(name)
    s.look(art_=None, dx=7, dy=-1)


@act("working", 1)
def act_benchmark(s):
    rng, ms = s.rng, s.rng.uniform(9, 14)
    lines = ["$ bench"]
    for k in range(1, 5):
        lines.append(f"v{k} {ms:5.1f} ms")
        s.screen(lines)
        ms *= rng.uniform(0.6, 0.85)
        yield 600
    s.look(art_="star")
    s.say("faster!", 1200)
    yield 1200
    s.look(art_=None)


@act("working", 1)
def act_refactor(s):
    lines = ["a = load()", "b = parse(a)", "c = check(b)", "save(c)", "# tidy"]
    s.screen(lines)
    yield 800
    for _ in range(4):
        i = s.rng.randrange(len(lines) - 1)
        lines[i], lines[i + 1] = lines[i + 1], lines[i]
        s.screen(lines)
        s.look(dx=s.rng.choice((4, 8)), dy=s.rng.choice((-2, 2, 5)))
        yield 500
    s.screen(["x = parse(", "  load())", "save(check(x))"])
    s.look(art_="happy")
    yield 1100
    s.look(art_=None)


@act("working", 2)
def act_read_docs(s):
    doc = ["README.md", "", "Install:", " make", "Usage:", " run --fast", "Notes:", " be kind", " to the Pi"]
    for k in range(len(doc) - 4):
        s.screen(doc[k : k + 5])
        for dx in (3, 7):
            s.look(dx=dx, dy=s.rng.choice((-2, 1, 4)), lid=0.25)
            yield 350
    s.look(lid=0.0)


@act("working", 1)
def act_daydream(s):
    s.look(dx=-8, dy=-7)
    s.say(s.rng.choice(["*a beach*", "*0 bugs*", "*more cores*", "*a nap*"]), 2000, think=True)
    yield 2100
    for v in (1.0, 0.0):  # snaps out of it
        s.look(lid=v)
        yield 120
    s.look(dx=7, dy=-1)


@act("working", 1)
def act_sneeze(s):
    s.look(art_="squint")
    yield 500
    s.say("achoo!", 1000)
    s.spin(1, 40)
    s.fx("sn", s.burst("sn", HEAD[0] - 20, HEAD[1] + 40, n=8, sprite=FX["dot"], steps=5, spread=6))
    yield 700
    s.look(art_=None, shape="wide")
    yield 400
    s.look("oval")


@act("working", 1)
def act_backup(s):
    for pct in range(0, 101, 10):
        s.screen(["$ backup", f"{pct:3d}%", "[" + "=" * (pct // 10) + " " * (10 - pct // 10) + "]"])
        yield 220
    s.screen(["$ backup", "100% safe"])
    yield 600


# --- acts while blocked ------------------------------------------------------------------------------------------


@act("blocked", 3)
def act_alarm(s):
    for k in range(6):
        s.screen(["", "", "", "", "  BLOCKED"], invert=k % 2 == 0)
        s.canvas.put("icon", on_ink(BIG["bang"]) if k % 2 == 0 else BIG["bang"], *ICON_AT["bang"], 6)
        yield 300
    s.canvas.drop("icon")
    s.fx("drop", s.rise("drop", FX["drop"], 88, 60, steps=8, dy=3, wobble=0, ms=150))
    yield 800


@act("blocked", 2)
def act_fret(s):
    for dx in (-8, 8, -8, 8, 0):
        s.look("round", dx=dx, dy=-1)
        yield 220
    s.say("?!", 1200, think=True)
    yield 1200


@act("blocked", 3)
def act_who_is_stuck(s):
    names = s.blocked_names()
    s.screen(["waiting on:"] + [n.upper() for n in names][:4])
    for name in names[:3]:
        if name in s.plates:
            x, w = s.plates[name]
            yield from s.gaze(max(-9, min(9, (x + w // 2 - 150) // 25)), 7, 900)
    yield from s.gaze(0, 0, 600)


@act("blocked", 2)
def act_sigh(s):
    s.look(lid=0.5)
    yield 700
    s.say("...", 1500, think=True)
    s.look(lid=1.0)
    yield 900
    s.look(lid=0.0)
    s.fx("drop", s.rise("drop", FX["drop"], 92, 64, steps=7, dy=3, wobble=0, ms=150))
    yield 900


@act("blocked", 1)
def act_tremble(s):
    for k in range(10):
        s.look("round", dx=1 if k % 2 else -1, dy=0)
        yield 80
    s.look(dx=0)
    yield 500


@act("blocked", 1)
def act_call_help(s):
    s.say("need a hand here", 2200)
    s.look("round", dx=0, dy=0)
    yield 2400


@act("blocked", 2)
def act_retry(s):
    spin = "|/-\\"
    for n in (1, 2, 3):
        for k in range(6):
            s.screen([f"retry {n}/3 {spin[k % 4]}"])
            yield 150
    s.screen(["retry 3/3", "still stuck"])
    s.look("round", lid=0.4)
    yield 1200
    s.look(lid=0.0)


@act("blocked", 2)
def act_ping(s):
    name = s.blocked_names()[0].lower()[:7]
    lines = [f"$ ping {name}"]
    for _ in range(3):
        lines.append(" ...no reply")
        s.screen(lines)
        yield 700
    s.fx("q", s.rise("q", FX["q"], HEAD[0], HEAD[1] - 6, steps=6, wobble=0, ms=160))
    yield 900


@act("blocked", 1)
def act_doodle(s):
    face = ["", "  o     o", "", "   .---.", "  /     \\"]
    for k in range(1, len(face) + 1):
        s.screen(face[:k])
        s.look(dx=7, dy=k - 2)
        yield 450
    yield 1000


# --- acts while idle ---------------------------------------------------------------------------------------------


@act("idle", 4)
def act_doze(s):
    s.look("slit", lid=0.0, dx=0, dy=2)
    yield 1500
    s.look(lid=1.0)
    for k in range(3):
        big = k % 2
        s.fx(f"z{k}", s.rise(f"z{k}", FX["Z" if big else "z"], HEAD[0] + k * 4, HEAD[1], 12, -3, 2, 200))
        yield 1100
    yield 1500


@act("idle", 2)
def act_deep_sleep(s):
    s.look("slit", lid=1.0, dx=0, dy=3)
    for k in range(5):
        s.fx(f"z{k}", s.rise(f"z{k}", FX["z"], HEAD[0], HEAD[1], 14, -3, 3, 220, grow=[FX["z"], FX["Z"]]))
        yield 1300


@act("idle", 2)
def act_snore_bubble(s):
    s.look("slit", lid=1.0)
    for r in (2, 3, 4, 5, 6, 7, 6, 7, 8):
        d = 2 * r + 1
        inner = [0] + [i << 1 for i in ellipse(d - 2, d - 2)] + [0]
        ring = [o & ~i for o, i in zip(ellipse(d, d), inner)]
        s.canvas.put("snot", Sprite(d, ring, ring), 104 - r, 128 - r, 7)
        yield 260
    s.canvas.drop("snot")
    s.fx("pop", s.burst("pop", 104, 128, n=5, sprite=FX["dot"], steps=4, spread=4))
    s.look(lid=0.0, shape="round")
    yield 500
    s.look("slit", lid=1.0)
    yield 800


@act("idle", 2)
def act_dream(s):
    s.look("slit", lid=1.0)
    s.say(s.rng.choice(["*sheep*", "*stars*", "*green CI*", "*no bugs*", "*more RAM*"]), 2600, think=True)
    yield 2700


@act("idle", 2)
def act_yawn(s):
    s.look("round", lid=0.0)
    yield 300
    s.look(art_="squint")
    s.say("*yawn*", 1400)
    yield 1400
    s.look(art_=None, shape="slit", lid=0.5)
    yield 900
    s.look(lid=1.0)
    yield 600


@act("idle", 2)
def act_look_around(s):
    s.look("slit", lid=0.3)
    for dx, dy in ((-8, 0), (-8, -3), (8, -2), (8, 2), (0, 0)):
        yield from s.gaze(dx, dy, s.rng.randint(500, 1000))
    s.look(lid=1.0)


@act("idle", 1)
def act_firefly(s):
    rng = s.rng
    x, y = 20.0, rng.randint(40, 120)
    s.look("slit", lid=0.4)
    for k in range(30):
        x += 6
        y += rng.uniform(-3, 3)
        s.canvas.put("fly", FX["spark"] if k % 3 else FX["dot"], int(x), int(y), 7)
        s.look(dx=max(-9, min(9, int((x - 150) / 15))), dy=max(-6, min(6, int((y - 96) / 10))))
        yield 160
    s.canvas.drop("fly")
    s.look(lid=1.0, dx=0, dy=0)


@act("idle", 2)
def act_twitch(s):
    s.look("slit", lid=1.0)
    yield 800
    for dx in (2, -2, 0):
        s.look(lid=0.6, dx=dx)
        yield 90
    s.look(lid=1.0)
    yield 1200


@act("idle", 1)
def act_stars(s):
    rng = s.rng
    for k in range(6):
        x, y = rng.randint(200, 270), rng.randint(4, 40)
        s.fx(f"tw{k}", s.burst(f"tw{k}", x, y, n=1, sprite=FX["star"], steps=3, spread=0, ms=300))
        yield 500


@act("idle", 1)
def act_night_watch(s):
    s.look("slit", lid=1.0, dx=0, dy=0)
    yield 600
    x, y = EYES[0]
    for dx in (0, -6, -6, 6, 6, 0):  # one eye opens and checks the room
        s.canvas.put("eye0", _eye(13, 22, 0.0, False), x - 6 + dx, y - 11, 5)
        yield 450
    s.look()
    yield 900


@act("idle", 2)
def act_mumble(s):
    s.look("slit", lid=1.0)
    s.say(s.rng.choice(["mm... merge...", "five more min", "zz... rebase", "no... tabs..."]), 2000)
    yield 2200


@act("idle", 1)
def act_hiccup(s):
    s.look("slit", lid=1.0)
    for _ in range(2):
        yield 900
        s.look(lid=0.0, shape="round", dy=-4)
        s.say("hic!", 500)
        yield 250
        s.look("slit", lid=1.0, dy=0)
    yield 600


@act("idle", 2)
def act_roll_over(s):
    s.look("slit", lid=1.0)
    for dx in (-2, -4, -6, -8, -8, -6, -3, 0):
        s.look(dx=dx, dy=abs(dx) // 3)
        yield 300


# --- reactions ---------------------------------------------------------------------------------------------------


@reaction("started")
def react_started(s, name):
    if s.mood != "working":
        s._set_mood("working")
    _, issue, title = s.status.get(name, ("", "", ""))
    x, w = s.plates.get(name, (240, 0))
    s.look("wide", dy=6, dx=max(-9, min(9, (x + w // 2 - 150) // 25)))
    s.spin(1, 90)
    for dy in (-3, -5, -3, 0):
        s._plate(name, dy=dy)
        yield 70
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, PLATES_Y, n=6, sprite=FX["spark"], steps=6, spread=5))
    s.say(f"{name} on {issue}" if issue else f"{name} is on it", 2400)
    s.screen([name.upper()[:13], issue[:13]] + _wrap(title, 13)[:3])
    yield 1600
    s.look("oval", dx=7, dy=-1)
    yield 700


@reaction("finished")
def react_finished(s, name):
    x, w = s.plates.get(name, (240, 0))
    s.look(art_="happy")
    s.spin(2, 90)
    s.canvas.put("icon", BIG["check"], *ICON_AT["check"], 6)
    s.screen([name.upper()[:13], "", "", "", "    done"])
    s.say(f"nice work, {name}!", 2400)
    s.fx("conf", s.burst("conf", 150, 10, n=14, steps=12, spread=6, fall=True, ms=110))
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, PLATES_Y, n=6, sprite=FX["star"], steps=6, spread=5))
    for look in ("lit", "dim", "lit", None):
        s._plate(name, look)
        yield 250
    yield 1300
    s.canvas.drop("icon")
    s.look(art_=None)


@reaction("blocked")
def react_blocked(s, name):
    if s.mood == "idle":
        s._set_mood("blocked")
    x, w = s.plates.get(name, (240, 0))
    s.look("round", dx=max(-9, min(9, (x + w // 2 - 150) // 25)), dy=6)
    for dx in (-3, 3, -3, 3, 0):
        s._plate(name, dx=dx)
        yield 60
    s.say(f"{name} is stuck", 2200)
    s.canvas.put("icon", on_ink(BIG["bang"]), *ICON_AT["bang"], 6)
    s.screen([name.upper()[:13], "", "", "", "  BLOCKED"], invert=True)
    s.fx("drop", s.rise("drop", FX["drop"], 90, 62, steps=8, dy=3, wobble=0, ms=150))
    yield 1800
    s.canvas.drop("icon")


@reaction("unblocked")
def react_unblocked(s, name):
    s.look(lid=1.0)
    yield 400
    s.look(lid=0.0, art_="happy")
    s.say("phew", 1500)
    x, w = s.plates.get(name, (240, 0))
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, PLATES_Y, n=4, sprite=FX["spark"], steps=5))
    yield 1400
    s.look(art_=None)


@reaction("wake")
def react_wake(s, _):
    if s.mood == "blocked":  # awake already, with the monitor on: just back to work
        s._set_mood("working")
        s.spin(1, 120)
        s.look(lid=1.0)
        yield 150
        s.look("oval", lid=0.0, dx=7, dy=-1)
        yield 500
        return
    s._set_mood("working")
    s.look("slit", lid=1.0)
    yield 400
    s.look(lid=0.5)
    yield 300
    s.look("round", lid=0.0)
    s.fx("bang", s.rise("bang", FX["bang"], HEAD[0], HEAD[1] - 4, steps=4, dy=-2, wobble=0, ms=120))
    x, y, cols, _ = TEXT
    for k in range(1, 6):  # the monitor powers on: a line that opens up
        h = k * 12
        s.canvas.put(
            "screen", Sprite(cols * 6, [FULL >> (W - cols * 6)] * 2 + [0] * (h - 2)), x - 2, y + 30 - h // 2, 3
        )
        yield 60
    s.screen([], cursor=True)
    s.spin(2, 120)
    s.look("oval", dx=7, dy=-1)
    yield 500


@reaction("sleep")
def react_sleep(s, _):
    x, y, cols, _ = TEXT
    for h in (40, 20, 6, 2):  # the monitor switches off
        s.canvas.put("screen", Sprite(cols * 6, [FULL >> (W - cols * 6)] * h), x - 2, y + 30 - h // 2, 3)
        yield 80
    s._set_mood("idle")
    s.look("round")
    yield 300
    s.look(art_="squint")
    s.say("*yawn*", 1300)
    yield 1300
    s.look(art_=None, shape="slit", lid=0.6)
    yield 900
    s.look(lid=1.0)


@reaction("alarm")
def react_alarm(s, _):
    s._set_mood("blocked")
    yield from act_alarm(s)


@reaction("online")
def react_online(s, mood):
    s._set_mood(mood)
    s.look(lid=1.0)
    yield 200
    s.look(lid=0.0)
    s.say("back online", 1800)
    yield 1800


@reaction("offline")
def react_offline(s, _):
    s.look(art_="x")
    rng = s.rng
    for k in range(8):  # static
        noise = [rng.getrandbits(78) & rng.getrandbits(78) for _ in range(60)]
        s.canvas.put("screen", Sprite(78, noise), TEXT[0] - 2, TEXT[1], 3)
        yield 120
    s.screen(["", " NO SIGNAL"])
    s.say("lost the feed", 2200)
    yield 2200
    s.look(art_=None)
    s._set_mood("blocked")


# acts per mood: (weight, method)
