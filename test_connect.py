#!/usr/bin/env python3
"""Quick smoke test: connect to IB Gateway and print account info. Run this first."""
from src import config, ibkr


def main():
    print(f"Connecting to {config.IBKR_HOST}:{config.IBKR_PORT} (clientId={config.IBKR_CLIENT_ID})...")
    ib = ibkr.connect(config.IBKR_CLIENT_ID)
    print("Connected:", ib.isConnected())

    accounts = ib.managedAccounts()
    print("Accounts:", accounts)

    for v in ib.accountSummary():
        if v.tag in ("NetLiquidation", "TotalCashValue", "BuyingPower"):
            print(f"  {v.tag}: {v.value} {v.currency}")

    positions = ib.positions()
    print(f"Open positions: {len(positions)}")
    for p in positions:
        print(f"  {p.contract.symbol}: {p.position} @ avg cost {p.avgCost}")

    ib.disconnect()


if __name__ == "__main__":
    main()
