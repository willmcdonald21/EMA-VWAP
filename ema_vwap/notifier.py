"""Discord cards for signals and feed health.

`Notification` has the three members that the copied `webhook.py` reads
(`to_webhook_embed`, `mentions_owner`, `to_text`), so its WebhookNotifier
posts these unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

from ema_vwap.signals import Reading, Signal


class Level(str, Enum):
    CALLS = "calls"
    PUTS = "puts"
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"

    @property
    def color(self) -> int:
        return {
            Level.CALLS: 0x2ECC71,     # green
            Level.PUTS: 0xE74C3C,      # red
            Level.INFO: 0x3498DB,      # blue
            Level.WARNING: 0xF1C40F,   # yellow
            Level.CRITICAL: 0xE74C3C,  # red
        }[self]


@dataclass
class Notification:
    level: Level
    title: str
    description: str = ""
    fields: list[tuple[str, str, bool]] = field(default_factory=list)
    ping: bool = False
    # A one-glance status notice: title and description, the fields folded
    # into one line, no footer. Used for everything but signal cards.
    compact: bool = False

    def add(self, name: str, value: object, inline: bool = True) -> "Notification":
        self.fields.append((name, str(value), inline))
        return self

    @property
    def mentions_owner(self) -> bool:
        return self.ping

    def to_webhook_embed(self) -> dict:
        if self.compact:
            folded = " · ".join(f"{name}: {value}" for name, value, _ in self.fields)
            embed = {"title": self.title, "color": self.level.color}
            description = "\n".join(part for part in (self.description, folded) if part)
            if description:
                embed["description"] = description
            return embed
        embed: dict = {
            "title": self.title,
            "color": self.level.color,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "footer": {"text": "ema-vwap · signal only, no orders"},
        }
        if self.description:
            embed["description"] = self.description
        if self.fields:
            embed["fields"] = [
                {"name": name, "value": value, "inline": inline}
                for name, value, inline in self.fields
            ]
        return embed

    def to_text(self) -> str:
        parts = [f"[{self.level.value}] {self.title}"]
        if self.description:
            parts.append(self.description)
        parts.extend(f"{name}: {value}" for name, value, _ in self.fields)
        return " | ".join(parts)


def _price(value: float) -> str:
    return f"{value:.2f}"


def _et(moment: datetime, with_seconds: bool = True) -> str:
    return moment.strftime("%H:%M:%S ET" if with_seconds else "%H:%M ET")


def _reading_fields(note: Notification, reading: Reading) -> Notification:
    return (
        note.add("Price", _price(reading.price))
        .add("EMA", _price(reading.ema))
        .add("VWAP", _price(reading.vwap))
        .add("Time", _et(reading.at))
    )


def signal_card(signal: Signal, *, ema_length: int, bar_minutes: int) -> Notification:
    reading = signal.reading
    if signal.intrabar:
        when = f"intrabar, {bar_minutes}-min bar closes {_et(reading.bar_end, with_seconds=False)}"
    else:
        when = (
            f"on the {bar_minutes}-min bar close "
            f"({_et(reading.bar_end, with_seconds=False)})"
        )
    note = Notification(
        level=Level.CALLS if signal.direction == "CALLS" else Level.PUTS,
        title=f"{signal.direction} — {signal.symbol}",
        description=f"EMA({ema_length}) crossed **{signal.crossed}** VWAP · {when}",
    )
    return _reading_fields(note, reading)


def startup(*, describe: str, session: str, reading: Reading | None) -> Notification:
    note = Notification(level=Level.INFO, title="EMA/VWAP watcher online", description=describe,
                        compact=True)
    note.add("Session", session, inline=False)
    if reading is not None:
        side = "above" if reading.ema > reading.vwap else "below" if reading.ema < reading.vwap else "on"
        note.add("Now", f"EMA {side} VWAP", inline=False)
        _reading_fields(note, reading)
    return note


def warning(title: str, detail: str, *, ping: bool = False) -> Notification:
    return Notification(compact=True,
        level=Level.CRITICAL if ping else Level.WARNING, title=title, description=detail, ping=ping
    )


def recovered(title: str, detail: str = "") -> Notification:
    return Notification(level=Level.INFO, title=title, description=detail, compact=True)
