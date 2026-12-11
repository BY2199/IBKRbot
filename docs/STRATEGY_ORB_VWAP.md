# Strategy: ORB + VWAP Momentum

Status: **wired into `cycle.py`, selectable via `STRATEGY_MODE=orb_vwap` in `.env`**
(2026-12-09, per user request, after the backtest results below). `STRATEGY_MODE` defaults
to `skip_opening_trap` (the original live strategy) if unset, so this is opt-in, not a
replacement — see "Activating this on the live bot" below for how to actually switch it
on. This is a second day-trading strategy, synthesized from publicly-documented
momentum/gap-trading practice (opening-range breakout, VWAP as the volume-weighted
confirmation/trailing reference, scaled profit-taking) rather than adapted from
"Skip Opening Trap".

Files: [`config/strategy_orb_vwap.json`](../config/strategy_orb_vwap.json) (the spec, in
the same schema style as `config/strategy.json`), [`src/filters_orb_vwap.py`](../src/filters_orb_vwap.py)
(entry logic), `src/marketdata.intraday_vwap` (the one new data primitive this needed —
pure computation on bars already fetched, no new data source), and
[`backtest/run_backtest_orb_vwap.py`](../backtest/run_backtest_orb_vwap.py) (the backtest).

## Screening filters (daily watchlist)

| Code | Rule | Current | vs. live strategy |
|---|---|---|---|
| V1 | Price between min/max | $2–$200 | live has no upper bound |
| V2 | Gap from prior close | ≥ 4% | live: ≥ 3% (D3) |
| V3 | Average Daily Range % | ≥ 4% (lowered from 5.0 on 2026-12-09 per user request) | live: ≥ 4% (D4) — **now equal** |
| V4 | Relative volume (time-of-day vs. 20-day average) | ≥ 3x (lowered from 5.0 on 2026-12-09 per user request) | live: ≥ 2x (I3) — still the main differentiator, just less extreme |
| D1 | Price above prior day's high | — | identical to live's D1 |
| D2 | Prior close above 200-day SMA | — | identical to live's D2 |

See "Backtest results" below for how trade count/quality traded off between the original
5%/5x and this 4%/3x setting on the same broad-universe data.

V1–V4 are a mechanical proxy for "this stock has a real catalyst behind it today" (big
gap + wide range + heavy volume), reusing the same `marketdata.daily_levels` /
`marketdata.relative_volume` functions the live strategy already calls, just at tighter
thresholds. **Not implemented**: a float-shares filter and a news/catalyst check, both
standard in momentum-trading writeups — yfinance doesn't expose float, and there's no news
feed wired into this bot. Worth checking `get_screener_capabilities` (IBKR connector) for a
float field before adding one; until then V1–V4 are the stand-in, same stance the live
strategy already takes for its own filters.

## Entry trigger: ORB breakout + VWAP confirmation (two paths)

Opening range (OR) = high/low of the 09:30/09:35/09:40 ET 5-minute bars. Never traded.

- **Path A — breakout with VWAP confirmation**: a completed bar closes above the OR high
  *and* above the session VWAP as of that bar. The breakout needs volume-weighted
  conviction behind it, not just a price poke through a level.
- **Path B — VWAP-reclaim pullback**: if a bar clears the OR high before VWAP has caught
  up to it, and a later bar's low touches within 5% of VWAP without the close falling
  below the OR low, then a later bar closing back above both the OR high and VWAP
  triggers entry — the classic "buy the first pullback to VWAP in an uptrend" setup.
- **Failed**: any completed bar after the first OR-high clear that closes below the OR
  low cancels the setup for the day.
- **Entry**: price above the OR high, not more than 1.0x OR height above it (anti-chase
  cap, same style as the live strategy's `max_chase`). Only 09:50–11:30 ET.
- **Stop**: OR low − $0.01 (Path A), or `min(OR low, pullback bar's low) − $0.01` (Path B).

## Exits (position management)

Different R-multiples and trailing reference than the live strategy, by design (so the
backtest comparison is actually testing something different, not just a relabeled copy):

| Trigger | Action |
|---|---|
| +1R | Sell `ceil(qty/2)`, move stop to breakeven |
| +2R | Sell `ceil(remaining/2)` more (~1/4 of original size), move stop to entry + 1R |
| After +2R | Trail the stop up to `VWAP − $0.01` each bar (never down); a bar closing **below VWAP** exits the runner immediately regardless of the stop level |
| 15:51 ET | Force-close everything (same time gate as the live strategy) |

VWAP is used as the trailing/exit reference instead of the live strategy's fixed 3-bar
swing low, because VWAP is the level institutional/algo flow actually trades around
intraday — a close below it on a momentum name is a standard "the move is over" signal.

## Backtest results (60 days, 2026-09-15 to 2026-12-08)

Run with:
```bash
python3 backtest/fetch_data.py   # whole-market scan: mkt cap>=$500M, price>=$3 (~3,100 stocks,
                                  # narrowed to ~525 symbols with a qualifying gap day)
python3 backtest/run_backtest_orb_vwap.py                   # small fixed 21-symbol universe
python3 backtest/run_backtest_orb_vwap.py --broad            # full gap-day candidate universe
python3 backtest/run_backtest_orb_vwap.py --broad --no-rvol  # broad, V4 (RVOL) excluded from the gate
```

### Small fixed universe (sanity check only)

Against the same small 21-symbol universe `run_backtest_live_config.py` uses (`SOXL,
COHR, SPCX, ANT, QBTS, FORM, IONQ, RGTI, QUBT, IREN, WULF, NVDA, MU, TSLA, META, AMD,
MSFT, AMZN, GOOGL, AVGO, INTC`): with V4 enforced (≥5x RVOL), **0 trades** in 60 days —
the compound filter never lined up on these 21 names in this window (debug
instrumentation confirmed the entry logic itself fires routinely — 3,915/22,799
bar-checks — and RVOL≥5x is the binding constraint, true on only 126/22,799). With
`--no-rvol`, 3 trades (all SOXL), net −$12.42. This universe is too small to mean
anything either way; it only confirmed the mechanics run correctly before spending the
time on the full-market fetch below.

### Broad universe (the real comparison)

`backtest/fetch_data.py`'s full scan: 3,104 stocks (mkt cap ≥ $500M, price ≥ $3) →
525 symbols with at least one qualifying gap day (≥3%, price > EMA200, avg vol > 500k,
top 20/day by gap) over the 60-day window — the same candidate set
`run_backtest_broad_universe_live_filters.py` uses for the live strategy's own
broad-universe comparison, capped at the live strategy's current 3 trades/day for both
strategies so sizing/risk budget is comparable.

Three ORB+VWAP threshold settings, same data, same window:

| | ADR≥5% / RVOL≥5x (original) | **ADR≥4% / RVOL≥3x (current)** | ADR≥4%, no RVOL gate | Skip Opening Trap (live, broad) |
|---|---|---|---|---|
| Trades | 9 | **34** | 74 | 5 |
| Win rate | 44.4% | **58.8%** | 47.3% | 40.0% |
| Net P&L | +$124.88 | **+$402.65** | +$277.24 | +$59.56 |
| Avg R | −0.05 | **+0.09** | +0.01 | +0.22 |
| Profit factor | **2.21** | 1.57 | 1.16 | 1.64 |
| Max drawdown | **−$60.25** | −$355.57 | −$479.04 | −$92.44 |
| Worst losing streak | 4 | 5 | 6 | 3 |

(Full trade-by-trade detail in `backtest/results/trades_orb_vwap_broad*.csv` and
`backtest/results/trades_broad_universe_live_filters_for_orb_vwap_comparison.csv`.)

**Reading this honestly**: loosening V3/V4 from 5%/5x to 4%/3x (per user request,
2026-12-09, now the live default above) roughly quadrupled trade count (9→34), raised
the win rate markedly (44.4%→58.8%) and more than tripled net P&L (+$125→+$403) — but
profit factor fell (2.21→1.57) and max drawdown nearly 6x'd (−$60→−$356). That's a real
trade-off, not a free lunch: more trades at a lower per-trade edge, bigger $ swings,
bigger absolute dollars. Dropping the RVOL gate entirely (ADR≥4%, no RVOL floor) pushes
further in the same direction: most trades of the four (74), but profit factor near
breakeven (1.16) and the worst drawdown (−$479). So the ordering by profit
factor/drawdown quality is 5%/5x > 4%/3x > no-RVOL, while the ordering by net $ and win
rate is the reverse — which setting is "better" depends on whether a trade-off toward
more trades and bigger absolute P&L is wanted at the cost of a deeper drawdown, not just
which number looks bigger. This is the same "tighter filter = fewer but higher-quality
trades" pattern the live strategy's own backtests found when tuning I3/I2 (see
`config/strategy.json`'s change history). Avg R near zero/slightly negative while net
P&L is positive reflects the scaled-exit structure: many trades end flat-to-small-loss at
end-of-day after being trimmed at +1R/+2R, while a smaller number that run further carry
the net result.

**Bottom line**: still a correctly-implemented, backtestable spec with genuinely
informative (and reproducible) threshold trade-offs — not yet validated enough to trade
real money. Before that: a longer window than 60 days (yfinance's 5-minute-bar limit),
ideally an out-of-sample period, the way `backtest/README.md` documents for "Skip Opening
Trap" before each threshold change actually made it to the live config. A finer parameter
sweep (e.g. RVOL∈{2,3,4,5}x × ADR∈{3,4,5}%) on this same broad data, specifically scored
on drawdown relative to this account's $5,000 size rather than raw net P&L, would be the
natural next step if this is worth pursuing further.

## Activating this on the live bot

Set `STRATEGY_MODE=orb_vwap` in `.env` (default, if unset, is `skip_opening_trap` — no
behavior change). `cycle.py` reads this once at import time via `src/config.py`'s
`STRATEGY_MODE`, and both `look_for_entries()` and `manage_positions()` branch on it:

- **Entries**: uses `src/filters_orb_vwap.check_entry_vwap` against the same
  `state/watchlist.json` candidates (screener 100's broad gap scan isn't ORB+VWAP-aware —
  V1–V4 are still just applied in Python, same pattern the live strategy already uses for
  I3; see the `universe` note in `config/strategy_orb_vwap.json`).
- **Exits**: a per-position `strategy` field (`"orb_vwap"` or `"skip_opening_trap"`, set
  at entry) picks the right exit rules in `manage_positions()`, so a position opened
  before a mode switch keeps following the rules it was opened under rather than suddenly
  switching mid-trade. The VWAP trail/exit (`_session_vwap` in `cycle.py`) checks the live
  tick price against VWAP-so-far every cycle, not only on a completed bar's close — a
  deliberate simplification vs. the backtest's bar-close-only check, the same kind of
  live/backtest gap already documented for I2 in `docs/STRATEGY.md`.
- Covered by mocked logic-path tests (entry, +1R partial, +2R partial, VWAP momentum-loss
  exit, and a regression check that `skip_opening_trap` is unaffected) before this was
  activated — not a live-market test. The very first real signal under this mode is still
  the actual first test of the live wiring.

`bot.py` (the manual single-symbol check/entry tool) was **not** updated — it still only
knows `skip_opening_trap`'s filters. It's a manual utility, not part of the automated
`cycle.py` loop that runs on a schedule.
