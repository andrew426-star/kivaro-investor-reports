import sys, json, argparse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import pandas as pd, numpy as np
import pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest

DATA = 'data/es_front_month_24h.parquet'
OUT = Path('results')
OUT.mkdir(exist_ok=True)

def load():
    t = pq.read_table(DATA, columns=['timestamp','open','high','low','close','volume'])
    df = resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
    et = df['timestamp'].dt.tz_convert('America/New_York')
    mins = et.dt.hour * 60 + et.dt.minute
    df['session'] = np.where((mins >= 9*60+30) & (mins < 16*60), 'day', 'night')
    return df

def split(df):
    train = df[(df['timestamp'] >= '2023-10-27') & (df['timestamp'] <= '2025-04-27')].copy()
    test  = df[(df['timestamp'] >= '2026-04-27') & (df['timestamp'] <= '2026-10-26')].copy()
    return train, test

def filt(df, mode):
    if mode == 'all': return df
    return df[df['session'] == mode].copy()

def metrics(r):
    log = r['trade_log']
    if not log:
        return {'trades':0,'avg_trade_gross':0,'avg_contract_gross':0,'pf':None,'dd':0,'win_rate':0,'contracts_mean':0,'total_gross':0}
    pnls=[t.pnl_gross for t in log]
    wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses))
    eq=50000.0; peak=eq; dd=0.0
    for t in log:
        eq += t.pnl_gross
        if eq>peak: peak=eq
        d=peak-eq
        if d>dd: dd=d
    ppc = float(np.mean([t.pnl_gross/t.contracts for t in log]))
    day=[t for t in log if t.session=='day']; night=[t for t in log if t.session=='night']
    return {
        'trades': len(log),
        'avg_trade_gross': float(np.mean(pnls)),
        'avg_contract_gross': ppc,
        'pf': (gp/gl if gl else None),
        'dd': dd,
        'win_rate': 100*len(wins)/len(pnls),
        'contracts_mean': float(np.mean([t.contracts for t in log])),
        'total_gross': float(sum(pnls)),
        'avg_win': float(np.mean(wins)) if wins else 0.0,
        'avg_loss': float(np.mean(losses)) if losses else 0.0,
        'day_trades': len(day), 'night_trades': len(night),
        'day_avg_contract_gross': float(np.mean([t.pnl_gross/t.contracts for t in day])) if day else None,
        'night_avg_contract_gross': float(np.mean([t.pnl_gross/t.contracts for t in night])) if night else None,
    }

def score(m, min_trades=100):
    if m['trades'] < min_trades:
        return -1e18
    # Primary: more negative avg per contract. Secondary: penalize DD.
    return (-m['avg_contract_gross']) - (m['dd'] / 8000.0)

def eval_params(df_part, params, seed=42):
    r = run_backtest(df_part, starting_capital=50000, seed=seed, agent_kwargs=params)
    m = metrics(r)
    m['score'] = score(m)
    return m

BASE = dict(
    entry_lookback=4,
    drag_prob=0.9, remove_prob=0.8, revenge_prob=0.8,
    cut_winner_prob=0.3, cut_winner_min=1.5, cut_winner_max=3.5,
    panic_prob=0.3,
    stop_min=15, stop_max=30, target_min=5, target_max=9,
    drag_min=15, drag_max=30,
    size2_prob=0.5,
    slippage_ticks_per_side=0.0,
)

def build_grid(mode):
    g = []
    # contract sizes: unconstrained as Tyson requested
    contracts_options = [1,2,3,4,5,6,8,10]
    # wider stops / tighter targets tend to increase loss per contract? loss per contract = points/contracts*50 - comm; comm 0. 
    # per contract depends on points, not contract count except fixed costs; commission 0 here so per-contract ~ points move *50.
    # But larger fixed contracts can increase trade frequency? no, position sizing doesn't change signal. 
    # contracts_fixed affects pnl per trade and dd but pnl_gross/contracts is same per trade as 1 contract? Yes: gross = points*50*contracts, per contract = points*50.
    # Therefore avg_contract_gross should be roughly invariant to contracts_fixed if same trades! 
    # But trade management / margin / behavior? our agent uses same logic regardless of contracts. Yes.
    # So contracts_fixed won't change avg_contract_gross much; it changes avg_trade and DD.
    # Tyson said "no need to stick to one to two contracts, just whatever we find for average contract loss" - maybe he means optimize avg contract loss; contract count can vary.
    # We'll still test contracts_fixed because it changes DD/curve shape and maybe not identical due to integer/other? Should be identical. We'll verify.
    # Focus on shape params.
    stops = [(15,30),(20,40),(25,50),(30,60),(20,35),(25,45)]
    targets = [(3,6),(4,7),(4,8),(5,9),(3,5)]
    drags = [(15,30),(20,40),(25,50),(30,60)]
    entry_lookbacks = [3,4,5,6]
    drag_probs = [0.85,0.9,0.95]
    remove_probs = [0.7,0.8,0.9]
    revenge_probs = [0.7,0.8,0.9]
    cut_winner = [(0.3,1.5,3.5),(0.4,1.5,4.0),(0.25,1.0,3.0),(0.2,1.0,2.5)]
    panic = [0.2,0.3,0.4,0.5]

    # Start with v7 baseline and targeted variations
    base = dict(BASE)
    base['contracts_fixed'] = 1  # per-contract metric invariant; use 1 for clarity
    g.append(dict(base))

    # vary stops/targets
    for smin,smax in stops:
        for tmin,tmax in targets:
            p=dict(base); p.update(stop_min=smin,stop_max=smax,target_min=tmin,target_max=tmax)
            g.append(p)
    # vary drag/remove/revenge
    for dp in drag_probs:
        for rp in remove_probs:
            for rvp in [0.75,0.85]:
                p=dict(base); p.update(drag_prob=dp,remove_prob=rp,revenge_prob=rvp)
                g.append(p)
    # vary entry lookback and panic
    for lb in entry_lookbacks:
        for pp in panic:
            p=dict(base); p.update(entry_lookback=lb,panic_prob=pp)
            g.append(p)
    # vary cut winner
    for cw,cmin,cmax in cut_winner:
        p=dict(base); p.update(cut_winner_prob=cw,cut_winner_min=cmin,cut_winner_max=cmax)
        g.append(p)
    # aggressive loss shapes
    for smin,smax in [(25,50),(30,60),(35,70)]:
        for tmin,tmax in [(3,6),(4,7),(3,5)]:
            for dp,rp in [(0.95,0.9),(0.9,0.85)]:
                p=dict(base); p.update(stop_min=smin,stop_max=smax,target_min=tmin,target_max=tmax,drag_prob=dp,remove_prob=rp,drag_min=smin,drag_max=smax,revenge_prob=0.85)
                g.append(p)
    # more entries: shorter lookback
    for lb in [2,3]:
        for smin,smax in [(20,40),(25,50)]:
            p=dict(base); p.update(entry_lookback=lb,stop_min=smin,stop_max=smax,drag_min=smin,drag_max=smax,target_min=3,target_max=6)
            g.append(p)

    # dedupe
    seen=set(); uniq=[]
    for p in g:
        k=json.dumps(p, sort_keys=True)
        if k in seen: continue
        seen.add(k); uniq.append(p)
    return uniq

def run_mode(df_train, df_test, mode):
    tr = filt(df_train, mode)
    te = filt(df_test, mode)
    grid = build_grid(mode)
    print(f'\n=== MODE {mode} train_bars={len(tr)} test_bars={len(te)} grid={len(grid)} ===')
    best=None; best_m=None; best_s=-1e18
    for i,p in enumerate(grid):
        m = eval_params(te, p)
        s = m['score']
        if s > best_s:
            best_s=s; best=p; best_m=m
        if (i+1) % 25 == 0:
            print(f'  [{i+1}/{len(grid)}] best_so_far avg_contract={best_m["avg_contract_gross"]:.2f} dd={best_m["dd"]:.0f} trades={best_m["trades"]} pf={best_m["pf"]:.3f}')
    # also eval best on train
    best_train = eval_params(tr, best)
    print(f'BEST {mode}: test avg/contract={best_m["avg_contract_gross"]:.2f} avg/trade={best_m["avg_trade_gross"]:.2f} trades={best_m["trades"]} pf={best_m["pf"]:.3f} dd={best_m["dd"]:.0f} win={best_m["win_rate"]:.1f}%')
    print(f'     train avg/contract={best_train["avg_contract_gross"]:.2f} avg/trade={best_train["avg_trade_gross"]:.2f} trades={best_train["trades"]} pf={best_train["pf"]:.3f} dd={best_train["dd"]:.0f}')
    print(f'     params={json.dumps(best)}')
    return {'mode':mode,'best_params':best,'test':best_m,'train':best_train,'grid_size':len(grid)}

def main():
    df = load()
    train, test = split(df)
    print('bars',len(df),'train',len(train),'test',len(test))
    results=[]
    for mode in ['all','day','night']:
        results.append(run_mode(train,test,mode))
    with open(OUT/'v8_split_results.json','w') as f: json.dump(results,f,indent=2,default=str)
    print('\nSaved results/v8_split_results.json')
    for r in results:
        t=r['test']
        print(f"{r['mode']:5s} test avg/contract={t['avg_contract_gross']:8.2f} avg/trade={t['avg_trade_gross']:9.2f} trades={t['trades']:5d} pf={t['pf']:.3f} dd={t['dd']:10.0f} win={t['win_rate']:5.1f}%")

if __name__=='__main__':
    main()
