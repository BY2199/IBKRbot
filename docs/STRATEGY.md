# Strategy: Trend Join Long

Adapted from humbledtrader.com's "AI Trading Bot with Claude Code and Interactive
Brokers" post. Long-only, 5-minute timeframe. All filters in `config/strategy.json`
must pass to enter.

## Choosing the strategy: `STRATEGY_MODE`

One `.env` setting, `STRATEGY_MODE`, picks which entry strategy `cycle.py` runs (read in
`src/config.py`; any other value stops the bot at startup):

| `STRATEGY_MODE` | Entry | Exits (`cycle.py` `manage_positions`) | Spec |
|---|---|---|---|
| `skip_opening_trap` (default if unset) | Opening-range breakout + retest, described in this file | +0.75R partial, breakeven at +1R, then trail | `config/strategy.json`, `src/filters.py` |
| `orb_vwap` | ORB + VWAP momentum | +1R sell half and stop to breakeven, +2R sell half the rest and stop to +1R, then exit the runner below session VWAP | `config/strategy_orb_vwap.json`, `src/filters_orb_vwap.py`, [`docs/STRATEGY_ORB_VWAP.md`](STRATEGY_ORB_VWAP.md) |
| `smart_money` | Big-money inflow bar, 4% stop (see below) | Same as `skip_opening_trap` | `config/strategy_smart_money.json`, `src/filters_smart_money.py` |

Each new position records the mode it was entered under (`strategy` in
`state/positions.json`), and `manage_positions` picks exits from that field, not from the
current setting. So switching modes mid-position keeps the open position on the exits it
was entered with. Positions saved before this field existed are treated as
`skip_opening_trap`.

All three share the watchlist, entry window, sizing, max trades/day, one entry per symbol
per day, the daily loss limit and end-of-day force-close.

**Same-day disqualify cache.** A symbol that fails a check that can't change again today
(prior close vs 200-day SMA, D5 EMA trend, ADR, today's gap, or under 200 days of history)
is written to `state/static_disqualified_cache.json`, keyed by date and mode. Later cycles
that day skip it without fetching any data. The cache clears the next day, and changing
the mode starts a fresh one.

## Entry filters

| Code | Rule | How it's checked here |
|---|---|---|
| D1 | Price above prior day's high | yfinance daily bars (`src/filters.py`) |
| D2 | Prior close above 200-day trend | IBKR screener uses **EMA(200)** as the stage-1 filter (`lastVsEMAChangeRatio200`), not SMA(200) like the original post — IBKR's screener doesn't expose a raw SMA200 filter. `cycle.py` recomputes an exact 200-day **SMA** from yfinance daily bars at entry time, so the final decision uses the real SMA; the screener's EMA filter is only a coarse first pass. |
| D3 | Gap >= 3% from prior close | Screener filter `openGapPercAbove`, re-verified exactly in `cycle.py` from yfinance bars |
| I3 | Relative volume >= 2x | Checked by the bot at entry time (`marketdata.relative_volume`): today's regular-session volume so far vs the average over the same opening stretch of the previous 20 sessions, from yfinance 5-min bars. The screener's `stVolumeVsAvg10minAbove` (current 10-min volume / 90-day average 10-min volume) is kept loose at 0.05, because it runs at 9:50 ET on premarket volume and a 2.0 threshold there would usually empty the watchlist. |

## Entry trigger: opening-range breakout + retest

Never trade the first candle: at the open, big players flood in, price spikes, runs
everyone's stops and reverses. So:

1. **Opening range (OR)** = high/low of the first 15 minutes (the 09:30, 09:35 and 09:40 ET
   5-minute bars). Nothing is traded before 09:45.
2. **Breakout:** a completed 5-minute bar closes above the OR high.
3. **Retest:** a later completed bar's low comes back to the OR high (within 10% of the OR
   height above it, or below it) **and closes at or above the OR high**: the retest held.
4. **Entry:** while the setup holds, price above the OR high and no more than 0.5 x OR
   height above it (no chasing). Entries only 09:50-11:30 ET.
5. **Failed:** after the breakout, any completed bar closing below the OR high cancels the
   setup for that stock for the day. That's the trap.
6. **Stop:** OR low - $0.01. Setups whose OR is wider than 10% of price are skipped (raised from 5% on 2026-11-27).

The daily filters D1-D3 and I3 still decide which watchlist stocks are eligible.
`cycle.py` runs **every minute** (launchd `StartInterval` 60), so an entry follows the
retest bar's close within about 1-2 minutes (yfinance data is itself ~1 minute delayed).
Daily levels are cached once per day in `state/daily_levels_cache.json`. A watchlist not
generated today is ignored.

## Universe

Instead of a hardcoded 503-ticker S&P 500 list + yfinance (the blog's approach, needed
because of a ~400 concurrent-request ceiling when scanning via TWS), this setup uses the
**IBKR Claude connector's own screener** (saved screener id `100`,
`trend_join_long_gap_scan`) to find candidates across the whole liquid US market
(NYSE/NASDAQ/AMEX/ARCA, market cap > $500M, avg volume > 500k). See
`docs/SCREENER_SCAN.md` for how the watchlist gets refreshed. This is a deliberate
deviation from the blog, not a limitation — it's a better scan, and avoids depending on
yfinance (unofficial, breaks periodically) entirely.

## Position management

- Initial stop: opening-range low - 0.01, placed as a **real IBKR stop order** (this requires
  the IB Gateway/`ib_async` path — the IBKR Claude connector cannot place stop orders at
  all, see below).
- No exit just for closing back below the range high. That rule was tried on 2026-11-27 and
  removed the same day: in the 60-day backtest it sold 40 of 57 trades and cut net P&L from
  +$534 to +$73 (`backtest/README.md`). The range-low stop handles failed breakouts.
- At +0.75R: sell `ceil(qty/3)`, move stop to `entry * 0.99`.
- At +1R: move stop to breakeven (`entry`).
- After breakeven (+1R) only: trail the stop up to `(lowest low of the last three 5-min bars - 0.01)`, never down.
- Force-close everything at 15:51 ET (12:51 ET on NYSE early-close days; no trading on NYSE holidays).
- Each symbol is bought at most once per day: no re-entry after a stop-out or exit.
- Entry price is IBKR's actual average fill (the bot waits up to 15s for it; if it isn't seen, the estimate is used and corrected next cycle). A fill at or below the initial stop is sold immediately.
- All orders are sent with `tif="DAY"` explicitly, to avoid IB Gateway warning 10349, which ib_async misreads as a cancellation.

## Alternative entry: Smart Money (4% stop)

Added 2026-12-11. Runs when `.env` sets `STRATEGY_MODE=smart_money` (the live paper bot
on the `ibkr-bot` VM has used it since 2026-12-11). Only the entry changes: watchlist,
entry window, sizing, exits, max trades/day and the daily loss limit are shared with
`skip_opening_trap`.

- **Big-money bar:** a 5-minute bar with at least 3x the average volume of that same
  time slot over the prior 14 sessions. There's no order-size data, so this volume test
  stands in for real big-order flow.
- **Entry:** prior close above the 200-day SMA, gap >= 3%, the bar that just closed is a
  big-money inflow bar (closes in the top quarter of its range, CLV >= 0.5, and above
  its open), big-money net flow since the open is positive, price above session VWAP.
- **Anti-trap checks** (added 2026-12-12): skip a signal bar with more than 10x normal
  volume (a climax bar: often a blow-off top or a big holder selling into buyers), and
  skip one that closes more than 5% above today's open (chasing). A later bar can still
  qualify. Two more checks, new high of day and a confirming next bar, were tested and
  left off; see `anti_trap_note` in the config.
- **Stop:** 4% below entry. Chosen from 13 stop rules on Sep-Oct data, then checked on
  November.

Numbers: `config/strategy_smart_money.json`. Rules: `src/filters_smart_money.py`.
Backtest: `backtest/run_backtest_smart_money.py` (calls the same rule code). Over 59 days,
with the anti-trap checks, it made 87 trades, 63.2% win rate, +$1,639, profit factor
2.41, max drawdown -$190 (without them: 118 trades, 57.6%, +$1,443, PF 1.70, -$252),
against the ORB's 24 trades, 66.7%, +$547, -$114 on the same test.

## Why IB Gateway + ib_async instead of the IBKR connector for execution

The IBKR Claude connector's `create_order_instruction` only supports `MARKET`/`LIMIT`
order types — there is no `STOP` type, and no `modify_order`/`cancel_order` tool in the
review-and-approve flow this connector runs under. That means no real protective stop
can be placed or adjusted through it; everything would be a "soft stop" requiring a
human to click a link every single cycle, with zero protection in between. `ib_async`
against IB Gateway can place and replace real stop orders directly, matching the
original blog's architecture and risk profile. The connector is still used for the
(read-only) screener, since it's strictly better than the blog's static ticker list.

## Why yfinance for price/bar data instead of IB Gateway's own feed

This paper account has no live market data subscription — IB Gateway returns error 354
("Requested market data is not subscribed... Delayed data is available") for real-time
quotes. Delayed data is 15-20 minutes stale, which defeats a 5-minute gap/momentum
strategy. yfinance gives free, ~1-minute-delayed quotes and bars, which is what the
original blog post actually uses for this exact reason. `ib_async`/IB Gateway is used
only for account NAV and order execution (placing/cancelling real orders), which don't
need a market data subscription at all.

## Known simplifications vs. the original blog post

- EMA(200) screener proxy for SMA(200) at the scan stage (corrected before any trade).
- Relative volume is time-of-day volume vs a 20-session average, not the post's 14-day daily RVOL.
- No Telegram notifications (skipped for now, can be added later).
- Exits are logged at IBKR's real fill price with commission and net P&L (`pnl_usd`, net of
  both commissions). Stop-outs are matched to the stop order's fills; an exit whose fill
  isn't seen within 15s is parked in `state/pending_exits.json` and logged by a later run.
  (src/exits.py)
