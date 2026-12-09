"""Entry filters from config/strategy.json, evaluated against yfinance bars.

Daily filters (which stocks are worth watching today):
  D1 price above the prior day's high
  D2 prior close above the 200-day SMA
  D3 today's gap from the prior close >= min_gap_pct
  D4 average daily range % (over the lookback window) >= min_adr_pct (added 2026-12-02
     alongside the semiconductor/memory/AI universe restriction, config D4_adr_pct)
  D5 20-day EMA > 50-day EMA (bullish trend alignment, added 2026-12-02 per user request)
  I1 current price above today's premarket-session high (added 2026-12-02 per user
     request; None/no premarket data passes by default rather than blocking entry)
  I2 current price at/above today's regular-session high so far (added 2026-12-02 per
     user request; requires a fresh intraday high, not just above the opening range)
  I3 relative volume >= 2x (apply_relative_volume, checked last because it is the
     heaviest fetch)

Entry trigger -- opening-range breakout (opening_range_setup):
  * Never trade the first 15 minutes. The opening range (OR) is the high/low of the
    9:30, 9:35 and 9:40 ET five-minute bars.
  * Breakout: a completed bar closes above the OR high -- entry-eligible immediately,
    no retest required (retest requirement removed 2026-12-01 per user request;
    opening_range_setup still tracks a later retest/failed-breakout bar for the log,
    but check_entry no longer requires reaching "retest_held" to trigger).
  * Failed: after the breakout, any completed bar closing below the OR high kills the
    setup for the day (the opening stop-run trap) -- only reachable if a cycle is slow
    to act on the breakout bar itself.
  * Entry: setup holding, price above the OR high, and not more than
    max_chase x OR height above it. Stop: OR low - 0.01.
Only completed bars are judged: a bar starting at T is complete once now >= T + 5 min.
"""
from dataclasses import dataclass
from datetime import timedelta

from src.time_gate import today_et_date_str

BAR = timedelta(minutes=5)
OR_BAR_TIMES = ("09:30", "09:35", "09:40")


@dataclass
class FilterResult:
    passed: bool
    reasons: dict


def today_rth_bars(intraday_rth_df):
    """Today's regular-session 5-minute bars, oldest first."""
    today_str = today_et_date_str()
    return intraday_rth_df[intraday_rth_df.index.strftime("%Y-%m-%d") == today_str]


def opening_range_setup(rth_today, now, retest_tolerance=0.10):
    """Walks today's completed 5-minute bars and reports the opening-range setup state.

    Returns a dict with: state ('forming' | 'waiting_breakout' | 'broken_out' |
    'retest_held' | 'failed'), or_high, or_low, or_height, and the times of the
    breakout / retest / failure bars when they happened.
    """
    times = rth_today.index.strftime("%H:%M")
    or_bars = rth_today[times.isin(OR_BAR_TIMES)]
    out = {"state": "forming", "or_high": None, "or_low": None, "or_height": None}
    or_complete = len(or_bars) == 3 and (or_bars.index[-1] + BAR) <= now
    if not or_complete:
        return out

    or_high = float(or_bars["high"].max())
    or_low = float(or_bars["low"].min())
    height = or_high - or_low
    out.update(or_high=round(or_high, 4), or_low=round(or_low, 4), or_height=round(height, 4))
    touch_level = or_high + retest_tolerance * height

    state = "waiting_breakout"
    after = rth_today[(rth_today.index > or_bars.index[-1]) & ((rth_today.index + BAR) <= now)]
    for ts, bar in after.iterrows():
        close, low = float(bar["close"]), float(bar["low"])
        hhmm = ts.strftime("%H:%M")
        if state == "waiting_breakout":
            if close > or_high:
                state, out["breakout_bar"] = "broken_out", hhmm
        elif close < or_high:
            # Back below the range after breaking out: the trap. Done for the day.
            state, out["failed_bar"] = "failed", hhmm
            break
        elif state == "broken_out" and low <= touch_level:
            state, out["retest_bar"] = "retest_held", hhmm
    out["state"] = state
    return out


def check_entry(levels, rth_today, current_price, min_gap_pct, orb_cfg, now, min_adr_pct=None,
                 premarket_high=None, require_i2=True, require_range_check=True,
                 require_chase_check=True):
    """levels: {'prior_high', 'prior_close', 'sma200', 'adr_pct'} for this symbol, or None
    if there isn't enough daily history. min_adr_pct: D4, added 2026-12-02 -- pass None to
    skip the check (keeps this usable without the field for callers/tests that don't set
    it). premarket_high: I1, added 2026-12-02 -- pass None (no premarket data, or skip the
    check) to pass by default rather than block entry on missing data. require_i2: I2,
    added 2026-12-02, disabled 2026-12-02 by default per user request -- a 60-day backtest
    found I2 (price at/above today's high-so-far, checked against the SAME bar's own high)
    cut trades from 22 to 7 and net P&L from +$428 to +$66 on the broad-universe/no-I2
    comparison, consistent with I2 being hard to satisfy on 5-minute bars in a way that
    doesn't reflect the live bot's fresh-tick current_price (see backtest/README.md and
    backtest/run_backtest_live_config.py's docstring). I2/today_hod are still computed and
    logged either way; require_i2=False just excludes I2 from the pass/fail gate.
    require_range_check (OR_range_not_too_wide, max_range_pct) and require_chase_check
    (not_chasing, max_chase) default to True (unchanged live behavior); set either False to
    exclude it from the pass/fail gate while still computing and logging its value -- same
    pattern as require_i2, added 2026-12-09 per user request to test disabling the
    opening-range-width cap and the chase-distance cap. Returns FilterResult; on success
    reasons also carries 'initial_stop' (OR low - 0.01)."""
    reasons = {}
    if not levels:
        reasons["daily_history"] = False
        return FilterResult(False, reasons)

    reasons["D1_above_prior_day_high"] = current_price > levels["prior_high"]
    reasons["D2_above_200d_sma"] = levels["prior_close"] > levels["sma200"]
    reasons["adr_pct_value"] = levels.get("adr_pct")
    reasons["D4_adr_pct"] = (
        min_adr_pct is None or (levels.get("adr_pct") is not None and levels["adr_pct"] >= min_adr_pct))
    reasons["ema20_value"] = levels.get("ema20")
    reasons["ema50_value"] = levels.get("ema50")
    reasons["D5_ema_trend"] = (
        levels.get("ema20") is not None and levels.get("ema50") is not None
        and levels["ema20"] > levels["ema50"])
    reasons["premarket_high_value"] = premarket_high
    reasons["I1_above_premarket_high"] = premarket_high is None or current_price > premarket_high

    if rth_today.empty:
        reasons["D3_gap_pct"] = False
        return FilterResult(False, reasons)
    today_open = float(rth_today.iloc[0]["open"])
    gap_pct = (today_open - levels["prior_close"]) / levels["prior_close"] * 100
    reasons["D3_gap_pct"] = gap_pct >= min_gap_pct
    reasons["gap_pct_value"] = round(gap_pct, 2)

    today_hod = float(rth_today["high"].max())
    reasons["today_hod_value"] = today_hod
    reasons["I2_above_today_hod"] = current_price >= today_hod

    orb = opening_range_setup(rth_today, now, orb_cfg.get("retest_tolerance", 0.10))
    reasons["orb"] = orb
    entry_ok = False
    if orb["state"] in ("broken_out", "retest_held") and orb["or_height"] and orb["or_height"] > 0:
        or_high, height = orb["or_high"], orb["or_height"]
        range_pct = height / or_high * 100
        reasons["or_range_pct"] = round(range_pct, 2)
        reasons["OR_range_not_too_wide"] = range_pct <= orb_cfg.get("max_range_pct", 10.0)
        reasons["above_or_high"] = current_price > or_high
        reasons["not_chasing"] = current_price <= or_high + orb_cfg.get("max_chase", 0.5) * height
        entry_ok = (reasons["above_or_high"]
                    and (reasons["OR_range_not_too_wide"] or not require_range_check)
                    and (reasons["not_chasing"] or not require_chase_check))
        reasons["initial_stop"] = round(orb["or_low"] - 0.01, 2)
    reasons["ORB_entry"] = entry_ok

    passed = all([
        reasons["D1_above_prior_day_high"],
        reasons["D2_above_200d_sma"],
        reasons["D3_gap_pct"],
        reasons["D4_adr_pct"],
        reasons["D5_ema_trend"],
        reasons["I1_above_premarket_high"],
        (reasons["I2_above_today_hod"] or not require_i2),
        entry_ok,
    ])
    return FilterResult(passed, reasons)


def apply_relative_volume(result: FilterResult, rvol, min_relative_volume: float) -> FilterResult:
    """Adds I3 to an already-computed result. Missing data (rvol None) fails the check."""
    reasons = dict(result.reasons)
    reasons["I3_relative_volume"] = rvol is not None and rvol >= min_relative_volume
    reasons["rvol_value"] = None if rvol is None else round(rvol, 2)
    return FilterResult(result.passed and reasons["I3_relative_volume"], reasons)
