from datetime import datetime, timedelta

import pytest

from conftest import ET, OPEN, flat_bars
from ema_vwap.indicators import Bar, ema, hlc3, ohlc4, session_vwap, source_fn


def test_ohlc4_and_hlc3():
    bar = Bar(OPEN, 10, 14, 8, 12, 1)
    assert ohlc4(bar) == 11
    assert hlc3(bar) == pytest.approx(34 / 3)
    assert source_fn("close")(bar) == 12


def test_ema_is_seeded_with_the_sma_then_recursive():
    # alpha = 2 / (3 + 1) = 0.5; seed = mean(1, 2, 3) = 2
    assert ema([1, 2, 3, 4, 5], 3) == [None, None, 2, 3, 4]


def test_ema_nine_seed_and_first_step():
    values = [float(v) for v in range(1, 11)]  # 1..10
    out = ema(values, 9)
    assert out[:8] == [None] * 8
    assert out[8] == pytest.approx(5.0)                 # mean of 1..9
    assert out[9] == pytest.approx(0.2 * 10 + 0.8 * 5)  # alpha = 0.2


def test_ema_too_short_is_all_none():
    assert ema([1, 2], 9) == [None, None]


def test_ema_rejects_zero_length():
    with pytest.raises(ValueError):
        ema([1], 0)


def test_session_vwap_weights_by_volume_and_resets_each_day():
    day1 = [
        Bar(OPEN, 10, 12, 8, 10, 100),                          # ohlc4 10
        Bar(OPEN + timedelta(minutes=3), 10, 14, 10, 14, 300),  # ohlc4 12
    ]
    day2 = [Bar(datetime(2026, 12, 10, 9, 30, tzinfo=ET), 20, 20, 20, 20, 50)]
    out = session_vwap(day1 + day2)
    assert out[0] == pytest.approx(10)
    assert out[1] == pytest.approx((10 * 100 + 12 * 300) / 400)  # 11.5
    assert out[2] == pytest.approx(20)                           # reset


def test_session_vwap_none_until_volume():
    bars = flat_bars([10, 12], volume=0)
    assert session_vwap(bars) == [None, None]


def test_session_vwap_volume_units_cancel():
    bars = flat_bars([10, 11, 13])
    scaled = [Bar(b.start, b.open, b.high, b.low, b.close, b.volume * 100) for b in bars]
    assert session_vwap(bars) == pytest.approx(session_vwap(scaled))
