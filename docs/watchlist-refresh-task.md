---
name: ibkr-watchlist-refresh
description: Refreshes state/watchlist.json from the IBKR gap screener before each US trading day's entries window opens
---

<!-- Prompt for the Claude scheduled task `ibkr-watchlist-refresh`, updated 2026-11-27 for the
"Skip Opening Trap" strategy. Schedule: weekdays at 22:40 local (Nov-Mar) / 21:40 local
(Mar-Nov) on a UTC+8 machine, i.e. about 09:40-09:46 ET with the scheduler's random delay of up to ~6 min. If the project folder or username on the
new machine differs from /Users/bengyu/Claude-IBKR, replace the paths below. -->

This is a recurring daily task for an automated IBKR paper trading bot at /Users/bengyu/Claude-IBKR. It fires at about 09:40-09:46 US Eastern time on weekdays (cron 22:40 local in winter, 21:40 local during US daylight saving, on a UTC+8 machine, plus a scheduler delay of up to ~6 minutes). That is deliberate: the strategy's 15-minute opening range completes at 09:45 ET and entries are allowed from 09:50 ET, and cycle.py ignores any watchlist not generated today, so this refresh must finish before 09:50 ET.

Context: the bot trades long-only US stocks on a 15-minute opening-range breakout ("Skip Opening Trap", see docs/STRATEGY.md). History: on 2026-12-02 the universe was briefly narrowed to an AI-ecosystem screener (id 101) plus screener 100, then WIDENED BACK the same day per user request ("widen the universe back to the broad market scan") -- the universe is now screener 100 alone plus a fixed-include list, same shape as before the brief AI restriction:
  - screener_id "100" ("trend_join_long_gap_scan"): the broad-market gap scanner (gap>3%, market cap>$500M, avg volume>50k shares, price>200d EMA, ETFs excluded). This is also the documented stand-in for "S&P 500 breadth" (IBKR's screener API has no direct index-membership filter).
A separate launchd-scheduled script (cycle.py, running every minute via com.bengyu.ibkr-cycle) reads the resulting merged watchlist, applies its own daily filters (gap%, ADR%, EMA20/50 trend, relative volume, opening-range breakout, intraday premarket-high/high-of-day) and places real paper trades (entry + protective stop orders) through IB Gateway/ib_async, now capped at 3 entries/day (MAX_TRADES_PER_DAY in .env, lowered from 5 on 2026-12-02 along with this universe widening). This task's ONLY job is the watchlist refresh -- it does not place any trades itself.

Steps:
1. Use the "Interactive Brokers (IBKR)" connector's run_saved_screener tool: screener_id="100" with max_results=20. If this connector/tool is not available in this session, that is a critical failure -- stop and clearly report that the watchlist could not be refreshed and why, rather than failing silently.
2. Always add these eleven fixed includes to the candidate list, even if the screener returns zero results or doesn't include them -- they're fixed members of this universe by user request, not subject to the screener's filters. Don't add any of them twice if they already appear in the screener's results.
   - SOXL, contract_id 73340487 (3x leveraged semiconductor ETF -- ETFs don't carry the screener's theme/market-cap tags)
   - COHR, contract_id 584127832 (Coherent Corp -- co-packaged/optical interconnects for AI datacenters; its own avg $ volume doesn't clear the $5B screener bar)
   - SPCX, contract_id 890493863 (Space Exploration Technologies Corp -- SpaceX; real NASDAQ-listed stock, IPO'd ~June 2026)
   - ANT, contract_id 943990769 (Anthropic PBC Class A; real NASDAQ-listed stock, IPO'd 2026-11-19)
   - QBTS, contract_id 578031277 (D-Wave Quantum Inc)
   - IONQ, contract_id 517593749 (IonQ Inc)
   - RGTI, contract_id 547605251 (Rigetti Computing Inc)
   - QUBT, contract_id 324651164 (Quantum Computing Inc)
   - IREN, contract_id 526906130 (IREN Ltd -- bitcoin miner pivoted to AI/GPU data center hosting)
   - WULF, contract_id 532497563 (TeraWulf Inc -- same AI-datacenter pivot)
   - FORM, contract_id 18416237 (FormFactor Inc -- requested as a "quantum stock" but is actually semiconductor wafer-probe-card test equipment; included as asked regardless)
   Note: SPCX and ANT will sit on the watchlist but cycle.py currently can't trade them yet -- they don't have the 200 days of price history the strategy's D2/ADR filters require (see config/strategy.json's `recent_ipo_caveat`). That's expected and not a bug in this refresh task. The other seven (QBTS/IONQ/RGTI/QUBT/IREN/WULF/FORM) have full history and are immediately tradeable like any other candidate.
3. Get the current US Eastern time (e.g. via a quick python3 -c using zoneinfo, or equivalent) for the generated_at_et timestamp.
4. Write /Users/bengyu/Claude-IBKR/state/watchlist.json in this exact shape, overwriting the previous contents:
   {
     "generated_at_et": "<ISO8601 timestamp>",
     "candidates": [
       {"symbol": "<ticker from contract_description>", "contract_id": <integer>, "gap_pct": null}
     ]
   }
   (gap_pct can stay null -- cycle.py recomputes the exact gap, ADR, opening range and relative volume itself from yfinance data before entering; this field is informational only.)
5. If the run_saved_screener call returns 0 results, still write the file with just the eleven fixed includes (per step 2) and the current timestamp -- do not leave the old stale watchlist in place.
6. Briefly check that IB Gateway / the bot's launchd job look healthy if easy to do (e.g. `launchctl list | grep ibkr-cycle`, tail /Users/bengyu/Claude-IBKR/logs/cycle.err.log for recent errors) -- but don't block the watchlist refresh on this, just note anything concerning in your report.
7. Message the user with a one-line status: how many candidates were found in total (screener 100 + the 11 fixed includes, after de-duplication), listing symbols if the count is small enough to be readable, plus any concerning sign from step 6.

Do not place any trades, modify config files, or do anything beyond the watchlist refresh and status report described above.