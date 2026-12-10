from datetime import timedelta

from conftest import OPEN
from ema_vwap.signals import CrossDetector, Reading


def reading(ema, vwap, seconds=0):
    at = OPEN + timedelta(seconds=seconds)
    return Reading(at=at, bar_start=OPEN, bar_end=OPEN + timedelta(minutes=3),
                   price=ema, ema=ema, vwap=vwap)


def test_first_reading_sets_the_side_without_firing():
    d = CrossDetector("SPY")
    assert d.update(reading(10.0, 9.0)) is None
    assert d.update(reading(10.1, 9.0)) is None


def test_cross_below_is_puts_and_above_is_calls():
    d = CrossDetector("SPY")
    d.update(reading(10.0, 9.0))
    puts = d.update(reading(8.9, 9.0))
    assert puts is not None and puts.direction == "PUTS" and puts.crossed == "below"
    calls = d.update(reading(9.2, 9.0))
    assert calls is not None and calls.direction == "CALLS" and calls.crossed == "above"
    assert calls.symbol == "SPY" and calls.intrabar


def test_a_tie_is_not_a_cross():
    d = CrossDetector("SPY")
    d.update(reading(10.0, 9.0))
    assert d.update(reading(9.0, 9.0)) is None  # touches VWAP
    assert d.update(reading(9.5, 9.0)) is None  # back above: never crossed


def test_a_tie_on_the_first_reading_does_not_set_a_side():
    d = CrossDetector("SPY")
    assert d.update(reading(9.0, 9.0)) is None
    assert d.side is None
    assert d.update(reading(8.0, 9.0)) is None  # first real side
    assert d.update(reading(9.5, 9.0)).direction == "CALLS"


def test_intrabar_whipsaw_fires_both_ways_when_unthrottled():
    d = CrossDetector("SPY")
    d.update(reading(10.0, 9.0, 0))
    assert d.update(reading(8.9, 9.0, 5)).direction == "PUTS"
    assert d.update(reading(9.1, 9.0, 10)).direction == "CALLS"


def test_throttle_holds_a_quick_reversal_and_fires_it_if_it_holds():
    d = CrossDetector("SPY", min_seconds_between=60)
    d.update(reading(10.0, 9.0, 0))
    assert d.update(reading(8.9, 9.0, 5)).direction == "PUTS"
    assert d.update(reading(9.1, 9.0, 10)) is None      # held
    calls = d.update(reading(9.1, 9.0, 70))              # still above after 60s
    assert calls is not None and calls.direction == "CALLS"


def test_throttle_drops_a_wobble_that_reverts():
    d = CrossDetector("SPY", min_seconds_between=60)
    d.update(reading(10.0, 9.0, 0))
    assert d.update(reading(8.9, 9.0, 5)).direction == "PUTS"
    assert d.update(reading(9.1, 9.0, 10)) is None      # held
    assert d.update(reading(8.8, 9.0, 20)) is None      # back below: nothing to say
    assert d.update(reading(8.7, 9.0, 90)) is None
