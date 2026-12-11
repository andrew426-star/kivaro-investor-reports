"""v13 tuning: push avg loss/contract reliably past -$100 on the night test window.
Starts from the v12 winner (v11 40-80 + fast-move flip). Levers: panic depth/odds, winner-cutting,
target/stop widths, stop removal.
Usage: python scripts/_v13_tune.py <stage> [n_seeds]   stage in diag|panic|cut|shape|refine|confirm
Tuning: seeds 1000+ on night test. confirm: seeds 0-49 on test AND train (same as v11/v12)."""
import sys, json, time, itertools, pickle
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'scripts'))
import numpy as np
from _v12_tune import build_cache, CACHE

OUT = ROOT / 'results' / 'v13_tune.json'
V12 = json.loads((ROOT / 'results' / 'v12_winner_flip_20_3.json').read_text())['params']

_F = None
def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())

def _one(job):
    from trading_agent.backtest import run_backtest
    split, params, seed = job
    r = run_backtest(_F[split], starting_capital=50000, seed=seed, agent_kwargs=params)
    log = r['trade_log']
    pc = [x.pnl_gross / x.contracts for x in log]
    by = {}
    for x, p in zip(log, pc):
        k = x.exit_reason; c = by.setdefault(k, [0, 0.0]); c[0] += 1; c[1] += p
    return dict(ac=float(np.mean(pc)), trades=len(log), total=float(sum(x.pnl_gross for x in log)),
                by={k: (n, s) for k, (n, s) in by.items()})

def evaluate(pool, cands, split, seeds):
    jobs = [(split, p, s) for _, p in cands for s in seeds]
    res = list(pool.map(_one, jobs, chunksize=2))
    out = []
    for i, (name, p) in enumerate(cands):
        ms = res[i*len(seeds):(i+1)*len(seeds)]
        ac = [m['ac'] for m in ms]
        by = {}
        for m in ms:
            for k, (n, s) in m['by'].items():
                c = by.setdefault(k, [0, 0.0]); c[0] += n / len(ms); c[1] += s / len(ms)
        ntr = float(np.mean([m['trades'] for m in ms]))
        out.append(dict(name=name, params=p, mean=float(np.mean(ac)), median=float(np.median(ac)),
                        worst=float(np.max(ac)), std=float(np.std(ac)),
                        pass66=sum(a <= -66 for a in ac), pass80=sum(a <= -80 for a in ac),
                        pass100=sum(a <= -100 for a in ac), trades=ntr,
                        total=float(np.mean([m['total'] for m in ms])),
                        # per exit reason: avg count/run, avg $/contract per trade, contribution to overall $/contract
                        exits={k: dict(n=round(n, 1), avg=round(s / n, 1) if n else 0, contrib=round(s / ntr, 1))
                               for k, (n, s) in sorted(by.items())}))
    return sorted(out, key=lambda r: r['mean'])

def grid(base, prefix, **axes):
    keys = list(axes)
    return [(prefix + '_' + '_'.join(f'{k[:6]}{v}' for k, v in zip(keys, vals)), dict(base, **dict(zip(keys, vals))))
            for vals in itertools.product(*axes.values())]

def stage_cands(stage, saved):
    def best(st, n=1): return [r['params'] for r in saved[st]['ranked'] if r['name'] != 'v12'][:n]
    c = [('v12', V12)]
    if stage == 'broad':
        # one factor at a time from v12; judged on 30 seeds because single runs are dominated by ~40 big losers
        one = dict(look2=dict(entry_lookback=2), look8=dict(entry_lookback=8), look12=dict(entry_lookback=12),
                   look20=dict(entry_lookback=20),
                   pan97_50=dict(panic_pain_min=0.97, panic_prob=0.5), pan90_20=dict(panic_pain_min=0.9),
                   pan60_20=dict(panic_pain_min=0.6), pan99_10=dict(panic_pain_min=0.99, panic_prob=0.1),
                   cut0=dict(cut_winner_prob=0.0), cut6=dict(cut_winner_prob=0.6),
                   tgt2_4=dict(target_min=2, target_max=4), tgt3_10=dict(target_min=3, target_max=10),
                   rev50=dict(revenge_prob=0.5), rev100=dict(revenge_prob=1.0), rem100=dict(remove_prob=1.0),
                   noflip=dict(flip_speed_pts=None, flip_prob=0.0, flip_back_prob=0.0), flip30=dict(flip_prob=0.3))
        c += [(k, dict(V12, **v)) for k, v in one.items()]
    elif stage == 'combo':
        # all combinations of the broad-stage winners
        for cut0, rem, look, pan in itertools.product([0, 1], [0, 1], [0, 1], [0, 1]):
            d = dict(V12)
            if cut0: d['cut_winner_prob'] = 0.0
            if rem: d['remove_prob'] = 1.0
            if look: d['entry_lookback'] = 20
            if pan: d.update(panic_pain_min=0.97, panic_prob=0.5)
            if cut0 or rem or look or pan:
                c.append((f'cb_cut0{cut0}_rem{rem}_look{look}_pan{pan}', d))
    elif stage == 'panic':
        # pain = $ loss / 5000 (capped at 1): pain_min 0.8 = 80pt on 1 lot. Deeper, rarer, or sooner-but-certain panics.
        c += grid(V12, 'pn', panic_pain_min=[0.4, 0.6, 0.8, 0.9, 0.97], panic_prob=[0.05, 0.2, 0.5, 1.0])
    elif stage == 'cut':
        b = best('panic')[0]; c.append(('best_panic', b))
        c += grid(b, 'cw', cut_winner_prob=[0.0, 0.2, 0.5, 0.9], cut_winner_min=[0.25, 1.0], cut_winner_max=[1.0, 2.5])
    elif stage == 'shape':
        b = best('cut')[0]; c.append(('best_cut', b))
        c += grid(b, 'sh', target_min=[3, 6], target_max=[6, 12], remove_prob=[0.8, 0.95, 1.0], revenge_prob=[0.9, 1.0])
        c = [x for x in c if x[1]['target_min'] < x[1]['target_max'] or x[0] in ('v12', 'best_cut')]
    elif stage == 'refine':
        tops = best('shape', 3)
        for i, b in enumerate(tops):
            c.append((f'top{i}', b))
            c += grid(b, f'r{i}', panic_pain_min=[round(b['panic_pain_min'] - 0.1, 2), b['panic_pain_min'],
                                                   round(min(0.99, b['panic_pain_min'] + 0.05), 2)],
                      panic_prob=[b['panic_prob'] / 2, b['panic_prob'], min(1.0, b['panic_prob'] * 2)])
    return c

def show(rows, n_seeds, top=10):
    for r in rows[:top] + [x for x in rows if x['name'] == 'v12' and x not in rows[:top]]:
        ex = ' '.join(f"{k}:{v['n']:.0f}@{v['avg']:.0f}" for k, v in r['exits'].items())
        print(f"  {r['name']:44s} mean={r['mean']:8.2f} med={r['median']:8.2f} worst={r['worst']:7.2f} "
              f"p100={r['pass100']}/{n_seeds} tr={r['trades']:5.0f} | {ex}", flush=True)

def main():
    stage = sys.argv[1]
    saved = json.loads(OUT.read_text()) if OUT.exists() else {}
    build_cache()
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=15, initializer=_init) as pool:
        if stage == 'confirm':
            names = sys.argv[2].split(',')   # names from refine/shape/cut/panic rankings
            pool_rows = {r['name']: r['params'] for st in ('broad', 'combo', 'panic', 'cut', 'shape', 'refine') for r in saved.get(st, {}).get('ranked', [])}
            cands = [('v12', V12)] + [(n, pool_rows[n]) for n in names]
            seeds = list(range(50))
            te = evaluate(pool, cands, 'test', seeds); tr = evaluate(pool, cands, 'train', seeds)
            saved['confirm'] = {'test50': te, 'train50': tr}
            for lab, rows in (('TEST50', te), ('TRAIN50', tr)):
                print(lab); show(rows, 50, top=len(rows))
        else:
            start = 2000 if stage == 'combo' else 1000   # fresh seeds so combo is not picked on broad's seeds
            seeds = list(range(start, start + (int(sys.argv[2]) if len(sys.argv) > 2 else 12)))
            cands = [('v12', V12)] if stage == 'diag' else stage_cands(stage, saved)
            ranked = evaluate(pool, cands, 'test', seeds)
            saved[stage] = {'seeds': seeds, 'ranked': ranked}
            show(ranked, len(seeds))
    OUT.write_text(json.dumps(saved, indent=2, default=str))
    print(f'{stage} done in {time.time()-t0:.0f}s', flush=True)

if __name__ == '__main__':
    main()
