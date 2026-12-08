#!/bin/sh
# Deploy or update the aggregator as a systemd user service on a server that has the multica CLI. No root needed.
# Usage: deploy/install-aggregator.sh user@server [MULTICA_SERVER_URL MULTICA_WORKSPACE_ID] [pi-user@pi]
#
# The server URL and workspace go into ~/pi-dashboard/aggregator.env (kept across updates). The first install asks
# for a Multica personal access token at a hidden prompt on the server itself, so it never reaches this machine's
# shell history or process list. With pi-user@pi, the Pi is pointed at the aggregator too.
set -eu
host=${1:?usage: deploy/install-aggregator.sh user@server [server-url workspace-id] [pi-user@pi]}
url=${2:-}
workspace=${3:-}
pi=${4:-}
for value in "$host" "$url" "$workspace" "$pi"; do  # grep checks line by line: refuse values with line breaks
  [ "$(printf '%s' "$value" | wc -l)" -eq 0 ] || { echo "a line break in: $value" >&2; exit 2; }
done
printf '%s' "${host#*@}" | grep -Eq '^[A-Za-z0-9.-]+$' || { echo "not a host name: $host" >&2; exit 2; }
if [ -n "$url" ]; then  # they end up in a remote sed: accept URL and ID characters only
  printf '%s' "$url" | grep -Eq '^https?://[A-Za-z0-9.:/_-]+$' || { echo "not a server URL: $url" >&2; exit 2; }
  printf '%s' "$workspace" | grep -Eq '^[A-Za-z0-9_-]+$' || { echo "not a workspace ID: $workspace" >&2; exit 2; }
fi
cd "$(dirname "$0")/.."
tar -cf - aggregator.py mock/dashboard.json deploy/aggregator.env deploy/pi-dashboard-aggregator.service | ssh "$host" '
  set -eu
  command -v multica >/dev/null || echo "warning: no multica CLI on the PATH here; set AGG_MULTICA in aggregator.env"
  mkdir -p ~/pi-dashboard ~/.config/systemd/user
  tar -C ~/pi-dashboard -xf -
  mv ~/pi-dashboard/deploy/pi-dashboard-aggregator.service ~/.config/systemd/user/
  [ -e ~/pi-dashboard/aggregator.env ] || mv ~/pi-dashboard/deploy/aggregator.env ~/pi-dashboard/
  rm -rf ~/pi-dashboard/deploy'
if [ -n "$url" ]; then
  # shellcheck disable=SC2029 # expanded here on purpose: both values were checked above
  ssh "$host" "sed -i -e 's|^MULTICA_SERVER_URL=.*|MULTICA_SERVER_URL=$url|' \
    -e 's|^MULTICA_WORKSPACE_ID=.*|MULTICA_WORKSPACE_ID=$workspace|' ~/pi-dashboard/aggregator.env"
fi
ssh -t "$host" '
  set -eu
  if [ ! -s ~/.config/pi-dashboard/multica.env ]; then
    install -d -m 700 ~/.config/pi-dashboard
    printf "Multica token (mul_...): "; stty -echo; read -r t || true; stty echo; echo
    [ -n "$t" ] || { echo "no token given; run the installer again" >&2; exit 1; }
    (umask 077; printf "MULTICA_TOKEN=%s\n" "$t" > ~/.config/pi-dashboard/multica.env)
  fi'
ssh "$host" '
  set -eu
  loginctl enable-linger "$USER" 2>/dev/null || echo "note: lingering is off for $USER, so the service starts only at login"
  systemctl --user daemon-reload
  systemctl --user enable pi-dashboard-aggregator
  systemctl --user restart pi-dashboard-aggregator
  sleep 5
  systemctl --user is-active pi-dashboard-aggregator
  journalctl --user-unit pi-dashboard-aggregator -n 3 -o cat'
if [ -n "$pi" ]; then
  server=${host#*@}
  # shellcheck disable=SC2029 # expanded here on purpose: the host name was checked above
  ssh "$pi" "sed -i 's|^DASH_URL=.*|DASH_URL=http://$server:8080/dashboard.json|' ~/pi-dashboard/dashboard.env \
    && systemctl --user restart pi-dashboard && echo 'the Pi now reads http://$server:8080/dashboard.json'"
else
  echo "On the Pi, set DASH_URL=http://${host#*@}:8080/dashboard.json in ~/pi-dashboard/dashboard.env, then restart."
fi
