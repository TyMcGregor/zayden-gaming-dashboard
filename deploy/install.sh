#!/usr/bin/env bash
# Sets up (or updates) Zayden's dashboard on the home server.
# Run from inside the project folder:   bash deploy/install.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PROJECT="$PWD"
SITE="$HOME/zayden-dashboard-site"
UNITS="$HOME/.config/systemd/user"

if [ "$PROJECT" != "$HOME/zayden-gaming-dashboard" ]; then
  echo "This folder must be at $HOME/zayden-gaming-dashboard (it's at $PROJECT)." >&2
  exit 1
fi

echo "== 1/5  Python environment"
if ! python3 -m venv --help >/dev/null 2>&1; then
  echo "Missing python3-venv. Run:  sudo apt install -y python3-venv   then run this again." >&2
  exit 1
fi
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r scripts/requirements.txt

echo "== 2/5  Settings check"
[ -f .env ] || { echo "No .env file yet. Copy .env.example to .env and fill it in (setup guide, Part 3)." >&2; exit 1; }
chmod 600 .env
if [ -f secrets/analytics_token.json ]; then
  chmod 700 secrets; chmod 600 secrets/*
  echo "   analytics sign-in found"
else
  echo "   no analytics sign-in yet (secrets/analytics_token.json) — page will use the watch-hour estimate"
fi

echo "== 3/5  First refresh (takes ~30 seconds)"
mkdir -p "$SITE"
.venv/bin/python scripts/update.py --site-dir "$SITE"

echo "== 4/5  Auto-refresh timer and web server"
mkdir -p "$UNITS"
cp deploy/zayden-dashboard-update.service deploy/zayden-dashboard-update.timer deploy/zayden-dashboard-web.service "$UNITS/"
systemctl --user daemon-reload
systemctl --user enable --now zayden-dashboard-web.service zayden-dashboard-update.timer
systemctl --user restart zayden-dashboard-web.service

echo "== 5/5  Check"
sleep 2
code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8044/ || true)
if [ "$code" = "200" ]; then
  echo "   Dashboard is up: http://$(hostname -I | awk '{print $1}'):8044/"
else
  echo "   Web server did not answer (got '$code'). Look at: journalctl --user -u zayden-dashboard-web -n 30" >&2
  exit 1
fi
systemctl --user list-timers zayden-dashboard-update.timer --no-pager
