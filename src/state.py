"""Atomic read/write helpers for the JSON/CSV state files in state/."""
import csv
import json
import os
from datetime import datetime

from src.config import STATE_DIR

POSITIONS_FILE = STATE_DIR / "open_positions.json"
WATCHLIST_FILE = STATE_DIR / "watchlist.json"
TRADES_LOG = STATE_DIR / "trades_log.csv"


def _atomic_write_json(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2, default=str)
    os.replace(tmp, path)


def load_positions():
    with open(POSITIONS_FILE) as f:
        return json.load(f)


def save_positions(positions):
    _atomic_write_json(POSITIONS_FILE, positions)


def load_watchlist():
    with open(WATCHLIST_FILE) as f:
        return json.load(f)


PENDING_EXITS_FILE = STATE_DIR / "pending_exits.json"

# price = actual fill price; commission = this order's IBKR commission;
# pnl_usd (exit rows only) = (exit - entry) x qty - this exit's commission
#   - the entry commission's share for these shares, i.e. net of both commissions.
TRADE_LOG_FIELDS = [
    "timestamp_et", "symbol", "contract_id", "action", "side",
    "quantity", "price", "stop", "r_multiple", "order_id", "commission", "pnl_usd", "note",
]


def _upgrade_trade_log_header():
    """Rewrites an older trades_log.csv (without commission/pnl_usd) to the current columns."""
    with open(TRADES_LOG, newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames == TRADE_LOG_FIELDS:
            return
        rows = list(reader)
    write_trade_log(rows)


def read_trade_log():
    if not TRADES_LOG.exists():
        return []
    _upgrade_trade_log_header()
    with open(TRADES_LOG, newline="") as f:
        return list(csv.DictReader(f))


def write_trade_log(rows):
    tmp = TRADES_LOG.with_suffix(".csv.tmp")
    with open(tmp, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TRADE_LOG_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({k: "" if row.get(k) is None else row.get(k) for k in TRADE_LOG_FIELDS})
    os.replace(tmp, TRADES_LOG)


def append_trade_log(row: dict):
    is_new = not TRADES_LOG.exists()
    if not is_new:
        _upgrade_trade_log_header()
    with open(TRADES_LOG, "a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=TRADE_LOG_FIELDS)
        if is_new:
            writer.writeheader()
        writer.writerow({k: row.get(k, "") for k in TRADE_LOG_FIELDS})


PREMARKET_CATALYSTS_FILE = STATE_DIR / "premarket_catalysts.json"


def load_premarket_catalyst(symbol, today_et_date_str):
    """Informational only: the AI-synthesized news catalyst for `symbol`, if the premarket
    catalyst scan ran today and found one. Returns None if the file is missing, stale (not
    today), or has nothing for this symbol -- it never gates or changes entry logic, only
    what gets written into the trade log note."""
    try:
        with open(PREMARKET_CATALYSTS_FILE) as f:
            data = json.load(f)
    except FileNotFoundError:
        return None
    if data.get("date_et") != today_et_date_str:
        return None
    return data.get("catalysts", {}).get(symbol.upper())


def load_pending_exits():
    try:
        with open(PENDING_EXITS_FILE) as f:
            return json.load(f)
    except FileNotFoundError:
        return []


def save_pending_exits(items):
    _atomic_write_json(PENDING_EXITS_FILE, items)


def _todays_entries(today_et_date_str):
    return [row for row in read_trade_log()
            if row["action"] == "ENTRY" and row["timestamp_et"].startswith(today_et_date_str)]


def today_trade_count(today_et_date_str):
    return len(_todays_entries(today_et_date_str))


def symbols_entered_today(today_et_date_str):
    """Symbols already bought today. The strategy trades each symbol at most once per day,
    so a stock that was stopped out (or force-closed) is not bought again the same day."""
    return {row["symbol"].upper() for row in _todays_entries(today_et_date_str)}


def today_realized_pnl(today_et_date_str):
    """Net realized P&L (already net of both entry and exit commissions) from today's
    exit fills (PARTIAL/EXIT/FORCE_CLOSE rows). Rows with no fill price yet (pnl_usd == "")
    are skipped, same as a pending exit that hasn't logged its fill."""
    total = 0.0
    for row in read_trade_log():
        if row["side"] != "SELL" or row["pnl_usd"] in ("", None):
            continue
        if not row["timestamp_et"].startswith(today_et_date_str):
            continue
        total += float(row["pnl_usd"])
    return total
