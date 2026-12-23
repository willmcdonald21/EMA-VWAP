"""Close mode: a cross is judged once per completed bar, like --replay."""

from datetime import timedelta

import pytest

from conftest import OPEN, flat_bars
from ema_vwap import main
from ema_vwap.config import Settings
from ema_vwap.indicators import Bar
from ema_vwap.main import Watcher
from ema_vwap.notifier import signal_card
from ema_vwap.signals import Reading, Signal, crosses_at_close

# The known path from test_replay.py: on bar closes, PUTS at bar 8 and CALLS
# at bar 12 (EMA(3), equal-volume VWAP). One extra bar so bar 12 completes.
PRICES = [10, 10, 10, 11, 12, 13, 12, 11, 10, 9, 8, 12, 14, 14]


@pytest.fixture
def clock(monkeypatch):
    state = {"now": OPEN}
    monkeypatch.setattr(main, "now_et", lambda: state["now"])
    return state


def make_watcher():
    return Watcher(Settings(strategy={"ema_length": 3}), None)


def test_live_close_mode_matches_replay(clock):
    bars = flat_bars(PRICES)
    watcher = make_watcher()
    fired = []
    for i in range(len(bars)):
        # Several updates while bar i forms; only the first after a close judges.
        for seconds in (5, 60, 170):
            clock["now"] = bars[i].start + timedelta(seconds=seconds)
            signal = watcher.on_bars(bars[: i + 1])
            if signal is not None:
                fired.append((signal.reading.bar_start, signal.direction))

    expected = [
        (s.reading.bar_start, s.direction)
        for s in crosses_at_close(bars, symbol="SPY", ema_length=3, bar_minutes=3)
    ]
    assert fired == expected == [(bars[8].start, "PUTS"), (bars[12].start, "CALLS")]


def test_a_flip_inside_the_forming_bar_fires_nothing(clock):
    bars = flat_bars(PRICES[:8])  # EMA well above VWAP, side set to above
    watcher = make_watcher()
    clock["now"] = bars[-1].start + timedelta(seconds=5)
    assert watcher.on_bars(bars) is None

    forming_start = bars[-1].end(3)
    for seconds, price in ((10, 1.0), (40, 50.0), (90, 1.0)):
        clock["now"] = forming_start + timedelta(seconds=seconds)
        forming = Bar(forming_start, price, price, price, price, 100.0)
        assert watcher.on_bars(bars + [forming]) is None
    assert watcher.detector.side == 1  # still above: the forming bar never counted


def test_a_cross_missed_while_down_is_not_alerted_late(clock):
    bars = flat_bars(PRICES)
    watcher = make_watcher()
    clock["now"] = bars[7].start + timedelta(seconds=5)
    watcher.on_bars(bars[:8])  # side set to above on bar 6

    # Down through bars 7-11; back while bar 12 forms. The PUTS on bar 8 is old.
    clock["now"] = bars[12].start + timedelta(seconds=5)
    assert watcher.on_bars(bars[:13], live=False) is None
    assert watcher.detector.side == -1  # the side caught up silently

    # The CALLS on bar 12 is current and alerts.
    clock["now"] = bars[13].start + timedelta(seconds=5)
    signal = watcher.on_bars(bars[:14])
    assert signal is not None and signal.direction == "CALLS"


def test_close_card_names_the_bar_close():
    r = Reading(at=OPEN + timedelta(minutes=3, seconds=4), bar_start=OPEN,
                bar_end=OPEN + timedelta(minutes=3), price=601.18, ema=601.22, vwap=601.25)
    embed = signal_card(Signal("SPY", "PUTS", r, intrabar=False), ema_length=9,
                        bar_minutes=3).to_webhook_embed()
    assert "on the 3-min bar close (09:33 ET)" in embed["description"]


def test_close_is_the_default():
    assert Settings().strategy.confirm_on == "close"
