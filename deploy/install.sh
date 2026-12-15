#!/bin/sh
# Deploy or update the dashboard as a systemd user service of the Pi's user. No root needed.
# Usage: deploy/install.sh admin@<pi-address>
set -eu
host=${1:?usage: deploy/install.sh user@host}
cd "$(dirname "$0")/.."
tar -cf - dashboard.py agents_scene.py agents_acts.py printer_page.py lab_page.py mining_page.py music_page.py camera_page.py \
  mock assets/agents/manifest.json assets/agents/scene assets/lab assets/mining assets/music assets/camera \
  deploy/pi-dashboard.service deploy/dashboard.env | ssh "$host" '
  set -eu
  rm -rf ~/pi-dashboard/assets
  mkdir -p ~/pi-dashboard ~/.config/systemd/user
  tar -C ~/pi-dashboard -xf -
  mv ~/pi-dashboard/deploy/pi-dashboard.service ~/.config/systemd/user/
  [ -e ~/pi-dashboard/dashboard.env ] || mv ~/pi-dashboard/deploy/dashboard.env ~/pi-dashboard/
  rm -rf ~/pi-dashboard/deploy
  systemctl --user daemon-reload
  systemctl --user enable pi-dashboard
  systemctl --user restart pi-dashboard
  systemctl --user is-active pi-dashboard'
