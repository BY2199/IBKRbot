#!/usr/bin/env python3
"""Manual single-symbol test tool.

    python bot.py --symbol NVDA --check-only   # just show whether filters pass, no order
    python bot.py --symbol NVDA                # place a real paper BUY + protective stop if filters pass

Useful for testing the pipeline on one name without waiting for cycle.py's schedule.
"""
import argparse

from src import config, ibkr, marketdata, filters, sizing, state, time_gate, execution


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbol", required=True)
    parser.add_argument("--check-only", action="store_true")
    args = parser.parse_args()
    symbol = args.symbol.upper()

    phase = time_gate.phase()
    print(f"Time gate phase: {phase}")

    today_str = time_gate.today_et_date_str()
    trades_today = state.today_trade_count(today_str)
    if trades_today >= config.MAX_TRADES_PER_DAY:
        print(f"Max trades/day already reached ({trades_today}/{config.MAX_TRADES_PER_DAY}).")
        if not args.check_only:
            return
    if symbol in state.symbols_entered_today(today_str):
        print(f"{symbol} was already bought today; the strategy trades each symbol once per day.")
        if not args.check_only:
            return

    levels = marketdata.daily_levels(symbol)
    rth_today = filters.today_rth_bars(marketdata.intraday_bars(symbol, include_premarket=False))
    current_price = marketdata.current_price(symbol)
    print(f"Current price: {current_price}")

    min_gap_pct = config.STRATEGY["entry_filters"]["D3_gap_pct"]["min_gap_pct"]
    result = filters.check_entry(levels, rth_today, current_price, min_gap_pct,
                                 config.STRATEGY["entry_trigger"], time_gate.now_et())
    i3 = config.STRATEGY["entry_filters"]["I3_relative_volume"]
    rvol, rvol_info = marketdata.relative_volume(symbol, i3.get("lookback_days", 20))
    result = filters.apply_relative_volume(result, rvol, i3["min_relative_volume"])
    result.reasons["rvol_detail"] = rvol_info
    print("Filter results:")
    for k, v in result.reasons.items():
        print(f"  {k}: {v}")
    print(f"PASSED: {result.passed}")

    if args.check_only or not result.passed:
        return

    if phase != "entries_allowed":
        print(f"Phase is '{phase}', not 'entries_allowed' -- refusing to place a real order.")
        return

    ib = ibkr.connect(config.IBKR_CLIENT_ID)
    try:
        account_values = {v.tag: v.value for v in ib.accountSummary() if v.tag == "NetLiquidation"}
        nav = float(account_values.get("NetLiquidation", config.PORTFOLIO_VALUE_USD))

        initial_stop = result.reasons["initial_stop"]  # opening-range low - 0.01
        qty = sizing.size_position(nav, current_price, initial_stop)
        if qty <= 0:
            print("Sized to 0 shares, not placing an order.")
            return

        confirm = input(f"Place REAL paper BUY {qty} {symbol} @ ~{current_price:.2f}, stop {initial_stop:.2f}? [y/N] ")
        if confirm.strip().lower() != "y":
            print("Cancelled.")
            return

        contract = ibkr.qualify_stock(ib, symbol)
        orb = result.reasons["orb"]
        pos = execution.enter_position(ib, contract, symbol, qty, current_price, initial_stop,
                                       "manual bot.py entry",
                                       extra={"or_high": orb["or_high"], "or_low": orb["or_low"]})
        if pos is not None:
            positions = state.load_positions()
            positions[symbol] = pos
            state.save_positions(positions)
    finally:
        ib.disconnect()


if __name__ == "__main__":
    main()
