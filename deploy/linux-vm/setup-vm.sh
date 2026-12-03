#!/bin/bash
# One-time provisioning for a fresh Ubuntu VM (GCP e2-micro, Vultr, or any similar
# 1-2GB box). Run this AFTER:
#   1. The VM exists and you can SSH into it.
#   2. This project's code has been copied to the VM at /opt/ibkr-bot (see README.md
#      in this folder for the rsync command -- do that first, separately, from your Mac).
#
# Run as a sudo-capable user on the VM itself:
#   chmod +x setup-vm.sh && ./setup-vm.sh
#
# This script does NOT put your IBKR password anywhere. It copies config.ini.template
# to ~/ibc/config.ini and stops; you fill in IbLoginId/IbPassword yourself on the VM
# (e.g. `nano ~/ibc/config.ini`) and chmod 600 it, same as the existing Mac setup.

set -euo pipefail

BOT_DIR="${BOT_DIR:-$HOME/ibkr-bot}"
GATEWAY_DEPLOY_DIR="/opt/ibkr"
VM_USER="$(whoami)"

echo "== 1/8: timezone -> UTC (matches config.ini.template's restart-time comments) =="
sudo timedatectl set-timezone UTC

echo "== 2/8: swap (e2-micro/small VPS have no swap by default; Gateway+Xvfb+bot on 1GB"
echo "        is tight enough that an OOM kill, not just slowness, is a real risk) =="
if ! swapon --show | grep -q .; then
    sudo fallocate -l 2G /swapfile
    sudo chmod 600 /swapfile
    sudo mkswap /swapfile
    sudo swapon /swapfile
    grep -q '/swapfile' /etc/fstab || echo '/swapfile none swap sw 0 0' | sudo tee -a /etc/fstab >/dev/null
    echo "   2GB swap file created and enabled."
else
    echo "   swap already configured, skipping."
fi

echo "== 3/8: packages =="
sudo apt-get update -y
sudo apt-get install -y openjdk-17-jre-headless xvfb x11-utils unzip wget \
    python3-venv python3-pip cron

echo "== 3/7: IB Gateway (stable channel, Linux x64) =="
GATEWAY_INSTALL_DIR="$HOME/ibgateway"
if [[ ! -d "$GATEWAY_INSTALL_DIR" ]]; then
    wget -q "https://download2.interactivebrokers.com/installers/ibgateway/stable-standalone/ibgateway-stable-standalone-linux-x64.sh" -O /tmp/ibgateway-install.sh
    chmod +x /tmp/ibgateway-install.sh
    # -q = silent install. In practice this puts the binaries flatly in
    # $GATEWAY_INSTALL_DIR, NOT in the $TWS_PATH/ibgateway/<version> layout IBC's
    # ibcstart.sh expects on Linux (confirmed by reading ibcstart.sh itself) -- the
    # symlink below bridges that gap instead of fighting the installer about it.
    /tmp/ibgateway-install.sh -q
else
    echo "   (already installed at $GATEWAY_INSTALL_DIR, skipping)"
fi

# Detect the installed version from the desktop-entry symlink the installer creates
# (e.g. "IB Gateway 10.50.desktop" -> "10.50" -> "1050"), then link it into IBC's
# expected path so ibcstart.sh's own default ($HOME/Jts) finds it.
GW_VERSION_DOTTED="$(basename "$(ls "$GATEWAY_INSTALL_DIR"/*.desktop 2>/dev/null | head -1)" .desktop | sed -E 's/^IB Gateway //')"
if [[ -z "$GW_VERSION_DOTTED" ]]; then
    echo "ERROR: could not detect installed IB Gateway version from $GATEWAY_INSTALL_DIR/*.desktop" >&2
    exit 1
fi
GW_VERSION="${GW_VERSION_DOTTED/./}"
mkdir -p "$HOME/Jts/ibgateway"
ln -sfn "$GATEWAY_INSTALL_DIR" "$HOME/Jts/ibgateway/$GW_VERSION"
echo "   Detected IB Gateway $GW_VERSION_DOTTED -> linked \$HOME/Jts/ibgateway/$GW_VERSION -> $GATEWAY_INSTALL_DIR"

cat > "$HOME/ibkr-gateway.env" <<ENVEOF
TWS_MAJOR_VRSN=$GW_VERSION
ENVEOF
echo "   Wrote \$HOME/ibkr-gateway.env (TWS_MAJOR_VRSN=$GW_VERSION) -- the systemd unit loads this,"
echo "   so a future Gateway auto-update just needs this file regenerated, not a code change."

echo "== 4/7: IBC =="
echo "   Check https://github.com/IbcAlpha/IBC/releases for the latest version,"
echo "   then set IBC_ZIP_URL below and re-run this block if it's not already pinned."
IBC_ZIP_URL="${IBC_ZIP_URL:-}"
if [[ -z "$IBC_ZIP_URL" ]]; then
    echo "   IBC_ZIP_URL not set -- skipping IBC download."
    echo "   Run: IBC_ZIP_URL=https://github.com/IbcAlpha/IBC/releases/download/<version>/IBCLinux-<version>.zip $0"
else
    mkdir -p "$HOME/ibc"
    wget -q "$IBC_ZIP_URL" -O /tmp/ibc.zip
    unzip -o /tmp/ibc.zip -d "$HOME/ibc"
    chmod +x "$HOME/ibc/scripts/"*.sh
fi

echo "== 5/7: IBC config (login left blank -- fill it in yourself) =="
# The IBC zip ships its own stock config.ini, which unzip -o in step 4 just overwrote
# ours with (if this is a fresh install) -- so "file exists" alone doesn't mean "already
# customized". Check for a marker line unique to our template instead.
if [[ -f "$HOME/ibc/config.ini" ]] && grep -q "^OverrideTwsApiPort=4002" "$HOME/ibc/config.ini"; then
    echo "   ~/ibc/config.ini already has our settings, leaving it alone."
else
    cp "$(dirname "$0")/config.ini.template" "$HOME/ibc/config.ini"
    chmod 600 "$HOME/ibc/config.ini"
    echo "   Created/replaced ~/ibc/config.ini (mode 600) with our template. Edit it now:"
    echo "     nano ~/ibc/config.ini     # fill in IbLoginId / IbPassword"
fi

echo "== 6/7: systemd service for IB Gateway =="
sudo mkdir -p "$GATEWAY_DEPLOY_DIR"
sudo cp "$(dirname "$0")/run-ibc-gateway.sh" "$GATEWAY_DEPLOY_DIR/run-ibc-gateway.sh"
sudo chmod +x "$GATEWAY_DEPLOY_DIR/run-ibc-gateway.sh"
sed -e "s/__VM_USER__/$VM_USER/" -e "s#__VM_HOME__#$HOME#" "$(dirname "$0")/ibkr-gateway.service" | sudo tee /etc/systemd/system/ibkr-gateway.service >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable ibkr-gateway.service
echo "   Service installed (not started yet -- start it after config.ini is filled in):"
echo "     sudo systemctl start ibkr-gateway.service"
echo "     journalctl -u ibkr-gateway.service -f"

echo "== 7/7: Python venv + cron for cycle.py =="
if [[ -d "$BOT_DIR" ]]; then
    python3 -m venv "$BOT_DIR/.venv"
    "$BOT_DIR/.venv/bin/pip" install -q -r "$BOT_DIR/requirements.txt"
    mkdir -p "$BOT_DIR/logs"
    CRON_LINE="* * * * * cd $BOT_DIR && $BOT_DIR/.venv/bin/python3 cycle.py >> $BOT_DIR/logs/cycle.log 2>> $BOT_DIR/logs/cycle.err.log"
    ( crontab -l 2>/dev/null | grep -vF "$BOT_DIR/cycle.py" ; echo "$CRON_LINE" ) | crontab -
    echo "   cron installed: runs cycle.py every minute (its own time gate no-ops outside market hours)."
else
    echo "   $BOT_DIR not found -- copy the project there first (see README.md), then re-run this script."
fi

cat <<EOF

Done. Remaining manual steps:
  1. nano ~/ibc/config.ini   -- fill in IbLoginId / IbPassword, confirm mode is 600
  2. sudo systemctl start ibkr-gateway.service
  3. journalctl -u ibkr-gateway.service -f   -- watch it log in
  4. cd $BOT_DIR && .venv/bin/python test_connect.py   -- confirm the bot can reach Gateway on 4002
EOF
