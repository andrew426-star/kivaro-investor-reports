"""v12: Tyson's tilt (weighted loss memory, day mindset) and speed-driven flip/yo-yo,
layered on the v11 40-80 night winner. 20 seeds on the night test window."""
import sys, json, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import numpy as np, pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest
OUT = Path('results')
t = pq.read_table('data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
df = resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
et = df['timestamp'].dt.tz_convert('America/New_York'); mins = et.dt.hour*60 + et.dt.minute
df['session'] = np.where((mins >= 9*60+30) & (mins < 16*60), 'day', 'night')
test = df[(df['timestamp'] >= '2026-04-27') & (df['timestamp'] <= '2026-10-26')]
night = test[test['session'] == 'night'].copy()

base = dict(contracts_fixed=1, size2_prob=0.5, slippage_ticks_per_side=0.0, cut_winner_min=1.0, remove_before_drag=False,
            entry_lookback=4, drag_prob=0.1, remove_prob=0.95, revenge_prob=0.9, cut_winner_prob=0.2, cut_winner_max=2.5,
            panic_prob=0.2, panic_pain_min=0.8, stop_min=40, stop_max=80, target_min=3, target_max=6,
            drag_min=40, drag_max=80, remove_mae_min=0.0)
tilt = dict(tilt_decay=0.6, tilt_loss_ref=1500.0, tilt_size_extra=2.0, tilt_max_contracts=4,
            tilt_stop_widen=0.5, tilt_revenge_boost=0.1)
day = dict(tilt_day_loss=1500.0, tilt_hold_prob=0.5, tilt_quit_prob=0.2)
flip = dict(flip_speed_pts=5.0, flip_speed_bars=2, flip_prob=0.4, flip_back_prob=0.6, max_flips_per_day=6)
variants = [
    ('v11_base', base),
    ('tilt', {**base, **tilt}),
    ('tilt_day', {**base, **tilt, **day}),
    ('flip', {**base, **flip}),
    ('all', {**base, **tilt, **day, **flip}),
]
SEEDS = list(range(int(sys.argv[1]) if len(sys.argv) > 1 else 20))

def one(params, seed):
    r = run_backtest(night, starting_capital=50000, seed=seed, agent_kwargs=params)
    log = r['trade_log']; pnls = [x.pnl_gross for x in log]
    eq = peak = dd = 0.0
    for p in pnls: eq += p; peak = max(peak, eq); dd = max(dd, peak - eq)
    days = {}
    for x in log: days[x.exit_time.date()] = days.get(x.exit_time.date(), 0) + x.pnl_gross
    return dict(avg_contract=float(np.mean([x.pnl_gross / x.contracts for x in log])), avg_trade=float(np.mean(pnls)),
                total=float(sum(pnls)), avg_day=float(np.mean(list(days.values()))), dd=dd, trades=len(log),
                mindsets=r['stats']['mindset_counts'], exits=r['stats']['exit_counts'])

res = {}
for name, p in variants:
    t0 = time.time(); ms = [one(p, s) for s in SEEDS]
    agg = {k: float(np.mean([m[k] for m in ms])) for k in ('avg_contract','avg_trade','total','avg_day','dd','trades')}
    ac = [m['avg_contract'] for m in ms]
    agg.update(worst_contract=float(np.max(ac)), pass100=int(sum(a <= -100 for a in ac)))
    for key in ('mindsets', 'exits'):
        tot = {}
        for m in ms:
            for k, v in m[key].items(): tot[k] = tot.get(k, 0) + v
        agg[key] = {k: round(v / len(ms), 1) for k, v in sorted(tot.items())}
    res[name] = {'params': p, 'n_seeds': len(SEEDS), **agg}
    print(f"{name:9s} $/ct={agg['avg_contract']:8.2f} $/trade={agg['avg_trade']:8.2f} $/day={agg['avg_day']:8.0f} "
          f"total={agg['total']:10.0f} dd={agg['dd']:8.0f} tr={agg['trades']:6.0f} worst={agg['worst_contract']:7.2f} "
          f"pass100={agg['pass100']}/{len(SEEDS)} ({time.time()-t0:.0f}s)", flush=True)
    with open(OUT / 'v12_tilt_flip.json', 'w') as f: json.dump(res, f, indent=2, default=str)
print('saved results/v12_tilt_flip.json', flush=True)
