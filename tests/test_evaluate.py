"""Scalp outcomes of an alert, worked by hand."""

from datetime import timedelta

from conftest import OPEN
from ema_vwap.evaluate import horizon_bars, outcomes, summarize
from ema_vwap.indicators import Bar
from ema_vwap.signals import Reading, Signal


def bar(i, o, h, l, c, start=OPEN):
    return Bar(start + timedelta(minutes=3 * i), o, h, l, c, 100.0)


def signal_on(b, direction):
    r = Reading(at=b.start, bar_start=b.start, bar_end=b.end(3), price=b.close, ema=0, vwap=0)
    return Signal("SPY", direction, r, intrabar=False)


# Entry bar closes at 100. Next five bars: closes 101, 102, 99, 98, 103.
BARS = [
    bar(0, 100, 100, 100, 100),
    bar(1, 100, 101.5, 99.5, 101),
    bar(2, 101, 102.5, 100.5, 102),  # +6 min
    bar(3, 102, 102, 98.5, 99),
    bar(4, 99, 99.5, 97.0, 98),
    bar(5, 98, 104.0, 98, 103),      # +15 min
]


def test_horizons_on_three_minute_bars():
    assert horizon_bars(5, 3) == 2 and horizon_bars(15, 3) == 5


def test_calls_outcome():
    (r,) = outcomes(BARS, [signal_on(BARS[0], "CALLS")], bar_minutes=3)
    assert r.entry == 100
    assert r.short == 2 and r.long == 3
    assert r.best == 4.0 and r.worst == -3.0


def test_puts_outcome_is_signed_the_other_way():
    (r,) = outcomes(BARS, [signal_on(BARS[0], "PUTS")], bar_minutes=3)
    assert r.short == -2 and r.long == -3
    assert r.best == 3.0 and r.worst == -4.0


def test_window_stops_at_the_session_close():
    next_day = OPEN + timedelta(days=1)
    bars = BARS[:3] + [bar(0, 50, 60, 40, 55, start=next_day)]
    (r,) = outcomes(bars, [signal_on(bars[0], "CALLS")], bar_minutes=3)
    assert r.short == 2 and r.long is None  # the next day's bar is not used
    assert r.best == 2.5


def test_summary():
    results = outcomes(
        BARS, [signal_on(BARS[0], "CALLS"), signal_on(BARS[0], "PUTS")], bar_minutes=3
    )
    s = summarize(results, days=2)
    assert (s.alerts, s.per_day) == (2, 1.0)
    assert (s.short_n, s.short_right, s.short_avg) == (2, 1, 0.0)
    assert (s.long_n, s.long_right) == (2, 1)
