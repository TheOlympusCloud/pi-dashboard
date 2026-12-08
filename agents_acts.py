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
    MUG_POS,
    PLATES_Y,
    TEXT,
    Sprite,
    W,
    _eye,
    _wrap,
    act,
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


# acts per mood: (weight, method)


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
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, py, n=6, sprite=FX["star"], steps=6, spread=5))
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
    dx, dy = s.towards(name)
    s.look("round", dx=dx, dy=dy)
    for shake in (-3, 3, -3, 3, 0):
        s._plate(name, dx=shake)
        yield 60
    issue = s.status.get(name, ("", "", ""))[1]
    s.say(f"{name} is stuck" + (f" on {issue}" if issue else ""), 2200)
    s.canvas.put("icon", on_ink(BIG["bang"]), *ICON_AT["bang"], 6)
    s.screen([name.upper()[:13], issue[:13], "", "", "  BLOCKED"], invert=True)
    s.fx("drop", s.rise("drop", FX["drop"], 90, 62, steps=8, dy=3, wobble=0, ms=150))
    yield 1800
    s.canvas.drop("icon")


@reaction("unblocked")
def react_unblocked(s, name):
    s.look(lid=1.0)
    yield 400
    s.look(lid=0.0, art_="happy")
    s.say(f"phew, {name} is free", 1500)
    x, w, py = s.plates.get(name, (240, 0, PLATES_Y))
    s.fx(f"s{name}", s.burst(f"s{name}", x + w // 2, py, n=4, sprite=FX["spark"], steps=5))
    yield 1400
    s.look(art_=None)


@reaction("alarm")
def react_alarm(s, _):
    s._set_mood("blocked")
    yield from act_alarm(s)
