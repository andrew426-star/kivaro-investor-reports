"""Backtest the v13 agent on every live market with the settings the live runner uses (MARKETS in run_live_t4.py).

Data: Yahoo 5-minute bars for the last ~59 days (ES=F, NQ=F, 6E=F, CL=F, BTC=F, ETH=F; the micro contracts trade at
the full-size price). Night session only (outside 09:30-16:00 ET), like the v13 tuning and the live night runs.
Seeds 0-49. Metric as in the v13 tuning: mean over seeds of the average gross $/contract per trade, and how many
seeds reach -66/-80/-100.

$/contract depends on contract size (a micro bitcoin bar moves ~$10, an ES bar ~$240), so each market is also shown
in ES dollars: its $/contract x (ES median $ range per bar / its median $ range per bar).

Usage: python scripts/_markets_backtest.py   -> results/markets_backtest.json
"""
import json
import pickle
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from run_live_t4 import MARKETS, market_agent_kwargs  # noqa: E402

CACHE = ROOT / "results" / "_markets_frames.pkl"
OUT = ROOT / "results" / "markets_backtest.json"
YAHOO = {"ES": "ES=F", "NQ": "NQ=F", "6E": "6E=F", "CL": "CL=F", "MBT": "BTC=F", "MET": "ETH=F"}
SEEDS = list(range(50))
V13 = json.loads((ROOT / "results" / "v13_winner_no_cut.json").read_text())["params"]

_F = None


def build():
    if CACHE.exists():
        return
    import yfinance as yf
    frames, info = {}, {}
    for m, t in YAHOO.items():
        d = yf.download(t, period="59d", interval="5m", progress=False, auto_adjust=False)
        d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
        d = d.dropna(subset=["Open", "High", "Low", "Close"])
        d = d[d["High"] > 0]
        df = d.reset_index().rename(columns={d.index.name or "Datetime": "timestamp", "Open": "open", "High": "high",
                                             "Low": "low", "Close": "close", "Volume": "volume"})
        df["timestamp"] = df["timestamp"].dt.tz_convert("UTC")
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].sort_values("timestamp")
        et = df["timestamp"].dt.tz_convert("America/New_York")
        mins = et.dt.hour * 60 + et.dt.minute
        night = df[~((mins >= 9 * 60 + 30) & (mins < 16 * 60))].reset_index(drop=True)
        frames[m] = night
        rng = float((night["high"] - night["low"]).median())
        info[m] = dict(ticker=t, bars=len(night), first=str(night["timestamp"].iloc[0]),
                       last=str(night["timestamp"].iloc[-1]), median_range=rng,
                       median_dollar_range=rng * MARKETS[m]["point_value"])
    CACHE.write_bytes(pickle.dumps({"frames": frames, "info": info}))


def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())["frames"]


def _one(job):
    from trading_agent.backtest import run_backtest
    m, kw, seed = job
    r = run_backtest(_F[m], starting_capital=50000, seed=seed, agent_kwargs=kw)
    tr = r["agent"].state.trades
    pc = [x.pnl_gross / x.contracts for x in tr]
    by = {}
    for x, p in zip(tr, pc):
        c = by.setdefault(x.exit_reason, [0, 0.0]); c[0] += 1; c[1] += p
    return dict(ac=float(np.mean(pc)) if pc else 0.0, trades=len(tr), total=float(sum(x.pnl_gross for x in tr)), by=by)


def kwargs_for(m, scale=None):
    s = MARKETS[m]
    return market_agent_kwargs(dict(V13), s.get("contract_id", m), s["point_value"], s["tick_size"],
                               s["point_scale"] if scale is None else scale)


def main():
    t0 = time.time()
    build()
    info = pickle.loads(CACHE.read_bytes())["info"]
    es_dollar = info["ES"]["median_dollar_range"]
    cands = [(m, m, kwargs_for(m)) for m in YAHOO]
    cands.append(("NQ x4", "NQ", kwargs_for("NQ", 4.0)))       # NQ's earlier scaling (price ratio), for comparison
    jobs = [(m, kw, s) for _, m, kw in cands for s in SEEDS]
    with ProcessPoolExecutor(max_workers=15, initializer=_init) as pool:
        res = list(pool.map(_one, jobs, chunksize=2))
    rows = []
    for i, (name, m, kw) in enumerate(cands):
        ms = res[i * len(SEEDS):(i + 1) * len(SEEDS)]
        ac = [x["ac"] for x in ms]
        ntr = float(np.mean([x["trades"] for x in ms]))
        by = {}
        for x in ms:
            for k, (n, s) in x["by"].items():
                c = by.setdefault(k, [0, 0.0]); c[0] += n / len(ms); c[1] += s / len(ms)
        k_es = es_dollar / info[m]["median_dollar_range"]
        rows.append(dict(
            name=name, market=m, point_scale=kw.get("stop_min", 0) / V13["stop_min"],
            stop=[kw["stop_min"], kw["stop_max"]], target=[kw["target_min"], kw["target_max"]],
            mean=float(np.mean(ac)), median=float(np.median(ac)), worst=float(np.max(ac)), best=float(np.min(ac)),
            pass66=sum(a <= -66 for a in ac), pass80=sum(a <= -80 for a in ac), pass100=sum(a <= -100 for a in ac),
            trades=ntr, total=float(np.mean([x["total"] for x in ms])),
            es_dollar_factor=k_es, mean_es_dollars=float(np.mean(ac)) * k_es,
            exits={k: dict(n=round(n, 1), avg=round(s / n, 1) if n else 0, contrib=round(s / ntr, 1) if ntr else 0)
                   for k, (n, s) in sorted(by.items())}))
    OUT.write_text(json.dumps({"seeds": "0-49", "session": "night (outside 09:30-16:00 ET)", "data": info,
                               "v13_params": V13, "rows": rows}, indent=2, default=str))
    print(f"{'market':9s} {'bars':>5s} {'trades':>6s} {'mean $/c':>9s} {'median':>8s} {'worst':>8s} "
          f"{'p66':>4s} {'p80':>4s} {'p100':>4s} {'ES-$ mean':>9s}")
    for r in rows:
        print(f"{r['name']:9s} {info[r['market']]['bars']:5d} {r['trades']:6.0f} {r['mean']:9.2f} {r['median']:8.2f} "
              f"{r['worst']:8.2f} {r['pass66']:4d} {r['pass80']:4d} {r['pass100']:4d} {r['mean_es_dollars']:9.2f}")
        print("          exits: " + " ".join(f"{k}:{v['n']:.0f}@{v['avg']:.0f}" for k, v in r["exits"].items()))
    for m, d in info.items():
        print(f"  data {m}: {d['ticker']} {d['first'][:16]}..{d['last'][:16]} night bars={d['bars']} "
              f"median range={d['median_range']:.5g} (${d['median_dollar_range']:.2f}/contract)")
    CACHE.unlink()
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
