from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from ema_vwap.indicators import Bar

ET = ZoneInfo("America/New_York")
OPEN = datetime(2026, 12, 9, 9, 30, tzinfo=ET)


def flat_bars(prices, *, start=OPEN, minutes=3, volume=100.0):
    """Bars with open = high = low = close, so ohlc4 is the price itself."""
    return [
        Bar(start + timedelta(minutes=minutes * i), p, p, p, p, volume)
        for i, p in enumerate(prices)
    ]


@pytest.fixture
def et():
    return ET
