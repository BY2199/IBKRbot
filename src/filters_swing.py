"""Entry filters for config/strategy_swing.json -- the swing-hold counterpart to filters.py.

SCAFFOLD: this module is self-contained logic (data in, decision out) but is NOT called
from cycle.py yet. See README_swing.md for what's still needed before this can place real
orders.

Unlike filters.py's opening-range breakout (which judges 5-minute intraday bars and must
finish its decision before the same day's force-close), everything here works off daily
bars only, because a swing entry is only evaluated once per day, after the close, on a
daily bar that has actually finished forming.
"""
from dataclasses import dataclass


@dataclass
class SwingFilterResult:
    passed: bool
    reasons: dict


def average_daily_range_pct(daily_df, lookback_days=20):
    """S1: mean of (high - low) / close * 100 over the most recent `lookback_days`
    *completed* daily bars (today's bar, if present and still forming, is excluded by the
    caller passing only bars up to and including the last completed session).
    Returns None if there isn't enough history."""
    if len(daily_df) < lookback_days:
        return None
    window = daily_df.tail(lookback_days)
    daily_range_pct = (window["high"] - window["low"]) / window["close"] * 100
    return float(daily_range_pct.mean())


def daily_relative_volume(daily_df, lookback_days=20):
    """S3: most recent completed day's volume vs the average volume of the
    `lookback_days` prior sessions (not counting that day itself).
    Returns None if there isn't enough history."""
    if len(daily_df) < lookback_days + 1:
        return None
    today_volume = float(daily_df["volume"].iloc[-1])
    prior = daily_df["volume"].iloc[-(lookback_days + 1):-1]
    avg_volume = float(prior.mean())
    if avg_volume <= 0:
        return None
    return today_volume / avg_volume


def daily_breakout_setup(daily_df, lookback_days=20):
    """Entry trigger: does the most recent completed daily bar close above the high of the
    `lookback_days` sessions before it? Returns a dict with state ('insufficient_history',
    'no_breakout', or 'breakout'), breakout_level (the N-day high it broke), and the
    initial stop (min low of the breakout bar and the 2 bars before it, minus a buffer)."""
    out = {"state": "insufficient_history", "breakout_level": None, "initial_stop": None}
    if len(daily_df) < lookback_days + 1:
        return out

    prior = daily_df.iloc[-(lookback_days + 1):-1]
    breakout_bar = daily_df.iloc[-1]
    breakout_level = float(prior["high"].max())
    out["breakout_level"] = round(breakout_level, 4)

    if float(breakout_bar["close"]) <= breakout_level:
        out["state"] = "no_breakout"
        return out

    out["state"] = "breakout"
    stop_window = daily_df.iloc[-3:]  # breakout bar + 2 before it
    raw_stop = float(stop_window["low"].min())
    out["initial_stop"] = round(raw_stop * 0.995, 2)  # 0.5% buffer below the swing low
    return out


def check_entry_swing(daily_df, swing_cfg, catalyst=None):
    """daily_df: daily OHLCV with the most recent row being the last *completed* session
    (today's still-forming bar must not be included -- call this after the close).
    swing_cfg: config/strategy_swing.json, already loaded.
    catalyst: optional string, informational only (S4, never gates entry).
    Returns SwingFilterResult; on success reasons also carries 'initial_stop' and
    'breakout_level'."""
    reasons = {}
    entry_filters = swing_cfg["entry_filters"]
    trigger_cfg = swing_cfg["entry_trigger"]

    if len(daily_df) < 2:
        reasons["daily_history"] = False
        return SwingFilterResult(False, reasons)

    prior_close = float(daily_df["close"].iloc[-2])
    today_open = float(daily_df["open"].iloc[-1])
    gap_pct = (today_open - prior_close) / prior_close * 100
    reasons["gap_pct_value"] = round(gap_pct, 2)
    reasons["S2_gap_pct"] = gap_pct >= entry_filters["S2_gap_pct"]["min_gap_pct"]

    adr_pct = average_daily_range_pct(daily_df.iloc[:-1], entry_filters["S1_adr_pct"]["lookback_days"])
    reasons["adr_pct_value"] = None if adr_pct is None else round(adr_pct, 2)
    reasons["S1_adr_pct"] = adr_pct is not None and adr_pct >= entry_filters["S1_adr_pct"]["min_adr_pct"]

    rvol = daily_relative_volume(daily_df, entry_filters["S3_relative_volume"]["lookback_days"])
    reasons["rvol_value"] = None if rvol is None else round(rvol, 2)
    reasons["S3_relative_volume"] = (
        rvol is not None and rvol >= entry_filters["S3_relative_volume"]["min_relative_volume"])

    breakout = daily_breakout_setup(daily_df, trigger_cfg["breakout_lookback_days"])
    reasons["breakout"] = breakout
    entry_ok = False
    if breakout["state"] == "breakout":
        current_price = float(daily_df["close"].iloc[-1])
        max_chase = trigger_cfg.get("max_chase", 1.0)
        breakout_level = breakout["breakout_level"]
        chase_room = max_chase * (breakout_level - breakout["initial_stop"])
        reasons["not_chasing"] = current_price <= breakout_level + chase_room
        entry_ok = reasons["not_chasing"]
        reasons["initial_stop"] = breakout["initial_stop"]
        reasons["breakout_level"] = breakout_level
    reasons["entry_trigger_ok"] = entry_ok

    reasons["catalyst"] = catalyst  # informational only -- never part of `passed`

    passed = all([
        reasons["S1_adr_pct"],
        reasons["S2_gap_pct"],
        reasons["S3_relative_volume"],
        entry_ok,
    ])
    return SwingFilterResult(passed, reasons)
