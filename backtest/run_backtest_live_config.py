#!/usr/bin/env python3
"""Backtests the CURRENT live config (as of 2026-12-02) -- the AI-ecosystem-restricted
universe with all of D1-D5 + I1-I3 -- over the same 60-day window as backtest/run_backtest.py.

Differs from run_backtest.py in two ways that matter for "does today's setup work":
1. Universe: the fixed AI/semis/quantum include list + the AI-theme screener names,
   checked on EVERY trading day (no gap pre-screen) -- matching how the live watchlist
   refresh actually populates candidates (always_include is unconditional; the D3 gap
   filter is enforced later by check_entry itself, not by the screener).
2. Filters: calls the live src/filters.check_entry() with min_adr_pct (D4) and
   premarket_high (I1) wired in, and a levels dict that includes adr_pct/ema20/ema50
   (D4/D5) -- run_backtest.py's levels_for() only has D1/D2, which silently defaults
   D4 to "skip" and D5 to always-False.

Known limits beyond backtest/README.md's:
- I2 (price at/above today's high-so-far) is tested using the bar's own close against
  bars up to and including itself -- on 5-minute bars there's no tick data between bar
  closes, so this is nearly always False unless a bar closes exactly at its high. Live,
  current_price is a fresh ~1-minute-delayed quote fetched after the bar completes, so it
  can clear that bar's high if price kept running. This backtest is a strict lower bound
  on how often I2 would actually pass live -- expect it to suppress trades here that the
  live bot would take.
- SPCX and ANT are on the universe but (like live) have under 200 days of price history,
  so D2/D4 return None and they never generate a trade -- expected, not a bug.
- Small sample: only 21 symbols, most of which rarely have a >=3% gap day, so this
  universe will likely produce very few trades in 60 days. That's informative on its own
  (this is a much narrower universe than the old broad-market version), not a failure.
"""
import pickle
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from src import filters, marketdata  # noqa: E402
import backtest.run_backtest as bt  # noqa: E402

DATA, RESULTS = HERE / "data", HERE / "results"

CURRENT_UNIVERSE = ["SOXL", "COHR", "SPCX", "ANT", "QBTS", "FORM", "IONQ", "RGTI", "QUBT",
                    "IREN", "WULF", "NVDA", "MU", "TSLA", "META", "AMD", "MSFT", "AMZN",
                    "GOOGL", "AVGO", "INTC"]

MIN_GAP = 3.0
MIN_ADR = 4.0
MIN_RVOL = 2.0
RVOL_DAYS = 14
ORB_CFG = {"retest_tolerance": 0.10, "max_chase": 1.0, "max_range_pct": 10.0}
ADR_LOOKBACK = 20


def levels_for(daily_df, date):
    """Same as run_backtest.levels_for, plus adr_pct/ema20/ema50 (D4/D5) -- matching
    src/marketdata.daily_levels exactly so the live filters' D4/D5 checks are real."""
    prior = daily_df[daily_df.index.strftime("%Y-%m-%d") < date]
    if len(prior) < 200:
        return None
    adr_window = prior.tail(ADR_LOOKBACK)
    adr_pct = float(((adr_window["high"] - adr_window["low"]) / adr_window["close"] * 100).mean())
    ema20 = float(prior["close"].ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(prior["close"].ewm(span=50, adjust=False).mean().iloc[-1])
    return {
        "prior_high": float(prior["high"].iloc[-1]),
        "prior_close": float(prior["close"].iloc[-1]),
        "sma200": float(prior["close"].tail(200).mean()),
        "adr_pct": round(adr_pct, 2),
        "ema20": round(ema20, 4),
        "ema50": round(ema50, 4),
    }


def orb_signal_full(date, rth, pre, lv, rvol, require_i2=True, require_range_check=True,
                     require_chase_check=True):
    """orb_signal from run_backtest.py, but with D4 (min_adr_pct) and I1 (premarket_high)
    actually wired into the check_entry call. require_i2=False reproduces check_entry's
    'passed' gate exactly except for I2 (still records I2/today_hod_value in extra for
    reference) -- see run_backtest_live_config.py's module docstring for why I2 is
    expected to be an artificially strict gate on 5-minute bars. require_range_check=False /
    require_chase_check=False (added 2026-12-09) likewise exclude the OR-too-wide cap and
    the chase-distance cap from the pass/fail gate while still logging their values."""
    if lv is None or rth.empty:
        return None
    from src import time_gate
    close_t = time_gate.market_close(pd.Timestamp(date).date())
    entries_end = min(time_gate.ENTRIES_CUTOFF, time_gate._minus(close_t, time_gate.ENTRIES_STOP_BEFORE_CLOSE))
    pre_high = float(pre["high"].max()) if not pre.empty else None
    for k in range(len(rth)):
        t = rth.index[k] + bt.BAR
        if t.time() < time_gate.MANAGE_ONLY_AM_END or t.time() >= entries_end:
            continue
        upto = rth.iloc[:k + 1]
        px = float(upto["close"].iloc[-1])
        r = filters.check_entry(lv, upto, px, MIN_GAP, ORB_CFG, t, min_adr_pct=MIN_ADR,
                                 premarket_high=pre_high, require_range_check=require_range_check,
                                 require_chase_check=require_chase_check)
        if r.reasons.get("orb", {}).get("state") == "failed":
            return None
        passed = r.passed if require_i2 else all([
            r.reasons.get("D1_above_prior_day_high"), r.reasons.get("D2_above_200d_sma"),
            r.reasons.get("D3_gap_pct"), r.reasons.get("D4_adr_pct"), r.reasons.get("D5_ema_trend"),
            r.reasons.get("I1_above_premarket_high"), r.reasons.get("ORB_entry"),
        ])
        if not passed:
            continue
        rv = rvol.at(date, k + 1)
        if rv is None or rv < MIN_RVOL:
            continue
        o = r.reasons["orb"]
        return t, px, r.reasons["initial_stop"], {
            "gap": r.reasons["gap_pct_value"], "rvol": round(rv, 2),
            "or_high": o["or_high"], "or_low": o["or_low"],
            "adr_pct": r.reasons.get("adr_pct_value"),
            "ema20": r.reasons.get("ema20_value"), "ema50": r.reasons.get("ema50_value"),
            "premarket_high": pre_high, "today_hod": r.reasons.get("today_hod_value"),
        }
    return None


class RVolCurrent(bt.RVol):
    """Same as bt.RVol but with the min-comparable-days floor matching the live
    marketdata.relative_volume fix: min(5, RVOL_DAYS) instead of a flat 5."""
    def at(self, date, n_complete):
        if n_complete < 1 or date not in self.by_day:
            return None
        today = float(self.by_day[date][:n_complete].sum())
        prior = [float(self.by_day[d][:n_complete].sum())
                 for d in reversed([d for d in self.days if d < date]) if len(self.by_day[d]) >= n_complete]
        prior = prior[:RVOL_DAYS]
        if len(prior) < min(5, RVOL_DAYS) or sum(prior) <= 0:
            return None
        return today / (sum(prior) / len(prior))


def run(require_i2=True, require_range_check=True, require_chase_check=True):
    strategy_name = "Skip Opening Trap (live config)"
    if not require_i2:
        strategy_name += ", no I2"
    if not require_range_check:
        strategy_name += ", no range cap"
    if not require_chase_check:
        strategy_name += ", no chase cap"
    daily, intraday, _old_cands = bt.load()
    rvols, trades = {}, []

    # Every trading day in the 60-day intraday window, for every universe symbol that has
    # data -- no gap pre-screen (always_include + screener-101 membership isn't
    # gap-conditioned; D3 gap is enforced inside check_entry itself, same as live).
    all_days = sorted({d for sym in CURRENT_UNIVERSE if sym in intraday
                        for d in intraday[sym].index.strftime("%Y-%m-%d")})

    symbols_used = [s for s in CURRENT_UNIVERSE if s in intraday and s in daily]
    symbols_skipped = [s for s in CURRENT_UNIVERSE if s not in symbols_used]
    print(f"universe: {len(CURRENT_UNIVERSE)} symbols, {len(symbols_used)} with data: {symbols_used}")
    if symbols_skipped:
        print(f"skipped (no data): {symbols_skipped}")

    cand_rows = []
    for date in all_days:
        for sym in symbols_used:
            pre, rth = bt.split_day(intraday[sym], date)
            if len(rth) < 10:
                continue
            if sym not in rvols:
                rvols[sym] = RVolCurrent(intraday[sym])
            sig = orb_signal_full(date, rth, pre, levels_for(daily[sym], date), rvols[sym],
                                   require_i2=require_i2, require_range_check=require_range_check,
                                   require_chase_check=require_chase_check)
            cand_rows.append({"date": date, "symbol": sym})
            if sig:
                t, px, stop, extra = sig
                entry = px * (1 + bt.SLIP)
                R = entry - stop
                if R <= 0:
                    continue
                import math
                qty = min(math.floor(bt.NAV * bt.RISK_PCT / 100 / R), math.floor(bt.MAX_POS_USD / entry))
                if qty <= 0:
                    continue
                tr = bt.Trade(strategy_name, date, sym, t.strftime("%H:%M"),
                               entry, stop, qty, extra)
                bt.simulate_exits(tr, rth, t, failed_breakout_exit=False)
                trades.append(tr)
    cands = pd.DataFrame(cand_rows)
    return trades, cands


def summarize(trades, cands, suffix="live_config"):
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
        "strategy": trades[0].strategy if trades else "Skip Opening Trap (live config)",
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
    require_i2 = "--no-i2" not in sys.argv
    require_range_check = "--no-range" not in sys.argv
    require_chase_check = "--no-chase" not in sys.argv
    suffix_parts = ["live_config"]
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
        pd.set_option("display.width", 200, "display.max_columns", 30)
        print(df.to_string(index=False))
