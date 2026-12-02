from __future__ import annotations

import json
from urllib.error import URLError

import pytest

from app.sms import (
    LoggingSmsGateway,
    SmsDeliveryError,
    WebhookSmsGateway,
    mask_phone,
    sms_message,
)


class _Response:
    status = 204

    def __enter__(self) -> "_Response":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


def test_sms_message_contains_the_code_and_does_not_expose_it_in_the_phone_mask() -> None:
    assert "123456" in sms_message("123456")
    assert mask_phone("+375 (29) 111-22-33") == "***2233"


def test_logging_gateway_does_not_log_the_code(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level("INFO"):
        LoggingSmsGateway().send("+375291112233", "123456")

    assert "123456" not in caplog.text
    assert "***2233" in caplog.text


def test_webhook_gateway_posts_phone_and_message(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["timeout"] = timeout
        captured["headers"] = dict(request.header_items())
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        return _Response()

    monkeypatch.setattr("app.sms.urlopen", fake_urlopen)

    WebhookSmsGateway("https://sms.example.test/send", "secret-token", 2.5).send(
        "+375291112233", "123456"
    )

    assert captured["url"] == "https://sms.example.test/send"
    assert captured["timeout"] == 2.5
    assert captured["headers"]["Authorization"] == "Bearer secret-token"
    assert captured["payload"]["to"] == "+375291112233"
    assert "123456" in captured["payload"]["message"]


def test_webhook_gateway_reports_delivery_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_urlopen(*_args, **_kwargs):
        raise URLError("provider down")

    monkeypatch.setattr("app.sms.urlopen", fake_urlopen)

    with pytest.raises(SmsDeliveryError):
        WebhookSmsGateway("https://sms.example.test/send").send("+375291112233", "123456")
