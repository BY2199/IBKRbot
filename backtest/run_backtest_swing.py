#!/usr/bin/env python3
"""Backtests the SWING_MODE change added to cycle.py on 2026-12-03: same universe (broad
market scan + the 11 always_include names), same D1-D5/I1-I3 entry filters, same ORB entry
trigger, same partial-at-+0.75R / breakeven-at-+1R exits as
run_backtest_broad_universe_live_filters.py -- but two differences, matching cycle.py
exactly:

1. No end-of-day force-close. A position carries overnight/multi-day until its stop fills
   or the 60-day intraday data window runs out (logged as "end_of_data" -- a dataset limit,
   not a strategy exit).
2. Once breakeven (+1R) is reached, the trailing stop uses the last 3 COMPLETED DAILY bars'
   low (minus 0.01), recomputed once per calendar day from backtest/data/daily_2y.pkl --
   not the 5-minute-bar trailing the day-trading version uses. This mirrors cycle.py's new
   _trailing_swing_low() exactly.

Because a position can now span many days, this script is a small day-by-day event loop
(open_pos carried across days) rather than one independent per-day pass like the other
backtest scripts -- a symbol already held is skipped for new entries, matching cycle.py's
"if symbol in positions: continue".

Known limits:
- The 60-day intraday window caps how long a hold can be observed. Any position still open
  when the data runs out is closed at the last available close and tagged "end_of_data" --
  this is NOT a real exit and should not be read as the strategy choosing to sell there.
  Expect this to be the single biggest distortion vs. a live multi-day run.
- The equity curve / drawdown in summarize() still buckets each trade's P&L on its ENTRY
  date (same convention as the other backtest scripts), not on the date P&L was actually
  realized -- for a multi-day hold these can now be far apart. Fine for net P&L / win-rate /
  profit-factor, not a literal day-by-day equity curve.
- Same I2 caveat as run_backtest_live_config.py: tested strictly bar-close-vs-bar-close, so
  it's a lower bound on how often the live bot's fresh-quote I2 would actually pass.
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
MAX_TRADES_PER_DAY = live_config.MAX_TRADES_PER_DAY
FIXED_INCLUDES = live_config.STRATEGY["universe_filters"]["always_include"]


def _advance_swing(pos, day_bars, daily_df, date):
    """Simulates one day's bars for an already-open swing position. Returns True if the
    stop filled today (position fully closed)."""
    tr = pos["trade"]
    entry, R = tr.entry, tr.r_unit
    trail = None
    if pos["be"]:
        completed = daily_df[daily_df.index.strftime("%Y-%m-%d") < date]
        if len(completed) >= 2:
            trail = float(completed["low"].tail(3).min()) - 0.01

    for ts, b in day_bars.iterrows():
        o, h, l = float(b["open"]), float(b["high"]), float(b["low"])
        stop = pos["stop"]
        if trail is not None and trail > stop:
            stop = trail
        if l <= stop:
            fill = min(o, stop) * (1 - bt.SLIP)
            reason = "stop_breakeven_or_trail" if stop >= entry * 0.99 - 1e-9 else "stop_initial"
            tr.sales.append((ts.strftime("%H:%M"), pos["rem"], fill, reason))
            tr.extra["exit_date"] = date
            return True
        new_stop = stop
        if not pos["partial"] and h >= entry + 0.75 * R:
            q = math.ceil(pos["rem"] / 3)
            tr.sales.append((ts.strftime("%H:%M"), q, max(o, entry + 0.75 * R) * (1 - bt.SLIP), "partial_0.75R"))
            pos["rem"] -= q
            pos["partial"] = True
            new_stop = max(new_stop, round(entry * 0.99, 2))
        if not pos["be"] and h >= entry + R:
            pos["be"] = True
            new_stop = max(new_stop, round(entry, 2))
            completed = daily_df[daily_df.index.strftime("%Y-%m-%d") < date]
            if len(completed) >= 2:
                trail = float(completed["low"].tail(3).min()) - 0.01
                new_stop = max(new_stop, round(trail, 2))
        pos["stop"] = new_stop
    return False


def run(require_i2=False):
    strategy_name = ("Skip Opening Trap (SWING, broad universe)" if require_i2
                      else "Skip Opening Trap (SWING, broad universe, no I2)")
    daily, intraday, old_cands = bt.load()
    days = sorted(old_cands["date"].unique())
    fixed_with_data = [s for s in FIXED_INCLUDES if s in intraday and s in daily]
    day_syms = {d: set(g["symbol"]) for d, g in old_cands.groupby("date")}
    for d in days:
        day_syms[d] = day_syms.get(d, set()) | set(fixed_with_data)

    rvols, open_pos, closed = {}, {}, []

    for date in days:
        # 1) advance positions already open coming into today
        for sym in list(open_pos.keys()):
            df = intraday[sym]
            if date not in set(df.index.strftime("%Y-%m-%d")):
                continue
            _, rth = bt.split_day(df, date)
            if rth.empty:
                continue
            if _advance_swing(open_pos[sym], rth, daily[sym], date):
                closed.append(open_pos.pop(sym)["trade"])

        # 2) look for new entries -- skip symbols already held, same as cycle.py
        signals = []
        for sym in sorted(day_syms[date]):
            if sym in open_pos or sym not in intraday or sym not in daily:
                continue
            pre, rth = bt.split_day(intraday[sym], date)
            if len(rth) < 10:
                continue
            if sym not in rvols:
                rvols[sym] = RVolCurrent(intraday[sym])
            sig = orb_signal_full(date, rth, pre, levels_for(daily[sym], date), rvols[sym],
                                   require_i2=require_i2)
            if sig:
                signals.append((sig[0], sym, sig))

        for t, sym, (t, px, stop, extra) in sorted(signals, key=lambda x: x[0])[:MAX_TRADES_PER_DAY]:
            entry = px * (1 + bt.SLIP)
            R = entry - stop
            if R <= 0:
                continue
            qty = min(math.floor(bt.NAV * bt.RISK_PCT / 100 / R), math.floor(bt.MAX_POS_USD / entry))
            if qty <= 0:
                continue
            tr = bt.Trade(strategy_name, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
            pos = {"trade": tr, "rem": qty, "stop": stop, "partial": False, "be": False}
            _, rth = bt.split_day(intraday[sym], date)
            if _advance_swing(pos, rth[rth.index >= t], daily[sym], date):
                closed.append(pos["trade"])
            else:
                open_pos[sym] = pos

    # dataset exhausted -- close out anything still open at the last available price
    for sym, pos in open_pos.items():
        tr = pos["trade"]
        last_date = sorted(set(intraday[sym].index.strftime("%Y-%m-%d")))[-1]
        _, last_rth = bt.split_day(intraday[sym], last_date)
        if len(last_rth):
            last_close = float(last_rth["close"].iloc[-1])
            tr.sales.append((last_rth.index[-1].strftime("%H:%M"), pos["rem"],
                              last_close * (1 - bt.SLIP), "end_of_data"))
        else:
            tr.sales.append(("16:00", pos["rem"], tr.entry, "end_of_data"))
        tr.extra["exit_date"] = last_date
        closed.append(tr)

    cands = pd.DataFrame([{"date": d, "symbol": s} for d in days for s in day_syms[d]])
    return closed, cands


def summarize(trades, cands, suffix="swing"):
    RESULTS.mkdir(exist_ok=True)
    rows = []
    for t in trades:
        holding_days = None
        exit_date = t.extra.get("exit_date")
        if exit_date:
            holding_days = (pd.Timestamp(exit_date) - pd.Timestamp(t.date)).days
        rows.append({
            "strategy": t.strategy, "entry_date": t.date, "symbol": t.symbol, "entry_time": t.entry_time,
            "entry": round(t.entry, 4), "stop": t.stop, "qty": t.qty, "risk_usd": round(t.r_unit * t.qty, 2),
            "pnl_usd": round(t.pnl(), 2), "r_multiple": round(t.r_multiple(), 2), "exit_reason": t.exit_reason(),
            "exit_date": exit_date, "holding_days": holding_days,
            "exits": "; ".join(f"{tm} {q}@{p:.2f} {why}" for tm, q, p, why in t.sales),
            **{k: v for k, v in t.extra.items() if k != "exit_date"},
        })
    df = pd.DataFrame(rows)
    df.to_csv(RESULTS / f"trades_{suffix}.csv", index=False)

    days = sorted(cands["date"].unique()) if not cands.empty else []
    d = df
    daily_pnl = (d.groupby("entry_date")["pnl_usd"].sum().reindex(days, fill_value=0.0)
                 if len(d) else pd.Series(0.0, index=days))
    equity = daily_pnl.cumsum()
    dd = (equity - equity.cummax()).min() if len(equity) else 0.0
    wins, losses = d[d["pnl_usd"] > 0], d[d["pnl_usd"] <= 0]
    streak = cur = 0
    for p in d.sort_values(["entry_date", "entry_time"])["pnl_usd"] if len(d) else []:
        cur = cur + 1 if p <= 0 else 0
        streak = max(streak, cur)
    gross_win, gross_loss = (wins["pnl_usd"].sum(), -losses["pnl_usd"].sum()) if len(d) else (0, 0)
    summary = {
        "strategy": trades[0].strategy if trades else "Skip Opening Trap (SWING, broad universe)",
        "days": len(days), "trades": len(d),
        "win_rate_pct": round(100 * len(wins) / len(d), 1) if len(d) else 0,
        "net_pnl_usd": round(d["pnl_usd"].sum(), 2) if len(d) else 0,
        "avg_pnl_usd": round(d["pnl_usd"].mean(), 2) if len(d) else 0,
        "avg_r": round(d["r_multiple"].mean(), 2) if len(d) else 0,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        "max_drawdown_usd": round(float(dd), 2),
        "worst_losing_streak": streak,
        "avg_holding_days": round(d["holding_days"].mean(), 1) if len(d) and d["holding_days"].notna().any() else None,
        "max_holding_days": int(d["holding_days"].max()) if len(d) and d["holding_days"].notna().any() else None,
        "same_day_exits": int((d["holding_days"] == 0).sum()) if len(d) else 0,
        "multi_day_exits": int((d["holding_days"] > 0).sum()) if len(d) else 0,
        "end_of_data_still_open": int((d["exit_reason"] == "end_of_data").sum()) if len(d) else 0,
        "exit_reasons": d["exit_reason"].value_counts().to_dict() if len(d) else {},
        "trades_by_symbol": d["symbol"].value_counts().to_dict() if len(d) else {},
    }
    pd.DataFrame([summary]).to_csv(RESULTS / f"summary_{suffix}.csv", index=False)
    return summary, df


if __name__ == "__main__":
    require_i2 = "--i2" in sys.argv
    suffix = "swing" if not require_i2 else "swing_i2"
    trades, cands = run(require_i2=require_i2)
    summary, df = summarize(trades, cands, suffix=suffix)
    print(f"require_i2={require_i2}")
    print(f"test days: {cands['date'].min() if not cands.empty else '-'} .. "
          f"{cands['date'].max() if not cands.empty else '-'} "
          f"({cands['date'].nunique() if not cands.empty else 0} days)")
    for k, v in summary.items():
        print(f"{k}: {v}")
    if not df.empty:
        print("\nAll trades:")
        pd.set_option("display.width", 220, "display.max_columns", 30)
        print(df.to_string(index=False))
