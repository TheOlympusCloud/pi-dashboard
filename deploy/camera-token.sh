#!/bin/sh
# Stores the Camera page's camera key for the aggregator on this machine and restarts the aggregator with it.
# Usage, on the aggregator's machine: sh ~/pi-dashboard/camera-token.sh
#
# The key is a Thingino API key: on the camera's web page, Web Interface settings, API Access, Generate New Key. It
# is typed at a hidden prompt, so it never reaches the shell history or the process list, and is kept in
# ~/.config/pi-dashboard/camera.env (mode 600) only.
set -eu
trap 'stty echo 2>/dev/null || true' EXIT INT TERM  # Ctrl-C at the prompt must not leave the echo off
printf "Camera API key: "
stty -echo 2>/dev/null || true
read -r key || true
stty echo 2>/dev/null || true
echo
[ -n "$key" ] || { echo "no key given; nothing changed" >&2; exit 1; }
install -d -m 700 ~/.config/pi-dashboard
(umask 077; printf 'CAMERA_KEY=%s\n' "$key" > ~/.config/pi-dashboard/camera.env)
unset key
systemctl --user restart pi-dashboard-aggregator
echo "stored; the aggregator restarted with it"
