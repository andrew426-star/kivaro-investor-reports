"""v14 tuning: the backtest now closes open trades the way the live runner does, at its stop time, instead of
carrying them through hours it never sees (v13's night backtest held trades through the unseen day session).

Two session plans, both as the live runner trades them:
  full  - 18:00 ET to 16:50 ET (every hour ES trades), flattened after the bar closing 16:45, before the halt
  night - 18:00 ET to 9:30 ET, flattened after the bar closing 9:25
Windows: train 2023-10-27..2025-04-27, holdout 2025-04-28..2026-04-26, test 2026-04-27..2026-10-26.
Tuning uses seeds 1000+ on train and test; confirm uses seeds 0-49 on all three (holdout is never tuned on).
Usage: python scripts/_v14_tune.py <stage> [n_seeds]   stage in base|broad|combo|refine|confirm
Output: results/v14_tune.json (gross $/contract, slippage 0)."""
import os, sys, json, time, itertools, pickle
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import numpy as np

OUT = ROOT / 'results' / 'v14_tune.json'
CACHE = ROOT / 'results' / '_v14_frames.pkl'          # results/_*.pkl is local only
V13 = json.loads((ROOT / 'results' / 'v13_winner_no_cut.json').read_text())['params']
WINDOWS = {'train': ('2023-10-27', '2025-04-27'), 'holdout': ('2025-04-28', '2026-04-26'),
           'test': ('2026-04-27', '2026-10-26')}
# session: (bars kept by start time ET, flatten after the bar closing at)
SESSIONS = {'full': ('18:00', '16:45', '16:45'), 'night': ('18:00', '09:25', '09:25')}


def build_cache():
    if CACHE.exists():
        return
    import pyarrow.parquet as pq, pandas as pd
    from trading_agent.backtest import resample_to_5min
    t = pq.read_table(ROOT / 'data/es_front_month_24h.parquet', columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'],
                      filters=[('timestamp', '>=', pd.Timestamp('2023-10-26', tz='UTC'))])
    df = resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
    et = df['timestamp'].dt.tz_convert('America/New_York'); mins = (et.dt.hour * 60 + et.dt.minute).to_numpy()
    frames = {}
    for s, (start, end, _) in SESSIONS.items():
        a = int(start[:2]) * 60 + int(start[3:]); b = int(end[:2]) * 60 + int(end[3:])
        keep = (mins >= a) | (mins < b)           # bars starting from `start` through those starting before `end`
        for w, (lo, hi) in WINDOWS.items():
            m = keep & (df['timestamp'] >= lo).to_numpy() & (df['timestamp'] <= hi).to_numpy()
            frames[f'{s}_{w}'] = df[m].reset_index(drop=True)
    CACHE.write_bytes(pickle.dumps(frames))


_F = None
def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())


def pf(p):
    w = sum(x for x in p if x > 0); l = -sum(x for x in p if x < 0)
    return w / l if l else float('inf')


def _one(job):
    from trading_agent.backtest import run_backtest
    split, params, seed = job
    r = run_backtest(_F[split], starting_capital=50000, seed=seed, agent_kwargs=params,
                     flatten_at_et=SESSIONS[split.split('_')[0]][2],
                     session_lookback=os.environ.get('V14_SESSION_LOOKBACK') == '1')
    log = r['trade_log']
    net = os.environ.get('V14_METRIC') == 'net'   # net = after slippage (in the fills) and commission
    per_trade = os.environ.get('V14_PER') == 'trade'   # $ per trade instead of $ per contract
    pc = [(x.pnl_net if net else x.pnl_gross) / (1 if per_trade else x.contracts) for x in log]
    by = {}
    for x, p in zip(log, pc):
        c = by.setdefault(x.exit_reason, [0, 0.0]); c[0] += 1; c[1] += p
    return dict(ac=float(np.mean(pc)) if pc else 0.0, trades=len(log), pf=pf([x.pnl_net if net else x.pnl_gross for x in log]),
                total=float(sum(x.pnl_net if net else x.pnl_gross for x in log)), win=float(np.mean([p > 0 for p in pc])) if pc else 0.0,
                by={k: (n, s) for k, (n, s) in by.items()})


def evaluate(pool, cands, split, seeds):
    jobs = [(split, p, s) for _, p in cands for s in seeds]
    res = list(pool.map(_one, jobs, chunksize=1))
    out = []
    for i, (name, p) in enumerate(cands):
        ms = res[i * len(seeds):(i + 1) * len(seeds)]
        ac = [m['ac'] for m in ms]
        by = {}
        for m in ms:
            for k, (n, s) in m['by'].items():
                c = by.setdefault(k, [0, 0.0]); c[0] += n / len(ms); c[1] += s / len(ms)
        ntr = float(np.mean([m['trades'] for m in ms]))
        out.append(dict(name=name, params=p, mean=float(np.mean(ac)), median=float(np.median(ac)),
                        worst=float(np.max(ac)), std=float(np.std(ac)), pf=float(np.median([m['pf'] for m in ms])),
                        win=float(np.mean([m['win'] for m in ms])),
                        pass45=sum(a <= -45 for a in ac), pass66=sum(a <= -66 for a in ac),
                        pass80=sum(a <= -80 for a in ac), pass100=sum(a <= -100 for a in ac), trades=ntr,
                        exits={k: dict(n=round(n, 1), avg=round(s / n, 1) if n else 0, contrib=round(s / ntr, 1))
                               for k, (n, s) in sorted(by.items())}))
    return out


def show(rows, label):
    print(f'--- {label}')
    for r in sorted(rows, key=lambda r: r['mean'])[:25]:
        ex = ' '.join(f"{k}:{v['n']:g}/{v['contrib']:+.0f}" for k, v in r['exits'].items())
        print(f"{r['name']:<34} mean {r['mean']:7.1f} med {r['median']:7.1f} worst {r['worst']:7.1f} pf {r['pf']:.2f} "
              f"win {r['win']*100:4.1f}% <=-45:{r['pass45']:2d} <=-80:{r['pass80']:2d} tr {r['trades']:6.0f} | {ex}")
    sys.stdout.flush()


BROAD = dict(
    look2=dict(entry_lookback=2), look8=dict(entry_lookback=8), look20=dict(entry_lookback=20),
    tgt1_2=dict(target_min=1, target_max=2), tgt2_4=dict(target_min=2, target_max=4),
    tgt6_12=dict(target_min=6, target_max=12),
    stop10_20=dict(stop_min=10, stop_max=20, drag_min=10, drag_max=20),
    stop20_40=dict(stop_min=20, stop_max=40, drag_min=20, drag_max=40),
    stop80_160=dict(stop_min=80, stop_max=160, drag_min=80, drag_max=160),
    rem0=dict(remove_prob=0.0), rem100=dict(remove_prob=1.0), drag50=dict(drag_prob=0.5),
    pan0=dict(panic_prob=0.0), pan50=dict(panic_prob=0.5), panmin50=dict(panic_pain_min=0.5),
    panmin95=dict(panic_pain_min=0.95),
    rev0=dict(revenge_prob=0.0), rev100=dict(revenge_prob=1.0),
    noflip=dict(flip_speed_pts=None, flip_prob=0.0, flip_back_prob=0.0), flip50=dict(flip_prob=0.5),
    flip10_2=dict(flip_speed_pts=10, flip_speed_bars=2),
    cut20=dict(cut_winner_prob=0.2), maxtr10=dict(max_trades_per_day=10), maxtr4=dict(max_trades_per_day=4),
)


if __name__ == '__main__':
    stage = sys.argv[1]; n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    build_cache()
    saved = json.loads(OUT.read_text()) if OUT.exists() else {}
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=10, initializer=_init) as pool:
        if stage == 'base':
            for s in SESSIONS:
                for w in WINDOWS:
                    rows = evaluate(pool, [('v13', V13)], f'{s}_{w}', list(range(n)))
                    show(rows, f'{s}_{w}'); saved.setdefault('base', {})[f'{s}_{w}'] = rows[0]
        elif stage in ('broad', 'combo', 'refine'):
            for s in SESSIONS:
                if stage == 'broad':
                    cands = [('v13', V13)] + [(k, dict(V13, **v)) for k, v in BROAD.items()]
                else:
                    # argv[3]: JSON file {session: {name: {overrides on v13}}}
                    spec = json.loads(Path(sys.argv[3]).read_text())
                    if s not in spec:
                        continue
                    cands = [('v13', V13)] + [(k, dict(V13, **v)) for k, v in spec[s].items()]
                seeds = list(range(1000, 1000 + n))
                both = {}
                for w in ('train', 'test'):
                    for r in evaluate(pool, cands, f'{s}_{w}', seeds):
                        both.setdefault(r['name'], {})[w] = r
                rows = []
                for name, d in both.items():
                    rows.append(dict(name=name, params=d['test']['params'], mean=(d['train']['mean'] + d['test']['mean']) / 2,
                                     train=d['train'], test=d['test']))
                rows.sort(key=lambda r: r['mean'])
                print(f'=== {stage} {s} (avg of train/test means, seeds 1000-{999 + n})')
                for r in rows[:20]:
                    print(f"{r['name']:<40} both {r['mean']:7.1f} | train {r['train']['mean']:7.1f} pf {r['train']['pf']:.2f} "
                          f"| test {r['test']['mean']:7.1f} pf {r['test']['pf']:.2f} win {r['test']['win']*100:4.1f}% tr {r['test']['trades']:5.0f}")
                sys.stdout.flush()
                saved.setdefault(stage, {})[s] = [dict(name=r['name'], params=r['params'], mean=r['mean'],
                                                      train={k: v for k, v in r['train'].items() if k != 'params'},
                                                      test={k: v for k, v in r['test'].items() if k != 'params'}) for r in rows]
        elif stage == 'confirm':
            spec = json.loads(Path(sys.argv[3]).read_text())   # {session: {name: {overrides on v13}}}
            for s, d in spec.items():
                cands = [('v13', V13)] + [(k, dict(V13, **v)) for k, v in d.items()]
                for w in WINDOWS:
                    rows = evaluate(pool, cands, f'{s}_{w}', list(range(n)))
                    show(rows, f'confirm {s}_{w} seeds 0-{n - 1}')
                    saved.setdefault('confirm', {}).setdefault(s, {})[w] = rows
        OUT.write_text(json.dumps(saved, indent=1, default=str))
    print(f'{stage} done in {time.time() - t0:.0f}s')
