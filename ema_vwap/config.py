"""Settings: tunables from config.yaml, secrets from .env.

Same split as options-scanner: config.yaml is committed and never holds a
secret; the webhook URL (a bearer credential) only ever comes from the
environment.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from dotenv import load_dotenv
from pydantic import BaseModel, ConfigDict, Field, field_validator

# Bar sizes IBKR serves as "<n> min(s)".
IB_MINUTE_BARS = {1, 2, 3, 5, 10, 15, 20, 30}

# Client ids already used on the shared Gateway: warrior_bot 11,
# options-scanner 12, its scripts 111/161, its probe 19.
TAKEN_CLIENT_IDS = {11, 12, 19, 111, 161}


class StrategyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml fails, not ignored

    symbol: str = "SPY"
    bar_minutes: int = 3
    ema_length: int = 9
    vwap_source: Literal["ohlc4", "hlc3", "close"] = "ohlc4"
    # True: regular-hours bars only, so the session VWAP starts at 09:30 ET,
    # as on a TradingView chart with extended hours off. False: the session
    # starts at 04:00 ET. Signals fire only in regular hours either way.
    rth_only: bool = True
    # Trading days of history loaded to warm the EMA up. It runs across days,
    # so a cold start would disagree with TradingView for the first ~45 bars.
    history_days: int = Field(default=3, ge=1, le=30)
    # When a cross counts. "close": judged once per bar, on the completed bar,
    # exactly as --replay and TradingView's ta.crossover mark it; the forming
    # bar never fires. "intrabar": every update of the forming bar, the moment
    # the live lines change sides -- faster, but it whipsaws while the EMA hugs
    # VWAP (12 alerts in 8 minutes on 2026-12-23, against none on bar closes).
    confirm_on: Literal["close", "intrabar"] = "close"
    # Intrabar only; 0 = off. See CrossDetector for exactly what this suppresses.
    min_seconds_between_signals: float = Field(default=0, ge=0)

    @field_validator("symbol")
    @classmethod
    def _upper(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("bar_minutes")
    @classmethod
    def _ib_bar(cls, value: int) -> int:
        if value not in IB_MINUTE_BARS:
            raise ValueError(f"bar_minutes must be one of {sorted(IB_MINUTE_BARS)}")
        return value

    @field_validator("ema_length")
    @classmethod
    def _length(cls, value: int) -> int:
        if value < 1:
            raise ValueError("ema_length must be at least 1")
        return value

    @property
    def ib_bar_size(self) -> str:
        return f"{self.bar_minutes} min" + ("s" if self.bar_minutes > 1 else "")

    def describe(self) -> str:
        source = {"ohlc4": "(O+H+L+C)/4", "hlc3": "(H+L+C)/3", "close": "close"}[self.vwap_source]
        hours = "regular hours" if self.rth_only else "extended hours"
        return (
            f"{self.symbol} {self.bar_minutes}-min · EMA({self.ema_length}) vs session VWAP "
            f"{source} · {hours}"
        )


class BrokerConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml fails, not ignored

    host: str = "127.0.0.1"
    port: int = 4002
    client_id: int = 13
    # 1 = live data. 3 = delayed (no subscription needed, 15 min late: useless
    # for signals, but enough to test the wiring).
    market_data_type: int = 1

    @field_validator("client_id")
    @classmethod
    def _free_id(cls, value: int) -> int:
        if value in TAKEN_CLIENT_IDS:
            raise ValueError(
                f"client_id {value} is already used on the shared Gateway "
                f"({sorted(TAKEN_CLIENT_IDS)}); IBKR refuses a second connection with it"
            )
        return value


class FeedConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml fails, not ignored

    # In market hours, no bar update for this long posts a warning: a silent
    # feed looks exactly like "no crosses today".
    stale_seconds: float = 60
    reconnect_seconds: float = 30


class LoggingConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml fails, not ignored

    level: str = "INFO"
    file: str = "logs/ema_vwap.log"


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid")  # a typo in config.yaml fails, not ignored

    strategy: StrategyConfig = StrategyConfig()
    broker: BrokerConfig = BrokerConfig()
    feed: FeedConfig = FeedConfig()
    logging: LoggingConfig = LoggingConfig()

    # From .env only.
    signals_webhook_url: str = ""   # CALLS/PUTS cards only
    critical_webhook_url: str = ""  # startup, shutdown and feed health
    owner_user_id: int | None = None


def load(path: str | Path = "config.yaml", env_file: str | Path = ".env") -> Settings:
    """Read config.yaml and .env. A missing config.yaml means all defaults."""
    load_dotenv(env_file)
    data: dict = {}
    path = Path(path)
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    for secret in ("signals_webhook_url", "critical_webhook_url", "owner_user_id"):
        if secret in data:
            raise ValueError(f"{secret} belongs in .env, not {path}")

    owner = os.environ.get("OWNER_USER_ID", "").strip()
    return Settings(
        **data,
        signals_webhook_url=os.environ.get("SIGNALS_WEBHOOK_URL", "").strip(),
        critical_webhook_url=os.environ.get("CRITICAL_WEBHOOK_URL", "").strip(),
        owner_user_id=int(owner) if owner else None,
    )
