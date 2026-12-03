#!/bin/bash
# Stop the com.bengyu.ibc-gateway agent and remove it from launchd.
# Booting out the agent also quits the Gateway it started.
set -uo pipefail

LABEL="com.bengyu.ibc-gateway"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null && echo "Stopped $LABEL" || echo "$LABEL was not loaded"
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "Removed the agent. ~/ibc and ~/ibc/config.ini were left in place."
