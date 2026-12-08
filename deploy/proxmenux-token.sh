#!/bin/sh
# Stores the ProxMenux Monitor API token for the aggregator on this machine and restarts the aggregator with it.
# Usage, on the aggregator's machine: sh ~/pi-dashboard/proxmenux-token.sh
#
# Create the token in ProxMenux Monitor (its settings, API tokens). It is typed at a hidden prompt, so it never
# reaches the shell history or the process list, and is kept in ~/.config/pi-dashboard/proxmenux.env (mode 600) only.
set -eu
trap 'stty echo 2>/dev/null || true' EXIT INT TERM  # Ctrl-C at the prompt must not leave the echo off
printf "ProxMenux API token: "
stty -echo 2>/dev/null || true
read -r token || true
stty echo 2>/dev/null || true
echo
[ -n "$token" ] || { echo "no token given; nothing changed" >&2; exit 1; }
install -d -m 700 ~/.config/pi-dashboard
(umask 077; printf 'PROXMENUX_TOKEN=%s\n' "$token" > ~/.config/pi-dashboard/proxmenux.env)
unset token
systemctl --user restart pi-dashboard-aggregator
echo "stored; the aggregator restarted with it"
