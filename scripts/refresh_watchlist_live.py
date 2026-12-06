#!/usr/bin/env python3
"""Rebuilds state/watchlist.json for TODAY from Yahoo Finance's public chart API, with no
dependency on this Mac, the Claude IBKR connector, or any scheduled Claude session -- runs
standalone on the VM via cron, replacing the Mac-based "ibkr-watchlist-refresh" scheduled
task.

Added 2026-12-04 after the Mac-based refresh silently failed to reach the VM on
2026-12-03 (it wrote to this Mac's local state/watchlist.json, which cycle.py on the VM
never saw, costing ~50 minutes of that day's entry window). That task's job was always to
build a rough candidate list -- cycle.py's own src/filters.py/src/marketdata.py already
fetch each candidate's own full daily history and apply the real, precise filters (D1-D5,
I1-I3) before ever entering a trade. So this script only needs to reproduce IBKR screener
100's rough pre-filter (gap >= 3% today, price > $3, avg volume > the live
min_avg_volume_shares from config/strategy.json) cheaply and reliably -- it deliberately
does NOT try to recompute EMA200/ADR/EMA20-50 itself; that would duplicate what cycle.py
already does per symbol every cycle.

Uses `requests` directly against Yahoo's chart API (query1.finance.yahoo.com) instead of
the yfinance package: on this VM, yfinance's curl_cffi-based HTTP backend took ~10 CPU-
seconds per single-symbol request (TLS-impersonation overhead, not network latency -- a
plain `requests` call or `curl` to the identical URL took ~0.2-1s), which would have made
a 3,000+ symbol scan take hours. A direct call to the same public endpoint `requests` uses
elsewhere in this project avoids that entirely.

Universe source: backtest/data/universe.csv, a ~3,100-symbol snapshot of US-listed stocks
with market cap and sector (already filtered to real stocks, no ETFs, each already above
roughly the $500M market-cap floor). It's a point-in-time snapshot (market caps will
drift slowly), which is fine for this purpose -- the gap/volume numbers that actually
decide today's candidates are always fetched fresh, never from this file.

Scheduling: this VM's cron does not honor CRON_TZ (confirmed empirically 2026-12-03 -- a
test job scheduled under CRON_TZ=America/New_York never fired at the expected UTC-
equivalent minute, and `man 5 crontab` on this box has no CRON_TZ section at all, unlike
newer cron builds). Rather than hardcode a UTC time that silently drifts by an hour across
the US DST transitions, the cron entry fires every few minutes across a UTC band wide
enough to cover both EST and EDT (see deploy/linux-vm or the crontab itself), and this
script's own main() only does real work once the US/Eastern clock is actually in the
TRIGGER_WINDOW below and today's watchlist isn't already written -- every other firing in
that band is a fast, harmless no-op.

Also pushes the resulting candidate list to Telegram (added 2026-12-04, same bot/chat as
send_eod_report.py) right after writing the file, so the day's qualified watchlist shows up
on the phone a few minutes after the open. A Telegram failure here is logged but never
blocks the watchlist write itself, which is the part cycle.py actually depends on.

Restricted to NASDAQ- and NYSE-listed common stocks (added 2026-12-07, see
ALLOWED_EXCHANGES) -- drops AMEX, NYSE Arca-listed ETFs, OTC, and foreign-exchange
listings. The listing exchange isn't in backtest/data/universe.csv, so this is read per
symbol from the same Yahoo Finance chart response already fetched for gap/volume (meta
.exchangeName), at no extra API cost.

Usage: python3 scripts/refresh_watchlist_live.py [--dry-run]
  --dry-run: ignore the trigger window/idempotency guard, always scan, and print the
  candidate list instead of writing state/watchlist.json or sending to Telegram.
"""
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src import config as live_config  # noqa: E402

ET = ZoneInfo("America/New_York")
UNIVERSE_CSV = ROOT / "backtest" / "data" / "universe.csv"
WATCHLIST_PATH = ROOT / "state" / "watchlist.json"
CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
HEADERS = {"User-Agent": "Mozilla/5.0"}

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

MIN_GAP_PCT = live_config.STRATEGY["entry_filters"]["D3_gap_pct"]["min_gap_pct"]
MIN_PRICE = live_config.STRATEGY["universe_filters"]["min_price_usd"]
MIN_AVG_VOLUME = live_config.STRATEGY["universe_filters"]["min_avg_volume_shares"]
FIXED_INCLUDES = live_config.STRATEGY["universe_filters"]["always_include"]
MAX_WORKERS = 6  # the VM has only 2 shared vCPUs (also running IB Gateway + cycle.py);
# 16 concurrent threads pushed load average to 6+ and briefly destabilized SSH
MAX_RESULTS = 40  # keep the watchlist a manageable size; cycle.py filters further anyway

# Added 2026-12-07: restrict candidates to NASDAQ- and NYSE-listed common stocks (the two
# primary US listing exchanges), excluding AMEX, NYSE Arca-listed ETFs, OTC, and foreign
# exchanges. Yahoo's chart API meta.exchangeName short codes: NMS/NGM/NCM are the three
# Nasdaq tiers (Global Select/Global Market/Capital Market), NYQ is the NYSE main board.
ALLOWED_EXCHANGES = {"NMS", "NGM", "NCM", "NYQ"}
TRIGGER_WINDOW = (dtime(9, 33), dtime(9, 58))  # ET; after the 09:30 open settles, before
# cycle.py's 09:50 entries_allowed cutoff (a few minutes' margin either side)


def already_fresh(now_et):
    if not WATCHLIST_PATH.exists():
        return False
    try:
        existing = json.loads(WATCHLIST_PATH.read_text())
    except Exception:
        return False
    return str(existing.get("generated_at_et", "")).startswith(now_et.strftime("%Y-%m-%d"))


def load_universe():
    df = pd.read_csv(UNIVERSE_CSV)
    return sorted(df["symbol"].dropna().unique().tolist())


def fetch_symbol(session, symbol):
    """Returns {"gap_pct": float, "avg_volume": float, "price": float, "exchange": str} or
    None if this symbol's data couldn't be fetched/parsed cleanly."""
    try:
        r = session.get(CHART_URL.format(symbol=symbol), params={"interval": "1d", "range": "2mo"},
                         headers=HEADERS, timeout=10)
        if r.status_code != 200:
            return None
        result = r.json()["chart"]["result"][0]
        exchange = result.get("meta", {}).get("exchangeName")
        quote = result["indicators"]["quote"][0]
        opens, closes, volumes = quote["open"], quote["close"], quote["volume"]
        rows = [(o, c, v) for o, c, v in zip(opens, closes, volumes)
                if o is not None and c is not None and v is not None]
        if len(rows) < 15:
            return None
        today_open = float(rows[-1][0])
        prior_close = float(rows[-2][1])
        if prior_close <= 0:
            return None
        gap_pct = (today_open / prior_close - 1) * 100
        avg_volume = float(pd.Series([row[2] for row in rows[-21:-1]]).mean())  # trailing ~20 sessions
        return {"gap_pct": gap_pct, "avg_volume": avg_volume, "price": today_open, "exchange": exchange}
    except Exception:
        return None


def build_candidates():
    universe = load_universe()
    results = {}
    t0 = time.time()
    with requests.Session() as session, ThreadPoolExecutor(max_workers=MAX_WORKERS) as pool:
        futures = {pool.submit(fetch_symbol, session, sym): sym for sym in universe}
        done = 0
        for fut in as_completed(futures):
            sym = futures[fut]
            done += 1
            v = fut.result()
            if v is not None:
                results[sym] = v
            if done % 500 == 0:
                print(f"  ...{done}/{len(universe)} scanned, {time.time() - t0:.0f}s elapsed", flush=True)

    survivors = [
        {"symbol": sym, "gap_pct": round(v["gap_pct"], 2)}
        for sym, v in results.items()
        if v["gap_pct"] >= MIN_GAP_PCT and v["price"] > MIN_PRICE and v["avg_volume"] > MIN_AVG_VOLUME
        and v["exchange"] in ALLOWED_EXCHANGES
    ]
    survivors.sort(key=lambda c: c["gap_pct"], reverse=True)
    survivors = survivors[:MAX_RESULTS]

    have = {c["symbol"] for c in survivors}
    for sym in FIXED_INCLUDES:
        if sym not in have:
            survivors.append({"symbol": sym, "gap_pct": None})
    return survivors, len(universe), len(results)


def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set in .env")
    r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                       data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    r.raise_for_status()
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram API error: {body}")


def format_watchlist_message(candidates, date_str):
    lines = [f"<b>Qualified Watchlist -- {date_str}</b> ({len(candidates)} candidates)"]
    for c in candidates:
        gap_part = f" {c['gap_pct']:+.1f}%" if c["gap_pct"] is not None else ""
        lines.append(f"{c['symbol']}{gap_part}")
    return "\n".join(lines)


def main():
    dry_run = "--dry-run" in sys.argv
    now_et = datetime.now(ET)
    if not dry_run:
        if now_et.weekday() >= 5:
            print(f"{now_et}: weekend, skipping")
            return
        if not (TRIGGER_WINDOW[0] <= now_et.time() <= TRIGGER_WINDOW[1]):
            print(f"{now_et}: outside today's trigger window {TRIGGER_WINDOW}, skipping")
            return
        if already_fresh(now_et):
            print(f"{now_et}: today's watchlist is already fresh, skipping")
            return

    t0 = time.time()
    candidates, universe_size, scanned_ok = build_candidates()
    elapsed = time.time() - t0
    generated_at_et = datetime.now(ET).isoformat()

    payload = {"generated_at_et": generated_at_et, "candidates": candidates}
    print(f"universe={universe_size} scanned_ok={scanned_ok} candidates={len(candidates)} "
          f"elapsed={elapsed:.1f}s")
    print([c["symbol"] for c in candidates])

    if dry_run:
        return
    WATCHLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    with open(WATCHLIST_PATH, "w") as f:
        json.dump(payload, f, indent=2)
    print(f"wrote {WATCHLIST_PATH}")

    try:
        send_telegram(format_watchlist_message(candidates, now_et.strftime("%Y-%m-%d")))
        print("sent watchlist to Telegram")
    except Exception as e:
        print(f"Telegram send failed (watchlist file was still written OK): {e!r}")


if __name__ == "__main__":
    main()
