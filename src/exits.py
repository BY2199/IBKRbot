"""Closing (part of) a position and logging the exit at IBKR's real fill price.

Every exit row in state/trades_log.csv gets the actual average fill price, the order id,
the R multiple, this order's commission and pnl_usd (net of the exit commission and of the
entry commission's share for those shares). If the fill can't be seen right away, the exit
is parked in state/pending_exits.json and logged by a later run once the fill shows up.
"""
from src import ibkr, state, time_gate

FILL_TIMEOUT_SECONDS = 15


def _exit_row(symbol, pos, action, qty, price, commission, order_id, note):
    entry = pos["entry_price"]
    r_unit = entry - pos["initial_stop"]
    row = {
        "timestamp_et": time_gate.now_et().isoformat(),
        "symbol": symbol, "contract_id": pos.get("contract_id"),
        "action": action, "side": "SELL", "quantity": qty,
        "price": "" if price is None else round(price, 4),
        "stop": pos.get("current_stop"), "order_id": order_id,
        "commission": round(commission, 4) if commission else "",
        "r_multiple": "", "pnl_usd": "", "note": note,
    }
    if price is not None and qty:
        orig_qty = pos.get("original_quantity") or qty
        entry_comm_share = (pos.get("entry_commission") or 0.0) * qty / orig_qty
        row["r_multiple"] = round((price - entry) / r_unit, 2) if r_unit > 0 else ""
        row["pnl_usd"] = round((price - entry) * qty - (commission or 0.0) - entry_comm_share, 2)
    return row


def _snapshot(pos):
    """The position fields needed to price an exit later, after the position is gone."""
    keys = ("contract_id", "entry_price", "initial_stop", "current_stop",
            "original_quantity", "entry_commission")
    return {k: pos.get(k) for k in keys}


def sell(ib, contract, symbol, pos, qty, action, note, log=print):
    """Market-sells `qty` shares and logs the exit at the real fill.
    Returns (filled_shares, avg_price); avg_price None means the exit was parked as pending."""
    trade, filled, avg, commission = ibkr.sell_and_wait(ib, contract, qty, FILL_TIMEOUT_SECONDS)
    order_id = trade.order.orderId
    if avg is None:
        log(f"{symbol}: {action} sell order {order_id} sent, fill not seen yet -- will log it later")
        pending = state.load_pending_exits()
        pending.append({"date": time_gate.today_et_date_str(), "symbol": symbol, "order_id": order_id,
                        "action": action, "quantity": qty, "note": note, "pos": _snapshot(pos)})
        state.save_pending_exits(pending)
        return 0, None
    if filled < qty:
        note += f"; only {filled}/{qty} filled within {FILL_TIMEOUT_SECONDS}s"
    state.append_trade_log(_exit_row(symbol, pos, action, filled, avg, commission, order_id, note))
    return filled, avg


def resolve_pending(ib, log=print):
    """Logs parked exits whose fills have since arrived. Exits from an earlier ET day can't
    be looked up any more (ib.fills() only holds today's), so they're logged without a price."""
    pending = state.load_pending_exits()
    if not pending:
        return
    today = time_gate.today_et_date_str()
    still = []
    for item in pending:
        fills = ibkr.order_fills(ib, item["order_id"], item["symbol"])
        qty, avg, commission = ibkr.summarize_fills(fills)
        if avg is not None:
            state.append_trade_log(_exit_row(item["symbol"], item["pos"], item["action"], qty, avg,
                                             commission, item["order_id"], item["note"] + "; fill logged late"))
            log(f"{item['symbol']}: pending {item['action']} filled {qty} @ {avg:.2f}")
        elif item["date"] != today:
            state.append_trade_log(_exit_row(item["symbol"], item["pos"], item["action"], item["quantity"],
                                             None, 0, item["order_id"],
                                             item["note"] + "; fill never seen -- check IBKR for the price"))
        else:
            still.append(item)
    state.save_pending_exits(still)


def log_stop_out(ib, symbol, pos, log=print):
    """The position is gone from IBKR: find out how it was closed and log that fill.
    Looks at the stop order's fills first, then any other sell in this stock today that
    isn't already in the trade log (e.g. a manual close)."""
    fills = ibkr.order_fills(ib, pos.get("stop_order_id"), symbol) if pos.get("stop_order_id") else []
    how = "stopped out"
    if not fills:
        logged = {str(r.get("order_id")) for r in state.read_trade_log() if r["symbol"] == symbol}
        fills = [f for f in ibkr.sell_fills_today(ib, symbol)
                 if str(f.execution.orderId) not in logged]
        how = "closed outside the bot's stop order"
    qty, avg, commission = ibkr.summarize_fills(fills)
    order_id = fills[0].execution.orderId if fills else pos.get("stop_order_id")
    if avg is None:
        note = "position gone but no sell fill found today -- check IBKR for the price"
        qty = pos.get("quantity_remaining")
    else:
        note = f"{how} @ {avg:.2f}"
    state.append_trade_log(_exit_row(symbol, pos, "EXIT", qty, avg, commission, order_id, note))
    log(f"{symbol}: {note}")
