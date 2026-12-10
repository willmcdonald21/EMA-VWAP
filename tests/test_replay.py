from conftest import flat_bars
from ema_vwap.signals import crosses_at_close, read_bars

# EMA(3) and the session VWAP (cumulative mean, equal volume) on this path:
#   i  price   EMA          VWAP
#   2   10     10           10        tie: no side yet
#   3   11     10.5         10.25     above: side set, no signal
#   7   11     11.53125     11.125    still above
#   8   10     10.765625    11.0      below -> PUTS
#  11   12     10.4707      10.6667   still below
#  12   14     12.2354      10.9231   above -> CALLS
PRICES = [10, 10, 10, 11, 12, 13, 12, 11, 10, 9, 8, 12, 14]


def test_crosses_at_close_on_a_known_path():
    bars = flat_bars(PRICES)
    signals = crosses_at_close(bars, symbol="SPY", ema_length=3, bar_minutes=3)
    index = {bar.start: i for i, bar in enumerate(bars)}
    assert [(index[s.reading.bar_start], s.direction) for s in signals] == [
        (8, "PUTS"),
        (12, "CALLS"),
    ]
    assert all(not s.intrabar for s in signals)


def test_read_bars_values_and_bar_end():
    bars = flat_bars(PRICES)
    readings = read_bars(bars, ema_length=3, bar_minutes=3)
    assert readings[0] is None and readings[1] is None
    r8 = readings[8]
    assert round(r8.ema, 6) == 10.765625
    assert round(r8.vwap, 6) == 11.0
    assert (r8.bar_end - r8.bar_start).total_seconds() == 180
