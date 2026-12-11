"""Holdout check: the year between train (to 2025-04-27) and test (from 2026-04-27) was never used for tuning.
Runs v12 and v13 (plus the two v13 alternatives) on its night session, seeds 0-49. -> results/v13_holdout.json"""
import sys, json, pickle, time
from pathlib import Path
from concurrent.futures import ProcessPoolExecutor
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT)); sys.path.insert(0, str(ROOT / 'scripts'))
import numpy as np
import _v13_tune as t

CACHE = ROOT / 'results' / '_holdout_frames.pkl'

def build():
    if CACHE.exists(): return
    import pyarrow.parquet as pq, pandas as pd
    from trading_agent.backtest import resample_to_5min
    tb = pq.read_table(ROOT / 'data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'],
                       filters=[('timestamp', '>', pd.Timestamp('2025-04-27', tz='UTC')), ('timestamp', '<', pd.Timestamp('2026-04-27', tz='UTC'))])
    df = resample_to_5min(tb.to_pandas().sort_values('timestamp').reset_index(drop=True))
    et = df['timestamp'].dt.tz_convert('America/New_York'); mins = et.dt.hour * 60 + et.dt.minute
    night = df[~((mins >= 9*60+30) & (mins < 16*60))].copy()
    CACHE.write_bytes(pickle.dumps({'holdout': night}))

def _init():
    t._F = pickle.loads(CACHE.read_bytes())

if __name__ == '__main__':
    build(); t0 = time.time()
    tune = json.loads((ROOT / 'results/v13_tune.json').read_text())
    rows = {r['name']: r['params'] for st in ('combo',) for r in tune[st]['ranked']}
    v13 = json.loads((ROOT / 'results/v13_winner_no_cut.json').read_text())['params']
    cands = [('v12', t.V12), ('v13', v13), ('v13_alt_look20', rows['cb_cut01_rem0_look1_pan0']),
             ('v13_alt_look20_rem100', rows['cb_cut01_rem1_look1_pan0'])]
    with ProcessPoolExecutor(max_workers=15, initializer=_init) as pool:
        res = t.evaluate(pool, cands, 'holdout', list(range(50)))
    t.show(res, 50, top=len(res))
    (ROOT / 'results/v13_holdout.json').write_text(json.dumps({'window': '2025-04-28..2026-04-26 night', 'seeds': '0-49',
                                                               'ranked': res}, indent=2, default=str))
    CACHE.unlink()
    print(f'done in {time.time()-t0:.0f}s')
