#!/bin/bash
# Stop this Mac from running the trading bot, once another machine has taken over.
# Unloads the 5-minute cycle job and the IBC Gateway agent (if installed) and moves their
# plists into the project's disabled/ folder so they don't come back at the next login.
# Undo: move the plists back to ~/Library/LaunchAgents and `launchctl bootstrap` them.
set -uo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
DISABLED="$HERE/disabled-launchagents"
mkdir -p "$DISABLED"

for label in com.bengyu.ibkr-cycle com.bengyu.ibc-gateway; do
    plist="$HOME/Library/LaunchAgents/$label.plist"
    if launchctl bootout "gui/$(id -u)/$label" 2>/dev/null; then
        echo "Stopped $label"
    else
        echo "$label was not running"
    fi
    if [[ -f "$plist" ]]; then
        mv "$plist" "$DISABLED/"
        echo "Moved $plist -> $DISABLED/"
    fi
done

echo
echo "Done. Also: quit IB Gateway on this Mac, and turn off the 'ibkr-watchlist-refresh'"
echo "scheduled task in Claude on this Mac, so only the new machine runs the bot."
