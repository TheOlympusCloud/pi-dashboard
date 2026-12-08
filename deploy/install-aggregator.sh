#!/bin/sh
# Deploy or update the aggregator as a systemd user service on a server that has the multica CLI. No root needed.
# Usage: deploy/install-aggregator.sh user@host [MULTICA_SERVER_URL MULTICA_WORKSPACE_ID] [pi-user@pi]
#
# The host may be a server or the Pi itself (give the Pi as host and as pi). A host without the multica CLI, such as
# the Pi, reads Multica's API directly. The server URL and workspace go into ~/pi-dashboard/aggregator.env (kept
# across updates). The first install asks for a Multica access token at a hidden prompt on the host itself (via
# ~/pi-dashboard/multica-token.sh), so it never reaches this machine's shell history or process list. With
# pi-user@pi, the Pi is pointed at the aggregator once it runs.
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
on_pi=0
[ "$host" = "$pi" ] && on_pi=1  # the Pi runs its own aggregator
tar -cf - aggregator.py mock/dashboard.json deploy/aggregator.env deploy/pi-dashboard-aggregator.service \
  deploy/multica-token.sh | ssh "$host" '
  set -eu
  mkdir -p ~/pi-dashboard ~/.config/systemd/user
  tar -C ~/pi-dashboard -xf -
  mv ~/pi-dashboard/deploy/pi-dashboard-aggregator.service ~/.config/systemd/user/
  mv ~/pi-dashboard/deploy/multica-token.sh ~/pi-dashboard/
  [ -e ~/pi-dashboard/aggregator.env ] || mv ~/pi-dashboard/deploy/aggregator.env ~/pi-dashboard/
  rm -rf ~/pi-dashboard/deploy'
# Settings, on the host; "-" stands for "not given" (ssh would drop an empty argument)
ssh "$host" sh -s -- "$on_pi" "${url:--}" "${workspace:--}" <<'REMOTE'
set -eu
env=~/pi-dashboard/aggregator.env
set_key() { if grep -q "^$1=" "$env"; then sed -i "s|^$1=.*|$1=$2|" "$env"; else echo "$1=$2" >> "$env"; fi; }
if [ "$2" != - ]; then set_key MULTICA_SERVER_URL "$2"; set_key MULTICA_WORKSPACE_ID "$3"; fi
if command -v multica >/dev/null; then set_key AGG_SOURCE cli; else set_key AGG_SOURCE http; fi  # no CLI: the API
if [ "$1" = 1 ]; then  # on the Pi: serve its own dashboard only, and poll gently
  set_key AGG_LISTEN 127.0.0.1:8080
  set_key AGG_POLL 60
  set_key AGG_RUNS_PAGE 50
fi
grep -E '^(AGG_SOURCE|AGG_LISTEN|AGG_POLL|MULTICA_SERVER_URL|MULTICA_WORKSPACE_ID)=' "$env"
loginctl enable-linger "$USER" 2>/dev/null || echo "note: lingering is off for $USER, so the service starts only at login"
systemctl --user daemon-reload
systemctl --user enable pi-dashboard-aggregator >/dev/null
REMOTE
token="sh ~/pi-dashboard/multica-token.sh"
[ "$on_pi" = 1 ] && token="$token --pi"
if ssh "$host" '[ -s ~/.config/pi-dashboard/multica.env ]'; then
  ssh "$host" 'systemctl --user restart pi-dashboard-aggregator && sleep 5 && systemctl --user is-active pi-dashboard-aggregator'
elif [ -t 0 ]; then
  # shellcheck disable=SC2029 # expanded here on purpose: a fixed command
  ssh -t "$host" "$token"  # asks for the token at a hidden prompt on the host, starts the aggregator
  exit 0
else
  echo "No token on $host yet. There, run: $token"
  exit 0
fi
if [ -n "$pi" ] && [ "$on_pi" = 0 ]; then
  server=${host#*@}
  # shellcheck disable=SC2029 # expanded here on purpose: the host name was checked above
  ssh "$pi" "sed -i 's|^DASH_URL=.*|DASH_URL=http://$server:8080/dashboard.json|' ~/pi-dashboard/dashboard.env \
    && systemctl --user restart pi-dashboard && echo 'the Pi now reads http://$server:8080/dashboard.json'"
elif [ "$on_pi" = 1 ]; then
  ssh "$pi" "sed -i 's|^DASH_URL=.*|DASH_URL=http://127.0.0.1:8080/dashboard.json|' ~/pi-dashboard/dashboard.env \
    && systemctl --user restart pi-dashboard && echo 'the Pi now reads its own aggregator'"
else
  echo "On the Pi, set DASH_URL=http://${host#*@}:8080/dashboard.json in ~/pi-dashboard/dashboard.env, then restart."
fi
