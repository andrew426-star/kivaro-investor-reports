import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd, numpy as np
import pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest

OUT=Path('results')
t=pq.read_table('data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
df=resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
et=df['timestamp'].dt.tz_convert('America/New_York'); mins=et.dt.hour*60+et.dt.minute
df['session']=np.where((mins>=9*60+30)&(mins<16*60),'day','night')
train=df[(df['timestamp']>='2023-10-27')&(df['timestamp']<='2025-04-27')].copy()
test=df[(df['timestamp']>='2026-04-27')&(df['timestamp']<='2026-10-26')].copy()

def filt(d,mode): return d if mode=='all' else d[d['session']==mode].copy()

BEST = {
  'all': {"entry_lookback":4,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.25,"cut_winner_min":1.0,"cut_winner_max":3.0,"panic_prob":0.3,"stop_min":15,"stop_max":30,"target_min":5,"target_max":9,"drag_min":15,"drag_max":30,"size2_prob":0.5,"slippage_ticks_per_side":0.0,"contracts_fixed":1},
  'day': {"entry_lookback":2,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.3,"cut_winner_min":1.5,"cut_winner_max":3.5,"panic_prob":0.3,"stop_min":25,"stop_max":50,"target_min":3,"target_max":6,"drag_min":25,"drag_max":50,"size2_prob":0.5,"slippage_ticks_per_side":0.0,"contracts_fixed":1},
  'night': {"entry_lookback":4,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.3,"cut_winner_min":1.5,"cut_winner_max":3.5,"panic_prob":0.3,"stop_min":30,"stop_max":60,"target_min":5,"target_max":9,"drag_min":15,"drag_max":30,"size2_prob":0.5,"slippage_ticks_per_side":0.0,"contracts_fixed":1},
}

def m(r):
    log=r['trade_log']; pnls=[t.pnl_gross for t in log]
    wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log: eq+=t.pnl_gross; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {
        'trades':len(log),
        'avg_contract': float(np.mean([t.pnl_gross/t.contracts for t in log])),
        'avg_trade': float(np.mean(pnls)),
        'pf': gp/gl if gl else None,
        'dd': dd,
        'win_rate': 100*len(wins)/len(log),
        'total': float(sum(pnls))
    }

results={}
for mode, params in BEST.items():
    rows=[]
    for seed in range(50):
        r=run_backtest(filt(test,mode), starting_capital=50000, seed=seed, agent_kwargs=params)
        row={'seed':seed, **m(r)}
        rows.append(row)
        if (seed+1)%10==0: print(mode, seed+1)
    vals=pd.DataFrame(rows)
    summary={
        'mode':mode,'params':params,'n':len(rows),
        'avg_contract_mean':float(vals['avg_contract'].mean()),
        'avg_contract_median':float(vals['avg_contract'].median()),
        'avg_contract_min':float(vals['avg_contract'].min()),
        'avg_contract_max':float(vals['avg_contract'].max()),
        'avg_contract_std':float(vals['avg_contract'].std()),
        'avg_trade_mean':float(vals['avg_trade'].mean()),
        'pf_mean':float(vals['pf'].mean()),
        'dd_mean':float(vals['dd'].mean()),
        'dd_max':float(vals['dd'].max()),
        'win_rate_mean':float(vals['win_rate'].mean()),
        'trades_mean':float(vals['trades'].mean()),
        'pass_n100':int((vals['avg_contract'] <= -100).sum()),
        'rows':rows
    }
    results[mode]=summary
    print(mode, 'mean avg/contract', summary['avg_contract_mean'], 'pass<=-100', summary['pass_n100'], '/50')

with open(OUT/'v8_50seed_audit.json','w') as f: json.dump(results,f,indent=2,default=str)
print('saved')
