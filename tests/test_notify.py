"""Tests for pipeline/notify.py: channel set-up, message format, no leaked secrets."""

import notify
import pytest


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for k in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID", "SMTP_USER", "SMTP_PASSWORD", "ALERT_EMAIL_TO", "ALERT_WEBHOOK_URL"):
        monkeypatch.delenv(k, raising=False)


def test_only_configured_channels_are_used(monkeypatch):
    monkeypatch.setattr(notify.sys, "platform", "linux")
    assert not any(notify.channels().values()) and notify.send("t", ["x"]) == {}
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    assert not notify.channels()["Telegram"]            # needs the chat id too
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "9")
    assert notify.channels()["Telegram"]


def test_telegram_message_and_hidden_token(monkeypatch):
    import requests
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123:abc")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "9")
    seen = {}

    class R:
        ok = True

    monkeypatch.setattr(requests, "post", lambda url, timeout, json: seen.update(json) or R())
    assert notify.telegram("A & B", ["<1>"]) == ""
    assert seen["text"] == "<b>A &amp; B</b>\n&lt;1&gt;"

    def boom(*a, **k):
        raise requests.ConnectionError("failed https://api.telegram.org/bot123:abc/sendMessage")

    monkeypatch.setattr(requests, "post", boom)
    assert "123:abc" not in notify.telegram("t", ["x"])
