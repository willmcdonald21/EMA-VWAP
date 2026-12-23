"""IBKR error codes become the right card, once per half hour."""

from ema_vwap.config import BrokerConfig, StrategyConfig
from ema_vwap.feed import REPORT_AGAIN_SECONDS, BarFeed


def make_feed():
    problems = []
    feed = BarFeed(BrokerConfig(), StrategyConfig(), on_problem=lambda t, d: problems.append(t))
    clock = {"now": 1000.0}
    feed._clock = lambda: clock["now"]
    return feed, problems, clock


def test_competing_login_is_named_once_then_again_after_half_an_hour():
    feed, problems, clock = make_feed()
    feed._on_error(-1, 165, "Trading TWS session is connected from a different IP address", None)
    feed._on_error(-1, 10197, "No market data during competing live session", None)
    feed._on_error(-1, 165, "Trading TWS session is connected from a different IP address", None)
    assert problems == ["Another IBKR login is using your market data"]

    clock["now"] += REPORT_AGAIN_SECONDS + 1
    feed._on_error(-1, 165, "Trading TWS session is connected from a different IP address", None)
    assert problems == ["Another IBKR login is using your market data"] * 2


def test_a_competing_login_is_not_reported_as_a_missing_subscription():
    feed, problems, _ = make_feed()
    feed._on_error(-1, 10197, "No market data during competing live session", None)
    feed._on_error(-1, 354, "Requested market data is not subscribed", None)
    assert problems == ["Another IBKR login is using your market data", "No market data"]
