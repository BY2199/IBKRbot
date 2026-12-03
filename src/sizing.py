"""Position sizing: 1% risk per trade, capped at a % of NAV, an absolute dollar ceiling,
and (when supplied) actually available cash."""
import math

from src.config import MAX_RISK_PER_TRADE_PCT, MAX_POSITION_PCT_OF_NAV, MAX_TRADE_SIZE_USD


def size_position(nav: float, entry_price: float, initial_stop: float,
                   available_cash: float | None = None) -> int:
    r_per_share = entry_price - initial_stop
    if r_per_share <= 0:
        return 0

    risk_dollars = nav * (MAX_RISK_PER_TRADE_PCT / 100)
    risk_based_qty = math.floor(risk_dollars / r_per_share)

    nav_cap_dollars = min(MAX_TRADE_SIZE_USD, nav * (MAX_POSITION_PCT_OF_NAV / 100))
    cap_based_qty = math.floor(nav_cap_dollars / entry_price)

    qty = min(risk_based_qty, cap_based_qty)

    # No margin on a cash account: a trade can never cost more than what's actually free
    # right now, which NAV alone doesn't tell you once other positions are already open
    # today. available_cash is optional so callers that don't track it (e.g. bot.py) are
    # unaffected.
    if available_cash is not None:
        cash_based_qty = math.floor(available_cash / entry_price)
        qty = min(qty, cash_based_qty)

    return max(0, qty)
