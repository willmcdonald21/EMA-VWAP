"""Entry point.

    python -m ema_vwap.main                     watch live, post signals to Discord
    python -m ema_vwap.main --no-post           watch live, print signals only
    python -m ema_vwap.main --check             validate config, Gateway, data and webhook
    python -m ema_vwap.main --replay 2026-12-09 print that day's crosses on bar closes
    python -m ema_vwap.main --evaluate          score recent bar-close alerts as scalps

Signal only: nothing here can place an order.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from datetime import date, datetime
from pathlib import Path

from ema_vwap import config as config_module
from ema_vwap import evaluate as evaluate_module
from ema_vwap import notifier
from ema_vwap.config import Settings
from ema_vwap.feed import BarFeed, FeedError
from ema_vwap.indicators import Bar
from ema_vwap.market_hours import describe, is_market_open, now_et, session_for
from ema_vwap.signals import CrossDetector, Signal, crosses_at_close, latest_reading, read_bars
from ema_vwap.webhook import WebhookError, WebhookNotifier, redact

logger = logging.getLogger("ema_vwap")


def setup_logging(settings: Settings) -> None:
    log_file = Path(settings.logging.file)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    formatter = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(settings.logging.level.upper())
    for handler in (logging.StreamHandler(sys.stdout), logging.FileHandler(log_file, encoding="utf-8")):
        handler.setFormatter(formatter)
        root.addHandler(handler)


class Watcher:
    """Turns bar updates into signals and keeps an eye on the feed.

    Two channels: CALLS/PUTS cards go to the signals webhook and nothing else
    does. Startup, shutdown and feed-health notes go to the critical webhook --
    never the options-scanner updates channel, which holds trades only.
    """

    def __init__(
        self,
        settings: Settings,
        signals: WebhookNotifier | None,
        critical: WebhookNotifier | None = None,
    ):
        self.settings = settings
        self.strategy = settings.strategy
        self.signals = signals
        self.critical = critical
        self.detector = CrossDetector(
            self.strategy.symbol, min_seconds_between=self.strategy.min_seconds_between_signals
        )
        # Last live update of the forming bar, or the moment of the last
        # subscribe: a stream that is dead from the start must still go stale.
        self.last_update: datetime | None = None
        self.stale_reported = False
        # Set when the bar subscription is dead but the connection is up; the
        # run loop then drops the connection and builds a fresh subscription.
        self.feed_dead = asyncio.Event()
        self.dead_reason = ""
        # Close mode: start of the newest completed bar already judged.
        self.last_judged: datetime | None = None
        self._tasks: set[asyncio.Task] = set()

    # --- output -------------------------------------------------------------

    def send(self, note: notifier.Notification) -> None:
        """A status note: to the critical channel, never the signals channel."""
        self._post(self.critical, note)

    def send_signal(self, note: notifier.Notification) -> None:
        self._post(self.signals, note)

    def _post(self, poster: WebhookNotifier | None, note: notifier.Notification) -> None:
        """Log it, then post it without blocking the bar handler."""
        logger.info("%s", note.to_text())
        if poster is None:
            print(note.to_text(), flush=True)
            return
        task = asyncio.get_running_loop().create_task(poster.post(note))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def problem(self, title: str, detail: str) -> None:
        self.send(notifier.warning(title, detail, ping=is_market_open()))

    # --- bars ---------------------------------------------------------------

    def reading(self, bars: list[Bar], at: datetime):
        return latest_reading(
            bars,
            ema_length=self.strategy.ema_length,
            bar_minutes=self.strategy.bar_minutes,
            vwap_source=self.strategy.vwap_source,
            at=at,
        )

    def mark_dead(self, reason: str) -> None:
        """The bar subscription has stopped delivering; resubscribe."""
        if not self.feed_dead.is_set():
            logger.warning("bar subscription is dead (%s); resubscribing", reason)
        self.dead_reason = reason
        self.feed_dead.set()

    def subscribed(self) -> None:
        """A fresh subscription is in place: staleness counts from now."""
        self.last_update = now_et()
        self.feed_dead.clear()
        self.dead_reason = ""

    def on_bars(self, bars: list[Bar], new_bar: bool = False, *, live: bool = True) -> Signal | None:
        """`live` is False for the history returned by a (re)subscribe: it says
        nothing about whether live updates are arriving, so it must not
        announce that bars are flowing again."""
        now = now_et()
        if live:
            self.last_update = now
            if self.stale_reported:
                self.stale_reported = False
                self.send(notifier.recovered("Bars flowing again"))

        if self.strategy.confirm_on == "close":
            return self._judge_completed_bars(bars, now)

        reading = self.reading(bars, now)
        if reading is None:
            return None
        signal = self.detector.update(reading, intrabar=now < reading.bar_end)
        if signal is None:
            return None
        if not is_market_open(now):
            # Extended-hours bars still move the detector, so the side is
            # right at the open, but only regular-hours crosses are signals.
            logger.info("cross outside regular hours ignored: %s", signal)
            return None
        return self._fire(signal)

    def _judge_completed_bars(self, bars: list[Bar], now: datetime) -> Signal | None:
        """Close mode: feed each newly completed bar to the detector, once.

        A bar is complete once its end time has passed, so the forming bar
        never moves the detector. The first call only judges the newest
        completed bar, which sets the side. Bars completed while the feed was
        down are judged in order to keep the side right, but a cross on any
        but the bar that just closed is too old to act on and is only logged.
        """
        minutes = self.strategy.bar_minutes
        completed = [bar for bar in bars if bar.end(minutes) <= now]
        if not completed:
            return None
        if self.last_judged is not None and completed[-1].start <= self.last_judged:
            return None
        readings = read_bars(
            completed,
            ema_length=self.strategy.ema_length,
            bar_minutes=minutes,
            vwap_source=self.strategy.vwap_source,
            at=now,
        )
        if self.last_judged is None:
            pending = readings[-1:]
        else:
            pending = [
                r for r, bar in zip(readings, completed) if bar.start > self.last_judged
            ]
        self.last_judged = completed[-1].start

        fired: Signal | None = None
        for reading in pending:
            if reading is None:
                continue
            signal = self.detector.update(reading, intrabar=False)
            if signal is None:
                continue
            if not is_market_open(reading.bar_start):
                logger.info("cross outside regular hours ignored: %s", signal)
            elif (now - reading.bar_end).total_seconds() > minutes * 60:
                logger.info("cross on an old bar (missed while down) not alerted: %s", signal)
            else:
                fired = self._fire(signal)
        return fired

    def _fire(self, signal: Signal) -> Signal:
        reading = signal.reading
        logger.info(
            "SIGNAL %s %s price=%.2f ema=%.4f vwap=%.4f intrabar=%s",
            signal.direction, signal.symbol, reading.price, reading.ema, reading.vwap,
            signal.intrabar,
        )
        self.send_signal(
            notifier.signal_card(
                signal, ema_length=self.strategy.ema_length, bar_minutes=self.strategy.bar_minutes
            )
        )
        return signal

    def check_staleness(self, now: datetime) -> None:
        """No live update for `stale_seconds` in market hours: report it once,
        and mark the subscription dead every time, so the run loop keeps
        resubscribing until bars come back.

        Counted from the later of the last update and today's open. The bot
        reads regular-hours bars only, so nothing arrives before 09:30, and
        counting from the previous evening would call a healthy feed dead the
        moment the market opens."""
        limit = self.settings.feed.stale_seconds
        if not is_market_open(now) or self.last_update is None:
            return
        since = self.last_update
        session = session_for(now.date())
        if session is not None and session.open_at > since:
            since = session.open_at
        if (now - since).total_seconds() <= limit:
            return
        if not self.stale_reported:
            self.stale_reported = True
            self.problem(
                "Bars have stopped",
                f"No {self.strategy.symbol} bar update for over {limit:.0f}s in market "
                "hours. Resubscribing until they resume; no signals until then.",
            )
        self.mark_dead(f"no live bar update for over {limit:.0f}s")

    async def watch_staleness(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.check_staleness(now_et())


async def wait_first(*events: asyncio.Event) -> asyncio.Event:
    """Wait until any of `events` is set; return the one that was."""
    waiters = {asyncio.ensure_future(event.wait()): event for event in events}
    try:
        done, _ = await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for waiter in waiters:
            waiter.cancel()
    return waiters[next(iter(done))]


# `failing` value while the connection is dropped on purpose to resubscribe.
RESUBSCRIBING = "resubscribing"


async def run(settings: Settings, *, post: bool) -> None:
    signals: WebhookNotifier | None = None
    critical: WebhookNotifier | None = None
    if post:
        if not settings.signals_webhook_url:
            raise SystemExit("SIGNALS_WEBHOOK_URL is not set in .env (or run with --no-post)")
        signals = WebhookNotifier(settings.signals_webhook_url)
        await signals.validate()
        logger.info("posting signals to %s", redact(settings.signals_webhook_url))
        if settings.critical_webhook_url:
            critical = WebhookNotifier(
                settings.critical_webhook_url, owner_user_id=settings.owner_user_id
            )
            await critical.validate()
            logger.info("posting status notes to %s", redact(settings.critical_webhook_url))
        else:
            logger.warning("CRITICAL_WEBHOOK_URL is not set: status notes are only logged")
        if os.environ.get("UPDATES_WEBHOOK_URL"):
            # The old name pointed status notes at the trades-only updates
            # channel. It is no longer read: rename it in .env.
            logger.warning(
                "UPDATES_WEBHOOK_URL is no longer used; status notes go to CRITICAL_WEBHOOK_URL"
            )

    watcher = Watcher(settings, signals, critical)
    feed = BarFeed(
        settings.broker, settings.strategy, on_problem=watcher.problem, on_dead=watcher.mark_dead
    )
    staleness = asyncio.create_task(watcher.watch_staleness())
    started = False
    failing: str | None = None

    try:
        while True:
            try:
                await feed.connect()
                disconnected = asyncio.Event()
                feed.on_disconnect(disconnected.set)
                bars = await feed.subscribe(watcher.on_bars)
                watcher.subscribed()
                # The first reading only sets the side. After a reconnect the
                # side is already known, so a cross missed while down fires now.
                watcher.on_bars(bars, live=False)
                if not started:
                    started = True
                    watcher.send(
                        notifier.startup(
                            describe=settings.strategy.describe(),
                            session=describe(),
                            reading=watcher.reading(bars, now_et()),
                        )
                    )
                elif failing not in (None, RESUBSCRIBING):
                    # A resubscribe after dead bars reports itself through
                    # "Bars flowing again" once live updates actually arrive.
                    watcher.send(notifier.recovered("Feed reconnected"))
                failing = None
                if await wait_first(disconnected, watcher.feed_dead) is watcher.feed_dead:
                    failing = RESUBSCRIBING
                    logger.warning("dropping the connection to resubscribe: %s", watcher.dead_reason)
                else:
                    failing = "disconnected"
                    watcher.problem(
                        "Feed disconnected",
                        "Lost the IB Gateway connection. No signals until it reconnects; retrying.",
                    )
            except FeedError as exc:
                logger.error("%s", exc)
                if failing != str(exc):
                    failing = str(exc)
                    watcher.problem("Feed down", str(exc))
            finally:
                await feed.disconnect()
            wait = settings.feed.reconnect_seconds if is_market_open() else 300
            await asyncio.sleep(wait)
    finally:
        staleness.cancel()
        if critical is not None:
            await critical.post(notifier.warning("EMA/VWAP watcher offline", "Stopped. No signals until it is restarted."))
        for poster in (signals, critical):
            if poster is not None:
                await poster.close()


async def check(settings: Settings) -> int:
    print(settings.strategy.describe())
    print(f"IB {settings.broker.host}:{settings.broker.port} client {settings.broker.client_id}")
    print(f"session: {describe()}")
    ok = True

    for env_name, url, missing in (
        ("SIGNALS_WEBHOOK_URL", settings.signals_webhook_url, "only --no-post will run"),
        ("CRITICAL_WEBHOOK_URL", settings.critical_webhook_url, "status notes only logged"),
    ):
        if not url:
            print(f"{env_name}: not set ({missing})")
            continue
        poster = WebhookNotifier(url)
        try:
            data = await poster.validate()
            print(f"{env_name} ok: {data.get('name')!r} -> channel {data.get('channel_id')}")
        except WebhookError as exc:
            print(f"{env_name} FAILED: {exc}")
            ok = False
        finally:
            await poster.close()

    feed = BarFeed(settings.broker, settings.strategy)
    try:
        await feed.connect()
        bars = await feed.subscribe(lambda bars, new: None)
        reading = latest_reading(
            bars,
            ema_length=settings.strategy.ema_length,
            bar_minutes=settings.strategy.bar_minutes,
            vwap_source=settings.strategy.vwap_source,
            at=now_et(),
        )
        print(f"bars: {len(bars)}, last starts {bars[-1].start:%Y-%m-%d %H:%M} ET")
        if reading is not None:
            print(f"now: price {reading.price:.2f}  EMA {reading.ema:.4f}  VWAP {reading.vwap:.4f}")
    except FeedError as exc:
        print(f"feed FAILED: {exc}")
        ok = False
    finally:
        await feed.disconnect()
    return 0 if ok else 1


async def replay(settings: Settings, day: date, *, every_bar: bool) -> int:
    strategy = settings.strategy
    feed = BarFeed(settings.broker, strategy)
    try:
        await feed.connect()
        bars = await feed.history_through(day)
    except FeedError as exc:
        print(f"feed FAILED: {exc}")
        return 1
    finally:
        await feed.disconnect()

    kwargs = dict(
        ema_length=strategy.ema_length,
        bar_minutes=strategy.bar_minutes,
        vwap_source=strategy.vwap_source,
    )
    print(f"{strategy.describe()} · {day} · judged on bar closes")
    if every_bar:
        print(f"{'bar':>5}  {'close':>8}  {'EMA':>9}  {'VWAP':>9}")
        for reading in read_bars(bars, **kwargs):
            if reading is not None and reading.bar_start.date() == day:
                print(
                    f"{reading.bar_start:%H:%M}  {reading.price:8.2f}  "
                    f"{reading.ema:9.4f}  {reading.vwap:9.4f}"
                )
        print()

    signals = [
        s for s in crosses_at_close(bars, symbol=strategy.symbol, **kwargs)
        if s.reading.bar_start.date() == day
    ]
    if not signals:
        print("no crosses")
    for s in signals:
        r = s.reading
        print(
            f"{r.bar_start:%H:%M} bar  {s.direction:<5}  close {r.price:.2f}  "
            f"EMA {r.ema:.4f}  VWAP {r.vwap:.4f}"
        )
    return 0


def _money(value: float | None) -> str:
    return "     -" if value is None else f"{value:+6.2f}"


async def evaluate(settings: Settings, sessions: int) -> int:
    """Score the bar-close alerts of the last `sessions` trading days."""
    strategy = settings.strategy
    feed = BarFeed(settings.broker, strategy)
    try:
        await feed.connect()
        bars = await feed.recent_history(sessions)
    except FeedError as exc:
        print(f"feed FAILED: {exc}")
        return 1
    finally:
        await feed.disconnect()

    now = now_et()
    bars = [bar for bar in bars if bar.end(strategy.bar_minutes) <= now]  # completed only
    days = sorted({bar.start.date() for bar in bars})[-sessions:]
    if not days:
        print("no bars")
        return 1
    signals = [
        s for s in crosses_at_close(
            bars,
            symbol=strategy.symbol,
            ema_length=strategy.ema_length,
            bar_minutes=strategy.bar_minutes,
            vwap_source=strategy.vwap_source,
        )
        if s.reading.bar_start.date() >= days[0]
    ]
    results = evaluate_module.outcomes(bars, signals, bar_minutes=strategy.bar_minutes)
    short_m = evaluate_module.horizon_bars(5, strategy.bar_minutes) * strategy.bar_minutes
    long_m = evaluate_module.horizon_bars(15, strategy.bar_minutes) * strategy.bar_minutes

    print(f"{strategy.describe()} · bar-close alerts · {days[0]} to {days[-1]} ({len(days)} days)")
    print("moves in SPY $, signed in the alert's direction; entry = signal bar close")
    print(f"{'date':10} {'bar':>5} {'alert':5} {'entry':>8} "
          f"{f'+{short_m}m':>6} {f'+{long_m}m':>6} {'best':>6} {'worst':>6}")
    for r in results:
        b = r.signal.reading.bar_start
        print(f"{b:%Y-%m-%d} {b:%H:%M} {r.signal.direction:5} {r.entry:8.2f} "
              f"{_money(r.short)} {_money(r.long)} {_money(r.best)} {_money(r.worst)}")

    s = evaluate_module.summarize(results, days=len(days))

    def rate(right: int, n: int) -> str:
        return f"{right}/{n} ({100 * right / n:.0f}%)" if n else "-"

    print()
    print(f"alerts: {s.alerts} over {s.days} days ({s.per_day:.1f}/day)")
    print(f"right after {short_m} min:  {rate(s.short_right, s.short_n)}, avg {_money(s.short_avg)}")
    print(f"right after {long_m} min: {rate(s.long_right, s.long_n)}, avg {_money(s.long_avg)}")
    print(f"within {long_m} min: avg best {_money(s.best_avg)}, avg worst {_money(s.worst_avg)}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="ema_vwap", description=__doc__.split("\n\n")[0])
    parser.add_argument("--config", default="config.yaml")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="validate setup and exit")
    mode.add_argument("--replay", metavar="YYYY-MM-DD", help="print a past day's crosses")
    mode.add_argument(
        "--evaluate", action="store_true", help="score recent bar-close alerts as 0DTE scalps"
    )
    parser.add_argument("--bars", action="store_true", help="with --replay: print every bar")
    parser.add_argument(
        "--days", type=int, default=20, help="with --evaluate: trading days to score (default 20)"
    )
    parser.add_argument("--no-post", action="store_true", help="print signals instead of posting")
    args = parser.parse_args(argv)

    settings = config_module.load(args.config)
    setup_logging(settings)

    if args.check:
        return asyncio.run(check(settings))
    if args.replay:
        return asyncio.run(replay(settings, date.fromisoformat(args.replay), every_bar=args.bars))
    if args.evaluate:
        return asyncio.run(evaluate(settings, max(1, args.days)))
    try:
        asyncio.run(run(settings, post=not args.no_post))
    except KeyboardInterrupt:
        logger.info("stopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
