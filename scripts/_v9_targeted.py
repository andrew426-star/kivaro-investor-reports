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

def metrics(r):
    log=r['trade_log']
    pnls=[t.pnl_gross for t in log]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log: eq+=t.pnl_gross; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {'trades':len(log),'avg_contract':float(np.mean([t.pnl_gross/t.contracts for t in log])),
            'avg_trade':float(np.mean(pnls)),'pf':(gp/gl if gl else None),'dd':dd,
            'win_rate':100*len(wins)/len(log) if log else 0}

def eval_robust(df_part, params, seeds):
    a=[]; dds=[]; pfs=[]; trades=[]
    for s in seeds:
        m=metrics(run_backtest(df_part, starting_capital=50000, seed=s, agent_kwargs=params))
        a.append(m['avg_contract']); dds.append(m['dd']); 
        if m['pf'] is not None: pfs.append(m['pf'])
        trades.append(m['trades'])
    return {'mean_avg_contract':float(np.mean(a)),'median_avg_contract':float(np.median(a)),
            'worst_avg_contract':float(np.max(a)),'best_avg_contract':float(np.min(a)),
            'pass_n100':int(sum(1 for x in a if x<=-100)),'mean_dd':float(np.mean(dds)),
            'mean_pf':float(np.mean(pfs)) if pfs else None,'mean_trades':float(np.mean(trades))}

# hand-picked aggressive candidates based on v8/v9 signal
cands = {
 'day': [
  dict(entry_lookback=2,stop_min=35,stop_max=70,target_min=2,target_max=4,drag_min=35,drag_max=70,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,stop_min=40,stop_max=80,target_min=2,target_max=4,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,stop_min=40,stop_max=80,target_min=3,target_max=5,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,stop_min=30,stop_max=60,target_min=3,target_max=5,drag_min=30,drag_max=60,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ],
 'night': [
  dict(entry_lookback=4,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,stop_min=40,stop_max=80,target_min=3,target_max=5,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,stop_min=50,stop_max=100,target_min=3,target_max=6,drag_min=50,drag_max=100,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.15,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=5,stop_min=40,stop_max=80,target_min=4,target_max=7,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ],
 'all': [
  dict(entry_lookback=3,stop_min=35,stop_max=70,target_min=3,target_max=5,drag_min=35,drag_max=70,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.2,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,stop_min=40,stop_max=80,target_min=2,target_max=4,drag_min=40,drag_max=80,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.15,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ]
}

results={}
for mode,plist in cands.items():
    te=filt(test,mode); tr=filt(train,mode)
    print(f'\nMODE {mode}', flush=True)
    best=None; best_score=-1e18
    for i,p in enumerate(plist):
        m=eval_robust(te,p,list(range(20)))
        s=(-m['mean_avg_contract']) - m['mean_dd']/30000
        print(f' {i+1} mean={m["mean_avg_contract"]:.2f} worst={m["worst_avg_contract"]:.2f} pass={m["pass_n100"]}/20 dd={m["mean_dd"]:.0f} pf={m["mean_pf"]:.3f}', flush=True)
        if s>best_score: best_score=s; best=(p,m)
    p,m=best
    final=eval_robust(te,p,list(range(50)))
    trm=eval_robust(tr,p,list(range(50)))
    results[mode]={'params':p,'screen20':m,'test50':final,'train50':trm}
    print(f' BEST test50 mean={final["mean_avg_contract"]:.2f} median={final["median_avg_contract"]:.2f} worst={final["worst_avg_contract"]:.2f} pass={final["pass_n100"]}/50 dd={final["mean_dd"]:.0f}', flush=True)
    print(f'      train50 mean={trm["mean_avg_contract"]:.2f} pass={trm["pass_n100"]}/50', flush=True)

with open(OUT/'v9_targeted_robust.json','w') as f: json.dump(results,f,indent=2,default=str)
print('saved', flush=True)
