#!/bin/bash
# Launch IB Gateway under IBC, in the foreground, for launchd (com.bengyu.ibc-gateway).
#
# launchd runs this with KeepAlive, so whenever IBC/Gateway exits (crash, manual quit,
# a failed login, IBKR's weekly forced logout) launchd starts it again after
# ThrottleInterval seconds. IBC fills in the login from its config.ini.
#
# Every path below can be overridden with an environment variable in the plist.

set -u

TWS_MAJOR_VRSN="${TWS_MAJOR_VRSN:-1052}"                 # IB Gateway 10.52 -> 1052
TWS_PATH="${TWS_PATH:-$HOME/Applications}"               # folder holding "IB Gateway 10.52"
TWS_SETTINGS_PATH="${TWS_SETTINGS_PATH:-$HOME/Jts}"      # Gateway's own settings (jts.ini)
IBC_PATH="${IBC_PATH:-$HOME/ibc}"                        # unzipped IBC release (has scripts/ibcstart.sh)
IBC_INI="${IBC_INI:-$HOME/ibc/config.ini}"               # IBC config with login + options
TRADING_MODE="${TRADING_MODE:-paper}"                    # paper | live  (bot expects paper, port 4002)
TWOFA_TIMEOUT_ACTION="${TWOFA_TIMEOUT_ACTION:-exit}"     # exit -> launchd retries
JAVA_PATH="${JAVA_PATH:-$TWS_PATH/IB Gateway ${TWS_MAJOR_VRSN:0:2}.${TWS_MAJOR_VRSN:2}/.install4j/jre.bundle/Contents/Home/bin}"
MANUAL_GATEWAY_BACKOFF="${MANUAL_GATEWAY_BACKOFF:-300}"  # seconds to wait if a manual Gateway is open

log() { echo "[$(date '+%Y-%m-%dT%H:%M:%S%z')] $*"; }

GATEWAY_DIR="$TWS_PATH/IB Gateway ${TWS_MAJOR_VRSN:0:2}.${TWS_MAJOR_VRSN:2}"
IBCSTART="$IBC_PATH/scripts/ibcstart.sh"

# --- preflight -------------------------------------------------------------------
fail() {
    # Sleep before exiting so a broken setup doesn't spin; launchd retries afterwards.
    log "ERROR: $*"
    sleep 600
    exit 1
}

[[ -d "$GATEWAY_DIR" ]] || fail "Gateway not found at '$GATEWAY_DIR' (check TWS_PATH / TWS_MAJOR_VRSN)"
[[ -f "$IBCSTART" ]]    || fail "IBC not found: '$IBCSTART' missing (unzip the IBC macOS release into $IBC_PATH)"
[[ -f "$IBC_INI" ]]     || fail "IBC config not found: '$IBC_INI' (copy ibc/config.ini.template there and fill it in)"

perms=$(stat -f '%Lp' "$IBC_INI")
if [[ "$perms" != "600" && "$perms" != "400" ]]; then
    log "WARNING: $IBC_INI has mode $perms and holds your IBKR password; run: chmod 600 '$IBC_INI'"
fi

# Gateway opened by hand (not through IBC) shows up as the app's JavaApplicationStub.
# Starting a second login would kick that session off, so back off instead.
if pgrep -f "IB Gateway ${TWS_MAJOR_VRSN:0:2}.${TWS_MAJOR_VRSN:2}.app/Contents/MacOS/JavaApplicationStub" >/dev/null; then
    log "A manually started IB Gateway is running; not starting IBC. Quit it to hand over to IBC. Retrying in ${MANUAL_GATEWAY_BACKOFF}s."
    sleep "$MANUAL_GATEWAY_BACKOFF"
    exit 0
fi

java_arg=()
if [[ -x "$JAVA_PATH/java" ]]; then
    java_arg=("--java-path=$JAVA_PATH")
else
    log "Bundled Java not found at '$JAVA_PATH'; letting IBC locate Java itself"
fi

# --- run -------------------------------------------------------------------------
log "Starting IBC: Gateway $TWS_MAJOR_VRSN, mode=$TRADING_MODE, ini=$IBC_INI"
"$IBCSTART" "$TWS_MAJOR_VRSN" -g \
    "--tws-path=$TWS_PATH" \
    "--tws-settings-path=$TWS_SETTINGS_PATH" \
    "--ibc-path=$IBC_PATH" \
    "--ibc-ini=$IBC_INI" \
    "--mode=$TRADING_MODE" \
    "--on2fatimeout=$TWOFA_TIMEOUT_ACTION" \
    ${java_arg[@]+"${java_arg[@]}"}   # empty-array-safe under set -u on macOS bash 3.2
rc=$?
log "IBC exited with code $rc; launchd will restart it"
exit "$rc"
