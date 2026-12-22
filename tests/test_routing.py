"""Only CALLS/PUTS cards reach the signals channel; status notes go to updates."""

import asyncio
from datetime import timedelta

from conftest import OPEN
from ema_vwap import notifier
from ema_vwap.config import Settings
from ema_vwap.main import Watcher
from ema_vwap.signals import Reading, Signal


class FakePoster:
    def __init__(self):
        self.titles = []

    async def post(self, note):
        self.titles.append(note.title)
        return True


def test_status_notes_skip_the_signals_channel():
    signals, updates = FakePoster(), FakePoster()
    reading = Reading(at=OPEN + timedelta(seconds=5), bar_start=OPEN,
                      bar_end=OPEN + timedelta(minutes=3), price=601.0, ema=600.9, vwap=601.1)

    async def scenario():
        watcher = Watcher(Settings(), signals, updates)
        watcher.problem("Feed disconnected", "Lost the IB Gateway connection.")
        watcher.problem("Bars have stopped", "No bar update.")
        watcher.send(notifier.recovered("Feed reconnected"))
        watcher.send_signal(notifier.signal_card(
            Signal("SPY", "PUTS", reading, intrabar=True), ema_length=9, bar_minutes=3))
        await asyncio.sleep(0)

    asyncio.run(scenario())
    assert signals.titles == ["PUTS — SPY"]
    assert updates.titles == ["Feed disconnected", "Bars have stopped", "Feed reconnected"]
