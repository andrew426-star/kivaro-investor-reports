"""CME equity futures (ES) trading hours, as far as the live runner needs them.

ES trades Sunday 18:00 ET to Friday 17:00 ET with a daily halt 17:00-18:00 ET. Orders sent during the halt or
the weekend are rejected ("Market state is Closed"), so a run that is told to stop then must flatten earlier.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
CLOSE = time(17, 0)
REOPEN = time(18, 0)
FLATTEN_LEAD = timedelta(minutes=10)    # last chance to flatten: 16:50 ET (the sim refused orders at 16:58 on 11 Dec)


def is_open(when: datetime) -> bool:
    t = when.astimezone(ET)
    wd, tod = t.weekday(), t.time()          # Mon=0 .. Sun=6
    if wd == 5:                               # Saturday
        return False
    if wd == 6:                               # Sunday: opens 18:00
        return tod >= REOPEN
    if wd == 4:                               # Friday: closes 17:00 for the weekend
        return tod < CLOSE
    return not (CLOSE <= tod < REOPEN)        # Mon-Thu daily halt


def last_close_before(when: datetime) -> datetime:
    """The most recent 17:00 ET close at or before `when` (when `when` is in a halt or the weekend)."""
    t = when.astimezone(ET)
    d = t.date()
    while True:
        close = datetime.combine(d, CLOSE, tzinfo=ET)
        if close <= t and d.weekday() <= 4:
            return close
        d -= timedelta(days=1)


def effective_stop(stop_at: datetime, always_open: bool = False) -> datetime:
    """When to stop (and flatten) so the flatten order can still fill.

    If `stop_at` is while the market is open it is used as is. If it falls in the daily halt or the weekend,
    the run stops FLATTEN_LEAD before the close that started that halt (e.g. 17:00 -> 16:50 ET).
    always_open: every market in the run trades around the clock (CME crypto), so `stop_at` stands."""
    if always_open:
        return stop_at
    if is_open(stop_at):
        # also pull back a stop in the last few minutes before a close, so the flatten has time to fill
        t = stop_at.astimezone(ET)
        close_today = datetime.combine(t.date(), CLOSE, tzinfo=ET)
        if t.weekday() <= 4 and close_today - FLATTEN_LEAD < t < close_today:
            return close_today - FLATTEN_LEAD
        return stop_at
    return last_close_before(stop_at) - FLATTEN_LEAD
