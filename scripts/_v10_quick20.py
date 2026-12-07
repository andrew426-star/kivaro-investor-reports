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
test=df[(df['timestamp']>='2026-04-27')&(df['timestamp']<='2026-10-26')].copy()
night_te=test[test['session']=='night'].copy()
def metrics(r):
    log=r['trade_log']
    pnls=[t.pnl_gross for t in log]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log: eq+=t.pnl_gross; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {'avg_contract':float(np.mean([t.pnl_gross/t.contracts for t in log])),'dd':dd,'pf':(gp/gl if gl else None),'trades':len(log),'win':100*len(wins)/len(log)}
def eval_robust(df_part, params, seeds):
    a=[]; dds=[]; pfs=[]; trs=[]
    for s in seeds:
        m=metrics(run_backtest(df_part, starting_capital=50000, seed=s, agent_kwargs=params))
        a.append(m['avg_contract']); dds.append(m['dd']); pfs.append(m['pf'] or 0); trs.append(m['trades'])
    return {'mean':float(np.mean(a)),'median':float(np.median(a)),'worst':float(np.max(a)),'best':float(np.min(a)),
            'std':float(np.std(a)),'pass45':sum(1 for x in a if x<=-45),'pass66':sum(1 for x in a if x<=-66),
            'pass80':sum(1 for x in a if x<=-80),'pass100':sum(1 for x in a if x<=-100),
            'dd':float(np.mean(dds)),'pf':float(np.mean(pfs)),'trades':float(np.mean(trs)),'n':len(a)}
base=dict(contracts_fixed=1,size2_prob=0.5,slippage_ticks_per_side=0.0,cut_winner_min=1.0)
cands=[
 ("v8_night_base", dict(base, entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,remove_mae_min=5.0)),
 ("panic0.2", dict(base, entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_max=3.5,panic_prob=0.2,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,remove_mae_min=5.0)),
 ("panic0.15_tight", dict(base, entry_lookback=4,drag_prob=0.9,remove_prob=0.85,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_max=2.5,panic_prob=0.15,stop_min=35,stop_max=70,target_min=3,target_max=6,drag_min=20,drag_max=40,remove_mae_min=2.0)),
 ("combo_rm_wide", dict(base, entry_lookback=4,drag_prob=0.5,remove_prob=0.92,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.15,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,remove_mae_min=0.0)),
]
res=[]
for name,p in cands:
    m=eval_robust(night_te,p,list(range(20)))
    res.append({'name':name,'params':p,'test20':m})
    print(name, flush=True)
    print(f'  mean={m["mean"]:.2f} med={m["median"]:.2f} worst={m["worst"]:.2f} best={m["best"]:.2f} std={m["std"]:.2f}', flush=True)
    print(f'  pass45={m["pass45"]}/20 pass66={m["pass66"]}/20 pass80={m["pass80"]}/20 pass100={m["pass100"]}/20 dd={m["dd"]:.0f} pf={m["pf"]:.3f} tr={m["trades"]:.0f}', flush=True)
with open(OUT/'v10_quick20.json','w') as f: json.dump(res,f,indent=2,default=str)
print('saved',flush=True)
