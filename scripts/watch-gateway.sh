#!/bin/bash
# One-command, on-demand, view-only look at IB Gateway's screen on the ibkr-bot VM.
#
# Starts x11vnc on the VM (bound to 127.0.0.1 only -- never reachable except through
# the SSH tunnel this script opens), tunnels it to your Mac, and opens it in macOS's
# built-in Screen Sharing viewer. View-only: you can watch but never click/type into
# the live Gateway by accident. Everything is cleaned up (tunnel closed, x11vnc on the
# VM stopped) the moment you close this terminal or press Ctrl-C -- nothing is left
# running between checks.
#
# Usage: ./scripts/watch-gateway.sh
set -euo pipefail

ZONE="us-central1-f"
INSTANCE="ibkr-bot"
PORT=5900

GCLOUD="gcloud"
command -v gcloud >/dev/null 2>&1 || GCLOUD="$HOME/google-cloud-sdk/bin/gcloud"

TUNNEL_PID=""

cleanup() {
    echo
    echo "Closing tunnel and stopping x11vnc on $INSTANCE..."
    [[ -n "$TUNNEL_PID" ]] && kill "$TUNNEL_PID" 2>/dev/null
    "$GCLOUD" compute ssh "$INSTANCE" --zone="$ZONE" --command="pkill x11vnc" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

echo "Starting x11vnc on $INSTANCE (view-only)..."
"$GCLOUD" compute ssh "$INSTANCE" --zone="$ZONE" \
    --command="pgrep -x x11vnc >/dev/null || x11vnc -display :1 -localhost -nopw -viewonly -forever -bg"

echo "Opening tunnel on localhost:$PORT (Ctrl-C here when you're done watching)..."
"$GCLOUD" compute ssh "$INSTANCE" --zone="$ZONE" -- -L "$PORT:localhost:$PORT" -N &
TUNNEL_PID=$!

sleep 2
echo "Opening viewer..."
open "vnc://localhost:$PORT"
sleep 1
osascript -e 'tell application "Screen Sharing" to activate' 2>/dev/null || true

wait "$TUNNEL_PID"
