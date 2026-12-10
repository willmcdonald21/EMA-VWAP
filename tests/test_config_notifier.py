from datetime import timedelta

import pytest

from conftest import OPEN
from ema_vwap.config import load
from ema_vwap.notifier import Level, signal_card
from ema_vwap.signals import Reading, Signal


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text)
    return path


def test_defaults_match_the_strategy(tmp_path, monkeypatch):
    monkeypatch.delenv("SIGNALS_WEBHOOK_URL", raising=False)
    s = load(write(tmp_path, ""), env_file=tmp_path / "none.env")
    assert (s.strategy.symbol, s.strategy.bar_minutes, s.strategy.ema_length) == ("SPY", 3, 9)
    assert s.strategy.vwap_source == "ohlc4"
    assert s.strategy.ib_bar_size == "3 mins"
    assert s.broker.client_id == 13


def test_repo_config_loads():
    s = load("config.yaml", env_file="none.env")
    assert s.strategy.symbol == "SPY" and s.strategy.bar_minutes == 3


@pytest.mark.parametrize("text", [
    "strategy: {bar_minutes: 4}",
    "strategy: {bar_minute: 3}",
    "broker: {client_id: 12}",
    "signals_webhook_url: https://discord.com/api/webhooks/1/x",
])
def test_bad_config_is_refused(tmp_path, text):
    with pytest.raises(ValueError):
        load(write(tmp_path, text), env_file=tmp_path / "none.env")


def test_signal_card():
    r = Reading(at=OPEN + timedelta(seconds=95), bar_start=OPEN,
                bar_end=OPEN + timedelta(minutes=3), price=601.18, ema=601.22, vwap=601.25)
    note = signal_card(Signal("SPY", "PUTS", r, intrabar=True), ema_length=9, bar_minutes=3)
    embed = note.to_webhook_embed()
    assert embed["title"] == "PUTS — SPY"
    assert embed["color"] == Level.PUTS.color
    assert "crossed **below** VWAP" in embed["description"]
    assert "bar closes 09:33 ET" in embed["description"]
    assert [f["value"] for f in embed["fields"]] == ["601.18", "601.22", "601.25", "09:31:35 ET"]
