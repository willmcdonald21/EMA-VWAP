"""EMA / VWAP cross detection.

PURE: no broker, no Discord, no wall clock (times are passed in).

    EMA crosses below VWAP  ->  PUTS
    EMA crosses above VWAP  ->  CALLS

Live, the check is intrabar: it runs on every update of the forming bar and
fires the moment the live EMA and the live VWAP change sides. The cost is
whipsaw -- the price can wobble across VWAP inside one 3-minute bar and fire
CALLS then PUTS. `min_seconds_between` damps that when it is set (see
CrossDetector).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from ema_vwap.indicators import Bar, Source, ema, session_vwap, source_fn

Direction = Literal["CALLS", "PUTS"]

ABOVE = 1
BELOW = -1


@dataclass(frozen=True)
class Reading:
    """Both indicators on the latest bar, at one moment."""

    at: datetime          # when this was observed (bar start for replay)
    bar_start: datetime
    bar_end: datetime
    price: float          # the bar's close so far: the last price
    ema: float
    vwap: float

    @property
    def side(self) -> int | None:
        """ABOVE, BELOW, or None for an exact tie."""
        if self.ema > self.vwap:
            return ABOVE
        if self.ema < self.vwap:
            return BELOW
        return None


@dataclass(frozen=True)
class Signal:
    symbol: str
    direction: Direction
    reading: Reading
    intrabar: bool

    @property
    def crossed(self) -> str:
        return "below" if self.direction == "PUTS" else "above"


def read_bars(
    bars: Sequence[Bar],
    *,
    ema_length: int,
    bar_minutes: int,
    vwap_source: Source = "ohlc4",
    at: datetime | None = None,
) -> list[Reading | None]:
    """One Reading per bar, or None where either indicator has no value yet."""
    closes = [bar.close for bar in bars]
    emas = ema(closes, ema_length)
    vwaps = session_vwap(bars, source_fn(vwap_source))
    readings: list[Reading | None] = []
    for bar, e, v in zip(bars, emas, vwaps):
        if e is None or v is None:
            readings.append(None)
            continue
        readings.append(
            Reading(
                at=at or bar.start,
                bar_start=bar.start,
                bar_end=bar.end(bar_minutes),
                price=bar.close,
                ema=e,
                vwap=v,
            )
        )
    return readings


def latest_reading(
    bars: Sequence[Bar],
    *,
    ema_length: int,
    bar_minutes: int,
    vwap_source: Source = "ohlc4",
    at: datetime,
) -> Reading | None:
    """The reading on the last (possibly still forming) bar."""
    if not bars:
        return None
    return read_bars(
        bars, ema_length=ema_length, bar_minutes=bar_minutes, vwap_source=vwap_source, at=at
    )[-1]


class CrossDetector:
    """Tracks which side of VWAP the EMA is on and reports each change.

    * The first reading only sets the side and never fires, so a restart in
      the middle of the day does not announce a cross that happened earlier.
    * An exact tie keeps the previous side: touching VWAP is not a cross.
    * `min_seconds_between` (0 = off): after a signal, a cross back within
      this many seconds is held, not fired, and the side is left unchanged.
      If the EMA is still on the new side once the time is up, it fires then;
      if it has gone back, nothing fires. So a wobble is suppressed but a
      real reversal is only delayed, never lost.
    """

    def __init__(self, symbol: str, *, min_seconds_between: float = 0.0):
        self.symbol = symbol
        self.min_seconds_between = min_seconds_between
        self.side: int | None = None
        self.last_signal_at: datetime | None = None

    def update(self, reading: Reading, *, intrabar: bool = True) -> Signal | None:
        side = reading.side
        if side is None:
            return None
        if self.side is None:
            self.side = side
            return None
        if side == self.side:
            return None
        if (
            self.min_seconds_between > 0
            and self.last_signal_at is not None
            and (reading.at - self.last_signal_at).total_seconds() < self.min_seconds_between
        ):
            return None
        self.side = side
        self.last_signal_at = reading.at
        direction: Direction = "CALLS" if side == ABOVE else "PUTS"
        return Signal(self.symbol, direction, reading, intrabar)


def crosses_at_close(
    bars: Sequence[Bar],
    *,
    symbol: str,
    ema_length: int,
    bar_minutes: int,
    vwap_source: Source = "ohlc4",
) -> list[Signal]:
    """Every cross judged on completed bars, as TradingView's `ta.crossover`
    and `ta.crossunder` would mark them. Used by --replay: history has no
    intrabar data, so this is the closest thing to check the live bot against.
    """
    detector = CrossDetector(symbol)
    signals: list[Signal] = []
    for reading in read_bars(
        bars, ema_length=ema_length, bar_minutes=bar_minutes, vwap_source=vwap_source
    ):
        if reading is None:
            continue
        signal = detector.update(reading, intrabar=False)
        if signal is not None:
            signals.append(signal)
    return signals
