"""A dead bar subscription is rebuilt, not just reported."""

import asyncio
from datetime import timedelta

import pytest

from conftest import OPEN, flat_bars
from ema_vwap import main
from ema_vwap.config import BrokerConfig, Settings, StrategyConfig
from ema_vwap.feed import BarFeed
from ema_vwap.main import Watcher


class FakePoster:
    def __init__(self):
        self.titles = []

    async def post(self, note):
        self.titles.append(note.title)
        return True


@pytest.fixture
def clock(monkeypatch):
    """A settable 'now' for main.py, inside regular hours by default."""
    state = {"now": OPEN + timedelta(minutes=30)}
    monkeypatch.setattr(main, "now_et", lambda: state["now"])
    return state


def make_watcher():
    critical = FakePoster()
    return Watcher(Settings(), None, critical), critical


def test_staleness_marks_the_feed_dead_and_keeps_rearming(clock):
    async def scenario():
        watcher, critical = make_watcher()
        watcher.subscribed()
        clock["now"] += timedelta(seconds=61)
        watcher.check_staleness(clock["now"])
        assert watcher.feed_dead.is_set()

        # The run loop resubscribes; the new stream is dead too.
        watcher.subscribed()
        assert not watcher.feed_dead.is_set()
        clock["now"] += timedelta(seconds=61)
        watcher.check_staleness(clock["now"])
        assert watcher.feed_dead.is_set()
        await asyncio.sleep(0)
        return critical.titles

    # Reported once, retried every time.
    assert asyncio.run(scenario()) == ["Bars have stopped"]


def test_no_false_alarm_at_the_open(clock):
    """Bars are regular-hours only, so the last update before 09:30 is from
    the evening before; that is not a dead feed."""
    async def scenario():
        watcher, critical = make_watcher()
        watcher.last_update = OPEN - timedelta(hours=15)
        clock["now"] = OPEN + timedelta(seconds=5)
        watcher.check_staleness(clock["now"])
        await asyncio.sleep(0)
        return watcher.feed_dead.is_set(), critical.titles

    assert asyncio.run(scenario()) == (False, [])


def test_ibkr_dead_subscription_codes_mark_the_feed_dead():
    reasons = []
    feed = BarFeed(BrokerConfig(), StrategyConfig(), on_dead=reasons.append)
    feed._on_error(5, 2104, "Market data farm connection is OK", None)
    feed._on_error(5, 10182, "Failed to request live updates (disconnected).", None)
    feed._on_error(-1, 1101, "Connectivity restored - data lost.", None)
    assert len(reasons) == 2
    assert "10182" in reasons[0] and "1101" in reasons[1]


def test_history_from_a_resubscribe_does_not_claim_bars_are_flowing(clock):
    async def scenario():
        watcher, critical = make_watcher()
        watcher.stale_reported = True
        watcher.on_bars(flat_bars([600.0] * 12), live=False)
        await asyncio.sleep(0)
        assert critical.titles == []
        watcher.on_bars(flat_bars([600.0] * 12))  # a live update
        await asyncio.sleep(0)
        return critical.titles

    assert asyncio.run(scenario()) == ["Bars flowing again"]


class FakeFeed:
    """Stands in for BarFeed in run(): counts subscribes, never disconnects."""

    instances = []

    def __init__(self, broker, strategy, *, on_problem=None, on_dead=None):
        self.on_dead = on_dead
        self.subscribes = 0
        FakeFeed.instances.append(self)

    async def connect(self):
        pass

    def on_disconnect(self, callback):
        pass

    async def subscribe(self, on_bars):
        self.subscribes += 1
        if self.subscribes == 1:
            # IBKR drops the live stream shortly after the first subscribe.
            asyncio.get_running_loop().call_later(0.01, self.on_dead, "IBKR error 10182")
        return flat_bars([600.0] * 12)

    async def disconnect(self):
        pass


def test_run_resubscribes_after_the_subscription_dies(monkeypatch, clock):
    FakeFeed.instances.clear()
    monkeypatch.setattr(main, "BarFeed", FakeFeed)
    monkeypatch.setattr(main, "is_market_open", lambda moment=None: True)
    settings = Settings(feed={"reconnect_seconds": 0.01, "stale_seconds": 60})

    async def scenario():
        task = asyncio.create_task(main.run(settings, post=False))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if FakeFeed.instances and FakeFeed.instances[0].subscribes >= 2:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())
    assert FakeFeed.instances[0].subscribes >= 2
