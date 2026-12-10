"""The two indicators, written to match TradingView's built-ins.

PURE: no broker, no Discord, no clock. Everything takes a list of bars and
returns one value per bar, so the live feed, the replay and the tests all run
exactly the same arithmetic.

* EMA   -- TradingView `ta.ema(close, 9)`: alpha = 2 / (length + 1), seeded
           with the simple average of the first `length` closes. It runs
           continuously across days; nothing resets it at the open.
* VWAP  -- TradingView's VWAP with anchor "Session" and source (O+H+L+C)/4:
           sum(source x volume) / sum(volume) over the bars of the current
           session, restarting on the first bar of each new session.

The bar being formed right now is just the last bar in the list, with its
high/low/close/volume so far. Recomputing on every update is what makes the
values match a live TradingView chart, which repaints the forming bar too.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Literal

Source = Literal["ohlc4", "hlc3", "close"]


@dataclass(frozen=True)
class Bar:
    """One candle. `start` is tz-aware, in America/New_York."""

    start: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def end(self, minutes: int) -> datetime:
        return self.start + timedelta(minutes=minutes)


def ohlc4(bar: Bar) -> float:
    return (bar.open + bar.high + bar.low + bar.close) / 4.0


def hlc3(bar: Bar) -> float:
    return (bar.high + bar.low + bar.close) / 3.0


def source_fn(name: Source) -> Callable[[Bar], float]:
    if name == "ohlc4":
        return ohlc4
    if name == "hlc3":
        return hlc3
    if name == "close":
        return lambda bar: bar.close
    raise ValueError(f"unknown VWAP source {name!r}")


def ema(values: Sequence[float], length: int) -> list[float | None]:
    """Exponential moving average, TradingView-style.

    None for the first `length - 1` values (not enough data yet), the simple
    average of the first `length` values at index `length - 1`, then
    `alpha * value + (1 - alpha) * previous`.
    """
    if length < 1:
        raise ValueError("EMA length must be at least 1")
    out: list[float | None] = [None] * len(values)
    if len(values) < length:
        return out
    alpha = 2.0 / (length + 1)
    previous = sum(values[:length]) / length
    out[length - 1] = previous
    for i in range(length, len(values)):
        previous = alpha * values[i] + (1.0 - alpha) * previous
        out[i] = previous
    return out


def session_vwap(
    bars: Sequence[Bar],
    source: Callable[[Bar], float] = ohlc4,
    session_key: Callable[[Bar], date] = lambda bar: bar.start.date(),
) -> list[float | None]:
    """Session-anchored VWAP, one value per bar.

    A new session starts whenever `session_key` changes. The default, the
    bar's date in Eastern, is right for regular-hours bars and for extended
    hours alike (04:00-20:00 ET never crosses midnight).

    None while the session has seen no volume. Volume units do not matter:
    any constant factor (IBKR reports some feeds in lots of 100) cancels out.
    """
    out: list[float | None] = []
    current: date | None = None
    weighted = 0.0
    volume = 0.0
    for bar in bars:
        key = session_key(bar)
        if key != current:
            current, weighted, volume = key, 0.0, 0.0
        weighted += source(bar) * bar.volume
        volume += bar.volume
        out.append(weighted / volume if volume > 0 else None)
    return out
