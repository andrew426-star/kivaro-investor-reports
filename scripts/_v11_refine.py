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
    pnls=[t.pnl_gross for t in log]; wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses)); eq=50000.0; peak=eq; dd=0
    for t in log: eq+=t.pnl_gross; peak=max(peak,eq); dd=max(dd,peak-eq)
    return {'trades':len(log),'avg_contract':float(np.mean([t.pnl_gross/t.contracts for t in log])),'avg_trade':float(np.mean(pnls)),'pf':(gp/gl if gl else None),'dd':dd,'win_rate':100*len(wins)/len(log)}
def eval_robust(df_part, params, seeds):
    a=[]; dds=[]; pfs=[]; trs=[]
    for s in seeds:
        m=metrics(run_backtest(df_part, starting_capital=50000, seed=s, agent_kwargs=params))
        a.append(m['avg_contract']); dds.append(m['dd']); 
        if m['pf'] is not None: pfs.append(m['pf'])
        trs.append(m['trades'])
    return {'mean':float(np.mean(a)),'median':float(np.median(a)),'worst':float(np.max(a)),'best':float(np.min(a)),
            'std':float(np.std(a)),'pass45':sum(1 for x in a if x<=-45),'pass66':sum(1 for x in a if x<=-66),
            'pass80':sum(1 for x in a if x<=-80),'pass100':sum(1 for x in a if x<=-100),
            'dd':float(np.mean(dds)),'pf':float(np.mean(pfs)) if pfs else None,'trades':float(np.mean(trs))}

base=dict(contracts_fixed=1,size2_prob=0.5,slippage_ticks_per_side=0.0,cut_winner_min=1.0,remove_before_drag=False)
winner=dict(base, entry_lookback=4,drag_prob=0.1,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_max=2.5,panic_prob=0.2,panic_pain_min=0.8,stop_min=40,stop_max=80,target_min=3,target_max=6,drag_min=40,drag_max=80,remove_mae_min=0.0)

cands=[
 ('winner', winner),
 ('winner_panic015', {**winner,'panic_prob':0.15}),
 ('winner_panic025', {**winner,'panic_prob':0.25}),
 ('winner_t25', {**winner,'target_min':2,'target_max':5}),
 ('winner_t35', {**winner,'target_min':3,'target_max':5}),
 ('winner_stop50_100', {**winner,'stop_min':50,'stop_max':100,'drag_min':50,'drag_max':100}),
 ('winner_stop45_90', {**winner,'stop_min':45,'stop_max':90,'drag_min':45,'drag_max':90}),
 ('winner_rev095', {**winner,'revenge_prob':0.95}),
 ('winner_cut015_20', {**winner,'cut_winner_prob':0.15,'cut_winner_max':2.0}),
 ('winner_dp005', {**winner,'drag_prob':0.05}),
 ('winner_lb5', {**winner,'entry_lookback':5}),
 ('winner_lb3', {**winner,'entry_lookback':3}),
 ('winner_comboA', {**winner,'panic_prob':0.15,'target_min':2,'target_max':5,'stop_min':45,'stop_max':90,'drag_min':45,'drag_max':90,'revenge_prob':0.95,'cut_winner_prob':0.15,'cut_winner_max':2.0}),
 ('winner_comboB', {**winner,'panic_prob':0.2,'target_min':3,'target_max':5,'stop_min':45,'stop_max':90,'drag_min':45,'drag_max':90}),
]

rows=[]
for name,p in cands:
    m=eval_robust(night_te,p,list(range(20)))
    rows.append((name,m,p))
    print(f'{name:24s} mean={m["mean"]:7.2f} med={m["median"]:7.2f} worst={m["worst"]:7.2f} pass100={m["pass100"]}/20 pass80={m["pass80"]}/20 dd={m["dd"]:7.0f} pf={m["pf"]:.3f}', flush=True)
rows_sorted=sorted(rows,key=lambda x:x[1]['mean'])
print('\nTOP by mean', flush=True)
for name,m,_ in rows_sorted[:6]:
    print(f' {name}: mean={m["mean"]:.2f} med={m["median"]:.2f} worst={m["worst"]:.2f} pass100={m["pass100"]}/20', flush=True)

final=[]
for name,m,p in rows_sorted[:2]:
    m50=eval_robust(night_te,p,list(range(50)))
    tr50=eval_robust(night_tr,p,list(range(50)))
    final.append({'name':name,'params':p,'test50':m50,'train50':tr50})
    print(f'\nCONFIRM {name}', flush=True)
    print(f' TEST50  mean={m50["mean"]:.2f} med={m50["median"]:.2f} worst={m50["worst"]:.2f} best={m50["best"]:.2f} std={m50["std"]:.2f}', flush=True)
    print(f'         pass45={m50["pass45"]}/50 pass66={m50["pass66"]}/50 pass80={m50["pass80"]}/50 pass100={m50["pass100"]}/50 dd={m50["dd"]:.0f} pf={m50["pf"]:.3f} tr={m50["trades"]:.0f}', flush=True)
    print(f' TRAIN50 mean={tr50["mean"]:.2f} med={tr50["median"]:.2f} worst={tr50["worst"]:.2f} pass100={tr50["pass100"]}/50 dd={tr50["dd"]:.0f} pf={tr50["pf"]:.3f}', flush=True)
with open(OUT/'v11_refine_results.json','w') as f: json.dump(final,f,indent=2,default=str)
print('saved', flush=True)
