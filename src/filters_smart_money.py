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
  * anti-trap checks (added 2026-12-12, each switched on in the config): signal bar volume
    <= max_volume_multiple (no climax bars) and close <= max_above_open_pct above today's
    open (no chasing). Two more, require_new_high and confirm_bar, exist but are off --
    see the config's anti_trap_note for the backtest behind each.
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
    bars = []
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
        bars.append({"o": o, "h": h, "l": l, "c": c, "clv": clv, "big": big,
                     "vol_x": (v / avg) if avg else None})
    vwap = pv / vol if vol > 0 else None

    # Anti-trap option confirm_bar: the inflow bar must be the one BEFORE the last
    # completed bar, and the last bar must hold it (see the trap checks below).
    confirm = bool(cfg.get("confirm_bar"))
    if confirm and len(bars) < 2:
        reasons["bars_today"] = False
        return FilterResult(False, reasons)
    sig = bars[-2] if confirm else bars[-1]
    last = bars[-1]

    reasons["signal_bar_volume_x"] = None if sig["vol_x"] is None else round(sig["vol_x"], 2)
    reasons["signal_bar_clv"] = round(sig["clv"], 2)
    reasons["big_net_flow_usd"] = round(net_flow)
    reasons["vwap_value"] = None if vwap is None else round(vwap, 4)
    reasons["big_inflow_bar"] = sig["big"] and sig["clv"] >= min_clv and sig["c"] > sig["o"]
    reasons["net_inflow_positive"] = net_flow > 0
    reasons["above_vwap"] = vwap is not None and last["c"] > vwap and current_price > vwap
    checks = ["above_200d_sma", "gap_ok", "big_inflow_bar", "net_inflow_positive", "above_vwap"]

    # Anti-trap checks (added 2026-12-12), each off unless set in cfg:
    sig_i = len(bars) - (2 if confirm else 1)
    if cfg.get("require_new_high"):
        # Trap: a big bar that only bounces back under the day's earlier high runs into
        # sellers who bought higher. The signal bar must make a new high of day.
        earlier_high = max((x["h"] for x in bars[:sig_i]), default=None)
        reasons["trap_new_high"] = earlier_high is None or sig["h"] >= earlier_high
        checks.append("trap_new_high")
    if cfg.get("max_volume_multiple") is not None:
        # Trap: climax volume -- often a blow-off top or a large holder selling into buyers.
        reasons["trap_not_climax"] = sig["vol_x"] is not None and sig["vol_x"] <= cfg["max_volume_multiple"]
        checks.append("trap_not_climax")
    if cfg.get("max_above_open_pct") is not None:
        # Trap: chasing a stock that already ran far from today's open.
        above_open = (sig["c"] / bars[0]["o"] - 1) * 100
        reasons["above_open_pct_value"] = round(above_open, 2)
        reasons["trap_not_extended"] = above_open <= cfg["max_above_open_pct"]
        checks.append("trap_not_extended")
    if confirm:
        # Trap: one strong bar that reverses straight away. The next bar must keep the
        # signal bar's low and close above its midpoint.
        reasons["trap_confirmed"] = (last["l"] >= sig["l"]
                                     and last["c"] >= (sig["h"] + sig["l"]) / 2)
        checks.append("trap_confirmed")

    passed = all(reasons[k] for k in checks)
    if passed:
        reasons["initial_stop"] = round(current_price * (1 - cfg["stop_pct"] / 100) - 0.01, 2)
    return FilterResult(passed, reasons)
