# Agents panel art

A black-and-white halftone scene for the Agents page: a small orb-shaped pet at a desk in front of a computer. While any agent is working it types: code fills the screen, keys light up, the glow travels round its halo and it blinks. With nobody working it sleeps in front of a dark screen.

## Files

| File | Content |
|---|---|
| `manifest.json` | panel position, colours, scene states, the moving part of the scene, text positions |
| `scene/idle.pbm`, `scene/blocked.pbm`, `scene/working.pbm` | the full 480x208 scene for each state |
| `scene/working_loop.pbm` | the part of the working scene that moves: 12 frames stacked vertically, frame 0 on top |
| `tools/render_scene.py` | Blender script that builds the scene and renders the greyscale frames |
| `tools/halftone.py` | turns those renders into the 1-bit files with a 4x4 ordered dither |
| `tools/preview.py` | checks the assets and renders previews (rendering needs Pillow) |

All images are binary PBM (P4): a set bit is drawn in `ink`, a clear bit in `paper`.

## How the panel is drawn

All positions in the manifest are in pixels, relative to `panel` (480x240 px, centred on the client's 480x320 screen, which shows no bars). Text uses the client's small font, 8x16 px cells.

- **Scene state:** `working` if any agent is working, otherwise `blocked` if any agent is blocked, otherwise `idle`.
- **On a state change,** draw the state's full `image` once.
- **While working,** draw frame after frame of `loop` at `loop.x`, `loop.y`, one every `loop.frame_ms`. Frame 0 of the loop is identical to that part of `working.pbm`. Its `x` and `w` are multiples of 8, so every row starts on a byte.
- **Agent names:** each name in capitals at `agents[].label`, in the colour `labels` gives for that agent's state. `inverted` means `paper` text on `ink`.
- **Task line:** `task` holds 60 characters. With several agents working, show one task at a time and move on every `task.cycle_ms`.

## Redraw cost

Idle and blocked are still images: nothing is redrawn until the state changes. While working, 120 to 170 screen lines change with each frame, about half the screen, so the animation is the most expensive thing on the dashboard. `loop.frame_ms` trades smoothness for CPU.

## Rebuild and check

```sh
blender -b --factory-startup --python-exit-code 1 --python assets/agents/tools/render_scene.py -- /path/to/renders
python3 assets/agents/tools/halftone.py /path/to/renders
python3 assets/agents/tools/preview.py --check
python3 assets/agents/tools/preview.py --gif working.gif --stills stills.png --font /usr/share/consolefonts/Uni2-TerminusBold16.psf.gz
```

Without `--font`, the preview text is drawn with DejaVu Sans Mono Bold in the same cells, which is close but not identical.
