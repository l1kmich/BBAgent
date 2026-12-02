from __future__ import annotations

import json
import logging
import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any
from uuid import uuid4

import httpx
from pydantic import ValidationError
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session, sessionmaker

from .audit import emit_audit_log
from .celery_app import celery_app
from .config import Settings, get_settings
from .db import create_session_factory
from .models import AgentAttempt, OutboxEvent, RunRecord, StepRecord, utcnow
from .schemas import (
    AgentErrorResponse,
    StepRequest,
    StepResponse,
    make_envelope,
    scrub_secrets,
)

logger = logging.getLogger(__name__)

RETRYABLE_HTTP_STATUSES = frozenset({502, 503, 504})
NON_RETRYABLE_HTTP_STATUSES = frozenset({400, 401, 403, 404, 422})
ATTEMPT_UNITS = 35000

_DEFAULT_SESSION_FACTORY: sessionmaker[Session] | None = None


def _get_default_session_factory() -> sessionmaker[Session]:
    global _DEFAULT_SESSION_FACTORY
    if _DEFAULT_SESSION_FACTORY is None:
        _, _DEFAULT_SESSION_FACTORY = create_session_factory()
    return _DEFAULT_SESSION_FACTORY


def _persist_step_outcome(
    session: Session,
    *,
    step_id: str,
    status: str,
    decision_payload: dict[str, Any],
    event_type: str,
    outbox_topic: str,
    error_code: str | None = None,
) -> bool:
    """Atomically persist first decision/failure and outbox event for step_id."""
    step = session.get(StepRecord, step_id)
    if step is None or step.decision_json is not None or step.status in ("DECIDED", "FAILED"):
        return False

    serialized_decision = json.dumps(
        decision_payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    stmt = (
        update(StepRecord)
        .where(StepRecord.step_id == step_id, StepRecord.decision_json.is_(None))
        .values(
            status=status,
            decision_json=serialized_decision,
            error_code=error_code,
            updated_at=utcnow(),
        )
    )
    res = session.execute(stmt)
    if res.rowcount == 0:
        return False

    envelope = make_envelope(
        event_type=event_type,
        run_id=step.run_id,
        trace_id=step.trace_id,
        causation_id=step.step_id,
        payload=decision_payload,
    )
    session.add(
        OutboxEvent(
            event_id=envelope["event_id"],
            topic=outbox_topic,
            partition_key=step.run_id,
            payload_json=json.dumps(
                envelope, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ),
        )
    )
    return True


def _extract_error(response: httpx.Response, fallback_code: str) -> tuple[str, bool]:
    try:
        body = response.json()
        err = AgentErrorResponse.model_validate(body)
        return err.code, bool(err.retryable)
    except (ValueError, ValidationError):
        return fallback_code, response.status_code in RETRYABLE_HTTP_STATUSES


def execute_step(
    step_id: str,
    *,
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    http_client: httpx.Client | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:
    """Read step context from DB, call Agent POST /steps, persist decision + outbox once."""
    cfg = settings or get_settings()
    factory = session_factory or _get_default_session_factory()
    with factory() as lease, lease.begin():
        if not lease.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(step_id, 0)))):
            return {"status": "in_progress", "step_id": step_id}
        return _execute_step(step_id, factory, cfg, http_client, sleep_fn)


def _reserve_attempt(
    factory: sessionmaker[Session], request: StepRequest, cfg: Settings,
) -> tuple[float, str, int]:
    with factory() as session, session.begin():
        run = session.get(RunRecord, request.run_id, with_for_update=True)
        if run is None or run.state != "RUNNING" or run.current_step_id != request.step_id:
            return 0, "inactive_step", 0
        remaining = (run.created_at + timedelta(seconds=cfg.run_deadline_seconds) - utcnow()).total_seconds()
        if remaining <= 1:
            return 0, "run_deadline", 0
        count = session.scalar(select(func.count()).select_from(AgentAttempt)
                               .where(AgentAttempt.step_id == request.step_id))
        if count >= 1 + cfg.agent_max_retries:
            return 0, "retry_budget", 0
        allocated = session.scalar(select(func.coalesce(func.sum(AgentAttempt.units), 0))
                                   .where(AgentAttempt.run_id == run.run_id))
        if allocated + ATTEMPT_UNITS > cfg.max_run_model_units:
            return 0, "model_budget", 0
        session.add(AgentAttempt(step_id=request.step_id, number=count + 1,
                                 run_id=run.run_id, units=ATTEMPT_UNITS))
        return min(cfg.agent_timeout_seconds, remaining - 1), "", count + 1


def _execute_step(
    step_id: str,
    factory: sessionmaker[Session],
    cfg: Settings,
    http_client: httpx.Client | None,
    sleep_fn: Callable[[float], None],
) -> dict[str, Any]:

    with factory() as session:
        step = session.get(StepRecord, step_id)
        if step is None:
            logger.warning("process_step ignored unknown step_id=%s", step_id)
            return {"status": "not_found", "step_id": step_id}
        if step.status in ("DECIDED", "FAILED") or step.decision_json is not None:
            logger.info("process_step idempotent skip step_id=%s", step_id)
            return {"status": "already_processed", "step_id": step_id}
        raw_request = json.loads(step.request_json)

    step_request = StepRequest.model_validate(scrub_secrets(raw_request))
    url = f"{cfg.agent_url.rstrip('/')}/steps"
    headers = {
        "X-Service-Token": cfg.agent_service_token,
        "X-Trace-Id": step_request.trace_id,
        "Content-Type": "application/json; charset=utf-8",
        "Accept": "application/json",
    }
    request_body = step_request.model_dump(exclude_none=True)

    owns_client = http_client is None
    client = http_client or httpx.Client(timeout=cfg.agent_timeout_seconds)

    last_code = "agent_unavailable"
    last_retryable = True
    started_at = time.monotonic()

    try:
        max_attempts = 1 + cfg.agent_max_retries
        for attempt in range(max_attempts):
            timeout, stop_code, attempt_number = _reserve_attempt(factory, step_request, cfg)
            if not timeout:
                last_code = stop_code
                last_retryable = stop_code == "run_deadline"
                break
            try:
                response = client.post(
                    url,
                    json=request_body,
                    headers=headers | {"X-Step-Timeout-Ms": str(max(1, int(timeout * 1000) - 250))},
                    timeout=timeout,
                )
            except httpx.TimeoutException:
                last_code = "model_timeout"
                last_retryable = True
                logger.warning(
                    "Agent timeout step_id=%s trace_id=%s attempt=%s/%s",
                    step_id,
                    step_request.trace_id,
                    attempt + 1,
                    max_attempts,
                )
                if attempt < max_attempts - 1:
                    sleep_fn(cfg.agent_retry_backoff_seconds * (2**attempt))
                    continue
                break
            except httpx.RequestError as exc:
                last_code = "transport_error"
                last_retryable = True
                logger.warning(
                    "Agent transport error step_id=%s trace_id=%s err=%s attempt=%s/%s",
                    step_id,
                    step_request.trace_id,
                    type(exc).__name__,
                    attempt + 1,
                    max_attempts,
                )
                if attempt < max_attempts - 1:
                    sleep_fn(cfg.agent_retry_backoff_seconds * (2**attempt))
                    continue
                break

            if response.status_code == 200:
                try:
                    raw_decision = response.json()
                    parsed = StepResponse.model_validate(raw_decision).validate_for_request(
                        step_request
                    )
                    decision_dict = parsed.model_dump()
                except (ValueError, ValidationError) as exc:
                    logger.error(
                        "Invalid 200 Agent response step_id=%s trace_id=%s err=%s",
                        step_id,
                        step_request.trace_id,
                        type(exc).__name__,
                    )
                    last_code = "invalid_agent_response"
                    last_retryable = False
                    break

                with factory() as session, session.begin():
                    consumed = response.headers.get("X-Model-Units", "")
                    if consumed.isascii() and consumed.isdecimal() and len(consumed) <= 5:
                        reservation = session.get(AgentAttempt, (step_id, attempt_number))
                        reservation.units = int(consumed)
                    persisted = _persist_step_outcome(
                        session,
                        step_id=step_id,
                        status="DECIDED",
                        decision_payload=decision_dict,
                        event_type="AgentDecision",
                        outbox_topic=cfg.agent_events_topic,
                    )
                    if not persisted:
                        return {"status": "already_processed", "step_id": step_id}
                    emit_audit_log(
                        session=session,
                        run_id=step_request.run_id,
                        actor="coordinator",
                        action=f"StepExecuted:{decision_dict['action']}",
                        trace_id=step_request.trace_id,
                        duration_ms=int((time.monotonic() - started_at) * 1000),
                    )
                return {
                    "status": "decided",
                    "step_id": step_id,
                    "action": decision_dict["action"],
                }

            if response.status_code in NON_RETRYABLE_HTTP_STATUSES:
                code, _ = _extract_error(response, f"http_{response.status_code}")
                logger.warning(
                    "Non-retryable Agent error status=%s code=%s step_id=%s trace_id=%s",
                    response.status_code,
                    code,
                    step_id,
                    step_request.trace_id,
                )
                last_code = code
                last_retryable = False
                break

            if response.status_code in RETRYABLE_HTTP_STATUSES:
                code, retryable = _extract_error(response, f"http_{response.status_code}")
                last_code = code
                last_retryable = retryable
                logger.warning(
                    "Retryable Agent error status=%s code=%s step_id=%s trace_id=%s attempt=%s/%s",
                    response.status_code,
                    code,
                    step_id,
                    step_request.trace_id,
                    attempt + 1,
                    max_attempts,
                )
                if retryable and attempt < max_attempts - 1:
                    sleep_fn(cfg.agent_retry_backoff_seconds * (2**attempt))
                    continue
                break

            code, retryable = _extract_error(response, f"http_{response.status_code}")
            last_code = code
            last_retryable = retryable
            logger.error(
                "Unexpected Agent status=%s code=%s step_id=%s trace_id=%s",
                response.status_code,
                code,
                step_id,
                step_request.trace_id,
            )
            break

        next_step = (
            "Повторите запрос через несколько секунд или проверьте статус сервиса."
            if last_retryable
            else "Уточните параметры запроса и попробуйте снова."
        )
        failed_payload = {
            "step_id": step_id,
            "code": last_code,
            "retryable": last_retryable,
            "trace_id": step_request.trace_id,
            "next_step": next_step,
        }
        with factory() as session, session.begin():
            persisted = _persist_step_outcome(
                session,
                step_id=step_id,
                status="FAILED",
                decision_payload=failed_payload,
                event_type="AgentFailed",
                outbox_topic=cfg.agent_events_topic,
                error_code=last_code,
            )
            if not persisted:
                return {"status": "already_processed", "step_id": step_id}
            emit_audit_log(
                session=session,
                run_id=step_request.run_id,
                actor="coordinator",
                action=f"StepFailed:{last_code}",
                trace_id=step_request.trace_id,
                duration_ms=int((time.monotonic() - started_at) * 1000),
            )
        return {
            "status": "failed",
            "step_id": step_id,
            "code": last_code,
            "retryable": last_retryable,
        }
    finally:
        if owns_client:
            client.close()


@celery_app.task(name="process_step", ignore_result=True)
def process_step(step_id: str) -> dict[str, Any]:
    if not isinstance(step_id, str) or not step_id.strip():
        raise ValueError("step_id must be a non-blank string")
    return execute_step(step_id)


def dispatch_step_to_celery(step_id: str, queue: str | None = None) -> str:
    cfg = get_settings()
    task_id = str(uuid4())
    celery_app.send_task(
        "process_step",
        args=[step_id],
        kwargs={},
        queue=queue or cfg.celery_queue,
        task_id=task_id,
    )
    return task_id
