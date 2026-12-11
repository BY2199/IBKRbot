"""Price/bar data via yfinance (free, ~1min-delayed) -- used instead of IBKR's own feed
because this paper account has no live market data subscription (IB Gateway returns
error 354 / delayed-only otherwise, which is too stale for a 5-minute strategy).
ib_async is still used for account NAV and all order execution.
"""
import json
import os

import pandas as pd
import yfinance as yf

from src.config import STATE_DIR
from src.time_gate import today_et_date_str

DAILY_CACHE = STATE_DIR / "daily_levels_cache.json"


def _lower_cols(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [c.lower() for c in df.columns]
    return df


def daily_bars(symbol: str, lookback="300d") -> pd.DataFrame:
    """Daily OHLCV, oldest first. Used for D1 (prior day high) and D2 (200-day SMA)."""
    df = yf.Ticker(symbol).history(period=lookback, interval="1d", auto_adjust=False)
    return _lower_cols(df)


def daily_levels(symbol: str, adr_lookback_days: int = 20):
    """{'prior_high', 'prior_close', 'sma200', 'adr_pct', 'ema20', 'ema50'} from completed
    daily bars before today, or None if there are fewer than 200 prior sessions. Cached per
    symbol per ET day in state/daily_levels_cache.json, because cycle.py runs every minute
    and these values can't change during the day. adr_pct (D4, added 2026-12-02) is the
    average of (high - low) / close * 100 over the `adr_lookback_days` sessions before
    today. ema20/ema50 (D5, added 2026-12-02) are the 20- and 50-day EMAs of the close,
    for a bullish-trend-alignment check (ema20 > ema50) -- all reuse this same fetch, no
    extra network cost."""
    today_str = today_et_date_str()
    try:
        cache = json.loads(DAILY_CACHE.read_text())
    except (FileNotFoundError, ValueError):
        cache = {}
    if cache.get("date") != today_str:
        cache = {"date": today_str, "levels": {}}
    if symbol in cache["levels"]:
        return cache["levels"][symbol]

    df = daily_bars(symbol)
    prior = df[df.index.strftime("%Y-%m-%d") < today_str]
    levels = None
    if len(prior) >= 200:
        adr_window = prior.tail(adr_lookback_days)
        adr_pct = float(((adr_window["high"] - adr_window["low"]) / adr_window["close"] * 100).mean())
        ema20 = float(prior["close"].ewm(span=20, adjust=False).mean().iloc[-1])
        ema50 = float(prior["close"].ewm(span=50, adjust=False).mean().iloc[-1])
        levels = {
            "prior_high": float(prior["high"].iloc[-1]),
            "prior_close": float(prior["close"].iloc[-1]),
            "sma200": float(prior["close"].tail(200).mean()),
            "adr_pct": round(adr_pct, 2),
            "ema20": round(ema20, 4),
            "ema50": round(ema50, 4),
        }
    cache["levels"][symbol] = levels
    tmp = DAILY_CACHE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cache, indent=1))
    os.replace(tmp, DAILY_CACHE)
    return levels


def intraday_bars(symbol: str, include_premarket: bool) -> pd.DataFrame:
    """Today's 5-minute bars, oldest first. Used for D3 (gap), I1 (premarket high), I2 (today's high so far)."""
    df = yf.Ticker(symbol).history(period="2d", interval="5m", prepost=include_premarket, auto_adjust=False)
    return _lower_cols(df)


def intraday_history(symbol: str, period: str = "30d") -> pd.DataFrame:
    """Regular-session 5-minute bars for the last `period` (today included), oldest first.
    Used by the smart-money strategy for today's bars and its per-time-slot average volume
    in one fetch (14 prior sessions needed; 30 calendar days covers that with holidays)."""
    df = _lower_cols(yf.Ticker(symbol).history(period=period, interval="5m", prepost=False,
                                                auto_adjust=False))
    if df.empty:
        return df
    hhmm = df.index.strftime("%H:%M")
    return df[(hhmm >= "09:30") & (hhmm < "16:00")]


def premarket_high(symbol: str):
    """Today's premarket session high (5-minute bars before 09:30 ET), or None if there's
    no premarket data today. Used for I1 (added 2026-12-02 per user request): price must
    be making a fresh high relative to the premarket session, not just the opening range."""
    df = intraday_bars(symbol, include_premarket=True)
    if df.empty:
        return None
    today_str = today_et_date_str()
    today = df[df.index.strftime("%Y-%m-%d") == today_str]
    if today.empty:
        return None
    pre = today[today.index.strftime("%H:%M") < "09:30"]
    if pre.empty:
        return None
    return float(pre["high"].max())


def relative_volume(symbol: str, lookback_days: int = 20):
    """Time-of-day relative volume (I3): today's regular-session volume so far, divided by
    the average volume over the same opening stretch of the previous `lookback_days` sessions.

    Uses 5-minute bars. Today's last bar is still forming, so with n bars today the
    comparison uses today's first n-1 bars against the first n-1 bars of each prior day.
    Prior days with fewer bars (half days, missing data) are skipped. Returns
    (rvol, details) where rvol is None if there isn't enough data to judge.

    The minimum number of comparable prior days required is min(5, lookback_days) --
    lowered from a flat 5 on 2026-12-02 per user request to set lookback_days=1 (compare
    only to yesterday). With a flat floor of 5, lookback_days=1 would always collect at
    most 1 prior day and this would always return None, permanently failing I3 -- this
    scales the floor down so a short lookback is actually usable, at the cost of a much
    noisier (1-day) average than the default 20-day window.
    """
    df = yf.Ticker(symbol).history(period="45d", interval="5m", prepost=False, auto_adjust=False)
    df = _lower_cols(df)
    if df.empty:
        return None, {"reason": "no 5-minute data"}

    today_str = today_et_date_str()
    dates = df.index.strftime("%Y-%m-%d")
    today = df[dates == today_str]
    n = len(today) - 1  # complete bars only
    if n < 1:
        return None, {"reason": "no completed bars today yet"}
    today_vol = float(today["volume"].iloc[:n].sum())

    prior_sums = []
    for d in sorted(set(dates[dates < today_str]), reverse=True):
        day = df[dates == d]
        if len(day) >= n:
            prior_sums.append(float(day["volume"].iloc[:n].sum()))
        if len(prior_sums) >= lookback_days:
            break
    min_comparable_days = min(5, lookback_days)
    if len(prior_sums) < min_comparable_days:
        return None, {"reason": f"only {len(prior_sums)} comparable prior days"}

    avg = sum(prior_sums) / len(prior_sums)
    if avg <= 0:
        return None, {"reason": "zero average volume"}
    rvol = today_vol / avg
    return rvol, {"bars": n, "today_volume": int(today_vol), "avg_volume": int(avg),
                  "days_compared": len(prior_sums)}


def current_price(symbol: str) -> float:
    df = yf.Ticker(symbol).history(period="1d", interval="1m", prepost=True)
    if df.empty:
        raise RuntimeError(f"yfinance returned no recent data for {symbol}")
    return float(df["Close"].iloc[-1])


def intraday_vwap(rth_today: pd.DataFrame) -> pd.Series:
    """Session VWAP as of each regular-session 5-minute bar's close, for the
    strategy_orb_vwap.json entry trigger (src/filters_orb_vwap.py). Pure computation on
    bars already fetched by intraday_bars() -- no extra network call, no new data source.

    VWAP resets at the start of the regular session (09:30 ET) each day, which is why the
    caller passes only today's RTH bars, not the premarket ones -- premarket volume would
    skew the VWAP away from how it's quoted everywhere (TradingView, most brokers) and
    most momentum/VWAP-reclaim setups are defined against the RTH-only session VWAP.
    Returns an empty Series if rth_today is empty.
    """
    if rth_today.empty:
        return pd.Series(dtype=float)
    typical = (rth_today["high"] + rth_today["low"] + rth_today["close"]) / 3
    cum_pv = (typical * rth_today["volume"]).cumsum().astype(float)
    cum_vol = rth_today["volume"].cumsum().astype(float).where(lambda s: s != 0)
    return cum_pv / cum_vol
