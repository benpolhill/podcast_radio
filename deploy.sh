#!/usr/bin/env bash
#
# Deploy/update Podcast Radio on the VM. Mirrors podcast_cms/deploy.sh.
# Icecast itself is left alone — it only needs restarting on config changes.
set -euo pipefail

APP_DIR="${APP_DIR:-/var/www/podcast_radio}"
VENV="$APP_DIR/venv"
SERVICE="podcast-radio.service"

cd "$APP_DIR"

echo "==> Pulling latest code"
git pull --ff-only

if [ ! -d "$VENV" ]; then
    echo "==> Creating venv"
    python3 -m venv "$VENV"
fi

echo "==> Installing Python dependencies"
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet -r requirements.txt

echo "==> Checking the Liquidsoap script"
liquidsoap --check radio.liq

echo "==> Restarting $SERVICE"
sudo systemctl restart "$SERVICE"

sleep 3
if sudo systemctl is-active --quiet "$SERVICE"; then
    echo "==> $SERVICE is active"
else
    echo "!! $SERVICE failed to start" >&2
    sudo systemctl status "$SERVICE" --no-pager >&2
    exit 1
fi
