#!/usr/bin/env python3
"""Sends a short P&L report to Telegram shortly after the US market closes, with no
dependency on this Mac or any Claude session -- runs standalone on the VM via cron.

Reads today's fills from state/trades_log.csv and today's NAV/cash directly from IB
Gateway (same ib_async pattern cycle.py already uses for NetLiquidation), and pushes a
short message via the Telegram Bot API.

Scheduling: this VM's cron doesn't honor CRON_TZ (see scripts/refresh_watchlist_live.py),
so the cron entry fires every few minutes across a UTC band wide enough to cover both EST
and EDT, and this script only does real work once the US/Eastern clock is actually in
TRIGGER_WINDOW below and today's report hasn't already been sent -- every other firing in
that band is a fast, harmless no-op.

Usage: python3 scripts/send_eod_report.py [--dry-run]
  --dry-run: ignore the trigger window/idempotency guard, always build and print the
  report instead of sending it to Telegram.
"""
import csv
import json
import os
import sys
from datetime import datetime, time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from ib_async import IB

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from src import config as live_config  # noqa: E402

ET = ZoneInfo("America/New_York")
TRADES_LOG = ROOT / "state" / "trades_log.csv"
OPEN_POSITIONS = ROOT / "state" / "open_positions.json"
SENT_MARKER = ROOT / "state" / "eod_report_sent.json"
TRIGGER_WINDOW = (dtime(16, 3), dtime(16, 25))  # ET; after force_close (15:51-16:00) settles
REPORT_CLIENT_ID = 5  # distinct from cycle.py's IBKR_CLIENT_ID (2) / IBKR_EXEC_CLIENT_ID (3)

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")


def already_sent(today_str):
    if not SENT_MARKER.exists():
        return False
    try:
        return json.loads(SENT_MARKER.read_text()).get("date_et") == today_str
    except Exception:
        return False


def mark_sent(today_str):
    SENT_MARKER.write_text(json.dumps({"date_et": today_str}))


def todays_trades(today_str):
    if not TRADES_LOG.exists():
        return []
    with open(TRADES_LOG) as f:
        rows = list(csv.DictReader(f))
    return [r for r in rows if r["timestamp_et"].startswith(today_str)]


def account_nav_cash():
    ib = IB()
    ib.connect(live_config.IBKR_HOST, live_config.IBKR_PORT, clientId=REPORT_CLIENT_ID, timeout=15)
    try:
        values = {v.tag: v.value for v in ib.accountSummary()
                  if v.tag in ("NetLiquidation", "TotalCashValue")}
        return float(values.get("NetLiquidation", 0)), float(values.get("TotalCashValue", 0))
    finally:
        ib.disconnect()


def build_report(today_str):
    trades = todays_trades(today_str)
    lines = [f"<b>IBKR Paper EOD -- {today_str}</b>"]

    if not trades:
        lines.append("No trades today.")
    else:
        net_pnl = 0.0
        for r in trades:
            pnl = r.get("pnl_usd", "")
            pnl_part = ""
            if pnl:
                net_pnl += float(pnl)
                pnl_part = f" P&L {float(pnl):+.2f}"
            lines.append(f"{r['symbol']} {r['action']} {r['side']} {r['quantity']}sh @ {r['price']}{pnl_part}")
        lines.append(f"<b>Net P&L: {net_pnl:+.2f}</b>")

    try:
        open_positions = json.loads(OPEN_POSITIONS.read_text()) if OPEN_POSITIONS.exists() else {}
    except Exception:
        open_positions = {"__unreadable__": True}
    if open_positions:
        lines.append(f"⚠️ Open positions NOT flat: {list(open_positions.keys())}")
    else:
        lines.append("Positions: flat.")

    try:
        nav, cash = account_nav_cash()
        lines.append(f"NAV ${nav:,.2f} | Cash ${cash:,.2f}")
    except Exception as e:
        lines.append(f"(couldn't fetch NAV/cash: {e!r})")

    return "\n".join(lines)


def send_telegram(text):
    if not BOT_TOKEN or not CHAT_ID:
        raise RuntimeError("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set in .env")
    r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
                       data={"chat_id": CHAT_ID, "text": text, "parse_mode": "HTML"}, timeout=15)
    r.raise_for_status()
    body = r.json()
    if not body.get("ok"):
        raise RuntimeError(f"Telegram API error: {body}")


def main():
    dry_run = "--dry-run" in sys.argv
    now_et = datetime.now(ET)
    today_str = now_et.strftime("%Y-%m-%d")

    if not dry_run:
        if now_et.weekday() >= 5:
            print(f"{now_et}: weekend, skipping")
            return
        if not (TRIGGER_WINDOW[0] <= now_et.time() <= TRIGGER_WINDOW[1]):
            print(f"{now_et}: outside today's trigger window {TRIGGER_WINDOW}, skipping")
            return
        if already_sent(today_str):
            print(f"{now_et}: today's report already sent, skipping")
            return

    report = build_report(today_str)
    print(report)

    if dry_run:
        return
    send_telegram(report)
    mark_sent(today_str)
    print("sent to Telegram")


if __name__ == "__main__":
    main()
