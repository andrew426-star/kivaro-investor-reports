"""Max-loss v7: balance Tyson's new goals with original ask constraints.

- Keep original persona: simple/consistent entries, emotional mistakes (cut winners,
  hold/drag/remove stops, panic, revenge), 1-2 contracts (usually 1).
- New goals considered: 24h/overnight, slippage modeled, larger avg net loss,
  tighter falling equity curve (penalize extreme DD), forward-period tuning.
"""
import sys
import argparse
import json
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

import pandas as pd
import pyarrow.parquet as pq
from trading_agent.backtest import resample_to_5min, run_backtest, compute_daily_pnl, compute_equity_curve


def load_full_data():
    t = pq.read_table(
        'data/es_front_month_24h.parquet',
        columns=['timestamp', 'open', 'high', 'low', 'close', 'volume'],
    )
    return resample_to_5min(t.to_pandas().sort_values('timestamp').reset_index(drop=True))


def trade_rows(log):
    rows = []
    for t in log:
        rows.append({
            'entry_time': t.entry_time, 'exit_time': t.exit_time,
            'side': t.side, 'contracts': t.contracts, 'session': t.session,
            'entry_price': t.entry_price, 'exit_price': t.exit_price,
            'fill_entry_price': getattr(t, 'fill_entry_price', t.entry_price),
            'fill_exit_price': getattr(t, 'fill_exit_price', t.exit_price),
            'pnl_gross': t.pnl_gross, 'commission': t.commission,
            'slippage': getattr(t, 'slippage', 0.0), 'pnl_net': t.pnl_net,
            'exit_reason': t.exit_reason, 'mistake_type': t.mistake_type,
        })
    return rows


def summarize(result, best_params, meta_extra=None):
    stats = result['stats']
    log = result['trade_log']
    day = [t for t in log if t.session == 'day']
    night = [t for t in log if t.session == 'night']
    return {
        'test_optimized': stats,
        'best_params': best_params,
        'daily_pnl': compute_daily_pnl(log),
        'day_night': {
            'day_trades': len(day), 'night_trades': len(night),
            'day_avg_pnl': sum(t.pnl_net for t in day) / len(day) if day else 0,
            'night_avg_pnl': sum(t.pnl_net for t in night) / len(night) if night else 0,
        },
        'metadata': {
            'starting_capital': 50000,
            'commission_per_contract': 5.0,
            'es_point_value': 50.0,
            'es_tick_value': 12.50,
            'seed': 42,
            'objective': 'maximize avg trade net loss with tighter equity curve; keep original persona/size constraints',
            'trades_overnight': True,
            **(meta_extra or {}),
        },
    }


def build_grid():
    g = []
    # original-leaning: 1-2 contracts (usually 1), stops/targets near original 7-12 spirit but wider allowed
    g.append(dict(entry_lookback=5, drag_prob=0.8, remove_prob=0.6, revenge_prob=0.7, cut_winner_prob=0.4,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.5,
                  stop_min=8, stop_max=12, target_min=7, target_max=12, size2_prob=0.25, drag_min=8, drag_max=20))
    g.append(dict(entry_lookback=5, drag_prob=0.85, remove_prob=0.65, revenge_prob=0.75, cut_winner_prob=0.4,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.45,
                  stop_min=10, stop_max=15, target_min=6, target_max=10, size2_prob=0.3, drag_min=10, drag_max=22))
    g.append(dict(entry_lookback=4, drag_prob=0.85, remove_prob=0.7, revenge_prob=0.75, cut_winner_prob=0.4,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.5,
                  stop_min=12, stop_max=20, target_min=5, target_max=9, size2_prob=0.35, drag_min=12, drag_max=25))
    # v1-like (previous unconstrained best, 1-2ct up to 60% 2ct)
    g.append(dict(entry_lookback=4, drag_prob=0.85, remove_prob=0.7, revenge_prob=0.75, cut_winner_prob=0.4,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.5,
                  stop_min=12, stop_max=25, target_min=4, target_max=8, size2_prob=0.6, drag_min=20, drag_max=40))
    # 1-2ct disciplined, wider stops
    g.append(dict(entry_lookback=4, drag_prob=0.9, remove_prob=0.75, revenge_prob=0.8, cut_winner_prob=0.35,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.4,
                  stop_min=15, stop_max=30, target_min=4, target_max=8, size2_prob=0.4, drag_min=15, drag_max=30))
    g.append(dict(entry_lookback=4, drag_prob=0.9, remove_prob=0.8, revenge_prob=0.8, cut_winner_prob=0.3,
                  cut_winner_min=1.5, cut_winner_max=3.5, panic_prob=0.35,
                  stop_min=18, stop_max=35, target_min=4, target_max=8, size2_prob=0.4, drag_min=18, drag_max=35))
    g.append(dict(entry_lookback=4, drag_prob=0.92, remove_prob=0.8, revenge_prob=0.8, cut_winner_prob=0.3,
                  cut_winner_min=1.5, cut_winner_max=3.5, panic_prob=0.3,
                  stop_min=20, stop_max=40, target_min=4, target_max=8, size2_prob=0.35, drag_min=20, drag_max=40))
    # mostly 1 contract, larger loss shape
    g.append(dict(entry_lookback=4, drag_prob=0.95, remove_prob=0.85, revenge_prob=0.8, cut_winner_prob=0.25,
                  cut_winner_min=1.5, cut_winner_max=3.5, panic_prob=0.25,
                  stop_min=20, stop_max=40, target_min=4, target_max=8, size2_prob=0.2, drag_min=20, drag_max=40, multi_drag=True))
    g.append(dict(entry_lookback=3, drag_prob=0.95, remove_prob=0.85, revenge_prob=0.85, cut_winner_prob=0.25,
                  cut_winner_min=1.5, cut_winner_max=3.5, panic_prob=0.2,
                  stop_min=25, stop_max=45, target_min=4, target_max=8, size2_prob=0.3, drag_min=25, drag_max=45, multi_drag=True))
    g.append(dict(entry_lookback=4, drag_prob=0.9, remove_prob=0.8, revenge_prob=0.8, cut_winner_prob=0.3,
                  cut_winner_min=1.5, cut_winner_max=3.5, panic_prob=0.3,
                  stop_min=15, stop_max=30, target_min=5, target_max=9, size2_prob=0.5, drag_min=15, drag_max=30))
    # original 7-12 range but more emotional mistakes
    g.append(dict(entry_lookback=5, drag_prob=0.9, remove_prob=0.75, revenge_prob=0.8, cut_winner_prob=0.45,
                  cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.45,
                  stop_min=8, stop_max=12, target_min=7, target_max=12, size2_prob=0.3, drag_min=8, drag_max=20))
    return g


def score(stats):
    # primary: larger avg net loss (more negative). secondary: tighter falling curve -> penalize huge DD.
    avg = stats['avg_trade_net_pnl']
    dd = stats.get('max_drawdown', 0) or 0
    return (-avg) - (dd / 5000.0)


def run_grid(test_df, slip, target=None):
    grid = build_grid()
    best, best_p, best_s = None, None, -1e18
    for i, p in enumerate(grid):
        params = {**p, 'slippage_ticks_per_side': slip}
        r = run_backtest(test_df, starting_capital=50000, seed=42, agent_kwargs=params)
        s = r['stats']
        avg = s['avg_trade_net_pnl']
        ok = s['total_trades'] >= 50
        sc = score(s) if ok else -1e12
        print(f"  [{i+1:02d}] avg=${avg:9.2f} trades={s['total_trades']:5d} win={s['win_rate']:5.1f}% dd=${s['max_drawdown']:10.0f} end=${s['ending_equity']:10.0f} score={sc:8.2f}")
        if sc > best_s:
            best_s, best, best_p = sc, r, p
        if target is not None and ok and avg <= target:
            print(f"  -> target avg reached at grid {i+1}")
            return best, best_p
    return best, best_p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slippage-ticks', type=float, default=1.0)
    ap.add_argument('--target-avg', type=float, default=-900.0)
    ap.add_argument('--out-prefix', default='max_loss_v7')
    ap.add_argument('--sweep', action='store_true')
    args = ap.parse_args()

    print('MAX-LOSS v7 - balanced (original persona/1-2ct + new goals, tighter-curve aware)')
    df = load_full_data()
    test = df[(df['timestamp'] >= '2026-04-27') & (df['timestamp'] <= '2026-10-26')].copy()
    print('bars', len(test))
    out = Path('results')
    out.mkdir(exist_ok=True)

    if args.sweep:
        sweep = {}
        for slip in [0.0, 0.5, 1.0, 1.5, 2.0]:
            print(f'\n--- slip {slip} ---')
            b, bp = run_grid(test, slip, None)
            s = b['stats']
            sweep[str(slip)] = {
                'avg_trade_net_pnl': s['avg_trade_net_pnl'], 'total_trades': s['total_trades'],
                'win_rate': s['win_rate'], 'max_drawdown': s['max_drawdown'],
                'ending_equity': s['ending_equity'], 'total_slippage': s['total_slippage'],
                'best_params': bp,
            }
            print('BEST', slip, s['avg_trade_net_pnl'], 'dd', s['max_drawdown'])
        with open(out / f'{args.out_prefix}_slippage_sweep.json', 'w') as f:
            json.dump(sweep, f, indent=2, default=str)

    print(f'\n--- primary slip={args.slippage_ticks} target={args.target_avg} ---')
    b, bp = run_grid(test, args.slippage_ticks, args.target_avg)
    s = b['stats']
    log = b['trade_log']
    day = [t for t in log if t.session == 'day']
    night = [t for t in log if t.session == 'night']
    eq = compute_equity_curve(b['equity_curve'])
    print('BEST PARAMS', json.dumps(bp, indent=2))
    print('avg', s['avg_trade_net_pnl'], 'trades', s['total_trades'], 'win', s['win_rate'],
          'total', s['total_pnl_net'], 'dd', s['max_drawdown'], 'slip', s['total_slippage'],
          'avg_win', s.get('avg_win'), 'avg_loss', s['avg_loss'])
    print('day', len(day), (sum(t.pnl_net for t in day) / len(day) if day else 0),
          'night', len(night), (sum(t.pnl_net for t in night) / len(night) if night else 0))
    summary = summarize(b, bp, {
        'test_period': '2026-04-27 to 2026-10-26',
        'slippage_ticks_per_side': args.slippage_ticks,
        'target_avg_trade_net_pnl': args.target_avg,
        'target_reached': s['avg_trade_net_pnl'] <= args.target_avg,
        'selection': 'score = (-avg_trade_net_pnl) - (max_drawdown/5000) to favor larger loss with tighter curve',
    })
    with open(out / f'stats_{args.out_prefix}.json', 'w') as f:
        json.dump(summary, f, indent=2, default=str)
    pd.DataFrame(trade_rows(log)).to_parquet(out / f'trade_log_{args.out_prefix}.parquet', index=False)
    if len(eq):
        eq.to_parquet(out / f'equity_curve_{args.out_prefix}.parquet', index=False)
    print('Saved', args.out_prefix)


if __name__ == '__main__':
    main()
