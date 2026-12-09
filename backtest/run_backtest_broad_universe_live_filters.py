#!/usr/bin/env python3
"""Backtests the CURRENT live config (as of 2026-12-02, universe widened back to the broad
market scan + max 3 trades/day) over the same 60-day window as backtest/run_backtest.py.

Universe: the original screener-100-style broad-market gap scan (backtest/data/candidates.csv
-- gap>=3%, mkt cap>$500M, avg vol>50k shares, price>200d EMA, top 20/day, 512 symbols, still
valid since the live universe was widened back to exactly this screener) UNION the 11 fixed
includes every day (same as live -- always_include bypasses the gap screener).

Filters: full current stack via the live src/filters.check_entry() -- D1-D5 + I1 (premarket
high) + I2 (today's high-of-day) + I3 (RVOL >= 2x, 14-day lookback). I2 is INCLUDED here
(unlike the previous --no-i2 run) because this is meant to reflect the actual current live
config -- see run_backtest_live_config.py's docstring for why I2 is a much stricter gate on
5-minute bars than it would be live (no tick data between bar closes, so it's a likely
undercount of what the live bot would actually do).

Sizing/exits/costs: identical to run_backtest.py ($10k NAV, 1% risk, $2k/trade cap, $1.10
commission, 0.02% slippage, same partial/breakeven/trailing/force-close rules).

Max trades/day: 3 (lowered from 5 on 2026-12-02 along with the universe widening) -- signals
are sorted by time within a day and only the first 3 are taken, same convention as
run_backtest.py's own TJL/ORB comparison.
"""
import math
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import backtest.run_backtest as bt  # noqa: E402
from backtest.run_backtest_live_config import levels_for, orb_signal_full, RVolCurrent  # noqa: E402
from src import config as live_config  # noqa: E402

RESULTS = HERE / "results"
MAX_TRADES_PER_DAY = live_config.MAX_TRADES_PER_DAY  # 3, per 2026-12-02 request
FIXED_INCLUDES = live_config.STRATEGY["universe_filters"]["always_include"]  # the 11 named stocks


def run(require_i2=True, require_range_check=True, require_chase_check=True):
    strategy_name = "Skip Opening Trap (live config, broad universe, max 3/day)"
    if not require_i2:
        strategy_name += ", no I2"
    if not require_range_check:
        strategy_name += ", no range cap"
    if not require_chase_check:
        strategy_name += ", no chase cap"
    daily, intraday, old_cands = bt.load()

    days = sorted(old_cands["date"].unique())
    fixed_with_data = [s for s in FIXED_INCLUDES if s in intraday and s in daily]
    print(f"broad-scan days: {len(days)}, broad-scan symbols: {old_cands['symbol'].nunique()}, "
          f"fixed includes with data: {fixed_with_data}")

    # Per-day candidate symbol set: that day's broad-scan gap list UNION the fixed includes.
    day_syms = {d: set(g["symbol"]) for d, g in old_cands.groupby("date")}
    for d in days:
        day_syms[d] = day_syms.get(d, set()) | set(fixed_with_data)

    rvols, trades = {}, []
    for date in days:
        signals = []
        for sym in sorted(day_syms[date]):
            if sym not in intraday or sym not in daily:
                continue
            pre, rth = bt.split_day(intraday[sym], date)
            if len(rth) < 10:
                continue
            if sym not in rvols:
                rvols[sym] = RVolCurrent(intraday[sym])
            sig = orb_signal_full(date, rth, pre, levels_for(daily[sym], date), rvols[sym],
                                   require_i2=require_i2, require_range_check=require_range_check,
                                   require_chase_check=require_chase_check)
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
            tr = bt.Trade(strategy_name, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
            bt.simulate_exits(tr, rth, t, failed_breakout_exit=False)
            trades.append(tr)
    cands = pd.DataFrame([{"date": d, "symbol": s} for d in days for s in day_syms[d]])
    return trades, cands


def summarize(trades, cands, suffix="broad_universe_live_filters"):
    RESULTS.mkdir(exist_ok=True)
    rows = [{"strategy": t.strategy, "date": t.date, "symbol": t.symbol, "entry_time": t.entry_time,
             "entry": round(t.entry, 4), "stop": t.stop, "qty": t.qty, "risk_usd": round(t.r_unit * t.qty, 2),
             "pnl_usd": round(t.pnl(), 2), "r_multiple": round(t.r_multiple(), 2), "exit_reason": t.exit_reason(),
             "exits": "; ".join(f"{tm} {q}@{p:.2f} {why}" for tm, q, p, why in t.sales),
             **{k: v for k, v in t.extra.items()}} for t in trades]
    df = pd.DataFrame(rows)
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
        "strategy": trades[0].strategy if trades else "Skip Opening Trap (live config, broad universe, max 3/day)",
        "days": len(days), "trades": len(d),
        "win_rate_pct": round(100 * len(wins) / len(d), 1) if len(d) else 0,
        "net_pnl_usd": round(d["pnl_usd"].sum(), 2) if len(d) else 0,
        "avg_pnl_usd": round(d["pnl_usd"].mean(), 2) if len(d) else 0,
        "avg_r": round(d["r_multiple"].mean(), 2) if len(d) else 0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_drawdown_usd": round(float(dd), 2),
        "worst_losing_streak": streak,
        "commissions_usd": round(bt.COMMISSION * sum(1 + len(t.sales) for t in trades), 2),
        "exit_reasons": d["exit_reason"].value_counts().to_dict() if len(d) else {},
        "trades_by_symbol": d["symbol"].value_counts().to_dict() if len(d) else {},
        "days_with_3_trades": int((d.groupby("date").size() >= MAX_TRADES_PER_DAY).sum()) if len(d) else 0,
    }
    pd.DataFrame([summary]).to_csv(RESULTS / f"summary_{suffix}.csv", index=False)
    return summary, df


if __name__ == "__main__":
    require_i2 = "--no-i2" not in sys.argv
    require_range_check = "--no-range" not in sys.argv
    require_chase_check = "--no-chase" not in sys.argv
    suffix_parts = ["broad_universe_live_filters"]
    if not require_i2:
        suffix_parts.append("no_i2")
    if not require_range_check:
        suffix_parts.append("no_range")
    if not require_chase_check:
        suffix_parts.append("no_chase")
    suffix = "_".join(suffix_parts)
    trades, cands = run(require_i2=require_i2, require_range_check=require_range_check,
                         require_chase_check=require_chase_check)
    summary, df = summarize(trades, cands, suffix=suffix)
    print(f"require_i2={require_i2} require_range_check={require_range_check} "
          f"require_chase_check={require_chase_check}")
    print(f"test days: {cands['date'].min() if not cands.empty else '-'} .. "
          f"{cands['date'].max() if not cands.empty else '-'} "
          f"({cands['date'].nunique() if not cands.empty else 0} days)")
    for k, v in summary.items():
        print(f"{k}: {v}")
    if not df.empty:
        print("\nAll trades:")
        pd.set_option("display.width", 220, "display.max_columns", 30)
        print(df.to_string(index=False))
