#!/bin/bash
# Launch IB Gateway under IBC, in the foreground, under systemd (ibkr-gateway.service).
#
# Linux port of ibc/run-ibc-gateway.sh (macOS). Same idea: systemd's Restart=always
# starts this again whenever IBC/Gateway exits (crash, failed login, IBKR's weekly
# forced logout), after RestartSec seconds. The one Linux-specific addition is Xvfb --
# IB Gateway is a GUI app and needs a display even with no one watching.
#
# Every path below can be overridden with an environment variable in the systemd unit.

set -u

TWS_MAJOR_VRSN="${TWS_MAJOR_VRSN:-1052}"                 # normally set by ~/ibkr-gateway.env (setup-vm.sh writes it from the detected install)
TWS_PATH="${TWS_PATH:-$HOME/Jts}"                        # Linux installer's default install root
TWS_SETTINGS_PATH="${TWS_SETTINGS_PATH:-$HOME/Jts}"      # Gateway's own settings (jts.ini)
IBC_PATH="${IBC_PATH:-$HOME/ibc}"                        # unzipped IBC release (has scripts/ibcstart.sh)
IBC_INI="${IBC_INI:-$HOME/ibc/config.ini}"               # IBC config with login + options
TRADING_MODE="${TRADING_MODE:-paper}"                    # paper | live  (bot expects paper, port 4002)
TWOFA_TIMEOUT_ACTION="${TWOFA_TIMEOUT_ACTION:-exit}"     # exit -> systemd retries
DISPLAY_NUM="${DISPLAY_NUM:-1}"                          # Xvfb display number -> :1

log() { echo "[$(date -u '+%Y-%m-%dT%H:%M:%SZ')] $*"; }

IBCSTART="$IBC_PATH/scripts/ibcstart.sh"

# --- preflight -------------------------------------------------------------------
fail() {
    # Sleep before exiting so a broken setup doesn't spin; systemd retries afterwards.
    log "ERROR: $*"
    sleep 600
    exit 1
}

[[ -f "$IBCSTART" ]] || fail "IBC not found: '$IBCSTART' missing (unzip the IBC Linux release into $IBC_PATH)"
[[ -f "$IBC_INI" ]]  || fail "IBC config not found: '$IBC_INI' (copy config.ini.template there and fill it in)"

perms=$(stat -c '%a' "$IBC_INI")
if [[ "$perms" != "600" && "$perms" != "400" ]]; then
    log "WARNING: $IBC_INI has mode $perms and holds your IBKR password; run: chmod 600 '$IBC_INI'"
fi

# --- virtual display ---------------------------------------------------------------
export DISPLAY=":${DISPLAY_NUM}"
if ! xdpyinfo -display "$DISPLAY" >/dev/null 2>&1; then
    log "Starting Xvfb on $DISPLAY"
    Xvfb "$DISPLAY" -screen 0 1024x768x24 -nolisten tcp &
    XVFB_PID=$!
    trap '[[ -n "${XVFB_PID:-}" ]] && kill "$XVFB_PID" 2>/dev/null' EXIT
    for _ in $(seq 1 20); do
        xdpyinfo -display "$DISPLAY" >/dev/null 2>&1 && break
        sleep 0.5
    done
fi

# --- run -------------------------------------------------------------------------
log "Starting IBC: Gateway $TWS_MAJOR_VRSN, mode=$TRADING_MODE, ini=$IBC_INI, display=$DISPLAY"
"$IBCSTART" "$TWS_MAJOR_VRSN" -g \
    "--tws-path=$TWS_PATH" \
    "--tws-settings-path=$TWS_SETTINGS_PATH" \
    "--ibc-path=$IBC_PATH" \
    "--ibc-ini=$IBC_INI" \
    "--mode=$TRADING_MODE" \
    "--on2fatimeout=$TWOFA_TIMEOUT_ACTION"
rc=$?
log "IBC exited with code $rc; systemd will restart it"
exit "$rc"
