# pi-dashboard

A touch dashboard for a Raspberry Pi Model B+ (ARMv6, 700 MHz, 512 MB) with an Adafruit PiTFT 3.5" resistive display. A small aggregator on a lab server collects the data. The Pi only fetches one compact JSON file and draws it.

- `dashboard.py` is the Pi client. It uses the Python standard library only, so nothing is installed on the Pi. It draws straight into the PiTFT framebuffer (`fb_hx8357d`, 480x320 RGB565) and copies only the screen bands that changed, so fbtft sends only those lines over SPI. Between updates it sleeps in `select()`.
- Touch comes from the STMPE610 (`stmpe-ts`) through evdev. A tap uses the median of the press samples. The tab bar is the only tap target, and each tab is at least 120x56 px.
- The aggregator is not written yet. Until it exists, the client reads the mock in `mock/dashboard.json`.

Why no pygame: on this board it needs SDL2 from apt (root) before it can even import, and SDL2 has no output for this framebuffer anyway. The standard library plus the Terminus console fonts already on Raspberry Pi OS (`/usr/share/consolefonts`) cover everything the screen needs.

## Screen

A 24 px status bar shows `live`, `connecting` or `offline Nm` and the clock. Below it are 8 rows of 30 px, and a tab bar of 56 px at the bottom, one tab per page (4 at most). A page with more than 8 items shows `+N more` in its last row.

If the aggregator can't be reached or sends something invalid, the last good data stays on screen and the status bar turns red (`offline 3m`). Taps keep working.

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
| `pages[].title` | yes | tab label; the first 4 pages are shown |
| `pages[].items[].name` | no | left text |
| `pages[].items[].value` | no | right text, up to 16 characters, in the state colour |
| `pages[].items[].state` | no | `ok` green, `busy` blue, `warn` amber, `err` red, anything else grey |
| `pages[].items[].progress` | no | 0–1; draws a bar under the row |

The aggregator decides everything shown: which services, how values are formatted, and when something counts as `warn`. So the Pi never needs a change when a page changes. Tokens stay on the aggregator.

## Install on the Pi

1. **One-time root setup**: copy `deploy/pi-setup.sh` to the Pi and run `sudo sh pi-setup.sh`, then `sudo reboot`. See "Pi changes" below.
2. **Deploy or update** (no root), from a checkout: `deploy/install.sh admin@<pi-address>`. This copies the app to `~/pi-dashboard`, installs the user unit `pi-dashboard.service`, and (re)starts it. `~/pi-dashboard/dashboard.env` is created on the first deploy only, so your settings survive updates.
3. **Logs**: `journalctl --user-unit pi-dashboard` on the Pi. It logs aggregator state changes and every tap with raw and screen coordinates.

Settings in `~/pi-dashboard/dashboard.env`. Apply changes with `systemctl --user restart pi-dashboard`.

| Variable | Default | |
|---|---|---|
| `DASH_URL` | `http://127.0.0.1:8080/dashboard.json` | `http://` or `file://` |
| `DASH_POLL` | `10` | seconds between polls |
| `DASH_TOUCH_CAL` | `108,3850,3968,217,1` | raw `x0,x1,y0,y1,swap`: with `swap=1`, raw Y maps to screen x (`x0` → left edge, `x1` → right edge) and raw X maps to screen y (`y0` → top, `y1` → bottom). The default is Adafruit's matrix for `rotate=90`. |

To re-calibrate, tap the four corners of the screen and read the `raw=` values from the log.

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

| Draw | Time |
|---|---|
| Start-up to first frame | ~1 s (interpreter 0.5 s, imports 0.1–0.35 s, fonts 50 ms, first draw 300 ms) |
| First full screen (cold glyph cache) | 300 ms |
| Full redraw (tab switch) | ~180 ms |
| One row | ~16 ms |
| Status bar (clock) | ~10 ms |

## Development

```sh
python3 -m unittest        # tests, standard library only
uvx ruff check . && uvx ruff format --check .
```
