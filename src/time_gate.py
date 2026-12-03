"""Determines the current trading phase in US Eastern time, regardless of the host machine's local timezone.

Phases (ET):
  before 09:45      outside_hours  -- the 15-minute opening range is still forming
  09:45 - 09:50     manage_only
  09:50 - 11:30     entries_allowed (opening-range retest entries only make sense early)
  11:30 - close-9m  manage_only
  close-9m - close  force_close
Knows NYSE full holidays and 1:00pm ET early closes (see the tables below); on an
early-close day the force-close window moves with the close (12:51-13:00), and entries
also stop at least 30 minutes before the close.

The tables cover 2026-2027 and must be extended each year from NYSE's official calendar
(nyse.com/markets/hours-calendars). phase() logs a warning once the date is past the table.
"""
import sys
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")

MARKET_OPEN = time(9, 45)                 # first 15 minutes = opening range, never traded
MANAGE_ONLY_AM_END = time(9, 50)
ENTRIES_CUTOFF = time(11, 30)
NORMAL_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
ENTRIES_STOP_BEFORE_CLOSE = timedelta(minutes=30)
FORCE_CLOSE_BEFORE_CLOSE = timedelta(minutes=9)

# Normal-day boundaries, kept for anything that reads them directly.
ENTRIES_END = ENTRIES_CUTOFF
MANAGE_ONLY_PM_END = time(15, 51)
FORCE_CLOSE_END = NORMAL_CLOSE

# NYSE full-day closures.
NYSE_HOLIDAYS = {
    # 2026
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    # 2027
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}

# NYSE 1:00pm ET early closes.
NYSE_EARLY_CLOSES = {
    date(2026, 11, 27), date(2026, 12, 24),
    date(2027, 11, 26),
}

CALENDAR_LAST_YEAR = 2027
_warned_stale = False


def now_et() -> datetime:
    return datetime.now(ET)


def market_close(d: date):
    """Today's NYSE close time in ET, or None if the market is closed all day."""
    if d.weekday() >= 5 or d in NYSE_HOLIDAYS:
        return None
    return EARLY_CLOSE if d in NYSE_EARLY_CLOSES else NORMAL_CLOSE


def _minus(t: time, delta: timedelta) -> time:
    return (datetime.combine(date.min, t) - delta).time()


def phase(now: datetime = None) -> str:
    """Returns one of: outside_hours, manage_only, entries_allowed, force_close."""
    global _warned_stale
    now = now or now_et()
    if now.year > CALENDAR_LAST_YEAR and not _warned_stale:
        print(f"WARNING: time_gate holiday/early-close tables end in {CALENDAR_LAST_YEAR}; "
              f"update src/time_gate.py from NYSE's calendar.", file=sys.stderr)
        _warned_stale = True

    close = market_close(now.date())
    if close is None:
        return "outside_hours"
    t = now.time()
    if t < MARKET_OPEN or t >= close:
        return "outside_hours"
    if t < MANAGE_ONLY_AM_END:
        return "manage_only"
    if t < min(ENTRIES_CUTOFF, _minus(close, ENTRIES_STOP_BEFORE_CLOSE)):
        return "entries_allowed"
    if t < _minus(close, FORCE_CLOSE_BEFORE_CLOSE):
        return "manage_only"
    return "force_close"


def today_et_date_str(now: datetime = None) -> str:
    now = now or now_et()
    return now.strftime("%Y-%m-%d")


# The previous strategy's ("Trend Join Long") entry window, kept for backtest/run_backtest.py.
ENTRIES_START_OLD = time(10, 5)
ENTRIES_END_OLD = time(15, 30)
