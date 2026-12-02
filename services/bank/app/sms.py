from __future__ import annotations

import json
import logging
import os
import re
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

logger = logging.getLogger("mock_bank.sms")


class SmsDeliveryError(RuntimeError):
    """Raised when the configured SMS provider rejects or cannot receive a message."""


class SmsGateway(Protocol):
    def send(self, phone: str, code: str) -> None: ...


def mask_phone(phone: str) -> str:
    digits = re.sub(r"\D", "", phone)
    return f"***{digits[-4:]}" if digits else "***"


def sms_message(code: str) -> str:
    return (
        f"BBAgent: код подтверждения платежа {code}. "
        "Никому не сообщайте код. Срок действия 5 минут."
    )


class LoggingSmsGateway:
    """Local development gateway: records delivery without exposing the OTP in logs."""

    def send(self, phone: str, code: str) -> None:
        del code
        logger.info("SMS OTP sent to %s", mask_phone(phone))


class WebhookSmsGateway:
    """Generic SMS provider adapter: POST {to, message} to a configured webhook."""

    def __init__(self, url: str, token: str = "", timeout_seconds: float = 5.0) -> None:
        self.url = url
        self.token = token
        self.timeout_seconds = timeout_seconds

    def send(self, phone: str, code: str) -> None:
        payload = json.dumps(
            {"to": phone, "message": sms_message(code)},
            ensure_ascii=False,
        ).encode("utf-8")
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = Request(self.url, data=payload, headers=headers, method="POST")
        try:
            with urlopen(request, timeout=self.timeout_seconds) as response:
                if response.status < 200 or response.status >= 300:
                    raise SmsDeliveryError(f"SMS provider returned HTTP {response.status}")
        except (HTTPError, URLError, OSError, ValueError) as exc:
            logger.warning("SMS delivery failed for %s: %s", mask_phone(phone), type(exc).__name__)
            raise SmsDeliveryError("SMS provider is unavailable") from exc


def build_sms_gateway() -> SmsGateway:
    url = os.getenv("BANK_SMS_WEBHOOK_URL", "").strip()
    if not url:
        return LoggingSmsGateway()
    token = os.getenv("BANK_SMS_WEBHOOK_TOKEN", "").strip()
    try:
        timeout = max(0.1, float(os.getenv("BANK_SMS_TIMEOUT_SECONDS", "5")))
    except ValueError:
        timeout = 5.0
    return WebhookSmsGateway(url, token, timeout)
