import time, sys
from pathlib import Path
sys.path.insert(0, str(Path('.').resolve()))
import pandas as pd, numpy as np, pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest
t=pq.read_table('data/es_front_month_24h.parquet', columns=['timestamp','open','high','low','close','volume'])
df=resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))
et=df['timestamp'].dt.tz_convert('America/New_York'); mins=et.dt.hour*60+et.dt.minute
df['session']=np.where((mins>=9*60+30)&(mins<16*60),'day','night')
test=df[(df['timestamp']>='2026-04-27')&(df['timestamp']<='2026-10-26')].copy()
night=test[test['session']=='night'].copy()
params=dict(entry_lookback=4,drag_prob=0.9,remove_prob=0.8,revenge_prob=0.8,cut_winner_prob=0.3,cut_winner_min=1.5,cut_winner_max=3.5,panic_prob=0.3,stop_min=30,stop_max=60,target_min=5,target_max=9,drag_min=15,drag_max=30,size2_prob=0.5,slippage_ticks_per_side=0.0,contracts_fixed=1)
t0=time.time(); r=run_backtest(night, starting_capital=50000, seed=42, agent_kwargs=params); dt=time.time()-t0
print('night bars',len(night),'seconds',dt,'trades',len(r['trade_log']))
