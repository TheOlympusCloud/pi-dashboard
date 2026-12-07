#!/usr/bin/env python3
"""Generate background.txt and manifest.json for the Agents panel. The sprites in sprites/ are drawn by hand.

Run from anywhere: python3 assets/agents/tools/make_scene.py
"""

import json
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent

# Character grid: the panel sits between the client's 24 px status bar and 56 px tab bar.
CELL_W, CELL_H = 8, 16  # FullGreek-TerminusBold16, the client's small font
COLS, ROWS = 60, 15  # 480 x 240 px
ORIGIN_PX = (0, 24)

SPRITE_W, SPRITE_H = 7, 5
SLOT_PITCH = 8  # 7 sprite cells + 1 temple column
FIRST_SLOT_COL = 2
ROW_SKY, ROW_BEAM, ROW_SPRITE, ROW_PLINTH, ROW_TASKS = 0, 1, 2, 7, 8
NAME_W = 8  # longest name: Daedalus
TASK_COL = 10

# Every frame time is a whole second: the client draws at most twice a second, and with whole seconds the
# idle scene wakes it at most once a second (README: Agents page, frame budget).
WORK_FRAME_MS = 1000

PALETTE = {
    "k": (12, 12, 14),  # panel background, same as the client's BG
    "w": (235, 235, 235),
    "g": (130, 130, 136),
    "d": (70, 72, 80),
    "s": (200, 196, 180),  # marble
    "S": (120, 116, 104),  # marble in shadow
    "y": (255, 200, 60),
    "a": (255, 140, 0),
    "r": (244, 67, 54),
    "n": (76, 175, 80),
    "b": (66, 150, 243),
    "c": (80, 200, 220),
    "v": (170, 110, 240),
    "p": (240, 120, 160),
    "z": (205, 127, 50),  # bronze
}

# name, base colour, working frames
AGENTS = [
    ("Atlas", "y", 3),
    ("Daedalus", "a", 3),
    ("Iris", "v", 3),
    ("Argus", "n", 3),
    ("Talos", "z", 3),
    ("Ariadne", "p", 3),
    ("Janus", "b", 2),
]

# Sky: col -> (glyph, colour)
SKY = {
    3: ("·", "w"),
    8: ("·", "g"),
    13: (".", "w"),
    20: ("·", "w"),
    24: ("~", "d"),
    25: ("~", "d"),
    26: ("~", "d"),
    31: ("·", "g"),
    36: (".", "w"),
    41: ("~", "d"),
    42: ("~", "d"),
    45: ("·", "w"),
    50: (")", "y"),  # crescent moon
    54: (".", "g"),
    57: ("·", "w"),
}
# Twinkling stars: col -> ms the star stays dim before one short flash. Different lengths keep them out of step.
TWINKLE = {8: 7000, 20: 11000, 31: 5000, 45: 13000}
TWINKLE_FLASH_MS = 1000
BRAZIER_COL = 59
FLAME = [("^", "a", 1000), ("'", "y", 1000), ('"', "a", 2000), ("^", "r", 1000)]


def build_background():
    glyph = [[" "] * COLS for _ in range(ROWS)]
    fg = [["."] * COLS for _ in range(ROWS)]
    bg = [["."] * COLS for _ in range(ROWS)]

    def put(col, row, ch, colour, back=None):
        glyph[row][col], fg[row][col] = ch, colour
        if back:
            bg[row][col] = back

    for col, (ch, colour) in SKY.items():
        put(col, ROW_SKY, ch, colour)
    pillars = [FIRST_SLOT_COL - 1 + SLOT_PITCH * i for i in range(len(AGENTS) + 1)]
    for col in range(pillars[-1] + 2):
        put(col, ROW_BEAM, "▄", "s")
    for col in pillars:
        put(col, ROW_SPRITE, "╥", "S")
        for row in range(ROW_SPRITE + 1, ROW_PLINTH - 1):
            put(col, row, "║", "S")
        put(col, ROW_PLINTH - 1, "╨", "S")
    put(BRAZIER_COL, ROW_PLINTH - 2, FLAME[0][0], FLAME[0][1])
    put(BRAZIER_COL, ROW_PLINTH - 1, "U", "z")
    for col in range(COLS):
        put(col, ROW_PLINTH, " ", "k", "s")
    for i, (name, colour, _) in enumerate(AGENTS):
        start = FIRST_SLOT_COL + SLOT_PITCH * i + (NAME_W - len(name)) // 2
        for j, ch in enumerate(name):
            put(start + j, ROW_PLINTH, ch, "k", "s")
        row = ROW_TASKS + i
        for j, ch in enumerate(name):
            put(1 + j, row, ch, colour)
        put(TASK_COL - 1, row, "│", "d")
    return ["".join(r) for r in glyph], ["".join(r) for r in fg], ["".join(r) for r in bg]


def build_manifest():
    agents = []
    for i, (name, colour, work) in enumerate(AGENTS):
        agents.append(
            {
                "name": name,
                "file": f"sprites/{name.lower()}.txt",
                "color": colour,
                "slot": {"col": FIRST_SLOT_COL + SLOT_PITCH * i, "row": ROW_SPRITE},
                "states": {
                    "idle": ["idle"],
                    "working": [f"work{n + 1}" for n in range(work)],
                    "blocked": ["blocked"],
                },
                "marker": {"col": 0, "row": ROW_TASKS + i},
                "task": {"col": TASK_COL, "row": ROW_TASKS + i, "width": COLS - TASK_COL},
            }
        )
    ambient = []
    for col, dim_ms in TWINKLE.items():
        ch, colour = SKY[col]
        ambient.append(
            {
                "name": f"star{col}",
                "col": col,
                "row": ROW_SKY,
                "frames": [
                    {"glyph": ch, "fg": colour, "ms": dim_ms},
                    {"glyph": "*", "fg": "w", "ms": TWINKLE_FLASH_MS},
                ],
            }
        )
    ambient.append(
        {
            "name": "brazier",
            "col": BRAZIER_COL,
            "row": ROW_PLINTH - 2,
            "frames": [{"glyph": ch, "fg": colour, "ms": ms} for ch, colour, ms in FLAME],
        }
    )
    return {
        "version": 1,
        "cell": {"w": CELL_W, "h": CELL_H, "font": "FullGreek-TerminusBold16"},
        "grid": {"cols": COLS, "rows": ROWS, "origin_px": list(ORIGIN_PX)},
        "palette": {k: list(v) for k, v in PALETTE.items()},
        "default_fg": "g",
        "default_bg": "k",
        "background": {"file": "background.txt", "layers": ["glyph", "fg", "bg"]},
        "sprite": {"w": SPRITE_W, "h": SPRITE_H, "layers": ["glyph", "fg"], "transparent": " "},
        "frame_ms": {"idle": 0, "working": WORK_FRAME_MS, "blocked": 0},
        "markers": {
            "idle": {"glyph": "·", "fg": "d"},
            "working": {"glyph": ">", "fg": "n"},
            "blocked": {"glyph": "!", "fg": "r"},
        },
        "agents": agents,
        "ambient": ambient,
    }


def main():
    layers = build_background()
    (OUT / "background.txt").write_text("\n".join("\n".join(layer) for layer in layers) + "\n", encoding="utf-8")
    text = json.dumps(build_manifest(), indent=2, ensure_ascii=False)
    (OUT / "manifest.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
