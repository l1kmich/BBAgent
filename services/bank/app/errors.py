from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import Request
from fastapi.responses import JSONResponse


@dataclass(slots=True)
class BankError(Exception):
    status_code: int
    code: str
    message: str
    rule_id: str | None = None
    severity: str | None = None
    details: dict | None = None


def _status_phrase(status_code: int) -> str:
    try:
        return HTTPStatus(status_code).phrase
    except ValueError:
        return "Error"


def error_response(request: Request, error: BankError) -> JSONResponse:
    now = datetime.now(UTC).isoformat().replace("+00:00", "Z")
    return JSONResponse(
        status_code=error.status_code,
        headers={"WWW-Authenticate": "Bearer"} if error.status_code == 401 else None,
        content={
            "timestamp": now,
            "requestId": getattr(request.state, "request_id", "unknown"),
            "status": error.status_code,
            "error": _status_phrase(error.status_code),
            "code": error.code,
            "message": error.message,
            **({"rule_id": error.rule_id} if error.rule_id else {}),
            **({"severity": error.severity} if error.severity else {}),
            **({"details": error.details} if error.details else {}),
            "path": request.url.path,
        },
    )
