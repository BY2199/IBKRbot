# Running cycle.py on a schedule (macOS launchd)

A launchd agent is written to `~/Library/LaunchAgents/com.bengyu.ibkr-cycle.plist`. It
runs `cycle.py` every 60 seconds (1 minute), all day, every day -- it's safe to fire
constantly because `cycle.py`'s own time gate exits immediately outside market hours
without even connecting to IB Gateway.

**Not yet activated.** To turn it on:

```bash
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.bengyu.ibkr-cycle.plist
```

To check it's loaded:

```bash
launchctl list | grep ibkr-cycle
```

To stop it:

```bash
launchctl bootout gui/$(id -u)/com.bengyu.ibkr-cycle
```

Logs go to `logs/cycle.log` (stdout) and `logs/cycle.err.log` (stderr) in the project
folder -- check these if something doesn't look right.

## What has to be true for this to actually work

- **IB Gateway must be running and logged into the paper account continuously.** It will
  eventually prompt to re-authenticate (session timeout, or a nightly auto-restart IBKR
  schedules) -- when that happens, every cycle fails silently until you log back in.
  Check `logs/cycle.err.log` periodically for connection errors.
- **This Mac must not sleep** during market hours, or the scheduled runs simply won't
  fire.
- **US market hours fall overnight for a Singapore-local machine** -- roughly
  9:30pm/10:30pm to 4am/5am local time, depending on US daylight saving. The launchd
  `StartInterval` approach sidesteps needing to calculate exact local cron windows (no
  DST-conversion math), but the practical requirement -- Mac awake, Gateway logged in,
  through those overnight hours -- doesn't go away.
- The watchlist (`state/watchlist.json`) needs refreshing by asking Claude to re-run the
  screener (see `docs/SCREENER_SCAN.md`) -- `cycle.py` won't do this itself.

## Recommended before activating

Run `cycle.py` manually during a real trading session first (or at least
`bot.py --symbol X --check-only` on a few names) to see real filter results and confirm
nothing errors out with live market data, before leaving it on an unattended schedule.
