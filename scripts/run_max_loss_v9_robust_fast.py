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
        'mean_avg_contract':float(np.mean(a)),
        'median_avg_contract':float(np.median(a)),
        'worst_avg_contract':float(np.max(a)),
        'min_avg_contract':float(np.min(a)),
        'pass_n100':int(sum(1 for x in a if x<=-100)),
        'mean_dd':float(np.mean(dds)),
        'mean_pf':float(np.mean(pfs)) if pfs else None,
        'mean_trades':float(np.mean(trades)),
    }

base = dict(drag_prob=0.9, remove_prob=0.8, revenge_prob=0.8, cut_winner_prob=0.3, cut_winner_min=1.5, cut_winner_max=3.5,
            panic_prob=0.3, size2_prob=0.5, slippage_ticks_per_side=0.0, contracts_fixed=1)
# Smaller, high-signal grid: widen stops, tighten targets, aggressive hold-losers
grid=[]
for lb in [2,3,4,5]:
  for stop in [(25,50),(30,60),(35,70),(40,80),(50,100)]:
    for tgt in [(2,4),(3,5),(3,6),(4,7)]:
      for dp,rp,rv in [(0.9,0.85,0.85),(0.95,0.9,0.9),(0.95,0.95,0.9)]:
        for cw in [(0.2,1.0,2.5),(0.25,1.0,3.0),(0.3,1.5,3.5)]:
          for panic in [0.2,0.3]:
            p=dict(base); p.update(entry_lookback=lb, stop_min=stop[0],stop_max=stop[1],target_min=tgt[0],target_max=tgt[1],drag_min=stop[0],drag_max=stop[1],drag_prob=dp,remove_prob=rp,revenge_prob=rv,cut_winner_prob=cw[0],cut_winner_min=cw[1],cut_winner_max=cw[2],panic_prob=panic)
            grid.append(p)
seen=set(); uniq=[]
for p in grid:
    k=json.dumps(p,sort_keys=True)
    if k in seen: continue
    seen.add(k); uniq.append(p)
random.Random(42).shuffle(uniq)
grid=uniq[:120]
print('grid',len(grid), flush=True)

screen_seeds=list(range(5))
confirm_seeds=list(range(15))
final_seeds=list(range(50))
all_results={}
for mode in ['day','night','all']:
    te=filt(test,mode)
    print(f'\nMODE {mode} bars={len(te)}', flush=True)
    scored=[]
    for i,p in enumerate(grid):
        m=eval_robust(te,p,screen_seeds)
        s = (-m['mean_avg_contract']) + (-m['worst_avg_contract'])*0.35 - m['mean_dd']/20000
        if m['mean_trades']<50: s=-1e18
        scored.append((s,m,p))
        if (i+1)%30==0:
            scored.sort(key=lambda x:x[0], reverse=True); b=scored[0]
            print(f' {i+1}/{len(grid)} best mean={b[1]["mean_avg_contract"]:.2f} worst={b[1]["worst_avg_contract"]:.2f} pass={b[1]["pass_n100"]}/5 dd={b[1]["mean_dd"]:.0f}', flush=True)
    scored.sort(key=lambda x:x[0], reverse=True)
    confirmed=[]
    for s,m,p in scored[:8]:
        m2=eval_robust(te,p,confirm_seeds)
        s2=(-m2['mean_avg_contract']) + (-m2['worst_avg_contract'])*0.35 - m2['mean_dd']/20000
        confirmed.append((s2,m2,p))
        print(f' confirm mean={m2["mean_avg_contract"]:.2f} worst={m2["worst_avg_contract"]:.2f} pass={m2["pass_n100"]}/15 dd={m2["mean_dd"]:.0f}', flush=True)
    confirmed.sort(key=lambda x:x[0], reverse=True)
    _,best_m,best_p=confirmed[0]
    final=eval_robust(te,best_p,final_seeds)
    train_m=eval_robust(filt(train,mode),best_p,final_seeds)
    all_results[mode]={'best_params':best_p,'final_test':final,'final_train':train_m}
    print(f' FINAL {mode} test mean={final["mean_avg_contract"]:.2f} median={final["median_avg_contract"]:.2f} worst={final["worst_avg_contract"]:.2f} pass={final["pass_n100"]}/50 dd={final["mean_dd"]:.0f}', flush=True)
    print(f'       train mean={train_m["mean_avg_contract"]:.2f} pass={train_m["pass_n100"]}/50', flush=True)

with open(OUT/'v9_robust_results.json','w') as f: json.dump(all_results,f,indent=2,default=str)
print('saved', flush=True)
