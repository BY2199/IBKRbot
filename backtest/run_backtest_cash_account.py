#!/usr/bin/env python3
"""Backtests the live strategy as it would actually run on the real $5,000 CASH account
(no margin, no leverage) -- added 2026-12-03 after confirming the real account type with
the user.

Two things this fixes versus run_backtest_broad_universe_live_filters.py and every other
script in this folder:

1. No daily trade-count cap. The Pattern Day Trader rule (which motivated
   MAX_TRADES_PER_DAY in the first place) only applies to MARGIN accounts -- it does not
   apply here, so every qualifying signal is taken in time order, not just the first N.

2. Capital is tracked across concurrently-open positions. Every other script in this
   folder sizes each trade off a flat NAV constant, as if the full $5,000 were available
   for every single trade that day regardless of how many other positions are already
   open. That's fine for a margin account (there's buying-power cushion), but wrong for a
   real no-leverage cash account: if two signals fire the same morning and the first
   trade already spent $2,000, only $3,000 is actually free for the second one. This
   script replays a running cash ledger per day (debit on entry, credit on each partial/
   full exit, using the exact times simulate_exits() already produces) and sizes each new
   trade against *actually available* cash, not the full NAV.

Everything else (universe, filters, entry rules, exits, costs) is identical to
run_backtest_broad_universe_live_filters.py --no-i2, which this supersedes for sizing
realism. Simplifying assumption carried over from every other script here: each trading
day starts fresh at the flat NAV (no equity compounding day-to-day) since every position
is force-closed by end of day -- there is no overnight carry of committed capital.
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
NAV = live_config.PORTFOLIO_VALUE_USD        # 5000.0 -- the real cash account, no leverage
RISK_PCT = live_config.MAX_RISK_PER_TRADE_PCT  # 1.3
MAX_POS_USD = live_config.MAX_TRADE_SIZE_USD   # 2000.0
FIXED_INCLUDES = live_config.STRATEGY["universe_filters"]["always_include"]


def run(require_i2=False):
    strategy_name = (f"Skip Opening Trap (cash account, ${NAV:.0f} NAV, no daily cap, "
                      f"capital-tracked{', I2' if require_i2 else ''})")
    daily, intraday, old_cands = bt.load()

    days = sorted(old_cands["date"].unique())
    fixed_with_data = [s for s in FIXED_INCLUDES if s in intraday and s in daily]
    print(f"broad-scan days: {len(days)}, broad-scan symbols: {old_cands['symbol'].nunique()}, "
          f"fixed includes with data: {fixed_with_data}")
    print(f"NAV=${NAV:.0f}, RISK_PCT={RISK_PCT}%, MAX_POS_USD=${MAX_POS_USD:.0f}, no daily cap")

    day_syms = {d: set(g["symbol"]) for d, g in old_cands.groupby("date")}
    for d in days:
        day_syms[d] = day_syms.get(d, set()) | set(fixed_with_data)

    rvols, trades = {}, []
    skipped_insufficient_cash = 0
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
                                   require_i2=require_i2)
            if sig:
                signals.append((sig[0], sym, sig, rth))

        cash_events = []  # (pd.Timestamp, delta) -- replayed in entry-time order

        def cash_available(as_of):
            return NAV + sum(delta for ts, delta in cash_events if ts <= as_of)

        for t, sym, (t, px, stop, extra), rth in sorted(signals, key=lambda x: x[0]):
            entry = px * (1 + bt.SLIP)
            R = entry - stop
            if R <= 0:
                continue
            avail = cash_available(t)
            if avail <= 0:
                skipped_insufficient_cash += 1
                continue
            qty = min(
                math.floor(NAV * RISK_PCT / 100 / R),
                math.floor(MAX_POS_USD / entry),
                math.floor(avail / entry),
            )
            if qty <= 0:
                skipped_insufficient_cash += 1
                continue
            tr = bt.Trade(strategy_name, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
            bt.simulate_exits(tr, rth, t, failed_breakout_exit=False)
            trades.append(tr)

            cash_events.append((t, -(entry * qty + bt.COMMISSION)))
            for tm_str, q, p, _reason in tr.sales:
                sale_ts = pd.Timestamp(f"{date} {tm_str}", tz=t.tzinfo)
                cash_events.append((sale_ts, p * q - bt.COMMISSION))

    cands = pd.DataFrame([{"date": d, "symbol": s} for d in days for s in day_syms[d]])
    print(f"signals skipped for insufficient available cash: {skipped_insufficient_cash}")
    return trades, cands


def summarize(trades, cands, suffix="cash_account"):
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
    max_concurrent = int(d.groupby("date").size().max()) if len(d) else 0
    summary = {
        "strategy": trades[0].strategy if trades else "Skip Opening Trap (cash account)",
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
        "max_trades_in_one_day": max_concurrent,
        "monthly_net_pnl_usd_approx": round(d["pnl_usd"].sum() / (len(days) / 21), 2) if days else 0,
    }
    pd.DataFrame([summary]).to_csv(RESULTS / f"summary_{suffix}.csv", index=False)
    return summary, df


if __name__ == "__main__":
    require_i2 = "--i2" in sys.argv
    suffix = "cash_account_i2" if require_i2 else "cash_account"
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
