"""Opening a position: market buy, wait for the real fill, then the protective stop.

Shared by cycle.py (automatic entries) and bot.py (manual single-symbol entries) so both
record the actual fill price rather than the delayed yfinance quote.
"""
from src import config, exits, ibkr, state, time_gate

FILL_TIMEOUT_SECONDS = 15


def enter_position(ib, contract, symbol, qty, est_price, initial_stop, note, log=print, extra=None):
    """Buys `qty` shares at market and protects them with a stop at `initial_stop`.

    `extra` (e.g. the opening range: or_high / or_low) is stored on the position.
    Returns the new position dict (caller saves it), or None if nothing is left open:
    no shares filled, or the fill came in at/below the stop and was sold straight away.
    """
    buy_trade = ibkr.place_market_buy(ib, contract, qty)
    buy_order_id = buy_trade.order.orderId
    filled, fill_price = ibkr.wait_for_fill(ib, buy_trade, qty, FILL_TIMEOUT_SECONDS)
    now = time_gate.now_et().isoformat()

    if fill_price is None:
        # No fill seen yet (slow paper fill or a dropped message). Protect the full order
        # anyway and let the next cycle pick up the real price from ib.fills().
        log(f"{symbol}: no fill seen within {FILL_TIMEOUT_SECONDS}s; using estimate "
            f"{est_price:.2f} for now, will correct next cycle")
        stop_qty, entry_price, fill_pending = qty, est_price, True
    else:
        if filled < qty:
            log(f"{symbol}: only {filled}/{qty} shares filled after {FILL_TIMEOUT_SECONDS}s; "
                f"cancelling the rest")
            ibkr.cancel_order(ib, buy_trade)
            ib.sleep(1)
            filled, fill_price = ibkr.fills_for_order(ib, buy_order_id, symbol)
        stop_qty, entry_price, fill_pending = filled, fill_price, False

    entry_commission = ibkr.commission_of(buy_trade.fills)

    if not fill_pending and entry_price <= initial_stop:
        # The price fell through the stop level while the order was filling.
        log(f"{symbol}: filled {stop_qty} @ {entry_price:.2f}, at/below stop "
            f"{initial_stop:.2f} -- selling immediately")
        state.append_trade_log({
            "timestamp_et": now, "symbol": symbol, "contract_id": contract.conId,
            "action": "ENTRY", "side": "BUY", "quantity": stop_qty, "price": round(entry_price, 4),
            "stop": initial_stop, "r_multiple": 0, "order_id": buy_order_id,
            "commission": entry_commission or "", "note": f"{note}; est={est_price:.2f}",
        })
        temp_pos = {"contract_id": contract.conId, "entry_price": entry_price,
                    "initial_stop": initial_stop, "current_stop": initial_stop,
                    "original_quantity": stop_qty, "entry_commission": entry_commission}
        exits.sell(ib, contract, symbol, temp_pos, stop_qty, "EXIT",
                   "fill at/below initial stop, sold at market", log)
        return None

    stop_trade = ibkr.place_protective_stop(ib, contract, stop_qty, initial_stop,
                                             tif="GTC" if config.SWING_MODE else "DAY")
    state.append_trade_log({
        "timestamp_et": now, "symbol": symbol, "contract_id": contract.conId,
        "action": "ENTRY", "side": "BUY", "quantity": stop_qty, "price": round(entry_price, 4),
        "stop": initial_stop, "r_multiple": 0, "order_id": buy_order_id,
        "commission": entry_commission or "",
        "note": f"{note}; est={est_price:.2f}" + ("; FILL PENDING (estimate)" if fill_pending else ""),
    })
    log(f"{symbol}: ENTERED {stop_qty} sh @ {entry_price:.2f} "
        f"({'estimate' if fill_pending else 'fill'}; quote was {est_price:.2f}), stop {initial_stop:.2f}")

    return {
        "strategy": "skip_opening_trap",
        **(extra or {}),
        "contract_id": contract.conId,
        "entry_price": entry_price,
        "estimated_entry_price": est_price,
        "fill_pending": fill_pending,
        "buy_order_id": buy_order_id,
        "initial_stop": initial_stop,
        "current_stop": initial_stop,
        "quantity_remaining": stop_qty,
        "original_quantity": stop_qty,
        "entry_commission": entry_commission,
        "partial_taken": False,
        "partial2_taken": False,
        "breakeven_reached": False,
        "stop_order_id": stop_trade.order.orderId,
        "entry_time_et": now,
    }
