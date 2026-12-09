#!/usr/bin/env python3
"""Backtests "ORB + VWAP Momentum" (config/strategy_orb_vwap.json, src/filters_orb_vwap.py)
against the same universe/window as backtest/run_backtest_live_config.py's "Skip Opening
Trap (live config)", so the two can be compared like-for-like.

Simulation choices are the same as backtest/run_backtest.py's (pessimistic stop-before-
target ordering within a bar, entry at the signal bar's close + slippage, $1.10
commission/order, 0.02% slippage) -- see that module's docstring. The only thing that
differs here is the entry signal (src/filters_orb_vwap.check_entry_vwap) and the exit
schedule (simulate_exits_vwap: +1R/+2R partials and a VWAP trail, instead of the live
strategy's +0.75R/+1R and a 3-bar swing-low trail -- see docs/STRATEGY_ORB_VWAP.md).

Known limits (same caveats as run_backtest_live_config.py):
- Small, fixed 21-symbol universe (no gap pre-screen) -- informative about whether the
  entry/exit mechanics work, not a claim about a specific live screener's hit rate.
- 5-minute bars can't show what happened inside a bar; VWAP is computed from bar
  high/low/close/volume, which is itself an approximation of true tick-level VWAP.
"""
import json
import math
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from src import filters_orb_vwap as fv, time_gate  # noqa: E402
from src.marketdata import intraday_vwap  # noqa: E402
import backtest.run_backtest as bt  # noqa: E402
import backtest.run_backtest_live_config as live_bt  # noqa: E402
import backtest.run_backtest_broad_universe_live_filters as live_bt_broad  # noqa: E402

RESULTS = HERE / "results"
CFG = json.loads((HERE.parent / "config" / "strategy_orb_vwap.json").read_text())
UNIVERSE = live_bt.CURRENT_UNIVERSE
RVOL_DAYS = CFG["entry_filters"]["V4_relative_volume"]["lookback_days"]


def orb_vwap_signal(date, rth, pre, lv, rvol, require_rvol=True):
    """First ORB+VWAP entry of the day: (time, price, stop, extra) or None."""
    if lv is None or rth.empty:
        return None
    close_t = time_gate.market_close(pd.Timestamp(date).date())
    entries_end = min(time_gate.ENTRIES_CUTOFF, time_gate._minus(close_t, time_gate.ENTRIES_STOP_BEFORE_CLOSE))
    for k in range(len(rth)):
        t = rth.index[k] + bt.BAR
        if t.time() < time_gate.MANAGE_ONLY_AM_END or t.time() >= entries_end:
            continue
        upto = rth.iloc[:k + 1]
        px = float(upto["close"].iloc[-1])
        r = fv.check_entry_vwap(lv, upto, px, CFG, t, rvol=rvol.at(date, k + 1), require_rvol=require_rvol)
        if r.reasons.get("setup", {}).get("state") == "failed":
            return None
        if not r.passed:
            continue
        s = r.reasons["setup"]
        return t, px, r.reasons["initial_stop"], {
            "gap": r.reasons["gap_pct_value"], "rvol": r.reasons["rvol_value"],
            "adr_pct": r.reasons.get("adr_pct_value"), "or_high": s["or_high"], "or_low": s["or_low"],
            "path": s["state"], "vwap_at_signal": s.get("vwap_at_signal"),
        }
    return None


def simulate_exits_vwap(tr: "bt.Trade", rth: pd.DataFrame, entry_t):
    """+1R: sell ceil(qty/2), stop -> breakeven. +2R: sell ceil(remaining/2) more
    (~1/4 of the original size), stop -> entry + 1R. Runner then trails up to
    (VWAP - 0.01) each bar, never down, and exits immediately if a completed bar closes
    below VWAP (momentum-loss exit) -- whichever triggers first within the bar."""
    from datetime import timedelta
    close_t = time_gate.market_close(pd.Timestamp(tr.date).date())
    force_at = time_gate._minus(close_t, time_gate.FORCE_CLOSE_BEFORE_CLOSE)
    entry, R = tr.entry, tr.r_unit
    rem, stop = tr.qty, tr.stop
    p1 = p2 = False
    vwap = intraday_vwap(rth)
    for ts, b in rth[rth.index >= entry_t].iterrows():
        o, h, l, c = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        vw = float(vwap.loc[ts]) if ts in vwap.index and pd.notna(vwap.loc[ts]) else None
        if (ts + timedelta(minutes=5)).time() >= force_at:
            tr.sales.append((ts.strftime("%H:%M"), rem, o * (1 - bt.SLIP), "end_of_day"))
            return
        if l <= stop:
            fill = min(o, stop) * (1 - bt.SLIP)
            reason = "stop_breakeven_or_locked" if stop >= entry - 1e-9 else "stop_initial"
            tr.sales.append((ts.strftime("%H:%M"), rem, fill, reason))
            return
        new_stop = stop
        if not p1 and h >= entry + R:
            q = math.ceil(rem / 2)
            tr.sales.append((ts.strftime("%H:%M"), q, max(o, entry + R) * (1 - bt.SLIP), "partial_1R"))
            rem -= q
            p1 = True
            new_stop = max(new_stop, round(entry, 2))
        if p1 and not p2 and h >= entry + 2 * R:
            q = math.ceil(rem / 2)
            tr.sales.append((ts.strftime("%H:%M"), q, max(o, entry + 2 * R) * (1 - bt.SLIP), "partial_2R"))
            rem -= q
            p2 = True
            new_stop = max(new_stop, round(entry + R, 2))
        if p2 and vw is not None:
            new_stop = max(new_stop, round(vw - 0.01, 2))
            if c < vw:
                tr.sales.append((ts.strftime("%H:%M"), rem, c * (1 - bt.SLIP), "below_vwap"))
                return
        stop = new_stop
        if rem <= 0:
            return
    if rem:
        last = rth.iloc[-1]
        tr.sales.append((rth.index[-1].strftime("%H:%M"), rem, float(last["close"]) * (1 - bt.SLIP), "end_of_data"))


def run(require_rvol=True, broad=False, max_trades_per_day=None):
    """broad=False (default): the same small fixed 21-symbol universe as
    run_backtest_live_config.py, every trading day in the data, no gap pre-screen.
    broad=True: the full gap-day candidate set from backtest/data/candidates.csv (built by
    fetch_data.py's whole-market scan -- gap>=3%, mkt cap>=$500M, price>=$3, avg
    vol>500k, price>EMA200, top 20/day by gap), same universe/day-set
    run_backtest_broad_universe_live_filters.py uses for the live strategy's broad-universe
    comparison -- this strategy's own V2 (gap>=4%) is strictly tighter than that screen's
    3% floor, so every day that could pass V2 is still in this candidate set."""
    strategy_name = "ORB + VWAP Momentum" + (" (broad universe)" if broad else "")
    daily, intraday, old_cands = bt.load()
    rvols, trades = {}, []

    if broad:
        days = sorted(old_cands["date"].unique())
        day_syms = {d: set(g["symbol"]) for d, g in old_cands.groupby("date")}
    else:
        days = sorted({d for sym in UNIVERSE if sym in intraday
                        for d in intraday[sym].index.strftime("%Y-%m-%d")})
        day_syms = {d: set(UNIVERSE) for d in days}

    cand_rows = []
    for date in days:
        signals = []
        for sym in sorted(day_syms.get(date, ())):
            if sym not in intraday or sym not in daily:
                continue
            pre, rth = bt.split_day(intraday[sym], date)
            if len(rth) < 10:
                continue
            if sym not in rvols:
                rvols[sym] = live_bt.RVolCurrent(intraday[sym])
            lv = live_bt.levels_for(daily[sym], date)
            sig = orb_vwap_signal(date, rth, pre, lv, rvols[sym], require_rvol=require_rvol)
            cand_rows.append({"date": date, "symbol": sym})
            if sig:
                signals.append((sig[0], sym, sig, rth))
        ordered = sorted(signals, key=lambda x: x[0])
        if max_trades_per_day:
            ordered = ordered[:max_trades_per_day]
        for t, sym, (t, px, stop, extra), rth in ordered:
            entry = px * (1 + bt.SLIP)
            R = entry - stop
            if R <= 0:
                continue
            qty = min(math.floor(bt.NAV * bt.RISK_PCT / 100 / R), math.floor(bt.MAX_POS_USD / entry))
            if qty <= 0:
                continue
            tr = bt.Trade(strategy_name, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
            simulate_exits_vwap(tr, rth, t)
            trades.append(tr)
    cands = pd.DataFrame(cand_rows)
    return trades, cands


def summarize(trades, cands, suffix="orb_vwap"):
    RESULTS.mkdir(exist_ok=True)
    rows = [{"strategy": t.strategy, "date": t.date, "symbol": t.symbol, "entry_time": t.entry_time,
             "entry": round(t.entry, 4), "stop": t.stop, "qty": t.qty, "risk_usd": round(t.r_unit * t.qty, 2),
             "pnl_usd": round(t.pnl(), 2), "r_multiple": round(t.r_multiple(), 2), "exit_reason": t.exit_reason(),
             "exits": "; ".join(f"{tm} {q}@{p:.2f} {why}" for tm, q, p, why in t.sales),
             **{k: v for k, v in t.extra.items()}} for t in trades]
    df = pd.DataFrame(rows, columns=["strategy", "date", "symbol", "entry_time", "entry", "stop", "qty",
                                      "risk_usd", "pnl_usd", "r_multiple", "exit_reason", "exits"])
    df.to_csv(RESULTS / f"trades_{suffix}.csv", index=False)

    days = sorted(cands["date"].unique()) if not cands.empty else []
    d = df
    daily_pnl = d.groupby("date")["pnl_usd"].sum().reindex(days, fill_value=0.0) if len(d) else pd.Series(0.0, index=days)
    equity = daily_pnl.cumsum()
    dd = (equity - equity.cummax()).min() if len(equity) else 0.0
    wins, losses = d[d["pnl_usd"] > 0], d[d["pnl_usd"] <= 0]
    streak = cur = 0
    for p in d.sort_values(["date", "entry_time"])["pnl_usd"] if len(d) else []:
        cur = cur + 1 if p <= 0 else 0
        streak = max(streak, cur)
    gross_win, gross_loss = (wins["pnl_usd"].sum(), -losses["pnl_usd"].sum()) if len(d) else (0, 0)
    summary = {
        "strategy": trades[0].strategy if trades else "ORB + VWAP Momentum",
        "days": len(days), "trades": len(d),
        "win_rate_pct": round(100 * len(wins) / len(d), 1) if len(d) else 0,
        "net_pnl_usd": round(d["pnl_usd"].sum(), 2) if len(d) else 0,
        "avg_pnl_usd": round(d["pnl_usd"].mean(), 2) if len(d) else 0,
        "avg_r": round(d["r_multiple"].mean(), 2) if len(d) else 0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_drawdown_usd": round(float(dd), 2),
        "worst_losing_streak": streak,
        "exit_reasons": d["exit_reason"].value_counts().to_dict() if len(d) else {},
        "trades_by_symbol": d["symbol"].value_counts().to_dict() if len(d) else {},
    }
    pd.DataFrame([summary]).to_csv(RESULTS / f"summary_{suffix}.csv", index=False)
    return summary, df


if __name__ == "__main__":
    require_rvol = "--no-rvol" not in sys.argv
    broad = "--broad" in sys.argv
    max_trades_per_day = live_bt_broad.MAX_TRADES_PER_DAY if broad else None
    suffix = "orb_vwap_broad" if broad else "orb_vwap"
    if not require_rvol:
        suffix += "_no_rvol"

    trades, cands = run(require_rvol=require_rvol, broad=broad, max_trades_per_day=max_trades_per_day)
    summary, df = summarize(trades, cands, suffix=suffix)
    print(f"universe: {'full gap-day candidate scan (broad)' if broad else f'{len(UNIVERSE)} fixed symbols'}")
    print(f"test days: {cands['date'].min() if not cands.empty else '-'} .. "
          f"{cands['date'].max() if not cands.empty else '-'} "
          f"({cands['date'].nunique() if not cands.empty else 0} days)")
    for k, v in summary.items():
        print(f"{k}: {v}")
    if not df.empty:
        print("\nAll trades:")
        pd.set_option("display.width", 200, "display.max_columns", 30)
        print(df.to_string(index=False))

    if broad:
        print("\n--- for comparison: Skip Opening Trap (live config, broad universe, max 3/day), same window ---")
        live_trades, live_cands = live_bt_broad.run()
        live_summary, _ = live_bt_broad.summarize(
            live_trades, live_cands, suffix="broad_universe_live_filters_for_orb_vwap_comparison")
        for k, v in live_summary.items():
            print(f"{k}: {v}")
    else:
        print("\n--- for comparison: Skip Opening Trap (live config), same universe/window ---")
        live_trades, live_cands = live_bt.run()
        # Own suffix so this comparison run never overwrites run_backtest_live_config.py's own
        # committed trades_live_config.csv/summary_live_config.csv output.
        live_summary, _ = live_bt.summarize(live_trades, live_cands, suffix="live_config_for_orb_vwap_comparison")
        for k, v in live_summary.items():
            print(f"{k}: {v}")
