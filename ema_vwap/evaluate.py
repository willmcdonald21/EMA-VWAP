"""How well bar-close alerts would have worked as 0DTE scalps.

PURE: bars and signals in, numbers out.

For each alert the entry is the signal bar's close, the price when the card
goes out. Every move is signed in the alert's direction (a CALLS alert gains
when SPY rises, a PUTS alert when it falls) and measured in SPY dollars:

    short   the close `short_minutes` later (2 bars on 3-min bars: 6 minutes;
            3-min bars cannot give exactly 5)
    long    the close `long_minutes` later (5 bars: 15 minutes)
    best    the furthest SPY went the right way within the long window
    worst   the furthest it went the wrong way within the long window

A window that would run past the session close is cut there; a horizon the
session does not reach is None and is left out of the summary.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from ema_vwap.indicators import Bar
from ema_vwap.signals import Signal


@dataclass(frozen=True)
class Outcome:
    signal: Signal
    entry: float
    short: float | None
    long: float | None
    best: float | None
    worst: float | None


@dataclass(frozen=True)
class Summary:
    alerts: int
    days: int
    short_n: int
    short_right: int
    short_avg: float | None
    long_n: int
    long_right: int
    long_avg: float | None
    best_avg: float | None
    worst_avg: float | None

    @property
    def per_day(self) -> float:
        return self.alerts / self.days if self.days else 0.0


def horizon_bars(minutes: float, bar_minutes: int) -> int:
    """Whole bars covering at least `minutes`."""
    return max(1, math.ceil(minutes / bar_minutes))


def outcomes(
    bars: Sequence[Bar],
    signals: Sequence[Signal],
    *,
    bar_minutes: int,
    short_minutes: float = 5,
    long_minutes: float = 15,
) -> list[Outcome]:
    short_k = horizon_bars(short_minutes, bar_minutes)
    long_k = horizon_bars(long_minutes, bar_minutes)
    position = {bar.start: i for i, bar in enumerate(bars)}
    results: list[Outcome] = []
    for signal in signals:
        i = position.get(signal.reading.bar_start)
        if i is None:
            continue
        entry = bars[i].close
        sign = 1.0 if signal.direction == "CALLS" else -1.0
        day = bars[i].start.date()
        after = [bar for bar in bars[i + 1 : i + 1 + long_k] if bar.start.date() == day]

        def move_at(k: int) -> float | None:
            return sign * (after[k - 1].close - entry) if len(after) >= k else None

        best = worst = None
        if after:
            if sign > 0:
                best = max(bar.high for bar in after) - entry
                worst = min(bar.low for bar in after) - entry
            else:
                best = entry - min(bar.low for bar in after)
                worst = entry - max(bar.high for bar in after)
        results.append(Outcome(signal, entry, move_at(short_k), move_at(long_k), best, worst))
    return results


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def summarize(results: Sequence[Outcome], *, days: int) -> Summary:
    short = [r.short for r in results if r.short is not None]
    long = [r.long for r in results if r.long is not None]
    return Summary(
        alerts=len(results),
        days=days,
        short_n=len(short),
        short_right=sum(1 for m in short if m > 0),
        short_avg=_mean(short),
        long_n=len(long),
        long_right=sum(1 for m in long if m > 0),
        long_avg=_mean(long),
        best_avg=_mean([r.best for r in results if r.best is not None]),
        worst_avg=_mean([r.worst for r in results if r.worst is not None]),
    )
