"""Live T4 adapter: feed real-time ES bars to BeginnerTrader and route signals.

Defaults to T4 simulator + dry-run (no orders submitted). Set --live-orders only
after Tyson confirms simulator behavior and authorizes live execution.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import pickle
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import numpy as np
import pandas as pd

from trading_agent.market_hours import effective_stop
from trading_agent.t4_client import T4Client, T4ClientConfig, LiveBar, MarketSpec, MarketView
from trading_agent.trader import BeginnerTrader, STARTING_CAPITAL


class LiveTraderBridge:
    """Feeds completed bars to the agent and, with order routing on, keeps the T4 position equal to the
    agent's by sending a market order for every change in the agent's signed position (entry, exit,
    flip, exit+revenge in one bar). Stops live inside the agent, so a stop exit goes out at bar close (the
    beginner decides then whether to take, drag or pull it). With target_orders on, each trade's profit target
    rests at T4 as a day limit order, so it fills inside the bar at the target, as the backtest books it
    (target_limit); the limit is pulled before any other exit, and its fills count toward the expected position.

    Safety: on the first bar the T4 position is checked against the agent's (flat, or the position a resumed
    agent holds). A T4 position the agent does not hold is flattened (--flatten-orphans) or halts routing; an
    agent position T4 does not hold is force-closed in the agent's books at the bar close (FORCED_SYNC).
    Each later bar the T4 net is checked against what we sent; a mismatch that lasts 2 bars halts routing and
    flattens. On a clean stop T4 is flattened and the agent's open trade is closed at the last bar close
    (FORCED_EOD), so every loss T4 realizes also shows in the agent's stats.

    With a state file the agent (and the global RNG it draws from) is saved after every bar, so a process that
    reconnects after a drop carries on with the same agent and open trade instead of starting fresh."""

    MISMATCH_BARS_TO_HALT = 2
    HISTORY_KEEP = 60

    def __init__(self, client: T4Client, agent: BeginnerTrader, dry_run: bool = True,
                 flatten_orphans: bool = False, run_id: str = "", bars_out: Optional[Path] = None,
                 actions_out: Optional[Path] = None, state_file: Optional[Path] = None,
                 state_key: Optional[dict] = None, history: Optional[list] = None,
                 target_orders: bool = False):
        self.client = client
        self.agent = agent
        tick = getattr(agent, "tick_size", 0.25)
        self.price_decimals = max(2, len(f"{tick:.10f}".rstrip("0").split(".")[1]))   # log format: 2 (ES), 5 (6E)
        self.dry_run = dry_run
        self.routing = not dry_run
        self.flatten_orphans = flatten_orphans
        self.expected_net = 0          # T4 net position implied by the orders we have sent
        self.mismatch_bars = 0
        self.start_checked = False
        self.halt_reason: Optional[str] = None
        self.orders_sent = 0
        self.target_orders = target_orders
        self.tgt: Optional[dict] = None   # resting target: cl, uid, sign (+1 buy / -1 sell), qty, price, filled, key
        self._lock = asyncio.Lock()
        self.actions: list[dict] = []
        self.bars_seen = 0
        self.last_bar_t: Optional[int] = None
        self.last_bar_close: Optional[float] = None
        self.run_id = run_id
        self.bars_out = bars_out      # every completed bar, for the daily replay check
        self.actions_out = actions_out
        self.state_file = state_file
        self.state_key = state_key or {}
        self.history: list[LiveBar] = list(history or [])   # bars this agent has seen (carried over on resume)
        client.on_bar_complete = self._on_bar_complete_sync

    # ---- records and state -------------------------------------------------------------------------------
    def _record(self, rec: dict):
        """Keep an action record and write it out at once (a crash must not lose it: the replay check needs it)."""
        self.actions.append(rec)
        if self.actions_out is not None:
            with self.actions_out.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")

    def save_state(self, ended: bool = False):
        if self.state_file is None:
            return
        st = {"version": 1, "key": self.state_key, "run_id": self.run_id, "ended": ended,
              "saved": datetime.now(timezone.utc).isoformat(), "agent": self.agent,
              "rng": np.random.get_state(), "last_bar_t": self.last_bar_t,
              "market_id": getattr(getattr(self.client, "feed", None), "market_id", None),
              "history": [dict(t=b.t, o=b.o, h=b.h, l=b.l, c=b.c, v=b.v) for b in self.history[-self.HISTORY_KEEP:]]}
        tmp = self.state_file.with_suffix(self.state_file.suffix + ".tmp")
        with tmp.open("wb") as f:
            pickle.dump(st, f)
        # On Windows the replace fails while another process has the file open (the dashboard reading it, a virus
        # scanner). Retry briefly; if it still fails, keep the older save rather than raise: an exception here would
        # stop this bar's order from being sent.
        for attempt in range(10):
            try:
                os.replace(tmp, self.state_file)
                return
            except PermissionError:
                time.sleep(0.02)
        self.client.log(f"Could not save the agent state to {self.state_file} (file in use); the next bar retries.", "err")

    # ---- bars --------------------------------------------------------------------------------------------
    @staticmethod
    def prior_bars(history: list, completed: LiveBar, n: int = 50) -> pd.DataFrame:
        """Bars BEFORE the completed one, as in the backtest (df.iloc[i-50:i]).
        The completed bar may already be in history; including it made the breakout rule
        (close > recent high) impossible, so only revenge entries ever fired."""
        prior = [b for b in history[-(n + 1):] if b.t < completed.t][-n:]
        return pd.DataFrame([{"open": b.o, "high": b.h, "low": b.l, "close": b.c, "volume": b.v} for b in prior])

    def _on_bar_complete_sync(self, bar: LiveBar, client: T4Client):
        self.bars_seen += 1
        self.last_bar_t = bar.t
        self.last_bar_close = bar.c
        if self.bars_out is not None:
            with self.bars_out.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"run_id": self.run_id, "t": bar.t, "o": bar.o, "h": bar.h, "l": bar.l,
                                    "c": bar.c, "v": bar.v}) + "\n")
        lookback = self.prior_bars(self.history, bar)   # snapshot now, before more bars arrive
        self.history.append(bar)
        del self.history[:-self.HISTORY_KEEP]
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.on_bar_complete(bar, lookback))
        except RuntimeError:
            pass

    async def on_bar_complete(self, bar: LiveBar, lookback: pd.DataFrame):
        async with self._lock:
            ts = pd.Timestamp(bar.t, unit="ms", tz="UTC")
            if self.routing:
                await self._reconcile(ts, bar)
            if len(lookback) < 3:
                return
            bar_s = pd.Series({"open": bar.o, "high": bar.h, "low": bar.l, "close": bar.c, "volume": bar.v})
            pos_before = self.agent.state.position
            key_before = self._trade_key()
            action = self.agent.on_bar(bar_s, lookback, ts)
            pos_after = self.agent.state.position
            if self.routing and self.tgt and self.tgt["filled"] >= self.tgt["qty"] and pos_after \
                    and self._trade_key() == self.tgt["key"]:
                # T4 filled the target but this bar did not reach it in our bars (a missed print): book it
                self.client.log(f"Target limit filled at {self.tgt['price']} but the bar did not reach it; "
                                f"closing the agent's trade there.", "warn")
                self.agent.exit_trade({"exit": True, "exit_price": self.tgt["price"], "exit_reason": "TARGET"}, ts)
                # The replay check applies a 'pre' record before the bar it names: the next bar, which is the same
                # point in the agent's sequence as right after this one.
                self._record({"run_id": self.run_id, "time": (ts + pd.Timedelta(minutes=5)).isoformat(),
                              "bar_close": self.tgt["price"], "action": {"action": "EXIT", "reason": "TARGET"},
                              "note": "target limit filled; our bars missed the print", "net_pos_state": 0,
                              "routed": False, "forced": "pre"})
                action = action or {"action": "EXIT", "reason": "TARGET_FILL"}
                pos_after = self.agent.state.position
            self.save_state()
            tr = self.agent.state.current_trade
            def _px(v):
                return "none" if v is None else f"{v:.{self.price_decimals}f}"
            held = ""
            if tr is not None and pos_after:
                stop = "removed" if self.agent.state.stop_removed else _px(tr.stop_price)
                held = f" entry={_px(tr.entry_price)} stop={stop} target={_px(tr.target_price)}"
            self.client.log(f"bar {ts:%H:%M}Z o={_px(bar.o)} h={_px(bar.h)} l={_px(bar.l)} c={_px(bar.c)} "
                            f"pos={pos_after:+d}{held} trades={len(self.agent.state.trades)}{self._t4_pnl()}")
            if not action:
                return
            changed = pos_after != pos_before or self._trade_key() != key_before
            self._record({"run_id": self.run_id, "time": ts.isoformat(), "bar_close": bar.c, "action": action,
                          "net_pos_state": pos_after, "routed": self.routing and changed})
            self.client.log(f"AGENT ACTION {action} agent_pos={pos_after} routing={self.routing}", "warn")
            if self.routing and changed:
                await self._route_to(pos_after, f"TJ-{action.get('action')}")

    def _t4_pnl(self) -> str:
        """T4's own position P&L (USD) for the per-bar log line, when T4 has sent it (live orders only)."""
        feed = getattr(self.client, "feed", None)
        parts = [f"t4_{k}={v:.2f}" for k, v in (("upl", getattr(feed, "t4_upl", None)),
                                                ("rpl", getattr(feed, "t4_rpl", None))) if v is not None]
        return (" " + " ".join(parts)) if parts else ""

    # ---- orders ------------------------------------------------------------------------------------------
    def _trade_key(self):
        tr = self.agent.state.current_trade
        if tr is None or not self.agent.state.position:
            return None
        return (str(tr.entry_time), tr.side, tr.entry_price, tr.contracts)

    async def _route_to(self, target_pos: int, tag: str):
        """Bring T4 to the agent's position: pull the resting target (counting any fills it got first), send a
        market order for the difference, then rest the new trade's target."""
        await self._cancel_target()
        delta = target_pos - self.expected_net
        if delta:
            await self._send_delta(delta, tag)
        if target_pos and self.routing:
            await self._place_target()

    async def _place_target(self):
        tr = self.agent.state.current_trade
        if not self.target_orders or tr is None or tr.target_price is None:
            return
        pos = self.agent.state.position
        price = self.agent.limit_price(tr.side, tr.target_price)
        side = "short" if pos > 0 else "long"
        cl = await self.client.submit_limit(side, abs(pos), price, tag="TJ-TGT")
        if cl is None:
            self.client.log("Target limit not sent; this trade's target exits at bar close instead.", "warn")
            return
        self.orders_sent += 1
        self.tgt = {"cl": cl, "uid": None, "sign": 1 if side == "long" else -1, "qty": abs(pos),
                    "price": price, "filled": 0, "key": self._trade_key()}

    @staticmethod
    def _dec(v) -> float:
        try:
            return float(v.get("value") if isinstance(v, dict) else v or 0)
        except Exception:
            return 0.0

    def _sync_target(self) -> Optional[dict]:
        """Count new fills of the resting target into expected_net; returns T4's latest update for it."""
        if not self.tgt:
            return None
        o = self.client.order_by_clordid(self.tgt["cl"])
        if o is None:
            return None
        self.tgt["uid"] = o.get("uniqueId") or self.tgt["uid"]
        filled = int(round(self._dec(o.get("totalFillVolume"))))
        if filled > self.tgt["filled"]:
            self.expected_net += self.tgt["sign"] * (filled - self.tgt["filled"])
            self.client.log(f"Target limit filled {filled}/{self.tgt['qty']} at {self.tgt['price']}", "warn")
            self.tgt["filled"] = filled
        return o

    @staticmethod
    def _working(o: Optional[dict]) -> bool:
        return o is not None and o.get("status") in (1, "ORDER_STATUS_WORKING", 4, "ORDER_STATUS_HELD")

    async def _cancel_target(self, wait_s: float = 5.0):
        """Pull the resting target and wait until T4 confirms it is done, so a late fill is not missed."""
        if not self.tgt:
            return
        o = self._sync_target()
        if self.tgt["filled"] < self.tgt["qty"]:
            if o is None:   # T4 has not reported the order yet: give it a moment
                for _ in range(int(wait_s / 0.1)):
                    await asyncio.sleep(0.1)
                    o = self._sync_target()
                    if o is not None:
                        break
            if self._working(o) and self.tgt["uid"]:
                await self.client.pull_order(self.tgt["uid"])
                for _ in range(int(wait_s / 0.1)):
                    await asyncio.sleep(0.1)
                    o = self._sync_target()
                    if not self._working(o):
                        break
                if self._working(o):
                    self.client.log("Target limit still working after the pull; checking again next bar.", "err")
            elif o is None:
                self.client.log("T4 never reported the target limit; it may still be working.", "err")
        self.tgt = None

    async def _pull_stale_targets(self):
        """A target limit left working by an earlier process (a crash, a restart) is pulled before trading."""
        raw = getattr(self.client, "raw_orders", {}) or {}
        for uid, o in list(raw.items()):
            if str(o.get("tag", "")).startswith("TJ-TGT") and self._working(o):
                self.client.log(f"Pulling a target limit left working by an earlier run ({uid}).", "warn")
                await self.client.pull_order(uid)

    async def _send_delta(self, delta: int, tag: str):
        side = "long" if delta > 0 else "short"
        oid = await self.client.submit_market(side, abs(delta), tag=tag)
        if oid is None:
            await self.halt(f"order not accepted for sending ({side} {abs(delta)} {tag})")
            return
        self.orders_sent += 1
        self.expected_net += delta

    def force_close(self, price: float, ts: pd.Timestamp, reason: str, phase: str):
        """Close the agent's open trade in its own books at `price` (T4 no longer holds / will not hold it).
        phase 'pre' = before the agent sees the bar at `ts`; 'post' = after the last bar. The replay check
        applies the same close at the same point."""
        if self.agent.state.position == 0:
            return
        pos = self.agent.state.position
        self.agent.exit_trade({"exit": True, "exit_price": price, "exit_reason": reason}, ts)
        t = self.agent.state.trades[-1]
        self.client.log(f"FORCED CLOSE of agent position {pos} at {price} ({reason}): "
                        f"gross ${t.pnl_gross:.2f}", "warn")
        self._record({"run_id": self.run_id, "time": ts.isoformat(), "bar_close": price,
                      "action": {"action": "EXIT", "reason": reason}, "net_pos_state": 0,
                      "routed": False, "forced": phase})
        self.save_state()

    async def _reconcile(self, ts: pd.Timestamp, bar: LiveBar):
        if not self.start_checked and self.target_orders:
            await self._pull_stale_targets()
            await asyncio.sleep(1.0)    # let a fill that raced the pull reach the position
        self._sync_target()
        net = self.client.net
        if not self.start_checked:
            self.start_checked = True
            agent_pos = self.agent.state.position
            self.expected_net = net
            if net == agent_pos:
                if net:
                    self.client.log(f"Resumed: T4 position {net} matches the agent's open trade.", "warn")
                    await self._place_target()
                return
            if agent_pos != 0:
                self.client.log(f"T4 holds {net} but the resumed agent holds {agent_pos}; closing the agent's "
                                f"trade at this bar's close.", "warn")
                self.force_close(bar.c, ts, "FORCED_SYNC", "pre")
            if net != 0:
                self._record({"run_id": self.run_id, "time": ts.isoformat(), "action": {"action": "ORPHAN_POSITION"},
                              "t4_net": net, "approx_price": bar.c, "flattened": self.flatten_orphans})
                if self.flatten_orphans:
                    self.client.log(f"Account holds {net} contracts the agent does not; flattening (--flatten-orphans).", "warn")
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

    async def end_of_run(self):
        """Clean stop: flatten T4 and book the agent's open trade at the last bar close (FORCED_EOD)."""
        async with self._lock:
            if self.routing:
                tgt = self.tgt
                await self._cancel_target()
                self.routing = False
                if tgt and tgt["filled"] >= tgt["qty"] and self.agent.state.position != 0 \
                        and self._trade_key() == tgt["key"] and self.last_bar_t is not None:
                    # T4 filled the target after the last bar closed: the trade ended there, not at the close
                    self.force_close(tgt["price"], pd.Timestamp(self.last_bar_t, unit="ms", tz="UTC"),
                                     "TARGET", "post")
                if self.agent.state.position != 0 and self.last_bar_t is not None:
                    self.force_close(self.last_bar_close, pd.Timestamp(self.last_bar_t, unit="ms", tz="UTC"),
                                     "FORCED_EOD", "post")
                if self.client.net or self.expected_net:
                    self.client.log(f"Flattening T4 position {self.client.net or self.expected_net} before disconnecting.", "warn")
                    await self.flatten_account("TJ-FLAT-EOD")
            self.save_state(ended=True)

    async def flatten_account(self, tag: str = "TJ-FLAT"):
        net = self.client.net
        if not net and self.expected_net:
            # T4 has not reported a position (e.g. none since a reconnect): close what our own orders opened
            self.client.log(f"T4 reports no position; flattening the {self.expected_net} our orders hold.", "warn")
            net = self.expected_net
        if net:
            await self.client.submit_market("short" if net > 0 else "long", abs(net), tag=tag)
            self.expected_net = 0

    async def halt(self, reason: str, flatten: bool = True):
        """Stop sending orders for the rest of this run (the agent keeps logging signals)."""
        self.routing = False
        self.halt_reason = reason
        self.client.log(f"ORDER ROUTING HALTED: {reason}", "err")
        await self._cancel_target()
        self._record({"run_id": self.run_id, "time": datetime.now(timezone.utc).isoformat(),
                      "action": {"action": "ROUTING_HALTED"},
                      "reason": reason, "t4_net": self.client.net})
        if flatten:
            await self.flatten_account("TJ-FLAT-HALT")


def load_state(path: Path, state_key: dict, max_gap_min: float, log) -> Optional[tuple]:
    """Load a saved agent to resume, or None (missing, ended, other params, too old, unreadable).
    On success the global RNG is restored too, so the agent draws the same numbers it would have."""
    if not path.exists():
        return None
    try:
        with path.open("rb") as f:
            st = pickle.load(f)
        age_min = (datetime.now(timezone.utc) - datetime.fromisoformat(st["saved"])).total_seconds() / 60
        if st.get("ended"):
            log("Saved agent state is from a run that already ended; starting a fresh agent.", "warn")
            return None
        if json.dumps(st.get("key"), sort_keys=True, default=str) != json.dumps(state_key, sort_keys=True, default=str):
            log("Saved agent state has different params; starting a fresh agent.", "warn")
            return None
        if age_min > max_gap_min:
            log(f"Saved agent state is {age_min:.0f} min old (> {max_gap_min:.0f}); starting a fresh agent.", "warn")
            return None
        agent = st["agent"]
        np.random.set_state(st["rng"])
        if not hasattr(agent, "rng"):       # saved before agents had their own generator: it drew from the global one
            agent.rng = np.random.RandomState()
            agent.rng.set_state(st["rng"])
        for attr, default in (("point_value", 50.0), ("tick_size", 0.25)):
            if not hasattr(agent, attr):
                setattr(agent, attr, default)
        history = [LiveBar(**b) for b in st["history"]]
        log(f"Resumed agent from run {st['run_id']} (saved {age_min:.1f} min ago): "
            f"position={agent.state.position} trades={len(agent.state.trades)}", "warn")
        return agent, history, st["run_id"], st.get("market_id")
    except Exception as e:     # a corrupt state file must not stop the run
        log(f"Could not load agent state ({e!r}); starting a fresh agent.", "err")
        return None


def parse_args():
    p = argparse.ArgumentParser(description="Run BeginnerTrader against T4 simulator/live feed")
    p.add_argument("--api-key", default=os.environ.get("T4_API_KEY", ""), help="T4 API key (or set T4_API_KEY)")
    p.add_argument("--env", choices=["sim"], default="sim", help="T4 environment (sim only for now)")
    p.add_argument("--live-orders", action="store_true", help="Submit real/sim orders. Default is dry-run signal logging.")
    p.add_argument("--flatten-orphans", action="store_true",
                   help="With --live-orders: if the account already holds ES at start (e.g. after a crash), flatten it "
                        "instead of refusing to trade. Only use on an account dedicated to the agent.")
    p.add_argument("--markets", default=None,
                   help="Several markets on ONE T4 login, e.g. ES,NQ (T4 allows one session per API key, so separate "
                        "runner processes log each other out). Each gets its own agent; settings from MARKETS. "
                        "Output paths then need a {m} placeholder (ES -> '', NQ -> '_NQ')")
    p.add_argument("--log-out", default=None,
                   help="Per-market log file (append), e.g. results/x{m}.live.log, for watching one agent")
    p.add_argument("--exchange-id", default="CME_Eq", help="T4 exchange id (CME_Eq for ES/NQ)")
    p.add_argument("--contract-id", default="ES", help="T4 contract id: ES, NQ, ...")
    p.add_argument("--market-id", default=None,
                   help="T4 market id, e.g. 'XCME_Eq NQ (Z26)'. Default: quarterly front month of the contract")
    p.add_argument("--point-value", type=float, default=50.0, help="$ per point per contract (ES 50, NQ 20)")
    p.add_argument("--tick-size", type=float, default=0.25)
    p.add_argument("--point-scale", type=float, default=1.0,
                   help="Multiply every point-based setting (stops, targets, drag, cut-winner, MAE, flip speed) by this, "
                        "to carry the ES-tuned agent to a market that moves more points per bar (NQ ~6.4)")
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
    p.add_argument("--target-orders", action="store_true",
                   help="Rest each trade's profit target at T4 as a day limit order, so it fills inside the bar at "
                        "the target (the agent books TARGET exits as that limit fills: target_limit)")
    p.add_argument("--tilt-day-loss", type=float, default=None)
    p.add_argument("--tilt-hold-prob", type=float, default=0.0)
    p.add_argument("--tilt-quit-prob", type=float, default=0.0)
    p.add_argument("--flip-speed-pts", type=float, default=None)
    p.add_argument("--flip-speed-bars", type=int, default=2)
    p.add_argument("--flip-prob", type=float, default=0.0)
    p.add_argument("--flip-back-prob", type=float, default=0.0)
    p.add_argument("--max-flips-per-day", type=int, default=6)
    p.add_argument("--actions-out", default="results/live_actions.jsonl")
    p.add_argument("--stop-file", default=None,
                   help="Path checked every 2s: when it exists, flatten every market, wait for the fills, and exit "
                        "(an early clean stop; scripts/t4_stop.ps1 creates it)")
    p.add_argument("--stop-at", default=None,
                   help="ISO time with offset (e.g. 2026-12-09T09:30:00-05:00): flatten and disconnect at this time. "
                        "A time in the 17:00-18:00 ET halt or the weekend is moved to 16:50 ET, when a flatten still fills")
    p.add_argument("--state-file", default=None,
                   help="Save the agent after every bar; a restart with the same params resumes it (keeps an open trade "
                        "across a reconnect). Use one file per run (the nightly script stamps it)")
    p.add_argument("--resume-max-gap-min", type=float, default=240.0,
                   help="Do not resume a saved agent older than this many minutes")
    p.add_argument("--stats-out", default=None, help="Append final agent stats as one JSON line to this file")
    p.add_argument("--bars-out", default=None, help="Append every completed 5-min bar (JSONL) for the replay check")
    p.add_argument("--meta-out", default=None,
                   help="Append one JSON line per process start: run_id, seed, agent params (needed by the replay check)")
    p.add_argument("--orders-out", default=None, help="Append T4 order updates seen this run (JSONL) at exit")
    p.add_argument("--t4-journal-out", default=None,
                   help="Append T4's order updates, fills, rejects and connection events as they arrive (JSONL), "
                        "for the dashboard's order book, fills and alerts. Account-wide: no {m}.")
    p.add_argument("--t4-live-out", default=None,
                   help="Rewrite a JSON snapshot of what T4 shows (account, risk, positions, depth, quotes, time & "
                        "sales) every second, for the dashboard. Account-wide: no {m}.")
    return p.parse_args()


# Per-market settings for --markets. point_scale carries the ES-tuned point settings to a market that moves more
# or fewer points per bar (NQ ~6.4x ES). Untuned outside ES. Optional keys: contract_id (T4 contract, default the
# name), roll_days (roll to the next quarter this many days before the 3rd Friday), price_divisor (T4 price units
# per point), seed_offset (added to --seed so each market draws its own random numbers; without it agents on
# correlated markets make the same random choices on the same bars).
# NQ: median 5-minute range ~6.4x ES's (Yahoo, Oct-Dec 2026). Backtest of Oct 4-Dec 11 night bars, seeds 0-49
# (results/markets_backtest.json): x6.4 averaged -$266/contract (49/50 seeds <= -100) against -$166 (47/50) at the
# earlier x4, which came from the price ratio.
# 6E (CME Euro FX, $125,000 per 1.0): its median 5-minute bar range is ~0.00025 against ES's ~4.75 points
# (Yahoo 5-minute bars, Oct-Dec 2026), so ES points x 0.00005 (one 6E tick per ES point): stops 0.0020-0.0040.
# It expires the Monday before the 3rd Wednesday, so it rolls a week before the 3rd Friday.
# CL (NYMEX WTI crude, $1,000 per $1.00): median 5-minute range ~0.16 vs ES 4.75, so ES points x 0.033 (stops
# $1.32-2.64). Monthly; trading ends around the 20th of the month before, so it rolls to the month after next on
# the 14th. T4 ids checked on the SWillson sim login (11 Dec 2026): XCME_Fo 6E (H27), XCME_NY CL (F27); T4 sends
# ES/NQ/CL prices x100 and 6E x10000 (price_divisor).
# MBT/MET (CME Micro Bitcoin 0.1 BTC, Micro Ether 0.1 ETH: $0.10 per $1): trade around the clock ("hours": "24x7";
# T4 showed them open on Friday 11 Dec at 17:12 ET during the equity halt). 5-minute ranges ~20x and ~0.75x ES's
# (Yahoo, Oct-Dec 2026, weekends a bit quieter): stops $800-1,600 and $30-60. T4 sends MBT in dollars and MET x100.
# Monthly, expiring the last Friday of the month: the current month until the 20th, then the next.
MARKETS = {
    "ES": {"exchange_id": "CME_Eq", "point_value": 50.0, "tick_size": 0.25, "point_scale": 1.0,
           "price_divisor": 100.0},
    "NQ": {"exchange_id": "CME_Eq", "point_value": 20.0, "tick_size": 0.25, "point_scale": 6.4,
           "seed_offset": 1, "price_divisor": 100.0},
    "6E": {"exchange_id": "CME_Fo", "contract_id": "6E", "point_value": 125000.0, "tick_size": 0.00005,
           "point_scale": 0.00005, "roll_days": 7, "seed_offset": 2, "price_divisor": 10000.0},
    "CL": {"exchange_id": "CME_NY", "point_value": 1000.0, "tick_size": 0.01, "point_scale": 0.033,
           "monthly_roll_day": 14, "seed_offset": 3, "price_divisor": 100.0},
    "MBT": {"exchange_id": "CME_Eq", "point_value": 0.1, "tick_size": 5.0, "point_scale": 20.0,
            "monthly_roll_day": 20, "monthly_offset": 0, "seed_offset": 4, "price_divisor": 1.0, "hours": "24x7"},
    "MET": {"exchange_id": "CME_Eq", "point_value": 0.1, "tick_size": 0.5, "point_scale": 0.75,
            "monthly_roll_day": 20, "monthly_offset": 0, "seed_offset": 5, "price_divisor": 100.0, "hours": "24x7"},
}
POINT_SETTINGS = ("stop_min", "stop_max", "target_min", "target_max", "drag_min", "drag_max",
                  "cut_winner_min", "cut_winner_max", "remove_mae_min", "flip_speed_pts")


def market_suffix(m: str) -> str:
    """File-name suffix of a market: ES keeps the old names, others add _<market>."""
    return "" if m == "ES" else f"_{m}"


def per_market_path(path: Optional[str], m: str, multi: bool) -> Optional[Path]:
    if path is None:
        return None
    if "{m}" in path:
        return Path(path.replace("{m}", market_suffix(m)))
    if multi:
        raise SystemExit(f"With several --markets every output path needs a {{m}} placeholder: {path}")
    return Path(path)


def base_agent_kwargs(args) -> dict:
    return dict(
        stop_min=args.stop_min, stop_max=args.stop_max, target_min=args.target_min, target_max=args.target_max,
        size2_prob=args.size2_prob, entry_lookback=args.entry_lookback, drag_prob=args.drag_prob,
        remove_prob=args.remove_prob, revenge_prob=args.revenge_prob, contracts_fixed=args.contracts_fixed,
        drag_min=args.drag_min, drag_max=args.drag_max, cut_winner_prob=args.cut_winner_prob,
        cut_winner_min=args.cut_winner_min, cut_winner_max=args.cut_winner_max, panic_prob=args.panic_prob,
        multi_drag=args.multi_drag, max_trades_per_day=args.max_trades_per_day,
        slippage_ticks_per_side=args.slippage_ticks_per_side, remove_mae_min=args.remove_mae_min,
        panic_pain_min=args.panic_pain_min, remove_before_drag=args.remove_before_drag, tilt_decay=args.tilt_decay,
        tilt_loss_ref=args.tilt_loss_ref, tilt_size_extra=args.tilt_size_extra,
        tilt_max_contracts=args.tilt_max_contracts, tilt_stop_widen=args.tilt_stop_widen,
        tilt_revenge_boost=args.tilt_revenge_boost, tilt_panic_cut=args.tilt_panic_cut,
        tilt_day_loss=args.tilt_day_loss, tilt_hold_prob=args.tilt_hold_prob, tilt_quit_prob=args.tilt_quit_prob,
        flip_speed_pts=args.flip_speed_pts, flip_speed_bars=args.flip_speed_bars, flip_prob=args.flip_prob,
        flip_back_prob=args.flip_back_prob, max_flips_per_day=args.max_flips_per_day,
        target_limit=bool(getattr(args, "target_orders", False)),
    )


def market_agent_kwargs(base: dict, contract_id: str, point_value: float, tick_size: float, scale: float) -> dict:
    kw = dict(base)
    if scale != 1.0:
        for name in POINT_SETTINGS:
            if kw.get(name) is not None:
                kw[name] = kw[name] * scale
    if contract_id != "ES" or point_value != 50.0 or tick_size != 0.25:
        kw["point_value"] = point_value      # only set off-ES, so ES meta/state keys stay as before
        kw["tick_size"] = tick_size
    return kw


async def main():
    args = parse_args()
    if not args.api_key:
        raise SystemExit("Missing T4 API key. Pass --api-key or set T4_API_KEY. Do not commit keys.")
    dry_run = not args.live_orders

    # Markets: --markets ES,NQ (one login, one agent each), or the single --contract-id market as before.
    if args.markets:
        names = [m.strip().upper() for m in args.markets.split(",") if m.strip()]
        unknown = [m for m in names if m not in MARKETS]
        if unknown or not names or len(set(names)) != len(names):
            raise SystemExit(f"--markets: unknown or repeated market(s) {unknown or names}; known: {sorted(MARKETS)}")
        mkts = [dict(name=m, contract_id=MARKETS[m].get("contract_id", m), market_id=None,
                     **{k: v for k, v in MARKETS[m].items() if k != "contract_id"}) for m in names]
    else:
        mkts = [dict(name=args.contract_id, contract_id=args.contract_id, market_id=args.market_id,
                     exchange_id=args.exchange_id, point_value=args.point_value, tick_size=args.tick_size,
                     point_scale=args.point_scale)]
    multi = len(mkts) > 1
    config = T4ClientConfig(api_key=args.api_key, env=args.env, dry_run=dry_run,
                            markets=[MarketSpec(m["contract_id"], m["exchange_id"], m["market_id"],
                                                roll_days=m.get("roll_days", 0),
                                                price_divisor=m.get("price_divisor"),
                                                monthly_roll_day=m.get("monthly_roll_day"),
                                                monthly_offset=m.get("monthly_offset", 1)) for m in mkts])
    client = T4Client(config)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    if args.t4_journal_out:
        journal = Path(args.t4_journal_out)
        journal.parent.mkdir(parents=True, exist_ok=True)

        def _journal(rec: dict):
            with journal.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"run_id": run_id, **rec}, default=str) + "\n")
        client.on_event = _journal
    base = base_agent_kwargs(args)

    ctxs = []
    for m, feed in zip(mkts, client.feeds):
        name = m["name"]
        view = MarketView(client, feed, per_market_path(args.log_out, name, multi))
        kw = market_agent_kwargs(base, m["contract_id"], m["point_value"], m["tick_size"], m["point_scale"])
        seed = args.seed + m.get("seed_offset", 0)     # own random draws per market; ES keeps --seed
        agent = BeginnerTrader(starting_capital=args.starting_capital, seed=seed, **kw)
        state_path = per_market_path(args.state_file, name, multi)
        state_key = {"seed": seed, "starting_capital": args.starting_capital, "agent_kwargs": kw}
        history: list = []
        resumed_from = None
        if state_path is not None:
            loaded = load_state(state_path, state_key, args.resume_max_gap_min, view.log)
            if loaded is not None:
                agent, history, resumed_from, held_id = loaded
                if held_id and not feed.spec.market_id:
                    # keep the contract the saved agent traded, so a roll date passing mid-run cannot switch a
                    # reconnect to the next contract while the old one still holds the position
                    feed.spec.market_id = held_id
                    view.log(f"Resuming on the saved contract {held_id}")
            state_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path = per_market_path(args.meta_out, name, multi)
        if meta_path:
            meta_path.parent.mkdir(parents=True, exist_ok=True)
            with meta_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"run_id": run_id, "started": datetime.now(timezone.utc).isoformat(),
                                    "market": name, "seed": seed, "starting_capital": args.starting_capital,
                                    "live_orders": not dry_run, "agent_kwargs": kw,
                                    "resumed_from": resumed_from}) + "\n")
        bars_path = per_market_path(args.bars_out, name, multi)
        if bars_path:
            bars_path.parent.mkdir(parents=True, exist_ok=True)
        out_path = per_market_path(args.actions_out, name, multi)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        bridge = LiveTraderBridge(view, agent, dry_run=dry_run, flatten_orphans=args.flatten_orphans,
                                  run_id=run_id, bars_out=bars_path, actions_out=out_path,
                                  state_file=state_path, state_key=state_key, history=history,
                                  target_orders=args.target_orders)
        view.log(f"Agent ready: market={name} point_value={m['point_value']} point_scale={m['point_scale']} "
                 f"stop={kw['stop_min']:g}-{kw['stop_max']:g} target={kw['target_min']:g}-{kw['target_max']:g} "
                 f"orders={'SENT to sim' if not dry_run else 'dry-run'}")
        ctxs.append(dict(name=name, seed=seed, view=view, bridge=bridge, resumed_from=resumed_from,
                         stats_out=per_market_path(args.stats_out, name, multi),
                         orders_out=per_market_path(args.orders_out, name, multi)))

    shutting_down = asyncio.Event()

    async def stop_at(when: datetime):
        delay = (when - datetime.now(timezone.utc)).total_seconds()
        if delay > 0:
            await asyncio.sleep(delay)
        await shutdown(f"Reached stop time {when.isoformat()}; disconnecting.")

    async def watch_stop_file(path: Path):
        while not client._stop.is_set():
            if path.exists():
                await shutdown(f"Stop file {path} found; flattening and disconnecting.")
                return
            await asyncio.sleep(2)

    async def shutdown(msg: str):
        """Clean stop: flatten every market, wait for the fills, then disconnect. Runs once."""
        if shutting_down.is_set():
            return
        shutting_down.set()
        client.log(msg, "warn")
        for c in ctxs:
            await c["bridge"].end_of_run()
        if not dry_run and any(c["view"].net for c in ctxs):
            for _ in range(30):            # wait up to 30s for the fills to show
                if all(c["view"].net == 0 for c in ctxs):
                    break
                await asyncio.sleep(1)
            for c in ctxs:
                c["view"].log(f"T4 net after end-of-run flatten: {c['view'].net}",
                              "warn" if c["view"].net == 0 else "err")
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

    always_open = all(m.get("hours") == "24x7" for m in mkts)
    stop_when = effective_stop(datetime.fromisoformat(args.stop_at), always_open) if args.stop_at else None
    if stop_when is not None and stop_when != datetime.fromisoformat(args.stop_at):
        client.log(f"--stop-at {args.stop_at} is while the CME market is closed (or within 10 min of a close); "
                   f"stopping and flattening at {stop_when.isoformat()} instead.", "warn")
    if stop_when is not None and stop_when <= datetime.now(timezone.utc):
        client.log(f"Stop time {stop_when.isoformat()} already passed; not connecting.", "warn")
        return 0
    stopper = asyncio.create_task(stop_at(stop_when)) if stop_when else None
    stop_file = Path(args.stop_file) if args.stop_file else None
    if stop_file is not None and stop_file.exists():
        client.log(f"Stop file {stop_file} already exists; not connecting.", "warn")
        return 0
    file_stopper = asyncio.create_task(watch_stop_file(stop_file)) if stop_file else None

    async def status_log():
        # every 15 min: proves each feed is alive even when its agent is quiet
        while not client._stop.is_set():
            await asyncio.sleep(900)
            for c in ctxs:
                br, ag = c["bridge"], c["bridge"].agent
                last = pd.Timestamp(br.last_bar_t, unit="ms", tz="UTC").isoformat() if br.last_bar_t else None
                c["view"].log(f"STATUS bars={br.bars_seen} last_bar={last} agent_pos={ag.state.position} "
                              f"trades={len(ag.state.trades)} actions={len(br.actions)} t4_net={c['view'].net} "
                              f"routing={br.routing} orders={br.orders_sent}")
    status = asyncio.create_task(status_log())

    async def live_snapshot(path: Path):
        # Dashboard only. A failed write (the dashboard reading the file on Windows) is skipped; the next one replaces it.
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        while not client._stop.is_set():
            try:
                snap = client.snapshot()
                snap["run_id"] = run_id
                tmp.write_text(json.dumps(snap, default=str), encoding="utf-8")
                for _ in range(5):          # the dashboard holds the file open for a moment while it reads it
                    try:
                        os.replace(tmp, path)
                        break
                    except PermissionError:
                        await asyncio.sleep(0.02)
            except Exception:
                pass
            await asyncio.sleep(1)
    snapper = asyncio.create_task(live_snapshot(Path(args.t4_live_out))) if args.t4_live_out else None
    try:
        await client.connect()
    finally:
        client._stop.set()
        if stopper:
            stopper.cancel()
        if file_stopper:
            file_stopper.cancel()
        status.cancel()
        if snapper:
            snapper.cancel()
            try:
                snap = client.snapshot()
                snap["run_id"] = run_id
                Path(args.t4_live_out).write_text(json.dumps(snap, default=str), encoding="utf-8")
            except Exception:
                pass
        for c in ctxs:
            br, view = c["bridge"], c["view"]
            stats = br.agent.get_stats()
            view.log(f"Final agent stats snapshot: {json.dumps(stats, default=str)}")
            if c["orders_out"] is not None and view.raw_orders:
                c["orders_out"].parent.mkdir(parents=True, exist_ok=True)
                with c["orders_out"].open("a", encoding="utf-8") as f:
                    for uid, o in view.raw_orders.items():
                        f.write(json.dumps({"run_id": run_id, "uniqueId": uid, "order": o}, default=str) + "\n")
            if c["stats_out"] is not None:
                c["stats_out"].parent.mkdir(parents=True, exist_ok=True)
                with c["stats_out"].open("a", encoding="utf-8") as f:
                    f.write(json.dumps({"ended": datetime.now(timezone.utc).isoformat(), "market": c["name"],
                                        "seed": c["seed"], "run_id": run_id, "resumed_from": c["resumed_from"],
                                        "stats": stats, "live_orders": not dry_run, "orders_sent": br.orders_sent,
                                        "halt_reason": br.halt_reason, "t4_net_at_end": view.net},
                                       default=str) + "\n")
        await client.stop()
    if client.status == "error":
        return 2   # login refused / session taken over: retrying will not help
    if stop_when is not None and datetime.now(timezone.utc) < stop_when:
        return 1   # connection ended early: let the supervisor reconnect
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()) or 0)
