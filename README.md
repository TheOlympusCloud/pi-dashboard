# pi-dashboard

A touch dashboard for a Raspberry Pi Model B+ (ARMv6, 700 MHz, 512 MB) with an Adafruit PiTFT 3.5" resistive display. A small aggregator on a lab server collects the data. The Pi only fetches one compact JSON file and draws it.

- `dashboard.py` is the Pi client. It uses the Python standard library only. It draws straight into the PiTFT framebuffer (`fb_hx8357d`, 480x320 RGB565) and copies only the screen bands that changed, so fbtft sends only those lines over SPI. Between updates it sleeps in `select()`.
- Touch comes from the STMPE610 (`stmpe-ts`) through evdev. A swipe of at least 80 px to the left shows the next page, to the right the previous one, and the pages wrap around. A swipe up or down scrolls a page that has more than one screen (the Spools, Lab and Mining pages), and a press that moves less than 30 px either way is a tap; taps only do something on the Spools page, on the Mining page's rigs and on the Music page's buttons and time bar. While a press is held, its start and where the finger is now are the medians of its second to fourth samples and of its last three; the Music page uses them to show a pressed button and to drag its knob. A press's start and end are the medians of its first and last quarter of samples, without the noisy first and last sample. A press of two samples or fewer counts as a tap.
- `aggregator.py` serves the JSON, from a lab server or from the Pi itself. Its Agents page comes from Multica, its Printer page from the printer's Moonraker, camera included, its Spools page from Spoolman, its Lab page from ProxMenux Monitor, its Mining page from the mining pool, its Music page from a small bridge on hades (`music_bridge.py`), which also takes the Music page's commands back to hades's player, and its Camera page from a Thingino camera. Until the aggregator is deployed, the client reads that mock file directly.

Why no pygame: on this board it needs SDL2 from apt (root) before it can even import, and SDL2 has no output for this framebuffer anyway. The standard library plus the Terminus console fonts already on Raspberry Pi OS (`/usr/share/consolefonts`) cover everything the screen needs.

## Screen

Every page fills the screen: there is no status bar and no tab bar. A rows page has 10 rows of 32 px. A page with more than 10 items shows `+N more` in its last row. Up to 7 pages are shown, in the order the aggregator sends them.

Text uses Terminus from `/usr/share/consolefonts`: `Uni2-TerminusBold16` (8x16) for the Agents page's nameplates, `Uni2-Terminus12x6` (6x12) for its monitor and bubbles, and `Uni2-TerminusBold24x12` for the rows. The Printer page uses all three; the Mining page also uses `Uni2-TerminusBold32x16` for its price and hashrate.

### Agents page

A page with `agents` (see the contract) is drawn as a fullscreen animated scene: a black-and-white halftone pet at its desk in front of a computer, with a nameplate per agent on the desk. `agents_scene.py` draws it, `agents_acts.py` holds everything the pet does, and the art is in `assets/agents`. Nothing in them names an agent or a Multica instance: the agents, their names and their work all come from the feed.

- **Mood:** `working` while any agent works, otherwise `blocked` while any agent is blocked, otherwise `idle`. `working` and `idle` are Multica statuses; any other status (for example `offline` or `error`) counts as blocked.
- **Nameplates:** one per agent in the feed, in its order: lit while it works, dotted while it is idle, framed and blinking while it is blocked. They are drawn in the big font if they fit in one row, else in the small one, else in two rows of it (16 at most); how many fit depends on the names.
- **The monitor shows real work,** never invented text: who is at work on which issue and for how long, today's totals, a bar chart of runs finished per agent, the longest run, who has runs waiting, the last issue finished, and a log of what the agents started (`>`), finished (`+`), failed (`x`), got stuck on (`!`) and were freed from (`~`), with times.
- **Acts:** the pet is never on a loop. A director picks its next act at random for the mood, never one of the last three, with a natural pause in between. While working it takes notes on real tasks, reads them with its glasses on, commits them, checks on the team, sends paper planes to colleagues' nameplates, floats its coffee over with its halo, juggles while it thinks, waters the desk plant (a leaf for each run finished today), dances, hops when work got done and shakes its head at failed runs. While blocked it raises the alarm, paces, shivers, slumps, fidgets, pings and retries the agent it waits on and shows how long it has been stuck. While idle it dozes in a nightcap, breathes slowly, reads at night until the book drops, works out, bounces a ball, dreams of the last finished issue, mumbles agents' names and now and then checks the time.
- **Reactions:** a change in the feed interrupts the act. When work starts the pet wakes up, powers on its monitor, lights the agent's nameplate and says what it is on; when an agent finishes, a trophy rises from its nameplate and the pet hops; when its run ended in failure (its failed count went up), the pet slumps instead, a cross shows on the monitor and the log marks it `x`; when one is blocked it is startled and raises the alarm, and hops with relief when it is free again; when everyone is idle it yawns and switches the monitor off; when the feed is lost it shows static. A burst of changes plays its first three reactions, and no more than four wait in line, so the pet never reports old news; the nameplates show the rest. A reaction first clears whatever the act it cut off had left on screen.
- **Always running:** blinks (sometimes double), glances, the halo's glow sweeping round the ring now and then (and spinning on cue), lit keys while typing, puffs of steam from the mug, the monitor's breathing power light while idle, blinking plates of blocked agents, the plant.
- **Adding an animation** is adding one generator function to `agents_acts.py` with `@act(mood, weight)` or `@reaction(kind)`; the module's docstring explains the helpers.
- **Gold:** the halo, the nameplates of agents at work, and the trophy and stars of a finished run are drawn in gold; everything else in ink and paper.
- **Drawing:** layers of 1-bit sprites over the mood's plate, composed line by line, with a second set of bits for the pixels drawn in gold. The pet itself is a layer, so it can hop and lean; it moves in steps of 4 px, on the dither's grid, so it leaves no seam. Only lines that changed are repainted, only the bytes from their first to their last changed pixel are converted to RGB565, and each draw flushes one band. Changes due within 100 ms (`TICK_MS`) share a draw, so the scene draws at most 10 times a second, the most the panel shows.
- **No data yet, or a stale aggregator** (every agent `unknown`) is one "lost the feed" reaction, not one per agent.
- If the art cannot be loaded, the client logs why and shows the Agents page as rows: name, then the issue or the status.

### Printer page

A page with `printer` (see the contract) shows a 3D printer that runs Klipper and Moonraker (here the Elegoo Centauri Carbon with OpenCentauri), its camera and its filament lanes (a CANVAS, through AFC). `printer_page.py` draws it in the Agents scene's ink and paper, with gold for what matters most: the state, the progress, the heaters that are on and the loaded lane.

- **Camera** (top left, 320x180): the printer's camera in colour, as it is. While the page is shown, the client fetches a frame every `DASH_CAMERA` seconds (0.5 by default, see "Measured on the B+") from next to the feed, and repaints only the lines that changed. Without a frame from the last 3 s, the area says why instead of keeping an old picture: `no picture`, `no camera` or `printer offline`.
- **Print** (right): the state in a badge (`PRINTING`, `PAUSED`, `DONE`, `CANCELLED`, `READY`, `STARTING`, `ERROR`, `OFFLINE`), the file name in two lines, the progress in per cent and as a bar, the time printed, the time left and the layer. In error, Klipper's message.
- **Temperatures** (middle band): nozzle, bed and chamber, with the target while a heater is on (then in gold).
- **Lanes** (bottom): per lane a spool in the filament's colour (dark colours get a halftone dot so a black spool still shows on black), the material, the grams left, the filament's name and its status. The loaded lane is framed in gold and marked `LOADED`.
- **Offline:** when the printer does not answer two polls in a row, the page says `OFFLINE` and shows no value at all, so nothing old looks live.
- **Drawing:** each part (camera, print, temperatures, lanes) is repainted only when what it shows changes, and a draw flushes one band.

### Lab page

A page with `proxmox` (see the contract) shows the Proxmox host as ProxMenux Monitor sees it, in its own design: six screens you scroll through with a swipe up or down (the header shows where you are, `↑2/6↓`), in the same ink and paper with gold for what needs a look. `lab_page.py` draws them with the design's own layout code, ported to the Pi's standard library (`Canvas`: rectangles, the 4x4 halftone, 1-bit sprites from `assets/lab`, Terminus text); with the design's sample data it gives its mockups pixel for pixel.

- **PROXMOX** (overview): ring gauges for CPU, memory and CPU temperature, the health emblem with the summary, a square per guest (running or not), the host's traffic, uptime, updates, alerts and disks, and the Proxmox storages as bars.
- **NETWORK**, one per bridge with guests: the uplink NIC, the host and the bridge, then every guest as a node on a 9 × 4 grid (more than 36: the busiest 35 and a `+N` node). Pulses run along each busy guest's line (2 kB/s and up, the 12 busiest flows and the uplink's): downloads in ink towards the guest, uploads in gold back, faster and longer the more traffic, as on ProxMenux's own network view. Under the tree, the four busiest guests with their rates.
- **GUESTS**: every VM and container (32 a screen) with a CPU and a memory bar; a VM's id in inverse.
- **STORAGE**: a tile per disk (health, temperature, model, SMART, wear or hours; gold when it needs a look), the ZFS pools and the Proxmox storages as bars.
- **SENSORS**: the single sensors against their limits, a bar per core for each CPU package, and the fans.
- **ALERTS**: the ten health checks as tiles, the active alerts, failed tasks and the notifications ProxMenux sent.

A section the aggregator has no recent data for shows a `no data` marker; until the aggregator has a ProxMenux API token, or when it is refused or ProxMenux does not answer, the page is one screen saying so. A screen is repainted when its data changes, and only the lines that changed are sent. The pulses move 5 times a second inside rows 26-210, and only the lines they change are repainted.

### Mining page

A page with `mining` (see the contract) shows a wallet's rigs on its luckypool.io pool, in its own design: a trading ticker in the dashboard's ink, gold and halftone. You scroll through its screens with a swipe up or down. `mining_page.py` draws them with the design's own layout code on the Lab page's `Canvas`, with the coin sprite from `assets/mining`; with the design's sample data it gives its mockups pixel for pixel.

- **Every screen** has a tape under its header: the PRL price and its 72 h change, the last block that paid the wallet, the pool's hashrate and round effort, the network's hashrate and difficulty, and the block reward. It moves one character 5 times a second.
- **MINING** (overview): the coin, gold while rigs mine and grey with NOT MINING when none does; the PRL price with its 72 h change and range and 72 h of 3 h candles; the book: PRL earned in 24 h with its USD value, the pending, locked and paid balance in PRL and USD, the way to the payout and when it comes at the 24 h rate. Along the bottom: the hashrate, its 24 h average, rigs online out of all and the time since the last share.
- **HASHRATE**: the hashrate now against its 24 h average, the 1 h, 6 h and 24 h averages, and 72 h of 2 h candles with the rig count as bars under them. A slot the pool recorded nothing in has a gold foot. Then the highest, lowest and mean hashrate and the share of the time mining.
- **WORKERS**, 12 rigs a screen: one row per rig, with its hashrate, the move against its own average, its last share and its hardware. A rig is late after 20 minutes without a share and offline after 30, as the pool counts it; late and offline rigs come first, in gold. A tap on a rig's row opens its details (averages, connection times, miner, region, every GPU) over the right half; a tap or a swipe closes them.
- **EARNINGS**: PRL, USD and blocks earned over 1 h to 72 h, the balance and the payout, the latest payouts, and the blocks that paid the wallet as bars and a list.
- **POOL**: the PRL price with 72 h of 2 h candles, then the pool's and the network's figures.

When the pool does not answer, or no longer knows the wallet, the page is one screen saying so, and the tape stands still. It also stands still while a rig's details are open. A move repaints only the tape's 16 lines; the rest is drawn again when the data changes and every 10 s to move its ages on (worked out on the Pi's clock), and only the lines that changed are sent.

### Music page

A page with `music` (see the contract) shows what plays on hades, in its own design: the track's picture as a colour halftone (each channel dithered on its own to three levels with the house pattern, so at most 27 colours), the title, artist and album, the player's name, a time bar and three buttons: previous, play or pause, and next. `music_page.py` draws it with the design's own layout code on the Lab page's `Canvas`, with the sprites from `assets/music`; with the design's sample data it gives its mockups pixel for pixel.

- **Buttons:** a tap on a button (its box and 8 px around it) sends its command. The button shows pressed from the touch until hades has taken the command, and at least 150 ms. A button the player cannot use (no previous track, or nothing loaded) is dotted and does nothing.
- **Time bar:** when the player can seek, a tap on the bar (rows 228–260) seeks there, and a drag moves the knob with the finger and seeks once, on release. Where the bar's area meets the buttons' margin (rows 256–260), the bar wins.
- A press that starts on a button that works, or on the bar when it seeks, is never a page swipe; anywhere else a sideways swipe changes the page as usual.
- **States:** PLAYING in gold, PAUSED, NOTHING PLAYING (no player on hades has a track) and OFFLINE (hades does not answer). Without a picture the page shows a record. A character the fonts lack is drawn as `?`.

While a track plays the page moves the time on by itself, and repaints only the time bar's 16 lines when the time or the bar's fill changes. While the page is shown it reads what plays from the aggregator every `DASH_MUSIC` seconds (2), so a change made on hades shows within about 2 to 4 s. A command waits for hades's answer (under a second, at most 5 s), and nothing on the screen moves meanwhile.

### Camera page

A page with `camera` (see the contract) shows a camera running Thingino live (here the studio's), in its own design: the picture across the whole width, 480x270, with a line above it and one below. `camera_page.py` draws it with the design's own layout code on the Lab page's `Canvas`, with the camera sprite from `assets/camera`; with the design's sample data it gives its mockups pixel for pixel. Nothing is drawn over the picture, taps do nothing, and a sideways swipe anywhere changes the page.

- **Header:** a gold `CAMERA` badge, the camera's name and its state: `LIVE` in gold, or `STARTING`, `NO PICTURE`, `OFFLINE`, `DENIED` or `NO LOGIN`.
- **Picture:** the camera's 640x360 stream scaled to 480x270, in colour, as it comes; nothing is cut. While the page is shown, the client fetches a frame every `DASH_CAMERA_PAGE` seconds (0.67 by default: 1.5 a second, see "Measured on the B+") from next to the feed, and repaints only the lines that changed. A frame the aggregator serves twice is not a new one.
- **Footer:** a gold square that flips with every new frame, the frames shown per second over the last 5 s, and the Pi's clock when the last frame came. These 16 lines are all that changes besides the picture.
- **States:** until the first frame the page says it waits for the camera (no frame from an earlier visit is ever shown). After 3 s without a frame it takes the picture away and says the frames stopped, with the time of the last one. When the aggregator says the camera does not answer, refuses the key or has no key, the page says so at once, with the command that stores a key where it helps; a frame that comes after that news brings the picture back.

The camera's own text and logo are best switched off in its settings: the page names the camera and gives the time itself, and the camera's small text blurs at 3/4 size. The page works the same with them on.

### Spools page

A page with `spoolman` (see the contract) shows the spools Spoolman holds, as cards of 4 columns by 6 rows under a gold `SPOOLS` badge, the number of spools and the kilograms left. Each card has the spool in its filament's colour (dark colours and unknown ones dotted, an empty spool plain), the grams left, the material and vendor, the filament's name and a gold bar of what is left. Spools of one filament sit together, the emptiest first. With more than 24 spools, they come 24 a screen: swipe up for the next screen, down for the previous one, and the header shows which screen is shown and which way there are more (`▲2/3▼`). When Spoolman does not answer, the page says so and shows no spools. The page is repainted only when the spools change.

Tap a spool's card to see its details over the right half of the cards, in a gold frame: the vendor, the filament's name, the material and colour, the grams left out of the grams when full with a gold bar, the length left, the grams used, the nozzle and bed temperatures, the diameter, the density, where the spool is, when it was last used and its Spoolman id. Tap the details, or beside the cards, to close them; tap a card on the left to switch to its spool. They also close after 30 s, when you scroll, or when you swipe away. They follow their spool by its Spoolman id, so a refresh that reorders the spools (say, while that spool prints) keeps them open on the same spool.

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
| `pages[].title` | yes | page name (not drawn); the first 7 pages are shown |
| `pages[].items[].name` | no | left text |
| `pages[].items[].value` | no | right text, up to 16 characters, in the state colour |
| `pages[].items[].state` | no | `ok` green, `busy` blue, `warn` amber, `err` red, anything else grey |
| `pages[].items[].progress` | no | 0–1; draws a bar under the row |
| `pages[].agents[]` | instead of `items` | makes the page the Agents scene (32 agents at most) |
| `pages[].agents[].name` | no | the nameplate's text; the plates follow the feed's agents and order (16 at most) |
| `pages[].agents[].status` | no | Multica status: `working`, `idle`, anything else counts as blocked |
| `pages[].agents[].issue`, `.title` | no | the running issue's identifier and title (200 characters at most) |
| `pages[].agents[].since` | no | Unix time the running issue started |
| `pages[].agents[].done`, `.failed`, `.queued` | no | runs finished and failed since midnight, runs waiting |
| `pages[].agents[].last`, `.last_title`, `.last_at` | no | the last issue the agent finished, and when (Unix time) |
| `pages[].printer` | instead of `items` | makes the page the Printer page |
| `pages[].printer.state` | no | `printing`, `paused`, `complete`, `cancelled`, `standby`, `starting`, `error`, or `offline` (then nothing else is drawn) |
| `pages[].printer.file`, `.message` | no | the job's file name and Klipper's message (200 characters at most) |
| `pages[].printer.progress` | no | 0–1 |
| `pages[].printer.elapsed`, `.left` | no | seconds printed and seconds left |
| `pages[].printer.layer`, `.layers` | no | the current layer and how many there are |
| `pages[].printer.temps[]` | no | `name`, `now` and `target` in °C (3 at most); no `target` for a sensor |
| `pages[].printer.lanes[]` | no | `material`, `color` (`#rrggbb`), `grams` left, filament `name`, `status`, `loaded` (4 at most) |
| `pages[].proxmox` | instead of `items` | makes the page the Lab page |
| `pages[].proxmox.state` | no | `ok`; `no token`, `denied` or `offline` (then nothing else) |
| `pages[].proxmox.host`, `.version`, `.cpu`, `.mem`, `.mem_used`, `.mem_total`, `.load[]`, `.temp`, `.uptime`, `.updates`, `.health`, `.summary` | no | the host: name, Proxmox version, CPU and memory %, GiB, load averages, °C, seconds up, pending updates, `OK`/`WARNING`/`CRITICAL` and its summary |
| `pages[].proxmox.net[]` | no | bridges: `name`, `uplink`, `speed` (Mb/s), `up`, `rx`/`tx` (B/s) and `guests[]` (`id`, `name`, `type` `vm`/`ct`, `rx`, `tx`) |
| `pages[].proxmox.guests[]` | no | `id`, `name`, `type`, `status`, `cpu` (%), `mem`/`maxmem` (B), `rx`/`tx` |
| `pages[].proxmox.disks[]`, `.pools[]`, `.storages[]` | no | disks: `name`, `model`, `health`, `smart`, `temp`, `wear` (%), `hours`; pools: `name`, `health`, `cap`, `frag` (%); storages: `name`, `type`, `status`, `pct`, `total` (GiB) |
| `pages[].proxmox.temps[]`, `.fans[]`, `.ups` | no | `name`, `now`, `high`, `crit` (°C); `name`, `rpm`; `name`, `status`, `charge` (%), `runtime` (s), `load` (%) |
| `pages[].proxmox.checks[]`, `.alerts[]`, `.tasks[]`, `.notes[]` | no | `name`, `status`, `reason`; `severity`, `reason`, `since`; `type`, `vmid`, `status`, `end`; `severity`, `title`, `sent` |
| `pages[].spoolman` | instead of `items` | makes the page the Spools page |
| `pages[].spoolman.state` | no | `ok`, or `offline` (then no spools are shown) |
| `pages[].spoolman.spools[]` | no | `material`, `vendor`, `name`, `color` (`#rrggbb`), `grams` left and `initial` grams when full (100 at most, 24 a screen) |
| `pages[].spoolman.spools[].id`, `.used`, `.length`, `.nozzle`, `.bed`, `.diameter`, `.density`, `.location`, `.last_used` | no | for a spool's details: Spoolman's id, grams used, metres left, nozzle and bed °C, mm, g/cm³, where it is, Unix time it was last used |
| `pages[].mining` | instead of `items` | makes the page the Mining page |
| `pages[].mining.state` | no | `ok`; `unknown wallet` (the pool has no shares from it lately) or `offline` (then nothing else) |
| `pages[].mining.coin`, `.price`, `.hashrate`, `.avg`, `.shares`, `.last_share` | no | the coin's symbol and USD price; the wallet's H/s now and `avg` over `1h`/`6h`/`24h`, accepted shares, Unix time of its last share |
| `pages[].mining.balance` | no | in coins: `pending` (unlocked, paid out at `threshold`), `locked` (blocks not yet confirmed), `paid` in all |
| `pages[].mining.earned[]`, `.rewards[]`, `.payments[]` | no | `period` (`1h` to `72h`), `blocks` and `amount` earned; per block: `height`, `time`, `amount`; payouts: `time`, `amount` (30 and 20 at most) |
| `pages[].mining.history[]`, `.prices[]` | no | `[time, H/s, workers]` of the wallet about every 22 minutes; `[time, USD]` of the coin |
| `pages[].mining.workers[]` | no | `name`, `hashrate`, `avg`, `last_share`, `since` (first connect), `login`, miner `agent`, `region`, `devices[]` (64 at most); a worker the pool stopped listing stays, at 0 H/s, until a day after its last share |
| `pages[].mining.pool`, `.network` | no | pool: `name`, `hashrate`, `miners`, `workers`, `blocks` found, `last_block` (Unix time), `fee` (%), `effort` of the current round (1 = a block's work); network: `height`, `difficulty`, `hashrate`, `reward` (coins), `block_time` (s) |
| `pages[].music` | instead of `items` | makes the page the Music page |
| `pages[].music.state` | no | `playing`, `paused`, `stopped` (no player has a track) or `offline` (hades does not answer); anything else counts as offline |
| `pages[].music.host`, `.player` | no | the computer's name (`hades`) and the player's (`Spotify`, `Firefox`, ...) |
| `pages[].music.title`, `.artist`, `.album` | no | 200 characters at most; several artists already joined with `, ` |
| `pages[].music.length`, `.position` | no | seconds; `position` as of when the document was served, which the Pi moves on while the track plays |
| `pages[].music.cover` | no | a file name next to the feed (`cover.rgb565?<n>`, `n` new with each picture) that serves the track's picture: 200x200 pixels of RGB565, low byte first, already dithered (80,000 bytes); none for the record |
| `pages[].music.can_previous`, `.can_next`, `.can_seek` | no | what the player allows |
| `pages[].printer.camera` | no | a file name next to the feed (`camera.rgb565`) that serves the camera's frames: 320x180 pixels of RGB565, low byte first, as the screen takes them (115,200 bytes) |
| `pages[].camera` | instead of `items` | makes the page the Camera page |
| `pages[].camera.name` | no | what to call the camera (40 characters at most; 16 are shown) |
| `pages[].camera.state` | no | `live`; `offline` (the camera does not answer), `denied` (it refuses the key) or `no login` (no key stored; the Pi then asks for no frames); anything else counts as offline |
| `pages[].camera.frame` | no | a file name next to the feed (`frame.rgb565`) that serves the camera's frames: 480x270 pixels of RGB565, low byte first (259,200 bytes), or 503 without a fresh one |

```json
{"title": "Agents", "agents": [{"name": "Iris", "status": "working", "issue": "OLYMPUS-1", "title": "Enclosure"}, {"name": "Talos", "status": "idle"}]}
```

```json
{"title": "Printer", "printer": {"state": "printing", "file": "benchy", "progress": 0.42, "elapsed": 2520, "left": 3480,
  "layer": 43, "layers": 102, "temps": [{"name": "nozzle", "now": 210, "target": 210}, {"name": "chamber", "now": 31}],
  "lanes": [{"material": "PLA", "color": "#000000", "grams": 644, "name": "Matte Black", "status": "Ready", "loaded": true}],
  "camera": "camera.rgb565"}}
```

The aggregator decides everything shown: which services, how values are formatted, and when something counts as `warn`. So the Pi never needs a change when a page changes. Tokens stay on the aggregator.

```json
{"title": "Music", "music": {"state": "playing", "host": "hades", "player": "Spotify", "title": "Lanterns Over the Harbour",
  "artist": "The Example Quartet", "album": "Placeholder Sessions, Vol. 2", "length": 245.0, "position": 102.0,
  "cover": "cover.rgb565?1", "can_previous": true, "can_next": true, "can_seek": true}}
```

```json
{"title": "Camera", "camera": {"name": "studio", "state": "live", "frame": "frame.rgb565"}}
```

Next to the feed, an aggregator with a Music page also serves `GET music.json`, that page's object alone (and it reads hades again at once), and takes the Pi's commands: `POST music/previous`, `music/play-pause`, `music/next` and `music/seek?to=<seconds>`, each answered with `music.json` as it is after the command.

## Install on the Pi

1. **One-time root setup**: copy `deploy/pi-setup.sh` to the Pi and run `sudo sh pi-setup.sh`, then `sudo reboot`. See "Pi changes" below.
2. **Deploy or update** (no root), from a checkout: `deploy/install.sh admin@<pi-address>`. This copies the app to `~/pi-dashboard`, installs the user unit `pi-dashboard.service`, and (re)starts it. `~/pi-dashboard/dashboard.env` is created on the first deploy only, so your settings survive updates.
3. **Logs**: `journalctl --user-unit pi-dashboard` on the Pi. It logs aggregator state changes and every press with the raw and screen coordinates of its start and end.

Settings in `~/pi-dashboard/dashboard.env`. Apply changes with `systemctl --user restart pi-dashboard`.

| Variable | Default | |
|---|---|---|
| `DASH_URL` | `http://127.0.0.1:8080/dashboard.json` | `http://` or `file://` |
| `DASH_POLL` | `10` | seconds between polls |
| `DASH_CAMERA` | `0.5` | seconds between camera frames while the Printer page is shown |
| `DASH_MUSIC` | `2` | seconds between reads of what plays while the Music page is shown |
| `DASH_CAMERA_PAGE` | `0.67` | seconds between camera frames while the Camera page is shown |
| `DASH_ROTATE` | `0` | `180` for a panel mounted upside down: the picture and the touches are turned half a turn in software, with no change to the Pi's boot config. It costs the B+ about 9 ms per 185 lines drawn, about 5% more CPU while the Lab network or the camera moves. The calibration stays the one for the panel's own orientation. |
| `DASH_TOUCH_CAL` | `108,3850,3968,217,1` | raw `x0,x1,y0,y1,swap`: with `swap=1`, raw Y maps to screen x (`x0` → left edge, `x1` → right edge) and raw X maps to screen y (`y0` → top, `y1` → bottom). The default is Adafruit's matrix for `rotate=90`. |

To re-calibrate, tap the four corners of the screen and read the `raw=` values from the log (for a tap, start and end are about the same point).

## Aggregator

`aggregator.py` runs on a lab server or on the Pi. It uses the Python standard library (3.11 or newer), the `multica` CLI when the host has it, and Pillow for the printer's camera, the Music page's cover and the Camera page. Every 30 s it reads Multica and serves `GET /dashboard.json` on port 8080. Pages without a live source (Lab without `AGG_PROXMENUX_URL`, Printer without `AGG_PRINTER_URL`) come from `mock/dashboard.json`.

From Multica it serves, for each agent, its name and status; for a working agent the issue it runs and since when; how many runs it finished and failed since midnight and how many wait; and the last issue it finished and when. Nothing else: the aggregator builds these fields itself from run times and issue identifiers and titles, so instructions, MCP config, run results, errors, comments and every other field stay on the server. So does the token. Issue identifiers and titles are cached for 10 minutes. The aggregator only runs `multica agent list`, `multica agent tasks` and `multica issue get`. A brief outage keeps the last good agents. From the 3rd failed poll in a row (about 90 s), every agent is served as `unknown` with the task "no update from Multica", which the Pi draws as blocked, so old work never looks live. Each change between working and failing is logged once.

Install or update it from a checkout with one command, as the user that will run it, without root. The host needs Python 3.11 or newer; with the `multica` CLI it reads Multica through it, without it through Multica's HTTP API. Until a Multica personal access token (`mul_...`) is stored on the host, it prints the command that stores it: `ssh -t user@server sh ~/pi-dashboard/multica-token.sh` asks for the token at a hidden prompt on the host itself, so it never reaches your shell history or process list, and keeps it in `~/.config/pi-dashboard/multica.env` (mode 600) and nowhere else. Run the installer again once the token is there: it restarts the aggregator, waits until it serves the agents, and with the last argument then points the Pi at it:

```sh
deploy/install-aggregator.sh user@server https://<multica-server> <workspace-id> admin@<pi-address>
```

Without the URL and workspace it only updates the code and keeps the settings in `~/pi-dashboard/aggregator.env`. A Multica token can do whatever its account can; for a hard read-only boundary, create it from a separate Multica account with the least rights that still lists the agents.

### On the Pi itself

The aggregator can run on the Pi, next to the dashboard, so the machine that runs Multica needs no change. The Pi has no `multica` CLI, so there the aggregator reads Multica's HTTP API directly with the standard library (`AGG_SOURCE=http`): the same three reads the CLI makes, with the token as a Bearer header. It listens on 127.0.0.1 only, polls once a minute and reads 50 runs at a time. Measured on the B+ with payloads the size of the lab's (2.1 MB for ten agents), a poll costs 0.44 s of CPU, under 1 % at one a minute.

```sh
deploy/install-aggregator.sh admin@<pi-address> http://<multica-server> <workspace-id> admin@<pi-address>
ssh -t admin@<pi-address> sh ~/pi-dashboard/multica-token.sh --pi
```

The second command asks for the token at a hidden prompt, stores it in `~/.config/pi-dashboard/multica.env` (mode 600), starts the aggregator, waits until it serves the agents and only then points the dashboard at it. The token then lives on the Pi: run the one-time root setup (`deploy/pi-setup.sh`), which ends the automatic console login, and prefer a token of an account with the least rights and an `https://` server URL, since over `http://` the token crosses the network in clear.

### Printer

With `AGG_PRINTER_URL` set to the printer's Moonraker in `~/pi-dashboard/aggregator.env` (`AGG_PRINTER_URL=http://10.4.7.1` for the Centauri Carbon; then `systemctl --user restart pi-dashboard-aggregator`), the aggregator serves a live Printer page in place of the static one. Every `AGG_PRINTER_POLL` seconds (5) it queries, with GETs only, so nothing is ever sent to the printer: Klipper's state (`webhooks`), the job (`print_stats`, `display_status`), the nozzle, bed and chamber temperatures, and AFC's lanes (`AFC` and each `AFC_lane`: material, colour, weight, filament name and status, and `current_load`, the loaded lane). It asks Moonraker for those fields only, and builds the page's fields by hand. The time left is Fluidd's file estimate, the time printed over the share done. A single failed poll keeps the page (one read in ten or so can time out); from the second in a row, the page is `{"state": "offline"}` and nothing else.

The Printer page comes from the aggregator, which needs its Multica token before it starts (see "On the Pi itself"). Until then the Pi reads the mock feed, whose Printer page is a made-up print.

The camera is the first enabled webcam Moonraker lists (`/server/webcams/list`), looked up again after the printer was offline. `GET /camera.rgb565` answers at once with the latest frame, or 503 when there is none from the last 2 s, and asks for the next one: snapshots are taken only while the Pi asks for them, so the camera costs nothing while the Printer page is not shown. A frame is the snapshot decoded by libjpeg at half size, scaled to 320x180 and packed as RGB565 by Pillow, so the Pi copies its lines to the screen as they are.

The camera needs Pillow. The installer puts it in a venv of the aggregator's own, `~/pi-dashboard/venv`, without root, and the aggregator runs on that venv's Python. Without Pillow, the page has no camera. The dashboard itself stays standard library only.

Installed on the Pi, by `deploy/install-aggregator.sh`:

| What | Version | Where | Reinstall |
|---|---|---|---|
| Pillow | 13.0.0, piwheels' wheel `pillow-13.0.0-cp313-cp313-linux_armv6l.whl`; it uses the system's libraries, all already on Raspberry Pi OS (libjpeg62-turbo 2.1.5 for the JPEG) | `~/pi-dashboard/venv`, a venv of the system's Python 3.13, made with `python3 -m venv` | `ssh admin@<pi-address> rm -rf ~/pi-dashboard/venv`, then `deploy/install-aggregator.sh admin@<pi-address>` (about a minute for Pillow) |

### Spools

With `AGG_SPOOLMAN_URL` set to Spoolman (`AGG_SPOOLMAN_URL=https://spoolman.local.theolympus.cloud`), the aggregator adds a Spools page after the others. Every `AGG_SPOOLMAN_POLL` seconds (60) it reads Spoolman's spools (`GET /api/v1/spool`, archived ones excluded) and serves, per spool, only the material, vendor, filament name, colour (the first of a spool of several), grams left and grams when full, and for its details its id, grams used, metres left, nozzle and bed temperatures, diameter, density, location and when it was last used. When Spoolman does not answer, the page is `{"state": "offline"}` and nothing else.

### Mining

With `AGG_POOL_URL` and `AGG_POOL_WALLET` set (`AGG_POOL_URL=https://pearl.luckypool.io` and the wallet your rigs mine to), the aggregator adds a Mining page after the others. Every `AGG_POOL_POLL` seconds (60) it reads the pool's public statistics, without login: `GET /api/stats` and `GET /api/stats_address?address=<wallet>`. Of those it serves only the fields in the contract; the wallet and the transaction and block hashes stay on the aggregator. A failed poll keeps the page; the third in a row makes it `{"state": "offline"}`. The pool lists a worker only while it mines, so the aggregator keeps every worker it has seen and serves one the pool dropped at 0 H/s until a day after its last share; a restart of the aggregator forgets them.

### Music (hades)

With `AGG_MUSIC_URL` set to the music bridge on hades (`AGG_MUSIC_URL=http://hades.local:8765`) and its token stored, the aggregator adds a Music page after the others. To store the token, run `sh ~/pi-dashboard/music-token.sh` on the aggregator's machine and paste the token the bridge made on hades (`cat ~/.config/music-bridge/token` there): it is asked for at a hidden prompt and kept in `~/.config/pi-dashboard/music.env` (mode 600) only. Without it hades refuses every read, and the page says hades is offline.

It reads the bridge's `GET /now` every `AGG_MUSIC_POLL` seconds (10), and at once each time the Pi asks for `music.json`, so it reads every 2 s while the page is shown. Of the answer it serves only the fields in the contract, each built by hand (emoji the fonts lack dropped, spaces collapsed, texts cut at 200 characters, and a length of 11 days or more, a live stream's, served as none, so the page shows no times). One failed read keeps the page; the second in a row serves hades as offline. The page names the computer after the URL's host (`hades.local` shows as `hades`).

When the track's picture changes, the aggregator fetches it once (`GET /cover`, 8 MB at most), scales it to fill 200x200, cuts it at the centre, dithers each channel to three levels with the house pattern in the screen's phase and packs it as RGB565. That needs Pillow, like the camera; without it the page shows the record. A WebP picture is never decoded on the Pi: Raspbian's WebP library needs a newer CPU than the B+'s, and the process dies (SIGILL) instead of failing. So the bridge sends WebP pictures as JPEG, and a WebP that still arrives shows the record. On the B+ it takes about 160 ms for a 640x640 JPEG, once per track. A picture that fails to load shows the record and is tried again at the next read.

The Pi's commands go on to the bridge as they come (`POST /previous`, `/play-pause`, `/next`, `/seek?to=<s>`, with the token), and the bridge's answer, once the player shows the change (half a second at most), is the page the Pi gets back. These are the only requests the aggregator sends that change anything anywhere. The aggregator does not ask the Pi for a login: on the Pi it listens on 127.0.0.1 only, but an aggregator on a lab server that listens on the network lets anyone who reaches its port press the Music page's buttons.

### Camera (Thingino)

With `AGG_CAMERA_URL` set to a Thingino camera (`AGG_CAMERA_URL=http://10.5.0.10`, and `AGG_CAMERA_NAME=studio` for the name the page shows) and its API key stored, the aggregator adds a Camera page after the others. Create the key on the camera's web page (Web Interface settings, API Access, Generate New Key), then on the aggregator's machine run `sh ~/pi-dashboard/camera-token.sh`: it asks for the key at a hidden prompt, keeps it in `~/.config/pi-dashboard/camera.env` (mode 600) and nowhere else, and restarts the aggregator. Please don't paste the key in a chat or an issue. Without a key the page says `NO LOGIN`, and the camera is never asked.

The aggregator only ever sends `GET /x/ch1.jpg?token=<key>` to the camera: a JPEG of Thingino's 640x360 stream. Thingino also takes the key as an `X-API-Key` header, but builds such as the studio's do not pass the header on and refuse it (401), so the key goes in the URL; the aggregator's log names only the path, never the key. As for the printer's camera, `GET /frame.rgb565` answers at once with the latest frame, or 503 when there is none from the last 2 s, and asks for the next one, so snapshots are taken only while the Pi asks for them and the camera costs nothing while the page is not shown. A frame is the snapshot decoded by libjpeg, scaled to 480x270 (nearest neighbour: bilinear costs the B+ 46 ms more a frame) and packed as RGB565 by Pillow. Each snapshot sets the page's state: refused (401 or 403) is `denied`, any other failure to get one (no answer, a timeout, another HTTP error) is `offline`, and one that came is `live`, also when it does not decode (the Pi then says the frames stopped). While the page is shown the Pi keeps asking, so the picture comes back on its own once the camera does.

A Thingino API key is a full credential for the camera, not a read-only one: treat it like its password. It lives only on the aggregator's machine, and it and the pictures cross the LAN in clear over HTTP. The aggregator does not ask the Pi for a login for `GET /frame.rgb565`: on the Pi it listens on 127.0.0.1 only, but an aggregator on a lab server that listens on the network shows the camera to anyone who reaches its port.

### Lab (ProxMenux)

With `AGG_PROXMENUX_URL` set to ProxMenux Monitor (`AGG_PROXMENUX_URL=https://monitor.local.theolympus.cloud`), the aggregator serves a live Lab page in place of the mock one. It needs a ProxMenux API token: create one in ProxMenux Monitor (Security, API Tokens; `read_only` is enough), then on the aggregator's machine run `sh ~/pi-dashboard/proxmenux-token.sh`. It asks for the token at a hidden prompt, keeps it in `~/.config/pi-dashboard/proxmenux.env` (mode 600) and nowhere else, and restarts the aggregator. Please don't paste the token in a chat or an issue. With 2FA on your ProxMenux account, ProxMenux 1.2.9's page asks for a code when you create the token but shows no field for it (it checks for 2FA without your session). Then let the script create the token: `sh ~/pi-dashboard/proxmenux-token.sh --create` asks for your ProxMenux user, password (hidden) and two 2FA codes (ProxMenux takes each code once), creates a read-only token named `pi-dashboard` and stores it, without showing it. The password is sent to ProxMenux only, and not kept.

Every `AGG_PROXMENUX_POLL` seconds (10) it reads, with GETs only and over one kept-alive connection (so a poll costs the Pi one TLS handshake at most): `/api/system`, `/api/network`, `/api/vms` and `/api/health/full?cached=1` every poll; `/api/hardware/live` (its UPS read is uncached) every 30 s; `/api/proxmox-storage`, `/api/events` and `/api/notifications/history` every minute; `/api/storage`, which runs `smartctl`, every 5 minutes. It never calls the endpoints that run ProxMenux's full health audit (`/api/health/full` without `cached=1`, `/api/health/details`, `/api/health/status`) or wake disks (`/api/storage/smart/...`). A read the page needs (system, network, guests) takes the page offline when it fails, and a refused token shows as such. Any other read that fails, refused included, is tried again only after its own period and keeps its last answer for a while (`cached=1` answers 503 for a few minutes after ProxMenux restarts): 90 s for the sensors, 15 minutes for health and for storage, 3 minutes for the rest. After that its sections are left out, and the page says `no data` rather than showing old values as live. The traffic rates come from the byte counters between polls, since ProxMenux's own rates keep the last non-zero value for up to an hour. Of all it reads, only the fields in the contract are served: addresses, MACs, serials, users and task ids stay on the aggregator.

### Moving to another Multica instance

Nothing on the Pi or in the art names an agent or an instance: the nameplates, names, tasks and counts all come from the aggregator. To show another instance or workspace, run the installer again with its server URL and workspace ID, then store that instance's token with `sh ~/pi-dashboard/multica-token.sh` (add `--pi` when the aggregator runs on the Pi). Renamed, new or archived agents show up on their own at the next poll, in the order Multica lists them.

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

## hades changes

The Music page needs one thing on hades: the music bridge, `music_bridge.py`. It is a small HTTP server that reads the MPRIS media players on the logged-in user's session bus through `busctl` (systemd's, already there) and passes the four commands on to the player it shows: the one that plays (the one that played last, if several do), else the last one shown, else one that is paused with a track. It uses the Python standard library, plus Pillow to send a WebP picture as a JPEG at most 800 px wide or high (the Pi cannot decode WebP); without Pillow it sends WebP as it is, and the page shows the record for it. `deploy/music-bridge.nix` installs it on NixOS; import it from hades's configuration with `music_bridge.py` one folder up, as in this repository (or change the path in it), and switch.

| Change | Why | Revert |
|---|---|---|
| A user service, `music-bridge`: nixpkgs' Python 3 with Pillow, running `music_bridge.py` from the Nix store, while you are logged in | reads what plays and passes the commands on | remove the import of `deploy/music-bridge.nix` and switch |
| TCP port 8765 open in the firewall (`MUSIC_BRIDGE_LISTEN`) | the Pi reads the bridge over the LAN | the same switch closes it |
| `~/.config/music-bridge/token` (mode 600), made on the bridge's first start | every request needs it as a Bearer token; the aggregator keeps a copy | `rm -r ~/.config/music-bridge` |

With the token, a request can read what plays (the fields of `GET /now` and the track's picture) and press previous, play or pause, next and seek on the player the page shows. Nothing else: no other D-Bus call, no volume, and no file but the track's picture, served only if it starts like a JPEG, PNG, GIF or WebP. A WebP is decoded on hades by Pillow (at most 8 MB and 4096x4096) and sent as a JPEG. Without the token every request is refused (401). The token and the track cross the LAN in clear over HTTP.

## Measured on the B+

These are the dashboard process's own numbers, measured with `/proc/<pid>/schedstat` and `/proc/<pid>/status` against the mock served over HTTP from the Pi itself.

| Case | CPU | RSS |
|---|---|---|
| Idle: data unchanged, 10 s poll | 0.07 % | 11.0 MB (4.0 MB private, the rest is the shared python3 binary and libs) |
| Active: every visible row changes on every 10 s poll | 0.53 % | 11.0 MB |
| Stress: 1 s poll, every row changes every second | 4.9 % | 11.0 MB |

With the Agents page (120 s windows, read from a local file, 10 s poll). "All tasks" adds the kernel, including fbtft sending the lines over SPI.

| Case | Process CPU | All tasks | Lines sent | RSS |
|---|---|---|---|---|
| Agents page, 4 working, 1 blocked | 8.1 % | 9.9 % | 440 /s | 14.6 MB |
| Agents page, 1 blocked, the rest idle | 3.2 % | 4.0 % | 164 /s | 12.7 MB |
| Agents page, every agent idle | 1.6 % | 2.4 % | 145 /s | 11.4 MB |

The Lab page, measured on 2026-12-08 with the host's real traffic (14 pulses running): its network screen costs the dashboard 12.1 % of the CPU and the whole Pi 19.5 % (509 lines/s), with the pulses at 5 frames a second; at 10, as the design has it, it took 45 % and 58 %. A screen's data changes with every poll (10 s), and repainting it takes 180-480 ms, 2-5 % more. The other screens do not move between polls.

The Mining page in the ticker design, measured on 2026-12-08 with the real data (a separate dashboard on the overview, turned 180° as mounted, 60 s): 11.8 % of the CPU for the dashboard and 21.0 % for the whole Pi, 107 lines/s, 12.4 MB RSS. Almost all of it is the tape: a move takes about 15 ms of the B+'s CPU and sends 16 lines, 5 times a second. A whole screen takes 180-300 ms to draw (the overview 0.7 s the first time, while its glyphs and coin are cached) and is drawn again every 10 s and when the data changes. The rate is `TAPE_HZ` in `mining_page.py`.

The Music page, measured on 2026-12-08 with a stand-in for the bridge on the Pi itself serving the design's sample track (a separate dashboard and aggregator, the panel turned 180°, 60 s each, CPU from `/proc/<pid>/stat`): while a track plays, the dashboard takes 3.2 % of the CPU and the aggregator 1.1 %, and 43 lines/s are sent (the time each second and the bar about every 0.7 s, 16 lines each); paused, 0.35 % and 1.1 %, and nothing is sent. RSS: 13.5 MB and 20.5 MB. The whole Pi was 13.3 % busy while playing and 10.2 % while paused, both counting the live aggregator and the stand-in (0.5 %). A new track costs the dashboard about 150 ms (the whole page; 300 ms the first time) and the aggregator about 160 ms for a 640x640 picture; each second that moves costs the dashboard 17 ms.

The gold details cost the Agents page 1.5 points: with 4 working and 1 blocked, 9.6 % process CPU instead of 8.1 % for the same scene without gold (14.4 % instead of 13.1 % for all tasks, which by then included the aggregator running on the Pi; 120 s each, measured on 2026-12-08).

With the Printer page and its camera in colour (a separate dashboard and aggregator on the B+, 60 s windows, the printer printing; CPU from `/proc/<pid>/stat`, so every thread counts; "whole Pi" from `/proc/stat`, so it includes the kernel sending the lines over SPI and the running aggregator's polls; measured on 2026-12-08):

| Camera (`DASH_CAMERA`) | Frames shown | Dashboard CPU | Aggregator CPU | Whole Pi busy | Lines sent |
|---|---|---|---|---|---|
| every 1 s | 1 /s | 2.1 % | 11.8 % | 20.6 % | 195 /s |
| every 0.5 s (the default) | 2 /s | 3.5 % | 23.3 % | 36.2 % | 377 /s |
| every 0.33 s | 3 /s | 4.9 % | 34.5 % | 48.7 % | 543 /s |
| every 0.25 s | 3.9 /s | 6.6 % | 44.8 % | 61.5 % | 702 /s |

A frame costs the aggregator about 110 ms of CPU: the snapshot over HTTP about 19 ms and its conversion 92 ms (decoding the JPEG in colour at half size, scaling, packing into RGB565; bilinear scaling would add 20 ms for no visible difference). The dashboard only copies the lines that changed. So the B+ tops out near 4 frames a second, held back by decoding the JPEG (45 ms) and packing the colours (40 ms); the camera itself sends about 7.5 a second. The earlier halftone frames cost about a third less (26.6 % of the Pi at 2 a second), at the price of the colours. While the Printer page is not shown, the camera costs nothing. RSS: the dashboard 12.3 MB; the aggregator 18.4 MB, 23.4 MB once the camera has loaded Pillow.

The Camera page, measured on 2026-12-10 with a stand-in for the camera on the Pi itself that answers `/x/ch1.jpg` with 640x360 JPEGs of the design's stand-in room, about 29 kB each and each one different, as a live camera's are (a separate dashboard and aggregator, the panel turned 180°, CPU from `/proc/<pid>/stat`; "whole Pi" includes the live aggregator's own polls and the stand-in, about 1 %):

| Frames (`DASH_CAMERA_PAGE`) | Dashboard CPU | Aggregator CPU | Whole Pi busy | Lines sent |
|---|---|---|---|---|
| 1 a second (`1.0`) | 3.8 % | 16.2 % | 31.1 % | 291 /s |
| 1.5 a second (`0.67`, the default) | 5.7 % | 24.3 % | 40.9 % | 435 /s |
| 2 a second (`0.5`) | 7.6 % | 32.1 % | 52.8 % | 580 /s |

A frame costs the aggregator about 160 ms of CPU, 133 ms of it the conversion; the dashboard about 38 ms, most of it copying the frame's 259 kB (about 5 ms a copy on the B+) and turning it for the upside-down panel. The design asks for 2 frames a second within half the Pi; that takes 53 %, so the default is the most that fits. With the studio's camera itself (640x360 JPEGs of about 45 kB) at the default, 60 s on 2026-12-10: the dashboard 6.8 %, the aggregator 24.7 %, the whole Pi 43.5 %, 435 lines/s. RSS: the dashboard 14.0 MB, the aggregator 24.2 MB.

The panel shows at most about 10 updates of 185 lines a second (fbtft waits 40 ms before it sends, and 185 lines take about 45 ms over SPI). The scene's dearest move is the halo's glow, about 100 lines a frame, so it sweeps now and then instead of spinning all the time.

The draw times and the rows-page CPU figures above were measured with the earlier layout: a status bar with a clock, 8 rows of 30 px and a tab bar.

| Draw | Time |
|---|---|
| Start-up to first frame | ~1 s (interpreter 0.5 s, imports 0.1–0.35 s, fonts 50 ms, first draw 300 ms) |
| First full screen (cold glyph cache) | 300 ms |
| Full redraw (page switch) | ~180 ms |
| One row | ~16 ms |
| Agents scene: imports, fonts and art at start-up | 400 ms CPU |
| Agents scene, first full draw | 150 ms CPU |

## Development

```sh
python3 -m unittest        # tests, standard library only; the camera, Camera page and Music cover tests need Pillow and are skipped without it
uvx ruff check . && uvx ruff format --check .
shellcheck deploy/*.sh
python3 assets/agents/tools/preview.py --check      # needs the Pi's console fonts, see --fonts
python3 assets/agents/tools/preview.py --gif scene.gif   # the scene over a scripted day (needs Pillow)
```
