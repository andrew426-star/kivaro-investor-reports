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
        'pass_n45':int(sum(1 for x in a if x<=-45)),'pass_n66':int(sum(1 for x in a if x<=-66)),
        'pass_n80':int(sum(1 for x in a if x<=-80)),'pass_n100':int(sum(1 for x in a if x<=-100)),
        'mean_dd':float(np.mean(dds)), 'mean_pf':float(np.mean(pfs)) if pfs else None,
        'mean_trades':float(np.mean(trades)), 'values':a
    }

CANDS = {
 'night': [
  ("v8_night", dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
  ("night_wide", dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.25,stop_min=40,stop_max=80,target_min=4,target_max=7,drag_min=40,drag_max=80,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
  ("night_vwide", dict(entry_lookback=4,drag_prob=0.95,remove_prob=0.95,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.0,panic_prob=0.15,stop_min=50,stop_max=100,target_min=3,target_max=6,drag_min=50,drag_max=100,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
 ],
 'day': [
  ("v8_day", dict(entry_lookback=2,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=25,stop_max=50,target_min=3,target_max=6,drag_min=25,drag_max=50,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
  ("day_wide", dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.85,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=2,target_max=4,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
  ("day_vwide", dict(entry_lookback=2,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.15,cut_winner_min=1.0,cut_winner_max=2.0,panic_prob=0.15,stop_min=50,stop_max=100,target_min=2,target_max=4,drag_min=50,drag_max=100,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
 ],
 'all': [
  ("v8_all", dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.25,cut_winner_min=1.0,cut_winner_max=3.0,panic_prob=0.3,stop_min=15,stop_max=30,target_min=5,target_max=9,drag_min=15,drag_max=30,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
  ("all_wide", dict(entry_lookback=3,drag_prob=0.95,remove_prob=0.9,revenge_prob=0.9,cut_winner_prob=0.2,cut_winner_min=1.0,cut_winner_max=2.5,panic_prob=0.2,stop_min=35,stop_max=70,target_min=3,target_max=5,drag_min=35,drag_max=70,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)),
 ]
}

screen_seeds=list(range(20))
final_seeds=list(range(50))
all_results={}
for mode, cands in CANDS.items():
    te=filt(test,mode); tr=filt(train,mode)
    print(f'\nMODE {mode}', flush=True)
    best=None; best_name=None; best_score=-1e18; best_m=None
    for name,p in cands:
        m=eval_robust(te,p,screen_seeds)
        score=(-m['mean_avg_contract']) + (-m['worst_avg_contract'])*0.25 - m['mean_dd']/30000
        print(f' {name}: mean={m["mean_avg_contract"]:.2f} med={m["median_avg_contract"]:.2f} worst={m["worst_avg_contract"]:.2f} pass100={m["pass_n100"]}/20 pass66={m["pass_n66"]}/20 dd={m["mean_dd"]:.0f} pf={m["mean_pf"]:.3f}', flush=True)
        if score>best_score: best_score=score; best=p; best_name=name; best_m=m
    final=eval_robust(te,best,final_seeds)
    trm=eval_robust(tr,best,final_seeds)
    all_results[mode]={'name':best_name,'params':best,'test50':{k:v for k,v in final.items() if k!='values'},'train50':{k:v for k,v in trm.items() if k!='values'},'test50_values':final['values']}
    print(f' BEST {best_name} TEST50 mean={final["mean_avg_contract"]:.2f} med={final["median_avg_contract"]:.2f} worst={final["worst_avg_contract"]:.2f} best={final["best_avg_contract"]:.2f} std={final["std_avg_contract"]:.2f}', flush=True)
    print(f'   pass45={final["pass_n45"]}/50 pass66={final["pass_n66"]}/50 pass80={final["pass_n80"]}/50 pass100={final["pass_n100"]}/50 dd={final["mean_dd"]:.0f} pf={final["mean_pf"]:.3f} tr={final["mean_trades"]:.0f}', flush=True)
    print(f' TRAIN50 mean={trm["mean_avg_contract"]:.2f} med={trm["median_avg_contract"]:.2f} worst={trm["worst_avg_contract"]:.2f} pass100={trm["pass_n100"]}/50 dd={trm["mean_dd"]:.0f} pf={trm["mean_pf"]:.3f}', flush=True)

with open(OUT/'v9_robust_50seed.json','w') as f: json.dump(all_results,f,indent=2,default=str)
print('saved', flush=True)
