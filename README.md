# pi-dashboard

A touch dashboard for a Raspberry Pi Model B+ (ARMv6, 700 MHz, 512 MB) with an Adafruit PiTFT 3.5" resistive display. A small aggregator on a lab server collects the data. The Pi only fetches one compact JSON file and draws it.

- `dashboard.py` is the Pi client. It uses the Python standard library only, so nothing is installed on the Pi. It draws straight into the PiTFT framebuffer (`fb_hx8357d`, 480x320 RGB565) and copies only the screen bands that changed, so fbtft sends only those lines over SPI. Between updates it sleeps in `select()`.
- Touch comes from the STMPE610 (`stmpe-ts`) through evdev. A swipe of at least 80 px to the left shows the next page, to the right the previous one, and the pages wrap around. Taps do nothing. A press's start and end are the medians of its first and last quarter of samples, without the noisy first and last sample. A press of two samples or fewer counts as a tap.
- `aggregator.py` runs on a lab server and serves the JSON. Its Agents page comes from Multica; the other pages still come from `mock/dashboard.json`. Until the aggregator is deployed, the client reads that mock file directly.

Why no pygame: on this board it needs SDL2 from apt (root) before it can even import, and SDL2 has no output for this framebuffer anyway. The standard library plus the Terminus console fonts already on Raspberry Pi OS (`/usr/share/consolefonts`) cover everything the screen needs.

## Screen

Every page fills the screen: there is no status bar and no tab bar. A rows page has 10 rows of 32 px. A page with more than 10 items shows `+N more` in its last row. Up to 4 pages are shown, in the order the aggregator sends them.

Text uses Terminus Bold from `/usr/share/consolefonts`: `Uni2-TerminusBold16` (8x16) for the Agents page and `Uni2-TerminusBold24x12` for the rows.

### Agents page

A page with `agents` (see the contract) is drawn as the scene in `assets/agents`: a black-and-white halftone picture of a small pet at a computer, the agent names under it and one task line. The format is in `assets/agents/README.md`.

- **One scene for all agents:** `working` while any agent works (the pet types, a 12-frame loop), otherwise `blocked` while any agent is blocked (it stares at a warning), otherwise `idle` (it sleeps). `working` and `idle` are Multica statuses; any other status (for example `offline`, `error` or the aggregator's `unknown`) counts as blocked. An agent in the art but missing from the feed counts as idle. An empty feed means there is no data yet, so it counts as blocked.
- **Names** are bright while the agent works, dim while it is idle and inverted while it is blocked. Agents without a name in the art still count for the scene and the task line.
- **Task line:** `NAME  ISSUE title`, cut to 60 characters with a `~`. It cycles through the agents that have a task, one every 4 s, and starts again from the first when the feed changes. Normally only working agents have a task; while the aggregator is stale every agent shows its "no update from Multica".
- **Only the lines that changed are redrawn.** The client keeps the scene as screen lines and repaints the band from the first to the last line that differs: the whole scene on a state change, about 185 lines of the moving part on each loop frame. fbtft sends one range of lines per update anyway. The text under the scene is repainted when a name's colour or the task changes. Between changes the process sleeps until the next frame or task is due. Nothing animates while another page is shown or while nobody works.
- **Placement:** the art's panel is 480x240 px, centred on the screen with paper above and below. Art rendered for the whole 480x320 screen only needs its manifest's `panel` changed.
- **Frame time:** one loop frame every 150 ms, about 6.7 a second (`loop.frame_ms` in the manifest). The panel cannot show more than about 10 loop frames a second: fbtft waits 40 ms before it sends, and a frame takes about 45 ms over SPI. Frame and task times under `TICK_MS` (100 ms) are rejected.
- If the art cannot be loaded, the client logs why and shows the Agents page as rows: name, then the issue or the status.

If the aggregator can't be reached or sends something invalid, the last good data stays on screen and a small red square shows in the top right corner until it answers again. Swipes keep working.

## JSON contract

`GET <DASH_URL>` returns:

```json
{
  "pages": [
    {
      "title": "Printer",
      "items": [
        {"name": "benchy.gcode", "value": "42%", "state": "busy", "progress": 0.42},
        {"name": "nozzle", "value": "210/210 C", "state": "ok"}
      ]
    }
  ]
}
```

| Field | Required | Meaning |
|---|---|---|
| `pages[].title` | yes | page name (not drawn); the first 4 pages are shown |
| `pages[].items[].name` | no | left text |
| `pages[].items[].value` | no | right text, up to 16 characters, in the state colour |
| `pages[].items[].state` | no | `ok` green, `busy` blue, `warn` amber, `err` red, anything else grey |
| `pages[].items[].progress` | no | 0–1; draws a bar under the row |
| `pages[].agents[]` | instead of `items` | makes the page the Agents scene (32 agents at most) |
| `pages[].agents[].name` | no | matched to the art by name, ignoring case |
| `pages[].agents[].status` | no | Multica status: `working`, `idle`, anything else counts as blocked |
| `pages[].agents[].issue`, `.title` | no | the running issue's identifier and title (200 characters at most) |

```json
{"title": "Agents", "agents": [{"name": "Iris", "status": "working", "issue": "OLYMPUS-1", "title": "Enclosure"}, {"name": "Talos", "status": "idle"}]}
```

The aggregator decides everything shown: which services, how values are formatted, and when something counts as `warn`. So the Pi never needs a change when a page changes. Tokens stay on the aggregator.

## Install on the Pi

1. **One-time root setup**: copy `deploy/pi-setup.sh` to the Pi and run `sudo sh pi-setup.sh`, then `sudo reboot`. See "Pi changes" below.
2. **Deploy or update** (no root), from a checkout: `deploy/install.sh admin@<pi-address>`. This copies the app to `~/pi-dashboard`, installs the user unit `pi-dashboard.service`, and (re)starts it. `~/pi-dashboard/dashboard.env` is created on the first deploy only, so your settings survive updates.
3. **Logs**: `journalctl --user-unit pi-dashboard` on the Pi. It logs aggregator state changes and every press with the raw and screen coordinates of its start and end.

Settings in `~/pi-dashboard/dashboard.env`. Apply changes with `systemctl --user restart pi-dashboard`.

| Variable | Default | |
|---|---|---|
| `DASH_URL` | `http://127.0.0.1:8080/dashboard.json` | `http://` or `file://` |
| `DASH_POLL` | `10` | seconds between polls |
| `DASH_TOUCH_CAL` | `108,3850,3968,217,1` | raw `x0,x1,y0,y1,swap`: with `swap=1`, raw Y maps to screen x (`x0` → left edge, `x1` → right edge) and raw X maps to screen y (`y0` → top, `y1` → bottom). The default is Adafruit's matrix for `rotate=90`. |

To re-calibrate, tap the four corners of the screen and read the `raw=` values from the log (for a tap, start and end are about the same point).

## Aggregator

`aggregator.py` runs on a lab server. It uses only the Python standard library (3.11 or newer) and the `multica` CLI. Every 30 s it reads Multica and serves `GET /dashboard.json` on port 8080. Pages without a live source yet (Lab, Printer) come from `mock/dashboard.json`.

From Multica it serves each agent's name and status and, for a working agent, the identifier and title of the issue it is running. Nothing else: the aggregator builds those four fields itself, so instructions, MCP config, comments and every other field stay on the server. So does the token. The aggregator only runs `multica agent list`, `multica agent tasks` and `multica issue get`. A brief outage keeps the last good agents. From the 3rd failed poll in a row (about 90 s), every agent is served as `unknown` with the task "no update from Multica", which the Pi draws as blocked, so old work never looks live. Each change between working and failing is logged once.

Install it as the user that will run it, without root:

1. Install the `multica` CLI on the server.
2. From a checkout, copy the files over:

   ```sh
   ssh user@server 'mkdir -p ~/pi-dashboard/mock ~/.config/systemd/user'
   scp aggregator.py deploy/aggregator.env user@server:pi-dashboard/
   scp mock/dashboard.json user@server:pi-dashboard/mock/
   scp deploy/pi-dashboard-aggregator.service user@server:.config/systemd/user/
   ```

3. On the server, fill in `MULTICA_SERVER_URL` and `MULTICA_WORKSPACE_ID` in `~/pi-dashboard/aggregator.env`.
4. Create a personal access token (`mul_...`) in Multica, then store it on the server, in bash. The token is typed at a hidden prompt, so it never reaches the shell history or the process list:

   ```sh
   install -d -m 700 ~/.config/pi-dashboard
   (umask 077; read -rsp 'Multica token: ' t; echo; printf 'MULTICA_TOKEN=%s\n' "$t" > ~/.config/pi-dashboard/multica.env)
   ```

   A Multica token can do whatever its account can. For a hard read-only boundary, create it from a separate Multica account with the least rights that still lists the agents.
5. Start it, and let it start at boot:

   ```sh
   loginctl enable-linger "$USER"
   systemctl --user daemon-reload && systemctl --user enable --now pi-dashboard-aggregator
   curl -s localhost:8080/dashboard.json
   ```

6. On the Pi, set `DASH_URL=http://<server>:8080/dashboard.json` in `~/pi-dashboard/dashboard.env` and run `systemctl --user restart pi-dashboard`.

Logs: `journalctl --user-unit pi-dashboard-aggregator`.

## Pi changes

`deploy/pi-setup.sh` makes these changes and nothing else:

| Change | Why | Revert |
|---|---|---|
| Remove `fbcon=map:10 fbcon=font:VGA8x8` from `/boot/firmware/cmdline.txt` (a backup is saved as `cmdline.txt.pre-dashboard`) | the text console would otherwise draw over the dashboard | copy the backup back |
| Delete `/etc/systemd/system/getty@tty1.service.d/autologin.conf` | no logged-in shell on tty1 | `sudo raspi-config nonint do_boot_behaviour B2` |
| `loginctl enable-linger admin` | the dashboard user service starts at boot | `loginctl disable-linger admin` |
| Disable `rpcbind.socket`, `rpcbind.service`, `nfs-blkmap.service` | NFS isn't used; rpcbind listens on port 111 | `systemctl enable --now` the same units |
| Create `/etc/cloud/cloud-init.disabled` | cloud-init only matters on first boot and costs ~40 s of every boot | delete the file |

## Measured on the B+

These are the dashboard process's own numbers, measured with `/proc/<pid>/schedstat` and `/proc/<pid>/status` against the mock served over HTTP from the Pi itself.

| Case | CPU | RSS |
|---|---|---|
| Idle: data unchanged, 10 s poll | 0.07 % | 11.0 MB (4.0 MB private, the rest is the shared python3 binary and libs) |
| Active: every visible row changes on every 10 s poll | 0.53 % | 11.0 MB |
| Stress: 1 s poll, every row changes every second | 4.9 % | 11.0 MB |

With the Agents page (120 s windows, read from a local file, 10 s poll). "All tasks" adds the kernel, including fbtft sending the lines over SPI.

| Case | Process CPU | All tasks | RSS |
|---|---|---|---|
| Agents page, every agent idle (still scene) | 0.06 % | 0.22 % | 15.2 MB |
| Agents page, 4 working (loop at 500 ms a frame, task line cycling) | 2.0 % | 3.5 % | 15.2 MB |

The working loop at other frame times (60 s windows, same feed). "Shown" is what reached the panel, from the SPI byte count:

| Frame time | Drawn | Shown | Process CPU | All tasks |
|---|---|---|---|---|
| 250 ms | 4 /s | 4 /s | 3.3 % | 6.4 % |
| 200 ms | 5 /s | 5 /s | 3.8 % | 7.6 % |
| 150 ms (default) | 6.7 /s | 6.7 /s | 4.9 % | 9.6 % |
| 100 ms | 10 /s | 10 /s | 7.7 % | 14.8 % |
| 67 ms | 15 /s | 10 /s | 10.2 % | 17.3 % |

A loop frame costs about 10 ms of CPU in the process and flushes about 185 lines. The scene's screen lines take about 3.5 MB, so RSS is about 15 MB on every page since the halftone scene.

The draw times and the rows-page CPU figures above were measured with the earlier layout: a status bar with a clock, 8 rows of 30 px and a tab bar.

| Draw | Time |
|---|---|
| Start-up to first frame | ~1 s (interpreter 0.5 s, imports 0.1–0.35 s, fonts 50 ms, first draw 300 ms) |
| First full screen (cold glyph cache) | 300 ms |
| Full redraw (page switch) | ~180 ms |
| One row | ~16 ms |
| Agents art, loaded at start-up | 420 ms CPU |
| Agents page, full scene and text (first draw) | 88 ms CPU |

## Development

```sh
python3 -m unittest        # tests, standard library only
uvx ruff check . && uvx ruff format --check .
shellcheck deploy/*.sh
python3 assets/agents/tools/preview.py --check
```
