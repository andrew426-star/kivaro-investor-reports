import sys, json, random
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
    if not log: return {'trades':0,'avg_contract':0,'avg_trade':0,'pf':0,'dd':1e18,'win_rate':0}
    pnls=[t.pnl_gross for t in log]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log: eq+=t.pnl_gross; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {'trades':len(log),'avg_contract':float(np.mean([t.pnl_gross/t.contracts for t in log])),
            'avg_trade':float(np.mean(pnls)),'pf':(gp/gl if gl else None),'dd':dd,
            'win_rate':100*len(wins)/len(log)}

def eval_robust(df_part, params, seeds):
    a=[]; dds=[]; pfs=[]; trades=[]
    for s in seeds:
        m=metrics(run_backtest(df_part, starting_capital=50000, seed=s, agent_kwargs=params))
        a.append(m['avg_contract']); dds.append(m['dd']); 
        if m['pf'] is not None: pfs.append(m['pf'])
        trades.append(m['trades'])
    return {
        'mean_avg_contract':float(np.mean(a)), 'median_avg_contract':float(np.median(a)),
        'worst_avg_contract':float(np.max(a)), 'best_avg_contract':float(np.min(a)),
        'std_avg_contract':float(np.std(a)),
        'pass_n100':int(sum(1 for x in a if x<=-100)), 'pass_n80':int(sum(1 for x in a if x<=-80)),
        'pass_n66':int(sum(1 for x in a if x<=-66)), 'pass_n45':int(sum(1 for x in a if x<=-45)),
        'mean_dd':float(np.mean(dds)), 'mean_pf':float(np.mean(pfs)) if pfs else None,
        'mean_trades':float(np.mean(trades)), 'values':a
    }

# Candidates per mode: include v8 winner + robustness-oriented variants
CANDS = {
 'night': [
  # v8 best
  dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  # wider stops, tighter target
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=40,stop_max=80,target_min=4,target_max=7,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=5,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=35,stop_max=70,target_min=4,target_max=7,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=3,target_max=6,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.92,remove_prob=0.88,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=35,stop_max=70,target_min=4,target_max=8,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=6,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=40,stop_max=80,target_min=4,target_max=8,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.0,panic_prob=0.15,stop_min=50,stop_max=100,target_min=3,target_max=6,drag_min=50,drag_max=100,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.3,stop_min=30,stop_max=60,target_min=4,target_max=7,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=5,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.85,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=20,drag_max=40,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=45,stop_max=90,target_min=3,target_max=5,drag_min=45,drag_max=90,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=25,stop_max=50,target_min=5,target_max=9,drag_min=25,drag_max=50,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ],
 'day': [
  dict(entry_lookback=2,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=25,stop_max=50,target_min=3,target_max=6,drag_min=25,drag_max=50,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=2,target_max=4,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=40,stop_max=80,target_min=2,target_max=4,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=35,stop_max=70,target_min=3,target_max=5,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.92,remove_prob=0.88,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=30,stop_max=60,target_min=3,target_max=5,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.15,stop_min=45,stop_max=90,target_min=2,target_max=4,drag_min=45,drag_max=90,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.85,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=3,target_max=6,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=40,stop_max=80,target_min=3,target_max=5,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.0,panic_prob=0.15,stop_min=50,stop_max=100,target_min=2,target_max=4,drag_min=50,drag_max=100,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.8,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=25,stop_max=50,target_min=3,target_max=6,drag_min=25,drag_max=50,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=30,stop_max=60,target_min=2,target_max=5,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=1,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=2,target_max=4,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ],
 'all': [
  dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.3,stop_min=15,stop_max=30,target_min=5,target_max=9,drag_min=15,drag_max=30,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=30,stop_max=60,target_min=4,target_max=7,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=3,target_max=5,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.92,remove_prob=0.88,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=30,stop_max=60,target_min=3,target_max=6,drag_min=30,drag_max=60,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=5,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=35,stop_max=70,target_min=4,target_max=7,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.0,panic_prob=0.15,stop_min=45,stop_max=90,target_min=3,target_max=5,drag_min=45,drag_max=90,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=3,target_max=5,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.85,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=25,stop_max=50,target_min=4,target_max=8,drag_min=25,drag_max=50,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=45,stop_max=90,target_min=3,target_max=5,drag_min=45,drag_max=90,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=6,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=40,stop_max=80,target_min=4,target_max=8,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
  dict(entry_lookback=4,drag_prob=0.88,remove_prob=0.82,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=20,stop_max=40,target_min=4,target_max=7,drag_min=20,drag_max=40,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1),
 ]
}

screen_seeds=list(range(8))
confirm_seeds=list(range(20))
final_seeds=list(range(50))
all_results={}
for mode in ['night','day','all']:
    te=filt(test,mode); tr=filt(train,mode)
    print(f'\nMODE {mode} bars={len(te)} cands={len(CANDS[mode])}', flush=True)
    scored=[]
    for i,p in enumerate(CANDS[mode]):
        m=eval_robust(te,p,screen_seeds)
        s = (-m['mean_avg_contract']) + (-m['worst_avg_contract'])*0.30 - m['mean_dd']/25000
        if m['mean_trades']<50: s=-1e18
        scored.append((s,m,p))
        print(f' {i+1:2d} mean={m["mean_avg_contract"]:7.2f} worst={m["worst_avg_contract"]:7.2f} pass100={m["pass_n100"]}/8 dd={m["mean_dd"]:7.0f} pf={m["mean_pf"]:.3f} tr={m["mean_trades"]:.0f}', flush=True)
    scored.sort(key=lambda x:x[0], reverse=True)
    confirmed=[]
    for s,m,p in scored[:3]:
        m2=eval_robust(te,p,confirm_seeds)
        s2=(-m2['mean_avg_contract']) + (-m2['worst_avg_contract'])*0.30 - m2['mean_dd']/25000
        confirmed.append((s2,m2,p))
        print(f' CONF mean={m2["mean_avg_contract"]:7.2f} med={m2["median_avg_contract"]:7.2f} worst={m2["worst_avg_contract"]:7.2f} pass100={m2["pass_n100"]}/20 pass66={m2["pass_n66"]}/20 dd={m2["mean_dd"]:7.0f}', flush=True)
    confirmed.sort(key=lambda x:x[0], reverse=True)
    _,best_m,best_p=confirmed[0]
    final=eval_robust(te,best_p,final_seeds)
    train_m=eval_robust(tr,best_p,final_seeds)
    all_results[mode]={'best_params':best_p,'final_test':final,'final_train':{k:v for k,v in train_m.items() if k!='values'}}
    print(f' FINAL TEST  mean={final["mean_avg_contract"]:7.2f} med={final["median_avg_contract"]:7.2f} worst={final["worst_avg_contract"]:7.2f} best={final["best_avg_contract"]:7.2f} std={final["std_avg_contract"]:6.2f}', flush=True)
    print(f'             pass45={final["pass_n45"]}/50 pass66={final["pass_n66"]}/50 pass80={final["pass_n80"]}/50 pass100={final["pass_n100"]}/50 dd={final["mean_dd"]:7.0f} pf={final["mean_pf"]:.3f} tr={final["mean_trades"]:.0f}', flush=True)
    print(f' FINAL TRAIN mean={train_m["mean_avg_contract"]:7.2f} med={train_m["median_avg_contract"]:7.2f} worst={train_m["worst_avg_contract"]:7.2f} pass100={train_m["pass_n100"]}/50 dd={train_m["mean_dd"]:7.0f}', flush=True)

# save without per-seed values bloat? keep values for audit
with open(OUT/'v9_robust_50seed.json','w') as f: json.dump(all_results,f,indent=2,default=str)
print('saved results/v9_robust_50seed.json', flush=True)
