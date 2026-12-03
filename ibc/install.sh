#!/bin/bash
# Install and start the com.bengyu.ibc-gateway launchd agent.
# Run it yourself once IBC is unzipped into ~/ibc and ~/ibc/config.ini is filled in.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
LABEL="com.bengyu.ibc-gateway"
DEST="$HOME/Library/LaunchAgents/$LABEL.plist"
IBC_PATH="${IBC_PATH:-$HOME/ibc}"
IBC_INI="${IBC_INI:-$IBC_PATH/config.ini}"

[[ -f "$IBC_PATH/scripts/ibcstart.sh" ]] || { echo "IBC not found in $IBC_PATH (expected scripts/ibcstart.sh)"; exit 1; }
[[ -f "$IBC_INI" ]] || { echo "Missing $IBC_INI. Copy $HERE/config.ini.template there and fill in the login."; exit 1; }
grep -Eq '^IbLoginId=.+' "$IBC_INI" || { echo "IbLoginId is empty in $IBC_INI"; exit 1; }

chmod 600 "$IBC_INI"
chmod +x "$HERE/run-ibc-gateway.sh" "$IBC_PATH"/*.sh "$IBC_PATH"/scripts/*.sh
# Files unzipped from a browser download are quarantined; Gatekeeper would block them.
xattr -dr com.apple.quarantine "$IBC_PATH" 2>/dev/null || true
mkdir -p "$HERE/../logs"

if pgrep -f "IB Gateway 10.52.app/Contents/MacOS/JavaApplicationStub" >/dev/null; then
    echo "NOTE: a manually started IB Gateway is running. The agent waits until you quit it, then IBC takes over."
fi

plutil -lint "$HERE/$LABEL.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
cp "$HERE/$LABEL.plist" "$DEST"
launchctl bootstrap "gui/$(id -u)" "$DEST"
echo "Installed and started $LABEL. Logs: $HERE/../logs/ibc-gateway.log (IBC's own logs: $IBC_PATH/logs)"
