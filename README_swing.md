# Swing strategy scaffold (not live)

Added 2026-12-02 per request to go from day trading to swing trading, scaffolded as a
separate strategy rather than modifying the live `trend_join_long` (ORB) day-trading setup.

## What exists
- **IBKR saved screener id 101**, `ai_ecosystem_universe`: IBKR's "Artificial Intelligence"
  investment theme (widened 2026-12-02 from the narrower Technology|Semiconductors industry
  code), market cap > $5B, 90-day avg $ volume > $5B. Previewed live on 2026-12-02: NVDA, MU,
  TSLA, META, AMD, MSFT, AMZN, GOOGL, AVGO, INTC. SOXL, COHR, SPCX (SpaceX) and ANT (Anthropic)
  are added by hand on top of this (see `config/strategy_swing.json` `universe.always_include`)
  -- SOXL because it's an ETF, COHR because its own $ volume doesn't clear the $5B bar, and
  SPCX/ANT because they're both too recently IPO'd to show up in the screener's usual metrics
  (correction: both ARE real, publicly tradable stocks -- SpaceX IPO'd ~June 2026, Anthropic
  ~Nov 19 2026 -- not private as I first (wrongly) told the user). SPCX/ANT are also currently
  blocked by the 200-day-history requirement either strategy's D2/ADR filters need; see
  strategy.json's `recent_ipo_caveat`. Also added 2026-12-02: QBTS/IONQ/RGTI/QUBT (quantum
  computing) and IREN/WULF (bitcoin miners pivoted to AI data center hosting), all with full
  history already. FORM (FormFactor Inc) was requested as a "quantum stock" but is actually
  semiconductor test equipment -- flagged to the user, kept in the list regardless.
  **Note:** this same screener was repurposed on 2026-12-02 for the live
  day-trading strategy's own universe restriction (`config/strategy.json`) -- it's shared
  between both, not swing-exclusive despite the project ID name.
- **`config/strategy_swing.json`**: full rule set -- ADR% > 4, gap > 3%, daily RVOL > 2.0x,
  20-day breakout trigger, GTC stops, no force-close, max 3 concurrent positions. Every
  numeric threshold is a starting point, not backtested.
- **`src/filters_swing.py`**: working, testable filter logic (ADR%, daily relative volume,
  N-day breakout + stop calc, `check_entry_swing()`) built off daily bars via the existing
  `marketdata.daily_bars()`.

## What's NOT done -- required before this can place a single real order
1. **`src/ibkr.py`'s `place_protective_stop()` hardcodes `tif="DAY"`.** A swing position held
   overnight with a DAY stop would be unprotected the moment the order expires. Needs a `tif`
   parameter, defaulted to `"DAY"` for the existing day strategy and set to `"GTC"` for swing.
2. **No swing execution loop.** `cycle.py` is entirely built around the day-trading phases
   (`entries_allowed` 09:50-11:30, `force_close` 15:51-16:00). Swing needs its own entry point
   that runs once near/after the close, reads `config/strategy_swing.json`, and must never call
   `force_close_all()` on swing positions.
3. **Separate state.** Swing positions must not share `state/open_positions.json` /
   `state/watchlist.json` with the day strategy, or the two will corrupt each other's book-keeping
   (`manage_positions()` assumes every tracked symbol is a same-day ORB trade). Needs its own
   `state/open_positions_swing.json`, `state/watchlist_swing.json`, and its own trade-count /
   re-entry bookkeeping (symbol-level "position open or not", not "entered today").
4. **No exit signal beyond the stop.** The config documents trailing + breakeven but there's no
   defined rule yet for exiting a breakout that stalls without ever hitting the stop (e.g. a max
   holding period, or a close back below a moving average).
5. **No launchd schedule for it.** Would need its own `com.bengyu.ibkr-cycle-swing.plist` (e.g.
   once daily after the close), separate from the existing 60-second day-trading job.
6. **Not backtested.** ADR 4%, RVOL 2.0x, 20-day breakout lookback, and the 1.0 max_chase are all
   placeholders carried over by analogy from the day strategy, not validated against this
   universe's own history the way the day strategy's RVOL/no-retest changes were.

Ping me when ready to wire this up -- items 1-3 are the ones that would actually put money at
risk if skipped.
