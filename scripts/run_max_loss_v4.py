"""Max-loss v4: push toward -$900/trade avg net loss with slippage (Tyson target)."""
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
        columns=['timestamp', 'open', 'high', 'low', 'close', 'volume']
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
            'objective': 'maximize average trade net loss ~-900 with slippage',
            'trades_overnight': True,
            **(meta_extra or {}),
        },
    }


def build_grid():
    g = []
    b = dict(
        entry_lookback=4, drag_prob=0.95, remove_prob=0.9, revenge_prob=0.9,
        cut_winner_prob=0.2, cut_winner_min=1.5, cut_winner_max=3.0, panic_prob=0.1
    )
    # v3 best baseline
    g.append(dict(
        entry_lookback=4, drag_prob=0.85, remove_prob=0.7, revenge_prob=0.75,
        cut_winner_prob=0.4, cut_winner_min=1.5, cut_winner_max=4.0, panic_prob=0.5,
        stop_min=25, stop_max=45, target_min=4, target_max=8,
        contracts_fixed=2, drag_min=20, drag_max=40
    ))
    # 2ct wider stops / deeper drags
    g.append({**b, 'stop_min': 35, 'stop_max': 60, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 2, 'drag_min': 25, 'drag_max': 50})
    g.append({**b, 'stop_min': 40, 'stop_max': 70, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 2, 'drag_min': 30, 'drag_max': 60, 'remove_prob': 0.95})
    g.append({**b, 'stop_min': 50, 'stop_max': 80, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 2, 'drag_min': 30, 'drag_max': 60, 'multi_drag': True})
    # 3ct
    g.append({**b, 'stop_min': 25, 'stop_max': 45, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 3, 'drag_min': 20, 'drag_max': 40})
    g.append({**b, 'stop_min': 35, 'stop_max': 60, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 3, 'drag_min': 25, 'drag_max': 50, 'multi_drag': True})
    g.append({**b, 'stop_min': 40, 'stop_max': 70, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 3, 'drag_min': 30, 'drag_max': 60, 'remove_prob': 0.98, 'panic_prob': 0.05})
    g.append({**b, 'stop_min': 50, 'stop_max': 90, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 3, 'drag_min': 40, 'drag_max': 80, 'multi_drag': True, 'remove_prob': 1.0, 'panic_prob': 0.0, 'cut_winner_prob': 0.1})
    # 4ct extreme
    g.append({**b, 'stop_min': 30, 'stop_max': 55, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 4, 'drag_min': 25, 'drag_max': 50})
    g.append({**b, 'stop_min': 40, 'stop_max': 70, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 4, 'drag_min': 30, 'drag_max': 60, 'multi_drag': True, 'remove_prob': 0.98})
    g.append({**b, 'stop_min': 50, 'stop_max': 90, 'target_min': 4, 'target_max': 8, 'contracts_fixed': 4, 'drag_min': 40, 'drag_max': 80, 'multi_drag': True, 'remove_prob': 1.0, 'panic_prob': 0.0, 'cut_winner_prob': 0.05})
    g.append({**b, 'stop_min': 60, 'stop_max': 100, 'target_min': 5, 'target_max': 10, 'contracts_fixed': 4, 'drag_min': 50, 'drag_max': 100, 'multi_drag': True, 'remove_prob': 1.0, 'panic_prob': 0.0, 'cut_winner_prob': 0.0})
    # 2ct let losers run maximally
    g.append(dict(
        entry_lookback=3, drag_prob=1.0, remove_prob=1.0, revenge_prob=0.95,
        cut_winner_prob=0.05, cut_winner_min=2.0, cut_winner_max=4.0, panic_prob=0.0,
        stop_min=40, stop_max=80, target_min=4, target_max=8,
        contracts_fixed=2, drag_min=40, drag_max=80, multi_drag=True
    ))
    return g


def run_grid(test_df, slip, target=None):
    grid = build_grid()
    best, best_p, best_s = None, None, -1e18
    for i, p in enumerate(grid):
        params = {**p, 'slippage_ticks_per_side': slip}
        r = run_backtest(test_df, starting_capital=50000, seed=42, agent_kwargs=params)
        s = r['stats']
        avg = s['avg_trade_net_pnl']
        score = -avg if s['total_trades'] >= 50 else -1e12
        print(f"  [{i+1:02d}] avg=${avg:9.2f} trades={s['total_trades']:5d} win={s['win_rate']:5.1f}% dd=${s['max_drawdown']:12.0f} end=${s['ending_equity']:12.0f}")
        if score > best_s:
            best_s, best, best_p = score, r, p
        if target is not None and s['total_trades'] >= 50 and avg <= target:
            print("  -> target reached")
            return best, best_p
    return best, best_p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slippage-ticks', type=float, default=1.0)
    ap.add_argument('--target-avg', type=float, default=-900.0)
    ap.add_argument('--out-prefix', default='max_loss_v4')
    ap.add_argument('--sweep', action='store_true')
    args = ap.parse_args()

    print('MAX-LOSS v4 - target ~-900/trade')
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
            print('BEST', slip, s['avg_trade_net_pnl'])
        with open(out / f'{args.out_prefix}_slippage_sweep.json', 'w') as f:
            json.dump(sweep, f, indent=2, default=str)

    print(f'\n--- primary slip={args.slippage_ticks} target={args.target_avg} ---')
    b, bp = run_grid(test, args.slippage_ticks, args.target_avg)
    s = b['stats']
    log = b['trade_log']
    day = [t for t in log if t.session == 'day']
    night = [t for t in log if t.session == 'night']
    eq = compute_equity_curve(b['equity_curve'])
    print('BEST PARAMS', bp)
    print('avg', s['avg_trade_net_pnl'], 'trades', s['total_trades'], 'win', s['win_rate'], 'total', s['total_pnl_net'], 'dd', s['max_drawdown'], 'slip', s['total_slippage'], 'avg_loss', s['avg_loss'])
    print('day', len(day), (sum(t.pnl_net for t in day) / len(day) if day else 0), 'night', len(night), (sum(t.pnl_net for t in night) / len(night) if night else 0))
    summary = summarize(b, bp, {
        'test_period': '2026-04-27 to 2026-10-26',
        'slippage_ticks_per_side': args.slippage_ticks,
        'slippage_round_turn_usd_per_contract': args.slippage_ticks * 25.0,
        'target_avg_trade_net_pnl': args.target_avg,
        'target_reached': s['avg_trade_net_pnl'] <= args.target_avg,
    })
    with open(out / f'stats_{args.out_prefix}.json', 'w') as f:
        json.dump(summary, f, indent=2, default=str)
    pd.DataFrame(trade_rows(log)).to_parquet(out / f'trade_log_{args.out_prefix}.parquet', index=False)
    if len(eq):
        eq.to_parquet(out / f'equity_curve_{args.out_prefix}.parquet', index=False)
    print('Saved', args.out_prefix)


if __name__ == '__main__':
    main()
