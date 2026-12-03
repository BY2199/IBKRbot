# Claude-IBKR: paper trading bot

Automated long-only gap/momentum bot for an IBKR **paper trading** account, inspired by
[humbledtrader.com's AI trading bot post](https://www.humbledtrader.com/blog/ai-trading-bot-claude-ibkr/),
adapted to use IB Gateway + `ib_async` for execution (real stop orders) and the IBKR
Claude connector for market scanning. See `docs/STRATEGY.md` for the full rules and
design decisions, `docs/SCREENER_SCAN.md` for refreshing the watchlist.

## Status

- [x] IBKR paper account confirmed reachable (via Claude connector): `DUR367846`, ~$1M simulated NAV.
- [x] Strategy/config/state files scaffolded.
- [x] Saved IBKR screener created (`trend_join_long_gap_scan`, id `100`).
- [x] IB Gateway installed, logged into paper account, API enabled on port 4002.
- [x] Python venv + dependencies installed (including yfinance -- see below).
- [x] `test_connect.py` passes.
- [x] Paper account reset to $10,000 (confirmed live: NetLiquidation $10,185.90).
- [x] `bot.py --symbol AAPL --check-only` runs end-to-end (no live trade yet; tested on a weekend, so filters correctly fail on stale/missing "today" data).
- [x] launchd scheduling installed and activated for `cycle.py` (every 1 min, all day; self-gates outside market hours).
- [ ] Verify an actual entry fires correctly on a real trading day.

**Finding:** this paper account has no live market data subscription (IB Gateway error
354 on real-time quotes). Price/bar data now comes from yfinance instead of IB Gateway's
feed (free, ~1 min delayed) -- `ib_async` is used only for account NAV and order
execution. See `docs/STRATEGY.md`.

## Setup

```bash
cd /Users/bengyu/Claude-IBKR
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Make sure IB Gateway is running, logged into the **paper** account, with the API enabled
on port 4002 (see `docs/STRATEGY.md` / chat history for the walkthrough). Then:

```bash
python test_connect.py
```

This should print `Connected: True` and your paper account's NetLiquidation value.

## Manual test (single symbol)

```bash
python bot.py --symbol NVDA --check-only   # just show filter results, no order
python bot.py --symbol NVDA                # place a real paper BUY + stop if filters pass (asks to confirm)
```

## Refreshing the watchlist

`cycle.py` reads candidates from `state/watchlist.json`, which only Claude (via the
IBKR connector's screener) can refresh — see `docs/SCREENER_SCAN.md`.

## Running a cycle manually

```bash
python cycle.py
```

Safe to run anytime — it checks the market-hours time gate first and exits immediately
if outside trading hours (no IB Gateway connection even attempted).

## Automation

Not yet installed. Plan: macOS `launchd` running `cycle.py` every 5 minutes,
continuously (the script's own time gate decides whether to actually do anything, so
it's safe to fire around the clock). Note: **US market hours fall overnight for a
Singapore-local machine** (~9:30pm/10:30pm to ~4am/5am local, depending on US DST) — the
Mac needs to stay awake and IB Gateway needs to stay logged in through that window for
anything to execute.

## Safety notes

- `src/config.py` refuses to start if `PAPER_TRADING=true` but the port looks like a
  live port (or vice versa) — a guard against ever pointing this at a real account.
- Every order placed is real (on whichever account IB Gateway is logged into) — there is
  no review-and-approve step in this path, unlike the IBKR-connector-only design that
  was considered and rejected (see chat history) for lacking real stop orders.
- This is paper trading practice, not a finished or audited trading system. Test
  thoroughly before ever considering a live account.
