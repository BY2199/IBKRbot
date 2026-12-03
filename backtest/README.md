# Backtest: Trend Join Long vs Skip Opening Trap

Run it again any time (the data covers only yfinance's last 60 days of 5-minute bars):

```bash
.venv/bin/python3 backtest/fetch_data.py     # ~10 min; delete backtest/data/*.pkl to refresh
.venv/bin/python3 backtest/run_backtest.py   # ~15 s; writes backtest/results/
```

## How it works
- **Universe:** 3,111 US stocks from Nasdaq's public list with market cap >= $500M and
  price >= $3.
- **Daily watchlist:** rebuilt like IBKR screener 100 (gap >= 3%, above EMA(200),
  average volume > 500k), top 20 by gap. Result: 816 stock-days over 60 days
  (2026-09-02 to 2026-11-25), 517 different stocks.
- **Rules:** the bot's real rules for both strategies. Skip Opening Trap calls the live
  bot's own `src/filters.py` code. Same sizing ($10k account, 1% risk, $1,000 cap),
  max 5 trades a day, once per stock per day, same exits.
- **Costs:** $1.10 commission per order, 0.02% slippage per fill.
- **Pessimistic inside a bar:** 5-minute bars can't show the order of events inside the
  bar, so the stop is assumed to hit before any profit target.
- **Checked against reality:** on 2026-11-24 it found the same three Trend Join Long
  trades the live bot actually made (ANF, SNY, KSS), with P&L within about $3 of the real
  fills.

## Results (2026-11-27 run)

| | Trend Join Long | Skip Opening Trap, as built | Skip Opening Trap, **no failed-breakout exit** |
|---|---|---|---|
| Trades | 85 | 57 | 57 |
| Win rate | 50.6% | 28.1% | **63.2%** |
| Net P&L | +$359 | +$73 | **+$534** |
| Profit factor | 1.52 | 1.17 | **2.26** |
| Max drawdown | −$242 | −$152 | **−$105** |
| Worst losing streak | 4 | 9 | — |
| Sep / Oct / Nov | +$331 / +$177 / **−$150** | +$192 / −$16 / −$103 | **+$293 / +$93 / +$148** |
| Without the 3 best trades | +$148 | −$97 | **+$318** |

Other variants: a 5% range cap gave 36 trades and +$7 with the failed-breakout exit,
or +$127 without it. The 10% cap was better in both cases.

**What it shows:**
- **The failed-breakout exit hurts.** 40 of 57 trades were sold by it, for −$412 in
  total. Breakouts that dip back under the range high usually recover. Without the exit,
  16 trades reached breakeven or trailing stops for +$664.
- **Trend Join Long is essentially "buy a breakout and hold to the close".** Its stop
  (today's low − 1%) is so far away that 78 of 85 trades ended at the 15:51 sell. It made
  money in Sep–Oct and lost in Nov.
- **Skip Opening Trap without the exit** made money in all three months, and is still
  +$318 without its three best trades.

## Limits — read before trusting these numbers
- **Small sample:** 60 days, one market period, 57–85 trades per strategy.
- **Tuned on the same data:** the variants were compared on the same 60 days they're
  judged on. The no-exit version's lead could partly be luck, so confirm it with live
  paper results.
- **Approximate watchlist:** the real IBKR screener also ranks by 10-minute relative
  volume, and the universe uses today's market caps.
- **5-minute bars:** entries are assumed at the signal bar's close; the live bot checks
  every minute on ~1-minute-delayed data.
- **Free data:** yfinance can have gaps or bad bars.

## Re-run with a $2,000 per-trade cap (2026-11-27, now the live setting)

The tables above used a $1,000 cap. The engine now uses $2,000 (`MAX_POS_USD`), the
same as the live `.env`. The 1% risk limit (~$100) still applies.

| | Trend Join Long | **Skip Opening Trap (live)** | + failed-breakout exit |
|---|---|---|---|
| Trades | 85 | 57 | 57 |
| Win rate | 52.9% | **63.2%** | 28.1% |
| Net P&L | +$530 | **+$965** | +$240 |
| Profit factor | 1.57 | **2.42** | 1.37 |
| Max drawdown | −$300 | **−$182** | −$195 |

## Final live config as of 2026-12-02: broad universe, D1-D5 + I1 + I3, I2 disabled, max 5 trades/day

Run via `backtest/run_backtest_broad_universe_live_filters.py --no-i2`. Same 59-day window
(2026-09-03 to 2026-11-25), same sizing/costs as above. Universe: the broad-market gap scan
(gap>=3%, mkt cap>$500M, avg vol>50k shares, price>200d EMA, top 20/day, 512 symbols) union
the 11 fixed includes (SOXL, COHR, SPCX, ANT, QBTS, FORM, IONQ, RGTI, QUBT, IREN, WULF) every
day. Filters: D1 (prior-day high), D2 (200d SMA), D3 (gap>=3%), D4 (ADR>=4%, 20-day), D5
(EMA20>EMA50), I1 (above premarket high), I3 (RVOL>=2.0x, 14-day lookback). I2 (today's
high-so-far) is computed and logged but not gating -- see below.

History: max trades/day was lowered from 5 to 3 earlier the same day, backtested at 3 (22
trades, +$427.70, 63.6% win rate, PF 2.46 -- see the trades/summary CSVs with the
`_no_i2` suffix saved at that point), then raised back to 5 after that backtest showed the
3-cap was skipping real signals (6 qualifying candidates on 2026-09-14, only 3 tradeable).
Numbers below are at the current live setting, max 5/day.

| Metric | Value |
|---|---|
| Trades | 24 |
| Win rate | 66.7% |
| Net P&L | **+$546.72** |
| Avg win / avg loss | +$52.51 / −$36.69 |
| Profit factor | 2.86 |
| Max drawdown | −$114.20 (unchanged -- the extra trades didn't add to the worst drawdown) |
| Worst losing streak | 2 |
| Commissions | $63.80 |
| Sep / Oct / Nov | +$553.54 (11 trades) / −$50.61 (8 trades) / +$43.79 (5 trades) |
| Without the 3 best trades (XERS +$79.39, FSLY +$77.70, CRWD +$77.02) | +$312.61 |
| Days hitting the 5-trade cap | 1 (2026-09-14: CRWD/OKTA/PANW/FTNT/RBRK -- a 6th signal, SAIL at 10:35, was still skipped) |
| Exit reasons | 14 end_of_day, 9 stop_breakeven_or_trail, 1 stop_initial |

At max 3/day, FTNT (+$45.33) and RBRK (+$73.69) were the two signals the cap cut on
2026-09-14 -- both would have been winners, which is why net P&L jumped from +$427.70 to
+$546.72. That's specific to this one day in this one 59-day sample, not a general
"raising the cap always helps" result -- the cap still binds on this same day (SAIL, the
6th signal, is still skipped at 5), so a busier universe or a longer sample could easily
show the cap costing trades on the downside too.

**Why I2 is disabled:** added 2026-12-02, then disabled the same day after this comparison --
WITH I2 the same universe/filters produced only 7 trades (+$66, 42.9% win rate, PF 1.68) at
the 3-trade cap. I2 requires current_price >= today's high-so-far, but on 5-minute bars
"current_price" is the signal bar's own close, compared against a window that includes that
same bar's own high -- so it almost always fails (only 2.3% of opening-range breakouts passed
it, measured on the 21-symbol AI-universe variant) unless a bar closes exactly at its high.
Live, current_price is a fresh ~1-minute-delayed quote fetched after the bar completes, which
can clear that bar's high if price kept running -- a real continuation check, not a
near-impossible one. Treat the numbers above as closer to (but still likely a slight
undercount of) what the live bot would actually do; src/filters.check_entry()'s `require_i2`
param still computes and logs I2 every cycle for visibility even though it's excluded from
the pass/fail gate.

**Limits specific to this universe-widening test**, beyond the ones above:
- Trades concentrate in September (11 of 24); October was flat-to-slightly-negative and
  November had only 5 trades in the available data (window ends 2026-11-25) -- too short a
  tail to say much about a typical November.
- Only one day in this 59-day sample ever had more than 3 qualifying signals, so this
  sample can't really distinguish "cap=5" from "cap=10" -- it only tells us cap=3 was
  clearly too tight at least once.

## Resized for a $5,000 account (2026-12-02)

The real IBKR paper account (DUR367846) is at $5,464.75 net liquidation / $5,000 total cash,
not the $10,000 this backtest and the live `.env` had assumed. `.env` was updated:
`PORTFOLIO_VALUE_USD` 10000->5000, `MAX_TRADE_SIZE_USD` 2000->1000 (still 20% of NAV, same
ratio as before), `MAX_TRADES_PER_DAY` 5->3. `MAX_RISK_PER_TRADE_PCT` (1.0%) and
`MAX_POSITION_PCT_OF_NAV` (20%) are unchanged -- both are percentages of live NAV pulled from
IBKR at trade time (`cycle.py`'s `nav = ib.accountSummary()... NetLiquidation`), so per-trade
risk ($50 instead of $100) already auto-scaled correctly without any code change; only the
trades/day count needed a manual judgment call, since it's a fixed number, not a percentage.

Re-ran `run_backtest_broad_universe_live_filters.py --no-i2` with `NAV=5000, MAX_POS_USD=1000`
(same 59-day window, same universe, same filters, cap=3):

| Metric | $10k NAV / cap=3 (earlier) | $5k NAV / cap=3 (current) |
|---|---|---|
| Trades | 22 | 22 |
| Win rate | 63.6% | 59.1% |
| Net P&L | +$427.70 | +$179.29 |
| Profit factor | 2.46 | 2.27 |
| Max drawdown | n/a (not isolated separately) | -$51.85 |
| Worst losing streak | n/a | 4 |
| Commissions | n/a | $57.20 |

Same 22 trades (same signals qualify regardless of account size), but net P&L is less than
half of the $10k version (not a clean 2x scale-down) and win rate dropped a few points --
the fixed $1.10/order commission doesn't shrink with the account, so on a smaller position
size it eats a bigger share of each trade's dollar P&L, and a few marginal near-breakeven
trades flip from small wins to small losses once that fixed cost is netted against a smaller
share count. Profit factor (2.27) and the day-trading math still hold up at this size, but
the margin for error is thinner -- this account can't absorb a long flat/choppy stretch as
comfortably as the $10k backtest numbers imply. CSVs: `trades_broad_universe_5k_no_i2.csv`,
`summary_broad_universe_5k_no_i2.csv`.

## Final: $5,000 NAV, $2,000/trade cap, max 2 trades/day (2026-12-02)

Same session, user then asked for `MAX_TRADES_PER_DAY=2` and a $2,000 per-position cap
explicitly. Note: `sizing.size_position()` caps each position at
`min(MAX_TRADE_SIZE_USD, nav * MAX_POSITION_PCT_OF_NAV/100)` -- at the prior
`MAX_POSITION_PCT_OF_NAV=20%`, $2,000 would have been silently clamped to $1,000 (20% of
$5,000), so `MAX_POSITION_PCT_OF_NAV` was raised to 40% to let the $2,000 figure actually
apply. Two trades at the full cap now deploys 80% of NAV with no cash buffer -- not a hard
capital ceiling since this is confirmed a margin account (BuyingPower $36,431.64 vs NetLiq
$5,464.75), but a real increase in per-day concentration risk versus the $1,000/trade
setting.

Re-ran with `NAV=5000, MAX_POS_USD=2000`, `MAX_TRADES_PER_DAY=2` (same 59-day window,
universe, filters, I2 excluded):

| Metric | $5k / $1k cap / max 3 | $5k / $2k cap / max 2 (current) |
|---|---|---|
| Trades | 22 | 20 |
| Win rate | 59.1% | 65.0% |
| Net P&L | +$179.29 | +$176.12 |
| Profit factor | 2.27 | 2.14 |
| Max drawdown | -$51.85 | -$62.60 |
| Worst losing streak | 4 | 2 |
| Commissions | $57.20 | $51.70 |

Net P&L is essentially flat despite fewer trades (20 vs 22) -- the bigger per-trade size
(up to $2,000 vs $1,000) offsets the lower trade count, since risk-based sizing (1% of NAV)
is unchanged and most of these trades were capped by the dollar cap, not the risk formula.
Win rate improved (fewer, better-timed trades since only the first 2 signals/day are taken)
but max drawdown is worse in dollar terms -- larger positions mean larger swings per trade.
Worst losing streak dropped to 2, consistent with fewer trades overall. CSVs:
`trades_broad_universe_5k_2trade_2k_no_i2.csv`, `summary_broad_universe_5k_2trade_2k_no_i2.csv`.

## Swing mode backtest (2026-12-03): no force-close, daily-bar trailing

Backtests the SWING_MODE change added to `cycle.py` on 2026-12-03 (`backtest/run_backtest_swing.py`):
same universe, same D1-D5/I1-I3 filters, same ORB entry, same partial-at-+0.75R /
breakeven-at-+1R -- but no end-of-day force-close, and once breakeven is reached the
trailing stop uses the last 3 **completed daily bars'** low (recomputed once per calendar
day) instead of 5-minute bars, exactly matching `cycle.py`'s new `_trailing_swing_low()`.
A position can now span many days; the script is a day-by-day event loop (not an
independent per-day pass) so a symbol already held is skipped for new entries, same as
`cycle.py`'s `if symbol in positions: continue`.

Ran both sides at the real current live sizing ($5,000 NAV, 1.3% risk/trade -- raised from
1.0% the same day, $2,000/trade cap, max 2 trades/day, no I2) over the same 59-day/20-signal
window as every other broad-universe comparison above:

| | Day-trading (force-close) | Swing (no force-close) |
|---|---|---|
| Net P&L | +$230.32 | **+$340.45** |
| Win rate | 65.0% | 70.0% |
| Profit factor | 2.18 | 1.88 |
| Max drawdown | -$71.86 | **-$181.32** |
| Worst losing streak | 2 | **4** |
| Avg holding | same day | 6.0 days (max 21) |

**Important caveat before reading swing as "better": 2 of the 20 trades (XERS +$234.60/+3.63R
over 21 days, ANF +$29.31/+0.57R over 3 days) were still open when the 60-day intraday data
ran out, and are marked-to-market at the last available price, not a real exit
("end_of_data" in exit_reasons -- see `run_backtest_swing.py`'s docstring).** Excluding those
two unresolved trades, swing's **completed-trade net P&L is only +$76.54** (win rate 66.7%,
profit factor 1.20) -- worse than day-trading's +$230.32, not better. Nearly all of swing's
apparent edge in the headline numbers comes from one single huge still-running winner
(XERS) that the data window happens to cut off mid-trade; a few more or fewer days of data
could swing this either way.

The more reliable signal is in `exit_reasons`: day-trading had 13/20 positions flattened by
the 15:51 ET force-close (most never even reached a stop event) vs. only 1 `stop_initial`.
Swing let those same positions keep running -- and 6/20 came back down and hit the **full
initial stop** later (`stop_initial`) instead of being safely flattened at whatever profit
or small loss they were sitting on intraday. That is the real mechanism behind swing's worse
drawdown (-$181 vs -$72) and longer losing streak (4 vs 2): removing the force-close doesn't
just let winners run longer, it also lets some would-be-breakeven-or-small-profit day trades
turn into full-risk losses days later. Net: on this 59-day sample, swing mode's extra upside
is concentrated in a small number of outsized winners (including one still unresolved) while
its downside (drawdown, losing streaks) is consistently worse across the board. Not a clear
win either way -- worth monitoring live rather than treating as validated. CSVs:
`trades_swing_5k_live.csv`, `summary_swing_5k_live.csv`,
`trades_broad_universe_5k_2trade_2k_1.3pct_no_i2.csv` (day-trading side, re-run at the same
1.3% risk for a fair comparison).
