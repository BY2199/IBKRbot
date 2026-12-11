#!/usr/bin/env python3
"""Runs one trading cycle: manage open positions, then (if allowed) look for new entries.

Meant to be invoked every 5 minutes by launchd/cron during market hours. Safe to run
outside market hours -- it checks the time gate first and exits immediately if idle.
Connects to IB Gateway via ib_async; places REAL orders (market buy/sell, protective
stop) on whichever account IB Gateway is logged into -- config.py refuses to start if
PAPER_TRADING and the configured port disagree, as a guard against ever pointing this
at a live account by accident.
"""
import math
import sys
from datetime import datetime

from src import config, state, time_gate, filters, filters_smart_money, sizing, ibkr, marketdata, execution, exits, gateway_watch

MIN_RVOL = config.STRATEGY["entry_filters"]["I3_relative_volume"]["min_relative_volume"]
RVOL_LOOKBACK_DAYS = config.STRATEGY["entry_filters"]["I3_relative_volume"].get("lookback_days", 20)
REQUIRE_I2 = config.STRATEGY["entry_filters"]["I2_above_today_hod"].get("enabled", True)
REQUIRE_RANGE_CHECK = config.STRATEGY["entry_trigger"].get("max_range_pct_enabled", True)
REQUIRE_CHASE_CHECK = config.STRATEGY["entry_trigger"].get("max_chase_enabled", True)


def log(msg):
    print(f"[{datetime.now().isoformat(timespec='seconds')}] {msg}")


def _trailing_swing_low(symbol):
    """Recent swing low to trail the stop to, once breakeven is reached. In SWING_MODE
    (positions held overnight/multi-day) this is 3 completed DAILY bars, not 5-minute bars
    -- a multi-day hold shouldn't get trailed out by ordinary intraday noise. Day-trading
    (not SWING_MODE) keeps the original 3-completed-5-minute-bar reference."""
    if config.SWING_MODE:
        daily = marketdata.daily_bars(symbol)
        completed = daily[daily.index.strftime("%Y-%m-%d") < time_gate.today_et_date_str()]
        if len(completed) < 2:
            return None
        return float(completed["low"].tail(3).min()) - 0.01
    intraday = marketdata.intraday_bars(symbol, include_premarket=False)
    if len(intraday) < 2:
        return None
    return float(intraday["low"].tail(3).min()) - 0.01


def manage_positions(ib):
    positions = state.load_positions()
    if not positions:
        return

    live_positions = {p.contract.symbol: p for p in ib.positions() if p.position != 0}
    open_trades = {t.order.orderId: t for t in ib.openTrades()}

    for symbol, pos in list(positions.items()):
        if symbol not in live_positions:
            # No longer held: the protective stop filled (or it was closed by hand).
            log(f"{symbol}: no longer in IBKR positions, looking up the exit fill.")
            exits.log_stop_out(ib, symbol, pos, log)
            del positions[symbol]
            continue

        contract = ibkr.qualify_stock(ib, symbol)
        current_price = marketdata.current_price(symbol)

        if pos.get("fill_pending") and pos.get("buy_order_id") is not None:
            filled, fill_price, entry_comm = ibkr.summarize_fills(
                ibkr.order_fills(ib, pos["buy_order_id"], symbol))
            if fill_price is not None:
                pos["entry_commission"] = entry_comm
                log(f"{symbol}: real fill found: {filled} sh @ {fill_price:.2f} "
                    f"(was using estimate {pos['entry_price']:.2f})")
                pos["entry_price"] = fill_price
                pos["fill_pending"] = False
                state.append_trade_log({
                    "timestamp_et": time_gate.now_et().isoformat(),
                    "symbol": symbol, "contract_id": pos.get("contract_id"),
                    "action": "FILL_UPDATE", "side": "BUY", "quantity": filled,
                    "price": round(fill_price, 4), "stop": pos["current_stop"], "r_multiple": "",
                    "order_id": pos["buy_order_id"], "commission": entry_comm or "",
                    "note": "actual entry fill (replaces estimate)",
                })

        entry_price = pos["entry_price"]
        initial_stop = pos["initial_stop"]
        r_unit = entry_price - initial_stop
        r_multiple = (current_price - entry_price) / r_unit if r_unit > 0 else 0

        log(f"{symbol}: price={current_price:.2f} entry={entry_price:.2f} R={r_multiple:.2f}")

        stop_trade = open_trades.get(pos.get("stop_order_id"))
        new_stop = None

        if not pos.get("partial_taken") and r_multiple >= 0.75:
            sell_qty = math.ceil(pos["quantity_remaining"] / 3)
            filled, fill_px = exits.sell(ib, contract, symbol, pos, sell_qty, "PARTIAL",
                                         f"+0.75R partial (quote {current_price:.2f})", log)
            # Assume the market order filled in full if the fill is just late (logged later).
            pos["quantity_remaining"] -= filled if fill_px is not None else sell_qty
            pos["partial_taken"] = True
            new_stop = round(entry_price * 0.99, 2)
            log(f"{symbol}: took partial ({sell_qty} sh"
                f"{f' @ {fill_px:.2f}' if fill_px is not None else ''}), moving stop to {new_stop:.2f}")

        # +1R: stop to breakeven. The flag (not a price comparison) records it, so a fill
        # price with more than 2 decimals can't make this fire again every cycle.
        if r_multiple >= 1.0 and not pos.get("breakeven_reached"):
            pos["breakeven_reached"] = True
            new_stop = max(new_stop or 0, entry_price)
            log(f"{symbol}: +1R reached, stop to breakeven")

        # Trailing starts only once breakeven has been reached (strategy.json "trailing.after").
        elif pos.get("breakeven_reached"):
            swing_low = _trailing_swing_low(symbol)
            if swing_low is not None and swing_low > pos["current_stop"]:
                new_stop = swing_low

        if new_stop is not None:
            new_stop = round(new_stop, 2)
        if new_stop is not None and new_stop > pos["current_stop"]:
            if stop_trade is not None:
                ibkr.cancel_order(ib, stop_trade)
                ib.sleep(1)
            new_stop_trade = ibkr.place_protective_stop(ib, contract, pos["quantity_remaining"], new_stop,
                                                         tif="GTC" if config.SWING_MODE else "DAY")
            pos["current_stop"] = round(new_stop, 2)
            pos["stop_order_id"] = new_stop_trade.order.orderId
            log(f"{symbol}: stop moved to {pos['current_stop']:.2f} (order {pos['stop_order_id']})")

        positions[symbol] = pos

    state.save_positions(positions)


def force_close_all(ib):
    positions = state.load_positions()
    open_trades = {t.order.orderId: t for t in ib.openTrades()}
    for symbol, pos in list(positions.items()):
        stop_trade = open_trades.get(pos.get("stop_order_id"))
        if stop_trade is not None:
            ibkr.cancel_order(ib, stop_trade)
            ib.sleep(1)
        contract = ibkr.qualify_stock(ib, symbol)
        filled, fill_px = exits.sell(ib, contract, symbol, pos, pos["quantity_remaining"], "FORCE_CLOSE",
                                     "end-of-day force close (9 min before close)", log)
        log(f"{symbol}: force-closed ({pos['quantity_remaining']} sh"
            f"{f' @ {fill_px:.2f}' if fill_px is not None else ', fill pending'})")
        del positions[symbol]
    state.save_positions(positions)


def _unrealized_pnl(positions):
    total = 0.0
    for symbol, pos in positions.items():
        try:
            current_price = marketdata.current_price(symbol)
        except Exception:
            continue
        total += (current_price - pos["entry_price"]) * pos["quantity_remaining"]
    return total


def _evaluate_orb(symbol):
    """Opening-range breakout entry check (config/strategy.json). Returns
    (FilterResult that passed, current_price) or None."""
    min_gap_pct = config.STRATEGY["entry_filters"]["D3_gap_pct"]["min_gap_pct"]
    min_adr_pct = config.STRATEGY["entry_filters"]["D4_adr_pct"]["min_adr_pct"]
    orb_cfg = config.STRATEGY["entry_trigger"]
    levels = marketdata.daily_levels(symbol)
    rth_today = filters.today_rth_bars(marketdata.intraday_bars(symbol, include_premarket=False))
    if rth_today.empty:
        log(f"{symbol}: no bars today yet")
        return None
    now = time_gate.now_et()
    # Cheap first pass on the latest (still forming) bar's close; only a stock whose
    # setup is ready gets a fresh 1-minute quote and the volume check.
    result = filters.check_entry(levels, rth_today, float(rth_today["close"].iloc[-1]),
                                 min_gap_pct, orb_cfg, now, min_adr_pct, require_i2=REQUIRE_I2,
                                 require_range_check=REQUIRE_RANGE_CHECK,
                                 require_chase_check=REQUIRE_CHASE_CHECK)
    orb = result.reasons.get("orb", {})
    if orb.get("state") not in ("broken_out", "retest_held"):
        log(f"{symbol}: {orb.get('state', 'no data')} "
            f"OR {orb.get('or_low')}-{orb.get('or_high')} gap={result.reasons.get('gap_pct_value')} "
            f"adr={result.reasons.get('adr_pct_value')}")
        return None

    current_price = marketdata.current_price(symbol)
    pm_high = marketdata.premarket_high(symbol)
    result = filters.check_entry(levels, rth_today, current_price, min_gap_pct, orb_cfg, now,
                                 min_adr_pct, premarket_high=pm_high, require_i2=REQUIRE_I2,
                                 require_range_check=REQUIRE_RANGE_CHECK,
                                 require_chase_check=REQUIRE_CHASE_CHECK)
    if result.passed:
        rvol, rvol_info = marketdata.relative_volume(symbol, RVOL_LOOKBACK_DAYS)
        result = filters.apply_relative_volume(result, rvol, MIN_RVOL)
        result.reasons["rvol_detail"] = rvol_info
    log(f"{symbol}: {orb.get('state')}, price {current_price:.2f}: {result.reasons}")
    if not result.passed:
        return None
    return result, current_price


def _evaluate_smart_money(symbol):
    """Smart Money (4% stop) entry check (config/strategy_smart_money.json, rules in
    src/filters_smart_money.py). Returns (FilterResult that passed, current_price) or None."""
    cfg = config.STRATEGY_SMART_MONEY["entry"]
    levels = marketdata.daily_levels(symbol)
    history = marketdata.intraday_history(symbol)
    if history.empty:
        log(f"{symbol}: no 5-minute data")
        return None
    today_str = time_gate.today_et_date_str()
    now = time_gate.now_et()
    today = history[history.index.strftime("%Y-%m-%d") == today_str]
    completed = today[(today.index + filters.BAR) <= now]  # the last bar may still be forming
    if completed.empty:
        log(f"{symbol}: no completed bars today yet")
        return None
    slots = filters_smart_money.slot_avg_volumes(history, today_str, cfg["slot_lookback_days"])
    # Cheap first pass on the signal bar's own close; only a live signal gets a fresh quote.
    result = filters_smart_money.check_entry(levels, completed, slots,
                                             float(completed["close"].iloc[-1]), cfg)
    if not result.passed:
        r = result.reasons
        log(f"{symbol}: no smart-money signal on {completed.index[-1].strftime('%H:%M')} bar "
            f"(vol={r.get('signal_bar_volume_x')}x clv={r.get('signal_bar_clv')} "
            f"net_flow={r.get('big_net_flow_usd')} gap={r.get('gap_pct_value')})")
        return None
    current_price = marketdata.current_price(symbol)
    result = filters_smart_money.check_entry(levels, completed, slots, current_price, cfg)
    log(f"{symbol}: smart-money signal, price {current_price:.2f}: {result.reasons}")
    if not result.passed:
        return None
    return result, current_price


def look_for_entries(ib):
    positions = state.load_positions()
    today_str = time_gate.today_et_date_str()
    trades_today = state.today_trade_count(today_str)
    if trades_today >= config.MAX_TRADES_PER_DAY:
        log(f"Max trades/day reached ({trades_today}/{config.MAX_TRADES_PER_DAY}), skipping entries.")
        return

    account_values = {v.tag: v.value for v in ib.accountSummary()
                       if v.tag in ("NetLiquidation", "AvailableFunds")}
    nav = float(account_values.get("NetLiquidation", config.PORTFOLIO_VALUE_USD))
    # No margin on a real cash account -- NAV alone doesn't say what's actually free to
    # spend right now if an earlier entry this same cycle (or an already-open position)
    # has already committed some of it. AvailableFunds is IBKR's own settled/free-cash
    # figure for the account; available_cash is then walked down below as positions are
    # actually opened, so a second or third candidate in this same loop is sized against
    # what's really left, not the whole account again.
    available_cash = float(account_values.get("AvailableFunds", nav))

    daily_pnl = state.today_realized_pnl(today_str) + _unrealized_pnl(positions)
    max_loss_usd = nav * (config.MAX_DAILY_LOSS_PCT / 100)
    if daily_pnl <= -max_loss_usd:
        log(f"Daily loss limit hit (today's P&L ${daily_pnl:.2f}, limit -${max_loss_usd:.2f} = "
            f"{config.MAX_DAILY_LOSS_PCT}% of NAV ${nav:.2f}), skipping entries for the rest of the day.")
        return

    watchlist = state.load_watchlist()
    if not str(watchlist.get("generated_at_et", "")).startswith(today_str):
        log(f"Watchlist is from {watchlist.get('generated_at_et')}, not today -- waiting for today's refresh.")
        return
    candidates = watchlist.get("candidates", [])
    if not candidates:
        log("Watchlist is empty -- run the screener step (IBKR connector) first.")
        return

    entered_today = state.symbols_entered_today(today_str)

    for cand in candidates:
        if trades_today >= config.MAX_TRADES_PER_DAY:
            break
        symbol = cand["symbol"]
        if symbol in positions:
            continue
        if symbol.upper() in entered_today:
            continue  # one entry per symbol per day: never re-buy after a stop-out

        try:
            evaluate = _evaluate_smart_money if config.ENTRY_STRATEGY == "smart_money" else _evaluate_orb
            evaluated = evaluate(symbol)
            if evaluated is None:
                continue
            result, current_price = evaluated
        except Exception as e:  # one bad symbol (yfinance hiccup) must not stop the others
            log(f"{symbol}: skipped, data error: {e!r}")
            continue

        initial_stop = result.reasons["initial_stop"]  # ORB: range low - 0.01; smart money: entry - 4%
        qty = sizing.size_position(nav, current_price, initial_stop, available_cash=available_cash)
        if qty <= 0:
            log(f"{symbol}: sized to 0 shares (available cash ${available_cash:.2f}), skipping.")
            continue

        contract = ibkr.qualify_stock(ib, symbol)
        if config.ENTRY_STRATEGY == "smart_money":
            r = result.reasons
            note = (f"Smart money inflow bar vol={r['signal_bar_volume_x']}x clv={r['signal_bar_clv']} "
                    f"net_flow=${r['big_net_flow_usd']:,} vwap={r['vwap_value']} gap={r['gap_pct_value']}")
            extra = {"strategy": "smart_money"}
        else:
            orb = result.reasons["orb"]
            note = (f"ORB breakout {orb.get('breakout_bar')} OR {orb['or_low']}-{orb['or_high']} "
                    f"gap={result.reasons.get('gap_pct_value')} rvol={result.reasons.get('rvol_value')}")
            extra = {"or_high": orb["or_high"], "or_low": orb["or_low"]}
        catalyst_info = state.load_premarket_catalyst(symbol, today_str)
        if catalyst_info and catalyst_info.get("catalyst"):
            note += f"; catalyst: {catalyst_info['catalyst']}"
        pos = execution.enter_position(ib, contract, symbol, qty, current_price, initial_stop, note, log,
                                       extra=extra)
        trades_today += 1
        if pos is not None:
            positions[symbol] = pos
            available_cash -= pos["entry_price"] * pos["quantity_remaining"]
        state.save_positions(positions)  # save after every entry, not just at the end

    state.save_positions(positions)


def main():
    current_phase = time_gate.phase()
    try:
        gateway_watch.check_restart(current_phase, log)
    except OSError as e:
        # Non-critical watcher: never let a hiccup here block position management/entries.
        log(f"gateway_watch.check_restart failed, continuing anyway: {e}")
    if current_phase == "outside_hours":
        # launchd runs this every minute; only note idle phases every 30 minutes.
        if time_gate.now_et().minute % 30 == 0:
            log("Phase: outside_hours")
        return
    log(f"Phase: {current_phase}")
    if (current_phase != "entries_allowed" and not state.load_positions()
            and not state.load_pending_exits()):
        return  # nothing to manage or close; don't connect to IB Gateway every minute for nothing

    ib = ibkr.connect(config.IBKR_EXEC_CLIENT_ID)
    try:
        exits.resolve_pending(ib, log)
        manage_positions(ib)
        if current_phase == "entries_allowed":
            look_for_entries(ib)
        elif current_phase == "force_close" and not config.SWING_MODE:
            force_close_all(ib)
    finally:
        ib.disconnect()


if __name__ == "__main__":
    sys.exit(main())
