#!/usr/bin/env python3
"""Backtests "Smart Money (4% stop)" (config/strategy_smart_money.json) over the same days,
watchlist, sizing, exits, costs and max 3 trades/day as
run_backtest_broad_universe_live_filters.py, so the two results compare directly.

Entries call the live bot's own src/filters_smart_money.check_entry() at every completed
5-minute bar inside the live entry window (09:50 to time_gate.ENTRIES_CUTOFF), with
slot-average volumes from slot_avg_volumes() -- the same code cycle.py runs. Entry price =
the signal bar's close plus slippage (the live bot uses a fresh quote right after).

Usage: run_backtest_smart_money.py [--mult=3] [--clv=0.5] [--stop-pct=4]
       [--max-vol=10|off] [--max-open=5|off] [--new-high=on|off] [--confirm=on|off]
(defaults come from config/strategy_smart_money.json)

Stop-rule comparison done 2026-12-11 before settling on 4% (see that config's
backtest_note): signal-bar low, VWAP, fixed 2/3/4/5%, 0.5/0.75/1x ADR, day low, and day
low capped at 3/4/5%.
"""
import math
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import backtest.run_backtest as bt  # noqa: E402
from backtest.run_backtest_live_config import levels_for  # noqa: E402
from backtest.run_backtest_broad_universe_live_filters import (  # noqa: E402
    FIXED_INCLUDES, MAX_TRADES_PER_DAY, summarize)
from src import config, filters_smart_money, time_gate  # noqa: E402


def rth_only(df):
    hhmm = df.index.strftime("%H:%M")
    return df[(hhmm >= "09:30") & (hhmm < "16:00")]


def smart_money_signal(date, rth, history_rth, lv, cfg):
    """First live-rule signal of the day: (time, price, stop, extra) or None."""
    if lv is None or rth.empty:
        return None
    slots = filters_smart_money.slot_avg_volumes(history_rth, date, cfg["slot_lookback_days"])
    close_t = time_gate.market_close(pd.Timestamp(date).date())
    entries_end = min(time_gate.ENTRIES_CUTOFF,
                      time_gate._minus(close_t, time_gate.ENTRIES_STOP_BEFORE_CLOSE))
    for k in range(len(rth)):
        t = rth.index[k] + bt.BAR
        if t.time() < time_gate.MANAGE_ONLY_AM_END or t.time() >= entries_end:
            continue
        upto = rth.iloc[:k + 1]
        px = float(upto["close"].iloc[-1])
        r = filters_smart_money.check_entry(lv, upto, slots, px, cfg)
        if r.passed:
            keep = ("gap_pct_value", "signal_bar_volume_x", "signal_bar_clv", "big_net_flow_usd", "vwap_value")
            return t, px, r.reasons["initial_stop"], {k_: r.reasons[k_] for k_ in keep}
    return None


def run(cfg):
    name = (f"Smart Money ({cfg['stop_pct']:g}% stop, big bar >= {cfg['big_bar_volume_multiple']:g}x, "
            f"CLV >= {cfg['min_clv']:g})")
    daily, intraday, old_cands = bt.load()
    days = sorted(old_cands["date"].unique())
    fixed = [s for s in FIXED_INCLUDES if s in intraday and s in daily]
    day_syms = {d: set(g["symbol"]) for d, g in old_cands.groupby("date")}
    for d in days:
        day_syms[d] = day_syms.get(d, set()) | set(fixed)

    hist, trades = {}, []
    for date in days:
        signals = []
        for sym in sorted(day_syms[date]):
            if sym not in intraday or sym not in daily:
                continue
            _pre, rth = bt.split_day(intraday[sym], date)
            if len(rth) < 10:
                continue
            if sym not in hist:
                hist[sym] = rth_only(intraday[sym])
            sig = smart_money_signal(date, rth, hist[sym], levels_for(daily[sym], date), cfg)
            if sig:
                signals.append((sig[0], sym, sig, rth))
        for t, sym, (t, px, stop, extra), rth in sorted(signals, key=lambda x: x[0])[:MAX_TRADES_PER_DAY]:
            entry = px * (1 + bt.SLIP)
            R = entry - stop
            if R <= 0:
                continue
            qty = min(math.floor(bt.NAV * bt.RISK_PCT / 100 / R), math.floor(bt.MAX_POS_USD / entry))
            if qty <= 0:
                continue
            tr = bt.Trade(name, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
            bt.simulate_exits(tr, rth, t, failed_breakout_exit=False)
            trades.append(tr)
    cands = pd.DataFrame([{"date": d, "symbol": s} for d in days for s in day_syms[d]])
    return trades, cands


if __name__ == "__main__":
    cfg = dict(config.STRATEGY_SMART_MONEY["entry"])
    for a in sys.argv[1:]:
        key, _, val = a.lstrip("-").partition("=")
        if key in ("new-high", "confirm"):
            cfg["require_new_high" if key == "new-high" else "confirm_bar"] = val.lower() not in ("0", "false", "off")
            continue
        field = {"mult": "big_bar_volume_multiple", "clv": "min_clv", "stop-pct": "stop_pct",
                 "max-vol": "max_volume_multiple", "max-open": "max_above_open_pct"}.get(key)
        if field is None:
            sys.exit(f"unknown option {a}")
        cfg[field] = None if val.lower() in ("none", "off") else float(val)
    trades, cands = run(cfg)
    suffix = f"smart_money_{cfg['big_bar_volume_multiple']:g}x_clv{cfg['min_clv']:g}_stop{cfg['stop_pct']:g}pct"
    suffix += f"_maxvol{cfg.get('max_volume_multiple')}_maxopen{cfg.get('max_above_open_pct')}"
    suffix += "_newhigh" * bool(cfg.get("require_new_high")) + "_confirm" * bool(cfg.get("confirm_bar"))
    summary, df = summarize(trades, cands, suffix=suffix)
    for k, v in summary.items():
        print(f"{k}: {v}")
