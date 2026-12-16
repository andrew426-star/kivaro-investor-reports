"""Net $/contract of the current v14 night setting on ES, NQ and CL, scaled per market as the live runner does.

Data: Yahoo 5-minute bars, last ~59 days (ES=F, NQ=F, CL=F, front month, no history further back is free).
Session as the live night run: bars from 18:00 ET to those starting before 09:25 ET, flattened after the 09:25 bar,
look-back reset each session. Costs: 1 tick slippage per side (each market's own tick) + $5 round trip per contract.
Seeds 0-19. ES is shown too, to compare this short window with the long ES backtest.

Usage: python scripts/_v18_markets_pc.py   -> results/_v18_markets_pc.json
"""
import json, pickle, sys, time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / "scripts"))
from run_live_t4 import MARKETS, market_agent_kwargs  # noqa: E402

CACHE = ROOT / "results" / "_v18_markets_frames.pkl"
OUT = ROOT / "results" / "_v18_markets_pc.json"
YAHOO = {"ES": "ES=F", "NQ": "NQ=F", "CL": "CL=F"}
V13 = json.loads((ROOT / "results" / "v13_winner_no_cut.json").read_text())["params"]
P = json.loads((ROOT / "results" / "_v17_pc_confirm_spec.json").read_text())["night"]["R0_T12"]
SEEDS = list(range(20))
_F = None


def build():
    if CACHE.exists():
        return
    import yfinance as yf
    frames = {}
    for m, t in YAHOO.items():
        d = yf.download(t, period="59d", interval="5m", progress=False, auto_adjust=False)
        d.columns = [c[0] if isinstance(c, tuple) else c for c in d.columns]
        d = d.dropna(subset=["Open", "High", "Low", "Close"]); d = d[d["High"] > 0]
        df = d.reset_index().rename(columns={d.index.name or "Datetime": "timestamp", "Open": "open", "High": "high",
                                             "Low": "low", "Close": "close", "Volume": "volume"})
        df["timestamp"] = df["timestamp"].dt.tz_convert("UTC")
        df = df[["timestamp", "open", "high", "low", "close", "volume"]].sort_values("timestamp")
        et = df["timestamp"].dt.tz_convert("America/New_York"); mins = et.dt.hour * 60 + et.dt.minute
        frames[m] = df[(mins >= 18 * 60) | (mins < 9 * 60 + 25)].reset_index(drop=True)
    CACHE.write_bytes(pickle.dumps(frames))


def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())


def _one(job):
    from trading_agent.backtest import run_backtest
    m, kw, seed = job
    r = run_backtest(_F[m], starting_capital=50000, seed=seed, agent_kwargs=kw, flatten_at_et="09:25",
                     session_lookback=True)
    log = r["trade_log"]
    pc = [x.pnl_net / x.contracts for x in log]
    by = {}
    for x, p in zip(log, pc):
        c = by.setdefault(x.exit_reason, [0, 0.0]); c[0] += 1; c[1] += p
    return dict(ac=float(np.mean(pc)) if pc else 0.0, trades=len(log), by=by)


def main():
    t0 = time.time(); build()
    frames = pickle.loads(CACHE.read_bytes())
    cands = []
    for m in YAHOO:
        s = MARKETS[m]
        kw = market_agent_kwargs({**V13, **P}, s.get("contract_id", m), s["point_value"], s["tick_size"], s["point_scale"])
        cands.append((m, kw))
    jobs = [(m, kw, sd) for m, kw in cands for sd in SEEDS]
    with ProcessPoolExecutor(max_workers=10, initializer=_init) as pool:
        res = list(pool.map(_one, jobs, chunksize=1))
    rows = []
    for i, (m, kw) in enumerate(cands):
        ms = res[i * len(SEEDS):(i + 1) * len(SEEDS)]
        ac = [x["ac"] for x in ms]; ntr = float(np.mean([x["trades"] for x in ms]))
        by = {}
        for x in ms:
            for k, (n, s) in x["by"].items():
                c = by.setdefault(k, [0, 0.0]); c[0] += n / len(ms); c[1] += s / len(ms)
        f = frames[m]
        rows.append(dict(market=m, mean=float(np.mean(ac)), median=float(np.median(ac)), worst=float(np.max(ac)),
                         best=float(np.min(ac)), pass100=sum(a <= -100 for a in ac), trades=ntr,
                         first=str(f["timestamp"].iloc[0])[:16], last=str(f["timestamp"].iloc[-1])[:16], bars=len(f),
                         stop=[kw["stop_min"], kw["stop_max"]], target=[kw["target_min"], kw["target_max"]],
                         exits={k: dict(n=round(n, 1), avg=round(s / n, 1) if n else 0) for k, (n, s) in sorted(by.items())}))
    OUT.write_text(json.dumps({"seeds": "0-19", "params": {**V13, **P}, "rows": rows}, indent=1, default=str))
    for r in rows:
        print(f"{r['market']:3s} {r['first']}..{r['last']} bars={r['bars']} trades={r['trades']:.0f} "
              f"net $/contract mean {r['mean']:.1f} median {r['median']:.1f} worst seed {r['worst']:.1f} "
              f"seeds<=-100: {r['pass100']}/20")
        print("     exits: " + " ".join(f"{k}:{v['n']:.0f}@{v['avg']:.0f}" for k, v in r["exits"].items()))
    print(f"done in {time.time() - t0:.0f}s")


if __name__ == "__main__":
    main()
