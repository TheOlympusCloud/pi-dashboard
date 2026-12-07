#!/usr/bin/env python3
"""Check the Agents panel assets and render previews.

    python3 assets/agents/tools/preview.py --check [--font FullGreek-TerminusBold16.psf.gz]
    python3 assets/agents/tools/preview.py --scene scene.png --sheet sheet.png [--font ...]

--check needs only the standard library. With --font it also checks that the Terminus font has every glyph.
Rendering needs Pillow. Without --font it draws with DejaVu Sans Mono Bold in the same 8x16 cells, which is
close but not what the panel shows.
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

# Shown in the scene preview: agent -> (state, working frame, task text)
DEMO = {
    "Atlas": ("working", 0, "OLYMPUS-436 Pi Dashboard: native dashboard"),
    "Daedalus": ("working", 1, "OLYMPUS-440 Agents panel: Multica feed + animation"),
    "Iris": ("working", 2, "OLYMPUS-439 ASCII art for the Agents panel"),
    "Argus": ("working", 0, "OLYMPUS-438 Review: native PiTFT client"),
    "Talos": ("idle", 0, ""),
    "Ariadne": ("blocked", 0, "OLYMPUS-412 Printer protocol: waiting for a capture"),
    "Janus": ("working", 1, "OLYMPUS-431 Deploy the aggregator host"),
}


def pad(line, width, fill):
    return line.ljust(width, fill)[:width]


def load():
    man = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    cols, rows = man["grid"]["cols"], man["grid"]["rows"]
    lines = (ROOT / man["background"]["file"]).read_text(encoding="utf-8").split("\n")
    errors = []
    if len(lines) < rows * 3:
        errors.append(f"background: {len(lines)} lines, expected {rows * 3}")
    for n, line in enumerate(lines[: rows * 3]):
        if len(line) > cols:
            errors.append(f"background line {n + 1}: {len(line)} > {cols} columns")
    bg = [[pad(x, cols, f) for x in lines[i * rows : (i + 1) * rows]] for i, f in enumerate(" ..")]
    sprites = {}
    w, h = man["sprite"]["w"], man["sprite"]["h"]
    for agent in man["agents"]:
        frames, name = {}, agent["name"]
        text = (ROOT / agent["file"]).read_text(encoding="utf-8").split("\n")
        i = 0
        while i < len(text):
            line = text[i]
            i += 1
            if not line.startswith("@"):
                if line and not line.startswith("#"):
                    errors.append(f"{name}: stray line {i}: {line!r}")
                continue
            block = text[i : i + 2 * h]
            i += 2 * h
            if len(block) < 2 * h or any(len(x) > w for x in block):
                errors.append(f"{name} {line}: frame is not {w}x{h} glyphs + {w}x{h} colours")
            block += [""] * (2 * h - len(block))
            frames[line[1:].strip()] = ([pad(x, w, " ") for x in block[:h]], [pad(x, w, ".") for x in block[h:]])
        for state, names in agent["states"].items():
            for f in names:
                if f not in frames:
                    errors.append(f"{name}: state {state} needs missing frame {f}")
        sprites[name] = frames
    return man, bg, sprites, errors


def check(man, bg, sprites, font):
    errors, palette, glyphs = [], man["palette"], set()
    glyphs.update(*bg[0])
    for layer in bg[1:]:
        for row in layer:
            errors += [f"background: unknown colour {c!r}" for c in set(row) - set(palette) - {"."}]
    for name, frames in sprites.items():
        for fname, (g, c) in frames.items():
            glyphs.update(*g)
            for row in c:
                errors += [f"{name} @{fname}: unknown colour {k!r}" for k in set(row) - set(palette) - {".", " "}]
    for spot in man["ambient"]:
        glyphs.update(f["glyph"] for f in spot["frames"])
    glyphs.update(m["glyph"] for m in man["markers"].values())
    if font:
        errors += [f"font has no glyph for {g!r} (U+{ord(g):04X})" for g in sorted(glyphs) if g not in font.map]
    # A sprite cell may only change the rows its frames differ in: report the cost of each working loop.
    for agent in man["agents"]:
        frames = [sprites[agent["name"]][f] for f in agent["states"]["working"] if f in sprites[agent["name"]]]
        rows = {r for a, b in zip(frames, frames[1:] + frames[:1]) for r in range(len(a[0])) if a[0][r] != b[0][r]}
        rows |= {r for a, b in zip(frames, frames[1:] + frames[:1]) for r in range(len(a[1])) if a[1][r] != b[1][r]}
        print(f"{agent['name']:9} working loop: {len(frames)} frames, rows touched {sorted(rows)}")
    print("glyphs used:", "".join(sorted(glyphs - {" "})))
    return errors


class Painter:
    def __init__(self, man, font):
        from PIL import ImageFont

        self.man, self.font = man, font
        self.cw, self.ch = man["cell"]["w"], man["cell"]["h"]
        self.pal = {k: tuple(v) for k, v in man["palette"].items()}
        self.ttf = None if font else ImageFont.truetype(FALLBACK_TTF, FALLBACK_SIZE)

    def cell(self, draw, x, y, ch, fg, bg):
        draw.rectangle([x, y, x + self.cw - 1, y + self.ch - 1], fill=bg)
        if ch == " ":
            return
        if self.font:
            g = self.font.glyph(ch, b"\x01\x00", b"\x00\x00")
            for i in range(self.cw * self.ch):
                if g[i * 2]:
                    draw.point((x + i % self.cw, y + i // self.cw), fill=fg)
            return
        half_h, half_w = self.ch // 2, self.cw // 2
        blocks = {
            "█": (0, 0, self.cw, self.ch),
            "▄": (0, half_h, self.cw, self.ch),
            "▀": (0, 0, self.cw, half_h),
            "▌": (0, 0, half_w, self.ch),
            "▐": (half_w, 0, self.cw, self.ch),
        }
        if ch in blocks:
            a, b, c, d = blocks[ch]
            draw.rectangle([x + a, y + b, x + c - 1, y + d - 1], fill=fg)
        else:
            draw.text((x + self.cw / 2, y + self.ch / 2), ch, font=self.ttf, fill=fg, anchor="mm")

    def colours(self, bg, col, row):
        fg = bg[1][row][col]
        back = bg[2][row][col]
        return (
            self.pal[self.man["default_fg"] if fg == "." else fg],
            self.pal[self.man["default_bg"] if back == "." else back],
        )

    def background(self, draw, bg, ox, oy):
        for row, line in enumerate(bg[0]):
            for col, ch in enumerate(line):
                self.cell(draw, ox + col * self.cw, oy + row * self.ch, ch, *self.colours(bg, col, row))

    def sprite(self, draw, bg, frame, base, col0, row0, ox, oy):
        glyphs, colours = frame
        for r, line in enumerate(glyphs):
            for c, ch in enumerate(line):
                if ch == self.man["sprite"]["transparent"]:
                    continue
                key = colours[r][c]
                fg = self.pal[base if key in ". " else key]
                back = self.colours(bg, col0 + c, row0 + r)[1] if bg else self.pal[self.man["default_bg"]]
                self.cell(draw, ox + (col0 + c) * self.cw, oy + (row0 + r) * self.ch, ch, fg, back)

    def text(self, draw, x, y, s, fg, bg):
        for i, ch in enumerate(s):
            self.cell(draw, x + i * self.cw, y, ch, fg, bg)


def render_scene(man, bg, sprites, font, path):
    from PIL import Image, ImageDraw

    p = Painter(man, font)
    img = Image.new("RGB", SCREEN, p.pal["k"])
    draw = ImageDraw.Draw(img)
    ox, oy = man["grid"]["origin_px"]
    # Stand-ins for the client's status bar and tab bar, which are not part of these assets.
    draw.rectangle([0, 0, SCREEN[0] - 1, STATUS_H - 1], fill=BAR_BG)
    draw.rectangle([8, 8, 15, 15], fill=GREEN)
    p.text(draw, 24, 4, "live", GREEN, BAR_BG)
    p.text(draw, SCREEN[0] - 8 - 5 * p.cw, 4, "15:42", FG, BAR_BG)
    top = SCREEN[1] - TAB_H
    draw.rectangle([0, top, SCREEN[0] - 1, SCREEN[1] - 1], fill=BAR_BG)
    for i, tab in enumerate(("Lab", "Agents", "Printer")):
        x0, back = i * 160, ACTIVE if tab == "Agents" else BAR_BG
        draw.rectangle([x0, top, x0 + 159, SCREEN[1] - 1], fill=back)
        p.text(draw, x0 + (160 - len(tab) * p.cw) // 2, top + 20, tab, FG, back)
    p.background(draw, bg, ox, oy)
    for agent in man["agents"]:
        state, n, task = DEMO[agent["name"]]
        frame = sprites[agent["name"]][agent["states"][state][n]]
        p.sprite(draw, bg, frame, agent["color"], agent["slot"]["col"], agent["slot"]["row"], ox, oy)
        mark, t = man["markers"][state], agent["task"]
        m = agent["marker"]
        p.cell(draw, ox + m["col"] * p.cw, oy + m["row"] * p.ch, mark["glyph"], p.pal[mark["fg"]], p.pal["k"])
        if len(task) > t["width"]:
            task = task[: t["width"] - 1] + "~"
        colour = p.pal["r"] if state == "blocked" else p.pal["w"]
        p.text(draw, ox + t["col"] * p.cw, oy + t["row"] * p.ch, task, colour, p.pal["k"])
    img.save(path)


def render_sheet(man, sprites, font, path, scale=2):
    from PIL import Image, ImageDraw

    p = Painter(man, font)
    w, h = man["sprite"]["w"], man["sprite"]["h"]
    order = ["idle", "work1", "work2", "work3", "blocked"]
    label_w, pitch_x, pitch_y = 9, w + 2, h + 1
    size = ((label_w + len(order) * pitch_x) * p.cw, (1 + len(man["agents"]) * pitch_y) * p.ch)
    img = Image.new("RGB", size, p.pal["k"])
    draw = ImageDraw.Draw(img)
    for i, name in enumerate(order):
        p.text(draw, (label_w + i * pitch_x) * p.cw, 0, name, p.pal["g"], p.pal["k"])
    for j, agent in enumerate(man["agents"]):
        y = 1 + j * pitch_y
        p.text(draw, 0, (y + 2) * p.ch, agent["name"], p.pal[agent["color"]], p.pal["k"])
        for i, name in enumerate(order):
            frame = sprites[agent["name"]].get(name)
            if frame:
                p.sprite(draw, None, frame, agent["color"], label_w + i * pitch_x, y, 0, 0)
    img.resize((size[0] * scale, size[1] * scale), Image.NEAREST).save(path)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--font", help="Terminus PSF (.psf.gz) with 8x16 cells, as used on the Pi")
    ap.add_argument("--scene", help="write the 480x320 scene preview PNG here")
    ap.add_argument("--sheet", help="write the sprite sheet PNG here")
    args = ap.parse_args()
    font = None
    if args.font:
        sys.path.insert(0, str(REPO))
        from dashboard import Font

        font = Font(zlib.decompress(Path(args.font).read_bytes(), 31))
    man, bg, sprites, errors = load()
    errors += check(man, bg, sprites, font)
    for e in errors:
        print("ERROR:", e)
    if errors:
        return 1
    print("assets OK")
    if args.scene:
        render_scene(man, bg, sprites, font, args.scene)
    if args.sheet:
        render_sheet(man, sprites, font, args.sheet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
