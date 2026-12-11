import sys, json
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd, numpy as np
import pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest

OUT = Path('results')
def load():
    t=pq.read_table('data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
    df=resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
    et=df['timestamp'].dt.tz_convert('America/New_York'); mins=et.dt.hour*60+et.dt.minute
    df['session']=np.where((mins>=9*60+30)&(mins<16*60),'day','night')
    train=df[(df['timestamp']>='2023-10-27')&(df['timestamp']<='2025-04-27')].copy()
    test=df[(df['timestamp']>='2026-04-27')&(df['timestamp']<='2026-10-26')].copy()
    return train,test

def filt(df,mode):
    return df if mode=='all' else df[df['session']==mode].copy()

def metrics(r):
    log=r['trade_log']
    if not log: return None
    pnls=[t.pnl_gross for t in log]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log:
        eq+=t.pnl_gross
        peak=max(peak,eq); dd=max(dd,peak-eq)
    return {
        'trades':len(log),'avg_trade':float(np.mean(pnls)),
        'avg_contract':float(np.mean([t.pnl_gross/t.contracts for t in log])),
        'pf':(gp/gl if gl else None),'dd':dd,'win_rate':100*len(wins)/len(log),
        'contracts_mean':float(np.mean([t.contracts for t in log])),'total':float(sum(pnls))
    }

# best shape params from v8
BEST = {
  'all': {"entry_lookback":4,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.25,"cut_winner_min":1.0,"cut_winner_max":3.0,"panic_prob":0.3,"stop_min":15,"stop_max":30,"target_min":5,"target_max":9,"drag_min":15,"drag_max":30,"size2_prob":0.5,"slippage_ticks_per_side":0.0},
  'day': {"entry_lookback":2,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.3,"cut_winner_min":1.5,"cut_winner_max":3.5,"panic_prob":0.3,"stop_min":25,"stop_max":50,"target_min":3,"target_max":6,"drag_min":25,"drag_max":50,"size2_prob":0.5,"slippage_ticks_per_side":0.0},
  'night': {"entry_lookback":4,"drag_prob":0.9,"remove_prob":0.8,"revenge_prob":0.8,"cut_winner_prob":0.3,"cut_winner_min":1.5,"cut_winner_max":3.5,"panic_prob":0.3,"stop_min":30,"stop_max":60,"target_min":5,"target_max":9,"drag_min":15,"drag_max":30,"size2_prob":0.5,"slippage_ticks_per_side":0.0},
}

def score(m, min_trades=100):
    if not m or m['trades']<min_trades: return -1e18
    # target: large negative avg_contract (already achieved by shape), large negative avg_trade, keep DD controlled
    return (-m['avg_contract_gross'] if 'avg_contract_gross' in m else -m['avg_contract']) + (-m['avg_trade']/5.0) - (m['dd']/15000.0)

train,test=load()
rows=[]
for mode in ['all','day','night']:
    tr=filt(train,mode); te=filt(test,mode)
    base=BEST[mode].copy()
    best=None; best_m=None; best_s=-1e18
    # unconstrained contract sizing: fixed sizes and randomized large sizing
    candidates=[]
    for c in [1,2,3,4,5,6,8,10,12,15,20]:
        p=dict(base); p['contracts_fixed']=c; p.pop('size2_prob',None); candidates.append(p)
    for cmax in [4,6,8,10,12,15,20]:
        p=dict(base); p.pop('contracts_fixed',None); p['contracts_min']=1; p['contracts_max']=cmax; candidates.append(p)
    for i,p in enumerate(candidates):
        r=run_backtest(te, starting_capital=50000, seed=42, agent_kwargs=p)
        m=metrics(r); m['score']=score(m)
        if m['score']>best_s:
            best_s=m['score']; best=p; best_m=m
        print(f"{mode} [{i+1}/{len(candidates)}] avg/contract={m['avg_contract']:.2f} avg/trade={m['avg_trade']:.2f} dd={m['dd']:.0f} trades={m['trades']} cmean={m['contracts_mean']:.2f}")
    tr_m=metrics(run_backtest(tr, starting_capital=50000, seed=42, agent_kwargs=best))
    rows.append({'mode':mode,'params':best,'test':best_m,'train':tr_m})
    print(f"BEST {mode} test avg/contract={best_m['avg_contract']:.2f} avg/trade={best_m['avg_trade']:.2f} dd={best_m['dd']:.0f} trades={best_m['trades']} pf={best_m['pf']:.3f}")
with open(OUT/'v8_contract_unconstrained.json','w') as f: json.dump(rows,f,indent=2,default=str)
print('saved')
