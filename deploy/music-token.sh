#!/bin/sh
# Stores the music bridge's token for the aggregator on this machine and restarts the aggregator with it.
# Usage, on the aggregator's machine: sh ~/pi-dashboard/music-token.sh
#
# The token is the one the bridge made on hades on its first start (cat ~/.config/music-bridge/token there). It is
# typed at a hidden prompt, so it never reaches the shell history or the process list, and is kept in
# ~/.config/pi-dashboard/music.env (mode 600) only.
set -eu
trap 'stty echo 2>/dev/null || true' EXIT INT TERM  # Ctrl-C at the prompt must not leave the echo off
printf "Music bridge token: "
stty -echo 2>/dev/null || true
read -r token || true
stty echo 2>/dev/null || true
echo
[ -n "$token" ] || { echo "no token given; nothing changed" >&2; exit 1; }
install -d -m 700 ~/.config/pi-dashboard
(umask 077; printf 'MUSIC_TOKEN=%s\n' "$token" > ~/.config/pi-dashboard/music.env)
unset token
systemctl --user restart pi-dashboard-aggregator
echo "stored; the aggregator restarted with it"
