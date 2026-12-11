"""Loads .env and the JSON config files into simple objects the rest of the bot reads from."""
import json
import os
from pathlib import Path
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def _env_float(name, default):
    return float(os.environ.get(name, default))


def _env_int(name, default):
    return int(os.environ.get(name, default))


def _env_bool(name, default):
    val = os.environ.get(name)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes")


IBKR_HOST = os.environ.get("IBKR_HOST", "127.0.0.1")
IBKR_PORT = _env_int("IBKR_PORT", 4002)
IBKR_CLIENT_ID = _env_int("IBKR_CLIENT_ID", 2)
IBKR_EXEC_CLIENT_ID = _env_int("IBKR_EXEC_CLIENT_ID", 3)
PAPER_TRADING = _env_bool("PAPER_TRADING", True)

PORTFOLIO_VALUE_USD = _env_float("PORTFOLIO_VALUE_USD", 1_000_000)
MAX_TRADE_SIZE_USD = _env_float("MAX_TRADE_SIZE_USD", 100_000)
MAX_TRADES_PER_DAY = _env_int("MAX_TRADES_PER_DAY", 5)
MAX_RISK_PER_TRADE_PCT = _env_float("MAX_RISK_PER_TRADE_PCT", 1.0)
MAX_POSITION_PCT_OF_NAV = _env_float("MAX_POSITION_PCT_OF_NAV", 10.0)
MAX_DAILY_LOSS_PCT = _env_float("MAX_DAILY_LOSS_PCT", 3.0)
SWING_MODE = _env_bool("SWING_MODE", False)
# Which day-trading entry strategy cycle.py runs (added 2026-12-11): "orb" = the opening-range
# breakout in config/strategy.json (default, unchanged), "smart_money" = the big-money-inflow
# strategy in config/strategy_smart_money.json. Exits and risk limits are shared.
ENTRY_STRATEGY = os.environ.get("ENTRY_STRATEGY", "orb").strip().lower()
if ENTRY_STRATEGY not in ("orb", "smart_money"):
    raise RuntimeError(f"ENTRY_STRATEGY must be 'orb' or 'smart_money', got {ENTRY_STRATEGY!r}")

if not PAPER_TRADING and IBKR_PORT in (4002, 7497):
    raise RuntimeError(
        "PAPER_TRADING is false but IBKR_PORT looks like a paper port (4002/7497). "
        "Refusing to start — fix .env before running against a live account."
    )
if PAPER_TRADING and IBKR_PORT in (4001, 7496):
    raise RuntimeError(
        "PAPER_TRADING is true but IBKR_PORT looks like a LIVE port (4001/7496). "
        "Refusing to start — this guard exists so the bot never accidentally trades a real account."
    )


def _load_json(path):
    with open(ROOT / path) as f:
        return json.load(f)


STRATEGY = _load_json("config/strategy.json")
SETTINGS = _load_json("config/settings.json")
STRATEGY_SMART_MONEY = _load_json("config/strategy_smart_money.json")

STATE_DIR = ROOT / "state"
LOG_DIR = ROOT / "logs"
LOG_DIR.mkdir(exist_ok=True)
