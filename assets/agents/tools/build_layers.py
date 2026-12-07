#!/usr/bin/env python3
"""Build the fullscreen layers of the Agents scene from the rendered scene (needs numpy and scipy).

    python3 assets/agents/tools/build_layers.py

Reads scene/idle.pbm, scene/blocked.pbm, scene/working.pbm and scene/working_loop.pbm (480x208, from halftone.py)
and writes into scene/:

- plate_idle.pbm, plate_working.pbm, plate_blocked.pbm: 480x320 backgrounds. The rendered scene fills the top
  208 lines with the pet's eyes and the monitor's content removed (the client draws those), and the desk is
  continued below it in the same 4x4 ordered dither.
- halo.pbm: the pet and its halo in every working frame (eyes removed), stacked vertically.
- keys.pbm: the keyboard in every working frame, stacked vertically.

The positions go into manifest.json under "layers".
"""

import json
from pathlib import Path

import numpy as np
from scipy import ndimage

ROOT = Path(__file__).resolve().parent.parent
SCENE = ROOT / "scene"
W, H, SCENE_H = 480, 320, 208
BAYER = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]])
GAMMA = 2.0  # as halftone.py, so the desk below matches the render above
EYES = (118, 75, 183, 117)  # x0, y0, x1, y1 around both eyes; the orb is black there apart from them
HALO = (48, 23, 200, 160)  # the pet and its halo
KEYS = (192, 140, 360, 208)  # the keyboard and its light on the desk
DESK_EDGE = 300  # the desk's front edge on screen


def read_pbm(path):
    _, size, raster = path.read_bytes().split(b"\n", 2)
    w, h = map(int, size.split())
    return np.unpackbits(np.frombuffer(raster, np.uint8)).reshape(h, -1)[:, :w].astype(bool)


def write_pbm(path, bits):
    h, w = bits.shape
    path.write_bytes(b"P4\n%d %d\n" % (w, h) + np.packbits(bits, axis=1).tobytes())


def dither(grey, y0=0):
    """Grey 0..1 -> bits, with the Bayer cell anchored to screen coordinates so bands join without a seam."""
    h, w = grey.shape
    ys, xs = np.mgrid[y0 : y0 + h, 0:w]
    return grey**GAMMA > (BAYER[ys % 4, xs % 4] + 0.5) / 16


def screen_mask(still):
    """The monitor's screen: the dark area inside its lit frame, with whatever is shown on it."""
    grey = ndimage.uniform_filter(still.astype(float), 4)
    dark = grey < 0.08
    dark[:, :270] = dark[:, 400:] = dark[:30] = dark[150:] = False
    labels, n = ndimage.label(dark)
    biggest = 1 + int(np.argmax(ndimage.sum(dark, labels, range(1, n + 1))))
    return ndimage.binary_fill_holes(labels == biggest)


def desk(still):
    """Lines SCENE_H..H: the desk continued below the render. The light at its bottom edge spreads out and fades
    with distance, over a dim desk that darkens toward its front edge."""
    tone = ndimage.uniform_filter(still[SCENE_H - 8 :].astype(float), (8, 8)).mean(axis=0) ** (1 / GAMMA)
    rows = []
    for y in range(SCENE_H, H):
        d = y - SCENE_H
        light = ndimage.gaussian_filter1d(tone, 1 + d * 0.8, mode="nearest") * np.exp(-d / 34)
        ambient = 0.24 * (1 - 0.5 * min(d / (DESK_EDGE - SCENE_H), 1))
        rows.append(np.maximum(light, ambient))
    grey = np.array(rows) * (0.8 + 0.2 * np.cos(np.linspace(-1.3, 1.3, W)))[None, :]  # vignette
    edge = DESK_EDGE - SCENE_H
    grey[edge:] = 0.05  # the front of the desk, in shadow
    grey[edge : edge + 2] = 0.42  # its edge catches a little light
    return dither(np.clip(grey, 0, 1), SCENE_H)


def main():
    stills = {s: read_pbm(SCENE / f"{s}.pbm") for s in ("idle", "working", "blocked")}
    loop = read_pbm(SCENE / "working_loop.pbm").reshape(12, 185, 320)
    frames = np.repeat(stills["working"][None], 12, 0)
    frames[:, 23:208, 48:368] = loop
    x0, y0, x1, y1 = EYES
    for bits in (*stills.values(), *frames):
        bits[y0:y1, x0:x1] = False
    for state, still in stills.items():
        plate = np.zeros((H, W), bool)
        plate[:SCENE_H] = still
        if state != "idle":  # idle's screen is off already
            plate[:SCENE_H][screen_mask(still)] = False
        plate[SCENE_H:] = desk(still)
        write_pbm(SCENE / f"plate_{state}.pbm", plate)
    layers = {}
    for name, (x0, y0, x1, y1) in (("halo", HALO), ("keys", KEYS)):
        write_pbm(SCENE / f"{name}.pbm", np.concatenate([f[y0:y1, x0:x1] for f in frames]))
        layers[name] = {"file": f"scene/{name}.pbm", "x": x0, "y": y0, "w": x1 - x0, "h": y1 - y0, "frames": 12}
    ys, xs = np.nonzero(screen_mask(stills["working"]))
    layers["screen"] = {"x": int(xs.min()), "y": int(ys.min()), "w": int(np.ptp(xs)) + 1, "h": int(np.ptp(ys)) + 1}
    path = ROOT / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["layers"] = layers
    path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(layers))


if __name__ == "__main__":
    main()
