"""Tests for Prompt 25 Part A5: Telegram adapter initialisation guard.

No network: the adapter class itself is replaced with a fake.
"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

from src.runtime import SageApplication


def _app(tmp_path):
    return SageApplication(db_path=tmp_path / "aegis.db", model_gateway=MagicMock())


def test_no_token_means_no_telegram_adapter_constructed(monkeypatch, tmp_path):
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    fake_cls = MagicMock(name="TelegramChannelAdapter")
    with patch("src.runtime.TelegramChannelAdapter", fake_cls):
        app = _app(tmp_path)
        try:
            assert app.supervisor is not None
            fake_cls.assert_not_called()
        finally:
            app.stop()


def test_blank_token_is_treated_as_unset(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "   ")
    fake_cls = MagicMock(name="TelegramChannelAdapter")
    with patch("src.runtime.TelegramChannelAdapter", fake_cls):
        app = _app(tmp_path)
        try:
            fake_cls.assert_not_called()
        finally:
            app.stop()


def test_configured_token_constructs_adapter(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:fake-token")
    fake_cls = MagicMock(name="TelegramChannelAdapter")
    with patch("src.runtime.TelegramChannelAdapter", fake_cls):
        app = _app(tmp_path)
        try:
            fake_cls.assert_called_once()
        finally:
            app.stop()
