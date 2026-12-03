# Refreshing the watchlist (morning scan)

`cycle.py` is pure Python/`ib_async` and has no access to the IBKR Claude connector's
screener — MCP tools only exist inside a Claude session. So the universe scan is a
separate step: ask Claude (in a session with the "Interactive Brokers (IBKR)" connector
connected) to refresh the watchlist before the trading session starts, or anytime during
the day you want a fresh scan.

## What to ask Claude to do

> "Run the trend_join_long_gap_scan screener (id 100) and refresh state/watchlist.json"

Claude should then:

1. Call `run_saved_screener(screener_id="100", max_results=20)`.
2. For each result, take `contract_id` and `contract_description` (the ticker symbol).
3. Optionally call `get_price_snapshot(contract_id, market_data_names=["change","prior_close"])`
   per candidate to record an approximate gap % for the log (not required — `cycle.py`
   recomputes the exact gap itself from IB Gateway's own historical bars before entering).
4. Write `state/watchlist.json` in this exact shape (overwriting the previous scan):

```json
{
  "generated_at_et": "2026-11-23T09:50:00-05:00",
  "candidates": [
    {"symbol": "ABCD", "contract_id": 123456, "gap_pct": 5.2},
    {"symbol": "WXYZ", "contract_id": 789012, "gap_pct": 4.1}
  ]
}
```

`cycle.py` only trusts `symbol`; it re-derives everything else (gap %, trend, premarket
high, sizing) itself from IB Gateway data at the moment of the entry check, so a stale or
approximate `gap_pct` in the watchlist is harmless — it's informational only.

## Why this manual step instead of full automation

The screener needs live intraday data (gap %, 10-minute RVOL), so it only returns
meaningful candidates during/after market open. It's untested whether a scheduled
Claude Code task (see `mcp__scheduled-tasks`) gets the IBKR connector attached
automatically — that needs verifying before relying on it. Until confirmed, refresh the
watchlist by asking Claude directly each trading day, e.g. once around 9:50am ET and
again mid-morning if you want to catch later gappers.
