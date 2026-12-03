# Handoff: moving the bot to the always-on desktop

Last updated 2026-11-27 on the MacBook. On the desktop, start Claude in this folder and
say: **"read docs/HANDOFF.md and help me finish the move"**.

Chats in Claude's Code tab stay on the computer where they started, so this file plus
`README.md`, `docs/` and `config/` are what carry the context across. The full MacBook
chat is exported in `docs/chat-history/` (a zip of the transcript) if you ever need the
details behind a decision.

---

## 1. What the bot is

An automated **paper-trading** bot for IBKR paper account `DUR367846` (about $10.5k).
Long-only, US stocks that gapped up. Three moving parts:

| Part | What it does | Where it runs |
|---|---|---|
| **Watchlist refresh** | A Claude scheduled task runs IBKR saved screener `100` (`trend_join_long_gap_scan`) through the IBKR connector and writes `state/watchlist.json` | Claude desktop app, weekdays around 09:46-09:50 ET |
| **`cycle.py`** | Every minute: manages open positions, looks for entries, sells everything before the close | launchd job `com.bengyu.ibkr-cycle` (`StartInterval` 60) |
| **IB Gateway 10.52** | Order execution through `ib_async`, API port **4002** (paper) | Must be running and logged in all session |

Price data comes from yfinance (about 1 minute delayed), because the paper account has
no live market data subscription.

## 2. Current strategy: "Skip Opening Trap" (since 2026-11-27)

Full rules: `docs/STRATEGY.md`; numbers: `config/strategy.json`.

**Which stocks qualify** (from the watchlist):
- Gap at the open >= 3%
- Prior close above the 200-day SMA
- Price above yesterday's high
- Relative volume >= 2x: today's volume so far vs the same opening stretch of the last
  20 sessions. The bot checks this itself at entry time; the screener's own RVOL filter
  is deliberately loose (0.05).

**Entry: 15-minute opening-range breakout + retest**
1. Opening range = high/low of 09:30-09:45 ET. Never traded.
2. A 5-minute bar closes above the range high (breakout).
3. A later bar pulls back to the range high and closes at/above it (retest holds).
4. Buy if the price is above the range high but no more than ½ range-height above it.
5. If any bar closes back below the range high after the breakout, the stock is done for
   the day (the trap).
6. Skip if the range is wider than **10%** of price (`entry_trigger.max_range_pct`;
   raised from 5% on 2026-11-27 because gap stocks' first 15 minutes are often 7-10% wide).
7. Entries only **09:50-11:30 ET**.

**Stop, size, exits:**
- Stop: opening-range low - $0.01 (real IBKR stop order, DAY).
- No separate exit for a close back below the range high: added and then removed on
  2026-11-27 after the backtest showed it hurt (see `backtest/README.md`).
- Size: 1% of account at risk (~$100), capped at $2,000 / 20% of account per trade (raised from $1,000 / 10% on 2026-11-27).
- +0.75R: sell ⅓, stop to entry - 1%. +1R: stop to breakeven. After breakeven only:
  trail the stop at the lowest low of the last three 5-minute bars - $0.01.
- Sell everything at 15:51 ET (12:51 ET on early-close days).
- Max 5 trades a day; each stock at most **once per day** (no re-buy after a stop-out).
- NYSE holidays and early closes are built in for 2026-2027 (`src/time_gate.py`).
  **Extend the tables each year**; the bot prints a warning in 2028.

The previous strategy, "Trend Join Long", bought fresh highs from 10:05 to 15:30 ET with
a stop at today's low - 1%. It traded one day (2026-11-24): ANF -$31.55, SNY +$9.39,
KSS +$15.80, **net -$6.36** after commissions. The new rule would have taken only SNY
that day.

## 3. Changes made on 2026-11-27 (all in this folder)

- Opening-range entry (`src/filters.py`), new trading hours (`src/time_gate.py`),
  `cycle.py` runs every minute, daily levels cached in `state/daily_levels_cache.json`,
  a watchlist not generated today is ignored.
- Holiday / early-close calendar.
- Relative volume checked at entry (`src/marketdata.py`).
- Trailing stop starts only after breakeven; breakeven fires once (flag).
- Real fill prices: orders sent with explicit `tif="DAY"` (fixes IB warning 10349, which
  ib_async misread as a cancellation); entries wait for the fill (`src/execution.py`).
- **Exit logging:** every exit logs IBKR's real fill price, commission, R and net P&L
  (`src/exits.py`). `state/trades_log.csv` has new `commission` and `pnl_usd` columns.
  Exits whose fill isn't seen within 15s wait in `state/pending_exits.json`.
  Nov 24 was backfilled from IBKR; the old file is `state/trades_log.backup-2026-11-27.csv`.
- **None of this has run in a live session yet.** The first live run will show whether
  the 10349 warnings are gone and fills/exits log correctly.

## 4. Known issues and limits

1. **Watchlist timing vs daylight saving.** Entries start 09:50 ET, so the refresh must
   finish by then. The task is scheduled at **22:40 local in winter (Nov-Mar) and should be
   21:40 local in summer (US DST, Mar-Nov)**; the scheduler adds up to ~6 minutes of random
   delay, so it lands 09:40-09:46 ET. Re-time the task twice a year.
2. **Stops are DAY orders** and expire at each close. Fine because the bot always sells
   before the close.
3. **Manual `bot.py` entries:** IBKR only reports fills to the client that placed the
   order. A stop-out on the first stop placed by `bot.py` (client 2) shows "no fill
   found"; stops moved by `cycle.py` (client 3) log normally.
4. **Machine sleep / logged out:** the bot and Gateway need the machine awake and logged
   in through US market hours: 22:30-05:00 local in winter, 21:30-04:00 in summer.
5. **IBC** (`ibc/`) keeps the Gateway logged in and restarts it if it quits. Written and
   dry-run tested, **never installed**. It needs your paper login in `~/ibc/config.ini`.
6. Data is yfinance (~1 minute delay). Entries follow the retest bar's close by about
   1-2 minutes.

## 5. Move checklist

### A. On the MacBook (old machine)
1. Copy the whole `Claude-IBKR` folder to the desktop. Make sure these come along:
   - **`.env`**: hidden file with the port, paper flag and risk limits (not in git).
   - **`state/`**: trade log, positions, pending exits.
   - `.venv/` and `logs/` can be skipped.
2. Once the desktop is confirmed working, turn this Mac off as a bot:
   `bash scripts/disable-this-machine.sh`. It stops and parks both launchd jobs.
   **Never leave both machines running the bot**: same account, every trade twice.
3. In Claude on the MacBook, turn off or delete the scheduled task
   `ibkr-watchlist-refresh`, and quit IB Gateway.

### B. On the desktop: if it's a Mac
1. **IB Gateway 10.52** into `~/Applications`. Log in to **paper**. Configure → API:
   enable ActiveX/socket clients, port **4002**, Read-Only API **off**, trusted IP
   127.0.0.1. Lock and Exit: daily auto-restart at about 05:30 local (after the US close).
2. **Python:** in the project folder run
   `python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`, then
   `.venv/bin/python test_connect.py` (expects `Connected: True` and the account value).
3. **Paths:** if the macOS username or folder isn't `/Users/bengyu/Claude-IBKR`, edit the
   paths in `scripts/com.bengyu.ibkr-cycle.plist` and `ibc/com.bengyu.ibc-gateway.plist`.
4. **Bot job (every minute):**
   `cp scripts/com.bengyu.ibkr-cycle.plist ~/Library/LaunchAgents/` then
   `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.bengyu.ibkr-cycle.plist`.
5. **No sleep:** `sudo pmset -a sleep 0`, and turn on automatic login so a reboot doesn't
   stop everything.
6. **Optional, recommended:** IBC, following `ibc/README.md`.
7. **Watchlist task in Claude:** enable the IBKR connector, then create a scheduled task
   `ibkr-watchlist-refresh` on weekdays at **22:40 local (winter) / 21:40 local
   (summer)** (cron `40 22 * * 1-5` in winter). Use the prompt in `docs/watchlist-refresh-task.md` (updated for the
   current strategy).
8. **Quick check:** `.venv/bin/python bot.py --symbol AAPL --check-only` runs the filters
   without trading.

### C. On the desktop: if it's Windows
The launchd and `ibc/` files don't apply; the Python code is cross-platform. Ask Claude
there for: Task Scheduler running `.venv\Scripts\python cycle.py` every minute from the
project folder, IBC's Windows release (`StartGateway.bat`) for the Gateway, and power
settings with sleep = Never. Steps B1, B2, B7 and B8 are the same.

### D. First trading day on the desktop
- By 09:50 ET: `state/watchlist.json` has today's `generated_at_et`.
- From 09:45 ET: `logs/cycle.log` shows `Phase: ...` every minute, and per-stock lines
  like `HPQ: waiting_breakout OR 29.7-32.05`.
- `logs/cycle.err.log` should **not** show `Error 10349` any more.
- After the close: every ENTRY in `state/trades_log.csv` has a matching exit with
  `price`, `commission` and `pnl_usd` filled in; `state/pending_exits.json` is empty or
  missing; IBKR shows no open positions.

## 6. Where to look

| Path | What |
|---|---|
| `docs/STRATEGY.md` | Full rules and design decisions |
| `config/strategy.json` | Strategy numbers (gap, RVOL, range cap, chase, windows) |
| `.env` | Port 4002, `PAPER_TRADING=true`, risk limits ($2,000/trade, 20% of account, 5/day, 1% risk) |
| `cycle.py` | The every-minute job |
| `src/filters.py` | Daily filters and opening-range setup |
| `src/execution.py`, `src/exits.py` | Buying with real fills; selling and exit logging |
| `src/time_gate.py` | Trading hours, holidays, early closes |
| `state/trades_log.csv` | Every entry/exit with fill prices and P&L |
| `docs/watchlist-refresh-task.md` | Prompt for the Claude scheduled task |
| `ibc/` | IB Gateway auto-login/restart (not installed) |
| `scripts/` | Bot launchd plist, `disable-this-machine.sh` |
| `backtest/` | 60-day backtest of both strategies; results and how to re-run in `backtest/README.md` |
| `docs/chat-history/` | Export of the MacBook chat |
