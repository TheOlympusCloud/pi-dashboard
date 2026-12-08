#!/bin/sh
# Stores the ProxMenux Monitor API token for the aggregator on this machine and restarts the aggregator with it.
# Usage, on the aggregator's machine: sh ~/pi-dashboard/proxmenux-token.sh [--create]
#
# Create the token in ProxMenux Monitor (its settings, API tokens). It is typed at a hidden prompt, so it never
# reaches the shell history or the process list, and is kept in ~/.config/pi-dashboard/proxmenux.env (mode 600) only.
#
# --create makes the token here instead, a read-only one named pi-dashboard: it asks for your ProxMenux user, your
# password (hidden) and, with 2FA on, your codes; signs in to AGG_PROXMENUX_URL and asks ProxMenux for the token.
# Use it when the web page cannot: ProxMenux 1.2.9 asks for a 2FA code there without showing where to type it. The
# password is only sent to ProxMenux and not kept; the token is not shown.
set -eu
CREATE='
import getpass, json, sys, urllib.error, urllib.request

url = sys.argv[1].rstrip("/")


def ask(prompt):
    sys.stderr.write(prompt)
    sys.stderr.flush()
    return sys.stdin.readline().strip()


def post(path, body, session=None):
    head = {"Content-Type": "application/json"} | ({"Authorization": "Bearer " + session} if session else {})
    try:
        with urllib.request.urlopen(urllib.request.Request(url + path, json.dumps(body).encode(), head), timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:  # ProxMenux says why in JSON
        try:
            return json.load(e)
        except ValueError:
            return {"message": "HTTP %d" % e.code}


def with_code(path, body, session=None, prompt="2FA code: "):
    """POST body, and once more with a 2FA code when ProxMenux asks for one."""
    got = post(path, body, session)
    if got.get("requires_totp"):
        got = post(path, body | {"totp_token": ask(prompt)}, session)
    if not got.get("success") or not got.get("token"):
        sys.exit("ProxMenux said: " + str(got.get("message") or got.get("error") or "no"))
    return got["token"]


user = ask("ProxMenux user: ")
password = getpass.getpass("Password: ", sys.stderr)
session = with_code("/api/auth/login", {"username": user, "password": password})
body = {"password": password, "token_name": "pi-dashboard", "scope": "read_only"}
print(with_code("/api/auth/generate-api-token", body, session, "Next 2FA code (a used one is refused, wait for it to change): "))
'
if [ "${1:-}" = --create ]; then
  url=$(sed -n 's/^AGG_PROXMENUX_URL=//p' ~/pi-dashboard/aggregator.env | tail -n 1)
  [ -n "$url" ] || { echo "set AGG_PROXMENUX_URL in ~/pi-dashboard/aggregator.env first" >&2; exit 1; }
  token=$(python3 -c "$CREATE" "$url")
else
  trap 'stty echo 2>/dev/null || true' EXIT INT TERM  # Ctrl-C at the prompt must not leave the echo off
  printf "ProxMenux API token: "
  stty -echo 2>/dev/null || true
  read -r token || true
  stty echo 2>/dev/null || true
  echo
fi
[ -n "$token" ] || { echo "no token given; nothing changed" >&2; exit 1; }
install -d -m 700 ~/.config/pi-dashboard
(umask 077; printf 'PROXMENUX_TOKEN=%s\n' "$token" > ~/.config/pi-dashboard/proxmenux.env)
unset token
systemctl --user restart pi-dashboard-aggregator
echo "stored; the aggregator restarted with it"
