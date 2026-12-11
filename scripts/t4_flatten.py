"""Flatten the T4 sim account's positions in the given markets with market orders, and confirm flat.
For leftovers (e.g. a run that died before its end-of-run flatten). Key from T4_API_KEY; use t4_flatten.ps1.
The market must be open: CME rejects orders in the 17:00-18:00 ET halt and at weekends."""
import argparse
import asyncio
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from run_live_t4 import MARKETS  # noqa: E402
from trading_agent.t4_client import MarketSpec, T4Client, T4ClientConfig  # noqa: E402


async def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--markets", default="ES", help="comma list, e.g. ES,NQ")
    args = p.parse_args()
    names = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
    specs = [MarketSpec(MARKETS[m].get("contract_id", m), MARKETS[m]["exchange_id"],
                        roll_days=MARKETS[m].get("roll_days", 0), price_divisor=MARKETS[m].get("price_divisor"),
                        monthly_roll_day=MARKETS[m].get("monthly_roll_day"),
                        monthly_offset=MARKETS[m].get("monthly_offset", 1)) for m in names]
    client = T4Client(T4ClientConfig(api_key=os.environ["T4_API_KEY"], env="sim", dry_run=False, markets=specs))
    task = asyncio.create_task(client.connect())
    for _ in range(60):
        if client.status == "live":
            break
        await asyncio.sleep(1)
    if client.status != "live":
        print("could not log in:", client.status)
        await client.stop(); task.cancel()
        return 2
    await asyncio.sleep(8)                      # position snapshot
    for f in client.feeds:
        print(f"{f.contract_id} net before: {f.net}")
        if f.net:
            await client.submit_market("short" if f.net > 0 else "long", abs(f.net), tag="TJ-FLAT-MANUAL", feed=f)
    for _ in range(30):
        if all(f.net == 0 for f in client.feeds):
            break
        await asyncio.sleep(1)
    for f in client.feeds:
        print(f"{f.contract_id} net after: {f.net}")
    await client.stop(); task.cancel()
    return 0 if all(f.net == 0 for f in client.feeds) else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
