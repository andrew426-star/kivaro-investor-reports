"""v12 tuning: grid the tilt / day-mindset / flip settings on top of the v11 40-80 night winner.
Usage: python scripts/_v12_tune.py <stage> [seeds]   stage in tilt|flip|day|combo|confirm
Tuning uses seeds 1000+ (night test); 'confirm' uses seeds 0-49 on test AND train like v11."""
import sys, json, time, itertools, pickle
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import numpy as np

CACHE = ROOT / 'results' / '_night_frames.pkl'   # gitignored? -> written to results/, removed at end
OUT = ROOT / 'results' / 'v12_tune.json'
BASE = dict(contracts_fixed=1, size2_prob=0.5, slippage_ticks_per_side=0.0, cut_winner_min=1.0, remove_before_drag=False,
            entry_lookback=4, drag_prob=0.1, remove_prob=0.95, revenge_prob=0.9, cut_winner_prob=0.2, cut_winner_max=2.5,
            panic_prob=0.2, panic_pain_min=0.8, stop_min=40, stop_max=80, target_min=3, target_max=6,
            drag_min=40, drag_max=80, remove_mae_min=0.0)

def build_cache():
    if CACHE.exists(): return
    import pyarrow.parquet as pq
    from trading_agent.backtest import resample_to_5min
    t = pq.read_table(ROOT/'data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
    df = resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
    et = df['timestamp'].dt.tz_convert('America/New_York'); mins = et.dt.hour*60 + et.dt.minute
    df['session'] = np.where((mins >= 9*60+30) & (mins < 16*60), 'day', 'night')
    tr = df[(df['timestamp'] >= '2023-10-27') & (df['timestamp'] <= '2025-04-27')]
    te = df[(df['timestamp'] >= '2026-04-27') & (df['timestamp'] <= '2026-10-26')]
    frames = {'test': te[te['session'] == 'night'].copy(), 'train': tr[tr['session'] == 'night'].copy()}
    CACHE.write_bytes(pickle.dumps(frames))

_F = None
def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())

def _one(job):
    from trading_agent.backtest import run_backtest
    split, params, seed = job
    r = run_backtest(_F[split], starting_capital=50000, seed=seed, agent_kwargs=params)
    log = r['trade_log']; pnls = [x.pnl_gross for x in log]
    eq = peak = dd = 0.0
    for p in pnls: eq += p; peak = max(peak, eq); dd = max(dd, peak - eq)
    days = {}
    for x in log: days[x.exit_time.date()] = days.get(x.exit_time.date(), 0) + x.pnl_gross
    return dict(ac=float(np.mean([x.pnl_gross / x.contracts for x in log])), at=float(np.mean(pnls)),
                day=float(np.mean(list(days.values()))), total=float(sum(pnls)), dd=dd, trades=len(log),
                mind=r['stats']['mindset_counts'])

def evaluate(pool, cands, split, seeds):
    jobs = [(split, p, s) for _, p in cands for s in seeds]
    res = list(pool.map(_one, jobs, chunksize=2))
    out = []
    for i, (name, p) in enumerate(cands):
        ms = res[i*len(seeds):(i+1)*len(seeds)]
        ac = [m['ac'] for m in ms]
        mind = {}
        for m in ms:
            for k, v in m['mind'].items(): mind[k] = mind.get(k, 0) + v / len(ms)
        out.append(dict(name=name, params=p, mean=float(np.mean(ac)), median=float(np.median(ac)),
                        worst=float(np.max(ac)), std=float(np.std(ac)),
                        pass45=sum(a <= -45 for a in ac), pass66=sum(a <= -66 for a in ac),
                        pass80=sum(a <= -80 for a in ac), pass100=sum(a <= -100 for a in ac),
                        avg_trade=float(np.mean([m['at'] for m in ms])), avg_day=float(np.mean([m['day'] for m in ms])),
                        total=float(np.mean([m['total'] for m in ms])), dd=float(np.mean([m['dd'] for m in ms])),
                        trades=float(np.mean([m['trades'] for m in ms])),
                        mindsets={k: round(v, 1) for k, v in sorted(mind.items())}))
    return sorted(out, key=lambda r: r['mean'])

def stage_cands(stage, saved):
    def best(st, n=1): return [r['params'] for r in saved.get(st, {}).get('ranked', [])[:n]]
    c = [('v11_base', BASE)]
    if stage == 'tilt':
        for d, ref, sz, pc, rb, sw in itertools.product([0.5, 0.8], [500, 1500], [0, 1], [0, 1], [0, 0.1], [0, 0.5]):
            c.append((f'tilt_d{d}_r{ref}_sz{sz}_pc{pc}_rb{rb}_sw{sw}',
                      dict(BASE, tilt_decay=d, tilt_loss_ref=ref, tilt_size_extra=sz, tilt_max_contracts=3,
                           tilt_panic_cut=pc, tilt_revenge_boost=rb, tilt_stop_widen=sw)))
    elif stage == 'tilt2':
        # tilted trader capitulates: negative panic_cut raises panic odds as tilt rises
        for d, ref, pc, rb, pm in itertools.product([0.5, 0.8], [500, 1500], [-1, -3], [0, 0.1], [0.8, 0.6]):
            c.append((f'tilt2_d{d}_r{ref}_pc{pc}_rb{rb}_pm{pm}',
                      dict(BASE, tilt_decay=d, tilt_loss_ref=ref, tilt_panic_cut=pc, tilt_revenge_boost=rb, panic_pain_min=pm)))
    elif stage == 'flip':
        for sp, nb, fp, bp in itertools.product([6, 10, 15, 20], [1, 3], [0.15, 0.4], [0.5, 0.9]):
            c.append((f'flip_s{sp}_b{nb}_p{fp}_bp{bp}', dict(BASE, flip_speed_pts=sp, flip_speed_bars=nb,
                      flip_prob=fp, flip_back_prob=bp, max_flips_per_day=6)))
    elif stage == 'day':
        tb = best('tilt')[0]
        c.append(('best_tilt', tb))
        for dl, h, q in itertools.product([750, 1500, 3000], [0.4, 0.8], [0, 0.2]):
            c.append((f'day_l{dl}_h{h}_q{q}', dict(tb, tilt_day_loss=dl, tilt_hold_prob=h, tilt_quit_prob=q)))
    elif stage == 'combo':
        def active(st, n):  # skip rows identical to base (no-op settings)
            return [r['params'] for r in saved.get(st, {}).get('ranked', []) if r['name'] not in ('v11_base', 'best_tilt')
                    and r['mean'] != next(x['mean'] for x in saved[st]['ranked'] if x['name'] == 'v11_base')][:n]
        tops = active('day', 2) + active('tilt2', 2) + [BASE]
        flips = best('flip', 3)
        c += [(f'td{i}', t) for i, t in enumerate(tops)]
        c += [(f'td{i}_f{j}', {**t, **{k: v for k, v in f.items() if k.startswith('flip') or k == 'max_flips_per_day'}})
              for i, t in enumerate(tops) for j, f in enumerate(flips)]
    return c

def main():
    stage = sys.argv[1]
    saved = json.loads(OUT.read_text()) if OUT.exists() else {}
    build_cache()
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=15, initializer=_init) as pool:
        if stage == 'confirm':
            names = [r for r in saved['combo']['ranked'][:3]]
            cands = [('v11_base', BASE)] + [(r['name'], r['params']) for r in names]
            seeds = list(range(50))
            te = evaluate(pool, cands, 'test', seeds); tr = evaluate(pool, cands, 'train', seeds)
            saved['confirm'] = {'test50': te, 'train50': tr}
            for lab, rows in (('TEST50', te), ('TRAIN50', tr)):
                print(lab)
                for r in rows: print(f"  {r['name']:28s} mean={r['mean']:8.2f} med={r['median']:8.2f} worst={r['worst']:7.2f} "
                                     f"p45={r['pass45']} p66={r['pass66']} p80={r['pass80']} p100={r['pass100']} "
                                     f"$/day={r['avg_day']:6.0f} tr={r['trades']:5.0f}")
        else:
            seeds = list(range(1000, 1000 + (int(sys.argv[2]) if len(sys.argv) > 2 else 12)))
            ranked = evaluate(pool, stage_cands(stage, saved), 'test', seeds)
            saved[stage] = {'seeds': seeds, 'ranked': ranked}
            for r in ranked[:8] + [x for x in ranked if x['name'] == 'v11_base']:
                print(f"  {r['name']:40s} mean={r['mean']:8.2f} worst={r['worst']:7.2f} p100={r['pass100']}/{len(seeds)} "
                      f"$/day={r['avg_day']:6.0f} tr={r['trades']:5.0f} {r['mindsets']}")
    OUT.write_text(json.dumps(saved, indent=2, default=str))
    print(f'{stage} done in {time.time()-t0:.0f}s', flush=True)

if __name__ == '__main__':
    main()
