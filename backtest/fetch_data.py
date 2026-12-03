#!/usr/bin/env python3
"""Downloads the data the backtest needs into backtest/data/ (cached; re-run to refresh).

1. Universe: every US-listed stock from Nasdaq's public screener list with market cap
   >= $500M and price >= $3 (stand-in for IBKR screener 100's universe filters).
2. Daily bars (2 years, enough for a 200-day SMA before the first test day) for the whole universe -> finds each day's gap candidates.
3. 5-minute bars (yfinance's maximum, the last 60 days, incl. premarket) for every stock
   that made a day's top-20 gap list -> used to simulate the intraday rules.

Note: market cap is today's value, so the universe has a little survivorship bias.
"""
import pickle
import re
import sys
import time
from pathlib import Path

import pandas as pd
import requests
import yfinance as yf

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)
sys.path.insert(0, str(HERE.parent))
from backtest.universe_rules import daily_candidates  # noqa: E402


def universe():
    path = DATA / "universe.csv"
    if path.exists():
        return pd.read_csv(path)["symbol"].tolist()
    r = requests.get("https://api.nasdaq.com/api/screener/stocks?tableonly=true&limit=10000&download=true",
                     headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"}, timeout=60)
    rows = r.json()["data"]["rows"]
    df = pd.DataFrame(rows)
    df["marketCap"] = pd.to_numeric(df["marketCap"], errors="coerce")
    df["price"] = pd.to_numeric(df["lastsale"].str.replace("$", "", regex=False), errors="coerce")
    df = df[(df["marketCap"] >= 500e6) & (df["price"] >= 3)]
    # Plain tickers only (drops warrants/units/preferreds like ABC^A, ABC.W); BRK/B -> BRK-B.
    df["symbol"] = df["symbol"].str.strip().str.replace("/", "-", regex=False)
    df = df[df["symbol"].str.fullmatch(r"[A-Z]{1,5}(-[A-Z])?")]
    df[["symbol", "name", "marketCap", "price", "sector"]].to_csv(path, index=False)
    return df["symbol"].tolist()


def download(symbols, path, chunk, **kwargs):
    """yf.download in chunks; returns {symbol: DataFrame with lowercase columns}."""
    if path.exists():
        with open(path, "rb") as f:
            return pickle.load(f)
    out = {}
    for i in range(0, len(symbols), chunk):
        part = symbols[i:i + chunk]
        for attempt in range(3):
            try:
                df = yf.download(part, group_by="ticker", threads=True, progress=False,
                                 auto_adjust=False, **kwargs)
                break
            except Exception as e:
                print(f"  chunk {i}: {e!r}, retrying")
                time.sleep(10)
        else:
            continue
        for s in part:
            try:
                d = df[s] if len(part) > 1 else df
            except KeyError:
                continue
            d = d.dropna(how="all")
            if not d.empty:
                d.columns = [c.lower() for c in d.columns]
                out[s] = d
        print(f"  {min(i + chunk, len(symbols))}/{len(symbols)} symbols, {len(out)} with data", flush=True)
        time.sleep(1)
    with open(path, "wb") as f:
        pickle.dump(out, f)
    return out


def main():
    syms = universe()
    print(f"universe: {len(syms)} stocks (market cap >= $500M, price >= $3)")

    print("daily bars (2y)...")
    daily = download(syms, DATA / "daily_2y.pkl", 250, period="2y", interval="1d")

    # Which days are inside yfinance's 60-day 5-minute window?
    probe = yf.Ticker("SPY").history(period="60d", interval="5m")
    window_days = sorted(set(probe.index.strftime("%Y-%m-%d")))
    cands = daily_candidates(daily, window_days)
    cands.to_csv(DATA / "candidates.csv", index=False)
    need = sorted(set(cands["symbol"]))
    print(f"gap candidates: {len(cands)} stock-days over {cands['date'].nunique()} days, "
          f"{len(need)} unique stocks")

    print("5-minute bars (60d, with premarket)...")
    intraday = download(need, DATA / "intraday_5m_60d.pkl", 50, period="60d", interval="5m", prepost=True)
    print(f"done: {len(intraday)} stocks with 5-minute data")


if __name__ == "__main__":
    main()
