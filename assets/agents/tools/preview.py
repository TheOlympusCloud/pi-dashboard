#!/usr/bin/env python3
"""Check the Agents scene assets, and render the scene as the Pi plays it.

    python3 assets/agents/tools/preview.py --check [--fonts DIR]
    python3 assets/agents/tools/preview.py --gif scene.gif [--seconds 120] [--seed 1] [--fonts DIR] [--feed page.json]

--check loads the assets the way the client does and plays every act and reaction once. --gif runs the client's
scene over a scripted day (agents start, get blocked, finish, everyone goes idle) and writes what the screen shows,
10 frames a second; it needs Pillow. DIR holds the Pi's console fonts (Uni2-TerminusBold16, Uni2-Terminus12x6).
"""

import argparse
import json
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT.parent.parent))

import agents_scene as sc
from dashboard import Font, normalise

SMALL, TINY = "Uni2-TerminusBold16.psf.gz", "Uni2-Terminus12x6.psf.gz"
# (second, agent, status, issue, title); the scene starts with everyone idle
DAY = [
    (12, "Daedalus", "working", "OLYMPUS-442", "Pi Dashboard: animate the Agents scene"),
    (24, "Iris", "working", "OLYMPUS-439", "Agents panel art"),
    (40, "Argus", "error", "", ""),
    (52, "Argus", "idle", "", ""),
    (60, "Talos", "working", "OLYMPUS-450", "Wiring for the PiTFT"),
    (80, "Iris", "idle", "", ""),
    (92, "Daedalus", "idle", "", ""),
    (96, "Talos", "idle", "", ""),
]


class Screen:
    """Stands in for the dashboard's Screen: a back buffer without a framebuffer."""

    def __init__(self):
        self.buf = bytearray(sc.W * sc.H * 2)

    def flush(self, y0, y1):
        pass


def load(fonts):
    small, tiny = (Font(zlib.decompress((Path(fonts) / f).read_bytes(), 31)) for f in (SMALL, TINY))
    return sc.SceneArt(str(ROOT), small, tiny)


NAMES = ("Atlas", "Daedalus", "Iris", "Argus", "Talos", "Ariadne", "Janus")


def feed(at, script, base=None):
    """The agents at second `at`: base (default: everyone idle) with the script's changes so far."""
    state = {a.name: a for a in base or (sc.Agent(n, "idle") for n in NAMES)}
    for t, name, status, issue, title in script:
        if t <= at and name in state:
            state[name] = state[name]._replace(status=status, issue=issue, title=title)
    return tuple(state.values())


def check(art_):
    """Plays every act and reaction once on a scene of its own."""
    scene = sc.Scene(Screen(), art_, seed=1)
    scene.draw(feed(0, []), 0)
    t = 1.0
    for name, play in sc.animations().items():
        kind = name.removeprefix("react_")
        gen = play(scene, *(["Iris" if kind != "online" else "working"] if name.startswith("react_") else []))
        for _ in range(400):
            try:
                next(gen)
            except StopIteration:
                break
            t += 0.1
            scene.canvas.compose()
        else:
            raise SystemExit(f"{name} did not finish")
    print(f"{len(sc.animations())} acts and reactions play")


def gif(art_, path, seconds, seed, base=None):
    from PIL import Image

    scene = sc.Scene(Screen(), art_, seed=seed)
    ink, paper = art_.colors["ink"], art_.colors["paper"]
    frames, last = [], None
    for k in range(seconds * 10):
        t = k / 10
        scene.draw(feed(t, DAY, base), t)
        lines = tuple(scene.canvas.lines)
        if lines == last:
            frames[-1][1] += 100
            continue
        last = lines
        img = Image.frombytes("1", (sc.W, sc.H), b"".join(v.to_bytes(sc.W // 8, "big") for v in lines))
        frames.append([img, 100])
    pal = [Image.new("P", (1, 1))]
    pal[0].putpalette(list(paper) + list(ink) + [0] * 762)
    out = [f.convert("L").point(lambda v: 1 if v else 0).convert("P") for f, _ in frames]
    for o in out:
        o.putpalette(list(paper) + list(ink) + [0] * 762)
    out[0].save(path, save_all=True, append_images=out[1:], duration=[d for _, d in frames], loop=0, optimize=False)
    print(f"{path}: {len(frames)} distinct frames over {seconds} s")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--gif")
    ap.add_argument("--seconds", type=int, default=120)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--fonts", default="/usr/share/consolefonts")
    ap.add_argument("--feed", help="start from this Agents page (as the aggregator serves it) instead of 7 idle agents")
    args = ap.parse_args()
    art_ = load(args.fonts)
    print("assets OK")
    if args.check:
        check(art_)
    if args.gif:
        base = None
        if args.feed:
            page = json.loads(Path(args.feed).read_text(encoding="utf-8"))
            base = normalise({"pages": [page]})[0][2]
        gif(art_, args.gif, args.seconds, args.seed, base)
    return 0


if __name__ == "__main__":
    sys.exit(main())
