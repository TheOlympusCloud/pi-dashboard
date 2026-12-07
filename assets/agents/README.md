# Agents panel art

Character art for the Agents page: seven agents in a temple colonnade, with one task line per agent below.

Everything is designed for the client's small font, `FullGreek-TerminusBold16` (8x16 px cells). The panel is 60x15 cells (480x240 px) and starts at y=24, between the status bar and the tab bar.

| File | Content |
|---|---|
| `manifest.json` | grid, palette, sprite slots, text areas, states, timings, ambient spots |
| `background.txt` | three 60x15 layers one after another: glyphs, foreground colours, background colours |
| `sprites/<agent>.txt` | the frames of one agent, 7x5 cells each |
| `tools/make_scene.py` | writes `background.txt` and `manifest.json`; all layout numbers live here |
| `tools/preview.py` | checks the assets and renders previews (rendering needs Pillow) |

## Format

- **Colours** are one-letter keys into `palette` (RGB888). In a colour layer, `.` means the default: `default_fg` / `default_bg` for the background, the agent's `color` for a sprite (a space also means the default there).
- **Lines may be shorter** than the grid; pad glyph lines with spaces and colour lines with `.`.
- **Sprite files:** a line starting with `@` names a frame. The next 5 lines are its glyphs and the 5 after that its colours. Read those 10 lines by position, because a glyph row can be empty or start with any character. Between frames, empty lines and lines starting with `#` are skipped.
- **Sprites are drawn over the background.** A space in a sprite is transparent and the background cell shows through. Other cells use the sprite's foreground on the background layer's background colour.
- **States:** `agents[].states` lists the frame names for `idle`, `working` and `blocked`. `frame_ms` gives the time per frame; `0` means a still frame.
- **Text areas:** `agents[].task` is where the client writes the task (50 cells), and `agents[].marker` is one cell for the state marker from `markers`. The agent names in the task rows are part of the background.
- **Ambient:** each entry in `ambient` is one cell that loops through `frames`, each shown for its own `ms`.

## Redraw cost

Nothing here needs more than a few cells per tick:

- idle and blocked sprites are still frames;
- a working loop changes one to three text rows of one 7-cell sprite (`preview.py --check` lists them per agent);
- the ambient layer is four stars that flash one at a time and one brazier flame, one cell each.

## Check and preview

```sh
python3 assets/agents/tools/preview.py --check --font /usr/share/consolefonts/FullGreek-TerminusBold16.psf.gz
python3 assets/agents/tools/preview.py --scene scene.png --sheet sheet.png --font <same font>
```

With `--font`, the check also fails on any glyph the font lacks. Without it, previews are drawn with DejaVu Sans Mono Bold in the same cells, which is close but not identical.
