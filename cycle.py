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

from src import (config, state, time_gate, filters, filters_orb_vwap, filters_smart_money, sizing, ibkr, marketdata,
                  execution, exits, gateway_watch)

STRATEGY_MODE = config.STRATEGY_MODE  # "skip_opening_trap" (default) or "orb_vwap" -- src/config.py

if STRATEGY_MODE == "orb_vwap":
    ORB_VWAP_CFG = config.STRATEGY_ORB_VWAP
    MIN_RVOL = ORB_VWAP_CFG["entry_filters"]["V4_relative_volume"]["min_relative_volume"]
    RVOL_LOOKBACK_DAYS = ORB_VWAP_CFG["entry_filters"]["V4_relative_volume"].get("lookback_days", 20)
else:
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


def _session_vwap(symbol):
    """Current session VWAP-so-far for the orb_vwap strategy's runner trail/exit
    (docs/STRATEGY_ORB_VWAP.md's position_management.runner_trail). Uses the live tick
    current_price against this (continuously updated as later bars form), the same way
    manage_positions already checks live price against R-multiple thresholds rather than
    waiting for a bar to fully close -- a deliberate simplification vs. the backtest's
    bar-close-only VWAP check (backtest/run_backtest_orb_vwap.simulate_exits_vwap), same
    kind of live/backtest gap already documented for I2 in docs/STRATEGY.md."""
    rth_today = filters.today_rth_bars(marketdata.intraday_bars(symbol, include_premarket=False))
    if rth_today.empty:
        return None
    vwap = marketdata.intraday_vwap(rth_today)
    if vwap.empty or math.isnan(vwap.iloc[-1]):
        return None
    return float(vwap.iloc[-1])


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
        position_closed = False
        strategy_mode = pos.get("strategy", "skip_opening_trap")

        if strategy_mode == "orb_vwap":
            # docs/STRATEGY_ORB_VWAP.md position_management: +1R sell half -> breakeven,
            # +2R sell half of what's left -> stop to +1R, then trail/exit on VWAP.
            if not pos.get("partial_taken") and r_multiple >= 1.0:
                sell_qty = math.ceil(pos["quantity_remaining"] / 2)
                filled, fill_px = exits.sell(ib, contract, symbol, pos, sell_qty, "PARTIAL",
                                             f"+1R partial (quote {current_price:.2f})", log)
                pos["quantity_remaining"] -= filled if fill_px is not None else sell_qty
                pos["partial_taken"] = True
                new_stop = entry_price
                log(f"{symbol}: took +1R partial ({sell_qty} sh"
                    f"{f' @ {fill_px:.2f}' if fill_px is not None else ''}), moving stop to breakeven")

            if pos.get("partial_taken") and not pos.get("partial2_taken") and r_multiple >= 2.0:
                sell_qty = math.ceil(pos["quantity_remaining"] / 2)
                filled, fill_px = exits.sell(ib, contract, symbol, pos, sell_qty, "PARTIAL",
                                             f"+2R partial (quote {current_price:.2f})", log)
                pos["quantity_remaining"] -= filled if fill_px is not None else sell_qty
                pos["partial2_taken"] = True
                new_stop = max(new_stop or 0, round(entry_price + r_unit, 2))
                log(f"{symbol}: took +2R partial ({sell_qty} sh"
                    f"{f' @ {fill_px:.2f}' if fill_px is not None else ''}), moving stop to +1R")

            if pos.get("partial2_taken") and pos["quantity_remaining"] > 0:
                vwap = _session_vwap(symbol)
                if vwap is not None and current_price < vwap:
                    filled, fill_px = exits.sell(ib, contract, symbol, pos, pos["quantity_remaining"],
                                                 "EXIT", f"below VWAP {vwap:.2f} (quote {current_price:.2f})", log)
                    log(f"{symbol}: price below VWAP, exiting runner ({pos['quantity_remaining']} sh"
                        f"{f' @ {fill_px:.2f}' if fill_px is not None else ''})")
                    del positions[symbol]
                    position_closed = True
                elif vwap is not None:
                    new_stop = max(new_stop or 0, round(vwap - 0.01, 2))

        else:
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

        if position_closed:
            continue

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


def _static_disqualify_reason(mode, reasons):
    """A reason string if `reasons` (from either filter module's check, always computed
    before the live entry-trigger/OR-state check) already shows a permanent, same-day
    failure -- D2/trend, D5/ema-trend, and ADR, all derived purely from daily_levels()
    (fixed until tomorrow's cache reset), plus the gap once computed from today's first
    RTH bar's open (fixed for the rest of the day once the regular session has opened) --
    or None if still worth rechecking next cycle. D1 (prior-day-high) and V1 (price range)
    are deliberately excluded: both compare against today's live, still-moving price, so a
    candidate failing them now could legitimately pass later in the session."""
    if not reasons.get("D2_above_200d_sma", True):
        return "D2_above_200d_sma"
    adr_key = "V3_adr_pct" if mode == "orb_vwap" else "D4_adr_pct"
    if not reasons.get(adr_key, True):
        return f"{adr_key} (adr={reasons.get('adr_pct_value')})"
    if mode != "orb_vwap" and not reasons.get("D5_ema_trend", True):
        return "D5_ema_trend"
    gap_key = "V2_gap_pct" if mode == "orb_vwap" else "D3_gap_pct"
    if "gap_pct_value" in reasons and not reasons.get(gap_key, True):
        return f"{gap_key} (gap={reasons.get('gap_pct_value')}%)"
    return None


def _evaluate_smart_money(symbol, levels, now, disqualified):
    """Smart Money (4% stop) entry check (config/strategy_smart_money.json, rules in
    src/filters_smart_money.py, added 2026-12-11). Returns (FilterResult that passed,
    current_price) or None; adds the symbol to `disqualified` when it fails a check that
    can't change for the rest of the day (prior close vs 200d SMA, today's gap). Exits use
    the default (non-orb_vwap) branch of manage_positions: +0.75R partial, breakeven, trail."""
    cfg = config.STRATEGY_SMART_MONEY["entry"]
    history = marketdata.intraday_history(symbol)
    if history.empty:
        log(f"{symbol}: no 5-minute data")
        return None
    today_str = time_gate.today_et_date_str()
    today = history[history.index.strftime("%Y-%m-%d") == today_str]
    completed = today[(today.index + filters.BAR) <= now]  # the last bar may still be forming
    if completed.empty:
        log(f"{symbol}: no completed bars today yet")
        return None
    slots = filters_smart_money.slot_avg_volumes(history, today_str, cfg["slot_lookback_days"])
    # Cheap first pass on the signal bar's own close; only a live signal gets a fresh quote.
    result = filters_smart_money.check_entry(levels, completed, slots,
                                             float(completed["close"].iloc[-1]), cfg)
    r = result.reasons
    if not r.get("above_200d_sma", True) or r.get("gap_ok") is False:
        disqualified[symbol] = "below 200d SMA" if not r.get("above_200d_sma", True) else f"gap {r.get('gap_pct_value')}% < {cfg['min_gap_pct']}%"
        log(f"{symbol}: disqualified for the rest of today ({disqualified[symbol]})")
        return None
    if not result.passed:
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
    disqualified = state.load_static_disqualified(today_str, STRATEGY_MODE)
    disqualified_changed = False
    if STRATEGY_MODE != "orb_vwap":
        min_gap_pct = config.STRATEGY["entry_filters"]["D3_gap_pct"]["min_gap_pct"]
        min_adr_pct = config.STRATEGY["entry_filters"]["D4_adr_pct"]["min_adr_pct"]
        orb_cfg = config.STRATEGY["entry_trigger"]

    for cand in candidates:
        if trades_today >= config.MAX_TRADES_PER_DAY:
            break
        symbol = cand["symbol"]
        if symbol in positions:
            continue
        if symbol.upper() in entered_today:
            continue  # one entry per symbol per day: never re-buy after a stop-out
        if symbol in disqualified:
            continue  # already failed a same-day-fixed filter earlier today -- no fetch at all

        try:
            levels = marketdata.daily_levels(symbol)
            if not levels:
                disqualified[symbol] = "insufficient daily history (<200 sessions)"
                disqualified_changed = True
                continue
            rth_today = filters.today_rth_bars(marketdata.intraday_bars(symbol, include_premarket=False))
            if rth_today.empty:
                log(f"{symbol}: no bars today yet")
                continue
            now = time_gate.now_et()

            if STRATEGY_MODE == "smart_money":
                evaluated = _evaluate_smart_money(symbol, levels, now, disqualified)
                if evaluated is None:
                    if symbol in disqualified:
                        disqualified_changed = True
                    continue
                result, current_price = evaluated
            elif STRATEGY_MODE == "orb_vwap":
                # Cheap first pass on the latest (still forming) bar's close, no RVOL fetch
                # yet -- same optimization as skip_opening_trap below.
                cheap = filters_orb_vwap.check_entry_vwap(
                    levels, rth_today, float(rth_today["close"].iloc[-1]), ORB_VWAP_CFG, now, require_rvol=False)
                reason = _static_disqualify_reason(STRATEGY_MODE, cheap.reasons)
                if reason:
                    disqualified[symbol] = reason
                    disqualified_changed = True
                    log(f"{symbol}: disqualified for the rest of today ({reason})")
                    continue
                setup = cheap.reasons.get("setup", {})
                if setup.get("state") not in ("broken_out", "pullback_reclaimed"):
                    log(f"{symbol}: {setup.get('state', 'no data')} "
                        f"OR {setup.get('or_low')}-{setup.get('or_high')} gap={cheap.reasons.get('gap_pct_value')} "
                        f"adr={cheap.reasons.get('adr_pct_value')}")
                    continue

                current_price = marketdata.current_price(symbol)
                rvol, rvol_info = marketdata.relative_volume(symbol, RVOL_LOOKBACK_DAYS)
                result = filters_orb_vwap.check_entry_vwap(
                    levels, rth_today, current_price, ORB_VWAP_CFG, now, rvol=rvol)
                result.reasons["rvol_detail"] = rvol_info
                log(f"{symbol}: {setup.get('state')}, price {current_price:.2f}: {result.reasons}")
                if not result.passed:
                    continue
            else:
                # Cheap first pass on the latest (still forming) bar's close; only a stock whose
                # setup is ready gets a fresh 1-minute quote and the volume check.
                result = filters.check_entry(levels, rth_today, float(rth_today["close"].iloc[-1]),
                                             min_gap_pct, orb_cfg, now, min_adr_pct, require_i2=REQUIRE_I2,
                                             require_range_check=REQUIRE_RANGE_CHECK,
                                             require_chase_check=REQUIRE_CHASE_CHECK)
                reason = _static_disqualify_reason(STRATEGY_MODE, result.reasons)
                if reason:
                    disqualified[symbol] = reason
                    disqualified_changed = True
                    log(f"{symbol}: disqualified for the rest of today ({reason})")
                    continue
                orb = result.reasons.get("orb", {})
                if orb.get("state") not in ("broken_out", "retest_held"):
                    log(f"{symbol}: {orb.get('state', 'no data')} "
                        f"OR {orb.get('or_low')}-{orb.get('or_high')} gap={result.reasons.get('gap_pct_value')} "
                        f"adr={result.reasons.get('adr_pct_value')}")
                    continue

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
                    continue
        except Exception as e:  # one bad symbol (yfinance hiccup) must not stop the others
            log(f"{symbol}: skipped, data error: {e!r}")
            continue

        initial_stop = result.reasons["initial_stop"]  # ORB: range low - 0.01; smart money: entry - 4%
        qty = sizing.size_position(nav, current_price, initial_stop, available_cash=available_cash)
        if qty <= 0:
            log(f"{symbol}: sized to 0 shares (available cash ${available_cash:.2f}), skipping.")
            continue

        contract = ibkr.qualify_stock(ib, symbol)
        if STRATEGY_MODE == "smart_money":
            r = result.reasons
            note = (f"Smart money inflow bar vol={r['signal_bar_volume_x']}x clv={r['signal_bar_clv']} "
                    f"net_flow=${r['big_net_flow_usd']:,} vwap={r['vwap_value']} gap={r['gap_pct_value']}")
            extra = {"strategy": "smart_money"}
        elif STRATEGY_MODE == "orb_vwap":
            setup = result.reasons["setup"]
            note = (f"ORB+VWAP {setup.get('state')} OR {setup['or_low']}-{setup['or_high']} "
                    f"vwap={setup.get('vwap_at_signal')} gap={result.reasons.get('gap_pct_value')} "
                    f"rvol={result.reasons.get('rvol_value')}")
            extra = {"strategy": "orb_vwap", "or_high": setup["or_high"], "or_low": setup["or_low"]}
        else:
            orb = result.reasons["orb"]
            note = (f"ORB breakout {orb.get('breakout_bar')} OR {orb['or_low']}-{orb['or_high']} "
                    f"gap={result.reasons.get('gap_pct_value')} rvol={result.reasons.get('rvol_value')}")
            extra = {"strategy": "skip_opening_trap", "or_high": orb["or_high"], "or_low": orb["or_low"]}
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

    if disqualified_changed:
        state.save_static_disqualified(today_str, STRATEGY_MODE, disqualified)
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
