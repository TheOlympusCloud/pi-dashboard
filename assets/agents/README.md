# Agents scene art

A black-and-white halftone scene for the Agents page: a small orb-shaped pet at its desk in front of a computer, with the agents' nameplates on the desk and a mug. The client (`agents_scene.py`) brings it to life: the pet types, reads, runs tests, thinks, dozes and reacts when an agent starts, finishes or gets stuck.

## Files

| File | Content |
|---|---|
| `manifest.json` | version 4: colours, the plate of each mood, where the moving layers sit, and `scene`, the description of the render the plates come from |
| `scene/plate_idle.pbm`, `scene/plate_working.pbm`, `scene/plate_blocked.pbm` | the 480x320 background of each mood without the pet and with an empty monitor; the client draws those |
| `scene/body.pbm`, `scene/body_mask.pbm` | the pet and its halo, cut out along an ellipse: the 12 working frames (the glow travels round the ring), then idle and blocked, stacked vertically; the mask is the ellipse |
| `scene/keys.pbm` | the keyboard in each of the 12 render frames (different keys lit), stacked vertically |
| `scene/idle.pbm`, `scene/blocked.pbm`, `scene/working.pbm`, `scene/working_loop.pbm` | the 480x208 render the plates and layers are built from |
| `tools/render_scene.py` | Blender script that builds the scene and renders the greyscale frames |
| `tools/halftone.py` | turns those renders into the 1-bit render files with a 4x4 ordered dither |
| `tools/build_layers.py` | builds the plates and layers from the render (needs numpy and scipy) |
| `tools/preview.py` | checks the assets, and renders the scene as the Pi plays it (needs Pillow) |

All images are binary PBM (P4): a set bit is drawn in `ink`, a clear bit in `paper`.

## Plates and layers

`build_layers.py` takes the render (480x208) as the top of the screen and continues the desk below it in the same ordered dither: the light under the monitor spreads and fades, and the desk's front edge sits at line 300. It removes the pet's eyes and whatever the monitor shows, because the client draws those for every expression and program. It cuts the pet out of the plates and fills the hole with the wall and desk around it (a smooth fill of their grey, dithered on the same screen-anchored grid), so the client can move the pet in steps of 4 px without a seam. `layers` in the manifest gives the position, size and frames of `body` (with the frames of each mood) and `keys`, and the monitor's screen area as `screen`.

## How the scene is drawn

- **Mood:** `working` if any agent is working, otherwise `blocked` if any agent is blocked, otherwise `idle`. Each mood has its plate.
- **Layers over the plate:** halo and key frames, the eyes, the monitor's text and icons, bubbles, particles, the nameplates and the mug. They are composed line by line, and only lines that change are sent to the screen.
- **Nameplates:** one per agent in the feed, in its order, side by side on the desk: lit while the agent works, dotted while it is idle, framed and blinking while it is blocked. The art holds no names: they come from Multica, so another instance or renamed agents need no change here.
- **Text:** nameplates in `Uni2-TerminusBold16` (8x16), the monitor and bubbles in `Uni2-Terminus12x6` (6x12), both from the Pi's console fonts.

## Rebuild and check

```sh
blender -b --factory-startup --python-exit-code 1 --python assets/agents/tools/render_scene.py -- /path/to/renders
python3 assets/agents/tools/halftone.py /path/to/renders
python3 assets/agents/tools/build_layers.py
python3 assets/agents/tools/preview.py --check
python3 assets/agents/tools/preview.py --gif scene.gif --seconds 120
```

`preview.py` reads the console fonts from `/usr/share/consolefonts`; pass `--fonts DIR` elsewhere. `--check` also plays every act and reaction once. `--gif` plays a scripted day: agents start, one gets blocked and unblocked, they finish and everyone goes idle.
