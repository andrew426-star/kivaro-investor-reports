"""v13 equity curves + profit factor, and a 1-second look-inside-bar audit of every trade.
Windows: test (2026-04-27..2026-10-26 night), holdout (2025-04-28..2026-04-26 night), train (2023-10-27..2025-04-27 night).
Seeds 0-49, gross (slippage 0, commissions removed). Output: tyson_eq.json next to this script."""
import sys, json, pickle, time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
import numpy as np, pandas as pd

ROOT = Path(r'C:/Users/andre/Kivaro/kivaro-investor-reports')
sys.path.insert(0, str(ROOT))
HERE = Path(__file__).resolve().parent
CACHE = HERE / 'tyson_frames.pkl'
PARAMS = json.loads((ROOT / 'results/v13_winner_no_cut.json').read_text())['params']
WINDOWS = {'test': ('2026-04-27', '2026-10-26'), 'holdout': ('2025-04-28', '2026-04-26'),
           'train': ('2023-10-27', '2025-04-27')}
TICK = 0.25

def load_1s(a, b):
    import pyarrow.parquet as pq
    t = pq.read_table(ROOT / 'data/es_front_month_24h.parquet', columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'],
                      filters=[('timestamp', '>=', pd.Timestamp(a, tz='UTC')),
                               ('timestamp', '<', pd.Timestamp(b, tz='UTC') + pd.Timedelta(days=3))])
    return t.to_pandas().sort_values('timestamp').reset_index(drop=True)

def build():
    if CACHE.exists(): return
    from trading_agent.backtest import resample_to_5min
    frames = {}
    for w, (a, b) in WINDOWS.items():
        df = resample_to_5min(load_1s(a, b))
        df = df[(df['timestamp'] >= a) & (df['timestamp'] <= b)]
        et = df['timestamp'].dt.tz_convert('America/New_York'); mins = et.dt.hour * 60 + et.dt.minute
        frames[w] = df[~((mins >= 9 * 60 + 30) & (mins < 16 * 60))].copy()
    CACHE.write_bytes(pickle.dumps(frames))

_F = None
def _init():
    global _F
    _F = pickle.loads(CACHE.read_bytes())

def _one(job):
    from trading_agent.backtest import run_backtest
    w, seed = job
    r = run_backtest(_F[w], starting_capital=50000, seed=seed, agent_kwargs=PARAMS)
    trades = [dict(entry=x.entry_time.value // 10**9, exit=x.exit_time.value // 10**9, side=x.side, n=x.contracts,
                   ep=x.entry_price, xp=x.exit_price, tgt=x.target_price, stop=x.stop_price, why=x.exit_reason,
                   pnl=x.pnl_gross) for x in r['trade_log']]
    # mark-to-market gross equity at the end of each bar, kept hourly
    comm = 0.0; ci = 0; tl = r['trade_log']; mtm = []
    for e in r['equity_curve']:
        while ci < len(tl) and tl[ci].exit_time <= e['timestamp']:
            comm += tl[ci].commission; ci += 1
        if e['timestamp'].minute == 55:
            mtm.append([e['timestamp'].value // 10**9, round(e['equity'] - 50000 + comm, 2)])
    return w, seed, trades, mtm

def pf(pnls):
    w = sum(p for p in pnls if p > 0); l = -sum(p for p in pnls if p < 0)
    return w / l if l else float('inf')

def audit(w, runs):
    """For each trade, scan the 1-second highs/lows it was held through."""
    a, b = WINDOWS[w]
    s = load_1s(a, b)
    ts = s['timestamp'].values.astype('datetime64[s]').astype(np.int64)
    hi = s['high'].values; lo = s['low'].values; cl = s['close'].values
    et = s['timestamp'].dt.tz_convert('America/New_York'); mins = (et.dt.hour * 60 + et.dt.minute).values
    rth = (mins >= 570) & (mins < 960)
    out = dict(trades=0, losers=0, losers_target_touched=0, losers_target_touched_rth_only=0,
               losers_target_touched_rth_pnl=0.0, losers_target_touched_rth_n=0,
               held_through_rth=0, target_exits=0, target_touch_only=0, target_both_in_bar=0,
               target_stop_first=0, target_stop_first_pnl_swing=0.0, target_close_loser=0, target_close_flat=0, target_pnl=0.0, target_pnl_at_close=0.0, examples=[])
    for seed, trades in runs:
        for t in trades:
            out['trades'] += 1
            i0 = np.searchsorted(ts, t['entry'] + 300)          # after the entry bar's close
            i1 = np.searchsorted(ts, t['exit'] + 300)           # through the exit bar's close
            if i1 <= i0: continue
            H = hi[i0:i1]; L = lo[i0:i1]; R = rth[i0:i1]
            long = t['side'] == 'LONG'
            if R.any(): out['held_through_rth'] += 1
            reach = (H >= t['tgt']) if long else (L <= t['tgt'])
            if t['pnl'] < 0:
                out['losers'] += 1
                if reach.any():
                    out['losers_target_touched'] += 1
                    if not reach[~R].any():
                        out['losers_target_touched_rth_only'] += 1
                        out['losers_target_touched_rth_n'] += 1
                        out['losers_target_touched_rth_pnl'] += t['pnl']
                    if len(out['examples']) < 8:
                        k = int(np.argmax(reach))
                        out['examples'].append(dict(seed=seed, side=t['side'], entry=str(pd.Timestamp(t['entry'], unit='s', tz='UTC').tz_convert('America/New_York')),
                                                    touched=str(pd.Timestamp(ts[i0 + k], unit='s', tz='UTC').tz_convert('America/New_York')),
                                                    in_rth=bool(R[k]), why=t['why'], pnl=round(t['pnl'], 2)))
            if t['why'] == 'TARGET':
                out['target_exits'] += 1
                j0 = np.searchsorted(ts, t['exit']); j1 = i1          # the exit bar only
                bh = hi[j0:j1]; bl = lo[j0:j1]
                c = cl[j1 - 1]; d = 1 if long else -1
                at_close = (c - t['ep']) * d * 50 * t['n']
                out['target_pnl'] += t['pnl']; out['target_pnl_at_close'] += at_close
                if at_close < 0: out['target_close_loser'] += 1
                elif at_close == 0: out['target_close_flat'] += 1
                # touch only: price reached the target tick but never traded a tick through it
                if long:
                    through = (bh >= np.ceil(t['tgt'] / TICK - 1e-9) * TICK + TICK).any()
                else:
                    through = (bl <= np.floor(t['tgt'] / TICK + 1e-9) * TICK - TICK).any()
                if not through: out['target_touch_only'] += 1
                if t['stop'] is not None:
                    st = (bl <= t['stop']) if long else (bh >= t['stop'])
                    tg = (bh >= t['tgt']) if long else (bl <= t['tgt'])
                    if st.any():
                        out['target_both_in_bar'] += 1
                        if np.argmax(st) < np.argmax(tg) or not tg.any():
                            out['target_stop_first'] += 1
                            pts = (t['stop'] - t['ep']) if long else (t['ep'] - t['stop'])
                            out['target_stop_first_pnl_swing'] += pts * 50 * t['n'] - t['pnl']
    return out

if __name__ == '__main__':
    t0 = time.time(); build(); print('frames', round(time.time() - t0)); sys.stdout.flush()
    jobs = [(w, s) for w in WINDOWS for s in range(50)]
    res = {w: {} for w in WINDOWS}
    with ProcessPoolExecutor(max_workers=8, initializer=_init) as pool:
        for w, seed, trades, mtm in pool.map(_one, jobs, chunksize=1):
            res[w][seed] = (trades, mtm)
    print('backtests', round(time.time() - t0)); sys.stdout.flush()
    summary = {}
    for w in WINDOWS:
        per = []
        for seed in range(50):
            tr, mtm = res[w][seed]
            p = [t['pnl'] for t in tr]
            eq = np.cumsum(p); dd = float(np.max(np.maximum.accumulate(np.r_[0, eq]) - np.r_[0, eq]))
            per.append(dict(seed=seed, pf=pf(p), total=float(sum(p)), trades=len(p), contracts=int(sum(t['n'] for t in tr)),
                            per_contract=float(np.mean([t['pnl'] / t['n'] for t in tr])), win_rate=float(np.mean([x > 0 for x in p])),
                            gross_win=float(sum(x for x in p if x > 0)), gross_loss=float(sum(x for x in p if x < 0)),
                            max_dd_closed=dd, max_dd_mtm=float(np.max(np.maximum.accumulate(np.r_[0, [m[1] for m in mtm]]) - np.r_[0, [m[1] for m in mtm]]))))
        pfs = [r['pf'] for r in per]
        med = sorted(per, key=lambda r: r['pf'])[24]
        pooled = [t['pnl'] for s in range(50) for t in res[w][s][0]]
        curves = {s: [[t['exit'], round(float(c), 2)] for t, c in zip(res[w][s][0], np.cumsum([t['pnl'] for t in res[w][s][0]]))] for s in range(50)}
        summary[w] = dict(window=WINDOWS[w], pf_median=float(np.median(pfs)), pf_mean=float(np.mean(pfs)),
                          pf_min=float(min(pfs)), pf_max=float(max(pfs)), pf_pooled=pf(pooled),
                          seeds_pf_below_1=sum(x < 1 for x in pfs), median_seed=med['seed'], per_seed=per,
                          curves=curves, mtm_median_seed=res[w][med['seed']][1])
        print(w, 'PF median', round(summary[w]['pf_median'], 3), 'pooled', round(summary[w]['pf_pooled'], 3),
              'range', round(min(pfs), 3), round(max(pfs), 3), 'median seed', med['seed'], med['total'])
        sys.stdout.flush()
    for w in WINDOWS:
        summary[w]['audit'] = audit(w, [(s, res[w][s][0]) for s in range(50)])
        a = dict(summary[w]['audit']); a.pop('examples')
        print(w, 'audit', a); sys.stdout.flush()
    (HERE / 'tyson_eq.json').write_text(json.dumps(summary, default=str))
    print('done', round(time.time() - t0))
