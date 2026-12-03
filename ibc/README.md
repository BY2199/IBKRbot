# IB Gateway under IBC + launchd

This keeps IB Gateway 10.52 (paper, API port 4002) running without anyone watching it:

- **IBC** (https://github.com/IbcAlpha/IBC) logs in for you, clicks through the
  startup dialogs, and does the daily restart and the weekly Sunday re-login.
- **launchd** (`com.bengyu.ibc-gateway`, `KeepAlive`) starts IBC when you log in, and
  starts it again within about 2 minutes whenever it exits: a crash, a manual quit, a
  failed login, or IBKR's weekly forced logout.

| File | Purpose |
|---|---|
| `run-ibc-gateway.sh` | Wrapper launchd runs. Checks the setup, then runs IBC's `ibcstart.sh` in the foreground |
| `com.bengyu.ibc-gateway.plist` | launchd agent (RunAtLoad + KeepAlive, 120s throttle, desktop session only) |
| `config.ini.template` | IBC settings for this bot: paper mode, port 4002, auto-accept API, restart times |
| `install.sh` / `uninstall.sh` | Load or remove the agent |

## Setup (one time)

1. **Download IBC.** Get the latest **IBCMacos-3.x.x.zip** from the IBC GitHub
   Releases page and unzip it into `~/ibc`, so that `~/ibc/scripts/ibcstart.sh` exists.
2. **Configure.** Run `cp ibc/config.ini.template ~/ibc/config.ini`, then fill in
   `IbLoginId` and `IbPassword` with your **paper** login and save. `install.sh` runs
   `chmod 600` on the file so only you can read it.
3. **Quit the IB Gateway you started by hand.** If one is still open, the agent waits
   for it to close rather than logging in a second time and kicking it off.
4. **Install.** Run `bash ibc/install.sh`. The Gateway should appear within a minute
   and log in by itself, then the bot connects on port 4002 as before.

## Day to day

- Logs: `logs/ibc-gateway.log` (this wrapper) and `~/ibc/logs/` (IBC's detailed log).
- Status: `launchctl print gui/$(id -u)/com.bengyu.ibc-gateway | grep -E 'state|pid|last exit'`
- Restart now: `launchctl kickstart -k gui/$(id -u)/com.bengyu.ibc-gateway`
- Stop for good: `bash ibc/uninstall.sh`. While the agent is loaded, quitting the
  Gateway does not stop it, because launchd starts it again. That's by design.

## Things to know

- **The Mac must stay awake.** launchd can't restart anything while the Mac sleeps.
  On the power adapter, run `sudo pmset -c sleep 0`, or use a `caffeinate -s` agent.
- **You must be logged in to macOS.** The Gateway is a GUI app, so the agent only runs
  in your desktop session. To survive reboots, turn on automatic login, or log in
  after each reboot.
- **Restart times** in `config.ini` use this Mac's local time (UTC+8). Daily restart
  is at 05:30, about 4:30pm ET. The Sunday full re-login is at 15:00, about 02:00 ET
  Sunday. The bot trades 10:00 to 16:00 ET (23:00 to 05:00 local in winter), so both
  fall outside that window.
- **Version pin.** The setup expects `~/Applications/IB Gateway 10.52`. If the Gateway
  auto-updates into a new folder (for example 10.53), set `TWS_MAJOR_VRSN` in the
  plist's `EnvironmentVariables` (for example `1053`) and reinstall. The IBKR
  "stable" Gateway installer updates less often.
- **2FA.** Paper logins normally have no second factor. If IBKR ever asks for one,
  IBC exits when it times out and launchd retries, so approve it on your phone.
