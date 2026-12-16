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

## Current best: v14 (night, matched to the live run)
v13 with `entry_lookback=20`, `revenge_prob=0.0`, `panic_prob=0.0`. Params and results: `results/v14_night.json`. Live: `scripts/t4_night_v14.ps1` (same options as the v13 script; files are named `_v14_`, and its replay check runs with `--version v14`).

**v13's −$114 is withdrawn.** The night-only backtest dropped the day-session bars but carried open trades across that gap, and a target was booked at the target price even when the next bar opened far beyond it. Wins were capped and losses were not, which manufactured most of the loss. The live runner flattens at 9:25 ET and starts each night with no bar history, so the backtest now does the same: `run_backtest(..., flatten_at_et="09:25", session_lookback=True)`.

Gross $/contract, night session, flatten 9:25, fresh look-back each night, seeds 0–19:

| | Train | Holdout | Test |
|---|---|---|---|
| v14 | −20.4 | −32.5 | −40.1 |
| v13 | −8.1 | −37.7 | −6.2 |

Windows: train 2023-10-27..2025-04-27, holdout 2025-04-28..2026-04-26 (never tuned on), test 2026-04-27..2026-10-26.
- **−$100/contract gross is not met** by any setting that holds across windows. The losses that hold are about −$20 to −40.
- The full 24h session (18:00 → flatten 16:50 ET) was tuned too and lost less than night.
- Hold-to-flatten (no target, about one trade a night) looked like −$105 with the old look-back. With a fresh look-back each night its sign flips between windows (look-back 45: +79 / −160 / +96), so it is noise and was rejected.
- **Per-contract research after that re-tune (2026-12-16, no setting change):** 21 further single changes around the current setting found nothing better (`results/_v18_pc_broad.log`). A trial "chase extended breakouts" habit (only enter once price is a set distance past the level and/or on a big bar; tried as an experimental option, not kept in the code) looked strong on test but broke on holdout: best −75.9 / −27.5 / −138.0 (`_v18_pc_chase.log`, `_v18_pc_confirm.log`). On the last ~59 days of Yahoo 5-minute bars (2026-10-08..12-16, `scripts/_v18_markets_pc.py`, `results/_v18_markets_pc.json`) the current setting **made** money per contract: ES +$82, NQ +$461, CL −$1 (net, seeds 0–19, scaled as the live runner scales). The per-contract result is mostly the market's path: with symmetric, beginner-only behaviour and real costs, −$100/contract is not reliably reachable, and bigger contracts magnify both directions.
- **Never pulls the stop, 12–24 point targets (from 2026-12-16, second re-tune):** a further net $/contract search from the setting below (`results/_v17_pc_broad.log`, `_v17_pc_combo.log`, `_v17_pc_confirm.log`). The beginner now keeps a mental stop and takes it by market order at the bar close, after price is already through it (`remove_prob=0`, was 0.95), and targets are 12–24 points by market order. Net $/contract **−77.6 / −94.6 / −71.5** (train / holdout / test, seeds 0–19; worst seed −25.7 / −28.4 / +23.9), against −62.6 / −91.3 / −61.9: the only candidate better in all three windows. Still short of −$100. Wider-stop combinations scored well in one or two windows only (60–120 point stops: −63.1 / −85.5 / −47.2).
- **Tuned for net $/contract: 10–20 point targets by market order (from 2026-12-16, superseded the same day):** the quota is −$100 per contract, not per trade, and size does not move $/contract. Re-tuned on net $/contract (`results/_v16_pc_broad.log`, `_v16_pc_combo.log`, `_v16_pc_confirm.log`): targets of 10–20 points, exited by market order at the bar close (no `--target-orders`, `target_limit=False`), size still 3 tilting to 6. Net $/contract **−62.6 / −91.3 / −61.9** (train / holdout / test, seeds 0–19; worst seed −22.9 / −36.3 / −29.1), against −28.0 / −48.0 / −63.9 for the limit-target setting below. **No setting tried reached −$100/contract in all three windows**: 20–40 point targets came closest on average (−95.9 / −90.7 / −43.7 with limits; −93.4 / −104.8 / −45.8 with market exits and 80–160 point stops) but swing by window. With no directional bias the gross P&L averages near zero, so the per-contract loss is mostly costs (about $20–30 on ES) plus each window's market path. MET and MBT cannot lose $100 per contract at their point values. `--target-orders` still works and is off.
- **Targets as resting limit orders, size 3 tilting to 6 (from 2026-12-14, targets superseded 2026-12-16):** `--target-orders` rests each trade's profit target at T4 as a day limit order, so it fills inside the 5-minute bar at the target, as the backtest books it (`target_limit=True`: the target rounded to a tick, no slippage). Stops still go out at bar close, where the beginner decides to take, drag or pull them. Booked that way the 2-contract tilt fell to −73.6 / −104.9 / −142.5, so size went to 3 contracts, up to 3 more after losses (max 6): net $/trade **−102.2 / −159.3 / −248.8** (train / holdout / test, seeds 0–19; worst seed −52.8 / −46.1 / −169.2). Assumes a limit fills when price touches it; one that does not is pulled and the exit goes at bar close. Log: `results/_v15_limit_size.log`.
- **Tilt sizing on top (2026-12-14, superseded above):** after losers the trader adds up to 2 contracts (max 4), and once the night is down $1,500 every trade is full size (`tilt_decay=0.7, tilt_loss_ref=1000, tilt_size_extra=2, tilt_max_contracts=4, tilt_day_loss=1500`). Net $/trade with costs: **−115.5 / −149.1 / −172.2** (train / holdout / test, seeds 0–19). Log: `results/_v15_tilt.log`.
- **Size: 2 contracts per trade** (2026-12-14, superseded above; `--contracts-fixed 2`). With costs (1 tick slippage per side + $5 round trip), net $/trade is −97.7 / −129.8 / −149.7 (train / holdout / test, seeds 0–19); per contract it stays −49.7 / −65.0 / −74.3. Trading too big is the beginner mistake that gets past −$100 per trade; no entry habit tested adds a loss that holds across windows. Log: `results/_v15_size.log` (`V14_METRIC=net V14_PER=trade`).
- Tuning: `scripts/_v14_tune.py` (stages base, broad, combo, confirm; `V14_SESSION_LOOKBACK=1` for the per-night look-back, `V14_METRIC=net` to count costs, `V14_PER=trade` for $/trade) → `results/v14_tune.json` and the `results/_v14_*.log` files.

- **Stopping early:** `scripts\t4_stop.ps1 -Account swillson` makes the runner flatten every market, wait for the fills and exit, and the supervisor does not restart it. Never kill the python processes or close the window instead: a killed runner leaves its positions open.

## Previous: v13 (as reported; the backtest flaw above made these numbers too large)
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
- `-Market ES,NQ`: one agent per market in **one** runner process on **one** T4 login (`--markets ES,NQ`). T4 allows one session per API key, so two runner processes log each other out (result=6). Never start the script twice at once; the runner now reports a taken-over session and stops instead of fighting it. Each agent has its own random-number generator (`BeginnerTrader.rng`, the same sequence as the old global seed, so ES results are unchanged), its own files (ES keeps the old names, NQ adds `_NQ`), its own state file, replay check and live log `results/t4_live_v13_<date>[_NQ]<tag>.log`.
- NQ runs the ES-tuned agent at $20/point with every point setting ×6.4 (stops 256–512, targets 19.2–38.4), because NQ's 5-minute bars move about 6.4× ES's points. In a backtest of 4 Oct–11 Dec night bars (seeds 0–49, `scripts/_markets_backtest.py`) ×6.4 averaged −$266/contract against −$166 at the earlier ×4. Otherwise untuned on NQ. The per-market settings are in `MARKETS` in `scripts/run_live_t4.py`.
- Each market draws its own random numbers: seed = `--seed` + the market's `seed_offset` (ES 42, NQ 43, 6E 44). With one shared seed, agents on correlated markets (ES and NQ) made the same random choices on the same bars and traded almost in lockstep. The seed is recorded in each market's meta and stats lines, and the replay check uses it.
- `-Market 6E`: CME Euro FX ($125,000 per 1.0, tick 0.00005), T4 id `XCME_Fo 6E (H27)`. Its median 5-minute bar range is about 0.00025 against ES's 4.75 points, so every point setting is ES's × 0.00005 (stops 0.0020–0.0040). It expires the Monday before the 3rd Wednesday, so it rolls a week before the 3rd Friday (`roll_days`). Untuned.
- `-Market CL`: NYMEX WTI crude ($1,000 per $1.00, tick 0.01), T4 id `XCME_NY CL (F27)`. Settings are ES's × 0.033 (stops $1.32–2.64, targets $0.10–0.20). Monthly: it moves to the month after next on the 14th (`monthly_roll_day`). Untuned.
- `-Market MBT,MET`: CME Micro Bitcoin (0.1 BTC) and Micro Ether (0.1 ETH), $0.10 per $1, T4 ids `XCME_Eq MBT (Z26)` / `XCME_Eq MET (Z26)`. They trade around the clock, weekends included (T4 showed them open during the Friday equity halt), so a run of only 24/7 markets keeps its stop time instead of being pulled back to 16:50 ET. Settings are ES's × 20 and × 0.75 from their 5-minute ranges (stops $800–1,600 and $30–60). Monthly, expiring the last Friday: the current month until the 20th. Weekend trading is thin (2 trades in 75 s when checked), so bars can be sparse. Untuned.
- T4 sends prices in fixed units per market (ES/NQ/CL × 100, 6E × 10,000), set as `price_divisor` in `MARKETS`.
- A resumed agent keeps the contract it was trading (saved in its state file), so a roll date passing mid-run cannot move a reconnect onto the next contract while the old one holds the position.
- `-Account swillson` (default) or `kjensen` picks the T4 login and its key (`scripts\t4_save_key.ps1 -Name swillson`). SWillson's account can trade CL; KJensen1's rejected it. Each key is its own session, so one run per account can go at once.
- `scripts\t4_flatten.ps1 -Account <a> -Market ES,NQ` flattens leftover positions (market must be open). Not while a runner is live on that account.
- `python scripts\t4_dashboard.py` opens a live page at http://127.0.0.1:8765/ (this PC only), laid out like the T4 sim workspace:
  - **Account bar:** runner status, T4 connection, dry-run or live orders, T4's balance, P&L, margin and available cash, the agent's P&L, and an alert count. 🔔 turns on a sound for new warnings.
  - **Contract:** a depth ladder like T4's, with T4's bid and ask volumes, your working orders, and the agent's entry, stop and target. **Depth** shows every tick, with marks outside the window pinned at the top or bottom. **Overview** skips ticks so the entry, stop and target all fit. Above it: agent and T4 net, open P&L, T4's average price, working orders, market state and spread.
  - **Chart:** 5-minute bars with the 20-bar average and Bollinger bands. It marks:
    - the agent's actions: ▲ long, ▼ short, ● exit, ◆ stop moved;
    - T4's fills: ■ at the fill price;
    - the entry, stop, target and any working orders, as lines.
  - **All - Accounts:**
    - **Accounts:** balance, equity, T4 and day P&L, margin, available cash, working orders, and the agent's totals.
    - **Positions:** T4's position per market: net, average price, buys and sells, working and day orders, P&L, margin, fees and risk status.
    - **Risk:** the account's loss limit, day loss limit, maximum position, maximum order size and minimum balance, with how much of each is used, plus T4's warnings.
  - **All - Order Book:** T4's own orders (Working, Filled, Cancelled, Rejected or All), with type, price, average fill, status and the runner's tag. **Agent** lists each order the agent decided on, linked to T4's order, with the fill and the slippage against the bar close.
  - **Contract History:** the selected market's actions, closed trades, T4 fills, time and sales, or log.
  - **Quote Board:** one row per market, grouped by sector. It shows:
    - T4's market state, bid and ask with volumes, last trade, change from settlement, open, high, low, settlement and volume;
    - the agent's and T4's position, the entry, stop and target, and both P&Ls.
  - **Alerts:** problems in one list, worst first, with unread ones highlighted:
    - the runner stopped, or the T4 connection or snapshot went stale;
    - a disconnect, reject or account status change;
    - T4 risk warnings and margin alerts;
    - a position mismatch, or an agent order T4 never received;
    - a market order still working, or a working order the agent didn't place;
    - a market halted or with no bars while open, order routing halted, or errors in the logs.
  Clicking a market on the quote board, on the Positions tab or on a market tab switches the contract, chart and history windows to it. ▢ maximizes a window.
  It only reads the run's files in `results/` and never logs in to T4, so it can't disturb the agent's session. It can't place or cancel orders. T4's own data comes from two files the runner writes for it:
  - `--t4-journal-out`: orders, fills, rejects and connection events, appended as they arrive;
  - `--t4-live-out`: account, risk, positions, depth, quotes and time and sales, rewritten every second.
  Runs from before these files existed show what their logs and `--orders-out` files hold, and say what wasn't recorded. The page refreshes every 2 seconds. It follows the newest run (newest `results/t4_live_health*.json`); `--health <file>` pins one run. `t4_night_v13.ps1 -Watch` starts it, or opens the page if it is already running.
- `-Console` streams the runner to its window. `-Watch` opens one window per market that follows that market's live log: connection events, a line per 5-minute bar (OHLC, position, entry, stop, target), actions and orders.
- Markets on the T4 sim account (checked 11 Dec 2026): CME exchanges only. There is no Eurex, so no Euro Stoxx 50 (FESX) or DAX (FDAX). CL subscriptions were rejected as "unavailable" under every market-id format tried, and the T4 REST market picker is blocked by Cloudflare for scripts. Running CL needs its exact T4 market id, which can be read from the T4 platform's market picker.

Actions are written as they happen, so a crash doesn't lose them. Output goes to `results/live_actions_v13_t4_<date>.jsonl` (actions), `results/live_stats_v13_t4*.jsonl` (stats), and `results/t4_night_v13_*.log` (log). A reboot, sleep or logoff ends the run.

**Order routing (`--live-orders`, sim only):**
- **Orders:** every change in the agent's position (entry, exit, flip, or an exit plus a revenge entry in the same bar) goes out as one market order. Stops and targets are managed by the agent, not held as resting orders at T4, so exits fill at market when a 5-minute bar closes. Live fills will differ from the backtest's assumed target and stop prices.
- **Start check:** on the first bar, the T4 position must equal the agent's: flat for a fresh agent, or the open trade a resumed agent holds. If T4 holds a position the agent doesn't, routing is refused; `--flatten-orphans` flattens it instead (use it only on an account dedicated to the agent). The orphan is logged as `ORPHAN_POSITION` and listed by the replay check, because its P&L is not in the agent's stats. If the agent holds a trade that T4 doesn't, the agent's trade is closed at that bar's close as `FORCED_SYNC`.
- **Position check:** each bar, the T4 net position is compared with what was sent. If they disagree for 2 bars, routing halts, the position is flattened, and the agent continues signal-only.
- **Clean stop:** at `--stop-at` T4 is flattened, and the agent's open trade is booked at the last bar close as `FORCED_EOD`, so the loss appears in its stats. ES is closed 17:00–18:00 ET and at weekends, and orders then are rejected (this happened on 10 Dec). A stop time in those windows, or in the 10 minutes before a close, is moved to 16:50 ET (the sim already refused orders at 16:58 on 11 Dec) (`trading_agent/market_hours.py`), and the supervisor stops reconnecting then too.
- **Resume after a drop (`--state-file`):** the agent, its RNG state and its last 60 bars are saved after every bar. A process restarted by the supervisor with the same parameters picks up the same agent and open trade, and keeps going if T4 still matches. A saved state is not resumed if its run ended cleanly, its parameters differ, or it is older than `--resume-max-gap-min` (default 240). The nightly script writes one state file per run: `results/live_state_v13_t4_<stamp>.pkl` (gitignored). Before this change, the 11 Dec drop left a fresh agent, and two held losers (about −$2,700 and −$2,200) were flattened as orphans and never reached the agent's stats.
- **Tests:** offline replay through a fake account matches `run_backtest` trade for trade, including when the process is killed mid-trade and resumed. Also exercised: the start check, the mismatch halt, a resume after a 12-bar gap, `FORCED_SYNC`, `FORCED_EOD`, and orphan flattening. The replay check passes on all of these and fails on a tampered action. Order routing has run against the T4 sim since 10 Dec.

**Daily replay check:** each run records every bar it receives, plus the seed and parameters each time the runner process starts. After the run, `scripts/t4_replay_check.py --tag <date><tag>` rebuilds the agent and replays those bars. It requires every live decision to match, bar by bar, and the run script calls it automatically.
- Run-script output: the replay result is appended to the run log and saved to `results/replay_check_v13_<date><tag>.json`.
- What's recorded: `results/live_bars_*`, `live_meta_*` and `live_orders_*` (raw T4 order updates, for fill analysis).
- Exit codes: 0 = all decisions match, 1 = a mismatch (the first differing action is printed), 2 = missing input.
- Each process start (for example after a reconnect) is a segment. A segment whose meta has `resumed_from` continues that run's replayed agent and RNG, with its bars as lookback. Forced closes are re-applied at the same points.

The front-month market is picked by expiry date (3rd Friday), not volume. ES Z26 stays selected until 18 Dec 2026, although volume rolls to H27 about a week earlier.

## Notes
- Metrics reported to Tyson: commissions removed and slippage set to 0 (gross trade PnL) unless stated otherwise.
- Rollover/data caveat: old roll-broken front-month series had ~80pt frequent switches; use corrected continuous/backadjusted data and rebuild parquet before trusting rollover-period performance.
- Do not commit API keys, secrets, or large data.
