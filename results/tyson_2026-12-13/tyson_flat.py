"""v13 with the live runner's end-of-session flatten: any open trade is closed at the 09:25 ET bar close
(the last night bar), as FORCED_EOD. Same windows/seeds as tyson_eq.py. Also counts how many 1-second
target touches the 5-minute bars (built from 1-second closes) miss outside the day session."""
import sys, json, pickle, time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import tyson_eq as E

_F = None
def _init():
    global _F
    _F = pickle.loads(E.CACHE.read_bytes())

def _one(job):
    from trading_agent.trader import BeginnerTrader
    w, seed = job
    df = _F[w]
    agent = BeginnerTrader(starting_capital=50000, seed=seed, **E.PARAMS)
    et = df['timestamp'].dt.tz_convert('America/New_York')
    eod = ((et.dt.hour == 9) & (et.dt.minute == 25)).values
    for i in range(20, len(df)):
        bar = df.iloc[i]
        agent.on_bar(bar, df.iloc[max(0, i - 50):i], bar['timestamp'])
        if eod[i] and agent.state.position != 0:
            agent.exit_trade({'exit_price': bar['close'], 'exit_reason': 'FORCED_EOD'}, bar['timestamp'])
    tr = [dict(entry=x.entry_time.value // 10**9, exit=x.exit_time.value // 10**9, side=x.side, n=x.contracts,
               ep=x.entry_price, xp=x.exit_price, tgt=x.target_price, stop=x.stop_price, why=x.exit_reason,
               pnl=x.pnl_gross) for x in agent.state.trades]
    return w, seed, tr

if __name__ == '__main__':
    t0 = time.time()
    res = {w: {} for w in E.WINDOWS}
    with ProcessPoolExecutor(max_workers=8, initializer=_init) as pool:
        for w, seed, tr in pool.map(_one, [(w, s) for w in E.WINDOWS for s in range(50)], chunksize=1):
            res[w][seed] = tr
    out = {}
    for w in E.WINDOWS:
        per = []
        for s in range(50):
            tr = res[w][s]; p = [t['pnl'] for t in tr]
            by = {}
            for t in tr:
                c = by.setdefault(t['why'], [0, 0.0]); c[0] += 1; c[1] += t['pnl'] / t['n']
            per.append(dict(seed=s, pf=E.pf(p), total=sum(p), trades=len(p), pc=float(np.mean([t['pnl'] / t['n'] for t in tr])),
                            win=float(np.mean([x > 0 for x in p])), by=by))
        pcs = [r['pc'] for r in per]; pfs = [r['pf'] for r in per]
        by = {}
        for r in per:
            for k, (n, v) in r['by'].items():
                c = by.setdefault(k, [0, 0.0]); c[0] += n / 50; c[1] += v / 50
        ntr = np.mean([r['trades'] for r in per])
        med = sorted(per, key=lambda r: r['pf'])[24]
        out[w] = dict(pc_mean=float(np.mean(pcs)), pc_median=float(np.median(pcs)), pass100=sum(x <= -100 for x in pcs),
                      pass80=sum(x <= -80 for x in pcs), pass66=sum(x <= -66 for x in pcs), pass45=sum(x <= -45 for x in pcs),
                      pf_median=float(np.median(pfs)), pf_min=min(pfs), pf_max=max(pfs), trades=float(ntr),
                      win=float(np.mean([r['win'] for r in per])), median_seed=med['seed'],
                      exits={k: dict(n=round(n, 1), contrib=round(v / ntr, 1)) for k, (n, v) in by.items()},
                      curves={s: [[t['exit'], float(c)] for t, c in zip(res[w][s], np.cumsum([t['pnl'] for t in res[w][s]]))] for s in range(50)})
        a = E.audit(w, [(s, res[w][s]) for s in range(50)]); a.pop('examples')
        out[w]['audit'] = a
        print(w, {k: v for k, v in out[w].items() if k != 'curves'}); sys.stdout.flush()
    (HERE / 'tyson_flat.json').write_text(json.dumps(out, default=float))
    print('done', round(time.time() - t0))
