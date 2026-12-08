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
    MUG_ART,
    PLANT_POS,
    PLATES_Y,
    TEXT,
    Sprite,
    W,
    _eye,
    _wrap,
    act,
    art,
    big,
    ellipse,
    hhmm,
    on_ink,
    reaction,
    took,
)

# --- acts while working ------------------------------------------------------------------------------------------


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
    yield from s.typing(notes(s)[:2], speed=(70, 130), typos=False)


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
def act_hum(s):
    for k in range(4):
        s.fx(f"n{k}", s.rise(f"n{k}", FX["note"], HEAD[0] - 10 + k * 6, HEAD[1] - 4, steps=9, ms=140))
        yield 500
    yield from s.typing(notes(s)[:2])


@act("working", 1)
def act_spin_up(s):
    s.spin(3, 100, -1)
    s.look("soft", dx=6, dy=2)
    yield 3000
    s.look("oval")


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


# --- acts while blocked ------------------------------------------------------------------------------------------


@act("blocked", 2)
def act_fret(s):
    for dx in (-8, 8, -8, 8, 0):
        s.look("round", dx=dx, dy=-1)
        yield 220
    s.say("?!", 1200, think=True)
    yield 1200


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


# --- reading the real feed ------------------------------------------------------------------------------------------


def current(s):
    """The working agent the pet reports on next, in turn; None when nobody works."""
    work = s.working()
    if not work:
        return None
    s.cursor += 1
    return work[s.cursor % len(work)]


def notes(s):
    """A working agent's issue and title as lines for the monitor."""
    a = current(s)
    return [f"# {a.issue}"[:13]] + _wrap(a.title, 13)[:4] if a else ["# all quiet"]


def eyes_on(s, name, ms):
    """Looks at an agent's nameplate for ms."""
    dx, dy = s.towards(name)
    yield from s.gaze(dx, dy, ms)


# --- acts while working: the monitor shows what is really going on -----------------------------------------------


@act("working", 5)
def act_type_task(s):
    """Takes notes on a real task, in bursts, fixing the odd typo."""
    s.look("oval", dx=7, dy=-1)
    yield from s.typing(notes(s))
    yield s.rng.randint(600, 1400)


@act("working", 2)
def act_type_fast(s):
    """Types a task's notes in a rush, the halo spinning."""
    s.look("soft", dx=8, dy=0)
    s.spin(99, 90)
    yield from s.typing(notes(s), speed=(70, 140), typos=False)
    s.spin(0)
    s.look("oval")


@act("working", 3)
def act_read_task(s):
    """Reads a working agent's task line by line: who, which issue, its title, for how long."""
    a = current(s)
    if not a:
        return
    ran = f"for {took(s.clock() - a.since)}" if a.since else ""
    s.screen([a.name.upper()[:13], a.issue[:13], *_wrap(a.title, 13)[:2], ran])
    for dy in (-2, 0, 2, 4, 6):
        for dx in (3, 6, 9):
            s.look(dx=dx, dy=dy)
            yield 260
    yield 600


@act("working", 3)
def act_board(s):
    """Who is at work right now and for how long, looking at each one's nameplate."""
    work = s.working()
    for k in range(0, len(work), 4):
        page = work[k : k + 4]
        rows = [f"{a.name[:8].upper():8}{took(s.clock() - a.since) if a.since else '':>5}" for a in page]
        s.screen(["at work:", *rows])
        for a in page:
            yield from eyes_on(s, a.name, 700)
    yield from s.gaze(7, -1, 500)


@act("working", 2)
def act_today(s):
    """Today's totals, line by line; worried if anything failed, pleased if work got done."""
    agents = s.agents or ()
    done, failed, queued = (sum(getattr(a, k) for a in agents) for k in ("done", "failed", "queued"))
    busy = f"{len(s.working())}/{len(agents)}"
    lines = ["today:", f"done {done:>8}", f"failed {failed:>6}", f"queued {queued:>6}", f"busy {busy:>8}"]
    for k in range(1, len(lines) + 1):
        s.screen(lines[:k])
        s.look(dx=7, dy=k - 2)
        yield 350
    if failed:
        s.look("round")
        s.say(f"{failed} failed today", 1600)
    elif done:
        s.look(art_="happy")
    yield 1500
    s.look(art_=None, shape="oval")


@act("working", 2)
def act_chart(s):
    """Runs each agent finished today as a bar chart that grows, then a nod to whoever leads."""
    agents = sorted(s.agents or (), key=lambda a: -a.done)[:6]
    top = max([a.done for a in agents] + [1])
    bars = {lv: " ".join("#" if a.done and a.done * 3 >= lv * top else " " for a in agents) for lv in (1, 2, 3)}
    labels = " ".join(a.name[:1].upper() for a in agents)
    for shown in (0, 1, 2, 3):
        s.screen(["done today:", *(bars[lv] if lv <= shown else "" for lv in (3, 2, 1)), labels])
        yield 400
    if agents and agents[0].done:
        yield from eyes_on(s, agents[0].name, 300)
        s.say(f"{agents[0].name} leads with {agents[0].done}", 1800)
    yield 1600


@act("working", 2)
def act_log(s):
    """Scrolls through what the agents did today, as the pet saw it: > started, + finished, ! stuck, ~ free."""
    lines = [f"{hhmm(t)} {mark}{name[:6].upper()}" for t, name, mark, _ in s.log] or ["no news yet"]
    for k in range(max(1, len(lines) - 8), len(lines) + 1):
        s.screen(lines[max(0, k - 5) : k])
        s.look(dx=7, dy=s.rng.choice((1, 2, 3)))
        yield 380
    yield 1200


@act("working", 2)
def act_git(s):
    """Commits a real task's issue, then pushes, pleased with itself."""
    a = current(s)
    if not a:
        return
    steps = ["$ git commit", f"-m {a.issue}"[:13], *_wrap(a.title, 13)[:1], "$ git push"]
    x, y, keys = s.art.frames["keys"]
    for k in range(1, len(steps) + 1):
        s.screen(steps[:k], cursor=True)
        s.canvas.put("keys", keys[s.rng.randrange(1, len(keys))], x, y, 2)
        yield 500
        s.canvas.drop("keys")
        yield s.rng.randint(300, 700)
    s.look(art_="happy")
    yield 900
    s.look(art_=None)


@act("working", 2)
def act_runs(s):
    """Today's runs as dots, failed ones as x, then the tally."""
    agents = s.agents or ()
    done, failed = sum(a.done for a in agents), sum(a.failed for a in agents)
    marks = "x" * failed + "." * done
    marks = "".join(s.rng.sample(marks, len(marks)))[:12]
    lines = ["$ runs today", ""]
    for ch in marks:
        lines[1] += ch
        s.screen(lines)
        yield s.rng.randint(90, 220)
    s.screen([*lines, f"ok {done:>10}", f"failed {failed:>6}"])
    s.look("round" if failed else "oval", art_=None if failed else "happy")
    yield 1300
    s.look(art_=None, shape="oval")


@act("working", 1)
def act_last_done(s):
    """The last issue an agent finished, when, and how long ago."""
    done = [e for e in s.log if e[2] == "+"]
    if not done:
        return
    t, name, _, issue = done[-1]
    s.screen(["last done:", name.upper()[:13], issue[:13], hhmm(t), f"{took(s.clock() - t)} ago"])
    yield from eyes_on(s, name, 2200)


@act("working", 1)
def act_longest(s):
    """Points out the longest run going on."""
    work = [a for a in s.working() if a.since]
    if not work:
        return
    a = work[0]
    ran = took(s.clock() - a.since)
    s.screen(["longest run:", a.name.upper()[:13], a.issue[:13], ran])
    yield from eyes_on(s, a.name, 600)
    s.say(f"{a.name}: {ran} on {a.issue}", 2000)
    yield 2000


@act("working", 1)
def act_queue(s):
    """Who has runs waiting."""
    waiting = [a for a in s.agents or () if a.queued]
    if not waiting:
        return
    s.screen(["waiting:", *(f"{a.name[:9].upper():9}{a.queued:>4}" for a in waiting[:4])])
    for a in waiting[:4]:
        yield from eyes_on(s, a.name, 600)


@act("working", 2)
def act_team_check(s):
    """Checks on the working agents' nameplates one after the other."""
    for name in [a.name for a in s.working()] or s.names[:3]:
        yield from eyes_on(s, name, 700)
        s._plate(name, dy=-2)
        yield 200
        s._plate(name)
    yield from s.gaze(7, 0, 300)


@act("working", 2)
def act_pair_review(s):
    """Looks over a colleague's work and says so, by name and issue."""
    work = s.working()
    a = s.rng.choice(work) if work else None
    if a:
        yield from eyes_on(s, a.name, 900)
        s._plate(a.name, dy=-2)
    s.say(f"looks good, {a.name}" + (f" ({a.issue})" if a.issue else "") if a else "solo run today", 1800)
    s.look(art_="happy")
    yield 1400
    if a:
        s._plate(a.name)
    s.look(art_=None, dx=7, dy=-1)


# --- acts while blocked: who is stuck, and for how long --------------------------------------------------------------


@act("blocked", 3)
def act_alarm(s):
    name = s.blocked_names()[0]
    for k in range(6):
        s.screen([name.upper()[:13], "", "", "", "  BLOCKED"], invert=k % 2 == 0)
        s.canvas.put("icon", on_ink(BIG["bang"]) if k % 2 == 0 else BIG["bang"], *ICON_AT["bang"], 6)
        yield 300
    s.canvas.drop("icon")
    s.fx("drop", s.rise("drop", FX["drop"], 88, 60, steps=8, dy=3, wobble=0, ms=150))
    yield 800


@act("blocked", 3)
def act_who_is_stuck(s):
    names = s.blocked_names()
    now = s.clock()
    s.screen(["waiting on:", *(f"{n[:8].upper():8}{took(now - s.stuck_at.get(n, now)):>5}" for n in names[:4])])
    for name in names[:3]:
        yield from eyes_on(s, name, 900)
    yield from s.gaze(0, 0, 600)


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


@act("blocked", 2)
def act_retry(s):
    name = s.blocked_names()[0].upper()[:9]
    spin = "|/-\\\\"
    for n in (1, 2, 3):
        for k in range(6):
            s.screen([name, f"retry {n}/3 {spin[k % 4]}"])
            yield 150
    s.screen([name, "retry 3/3", "still stuck"])
    s.look("round", lid=0.4)
    yield 1200
    s.look(lid=0.0)


# --- acts while idle that know what happened ------------------------------------------------------------------------


@act("idle", 2)
def act_dream(s):
    done = [e for e in s.log if e[2] == "+"]
    dream = f"*{done[-1][3]} done*" if done else s.rng.choice(["*sheep*", "*stars*", "*green CI*"])
    s.look("slit", lid=1.0)
    s.say(dream, 2600, think=True)
    yield 2700


@act("idle", 2)
def act_mumble(s):
    name = s.rng.choice(s.names) if s.names else "team"
    s.look("slit", lid=1.0)
    s.say(s.rng.choice([f"mm... {name}...", f"good job {name}", "five more min", "zz... merge..."]), 2000)
    yield 2200


@act("idle", 2)
def act_check_time(s):
    """Half wakes, puts the time and today's count on the monitor, dozes off again."""
    s.look("slit", lid=0.4)
    yield 600
    done = sum(a.done for a in s.agents or ())
    s.screen(["", f"{hhmm(s.clock()):^13}", "", f"{done} done today"[:13]])
    s.look(lid=0.0, dx=7, dy=-1)
    yield 2400
    s.canvas.drop("screen")
    s.look("slit", lid=1.0, dx=0, dy=0)
    yield 600


# --- reactions to the feed ----------------------------------------------------------------------------------------------


@reaction("started")
def react_started(s, name):
    if s.mood != "working":
        s._set_mood("working")
    _, issue, title = s.status.get(name, ("", "", ""))
    x, w, py = s.plates.get(name, (240, 0, PLATES_Y))
    dx, dy = s.towards(name)
    s.look("wide", dx=dx, dy=dy)
    s.spin(1, 90)
    for up in (-3, -5, -3, 0):
        s._plate(name, dy=up)
        yield 70
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, py, n=6, sprite=FX["spark"], steps=6, spread=5))
    s.say(f"{name} on {issue}" if issue else f"{name} is on it", 2400)
    s.screen([name.upper()[:13], issue[:13], *_wrap(title, 13)[:2], f"from {hhmm(s.clock())}"])
    yield 1600
    s.look("oval", dx=7, dy=-1)
    yield 700


@reaction("finished")
def react_finished(s, name):
    x, w, py = s.plates.get(name, (240, 0, PLATES_Y))
    done = s.info[name].done if name in s.info else 0
    s.look(art_="happy")
    s.spin(2, 90)
    s.canvas.put("icon", BIG["check"], *ICON_AT["check"], 6)
    s.screen([name.upper()[:13], "", "", "", f"{done} done today"[:13] if done else "    done"])
    s.say(f"nice work, {name}!", 2400)
    s.fx("conf", s.burst("conf", 150, 10, n=14, steps=12, spread=6, fall=True, ms=110))
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, py, n=6, sprite=FX["star"], steps=6, spread=5, gold=True))
    s.fx("trophy", trophy_for(s, name))
    for look in ("lit", "dim", "lit", None):
        s._plate(name, look)
        yield 250
    yield from hop(s, 8, 2)
    yield 700
    s.canvas.drop("icon")
    s.look(art_=None)


@reaction("blocked")
def react_blocked(s, name):
    if s.mood == "idle":
        s._set_mood("blocked")
    dx, dy = s.towards(name)
    s.look("round", dx=dx, dy=dy)
    s.move(-4, 0)  # startled
    for shake in (-3, 3, -3, 3, 0):
        s._plate(name, dx=shake)
        yield 60
    issue = s.status.get(name, ("", "", ""))[1]
    s.say(f"{name} is stuck" + (f" on {issue}" if issue else ""), 2200)
    s.canvas.put("icon", on_ink(BIG["bang"]), *ICON_AT["bang"], 6)
    s.screen([name.upper()[:13], issue[:13], "", "", "  BLOCKED"], invert=True)
    s.fx("drop", s.rise("drop", FX["drop"], 90, 62, steps=8, dy=3, wobble=0, ms=150))
    yield 600
    s.move(0, 0)
    yield 1200
    s.canvas.drop("icon")


@reaction("unblocked")
def react_unblocked(s, name):
    s.look(lid=1.0)
    yield 400
    s.look(lid=0.0, art_="happy")
    s.say(f"phew, {name} is free", 1500)
    yield from hop(s, 4)
    x, w, py = s.plates.get(name, (240, 0, PLATES_Y))
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, py, n=4, sprite=FX["spark"], steps=5))
    yield 1400
    s.look(art_=None)


@reaction("alarm")
def react_alarm(s, _):
    s._set_mood("blocked")
    yield from act_alarm(s)


# --- props the pet moves with its halo, and moves of its own -----------------------------------------------------

BOOK = big(
    art(
        " ####### ####### ",
        "#.......#.......#",
        "#.#####.#.#####.#",
        "#.......#.......#",
        "#.####..#.####..#",
        "#.......#.......#",
        "#.#####.#.#####.#",
        "#.......#.......#",
        " ################",
    )
)
PAGE = big(art("   #####", "  #....#", " #.###.#", "#......#", "#.####.#", "#......#", "########"))
BALL = big(art(" ## ", "#..#", "#..#", " ## "))
PLANE = big(art("##        ", ".####     ", " .######  ", ".####     ", "##        "))
TROPHY = big(
    art("#########", "#.......#", " #.....# ", "  #...#  ", "   ###   ", "    #    ", "   ###   ", "  #####  ")
)
NIGHTCAP = big(
    art(
        "               ##",
        "             ##..",
        "           ##..# ",
        "         ##...#  ",
        "       ##....#   ",
        "     ##......#   ",
        "   ##........#   ",
        " ##..........#   ",
        "##############   ",
        "################ ",
    )
)
DUMBBELL = big(art("##       ##", "##       ##", "###########", "##       ##", "##       ##"))
CAN = big(art("   ####   #", "  #....#  #", "  #.....## ", "  #....#   ", "  #....#   ", "   ####    "))
LENS = big(art(" #### ", "#....#", "#....#", "#....#", "#....#", " #### ", "     #", "      #"))


def glasses():
    """Big round glasses around the eyes: a 3 px rim and a bridge."""
    d = 30
    w = EYES[1][0] - EYES[0][0] + d
    inner = [0, 0, 0] + [r << 3 for r in ellipse(d - 6, d - 6)] + [0, 0, 0]
    ring = [o & ~i for o, i in zip(ellipse(d, d), inner)]
    rows = [r << (w - d) | r for r in ring]
    for k in (d // 2 - 1, d // 2):
        rows[k] |= ((1 << (w - 2 * d)) - 1) << d  # the bridge
    return Sprite(w, rows, rows)


GLASSES = glasses()


def prop(s, name, sprite, x, y, z=6, gold=False):
    s.canvas.put(f"prop:{name}", sprite, round(x), round(y), z, gold)


def drop(s, *names):
    s.canvas.drop(*(f"prop:{n}" for n in names))


def carry(s, name, sprite, start, end, steps=8, ms=110, arc=0):
    """Floats a prop from start to end with the halo glowing, along an arc arc px high."""
    s.spin(1, 70)
    for k in range(steps + 1):
        t = k / steps
        prop(
            s,
            name,
            sprite,
            start[0] + (end[0] - start[0]) * t,
            start[1] + (end[1] - start[1]) * t - arc * 4 * t * (1 - t),
        )
        yield ms


def at_body(dx, dy):
    """A point dx, dy from the pet's centre."""
    return 126 + dx, 91 + dy


def hop(s, height=8, times=1):
    """The pet hops: up, up, down, a little squash."""
    for _ in range(times):
        for dy in (-height // 2, -height, -height // 2, 0, 4, 0):
            s.move(0, dy)
            yield 70


def sway(s, beats, dx=4, ms=260):
    for k in range(beats):
        s.move(dx if k % 2 else -dx, 0)
        yield ms
    s.move(0, 0)


@act("working", 2)
def act_coffee(s):
    """Floats the mug over to its mouth, sips, sighs, floats it back."""
    yield from s.gaze(9, 7, 600)
    mouth = at_body(44, 30)
    start = s.mug_at
    s.mug_at = (-100, -100)  # the ambient track leaves the mug to us
    s.canvas.drop("mug")
    yield from carry(s, "mug", MUG_ART, start, mouth, steps=8, arc=10)
    s.look(art_="happy")
    s.say(s.rng.choice(["slurp", "ahh, coffee", "mmm"]), 1400)
    for k in range(3):
        s.fx(f"st{k}", s.rise(f"st{k}", FX["steam"], mouth[0] + 4 + k * 4, mouth[1] - 8, steps=6))
        yield 300
    yield 600
    s.look(art_=None)
    yield from carry(s, "mug", MUG_ART, mouth, start, steps=8, arc=6)
    drop(s, "mug")
    s.mug_at = start
    s.look(dx=7, dy=-1)


@act("working", 2)
def act_read_with_glasses(s):
    """Puts on its glasses, leans in to the monitor and reads the current task."""
    a = current(s)
    if not a:
        return
    s.move(4, 0)
    prop(s, "glasses", GLASSES, EYES[0][0] - 15 + 4, EYES[0][1] - 15, 7)
    s.screen([a.name.upper()[:13], a.issue[:13], *_wrap(a.title, 13)[:3]])
    for dy in (-2, 1, 4, 7):
        for dx in (4, 8):
            s.look(dx=dx, dy=dy)
            yield 300
    drop(s, "glasses")
    s.move(0, 0)
    s.look(dx=7, dy=-1)
    yield 400


@act("working", 1)
def act_magnifier(s):
    """Looks over the monitor's text with a magnifying glass."""
    yield from s.typing(notes(s)[:3], speed=(80, 160))
    for x, y in ((294, 64), (316, 70), (338, 76), (318, 88), (296, 94), (330, 100)):
        prop(s, "lens", LENS, x, y, 7)
        s.look(dx=6 + (x - 294) // 12, dy=(y - 64) // 10)
        yield 280
    drop(s, "lens")
    s.look(art_="happy")
    yield 700
    s.look(art_=None)


@act("working", 2)
def act_paper_plane(s):
    """Folds a note into a paper plane and flies it to a colleague's nameplate."""
    work = [a for a in s.working() if a.name in s.plates]
    if not work:
        return
    a = s.rng.choice(work)
    x, w, py = s.plates[a.name]
    s.say(f"note for {a.name}", 1500)
    yield 500
    start, end = at_body(70, 10), (x + w // 2 - 5, py - 6)
    s.look(dx=max(-9, min(9, (end[0] - 150) // 25)), dy=5)
    yield from carry(s, "plane", PLANE, start, end, steps=10, ms=90, arc=40)
    drop(s, "plane")
    s._plate(a.name, dy=-2)
    s.fx("pl", s.burst("pl", end[0] + 5, end[1] + 6, n=4, sprite=FX["spark"], steps=4))
    yield 300
    s._plate(a.name)


@act("working", 1)
def act_juggle(s):
    """Juggles three balls with its halo while it thinks."""
    s.say("thinking...", 1400, think=True)
    s.spin(2, 80)
    cx, top = 126, 8
    for k in range(18):
        for b in range(3):
            phase = (k + b * 4) % 12 / 12
            half = phase * 2 % 1  # each ball arcs left to right, then back
            x = cx - 40 + 80 * half if phase < 0.5 else cx + 40 - 80 * half
            y = top + 30 * (2 * half - 1) ** 2
            prop(s, f"ball{b}", BALL, x, y)
        s.look(dx=max(-9, min(9, int((cx - 126) / 10))), dy=-7)
        yield 110
    drop(s, "ball0", "ball1", "ball2")
    s.look(dx=7, dy=-1)


@act("working", 1)
def act_dance(s):
    """A little dance to the beat, notes flying."""
    s.say("♪ break time ♪" if "♪" in s.art.tiny.f.map else "break time!", 1600)
    s.spin(2, 90)
    for k in range(8):
        s.move(4 if k % 2 else -4, -4 if k % 4 == 1 else 0)
        if k % 2:
            s.fx(f"n{k}", s.rise(f"n{k}", FX["note"], 120 + (k % 3) * 30, 20, steps=6, ms=120))
        yield 220
    s.move(0, 0)
    s.look("oval", dx=7, dy=-1)


@act("working", 1)
def act_tend_plant(s):
    """Waters the desk plant (a leaf for each run finished today) and admires it."""
    px, py = PLANT_POS
    yield from s.gaze(-9, 7, 600)
    yield from carry(s, "can", CAN, at_body(40, 20), (px + 12, py - 14), steps=8, arc=20)
    for k in range(5):
        s.fx(f"w{k}", s.rise(f"w{k}", FX["dot"], px + 10 + k % 2 * 3, py - 6, steps=5, dy=3, wobble=0, ms=100))
        yield 180
    drop(s, "can")
    done = sum(a.done for a in s.agents or ())
    s.say(f"{done} leaves today" if done else "it will grow", 1600)
    s.look(art_="happy")
    yield 1200
    s.look(art_=None, dx=7, dy=-1)


@act("working", 2)
def act_happy_hop(s):
    """Hops for joy when work got done today."""
    done = sum(a.done for a in s.agents or ())
    if not done:
        return
    s.look(art_="happy")
    yield from hop(s, 8, 2)
    s.fx("hop", s.burst("hop", 126, 30, n=6, sprite=FX["spark"], steps=5, spread=6))
    yield 400
    s.look(art_=None)


@act("working", 1)
def act_nod_along(s):
    """Nods along as it reads the board."""
    work = s.working()
    rows = [f"{a.name[:8].upper():8}{took(s.clock() - a.since) if a.since else '':>5}" for a in work[:4]]
    s.screen(["at work:", *rows])
    for k in range(6):
        s.move(0, 4 if k % 2 == 0 else 0)
        s.look(dx=7, dy=k)
        yield 260
    s.move(0, 0)


@act("working", 1)
def act_shake_it_off(s):
    """After a failed run today: shakes its head, then gets back to it."""
    failed = sum(a.failed for a in s.agents or ())
    if not failed:
        return
    s.screen(["failed today:", f"{failed:>13}"])
    s.look("round")
    for k in range(6):
        s.move(4 if k % 2 else -4, 0)
        yield 120
    s.move(0, 0)
    s.say("try again", 1200)
    yield 1200
    s.look("oval")


# --- blocked: nerves -----------------------------------------------------------------------------------------------------


@act("blocked", 2)
def act_shiver(s):
    s.look("round", dx=0, dy=0)
    for k in range(10):
        s.move(4 if k % 2 else 0, 0)
        yield 90
    s.move(0, 0)
    s.fx("drop", s.rise("drop", FX["drop"], 90, 62, steps=7, dy=3, wobble=0, ms=150))
    yield 700


@act("blocked", 2)
def act_slump(s):
    s.look("round", lid=0.4)
    for dy in (4, 8):
        s.move(0, dy)
        yield 400
    s.say("...still waiting", 1600)
    yield 1700
    s.move(0, 0)
    s.look(lid=0.0)
    yield 300


@act("blocked", 2)
def act_pace(s):
    """Paces left and right, eyes on the stuck agent's nameplate."""
    name = s.blocked_names()[0]
    dx, dy = s.towards(name)
    for x in (-4, -8, -4, 0, 4, 8, 4, 0):
        s.move(x, 0)
        s.look("round", dx=dx, dy=dy)
        yield 300


@act("blocked", 1)
def act_fidget(s):
    """Juggles nervously, too fast."""
    s.spin(2, 60)
    for k in range(14):
        for b in range(2):
            phase = (k + b * 3) % 6 / 6
            prop(s, f"ball{b}", BALL, 100 + 52 * phase, 6 + 20 * (2 * phase - 1) ** 2)
        yield 90
    drop(s, "ball0", "ball1")


# --- idle: the night shift -------------------------------------------------------------------------------------------------


@act("idle", 2)
def act_nightcap(s):
    """Floats its nightcap on, sleeps in it, floats it off."""
    s.look("slit", lid=0.6)
    cap = (128, 6)  # on the ring, tilted to the right
    for y in (-36, -24, -12, cap[1]):
        prop(s, "cap", NIGHTCAP, cap[0], y, 7)
        yield 200
    s.look(lid=1.0)
    for k in range(3):
        s.fx(f"z{k}", s.rise(f"z{k}", FX["Z" if k % 2 else "z"], HEAD[0] + 10, HEAD[1], 12, -3, 2, 200))
        yield 1300
    drop(s, "cap")
    yield 600


@act("idle", 2)
def act_breathe(s):
    """Sleeps with slow breaths: the pet rises and sinks."""
    s.look("slit", lid=1.0)
    for k in range(6):
        s.move(0, -4 if k % 2 == 0 else 0)
        yield 900
    s.move(0, 0)


@act("idle", 1)
def act_night_read(s):
    """Reads a book at night, page after page, until it nods off and the book drops."""
    s.look("slit", lid=0.3, dx=0, dy=6)
    book = at_body(-34, 40)
    prop(s, "book", BOOK, *book)
    for k in range(4):
        yield 900
        prop(s, "page", PAGE, book[0] + 18, book[1] - 14, 7)
        yield 200
        drop(s, "page")
        s.look(lid=0.3 + k * 0.15)
    s.look(lid=1.0)
    for y in range(book[1], book[1] + 40, 8):
        prop(s, "book", BOOK, book[0], y)
        yield 90
    drop(s, "book")
    s.fx("z", s.rise("z", FX["z"], HEAD[0], HEAD[1], 10, -3, 2, 200))
    yield 1500


@act("idle", 1)
def act_workout(s):
    """Lifts a dumbbell with its halo, a few reps, then a rest."""
    s.look("round")
    bar = at_body(-22, 52)
    for rep in range(4):
        for y in (0, -12, -24, -12):
            prop(s, "dumbbell", DUMBBELL, bar[0], bar[1] + y)
            yield 140
        s.look(art_="squint" if rep % 2 else None)
    drop(s, "dumbbell")
    s.look(art_=None, shape="slit", lid=0.6)
    s.say("phew", 1000)
    yield 1200


@act("idle", 1)
def act_ball_play(s):
    """Bounces a ball across the desk, eyes following it."""
    s.look("slit", lid=0.2)
    x = 30.0
    for k in range(20):
        x += 12
        y = 196 - 28 * (1 - ((k % 5) / 2 - 1) ** 2)  # a bounce every five steps
        prop(s, "ball", BALL, x, y)
        s.look(dx=max(-9, min(9, int((x - 150) / 15))), dy=5)
        yield 110
    drop(s, "ball")
    s.look(lid=1.0, dx=0, dy=0)


# --- reactions get props too --------------------------------------------------------------------------------------------


def trophy_for(s, name):
    """A trophy rises from an agent's nameplate."""
    x, w, py = s.plates.get(name, (240, 0, PLATES_Y))
    for y in range(py - 4, py - 40, -6):
        prop(s, "trophy", TROPHY, x + w // 2 - 4, y, gold=True)
        yield 90
    yield 600
    drop(s, "trophy")


@reaction("failed")
def react_failed(s, name):
    """An agent's run ended in failure: no cheering; a cross on the monitor, a slump, a sweat drop."""
    issue = next((e[3] for e in reversed(s.log) if e[1] == name and e[2] == "x"), "")
    dx, dy = s.towards(name)
    s.look("round", dx=dx, dy=dy)
    s.move(0, 4)
    for shake in (-3, 3, -3, 0):
        s._plate(name, dx=shake)
        yield 70
    s.canvas.put("icon", BIG["cross"], *ICON_AT["check"], 6)
    s.screen([name.upper()[:13], issue[:13], "", "", "   FAILED"])
    s.say(f"{name}'s run failed" + (f" ({issue})" if issue else ""), 2400)
    s.fx("drop", s.rise("drop", FX["drop"], 90, 62, steps=8, dy=3, wobble=0, ms=150))
    yield 1800
    s.canvas.drop("icon")
    s.move(0, 0)
    s.look(lid=0.4)
    yield 600
    s.look(lid=0.0)
