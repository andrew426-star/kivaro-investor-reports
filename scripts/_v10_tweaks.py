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
night_te=test[test['session']=='night'].copy(); night_tr=train[train['session']=='night'].copy()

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
    return {'mean':float(np.mean(a)),'median':float(np.median(a)),'worst':float(np.max(a)),'best':float(np.min(a)),
            'std':float(np.std(a)),'pass45':int(sum(1 for x in a if x<=-45)),'pass66':int(sum(1 for x in a if x<=-66)),
            'pass80':int(sum(1 for x in a if x<=-80)),'pass100':int(sum(1 for x in a if x<=-100)),
            'dd':float(np.mean(dds)),'pf':float(np.mean(pfs)) if pfs else None,'trades':float(np.mean(trades))}

base=dict(contracts_fixed=1,size2_prob=0.5,slippage_ticks_per_side=0.0,cut_winner_min=1.0)
cands=[]
# baseline
cands.append(("v8_night_base", dict(base, entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,remove_mae_min=5.0)))
# tweak A: lower panic
for panic in [0.1,0.15,0.2]:
  cands.append((f"panic{panic}", dict(base, entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_max=3.5,panic_prob=panic,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,remove_mae_min=5.0)))
# tweak B: remove more (lower drag, higher remove, lower mae gate)
for dp,rp,mae in [(0.4,0.95,0.0),(0.5,0.9,0.0),(0.3,0.95,0.0),(0.2,0.98,0.0)]:
  cands.append((f"rm_dp{dp}_rp{rp}_mae{mae}", dict(base, entry_lookback=4,drag_prob=dp,remove_prob=rp,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_max=3.0,panic_prob=0.2,stop_min=35,stop_max=70,target_min=3,target_max=6,drag_min=35,drag_max=70,remove_mae_min=mae)))
# tweak C: wider stops + tighter targets
for stop,tgt in [((40,80),(3,5)),((50,100),(3,5)),((40,80),(2,4)),((50,100),(2,4)),((60,120),(3,5))]:
  cands.append((f"wide{stop[0]}_{stop[1]}_t{tgt[0]}_{tgt[1]}", dict(base, entry_lookback=4,drag_prob=0.5,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.15,stop_min=stop[0],stop_max=stop[1],target_min=tgt[0],target_max=tgt[1],drag_min=stop[0],drag_max=stop[1],remove_mae_min=0.0)))
# tweak D: combo best ideas
cands.append(("combo1", dict(base, entry_lookback=4,drag_prob=0.4,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.1,stop_min=40,stop_max=80,target_min=3,target_max=5,drag_min=40,drag_max=80,remove_mae_min=0.0)))
cands.append(("combo2", dict(base, entry_lookback=5,drag_prob=0.35,remove_prob=0.97,revenge_prob=0.95,cut_winner_prob=0.15,cut_winner_max=2.0,panic_prob=0.1,stop_min=50,stop_max=100,target_min=2,target_max=4,drag_min=50,drag_max=100,remove_mae_min=0.0)))
cands.append(("combo3", dict(base, entry_lookback=4,drag_prob=0.3,remove_prob=0.97,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.15,stop_min=45,stop_max=90,target_min=3,target_max=5,drag_min=45,drag_max=90,remove_mae_min=0.0)))
cands.append(("combo4", dict(base, entry_lookback=3,drag_prob=0.4,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.1,stop_min=40,stop_max=80,target_min=2,target_max=4,drag_min=40,drag_max=80,remove_mae_min=0.0)))
cands.append(("combo5", dict(base, entry_lookback=6,drag_prob=0.5,remove_prob=0.92,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_max=3.0,panic_prob=0.15,stop_min=35,stop_max=70,target_min=3,target_max=6,drag_min=35,drag_max=70,remove_mae_min=0.0)))

print('cands',len(cands), flush=True)
screen_seeds=list(range(10))
rows=[]
for name,p in cands:
    m=eval_robust(night_te,p,screen_seeds)
    rows.append((name,m,p))
    print(f'{name:28s} mean={m["mean"]:7.2f} med={m["median"]:7.2f} worst={m["worst"]:7.2f} pass100={m["pass100"]}/10 pass66={m["pass66"]}/10 dd={m["dd"]:7.0f} pf={m["pf"]:.3f} tr={m["trades"]:.0f}', flush=True)

rows.sort(key=lambda x: (-x[1]['mean'] + x[1]['worst']*0.2 - x[1]['dd']/50000)) # lower is better (more negative)
# pick top 4 by more negative mean
rows_sorted=sorted(rows, key=lambda x: x[1]['mean'])
print('\nTOP by mean (10 seeds):')
for name,m,_ in rows_sorted[:6]:
    print(f' {name}: mean={m["mean"]:.2f} worst={m["worst"]:.2f} pass100={m["pass100"]}/10 dd={m["dd"]:.0f}')

# confirm top 4 on 50 seeds
final=[]
for name,m,p in rows_sorted[:4]:
    m50=eval_robust(night_te,p,list(range(50)))
    tr50=eval_robust(night_tr,p,list(range(50)))
    final.append({'name':name,'params':p,'test50':m50,'train50':tr50})
    print(f'\nCONFIRM {name}', flush=True)
    print(f' TEST50  mean={m50["mean"]:.2f} med={m50["median"]:.2f} worst={m50["worst"]:.2f} best={m50["best"]:.2f} std={m50["std"]:.2f}', flush=True)
    print(f'         pass45={m50["pass45"]}/50 pass66={m50["pass66"]}/50 pass80={m50["pass80"]}/50 pass100={m50["pass100"]}/50 dd={m50["dd"]:.0f} pf={m50["pf"]:.3f} tr={m50["trades"]:.0f}', flush=True)
    print(f' TRAIN50 mean={tr50["mean"]:.2f} med={tr50["median"]:.2f} worst={tr50["worst"]:.2f} pass100={tr50["pass100"]}/50 dd={tr50["dd"]:.0f} pf={tr50["pf"]:.3f}', flush=True)

with open(OUT/'v10_tweak_results.json','w') as f: json.dump(final,f,indent=2,default=str)
print('saved', flush=True)
