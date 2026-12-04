#!/usr/bin/env python3
"""Sends a Telegram alert the moment cycle.py logs a new ENTRY row to trades_log.csv, with
no dependency on this Mac or any Claude session -- runs standalone on the VM via cron,
alongside send_eod_report.py and refresh_watchlist_live.py.

Scope: ENTRY rows only. PARTIAL/EXIT/FORCE_CLOSE rows are intentionally not alerted here --
they're already summarized in the daily EOD report (send_eod_report.py); this script is
just the "we're in a trade" ping.

Tracks progress via state/trades_notified.json (just {"rows_seen": N}, a count of
trades_log.csv rows already processed) rather than a date, since the log is cumulative
across days. Only counts a row as "seen" once it parses with a non-empty symbol/action, so
a read that lands mid-write on the last line simply doesn't advance past it -- the next
run (one minute later) picks it up cleanly.

Scheduling: runs every minute via cron (same cadence as cycle.py itself), gated internally
to the trading-session window below -- cheap enough (one small CSV read) to not need the
UTC-band trick the other VM scripts use for their once-a-day jobs.

Usage: python3 scripts/notify_trades.py [--dry-run]
  --dry-run: ignore the trigger window, scan all unseen ENTRY rows and print them instead
  of sending to Telegram or advancing the marker.
"""
import csv
import json
import os
import sys
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

ROOT = Path(__file__).resolve().parent.parent
ET = ZoneInfo("America/New_York")
TRADES_LOG = ROOT / "state" / "trades_log.csv"
MARKER = ROOT / "state" / "trades_notified.json"
TRIGGER_WINDOW = (dtime(9, 25), dtime(16, 10))  # ET; covers the whole trading session with margin

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")


def load_marker():
    if not MARKER.exists():
        return 0
    try:
        return int(json.loads(MARKER.read_text()).get("rows_seen", 0))
    except Exception:
        return 0


def save_marker(rows_seen):
    MARKER.write_text(json.dumps({"rows_seen": rows_seen}))


def read_rows():
    if not TRADES_LOG.exists():
        return []
    with open(TRADES_LOG, newline="") as f:
        return list(csv.DictReader(f))


def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set in .env")
    r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                       data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    r.raise_for_status()
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram API error: {body}")


def format_entry(row):
    stop_part = f" stop {row['stop']}" if row.get("stop") else ""
    return (f"\U0001F7E2 <b>ENTRY</b> {row['symbol']} {row['side']} "
            f"{row['quantity']}sh @ {row['price']}{stop_part}")


def main():
    dry_run = "--dry-run" in sys.argv
    now_et = datetime.now(ET)

    if not dry_run:
        if now_et.weekday() >= 5:
            print(f"{now_et}: weekend, skipping")
            return
        if not (TRIGGER_WINDOW[0] <= now_et.time() <= TRIGGER_WINDOW[1]):
            print(f"{now_et}: outside trading session window {TRIGGER_WINDOW}, skipping")
            return

    rows = read_rows()
    seen = 0 if dry_run else load_marker()
    new_rows = rows[seen:]

    processed = 0
    for row in new_rows:
        if not row.get("symbol") or not row.get("action"):
            break  # likely mid-write on the last line; stop here, retry next run
        processed += 1
        if row["action"] != "ENTRY":
            continue
        text = format_entry(row)
        print(text)
        if not dry_run:
            send_telegram(text)

    if not dry_run and processed:
        save_marker(seen + processed)


if __name__ == "__main__":
    main()
