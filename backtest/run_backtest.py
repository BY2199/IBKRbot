#!/usr/bin/env python3
"""Backtests "Trend Join Long" vs "Skip Opening Trap" on the last ~60 days of 5-minute bars.

Run backtest/fetch_data.py first. Results go to backtest/results/.

Both strategies share: the daily watchlist (backtest/universe_rules.py), D1 price above
yesterday's high, D2 prior close above the 200-day SMA, D3 gap >= 3%, I3 relative volume
>= 2x, sizing (1% risk of $10k, capped at $2,000 per trade), max 5 entries/day, once per stock per
day, and the same exits: 1/3 at +0.75R with the stop to entry - 1%, breakeven at +1R,
trailing (lowest low of the last 3 bars - 0.01) after breakeven, sell everything at 15:51
ET (12:51 on early-close days).

Trend Join Long (the version just before 2026-11-27's change): checked every 5 minutes
10:05-15:30 ET; buys when price is above today's premarket high and above every earlier
bar's high today; stop = low of day so far x 0.99.

Skip Opening Trap (current): the live bot's own opening-range code (src/filters.py),
checked at every 5-minute bar close 09:50-11:30 ET; stop = range low - 0.01.
"Skip Opening Trap + failed-breakout exit" is also reported for reference: the variant,
removed from the live bot on 2026-11-27, that sold at the next bar's open after any bar
closed below the range high.

Simulation choices (5-minute bars can't show what happened inside a bar):
* Entry price = close of the bar on which the signal appears, plus slippage.
* Within a bar the stop is checked before the profit targets (pessimistic). A stop gapped
  through fills at the bar's open.
* +0.75R sells at the target price; stop moves / trailing take effect from the next bar.
* Commission $1.10 per order (what IBKR charged the paper account); slippage 0.02% on every
  market fill (entries, partials, market exits) and on stop fills.
"""
import math
import pickle
import sys
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from src import filters, time_gate  # noqa: E402
from src.time_gate import ET  # noqa: E402

DATA, RESULTS = HERE / "data", HERE / "results"
NAV, RISK_PCT, MAX_POS_USD, MAX_TRADES_PER_DAY = 10_000, 1.0, 2_000, 5
COMMISSION, SLIP = 1.10, 0.0002
MIN_GAP, MIN_RVOL, RVOL_DAYS = 3.0, 2.0, 20
ORB_CFG = {"retest_tolerance": 0.10, "max_chase": 0.5, "max_range_pct": 10.0}
BAR = timedelta(minutes=5)


# ----------------------------------------------------------------------------- data
def load():
    with open(DATA / "daily_2y.pkl", "rb") as f:
        daily = pickle.load(f)
    with open(DATA / "intraday_5m_60d.pkl", "rb") as f:
        intraday = pickle.load(f)
    cands = pd.read_csv(DATA / "candidates.csv")
    for s, d in intraday.items():
        idx = d.index.tz_convert(ET) if d.index.tz is not None else d.index.tz_localize(ET)
        intraday[s] = d.set_index(idx)
    return daily, intraday, cands


def levels_for(daily_df, date):
    prior = daily_df[daily_df.index.strftime("%Y-%m-%d") < date]
    if len(prior) < 200:
        return None
    return {"prior_high": float(prior["high"].iloc[-1]),
            "prior_close": float(prior["close"].iloc[-1]),
            "sma200": float(prior["close"].tail(200).mean())}


def split_day(df, date):
    day = df[df.index.strftime("%Y-%m-%d") == date]
    hhmm = day.index.strftime("%H:%M")
    return day[hhmm < "09:30"], day[(hhmm >= "09:30") & (hhmm < "16:00")]


class RVol:
    """Same calculation as src/marketdata.relative_volume, on cached bars."""
    def __init__(self, df):
        hhmm = df.index.strftime("%H:%M")
        rth = df[(hhmm >= "09:30") & (hhmm < "16:00")]
        self.by_day = {d: g["volume"].values for d, g in rth.groupby(rth.index.strftime("%Y-%m-%d"))}
        self.days = sorted(self.by_day)

    def at(self, date, n_complete):
        if n_complete < 1 or date not in self.by_day:
            return None
        today = float(self.by_day[date][:n_complete].sum())
        prior = [float(self.by_day[d][:n_complete].sum())
                 for d in reversed([d for d in self.days if d < date]) if len(self.by_day[d]) >= n_complete]
        prior = prior[:RVOL_DAYS]
        if len(prior) < 5 or sum(prior) <= 0:
            return None
        return today / (sum(prior) / len(prior))


# -------------------------------------------------------------------------- signals
def tjl_signal(date, rth, pre, lv, rvol):
    """First Trend Join Long entry of the day: (time, price, stop, extra) or None."""
    if lv is None or rth.empty or lv["prior_close"] <= lv["sma200"]:
        return None
    gap = (rth["open"].iloc[0] / lv["prior_close"] - 1) * 100
    if gap < MIN_GAP:
        return None
    pre_high = float(pre["high"].max()) if not pre.empty else None
    close_t = time_gate.market_close(pd.Timestamp(date).date())
    entries_end = min(time_gate.ENTRIES_END_OLD, time_gate._minus(close_t, time_gate.ENTRIES_STOP_BEFORE_CLOSE))
    for k in range(1, len(rth)):
        t = rth.index[k] + BAR          # signal known when bar k closes
        if t.time() < time_gate.ENTRIES_START_OLD or t.time() >= entries_end:
            continue
        px = float(rth["close"].iloc[k])
        if not (px > lv["prior_high"] and px > rth["high"].iloc[:k].max()
                and (pre_high is None or px > pre_high)):
            continue
        rv = rvol.at(date, k + 1)
        if rv is None or rv < MIN_RVOL:
            continue
        stop = round(float(rth["low"].iloc[:k + 1].min()) * 0.99, 2)
        return t, px, stop, {"gap": round(gap, 2), "rvol": round(rv, 2)}
    return None


def orb_signal(date, rth, pre, lv, rvol):
    """First Skip Opening Trap entry of the day, using the live bot's check_entry()."""
    if lv is None or rth.empty:
        return None
    close_t = time_gate.market_close(pd.Timestamp(date).date())
    entries_end = min(time_gate.ENTRIES_CUTOFF, time_gate._minus(close_t, time_gate.ENTRIES_STOP_BEFORE_CLOSE))
    for k in range(len(rth)):
        t = rth.index[k] + BAR
        if t.time() < time_gate.MANAGE_ONLY_AM_END or t.time() >= entries_end:
            continue
        upto = rth.iloc[:k + 1]
        px = float(upto["close"].iloc[-1])
        r = filters.check_entry(lv, upto, px, MIN_GAP, ORB_CFG, t)
        if r.reasons.get("orb", {}).get("state") == "failed":
            return None
        if not r.passed:
            continue
        rv = rvol.at(date, k + 1)
        if rv is None or rv < MIN_RVOL:
            continue
        o = r.reasons["orb"]
        return t, px, r.reasons["initial_stop"], {"gap": r.reasons["gap_pct_value"], "rvol": round(rv, 2),
                                                  "or_high": o["or_high"], "or_low": o["or_low"]}
    return None


# ---------------------------------------------------------------------------- exits
@dataclass
class Trade:
    strategy: str
    date: str
    symbol: str
    entry_time: str
    entry: float
    stop: float
    qty: int
    extra: dict
    sales: list = field(default_factory=list)   # (time, qty, price, reason)

    @property
    def r_unit(self):
        return self.entry - self.stop

    def pnl(self):
        gross = sum((p - self.entry) * q for _, q, p, _ in self.sales)
        return gross - COMMISSION * (1 + len(self.sales))

    def r_multiple(self):
        return self.pnl() / (self.r_unit * self.qty) if self.r_unit > 0 else 0.0

    def exit_reason(self):
        return self.sales[-1][3] if self.sales else ""


def simulate_exits(tr: Trade, rth: pd.DataFrame, entry_t, failed_breakout_exit: bool):
    close_t = time_gate.market_close(pd.Timestamp(tr.date).date())
    force_at = time_gate._minus(close_t, time_gate.FORCE_CLOSE_BEFORE_CLOSE)
    entry, R = tr.entry, tr.r_unit
    rem, stop = tr.qty, tr.stop
    partial = be = False
    sell_next_open = None
    completed_lows = list(rth[rth.index < entry_t]["low"].values)
    for ts, b in rth[rth.index >= entry_t].iterrows():
        o, h, l, c = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        if (ts + timedelta(minutes=1)).time() >= force_at:     # 15:51 falls inside the 15:50 bar
            tr.sales.append((ts.strftime("%H:%M"), rem, o * (1 - SLIP), "end_of_day"))
            return
        if sell_next_open:
            tr.sales.append((ts.strftime("%H:%M"), rem, o * (1 - SLIP), sell_next_open))
            return
        if l <= stop:
            fill = min(o, stop) * (1 - SLIP)
            reason = ("stop_breakeven_or_trail" if stop >= entry * 0.99 - 1e-9 else "stop_initial")
            tr.sales.append((ts.strftime("%H:%M"), rem, fill, reason))
            return
        new_stop = stop
        if not partial and h >= entry + 0.75 * R:
            q = math.ceil(rem / 3)
            tr.sales.append((ts.strftime("%H:%M"), q, max(o, entry + 0.75 * R) * (1 - SLIP), "partial_0.75R"))
            rem -= q
            partial = True
            new_stop = max(new_stop, round(entry * 0.99, 2))
        was_be = be
        if not be and h >= entry + R:
            be = True
            new_stop = max(new_stop, round(entry, 2))
        completed_lows.append(l)
        if was_be:
            new_stop = max(new_stop, round(min(completed_lows[-3:]) - 0.01, 2))
        stop = new_stop
        if failed_breakout_exit and c < tr.extra["or_high"]:
            sell_next_open = "failed_breakout"
    if rem:
        last = rth.iloc[-1]
        tr.sales.append((rth.index[-1].strftime("%H:%M"), rem, float(last["close"]) * (1 - SLIP), "end_of_data"))


# ------------------------------------------------------------------------------ run
def run(start=None, end=None):
    daily, intraday, cands = load()
    if start:
        cands = cands[cands["date"] >= start]
    if end:
        cands = cands[cands["date"] <= end]
    rvols, trades = {}, []
    for date, day_cands in cands.groupby("date"):
        for strat, signal_fn, fb_exit in (("Trend Join Long", tjl_signal, False),
                                          ("Skip Opening Trap", orb_signal, False),
                                          ("Skip Opening Trap + failed-breakout exit", orb_signal, True)):
            signals = []
            for sym in day_cands["symbol"]:
                if sym not in intraday or sym not in daily:
                    continue
                pre, rth = split_day(intraday[sym], date)
                if len(rth) < 10:
                    continue
                if sym not in rvols:
                    rvols[sym] = RVol(intraday[sym])
                sig = signal_fn(date, rth, pre, levels_for(daily[sym], date), rvols[sym])
                if sig:
                    signals.append((sig[0], sym, sig, rth))
            for t, sym, (t, px, stop, extra), rth in sorted(signals, key=lambda x: x[0])[:MAX_TRADES_PER_DAY]:
                entry = px * (1 + SLIP)
                R = entry - stop
                if R <= 0:
                    continue
                qty = min(math.floor(NAV * RISK_PCT / 100 / R), math.floor(MAX_POS_USD / entry))
                if qty <= 0:
                    continue
                tr = Trade(strat, date, sym, t.strftime("%H:%M"), entry, stop, qty, extra)
                simulate_exits(tr, rth, t, fb_exit)
                trades.append(tr)
    return trades, cands


def summarize(trades, cands):
    RESULTS.mkdir(exist_ok=True)
    rows = [{"strategy": t.strategy, "date": t.date, "symbol": t.symbol, "entry_time": t.entry_time,
             "entry": round(t.entry, 4), "stop": t.stop, "qty": t.qty, "risk_usd": round(t.r_unit * t.qty, 2),
             "pnl_usd": round(t.pnl(), 2), "r_multiple": round(t.r_multiple(), 2), "exit_reason": t.exit_reason(),
             "exits": "; ".join(f"{tm} {q}@{p:.2f} {why}" for tm, q, p, why in t.sales),
             **{k: v for k, v in t.extra.items()}} for t in trades]
    df = pd.DataFrame(rows)
    df.to_csv(RESULTS / "trades.csv", index=False)

    days = sorted(cands["date"].unique())
    out = []
    for strat in ("Trend Join Long", "Skip Opening Trap", "Skip Opening Trap + failed-breakout exit"):
        d = df[df["strategy"] == strat] if not df.empty else df
        daily_pnl = d.groupby("date")["pnl_usd"].sum().reindex(days, fill_value=0.0) if len(d) else pd.Series(0.0, index=days)
        equity = daily_pnl.cumsum()
        dd = (equity - equity.cummax()).min()
        wins, losses = d[d["pnl_usd"] > 0], d[d["pnl_usd"] <= 0]
        streak = cur = 0
        for p in d.sort_values(["date", "entry_time"])["pnl_usd"]:
            cur = cur + 1 if p <= 0 else 0
            streak = max(streak, cur)
        gross_win, gross_loss = wins["pnl_usd"].sum(), -losses["pnl_usd"].sum()
        out.append({
            "strategy": strat, "days": len(days), "trades": len(d),
            "win_rate_pct": round(100 * len(wins) / len(d), 1) if len(d) else 0,
            "net_pnl_usd": round(d["pnl_usd"].sum(), 2),
            "avg_pnl_usd": round(d["pnl_usd"].mean(), 2) if len(d) else 0,
            "avg_win_usd": round(wins["pnl_usd"].mean(), 2) if len(wins) else 0,
            "avg_loss_usd": round(losses["pnl_usd"].mean(), 2) if len(losses) else 0,
            "avg_r": round(d["r_multiple"].mean(), 2) if len(d) else 0,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
            "max_drawdown_usd": round(float(dd), 2),
            "worst_losing_streak": streak,
            "commissions_usd": round(COMMISSION * sum(1 + len(t.sales) for t in trades if t.strategy == strat), 2),
            "exit_reasons": d["exit_reason"].value_counts().to_dict() if len(d) else {},
        })
        daily_pnl.rename(strat).to_frame().to_csv(RESULTS / f"daily_{strat.replace(' ', '_').lower()}.csv")
    summary = pd.DataFrame(out)
    summary.to_csv(RESULTS / "summary.csv", index=False)
    return summary, df


if __name__ == "__main__":
    start = sys.argv[1] if len(sys.argv) > 1 else None
    end = sys.argv[2] if len(sys.argv) > 2 else None
    trades, cands = run(start, end)
    summary, df = summarize(trades, cands)
    pd.set_option("display.width", 200, "display.max_columns", 30)
    print(f"test days: {cands['date'].min()} .. {cands['date'].max()} ({cands['date'].nunique()} days), "
          f"{len(cands)} watchlist stock-days")
    print(summary.T.to_string())
