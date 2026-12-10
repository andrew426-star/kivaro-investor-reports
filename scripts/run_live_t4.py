"""Live T4 adapter: feed real-time ES bars to BeginnerTrader and route signals.

Defaults to T4 simulator + dry-run (no orders submitted). Set --live-orders only
after Tyson confirms simulator behavior and authorizes live execution.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd

from trading_agent.t4_client import T4Client, T4ClientConfig, LiveBar
from trading_agent.trader import BeginnerTrader, STARTING_CAPITAL


class LiveTraderBridge:
    """Feeds completed bars to the agent and, with order routing on, keeps the T4 position equal to the
    agent's by sending a market order for every change in the agent's signed position (entry, exit,
    flip, exit+revenge in one bar). Stops/targets live inside the agent, so exits go out at bar close.

    Safety: the account must be flat when routing starts (or --flatten-orphans flattens it); each bar
    the T4 net position is checked against what we sent, and a mismatch that lasts 2 bars halts
    routing and flattens. On a clean stop the position is flattened before disconnecting."""

    MISMATCH_BARS_TO_HALT = 2

    def __init__(self, client: T4Client, agent: BeginnerTrader, dry_run: bool = True,
                 flatten_orphans: bool = False, run_id: str = "", bars_out: Optional[Path] = None):
        self.client = client
        self.agent = agent
        self.dry_run = dry_run
        self.routing = not dry_run
        self.flatten_orphans = flatten_orphans
        self.expected_net = 0          # T4 net position implied by the orders we have sent
        self.mismatch_bars = 0
        self.start_checked = False
        self.halt_reason: Optional[str] = None
        self.orders_sent = 0
        self._lock = asyncio.Lock()
        self.actions: list[dict] = []
        self.bars_seen = 0
        self.last_bar_t: Optional[int] = None
        self.run_id = run_id
        self.bars_out = bars_out      # every completed bar, for the daily replay check
        client.on_bar_complete = self._on_bar_complete_sync

    @staticmethod
    def prior_bars(history: list, completed: LiveBar, n: int = 50) -> pd.DataFrame:
        """Bars BEFORE the completed one, as in the backtest (df.iloc[i-50:i]).
        The aggregator has already appended `completed` to history; including it made the
        breakout rule (close > recent high) impossible, so only revenge entries ever fired."""
        prior = [b for b in history[-(n + 1):] if b.t < completed.t][-n:]
        return pd.DataFrame([{"open": b.o, "high": b.h, "low": b.l, "close": b.c, "volume": b.v} for b in prior])

    def _on_bar_complete_sync(self, bar: LiveBar, client: T4Client):
        self.bars_seen += 1
        self.last_bar_t = bar.t
        if self.bars_out is not None:
            with self.bars_out.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"run_id": self.run_id, "t": bar.t, "o": bar.o, "h": bar.h, "l": bar.l,
                                    "c": bar.c, "v": bar.v}) + "\n")
        lookback = self.prior_bars(client.aggregator.history, bar)   # snapshot now, before more bars arrive
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.on_bar_complete(bar, lookback))
        except RuntimeError:
            pass

    async def on_bar_complete(self, bar: LiveBar, lookback: pd.DataFrame):
        async with self._lock:
            ts = pd.Timestamp(bar.t, unit="ms", tz="UTC")
            if self.routing:
                await self._reconcile(ts)
            if len(lookback) < 3:
                return
            bar_s = pd.Series({"open": bar.o, "high": bar.h, "low": bar.l, "close": bar.c, "volume": bar.v})
            pos_before = self.agent.state.position
            action = self.agent.on_bar(bar_s, lookback, ts)
            pos_after = self.agent.state.position
            if not action:
                return
            record = {"run_id": self.run_id, "time": ts.isoformat(), "bar_close": bar.c, "action": action, "net_pos_state": pos_after,
                      "routed": self.routing and pos_after != pos_before}
            self.actions.append(record)
            self.client.log(f"AGENT ACTION {action} agent_pos={pos_after} routing={self.routing}", "warn")
            if self.routing and pos_after != pos_before:
                await self._send_delta(pos_after - pos_before, f"TJ-{action.get('action')}")

    async def _send_delta(self, delta: int, tag: str):
        side = "long" if delta > 0 else "short"
        oid = await self.client.submit_market(side, abs(delta), tag=tag)
        if oid is None:
            await self.halt(f"order not accepted for sending ({side} {abs(delta)} {tag})")
            return
        self.orders_sent += 1
        self.expected_net += delta

    async def _reconcile(self, ts: pd.Timestamp):
        net = self.client.net
        if not self.start_checked:
            self.start_checked = True
            self.expected_net = net
            if net != 0:
                if self.flatten_orphans:
                    self.client.log(f"Account holds {net} contracts at start; flattening (--flatten-orphans).", "warn")
                    await self._send_delta(-net, "TJ-FLAT-ORPHAN")
                else:
                    await self.halt(f"account not flat at start (net={net}); pass --flatten-orphans to clear it", flatten=False)
            return
        if net != self.expected_net:
            self.mismatch_bars += 1
            self.client.log(f"Position mismatch: T4 net={net} expected={self.expected_net} "
                            f"({self.mismatch_bars}/{self.MISMATCH_BARS_TO_HALT})", "warn")
            if self.mismatch_bars >= self.MISMATCH_BARS_TO_HALT:
                await self.halt(f"T4 net {net} != expected {self.expected_net}")
        else:
            self.mismatch_bars = 0

    async def flatten_account(self, tag: str = "TJ-FLAT"):
        net = self.client.net
        if net:
            await self.client.submit_market("short" if net > 0 else "long", abs(net), tag=tag)
            self.expected_net = 0

    async def halt(self, reason: str, flatten: bool = True):
        """Stop sending orders for the rest of this run (the agent keeps logging signals)."""
        self.routing = False
        self.halt_reason = reason
        self.client.log(f"ORDER ROUTING HALTED: {reason}", "err")
        self.actions.append({"run_id": self.run_id, "time": datetime.now(timezone.utc).isoformat(),
                             "action": {"action": "ROUTING_HALTED"},
                             "reason": reason, "t4_net": self.client.net})
        if flatten:
            await self.flatten_account("TJ-FLAT-HALT")


def parse_args():
    p = argparse.ArgumentParser(description="Run BeginnerTrader against T4 simulator/live feed")
    p.add_argument("--api-key", default=os.environ.get("T4_API_KEY", ""), help="T4 API key (or set T4_API_KEY)")
    p.add_argument("--env", choices=["sim"], default="sim", help="T4 environment (sim only for now)")
    p.add_argument("--live-orders", action="store_true", help="Submit real/sim orders. Default is dry-run signal logging.")
    p.add_argument("--flatten-orphans", action="store_true",
                   help="With --live-orders: if the account already holds ES at start (e.g. after a crash), flatten it "
                        "instead of refusing to trade. Only use on an account dedicated to the agent.")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--starting-capital", type=float, default=STARTING_CAPITAL)
    p.add_argument("--stop-min", type=float, default=12.0)
    p.add_argument("--stop-max", type=float, default=25.0)
    p.add_argument("--target-min", type=float, default=4.0)
    p.add_argument("--target-max", type=float, default=8.0)
    p.add_argument("--size2-prob", type=float, default=0.6)
    p.add_argument("--entry-lookback", type=int, default=4)
    p.add_argument("--drag-prob", type=float, default=0.85)
    p.add_argument("--remove-prob", type=float, default=0.7)
    p.add_argument("--revenge-prob", type=float, default=0.75)
    p.add_argument("--contracts-fixed", type=int, default=None)
    p.add_argument("--drag-min", type=float, default=8.0)
    p.add_argument("--drag-max", type=float, default=20.0)
    p.add_argument("--cut-winner-prob", type=float, default=0.4)
    p.add_argument("--cut-winner-min", type=float, default=1.5)
    p.add_argument("--cut-winner-max", type=float, default=4.0)
    p.add_argument("--panic-prob", type=float, default=0.5)
    p.add_argument("--multi-drag", action="store_true")
    p.add_argument("--max-trades-per-day", type=int, default=None)
    p.add_argument("--slippage-ticks-per-side", type=float, default=0.0)
    p.add_argument("--remove-mae-min", type=float, default=None,
                   help="Min MAE (pts) before stop removal; default keeps legacy >5pt rule")
    p.add_argument("--panic-pain-min", type=float, default=0.5)
    p.add_argument("--remove-before-drag", action="store_true")
    p.add_argument("--tilt-decay", type=float, default=0.0)
    p.add_argument("--tilt-loss-ref", type=float, default=1000.0)
    p.add_argument("--tilt-size-extra", type=float, default=0.0)
    p.add_argument("--tilt-max-contracts", type=int, default=4)
    p.add_argument("--tilt-stop-widen", type=float, default=0.0)
    p.add_argument("--tilt-revenge-boost", type=float, default=0.0)
    p.add_argument("--tilt-panic-cut", type=float, default=0.0)
    p.add_argument("--tilt-day-loss", type=float, default=None)
    p.add_argument("--tilt-hold-prob", type=float, default=0.0)
    p.add_argument("--tilt-quit-prob", type=float, default=0.0)
    p.add_argument("--flip-speed-pts", type=float, default=None)
    p.add_argument("--flip-speed-bars", type=int, default=2)
    p.add_argument("--flip-prob", type=float, default=0.0)
    p.add_argument("--flip-back-prob", type=float, default=0.0)
    p.add_argument("--max-flips-per-day", type=int, default=6)
    p.add_argument("--actions-out", default="results/live_actions.jsonl")
    p.add_argument("--stop-at", default=None,
                   help="ISO time with offset (e.g. 2026-12-09T09:30:00-05:00): disconnect cleanly at this time")
    p.add_argument("--stats-out", default=None, help="Append final agent stats as one JSON line to this file")
    p.add_argument("--bars-out", default=None, help="Append every completed 5-min bar (JSONL) for the replay check")
    p.add_argument("--meta-out", default=None,
                   help="Append one JSON line per process start: run_id, seed, agent params (needed by the replay check)")
    p.add_argument("--orders-out", default=None, help="Append T4 order updates seen this run (JSONL) at exit")
    return p.parse_args()


async def main():
    args = parse_args()
    if not args.api_key:
        raise SystemExit("Missing T4 API key. Pass --api-key or set T4_API_KEY. Do not commit keys.")

    dry_run = not args.live_orders
    config = T4ClientConfig(api_key=args.api_key, env=args.env, dry_run=dry_run)
    client = T4Client(config)
    agent_kwargs = dict(
        stop_min=args.stop_min,
        stop_max=args.stop_max,
        target_min=args.target_min,
        target_max=args.target_max,
        size2_prob=args.size2_prob,
        entry_lookback=args.entry_lookback,
        drag_prob=args.drag_prob,
        remove_prob=args.remove_prob,
        revenge_prob=args.revenge_prob,
        contracts_fixed=args.contracts_fixed,
        drag_min=args.drag_min,
        drag_max=args.drag_max,
        cut_winner_prob=args.cut_winner_prob,
        cut_winner_min=args.cut_winner_min,
        cut_winner_max=args.cut_winner_max,
        panic_prob=args.panic_prob,
        multi_drag=args.multi_drag,
        max_trades_per_day=args.max_trades_per_day,
        slippage_ticks_per_side=args.slippage_ticks_per_side,
        remove_mae_min=args.remove_mae_min,
        panic_pain_min=args.panic_pain_min,
        remove_before_drag=args.remove_before_drag,
        tilt_decay=args.tilt_decay,
        tilt_loss_ref=args.tilt_loss_ref,
        tilt_size_extra=args.tilt_size_extra,
        tilt_max_contracts=args.tilt_max_contracts,
        tilt_stop_widen=args.tilt_stop_widen,
        tilt_revenge_boost=args.tilt_revenge_boost,
        tilt_panic_cut=args.tilt_panic_cut,
        tilt_day_loss=args.tilt_day_loss,
        tilt_hold_prob=args.tilt_hold_prob,
        tilt_quit_prob=args.tilt_quit_prob,
        flip_speed_pts=args.flip_speed_pts,
        flip_speed_bars=args.flip_speed_bars,
        flip_prob=args.flip_prob,
        flip_back_prob=args.flip_back_prob,
        max_flips_per_day=args.max_flips_per_day,
    )
    agent = BeginnerTrader(starting_capital=args.starting_capital, seed=args.seed, **agent_kwargs)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if args.meta_out:
        mp = Path(args.meta_out)
        mp.parent.mkdir(parents=True, exist_ok=True)
        with mp.open("a", encoding="utf-8") as f:
            f.write(json.dumps({"run_id": run_id, "started": datetime.now(timezone.utc).isoformat(), "seed": args.seed,
                                "starting_capital": args.starting_capital, "live_orders": not dry_run,
                                "agent_kwargs": agent_kwargs}) + "\n")
    bars_path = Path(args.bars_out) if args.bars_out else None
    if bars_path:
        bars_path.parent.mkdir(parents=True, exist_ok=True)
    bridge = LiveTraderBridge(client, agent, dry_run=dry_run, flatten_orphans=args.flatten_orphans,
                              run_id=run_id, bars_out=bars_path)
    out_path = Path(args.actions_out)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    written = 0

    def flush_actions():
        nonlocal written
        if len(bridge.actions) > written:
            with out_path.open("a", encoding="utf-8") as f:
                for rec in bridge.actions[written:]:
                    f.write(json.dumps(rec, default=str) + "\n")
            written = len(bridge.actions)

    async def write_actions():
        while not client._stop.is_set():
            await asyncio.sleep(5)
            flush_actions()

    async def stop_at(when: datetime):
        delay = (when - datetime.now(timezone.utc)).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        client.log(f"Reached --stop-at {when.isoformat()}; disconnecting.", "warn")
        if bridge.routing and client.net:
            async with bridge._lock:
                client.log(f"Flattening T4 position {client.net} before disconnecting.", "warn")
                bridge.routing = False
                await bridge.flatten_account("TJ-FLAT-EOD")
            for _ in range(30):            # wait up to 30s for the fill to show
                if client.net == 0:
                    break
                await asyncio.sleep(1)
            client.log(f"T4 net after end-of-run flatten: {client.net}", "warn" if client.net == 0 else "err")
        client._stop.set()
        if client.ws is not None:
            await client.ws.close()

    def _stop(*_):
        client.log("Stopping live adapter...", "warn")
        client._stop.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _stop)
        except Exception:
            pass

    stop_when = datetime.fromisoformat(args.stop_at) if args.stop_at else None
    if stop_when is not None and stop_when <= datetime.now(timezone.utc):
        client.log(f"--stop-at {args.stop_at} already passed; not connecting.", "warn")
        return 0
    writer = asyncio.create_task(write_actions())
    stopper = asyncio.create_task(stop_at(stop_when)) if stop_when else None

    async def status_log():
        # every 15 min: proves the feed is alive even when the agent is quiet
        while not client._stop.is_set():
            await asyncio.sleep(900)
            last = pd.Timestamp(bridge.last_bar_t, unit="ms", tz="UTC").isoformat() if bridge.last_bar_t else None
            client.log(f"STATUS bars={bridge.bars_seen} last_bar={last} agent_pos={agent.state.position} "
                       f"trades={len(agent.state.trades)} actions={len(bridge.actions)} t4_net={client.net} "
                       f"routing={bridge.routing} orders={bridge.orders_sent}")
    status = asyncio.create_task(status_log())
    try:
        await client.connect()
    finally:
        client._stop.set()
        writer.cancel()
        if stopper:
            stopper.cancel()
        status.cancel()
        flush_actions()
        stats = agent.get_stats()
        client.log(f"Final agent stats snapshot: {json.dumps(stats, default=str)}")
        if args.orders_out and client.raw_orders:
            op = Path(args.orders_out)
            op.parent.mkdir(parents=True, exist_ok=True)
            with op.open("a", encoding="utf-8") as f:
                for uid, o in client.raw_orders.items():
                    f.write(json.dumps({"run_id": run_id, "uniqueId": uid, "order": o}, default=str) + "\n")
        if args.stats_out:
            sp = Path(args.stats_out)
            sp.parent.mkdir(parents=True, exist_ok=True)
            with sp.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"ended": datetime.now(timezone.utc).isoformat(), "seed": args.seed,
                                    "run_id": run_id, "stats": stats, "live_orders": not dry_run,
                                    "orders_sent": bridge.orders_sent, "halt_reason": bridge.halt_reason,
                                    "t4_net_at_end": client.net}, default=str) + "\n")
        await client.stop()
    if client.status == "error":
        return 2   # login refused: retrying will not help
    if stop_when is not None and datetime.now(timezone.utc) < stop_when:
        return 1   # connection ended early: let the supervisor reconnect
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()) or 0)
