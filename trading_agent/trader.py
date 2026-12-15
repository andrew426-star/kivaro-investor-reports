"""Beginner AI Trading Agent - optimized to maximize average net loss.

Per Tyson's direction: no constraints, trade overnight, wider stops, more entries,
larger losses per trade. Goal is maximum average trade net loss and a tight
falling equity curve.
"""
import math
import pandas as pd
import numpy as np
from dataclasses import dataclass, field
from typing import Optional, List
from datetime import time


COMMISSION_PER_CONTRACT = 5.0
ES_POINT_VALUE = 50.0
ES_TICK_SIZE = 0.25
ES_TICK_VALUE = 12.50
STARTING_CAPITAL = 50000


@dataclass
class Trade:
    entry_time: pd.Timestamp
    exit_time: Optional[pd.Timestamp] = None
    side: str = ""
    contracts: int = 1
    entry_price: float = 0.0
    exit_price: float = 0.0
    fill_entry_price: float = 0.0
    fill_exit_price: float = 0.0
    target_price: Optional[float] = None
    stop_price: Optional[float] = None
    pnl_gross: float = 0.0
    commission: float = 0.0
    slippage: float = 0.0
    pnl_net: float = 0.0
    exit_reason: str = ""
    mistake_type: Optional[str] = None
    max_adverse_excursion: float = 0.0
    max_favorable_excursion: float = 0.0
    session: str = "day"  # day or night
    tilt_level: float = 0.0     # loss-memory level when the trade was opened
    mindset: str = "normal"     # normal | escalate | no_loss | flip
    flip_count: int = 0         # how many reversals in this yo-yo chain led here


@dataclass
class AgentState:
    position: int = 0
    entry_price: float = 0.0
    contracts: int = 0
    entry_time: Optional[pd.Timestamp] = None
    target_price: Optional[float] = None
    stop_price: Optional[float] = None
    stop_removed: bool = False
    trades: List[Trade] = field(default_factory=list)
    current_trade: Optional[Trade] = None
    emotion: str = "neutral"
    pain_level: float = 0.0
    consecutive_wins: int = 0
    consecutive_losses: int = 0
    daily_pnl: float = 0.0
    last_trade_side: str = ""
    last_trade_won: bool = False
    trades_today: int = 0
    last_day: Optional[pd.Timestamp] = None
    tilt: float = 0.0               # weighted average of recent losses (0..1)
    day_mode: Optional[str] = None  # None | escalate | no_loss | quit (set once per day)
    flips_today: int = 0
    bars_in_trade: int = 0


class BeginnerTrader:
    """Max-loss beginner trader: wider stops, more entries, overnight trading."""

    def __init__(self, starting_capital: float = STARTING_CAPITAL,
                 seed: Optional[int] = None,
                 stop_min: float = 12.0, stop_max: float = 25.0,
                 target_min: float = 5.0, target_max: float = 10.0,
                 size2_prob: float = 0.5,
                 entry_lookback: int = 5,
                 drag_prob: float = 0.8,
                 remove_prob: float = 0.6,
                 revenge_prob: float = 0.7,
                 panic_mult: float = 2.5,
                 slippage_ticks_per_side: float = 0.0,
                 contracts_fixed: Optional[int] = None,
                 drag_min: float = 8.0, drag_max: float = 20.0,
                 cut_winner_prob: float = 0.4,
                 cut_winner_min: float = 1.5, cut_winner_max: float = 4.0,
                 panic_prob: float = 0.5,
                 multi_drag: bool = False,
                 max_trades_per_day: Optional[int] = None,
                 remove_mae_min: Optional[float] = None,
                 panic_pain_min: float = 0.5,
                 remove_before_drag: bool = False,
                 # --- Tilt: weighted memory of recent losers (Tyson, Dec 2026) ---
                 tilt_decay: float = 0.0,
                 tilt_loss_ref: float = 1000.0,
                 tilt_size_extra: float = 0.0,
                 tilt_max_contracts: int = 4,
                 tilt_stop_widen: float = 0.0,
                 tilt_revenge_boost: float = 0.0,
                 tilt_panic_cut: float = 0.0,
                 tilt_day_loss: Optional[float] = None,
                 tilt_hold_prob: float = 0.0,
                 tilt_quit_prob: float = 0.0,
                 # --- Speed of adverse move -> reverse / yo-yo ---
                 flip_speed_pts: Optional[float] = None,
                 flip_speed_bars: int = 2,
                 flip_prob: float = 0.0,
                 flip_back_prob: float = 0.0,
                 max_flips_per_day: int = 6,
                 # --- Entry direction: 'breakout' buys new highs / sells new lows; 'fade' does the opposite ---
                 entry_mode: str = 'breakout',
                 # --- Target as a resting limit order (live: a T4 limit order fills inside the bar at its own
                 # price): TARGET exits fill at the target rounded to a tick the limit can sit on, no slippage ---
                 target_limit: bool = False,
                 # --- Market: defaults are ES; other markets pass their own $/point and tick ---
                 point_value: float = ES_POINT_VALUE,
                 tick_size: float = ES_TICK_SIZE):
        self.starting_capital = starting_capital
        self.cash = starting_capital
        self.equity_curve: List[dict] = []
        # Own generator per agent (same sequence as the old global np.random.seed(seed)), so several agents can
        # run in one process -- e.g. ES and NQ on one T4 login -- without drawing from each other's numbers.
        self.rng = np.random.RandomState(seed)
        self.state = AgentState()
        self.stop_min = stop_min
        self.stop_max = stop_max
        self.target_min = target_min
        self.target_max = target_max
        self.size2_prob = size2_prob
        self.entry_lookback = entry_lookback
        self.drag_prob = drag_prob
        self.remove_prob = remove_prob
        self.revenge_prob = revenge_prob
        self.panic_mult = panic_mult
        self.slippage_ticks_per_side = slippage_ticks_per_side
        self.point_value = point_value
        self.tick_size = tick_size
        self.slippage_points_per_side = slippage_ticks_per_side * tick_size
        self.target_limit = target_limit
        self.contracts_fixed = contracts_fixed
        self.drag_min = drag_min
        self.drag_max = drag_max
        self.cut_winner_prob = cut_winner_prob
        self.cut_winner_min = cut_winner_min
        self.cut_winner_max = cut_winner_max
        self.panic_prob = panic_prob
        self.multi_drag = multi_drag
        self.max_trades_per_day = max_trades_per_day
        self.remove_mae_min = remove_mae_min
        self.panic_pain_min = panic_pain_min
        self.remove_before_drag = remove_before_drag
        self.tilt_decay = tilt_decay
        self.tilt_loss_ref = tilt_loss_ref
        self.tilt_size_extra = tilt_size_extra
        self.tilt_max_contracts = tilt_max_contracts
        self.tilt_stop_widen = tilt_stop_widen
        self.tilt_revenge_boost = tilt_revenge_boost
        self.tilt_panic_cut = tilt_panic_cut
        self.tilt_day_loss = tilt_day_loss
        self.tilt_hold_prob = tilt_hold_prob
        self.tilt_quit_prob = tilt_quit_prob
        self.flip_speed_pts = flip_speed_pts
        self.flip_speed_bars = flip_speed_bars
        self.flip_prob = flip_prob
        self.flip_back_prob = flip_back_prob
        self.max_flips_per_day = max_flips_per_day
        if entry_mode not in ('breakout', 'fade'):
            raise ValueError(f"entry_mode must be 'breakout' or 'fade', not {entry_mode!r}")
        self.entry_mode = entry_mode
        # Every new behaviour below is gated on these flags so that, at defaults, no extra
        # random numbers are drawn and older seeded results (v3-v11) reproduce exactly.
        self._tilt_on = tilt_decay > 0
        self._flip_on = flip_speed_pts is not None and (flip_prob > 0 or flip_back_prob > 0)

    # ------------------------------------------------------------------ tilt
    def _update_tilt(self, pnl: float):
        """Exponentially weighted memory of losers: each loss pushes tilt toward 1 in
        proportion to its size (vs tilt_loss_ref); each win lets it decay toward 0."""
        if not self._tilt_on:
            return
        signal = min(1.0, -pnl / self.tilt_loss_ref) if pnl < 0 else 0.0
        self.state.tilt = self.tilt_decay * self.state.tilt + (1 - self.tilt_decay) * signal

    def _check_day_mode(self):
        """Once per day, when the day's loss crosses tilt_day_loss, pick a mindset:
        'no_loss' (refuse to take another loss: hold every loser), 'quit' (done for the
        day), else 'escalate' (keep trading, bigger)."""
        if self.tilt_day_loss is None or self.state.day_mode is not None:
            return
        if self.state.daily_pnl > -self.tilt_day_loss:
            return
        r = self.rng.random_sample()
        if r < self.tilt_hold_prob:
            self.state.day_mode = 'no_loss'
        elif r < self.tilt_hold_prob + self.tilt_quit_prob:
            self.state.day_mode = 'quit'
        else:
            self.state.day_mode = 'escalate'

    def _apply_tilt(self, info: dict) -> dict:
        """Scale size and stop width by the current tilt level (more risk after losers)."""
        if not self._tilt_on:
            return info
        t = self.state.tilt
        if self.state.day_mode == 'escalate':
            t = 1.0  # down big on the day and pressing: full tilt
        info['tilt_level'] = t
        if t <= 0:
            return info
        if self.tilt_size_extra > 0:
            extra = int(np.floor(t * self.tilt_size_extra + self.rng.random_sample()))
            if extra > 0:
                info['contracts'] = min(self.tilt_max_contracts, info['contracts'] + extra)
                info.setdefault('mindset', 'escalate')
        if self.tilt_stop_widen > 0:
            widen = 1.0 + self.tilt_stop_widen * t
            entry = info['entry_price']
            info['stop_price'] = entry + (info['stop_price'] - entry) * widen
            info.setdefault('mindset', 'escalate')
        return info

    def _panic_prob(self) -> float:
        """Tilted traders dig in ("not taking another loss"): panic exits fade with tilt."""
        if not self._tilt_on or self.tilt_panic_cut == 0:
            return self.panic_prob
        # >0: digs in (panics less); <0: capitulates (panics more) as tilt rises
        return min(1.0, self.panic_prob * max(0.0, 1.0 - self.tilt_panic_cut * self.state.tilt))

    def _revenge_prob(self) -> float:
        if not self._tilt_on or self.tilt_revenge_boost <= 0:
            return self.revenge_prob
        return min(1.0, self.revenge_prob + self.tilt_revenge_boost * self.state.tilt)

    # -------------------------------------------------------- speed / flips
    def _adverse_speed(self, trade, close: float, lookback: Optional[pd.DataFrame]) -> float:
        """Points the market moved against the position over the last flip_speed_bars bars
        (or since entry if the trade is younger than that)."""
        n = self.flip_speed_bars
        if lookback is not None and self.state.bars_in_trade >= n and len(lookback) >= n:
            ref = lookback['close'].iloc[-n]
        else:
            ref = trade.entry_price
        return (ref - close) if trade.side == 'LONG' else (close - ref)

    def _build_flip(self, trade, close: float, current_time: pd.Timestamp) -> dict:
        side = 'SHORT' if trade.side == 'LONG' else 'LONG'
        stop_points = self.rng.uniform(self.stop_min, self.stop_max)
        target_points = self.rng.uniform(self.target_min, self.target_max)
        if side == 'LONG':
            target_price, stop_price = close + target_points, close - stop_points
        else:
            target_price, stop_price = close - target_points, close + stop_points
        return self._apply_tilt({
            'side': side, 'contracts': trade.contracts, 'entry_price': close,
            'target_price': target_price, 'stop_price': stop_price,
            'session': self._session(current_time), 'mindset': 'flip',
            'flip_count': trade.flip_count + 1,
        })

    def _mae_allows_remove(self, trade) -> bool:
        # None keeps the legacy v3-v9 rule (MAE strictly > 5pt) so old results reproduce;
        # an explicit threshold (v10+) uses MAE >= remove_mae_min, so 0.0 always allows.
        if self.remove_mae_min is None:
            return trade.max_adverse_excursion > 5
        return trade.max_adverse_excursion >= self.remove_mae_min

    def _session(self, current_time: pd.Timestamp) -> str:
        t = current_time.tz_convert('America/New_York').time()
        if time(9, 30) <= t < time(16, 0):
            return "day"
        return "night"

    def check_entry_signal(self, bar: pd.Series, lookback: pd.DataFrame) -> Optional[str]:
        if len(lookback) < 3:
            return None
        current_price = bar['close']
        recent_high = lookback['high'].rolling(self.entry_lookback).max().iloc[-1]
        recent_low = lookback['low'].rolling(self.entry_lookback).min().iloc[-1]
        fade = self.entry_mode == 'fade'
        if current_price > recent_high:
            return 'SHORT' if fade else 'LONG'
        if current_price < recent_low:
            return 'LONG' if fade else 'SHORT'
        return None

    def should_enter(self, bar: pd.Series, lookback: pd.DataFrame,
                     current_time: pd.Timestamp) -> Optional[dict]:
        if self.state.position != 0:
            return None
        signal = self.check_entry_signal(bar, lookback)
        if signal is None:
            return None

        if self.max_trades_per_day is not None and self.state.trades_today >= self.max_trades_per_day:
            return None
        contracts = self.contracts_fixed if self.contracts_fixed is not None else (2 if self.rng.random_sample() < self.size2_prob else 1)
        # Wide stops, tight targets = lose more, win less
        target_points = self.rng.uniform(self.target_min, self.target_max)
        stop_points = self.rng.uniform(self.stop_min, self.stop_max)
        entry_price = bar['close']

        if signal == 'LONG':
            target_price = entry_price + target_points
            stop_price = entry_price - stop_points
        else:
            target_price = entry_price - target_points
            stop_price = entry_price + stop_points

        return self._apply_tilt({
            'side': signal, 'contracts': contracts,
            'entry_price': entry_price, 'target_price': target_price,
            'stop_price': stop_price, 'session': self._session(current_time),
        })

    def check_exit(self, bar: pd.Series, current_time: pd.Timestamp,
                   lookback: Optional[pd.DataFrame] = None) -> Optional[dict]:
        if self.state.position == 0 or self.state.current_trade is None:
            return None
        trade = self.state.current_trade
        high, low, close = bar['high'], bar['low'], bar['close']

        if trade.side == 'LONG':
            mfe = high - trade.entry_price
            mae = trade.entry_price - low
            unrealized_points = close - trade.entry_price
        else:
            mfe = trade.entry_price - low
            mae = high - trade.entry_price
            unrealized_points = trade.entry_price - close

        trade.max_favorable_excursion = max(trade.max_favorable_excursion, mfe)
        trade.max_adverse_excursion = max(trade.max_adverse_excursion, mae)
        unrealized_pnl = unrealized_points * self.point_value * trade.contracts
        self.state.pain_level = min(max(0, -unrealized_pnl / (STARTING_CAPITAL * 0.10)), 1.0)

        target_hit = stop_hit = False
        if trade.side == 'LONG':
            if high >= trade.target_price:
                target_hit = True
            if trade.stop_price is not None and low <= trade.stop_price:
                stop_hit = True
        else:
            if low <= trade.target_price:
                target_hit = True
            if trade.stop_price is not None and high >= trade.stop_price:
                stop_hit = True

        no_loss = self.state.day_mode == 'no_loss'

        # Fast move against us: reverse to go with the market (and yo-yo back on a snap-back)
        if (self._flip_on and not target_hit and self.state.flips_today < self.max_flips_per_day
                and self._adverse_speed(trade, close, lookback) >= self.flip_speed_pts):
            prob = self.flip_back_prob if trade.flip_count > 0 else self.flip_prob
            if self.rng.random_sample() < prob:
                return {'exit': True, 'exit_price': close, 'exit_reason': 'FLIP',
                        'mistake_type': 'flip',
                        'flip_into': self._build_flip(trade, close, current_time)}

        # "I'm not taking another loss today": stop hit -> pull it and hold
        if no_loss and stop_hit and not target_hit and not self.state.stop_removed:
            return {'exit': False, 'action': 'REMOVE_STOP', 'mistake_type': 'no_loss_hold'}

        # Cut winner short (fear)
        if not target_hit and not stop_hit and unrealized_points > 0:
            if self.cut_winner_prob > 0 and unrealized_points >= self.rng.uniform(self.cut_winner_min, self.cut_winner_max) and self.rng.random_sample() < self.cut_winner_prob:
                return {'exit': True, 'exit_price': close, 'exit_reason': 'EARLY_EXIT',
                        'mistake_type': 'cut_winner_short'}

        # Remove stop (denial) - can be prioritized to create larger losers
        if self.remove_before_drag and not target_hit and stop_hit and not self.state.stop_removed:
            if self.rng.random_sample() < self.remove_prob and self._mae_allows_remove(trade):
                return {'exit': False, 'action': 'REMOVE_STOP', 'mistake_type': 'remove_stop'}

        # Drag stop (hope) - very aggressive
        if not target_hit and stop_hit and not self.state.stop_removed:
            if self.rng.random_sample() < self.drag_prob:
                drag_points = self.rng.uniform(self.drag_min, self.drag_max)
                if trade.side == 'LONG':
                    new_stop = trade.stop_price - drag_points
                else:
                    new_stop = trade.stop_price + drag_points
                return {'exit': False, 'action': 'DRAG_STOP', 'new_stop': new_stop,
                        'mistake_type': 'drag_stop'}

        # Remove stop (denial)
        if not target_hit and stop_hit and not self.state.stop_removed:
            if self.rng.random_sample() < self.remove_prob and self._mae_allows_remove(trade):
                return {'exit': False, 'action': 'REMOVE_STOP', 'mistake_type': 'remove_stop'}

        # Panic exit with larger loss
        if not target_hit and not stop_hit and not no_loss:
            if self.state.pain_level > self.panic_pain_min and self.rng.random_sample() < self._panic_prob():
                return {'exit': True, 'exit_price': close, 'exit_reason': 'PANIC',
                        'mistake_type': 'panic'}

        if target_hit:
            return {'exit': True, 'exit_price': trade.target_price, 'exit_reason': 'TARGET'}
        if stop_hit:
            return {'exit': True, 'exit_price': trade.stop_price, 'exit_reason': 'STOP'}
        return None

    def apply_stop_drag(self, new_stop: float):
        self.state.current_trade.stop_price = new_stop
        self.state.stop_removed = False if self.multi_drag else False
        # in multi_drag mode keep stop active so it can be hit and dragged again
        if self.state.current_trade.mistake_type is None:
            self.state.current_trade.mistake_type = 'drag_stop'

    def apply_stop_remove(self):
        self.state.current_trade.stop_price = None
        self.state.stop_removed = True
        if self.state.current_trade.mistake_type is None:
            self.state.current_trade.mistake_type = 'remove_stop'

    def update_emotion(self, pnl: float):
        if pnl > 0:
            self.state.consecutive_wins += 1
            self.state.consecutive_losses = 0
            self.state.emotion = 'overconfident' if self.rng.random_sample() < 0.5 else 'greedy'
        else:
            self.state.consecutive_losses += 1
            self.state.consecutive_wins = 0
            self.state.emotion = 'angry' if self.rng.random_sample() < 0.6 else 'fearful'

    def should_revenge_trade(self, bar: pd.Series, current_time: pd.Timestamp) -> Optional[dict]:
        if self.state.position != 0 or self.state.last_trade_won:
            return None
        if self.rng.random_sample() < self._revenge_prob():
            contracts = 2 if self.rng.random_sample() < 0.5 else 1
            entry_price = bar['close']
            side = 'SHORT' if self.state.last_trade_side == 'LONG' else 'LONG'
            stop_points = self.rng.uniform(self.stop_min, self.stop_max)
            target_points = self.rng.uniform(self.target_min, self.target_max)
            if side == 'LONG':
                target_price = entry_price + target_points
                stop_price = entry_price - stop_points
            else:
                target_price = entry_price - target_points
                stop_price = entry_price + stop_points
            return self._apply_tilt({'side': side, 'contracts': contracts, 'entry_price': entry_price,
                    'target_price': target_price, 'stop_price': stop_price,
                    'is_revenge': True, 'session': self._session(current_time)})
        return None

    def enter_trade(self, entry_info: dict, current_time: pd.Timestamp):
        self.state.position = entry_info['contracts'] if entry_info['side'] == 'LONG' else -entry_info['contracts']
        self.state.contracts = entry_info['contracts']
        self.state.entry_price = entry_info['entry_price']
        self.state.entry_time = current_time
        slip_pts = self.slippage_points_per_side
        fill_entry = entry_info['entry_price'] + slip_pts if entry_info['side'] == 'LONG' else entry_info['entry_price'] - slip_pts
        trade = Trade(
            entry_time=current_time, side=entry_info['side'],
            contracts=entry_info['contracts'], entry_price=entry_info['entry_price'],
            fill_entry_price=fill_entry,
            target_price=entry_info['target_price'], stop_price=entry_info['stop_price'],
            session=entry_info.get('session', 'day'),
            tilt_level=entry_info.get('tilt_level', self.state.tilt),
            mindset=entry_info.get('mindset', 'normal'),
            flip_count=entry_info.get('flip_count', 0),
        )
        self.state.bars_in_trade = 0
        if entry_info.get('is_revenge'):
            trade.mistake_type = 'revenge'
        self.state.current_trade = trade

    def limit_price(self, side: str, target: float) -> float:
        """The tick a target limit order sits on: the first tick at or beyond the target (up for a LONG's sell,
        down for a SHORT's buy). A bar reaches the target exactly when it trades at this tick."""
        k = target / self.tick_size
        k = math.ceil(k - 1e-9) if side == 'LONG' else math.floor(k + 1e-9)
        return round(k * self.tick_size, 10)

    def exit_trade(self, exit_info: dict, current_time: pd.Timestamp):
        trade = self.state.current_trade
        if trade is None:
            return
        exit_price = exit_info['exit_price']
        trade.exit_time = current_time
        trade.exit_price = exit_price
        slip_pts = self.slippage_points_per_side
        exit_slip = slip_pts
        if exit_info.get('exit_reason') == 'TARGET' and getattr(self, 'target_limit', False):
            exit_price = self.limit_price(trade.side, exit_price)   # where the resting limit sits and fills
            trade.exit_price = exit_price
            exit_slip = 0.0
        trade.fill_exit_price = exit_price - exit_slip if trade.side == 'LONG' else exit_price + exit_slip
        trade.exit_reason = exit_info.get('exit_reason', 'UNKNOWN')
        exit_mistake = exit_info.get('mistake_type')
        if exit_mistake is not None:
            trade.mistake_type = exit_mistake
        if trade.side == 'LONG':
            points = trade.fill_exit_price - trade.fill_entry_price
        else:
            points = trade.fill_entry_price - trade.fill_exit_price
        gross_pnl = points * self.point_value * trade.contracts
        commission = COMMISSION_PER_CONTRACT * trade.contracts
        slippage_cost = (slip_pts + exit_slip) * self.point_value * trade.contracts
        net_pnl = gross_pnl - commission
        trade.pnl_gross = gross_pnl
        trade.commission = commission
        trade.slippage = slippage_cost
        trade.pnl_net = net_pnl
        self.state.trades.append(trade)
        self.cash += net_pnl
        self.state.last_trade_won = net_pnl > 0
        self.state.last_trade_side = trade.side
        self.state.daily_pnl += net_pnl
        self.update_emotion(net_pnl)
        self._update_tilt(net_pnl)
        self._check_day_mode()
        if trade.exit_reason == 'FLIP':
            self.state.flips_today += 1
        self.state.position = 0
        self.state.contracts = 0
        self.state.entry_price = 0.0
        self.state.entry_time = None
        self.state.target_price = None
        self.state.stop_price = None
        self.state.stop_removed = False
        self.state.current_trade = None
        self.state.trades_today += 1

    def on_bar(self, bar: pd.Series, lookback: pd.DataFrame,
               current_time: pd.Timestamp) -> Optional[dict]:
        bar_date = current_time.date()
        if self.state.last_day != bar_date:
            self.state.last_day = bar_date
            self.state.daily_pnl = 0.0
            self.state.trades_today = 0
            self.state.day_mode = None
            self.state.flips_today = 0

        if self.state.position != 0:
            self.state.bars_in_trade += 1
            exit_info = self.check_exit(bar, current_time, lookback)
            if exit_info is not None:
                if exit_info.get('exit'):
                    self.exit_trade(exit_info, current_time)
                    flip_into = exit_info.get('flip_into')
                    if flip_into is not None:
                        self.enter_trade(flip_into, current_time)
                        return {'action': 'FLIP', 'side': flip_into['side'],
                                'flip_count': flip_into['flip_count']}
                    if self.state.day_mode == 'quit':
                        return {'action': 'EXIT', 'reason': exit_info.get('exit_reason')}
                    revenge_info = self.should_revenge_trade(bar, current_time)
                    if revenge_info is not None:
                        self.enter_trade(revenge_info, current_time)
                        return {'action': 'REVENGE_ENTRY', 'side': revenge_info['side']}
                    return {'action': 'EXIT', 'reason': exit_info.get('exit_reason')}
                elif exit_info.get('action') == 'DRAG_STOP':
                    self.apply_stop_drag(exit_info['new_stop'])
                    return {'action': 'DRAG_STOP'}
                elif exit_info.get('action') == 'REMOVE_STOP':
                    self.apply_stop_remove()
                    if exit_info.get('mistake_type') == 'no_loss_hold':
                        self.state.current_trade.mindset = 'no_loss'
                        return {'action': 'REMOVE_STOP', 'reason': 'no_loss_hold'}
                    return {'action': 'REMOVE_STOP'}

        if self.state.position == 0:
            if self.max_trades_per_day is not None and self.state.trades_today >= self.max_trades_per_day:
                return None
            if self.state.day_mode == 'quit':
                return None
            revenge_info = self.should_revenge_trade(bar, current_time)
            if revenge_info is not None:
                self.enter_trade(revenge_info, current_time)
                return {'action': 'REVENGE_ENTRY', 'side': revenge_info['side']}
            entry_info = self.should_enter(bar, lookback, current_time)
            if entry_info is not None:
                self.enter_trade(entry_info, current_time)
                return {'action': 'ENTRY', 'side': entry_info['side']}
        return None

    def get_stats(self) -> dict:
        if not self.state.trades:
            return {'total_trades': 0, 'total_pnl_net': 0.0, 'avg_trade_net_pnl': 0.0,
                    'win_rate': 0.0, 'total_commission': 0.0, 'total_slippage': 0.0,
                    'max_drawdown': 0.0,
                    'starting_capital': self.starting_capital, 'ending_equity': self.cash,
                    'slippage_ticks_per_side': self.slippage_ticks_per_side}
        pnls = [t.pnl_net for t in self.state.trades]
        wins = [p for p in pnls if p > 0]
        losses = [p for p in pnls if p < 0]
        total_pnl = sum(pnls)
        total_commission = sum(t.commission for t in self.state.trades)
        total_slippage = sum(t.slippage for t in self.state.trades)
        equity = self.starting_capital
        peak = equity
        max_dd = 0.0
        for p in pnls:
            equity += p
            peak = max(peak, equity)
            max_dd = max(max_dd, peak - equity)
        mistake_counts = {}
        exit_counts = {}
        session_counts = {}
        mindset_counts = {}
        for t in self.state.trades:
            mindset_counts[t.mindset] = mindset_counts.get(t.mindset, 0) + 1
            if t.mistake_type:
                mistake_counts[t.mistake_type] = mistake_counts.get(t.mistake_type, 0) + 1
            exit_counts[t.exit_reason] = exit_counts.get(t.exit_reason, 0) + 1
            session_counts[t.session] = session_counts.get(t.session, 0) + 1
        return {
            'total_trades': len(pnls), 'total_pnl_net': total_pnl,
            'avg_trade_net_pnl': total_pnl / len(pnls), 'win_rate': len(wins) / len(pnls) * 100,
            'total_wins': len(wins), 'total_losses': len(losses),
            'total_commission': total_commission, 'total_slippage': total_slippage,
            'max_drawdown': max_dd,
            'starting_capital': self.starting_capital, 'ending_equity': self.cash,
            'mistake_counts': mistake_counts, 'exit_counts': exit_counts,
            'session_counts': session_counts,
            'mindset_counts': mindset_counts,
            'avg_win': float(np.mean(wins)) if wins else 0,
            'avg_loss': float(np.mean(losses)) if losses else 0,
            'largest_win': float(max(pnls)) if pnls else 0,
            'largest_loss': float(min(pnls)) if pnls else 0,
            'slippage_ticks_per_side': self.slippage_ticks_per_side,
        }
