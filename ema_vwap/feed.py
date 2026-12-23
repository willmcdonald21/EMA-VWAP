"""SPY bars from IB Gateway.

One request does both jobs: `reqHistoricalData(..., keepUpToDate=True)`
returns the last few days of bars, which warm the EMA up, and then keeps
updating the bar being formed every few seconds, which is what the intrabar
check runs on. Every update hands the full list of bars to the callback.

Read-only: this module never places an order.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import date, datetime

from ema_vwap.config import BrokerConfig, StrategyConfig
from ema_vwap.indicators import Bar
from ema_vwap.market_hours import EASTERN, session_for

logger = logging.getLogger("ema_vwap.feed")

# IBKR error codes that mean "no data for you": missing subscription or no
# historical-data permission. Without a subscription there are no bars, and
# a signal bot with no bars says nothing, which looks like a quiet day.
NO_DATA_CODES = {162, 354, 10167, 10168}

# Another session signed in as the same IBKR user (the phone app, TWS on a
# laptop) has taken the market data: 165 "Trading TWS session is connected
# from a different IP address", 10197 "No market data during competing live
# session". Nothing is wrong with the subscription, so say what is.
COMPETING_LOGIN_CODES = {165, 10197}

# A reported problem is reported again only after this long, so a competing
# login that lasts an hour is one card, but a second one later is not hidden.
REPORT_AGAIN_SECONDS = 30 * 60

# Codes meaning the keepUpToDate subscription is gone while the API connection
# itself stays up: 10182 "Failed to request live updates (disconnected)" and
# 1101 "connectivity restored, data lost". Nothing resends the request, so
# without a resubscribe the bot would stay connected and blind all day.
DEAD_SUBSCRIPTION_CODES = {10182, 1101}

# Routine connection chatter (data farm OK/connecting), not worth a warning.
_INFO_CODES = {2104, 2106, 2107, 2108, 2158}


class FeedError(RuntimeError):
    pass


def to_bar(raw) -> Bar:
    """An ib_async BarData (formatDate=2: a UTC datetime) -> Bar in Eastern."""
    start = raw.date
    if not isinstance(start, datetime):
        raise FeedError(f"expected an intraday bar time, got {start!r}")
    return Bar(
        start=start.astimezone(EASTERN),
        open=float(raw.open),
        high=float(raw.high),
        low=float(raw.low),
        close=float(raw.close),
        volume=float(raw.volume),
    )


class BarFeed:
    def __init__(
        self,
        broker: BrokerConfig,
        strategy: StrategyConfig,
        *,
        on_problem: Callable[[str, str], None] | None = None,
        on_dead: Callable[[str], None] | None = None,
    ):
        self.broker = broker
        self.strategy = strategy
        self._on_problem = on_problem
        self._on_dead = on_dead
        self._ib = None
        self._contract = None
        self._subscription = None
        self._reported_at: dict[str, float] = {}
        self._clock = time.monotonic

    # --- connection ---------------------------------------------------------

    async def connect(self) -> None:
        from ib_async import IB, Stock

        if self._ib is not None and self._ib.isConnected():
            return
        self._ib = IB()
        self._ib.errorEvent += self._on_error
        try:
            await self._ib.connectAsync(
                self.broker.host, self.broker.port, clientId=self.broker.client_id, timeout=20
            )
        except Exception as exc:
            self._ib = None
            raise FeedError(
                f"could not connect to IB at {self.broker.host}:{self.broker.port} as client "
                f"{self.broker.client_id}: {exc}. Is Gateway running and signed in, and is "
                "this client id free?"
            ) from exc
        self._ib.reqMarketDataType(self.broker.market_data_type)
        qualified = await self._ib.qualifyContractsAsync(
            Stock(self.strategy.symbol, "SMART", "USD")
        )
        if not qualified or qualified[0] is None:
            raise FeedError(f"IBKR does not recognise {self.strategy.symbol} as a US stock")
        self._contract = qualified[0]
        logger.info(
            "connected to IB %s:%s as client %s; %s",
            self.broker.host, self.broker.port, self.broker.client_id, self._contract,
        )

    def is_connected(self) -> bool:
        return self._ib is not None and self._ib.isConnected()

    def on_disconnect(self, callback: Callable[[], None]) -> None:
        if self._ib is not None:
            self._ib.disconnectedEvent += callback

    async def disconnect(self) -> None:
        if self._ib is not None:
            if self._subscription is not None and self._ib.isConnected():
                try:
                    self._ib.cancelHistoricalData(self._subscription)
                except Exception:
                    logger.debug("cancelHistoricalData failed during shutdown", exc_info=True)
            if self._ib.isConnected():
                self._ib.disconnect()
        self._subscription = None
        self._ib = None

    def _on_error(self, reqId, errorCode, errorString, contract) -> None:
        if errorCode in _INFO_CODES:
            logger.debug("IB %s: %s", errorCode, errorString)
            return
        logger.warning("IB error %s (req %s): %s", errorCode, reqId, errorString)
        if errorCode in DEAD_SUBSCRIPTION_CODES and self._on_dead:
            self._on_dead(f"IBKR error {errorCode}: {errorString}")
        if errorCode in COMPETING_LOGIN_CODES:
            self._report(
                "competing-login",
                "Another IBKR login is using your market data",
                f"IBKR error {errorCode}: {errorString}\n"
                "Someone is signed in as the Gateway's user elsewhere (phone app, TWS on a "
                "laptop). Sign out there, or use your second username on that device. "
                "Bars resume on their own once it does.",
            )
        elif errorCode in NO_DATA_CODES:
            self._report(
                f"no-data-{errorCode}",
                "No market data",
                f"IBKR error {errorCode}: {errorString}\n"
                f"{self.strategy.symbol} bars need a US-stock real-time data subscription "
                "(OPRA covers options only).",
            )

    def _report(self, key: str, title: str, detail: str) -> None:
        now = self._clock()
        last = self._reported_at.get(key)
        if last is not None and now - last < REPORT_AGAIN_SECONDS:
            return
        self._reported_at[key] = now
        if self._on_problem:
            self._on_problem(title, detail)

    # --- bars ---------------------------------------------------------------

    def _require(self):
        if not self.is_connected() or self._contract is None:
            raise FeedError("not connected to IB")
        return self._ib

    async def subscribe(self, on_bars: Callable[[list[Bar], bool], None]) -> list[Bar]:
        """Load history and stream updates of the forming bar.

        `on_bars(bars, new_bar)` runs on every update; `new_bar` is True when
        a new bar has just started. Returns the history as loaded.
        """
        ib = self._require()
        subscription = await ib.reqHistoricalDataAsync(
            self._contract,
            endDateTime="",
            durationStr=f"{self.strategy.history_days} D",
            barSizeSetting=self.strategy.ib_bar_size,
            whatToShow="TRADES",
            useRTH=self.strategy.rth_only,
            formatDate=2,
            keepUpToDate=True,
        )
        if subscription is None or len(subscription) == 0:
            raise FeedError(f"IBKR returned no {self.strategy.symbol} bars")
        self._subscription = subscription

        def handler(raw_bars, has_new_bar: bool) -> None:
            try:
                on_bars([to_bar(b) for b in raw_bars], bool(has_new_bar))
            except Exception:
                logger.exception("bar update handler failed")

        subscription.updateEvent += handler
        return [to_bar(b) for b in subscription]

    async def history_through(self, day: date) -> list[Bar]:
        """Bars from a few sessions before `day` through its close, for replay."""
        ib = self._require()
        session = session_for(day)
        if session is None:
            raise FeedError(f"{day} was not a trading day")
        raw = await ib.reqHistoricalDataAsync(
            self._contract,
            endDateTime=session.close_at,
            durationStr=f"{self.strategy.history_days + 1} D",
            barSizeSetting=self.strategy.ib_bar_size,
            whatToShow="TRADES",
            useRTH=self.strategy.rth_only,
            formatDate=2,
            keepUpToDate=False,
        )
        bars = [to_bar(b) for b in (raw or [])]
        return [bar for bar in bars if bar.start.date() <= day]

    async def recent_history(self, sessions: int) -> list[Bar]:
        """Completed bars for the last `sessions` trading days, plus the
        warm-up days the EMA needs, up to now. For --evaluate."""
        ib = self._require()
        raw = await ib.reqHistoricalDataAsync(
            self._contract,
            endDateTime="",
            durationStr=f"{sessions + self.strategy.history_days} D",
            barSizeSetting=self.strategy.ib_bar_size,
            whatToShow="TRADES",
            useRTH=self.strategy.rth_only,
            formatDate=2,
            keepUpToDate=False,
        )
        return [to_bar(b) for b in (raw or [])]
