# ES Max-Loss Trading Agent

Standalone workspace for the ES futures max-loss trading agent (BeginnerTrader behavior model), backtesting, and T4 sim/live adapter.

## Contents
This agent lives inside the `kivaro-investor-reports` repo (Next.js app at the root). Agent pieces:
- `trading_agent/` — agent (`trader.py`), backtest engine, T4 client/proto bridge
- `scripts/` — data prep, max-loss runners (v1–v9), T4 live runners, utilities; `scripts/_*.py` are scratch sweep/confirm scripts (v8–v11)
- `data/` — local market data (gitignored)
- `results/` — run outputs (parquet/csv/live logs gitignored; summary JSONs tracked)
- `packages/` — delivery bundles (gitignored)

## Setup (local)
```bash
python -m venv .venv
# activate .venv
pip install -r requirements.txt
npm install protobufjs   # for the T4 live proto bridge
cp .env.example .env     # fill locally, do not commit
```
Scripts that do not set `sys.path` themselves need `PYTHONPATH=.` from the repo root.

## Key runs
- Max-loss v6 / v7: `python scripts/run_max_loss_v6.py`, `python scripts/run_max_loss_v7.py`
- v8 train/test split (day/night/all sessions): `python scripts/run_max_loss_v8_split.py` → `results/v8_split_results.json`
- v9 multi-seed robustness grid: `python scripts/run_max_loss_v9_robust.py` (or `_fast`) → `results/v9_robust_results.json`
- v10/v11 night-session tuning: `scripts/_v10_*.py`, `scripts/_v11_*.py` → `results/v10_*.json`, `results/v11_*.json`
- T4 sim dry-run (no orders): `python scripts/run_live_t4.py --env sim --api-key $env:T4_API_KEY ...`
- Resilient T4 live runner (reconnect/backoff/health): `python scripts/run_live_t4_resilient.py -- --env sim --seed 42 ...`
- Data build: `scripts/convert_data.py`, `scripts/clean_data.py`, `scripts/build_front_month*.py`, `scripts/run_backtest.py`

## Agent knobs added for v10/v11
- `remove_mae_min` (`--remove-mae-min`): minimum MAE in points before a stop can be removed. Default `None` keeps the legacy v3–v9 rule (MAE > 5pt); an explicit value uses MAE ≥ value (`0.0` = always eligible).
- `panic_pain_min` (`--panic-pain-min`, default 0.5): pain level above which panic exits can fire.
- `remove_before_drag` (`--remove-before-drag`): roll for stop removal before stop drag.

## Tilt and yo-yo behaviour (v12, from Tyson's Dec 2026 notes)
All off by default (no extra random draws, so v3–v11 seeds reproduce exactly). Same names as `--kebab-case` flags on `run_live_t4.py`.
- **Tilt** — `tilt_decay` (>0 turns it on): weighted average of recent losers, each loss weighted by size vs `tilt_loss_ref` ($). Higher tilt → extra contracts (`tilt_size_extra`, capped by `tilt_max_contracts`), wider stops (`tilt_stop_widen`), more revenge trades (`tilt_revenge_boost`).
- **Day mindset** — `tilt_day_loss` ($): the first time the day's loss crosses it, roll once: `tilt_hold_prob` → "not taking another loss" (every stop hit is pulled, no panic exits), `tilt_quit_prob` → done for the day, else full-tilt escalation.
- **Speed reversal / yo-yo** — `flip_speed_pts` over `flip_speed_bars` bars against the position → with `flip_prob` flatten and reverse; once reversed, a fast move back flips again with `flip_back_prob`; capped by `max_flips_per_day`. Live runner logs `FLIP` for reconciliation and does not route it.
- **Tuning result (v12):** only the speed reversal helped: v11 40–80 + `flip_speed_pts=20, flip_speed_bars=3, flip_prob=0.15, flip_back_prob=0.9` → `results/v12_winner_flip_20_3.json`. Tilt (either direction on panic) and the day mindset did not beat v11 on avg $/contract and stay off. Grid: `scripts/_v12_tune.py` → `results/v12_tune.json`.
- Trades record `tilt_level`, `mindset` (normal/escalate/no_loss/flip) and `flip_count`; `get_stats()` adds `mindset_counts`. Comparison: `scripts/_v12_tilt_flip.py` → `results/v12_tilt_flip.json`.

## Current best: v13 (meets −$100/contract on both windows)
v12 settings with one change: `cut_winner_prob=0.0`, so the trader never takes a small early profit and lets winners run to target. Params: `results/v13_winner_no_cut.json`.
The early profit-taking added about 115 small winners per run (+$131 each), which diluted the per-contract average.

Gross $/contract, night session, 50 seeds:

| | Test v13 | Test v12 | Train v13 | Train v12 |
|---|---|---|---|---|
| Mean | −114.4 | −99.7 | −127.3 | −105.1 |
| Median | −108.2 | −102.3 | −130.0 | −104.5 |
| Seeds ≤ −100 | 27 | 27 | 38 | 32 |
| Seeds ≤ −80 | 39 | 36 | 47 | 41 |

Two combinations that also set `entry_lookback=20` (one also sets `remove_prob=1.0`) were slightly better on test (−116 and −119) but worse on train (about −114), so v13 keeps the single change. Deeper or rarer panic exits did not help. Live: `run_live_t4.py ... --cut-winner-prob 0` plus the v12 flags.
Tuning: `scripts/_v13_tune.py` (stages: broad, combo, confirm) → `results/v13_tune.json`.

## T4 live (always-on, not serverless)
Run `scripts/run_live_t4_resilient.py` on a VPS/container worker. It reconnects on websocket drops and writes `results/t4_live_health.json`. Dry-run is the default; use `--live-orders` only with explicit authorization.

**Unattended runs (Windows):** save the key once with `scripts/t4_save_key.ps1`. This stores it DPAPI-encrypted outside the repo. Then run `scripts/t4_night_v13.ps1`, which stops at the next 9:30 ET. Options:
- `-Until <ISO time>`: stop at a different time.
- `-Tag <text>`: suffix for the output file names.
- `-LiveOrders`: send the agent's trades to the sim account.

Output goes to `results/live_actions_v13_t4_<date>.jsonl` (actions), `results/live_stats_v13_t4*.jsonl` (stats), and `results/t4_night_v13_*.log` (log). A reboot, sleep or logoff ends the run.

**Order routing (`--live-orders`, sim only):**
- **Orders:** every change in the agent's position (entry, exit, flip, or an exit plus a revenge entry in the same bar) goes out as one market order. Stops and targets are managed by the agent, not held as resting orders at T4, so exits fill at market when a 5-minute bar closes. Live fills will differ from the backtest's assumed target and stop prices.
- **Start check:** the account must be flat when routing starts. If it isn't, routing is refused. `--flatten-orphans` flattens the position instead (use it only on an account dedicated to the agent).
- **Position check:** each bar, the T4 net position is compared with what was sent. If they disagree for 2 bars, routing halts, the position is flattened, and the agent continues signal-only.
- **Clean stop:** at `--stop-at` the position is flattened before disconnecting. A crash or Ctrl-C can leave a position open; the next run's start check catches it.
- **Tests:** offline replay through a fake account matches `run_backtest` trade for trade, and the start check and mismatch halt were also exercised. The order path has not yet been run against T4 itself.

**Daily replay check:** each run records every bar it receives, plus the seed and parameters each time the runner process starts. After the run, `scripts/t4_replay_check.py --tag <date><tag>` rebuilds the agent and replays those bars. It requires every live decision to match, bar by bar, and the run script calls it automatically.
- Run-script output: the replay result is appended to the run log and saved to `results/replay_check_v13_<date><tag>.json`.
- What's recorded: `results/live_bars_*`, `live_meta_*` and `live_orders_*` (raw T4 order updates, for fill analysis).
- Exit codes: 0 = all decisions match, 1 = a mismatch (the first differing action is printed), 2 = missing input.
- Each process start (for example after a reconnect) is replayed as its own segment, because a restarted agent starts fresh.

The front-month market is picked by expiry date (3rd Friday), not volume. ES Z26 stays selected until 18 Dec 2026, although volume rolls to H27 about a week earlier.

## Notes
- Metrics reported to Tyson: commissions removed and slippage set to 0 (gross trade PnL) unless stated otherwise.
- Rollover/data caveat: old roll-broken front-month series had ~80pt frequent switches; use corrected continuous/backadjusted data and rebuild parquet before trusting rollover-period performance.
- Do not commit API keys, secrets, or large data.
