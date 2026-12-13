"""Daily replay check: did the live agent make exactly the decisions the backtest logic makes on the same bars?

For each live process (run_id) it rebuilds the agent from the recorded seed and params, feeds it the bars that
process received (lookback = the bars before each one, as in run_backtest and the live adapter), and compares
the resulting actions with the live action log, bar by bar. Any difference means live and backtest have diverged.

Usage:
  python scripts/t4_replay_check.py --tag 2026-12-11_orders
  python scripts/t4_replay_check.py --bars B.jsonl --actions A.jsonl --meta M.jsonl [--out report.json]
--tag reads results/live_{bars,actions,meta}_<version>_t4_<tag>.jsonl and writes results/replay_check_<version>_<tag>.json
(--version defaults to v13).
Exit code 0 = all decisions match, 1 = mismatch, 2 = missing/invalid input.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import numpy as np
import pandas as pd

from trading_agent.trader import BeginnerTrader


def read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _bar_df(bars: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{"open": x["o"], "high": x["h"], "low": x["l"], "close": x["c"], "volume": x["v"]} for x in bars])


def _apply_forced(agent: BeginnerTrader, rec: dict, out: list):
    """Re-apply a forced close the live runner booked (FORCED_SYNC before a bar, FORCED_EOD after the last)."""
    if agent.state.position == 0:
        return                      # replay is flat where live was not: the comparison will show it
    ts = pd.Timestamp(rec["time"])
    agent.exit_trade({"exit": True, "exit_price": rec["bar_close"], "exit_reason": rec["action"]["reason"]}, ts)
    out.append({"time": ts.isoformat(), "action": rec["action"], "pos": agent.state.position})


def replay_segment(meta: dict, bars: list[dict], forced: list[dict] | None = None,
                   agent: BeginnerTrader | None = None, context: list[dict] | None = None
                   ) -> tuple[list[dict], BeginnerTrader]:
    """Replay one process run. `agent`/`context` continue a resumed agent: its earlier bars give the lookback.
    `forced` are the live FORCED_* records of this run, applied at the same points."""
    if agent is None:
        agent = BeginnerTrader(starting_capital=meta.get("starting_capital", 50000), seed=meta["seed"],
                               **meta["agent_kwargs"])
    context = list(context or [])
    forced = forced or []
    pre = {}
    for r in forced:
        if r.get("forced") == "pre":
            pre.setdefault(pd.Timestamp(r["time"]).isoformat(), []).append(r)
    post = [r for r in forced if r.get("forced") == "post"]
    out = []
    allbars = context + bars
    for j, b in enumerate(bars):
        i = len(context) + j
        ts = pd.Timestamp(b["t"], unit="ms", tz="UTC")
        for r in pre.pop(ts.isoformat(), []):
            _apply_forced(agent, r, out)
        prior = [x for x in allbars[max(0, i - 51):i] if x["t"] < b["t"]][-50:]
        if len(prior) < 3:
            continue
        bar = pd.Series({"open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"], "volume": b["v"]})
        action = agent.on_bar(bar, _bar_df(prior), ts)
        if action:
            out.append({"time": ts.isoformat(), "action": action, "pos": agent.state.position})
    for r in post:
        _apply_forced(agent, r, out)
    return out, agent


def agent_summary(agent: BeginnerTrader) -> dict:
    trades = agent.state.trades
    per_c = [t.pnl_gross / t.contracts for t in trades]
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t.exit_reason] = reasons.get(t.exit_reason, 0) + 1
    return {"closed_trades": len(trades), "gross_pnl": round(sum(t.pnl_gross for t in trades), 2),
            "avg_per_contract": round(sum(per_c) / len(per_c), 2) if per_c else None,
            "exit_reasons": reasons, "open_position_at_end": agent.state.position}


def check(bars_path: Path, actions_path: Path, meta_path: Path) -> dict:
    bars, actions, metas = read_jsonl(bars_path), read_jsonl(actions_path), read_jsonl(meta_path)
    if not bars or not metas:
        return {"ok": False, "error": f"missing input (bars={len(bars)}, meta={len(metas)})"}
    meta_by = {m["run_id"]: m for m in metas}
    segments = []
    all_ok = True
    chains: dict[str, dict] = {}     # run_id -> agent, its bars and RNG state at the end of that run
    for run_id in dict.fromkeys(b["run_id"] for b in bars):       # in order of first appearance
        seg_bars = sorted((b for b in bars if b["run_id"] == run_id), key=lambda b: b["t"])
        if run_id not in meta_by:
            segments.append({"run_id": run_id, "ok": False, "error": "no meta for this run"})
            all_ok = False
            continue
        meta = meta_by[run_id]
        forced = [a for a in actions if a.get("run_id") == run_id and a.get("forced")]
        parent = meta.get("resumed_from")
        if parent and parent not in chains:
            segments.append({"run_id": run_id, "ok": False, "resumed_from": parent,
                             "error": "resumed from a run whose bars are not in this file"})
            all_ok = False
            continue
        if parent:
            ch = chains[parent]
            np.random.set_state(ch["rng"])
            replayed, agent = replay_segment(meta, seg_bars, forced, agent=ch["agent"], context=ch["bars"])
        else:
            replayed, agent = replay_segment(meta, seg_bars, forced)
        chains[run_id] = {"agent": agent, "rng": np.random.get_state(),
                          "bars": ((chains[parent]["bars"] if parent else []) + seg_bars)[-60:]}
        live = [{"time": a["time"], "action": a["action"], "pos": a.get("net_pos_state")}
                for a in actions if a.get("run_id") == run_id and "bar_close" in a]
        first_diff = None
        for k in range(max(len(live), len(replayed))):
            lv = live[k] if k < len(live) else None
            rp = replayed[k] if k < len(replayed) else None
            if lv != rp:
                first_diff = {"index": k, "live": lv, "replay": rp}
                break
        # the process can stop between receiving the last bar and logging its action: allow only that one
        tail_only = (first_diff is not None and first_diff["live"] is None
                     and first_diff["index"] == len(replayed) - 1
                     and replayed[-1]["time"] == pd.Timestamp(seg_bars[-1]["t"], unit="ms", tz="UTC").isoformat())
        ok = first_diff is None or tail_only
        all_ok &= ok
        segments.append({"run_id": run_id, "ok": ok, "resumed_from": parent, "bars": len(seg_bars),
                         "first_bar": pd.Timestamp(seg_bars[0]["t"], unit="ms", tz="UTC").isoformat(),
                         "last_bar": pd.Timestamp(seg_bars[-1]["t"], unit="ms", tz="UTC").isoformat(),
                         "live_actions": len(live), "replay_actions": len(replayed),
                         "matched": sum(1 for a, b in zip(live, replayed) if a == b),
                         "first_difference": None if tail_only else first_diff,
                         "note": "last bar's action not logged before shutdown" if tail_only else None,
                         "agent": agent_summary(agent)})
    halts = [a for a in actions if a.get("action", {}).get("action") == "ROUTING_HALTED"]
    orphans = [a for a in actions if a.get("action", {}).get("action") == "ORPHAN_POSITION"]
    return {"ok": all_ok, "segments": segments, "routing_halts": halts, "orphan_positions": orphans,
            "inputs": {"bars": str(bars_path), "actions": str(actions_path), "meta": str(meta_path)}}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--tag")
    p.add_argument("--bars"); p.add_argument("--actions"); p.add_argument("--meta"); p.add_argument("--out")
    p.add_argument("--version", default="v13", help="agent version in the --tag file names (v13, v14)")
    a = p.parse_args()
    if a.tag:
        r = ROOT / "results"
        bars, actions, meta = (r / f"live_{k}_{a.version}_t4_{a.tag}.jsonl" for k in ("bars", "actions", "meta"))
        out = Path(a.out) if a.out else r / f"replay_check_{a.version}_{a.tag}.json"
    elif a.bars and a.actions and a.meta:
        bars, actions, meta = Path(a.bars), Path(a.actions), Path(a.meta)
        out = Path(a.out) if a.out else None
    else:
        p.error("give --tag, or --bars, --actions and --meta")
    report = check(bars, actions, meta)
    if out:
        out.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
    if "error" in report:
        print(f"REPLAY CHECK: cannot run: {report['error']}")
        return 2
    print(f"REPLAY CHECK: {'PASS' if report['ok'] else 'FAIL'} ({len(report['segments'])} process run(s))")
    for s in report["segments"]:
        if "error" in s:
            print(f"  {s['run_id']}: ERROR {s['error']}")
            continue
        ag = s["agent"]
        res = f" (resumed from {s['resumed_from']})" if s.get("resumed_from") else ""
        print(f"  {s['run_id']}{res}: {'ok ' if s['ok'] else 'DIFF'} bars={s['bars']} ({s['first_bar']} .. {s['last_bar']}) "
              f"actions live/replay={s['live_actions']}/{s['replay_actions']} matched={s['matched']} | "
              f"trades={ag['closed_trades']} gross=${ag['gross_pnl']} avg/contract={ag['avg_per_contract']}")
        if s.get("first_difference"):
            print(f"    first difference: {json.dumps(s['first_difference'], default=str)}")
        if s.get("note"):
            print(f"    note: {s['note']}")
    for o in report.get("orphan_positions", []):
        print(f"  T4 held {o.get('t4_net')} the agent did not at {o['time']} (about {o.get('approx_price')}); "
              f"{'flattened' if o.get('flattened') else 'left open'}: not in the agent's stats")
    for h in report["routing_halts"]:
        print(f"  routing halted at {h['time']}: {h.get('reason')}")
    if out:
        print(f"  report: {out}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
