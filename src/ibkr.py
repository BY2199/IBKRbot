"""Thin wrapper around ib_async: connection, account NAV, and order execution only.

Price/bar data comes from src/marketdata.py (yfinance) instead, since this paper
account has no live market data subscription -- see docs/STRATEGY.md.

Every order sets tif="DAY" explicitly. Without it IB Gateway applies its order preset and
sends warning 10349 ("Order TIF was set to DAY based on order preset"), which ib_async
treats as a cancellation -- the order still executes, but the Trade object reads
Cancelled and the bot loses track of its own fills.
"""
from ib_async import IB, Stock, MarketOrder, StopOrder

from src.config import IBKR_HOST, IBKR_PORT


def connect(client_id: int) -> IB:
    ib = IB()
    ib.connect(IBKR_HOST, IBKR_PORT, clientId=client_id, timeout=15)
    return ib


def qualify_stock(ib: IB, symbol: str) -> Stock:
    contract = Stock(symbol, "SMART", "USD")
    ib.qualifyContracts(contract)
    return contract


def place_market_buy(ib: IB, contract, quantity: int):
    order = MarketOrder("BUY", quantity, tif="DAY")
    return ib.placeOrder(contract, order)


def place_protective_stop(ib: IB, contract, quantity: int, stop_price: float, tif: str = "DAY"):
    order = StopOrder("SELL", quantity, round(stop_price, 2), tif=tif)
    return ib.placeOrder(contract, order)


def place_market_sell(ib: IB, contract, quantity: int):
    order = MarketOrder("SELL", quantity, tif="DAY")
    return ib.placeOrder(contract, order)


def cancel_order(ib: IB, trade):
    ib.cancelOrder(trade.order)


def _summarize(fills):
    shares = sum(f.execution.shares for f in fills)
    if shares <= 0:
        return 0, None
    avg = sum(f.execution.shares * f.execution.price for f in fills) / shares
    return int(shares), avg


def commission_of(fills):
    """Total commission reported for these fills (0.0 until IBKR's reports arrive)."""
    total = 0.0
    for f in fills:
        c = getattr(f.commissionReport, "commission", 0.0) or 0.0
        if 0 < c < 1e6:  # ib_async uses a huge sentinel for "not set"
            total += c
    return round(total, 6)


def order_fills(ib: IB, order_id: int, symbol: str):
    """Today's fills for one order placed by this client id. ib_async loads today's
    executions on connect, so this also works in a later cycle."""
    return [f for f in ib.fills()
            if f.execution.orderId == order_id and f.contract.symbol == symbol]


def fills_for_order(ib: IB, order_id: int, symbol: str):
    """(filled_shares, avg_price) for one of today's orders placed by this client id."""
    return _summarize(order_fills(ib, order_id, symbol))


def sell_fills_today(ib: IB, symbol: str, exclude_order_ids=()):
    """All of today's SELL fills in `symbol` (by this client id), minus excluded orders."""
    return [f for f in ib.fills()
            if f.contract.symbol == symbol and f.execution.side == "SLD"
            and f.execution.orderId not in exclude_order_ids]


def summarize_fills(fills):
    """(filled_shares, avg_price, commission) for a list of fills."""
    shares, avg = _summarize(fills)
    return shares, avg, commission_of(fills)


def wait_for_fill(ib: IB, trade, quantity: int, timeout: float = 15.0):
    """Waits up to `timeout` seconds for a market order to fill completely.
    Returns (filled_shares, avg_price); avg_price is None if nothing filled yet.
    After a fill it waits up to 2 more seconds for IBKR's commission report."""
    waited = 0.0
    while True:
        filled, avg = _summarize(trade.fills)
        if filled >= quantity or waited >= timeout:
            break
        ib.sleep(0.5)
        waited += 0.5
    extra = 0.0
    while filled and commission_of(trade.fills) == 0 and extra < 2.0:
        ib.sleep(0.5)
        extra += 0.5
    return filled, avg


def sell_and_wait(ib: IB, contract, quantity: int, timeout: float = 15.0):
    """Market sell, then wait for the fill. Returns (trade, filled, avg_price, commission)."""
    trade = place_market_sell(ib, contract, quantity)
    filled, avg = wait_for_fill(ib, trade, quantity, timeout)
    return trade, filled, avg, commission_of(trade.fills)
