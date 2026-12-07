#!/usr/bin/env python3
"""Turn the greyscale renders of the Agents scene into 1-bit halftone assets (needs Pillow).

    python3 halftone.py <render-dir>

Writes into ../scene: idle.pbm, blocked.pbm and working.pbm (full scenes), working_loop.pbm (the part of the
scene that moves, all frames stacked vertically), and stores where that part sits in ../manifest.json.
Binary PBM, set bit = ink.
"""

import json
import sys
from pathlib import Path

from PIL import Image, ImageChops

OUT = Path(__file__).resolve().parent.parent / "scene"
SCENE_W, SCENE_H = 480, 208
WORK_FRAMES = 12
GAMMA = 2.0  # > 1 keeps the shadows black so the dot pattern carries the light
# 4x4 ordered-dither matrix: gives the regular dot screen of a printed halftone
BAYER = [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]]
MOVE_THRESHOLD = 12  # grey levels (0-255); smaller differences between frames are render noise
ALIGN = 8  # the moving part starts and ends on byte boundaries


def load(path):
    return Image.open(path).convert("L").resize((SCENE_W, SCENE_H), Image.LANCZOS)


def halftone(grey):
    n, px = len(BAYER), grey.load()
    out = Image.new("1", grey.size, 0)
    dst = out.load()
    for y in range(grey.height):
        for x in range(grey.width):
            dst[x, y] = int((px[x, y] / 255) ** GAMMA > (BAYER[y % n][x % n] + 0.5) / (n * n))
    return out


def write_pbm(path, img):
    """img: mode '1', non-zero = ink."""
    rows = bytearray()
    px = img.load()
    for y in range(img.height):
        for x0 in range(0, img.width, 8):
            byte = 0
            for x in range(x0, x0 + 8):
                byte = byte << 1 | (1 if x < img.width and px[x, y] else 0)
            rows.append(byte)
    path.write_bytes(b"P4\n%d %d\n" % img.size + bytes(rows))


def main():
    src = Path(sys.argv[1])
    OUT.mkdir(exist_ok=True)
    write_pbm(OUT / "idle.pbm", halftone(load(src / "idle_00.png")))
    write_pbm(OUT / "blocked.pbm", halftone(load(src / "blocked_00.png")))
    frames = [load(src / f"working_{f:02d}.png") for f in range(WORK_FRAMES)]
    # Everything that moves between frames must lie in one rectangle; the rest is taken from frame 0.
    moved = Image.new("L", frames[0].size, 0)
    for frame in frames[1:]:
        moved = ImageChops.lighter(moved, ImageChops.difference(frames[0], frame))
    x0, y0, x1, y1 = moved.point(lambda v: 255 if v > MOVE_THRESHOLD else 0).getbbox()
    x0, x1 = x0 // ALIGN * ALIGN, -(-x1 // ALIGN) * ALIGN
    base = halftone(frames[0])
    write_pbm(OUT / "working.pbm", base)
    w, h = x1 - x0, y1 - y0
    strip = Image.new("1", (w, h * WORK_FRAMES), 0)
    for f, frame in enumerate(frames):
        strip.paste(halftone(frame).crop((x0, y0, x1, y1)), (0, f * h))
    write_pbm(OUT / "working_loop.pbm", strip)
    manifest_path = OUT.parent / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["scene"]["states"]["working"]["loop"].update(x=x0, y=y0, w=w, h=h, frames=WORK_FRAMES)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"moving part: {w}x{h} at {x0},{y0}")


if __name__ == "__main__":
    main()
