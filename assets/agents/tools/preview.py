#!/usr/bin/env python3
"""Check the Agents panel assets and render previews.

    python3 assets/agents/tools/preview.py --check
    python3 assets/agents/tools/preview.py --gif working.gif --stills stills.png [--font F.psf.gz]

--check needs only the standard library; rendering needs Pillow. Without --font (the Pi's Terminus PSF) the text
is drawn with DejaVu Sans Mono Bold in the same 8x16 cells, which is close but not what the panel shows.
"""

import argparse
import json
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT.parent.parent
FALLBACK_TTF = "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf"
FALLBACK_SIZE = 13
STATUS_H, TAB_H, SCREEN = 24, 56, (480, 320)
BAR_BG, ACTIVE, FG, GREEN = (32, 34, 38), (40, 80, 150), (235, 235, 235), (76, 175, 80)

# Shown in the previews: scene state -> (agent states, task line)
DEMO = {
    "working": (
        {"Atlas": "working", "Daedalus": "working", "Iris": "working", "Ariadne": "blocked"},
        "DAEDALUS  OLYMPUS-440 Agents panel: Multica feed + animation",
    ),
    "idle": ({}, ""),
    "blocked": ({"Ariadne": "blocked"}, "ARIADNE  OLYMPUS-412 Printer protocol: waiting for a capture"),
}


def read_pbm(path):
    """Binary PBM -> (width, height, rows of bytes)."""
    magic, size, data = path.read_bytes().split(b"\n", 2)
    w, h = map(int, size.split())
    stride = (w + 7) // 8
    if magic != b"P4" or len(data) != stride * h:
        raise ValueError(f"{path.name}: not a {w}x{h} binary PBM")
    return w, h, [data[r * stride : (r + 1) * stride] for r in range(h)]


def load():
    man = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    errors, images = [], {}
    scene = man["scene"]
    for state, spec in scene["states"].items():
        try:
            w, h, rows = read_pbm(ROOT / spec["image"])
            if (w, h) != (scene["w"], scene["h"]):
                errors.append(f"{spec['image']}: {w}x{h}, expected {scene['w']}x{scene['h']}")
            images[state] = rows
            if "loop" in spec:
                loop = spec["loop"]
                w, h, rows = read_pbm(ROOT / loop["file"])
                if (w, h) != (loop["w"], loop["h"] * loop["frames"]):
                    errors.append(f"{loop['file']}: {w}x{h} does not match the manifest")
                images[state + "_loop"] = [rows[f * loop["h"] : (f + 1) * loop["h"]] for f in range(loop["frames"])]
        except (OSError, ValueError) as e:
            errors.append(str(e))
    return man, images, errors


def check(man, images):
    errors, panel, scene, cell = [], man["panel"], man["scene"], man["font"]
    loop = scene["states"]["working"]["loop"]
    if loop["x"] % 8 or loop["w"] % 8:
        errors.append("the moving part is not byte-aligned")
    if loop["x"] + loop["w"] > scene["w"] or loop["y"] + loop["h"] > scene["h"]:
        errors.append("the moving part leaves the scene")
    x0 = loop["x"] // 8
    first = [row[x0 : x0 + loop["w"] // 8] for row in images["working"][loop["y"] : loop["y"] + loop["h"]]]
    frames = images["working_loop"]
    if frames[0] != first:
        errors.append("frame 0 of the loop differs from working.pbm")
    changed = [sum(a != b for a, b in zip(f, g)) for f, g in zip(frames, frames[1:] + frames[:1])]
    print(f"moving part: {loop['w']}x{loop['h']} px at {loop['x']},{loop['y']}; {loop['frames']} frames")
    print(f"screen lines that change from one frame to the next: {min(changed)}-{max(changed)}")
    boxes = [("scene", scene["x"], scene["y"], scene["w"], scene["h"])]
    task = man["task"]
    boxes.append(("task", task["x"], task["y"], task["chars"] * cell["cell_w"], cell["cell_h"]))
    for agent in man["agents"]:
        label = agent["label"]
        if label["chars"] != len(agent["name"]):
            errors.append(f"{agent['name']}: label width is wrong")
        boxes.append((agent["name"], label["x"], label["y"], label["chars"] * cell["cell_w"], cell["cell_h"]))
    for name, x, y, w, h in boxes:
        if x < 0 or y < 0 or x + w > panel["w"] or y + h > panel["h"]:
            errors.append(f"{name}: outside the panel")
    for i, (na, ax, ay, aw, ah) in enumerate(boxes):
        for nb, bx, by, bw, bh in boxes[i + 1 :]:
            if ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah:
                errors.append(f"{na} overlaps {nb}")
    return errors


class Painter:
    def __init__(self, man, font):
        from PIL import ImageFont

        self.man, self.font = man, font
        self.cw, self.ch = man["font"]["cell_w"], man["font"]["cell_h"]
        self.col = {k: tuple(v) for k, v in man["colors"].items()}
        self.ttf = None if font else ImageFont.truetype(FALLBACK_TTF, FALLBACK_SIZE)

    def text(self, draw, x, y, s, fg, bg):
        for i, ch in enumerate(s):
            cx = x + i * self.cw
            draw.rectangle([cx, y, cx + self.cw - 1, y + self.ch - 1], fill=bg)
            if self.font:
                g = self.font.glyph(ch, b"\x01\x00", b"\x00\x00")
                for n in range(self.cw * self.ch):
                    if g[n * 2]:
                        draw.point((cx + n % self.cw, y + n // self.cw), fill=fg)
            elif ch != " ":
                draw.text((cx + self.cw / 2, y + self.ch / 2), ch, font=self.ttf, fill=fg, anchor="mm")

    def bits(self, img, rows, x, y):
        from PIL import Image

        mask = Image.frombytes("1", (len(rows[0]) * 8, len(rows)), b"".join(rows))
        img.paste(self.col["paper"], (x, y, x + mask.width, y + mask.height))
        img.paste(self.col["ink"], (x, y), mask)

    def chrome(self, draw):
        """Stand-ins for the client's status bar and tab bar, which are not part of these assets."""
        draw.rectangle([0, 0, SCREEN[0] - 1, STATUS_H - 1], fill=BAR_BG)
        draw.rectangle([8, 8, 15, 15], fill=GREEN)
        self.text(draw, 24, 4, "live", GREEN, BAR_BG)
        self.text(draw, SCREEN[0] - 8 - 5 * self.cw, 4, "15:42", FG, BAR_BG)
        top = SCREEN[1] - TAB_H
        for i, tab in enumerate(("Lab", "Agents", "Printer")):
            x0, back = i * 160, ACTIVE if tab == "Agents" else BAR_BG
            draw.rectangle([x0, top, x0 + 159, SCREEN[1] - 1], fill=back)
            self.text(draw, x0 + (160 - len(tab) * self.cw) // 2, top + 20, tab, FG, back)

    def panel(self, images, state, frame=0):
        from PIL import Image, ImageDraw

        man, col = self.man, self.col
        img = Image.new("RGB", SCREEN, col["paper"])
        draw = ImageDraw.Draw(img)
        self.chrome(draw)
        ox, oy = man["panel"]["x"], man["panel"]["y"]
        scene = man["scene"]
        self.bits(img, images[state], ox + scene["x"], oy + scene["y"])
        loop = scene["states"][state].get("loop")
        if loop:
            self.bits(img, images[state + "_loop"][frame], ox + scene["x"] + loop["x"], oy + scene["y"] + loop["y"])
        agent_states, task = DEMO[state]
        for agent in man["agents"]:
            look = man["labels"][agent_states.get(agent["name"], "idle")]
            fg, bg = (col["paper"], col["ink"]) if look == "inverted" else (col[look], col["paper"])
            self.text(draw, ox + agent["label"]["x"], oy + agent["label"]["y"], agent["name"].upper(), fg, bg)
        t = man["task"]
        if len(task) > t["chars"]:
            task = task[: t["chars"] - 1] + "~"
        self.text(
            draw, ox + t["x"] + (t["chars"] - len(task)) * self.cw // 2, oy + t["y"], task, col["ink"], col["paper"]
        )
        return img


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--font", help="Terminus PSF (.psf.gz) with 8x16 cells, as used on the Pi")
    ap.add_argument("--gif", help="write a 480x320 animation of the working loop here")
    ap.add_argument("--stills", help="write the working, idle and blocked panels side by side here")
    args = ap.parse_args()
    man, images, errors = load()
    if not errors:
        errors += check(man, images)
    for e in errors:
        print("ERROR:", e)
    if errors:
        return 1
    print("assets OK")
    if not (args.gif or args.stills):
        return 0
    from PIL import Image

    font = None
    if args.font:
        sys.path.insert(0, str(REPO))
        from dashboard import Font

        font = Font(zlib.decompress(Path(args.font).read_bytes(), 31))
    p = Painter(man, font)
    loop = man["scene"]["states"]["working"]["loop"]
    if args.gif:
        frames = [p.panel(images, "working", f) for f in range(loop["frames"])]
        frames[0].save(args.gif, save_all=True, append_images=frames[1:], duration=loop["frame_ms"], loop=0)
    if args.stills:
        panels = [p.panel(images, "working", 5), p.panel(images, "idle"), p.panel(images, "blocked")]
        sheet = Image.new("RGB", (SCREEN[0] * 3 + 16, SCREEN[1]), (40, 40, 40))
        for i, panel in enumerate(panels):
            sheet.paste(panel, (i * (SCREEN[0] + 8), 0))
        sheet.save(args.stills)
    return 0


if __name__ == "__main__":
    sys.exit(main())
