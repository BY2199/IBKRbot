"""Entry rules for config/strategy_smart_money.json -- "Smart Money (4% stop)".

Added 2026-12-11 per user request as a second day-trading strategy alongside the live
opening-range breakout (src/filters.py). Selected with STRATEGY_MODE=smart_money in .env;
the default (skip_opening_trap) is unchanged. Exits, sizing, time windows and the daily loss limit are
shared with the ORB strategy (cycle.py manage_positions / force_close_all).

There is no order-size (tick) data on 5-minute bars, so "big money" is a proxy:
  * Big-money bar: volume >= big_bar_volume_multiple x the average volume of the SAME
    time-of-day bar over the prior slot_lookback_days sessions.
  * Direction: the bar's close location value, CLV = ((c-l)-(h-c))/(h-l), -1..+1.
    Big-money net flow ($) = sum over today's big bars of CLV x volume x typical price.

Entry, judged on the most recent COMPLETED bar:
  * prior close above the 200-day SMA, today's gap >= min_gap_pct
  * that bar is a big-money inflow bar: big, CLV >= min_clv, close > open
  * cumulative big-money net flow since the open > 0
  * bar close and current price above session VWAP
Initial stop: entry x (1 - stop_pct/100) - 0.01.

backtest/run_backtest_smart_money.py calls check_entry() bar by bar, so the backtest and
the live bot run the same code.
"""
from src.filters import FilterResult

BAR_MINUTES = 5


def _clv(h, l, c):
    return ((c - l) - (h - c)) / (h - l) if h > l else 0.0


def slot_avg_volumes(history_rth, today_str, lookback_days=14, min_days=5):
    """Average volume per time-of-day slot (0 = the 09:30 bar) over the prior
    `lookback_days` sessions before `today_str`. history_rth: regular-session 5-minute
    bars, any number of days. A slot's average is None when fewer than `min_days` prior
    sessions have that slot (half days, missing data)."""
    dates = history_rth.index.strftime("%Y-%m-%d")
    by_day = {d: history_rth["volume"].values[dates == d] for d in sorted(set(dates)) if d < today_str}
    prior_days = sorted(by_day, reverse=True)
    max_slots = max((len(v) for v in by_day.values()), default=0)
    out = []
    for k in range(max_slots):
        vals = [float(by_day[d][k]) for d in prior_days if len(by_day[d]) > k][:lookback_days]
        out.append(sum(vals) / len(vals) if len(vals) >= min_days and sum(vals) > 0 else None)
    return out


def check_entry(levels, rth_completed, slot_avgs, current_price, cfg):
    """levels: marketdata.daily_levels() dict (prior_close, sma200), or None.
    rth_completed: today's COMPLETED regular-session 5-minute bars, oldest first.
    slot_avgs: slot_avg_volumes() for this symbol. cfg: strategy_smart_money.json
    "entry". Returns FilterResult; on success reasons carries 'initial_stop'."""
    reasons = {}
    if not levels:
        reasons["daily_history"] = False
        return FilterResult(False, reasons)
    reasons["above_200d_sma"] = levels["prior_close"] > levels["sma200"]
    if rth_completed.empty:
        reasons["bars_today"] = False
        return FilterResult(False, reasons)

    gap = (float(rth_completed["open"].iloc[0]) / levels["prior_close"] - 1) * 100
    reasons["gap_pct_value"] = round(gap, 2)
    reasons["gap_ok"] = gap >= cfg["min_gap_pct"]

    mult, min_clv = cfg["big_bar_volume_multiple"], cfg["min_clv"]
    net_flow = pv = vol = 0.0
    last = {}
    for k, (_ts, b) in enumerate(rth_completed.iterrows()):
        o, h, l, c, v = (float(b[x]) for x in ("open", "high", "low", "close", "volume"))
        tp = (h + l + c) / 3
        pv += tp * v
        vol += v
        clv = _clv(h, l, c)
        avg = slot_avgs[k] if k < len(slot_avgs) else None
        big = avg is not None and v >= mult * avg
        if big:
            net_flow += clv * v * tp
        last = {"o": o, "c": c, "clv": clv, "big": big, "vol_x": (v / avg) if avg else None}
    vwap = pv / vol if vol > 0 else None

    reasons["signal_bar_volume_x"] = None if last["vol_x"] is None else round(last["vol_x"], 2)
    reasons["signal_bar_clv"] = round(last["clv"], 2)
    reasons["big_net_flow_usd"] = round(net_flow)
    reasons["vwap_value"] = None if vwap is None else round(vwap, 4)
    reasons["big_inflow_bar"] = last["big"] and last["clv"] >= min_clv and last["c"] > last["o"]
    reasons["net_inflow_positive"] = net_flow > 0
    reasons["above_vwap"] = vwap is not None and last["c"] > vwap and current_price > vwap

    passed = all(reasons[k] for k in ("above_200d_sma", "gap_ok", "big_inflow_bar",
                                       "net_inflow_positive", "above_vwap"))
    if passed:
        reasons["initial_stop"] = round(current_price * (1 - cfg["stop_pct"] / 100) - 0.01, 2)
    return FilterResult(passed, reasons)
