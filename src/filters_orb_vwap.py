"""Entry filters for config/strategy_orb_vwap.json -- "ORB + VWAP Momentum", a second,
UNWIRED day-trading strategy alongside the live "Skip Opening Trap" (src/filters.py).

SCAFFOLD: self-contained logic (bars in, decision out), not called from cycle.py. See
docs/STRATEGY_ORB_VWAP.md for the full spec, what it's backtested against, and what it
would still need before going live (same status as src/filters_swing.py).

Screening (daily, before the open) -- tighter versions of the live strategy's filters,
synthesized from publicly-documented momentum/gap-trading practice rather than copied
from the live config:
  V1 price between min_price_usd and max_price_usd
  V2 gap from prior close >= min_gap_pct (default 4%, vs. the live strategy's 3%)
  V3 average daily range % >= min_adr_pct (default 5%, vs. the live strategy's 4%)
  V4 relative volume >= min_relative_volume (default 5x, vs. the live strategy's 2x)
  D1 price above the prior day's high (reused from filters.py's D1 -- same rule, same
     rationale: don't buy a stock that can't even clear yesterday's high)
  D2 prior close above the 200-day SMA (reused from filters.py's D2 -- long-term trend
     filter)

Entry trigger -- two paths off the same opening range (OR = high/low of the 09:30, 09:35,
09:40 ET 5-minute bars; never traded):
  Path A, breakout-with-VWAP-confirmation: a completed bar closes above the OR high AND
    above the session VWAP as of that bar (marketdata.intraday_vwap) -- the OR breakout
    needs volume-weighted conviction behind it, not just a price poke.
  Path B, VWAP-reclaim pullback: after an earlier Path-A-eligible breakout bar (OR high
    cleared) that didn't immediately trigger (e.g. VWAP wasn't yet above the OR high),
    price pulls back toward VWAP without closing below the OR low, then a later bar
    closes back above both VWAP and the OR high -- the "buy the first pullback to VWAP"
    setup.
  Failed: any completed bar after the first OR-high clear that closes below the OR low
    cancels the setup for the day (wider than filters.py's "closes below OR high", since
    this strategy expects price to dip toward VWAP -- which sits inside the OR range on a
    tight breakout -- without that being a failure by itself).
  Entry: setup holding, price above the OR high, and not more than max_chase x OR height
    above it (same anti-chase cap style as filters.py). Entries only during
    entries_allowed (09:50-11:30 ET, matching the live strategy's window).
  Stop: OR low - 0.01 (Path A) or min(OR low, pullback bar's low) - 0.01 (Path B).

Position management (backtest/run_backtest_orb_vwap.py's simulate_exits_vwap) uses
different R-multiples and a VWAP trail instead of filters.py's 0.75R/1R/swing-low scheme
-- see docs/STRATEGY_ORB_VWAP.md.
"""
from dataclasses import dataclass

from src.marketdata import intraday_vwap

BAR_MINUTES = 5
OR_BAR_TIMES = ("09:30", "09:35", "09:40")


@dataclass
class VwapFilterResult:
    passed: bool
    reasons: dict


def vwap_entry_setup(rth_today, now, pullback_tolerance=0.05):
    """Walks today's completed 5-minute bars and reports the ORB+VWAP setup state.

    Returns a dict with: state ('forming' | 'waiting_breakout' | 'broken_out' |
    'pullback_reclaimed' | 'failed'), or_high, or_low, or_height, vwap_at_signal (the
    VWAP value as of the bar that triggers entry, once state is 'broken_out' via Path A
    or 'pullback_reclaimed' via Path B), and the stop to use.
    """
    from datetime import timedelta
    bar = timedelta(minutes=BAR_MINUTES)
    times = rth_today.index.strftime("%H:%M")
    or_bars = rth_today[times.isin(OR_BAR_TIMES)]
    out = {"state": "forming", "or_high": None, "or_low": None, "or_height": None}
    or_complete = len(or_bars) == 3 and (or_bars.index[-1] + bar) <= now
    if not or_complete:
        return out

    or_high = float(or_bars["high"].max())
    or_low = float(or_bars["low"].min())
    height = or_high - or_low
    out.update(or_high=round(or_high, 4), or_low=round(or_low, 4), or_height=round(height, 4))

    after = rth_today[(rth_today.index > or_bars.index[-1]) & ((rth_today.index + bar) <= now)]
    vwap = intraday_vwap(rth_today.loc[:after.index[-1]] if len(after) else rth_today.iloc[:0])

    state = "waiting_breakout"
    pullback_touched = False
    for ts, b in after.iterrows():
        close, low = float(b["close"]), float(b["low"])
        vw = float(vwap.loc[ts]) if ts in vwap.index else None
        hhmm = ts.strftime("%H:%M")

        if state == "waiting_breakout":
            if close > or_high:
                if vw is not None and close > vw:
                    state, out["breakout_bar"], out["vwap_at_signal"] = "broken_out", hhmm, round(vw, 4)
                    out["stop"] = round(or_low - 0.01, 2)
                else:
                    state = "broken_out_no_vwap"  # cleared OR high but VWAP didn't confirm yet
            continue

        if close < or_low:
            state, out["failed_bar"] = "failed", hhmm
            break

        if state == "broken_out_no_vwap":
            if vw is not None and low <= vw * (1 + pullback_tolerance):
                pullback_touched = True
            if pullback_touched and close > or_high and vw is not None and close > vw:
                state, out["pullback_bar"], out["vwap_at_signal"] = "pullback_reclaimed", hhmm, round(vw, 4)
                out["stop"] = round(min(or_low, low) - 0.01, 2)

    out["state"] = state if state != "broken_out_no_vwap" else "waiting_breakout"
    return out


def check_entry_vwap(levels, rth_today, current_price, cfg, now, rvol=None, require_rvol=True):
    """levels: {'prior_high', 'prior_close', 'sma200', 'adr_pct'} for this symbol (reuse
    marketdata.daily_levels), or None if there isn't enough daily history. cfg: the loaded
    config/strategy_orb_vwap.json dict. rvol: from marketdata.relative_volume (today's
    volume so far vs the lookback average); pass None to skip V4 (e.g. in a context that
    hasn't fetched it yet). Returns VwapFilterResult; on success reasons also carries
    'initial_stop'."""
    reasons = {}
    if not levels:
        reasons["daily_history"] = False
        return VwapFilterResult(False, reasons)

    filt = cfg["entry_filters"]
    reasons["V1_price_range"] = (
        filt["V1_price_range"]["min_price_usd"] <= current_price <= filt["V1_price_range"]["max_price_usd"])
    reasons["D1_above_prior_day_high"] = current_price > levels["prior_high"]
    reasons["D2_above_200d_sma"] = levels["prior_close"] > levels["sma200"]
    reasons["adr_pct_value"] = levels.get("adr_pct")
    reasons["V3_adr_pct"] = (
        levels.get("adr_pct") is not None and levels["adr_pct"] >= filt["V3_adr_pct"]["min_adr_pct"])

    if rth_today.empty:
        reasons["V2_gap_pct"] = False
        return VwapFilterResult(False, reasons)
    today_open = float(rth_today.iloc[0]["open"])
    gap_pct = (today_open - levels["prior_close"]) / levels["prior_close"] * 100
    reasons["gap_pct_value"] = round(gap_pct, 2)
    reasons["V2_gap_pct"] = gap_pct >= filt["V2_gap_pct"]["min_gap_pct"]

    reasons["rvol_value"] = None if rvol is None else round(rvol, 2)
    reasons["V4_relative_volume"] = (
        rvol is not None and rvol >= filt["V4_relative_volume"]["min_relative_volume"])

    trig = cfg["entry_trigger"]
    setup = vwap_entry_setup(rth_today, now, trig.get("pullback_tolerance", 0.05))
    reasons["setup"] = setup
    entry_ok = False
    if setup["state"] in ("broken_out", "pullback_reclaimed") and setup["or_height"] and setup["or_height"] > 0:
        or_high, height = setup["or_high"], setup["or_height"]
        range_pct = height / or_high * 100
        reasons["or_range_pct"] = round(range_pct, 2)
        reasons["OR_range_not_too_wide"] = range_pct <= trig.get("max_range_pct", 10.0)
        reasons["above_or_high"] = current_price > or_high
        reasons["not_chasing"] = current_price <= or_high + trig.get("max_chase", 1.0) * height
        entry_ok = reasons["above_or_high"] and reasons["OR_range_not_too_wide"] and reasons["not_chasing"]
        reasons["initial_stop"] = setup["stop"]
    reasons["VWAP_entry"] = entry_ok

    passed = all([
        reasons["V1_price_range"],
        reasons["D1_above_prior_day_high"],
        reasons["D2_above_200d_sma"],
        reasons["V2_gap_pct"],
        reasons["V3_adr_pct"],
        (reasons["V4_relative_volume"] or not require_rvol),
        entry_ok,
    ])
    return VwapFilterResult(passed, reasons)
