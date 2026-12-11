import json, sys
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
import pandas as pd, pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest

t=pq.read_table('data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
df=resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
print('bars',len(df), df['timestamp'].min(), df['timestamp'].max())
train=df[(df['timestamp']>='2023-10-27')&(df['timestamp']<='2025-04-27')].copy()
test=df[(df['timestamp']>='2026-04-27')&(df['timestamp']<='2026-10-26')].copy()
print('train',len(train),'test',len(test))
Path('results').mkdir(exist_ok=True)

V6=dict(entry_lookback=4,drag_prob=0.85,remove_prob=0.7,revenge_prob=0.75,cut_winner_prob=0.4,cut_winner_min=1.5,cut_winner_max=4.0,panic_prob=0.5,stop_min=30,stop_max=55,target_min=4,target_max=8,drag_min=25,drag_max=50,contracts_fixed=6,size2_prob=0.5,slippage_ticks_per_side=0.0)
V7=dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=15,stop_max=30,target_min=5,target_max=9,size2_prob=0.5,drag_min=15,drag_max=30,slippage_ticks_per_side=0.0)

def summarize(version, period, bars, r):
    s=r['stats']; log=r['trade_log']
    pnls=[t.pnl_gross for t in log]
    wins=[p for p in pnls if p>0]; losses=[p for p in pnls if p<0]
    gp=sum(wins); gl=abs(sum(losses))
    eq=50000.0; peak_eq=eq; valley_eq=eq; dd=0.0; peak_t=None; valley_t=None
    for t in log:
        eq+=t.pnl_gross
        if eq>peak_eq: peak_eq=eq; peak_t=str(t.exit_time)
        d=peak_eq-eq
        if d>dd: dd=d; valley_eq=eq; valley_t=str(t.exit_time)
    day=[t for t in log if t.session=='day']; night=[t for t in log if t.session=='night']
    contracts_sum=sum(t.contracts for t in log)
    ppc=sum(t.pnl_gross/t.contracts for t in log)/len(log) if log else 0
    return {
        'version':version,'period':period,'bars':len(bars),'trades':len(log),
        'avg_trade_pnl_gross_no_comm_no_slip': (sum(pnls)/len(pnls) if pnls else 0),
        'avg_trade_pnl_per_contract_gross_no_comm_no_slip': ppc,
        'total_pnl_gross_no_comm_no_slip': sum(pnls),
        'profit_factor_gross_no_comm_no_slip': (gp/gl if gl else None),
        'max_peak_to_valley_drawdown': dd,
        'peak_equity': peak_eq,'valley_equity': valley_eq,'peak_time':peak_t,'valley_time':valley_t,
        'ending_equity': 50000+sum(pnls),'win_rate': (len(wins)/len(pnls)*100 if pnls else 0),
        'avg_win_gross': (sum(wins)/len(wins) if wins else 0),
        'avg_loss_gross': (sum(losses)/len(losses) if losses else 0),
        'total_commission_engine_reported': s.get('total_commission'),
        'total_slippage_engine_reported': s.get('total_slippage'),
        'day_trades':len(day),'night_trades':len(night),
        'day_avg_pnl_gross': (sum(t.pnl_gross for t in day)/len(day) if day else 0),
        'night_avg_pnl_gross': (sum(t.pnl_gross for t in night)/len(night) if night else 0),
        'contracts_mean': (contracts_sum/len(log) if log else 0),
    }

rows=[]
for ver,params in [('v6',V6),('v7',V7)]:
    for period,part in [('train',train),('test',test)]:
        print('running',ver,period)
        r=run_backtest(part, starting_capital=50000, seed=42, agent_kwargs=params)
        row=summarize(ver,period,part,r)
        rows.append(row)
        print(row['version'],row['period'],'avg/trade',row['avg_trade_pnl_gross_no_comm_no_slip'],'avg/contract',row['avg_trade_pnl_per_contract_gross_no_comm_no_slip'],'trades',row['trades'],'PF',row['profit_factor_gross_no_comm_no_slip'],'DD',row['max_peak_to_valley_drawdown'])
        log=r['trade_log']
        pd.DataFrame([{ 
            'entry_time':t.entry_time,'exit_time':t.exit_time,'side':t.side,'contracts':t.contracts,'session':t.session,
            'entry_price':t.entry_price,'exit_price':t.exit_price,'pnl_gross':t.pnl_gross,'commission':t.commission,'slippage':t.slippage,'pnl_net':t.pnl_net,'exit_reason':t.exit_reason,'mistake_type':t.mistake_type
        } for t in log]).to_csv(f'results/trade_log_max_loss_{ver}_{period}_cleanroll.csv', index=False)
        pd.DataFrame(r['equity_curve']).to_csv(f'results/equity_curve_max_loss_{ver}_{period}_cleanroll.csv', index=False)

with open('results/v6_v7_cleanroll_no_comm_no_slip.json','w') as f: json.dump(rows,f,indent=2,default=str)
print('saved')
