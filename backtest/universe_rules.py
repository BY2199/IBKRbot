"""Rebuilds what IBKR screener 100 would have put on each day's watchlist, from daily bars.

Screener 100 (see the live run): gap >= 3% at the open, price > $3, market cap > $500M,
90-day average volume > 500k, last price above EMA(200), ETFs excluded; top 20 by a
score weighted gap x3 and 10-minute RVOL x2. Historical intraday RVOL at 09:50 isn't
available for the whole universe, so days are ranked by gap only (top 20).
"""
import pandas as pd

MIN_GAP_PCT = 3.0
MIN_PRICE = 3.0
MIN_AVG_VOLUME = 500_000
MAX_PER_DAY = 20


def daily_candidates(daily: dict, days: list) -> pd.DataFrame:
    rows = []
    days = set(days)
    for sym, d in daily.items():
        if len(d) < 201 or "open" not in d:
            continue
        d = d[["open", "high", "low", "close", "volume"]].dropna()
        dates = d.index.strftime("%Y-%m-%d")
        prev_close = d["close"].shift(1)
        gap = (d["open"] / prev_close - 1) * 100
        ema200 = d["close"].ewm(span=200, adjust=False).mean().shift(1)   # as of the prior close
        avg_vol = d["volume"].rolling(90, min_periods=60).mean().shift(1)
        ok = ((gap >= MIN_GAP_PCT) & (d["open"] > MIN_PRICE) & (avg_vol > MIN_AVG_VOLUME)
              & (d["open"] > ema200))
        for i in range(len(d)):
            if ok.iloc[i] and dates[i] in days:
                rows.append({"date": dates[i], "symbol": sym, "gap_pct": round(float(gap.iloc[i]), 2)})
    df = pd.DataFrame(rows, columns=["date", "symbol", "gap_pct"])
    if df.empty:
        return df
    df = df.sort_values(["date", "gap_pct"], ascending=[True, False])
    return df.groupby("date").head(MAX_PER_DAY).reset_index(drop=True)
