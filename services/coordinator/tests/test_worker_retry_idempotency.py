from __future__ import annotations

import json
from datetime import timedelta

import httpx
import psycopg

from coordinator_app.models import OutboxEvent, RunRecord, StepRecord, utcnow
from coordinator_app.orchestrator import process_incoming_event
from coordinator_app.runner import dispatch_pending_steps
from coordinator_app.schemas import make_envelope
from coordinator_app.tasks import execute_step


def _seed_pending_step(session_factory, step_id: str = "run-r1-s1") -> None:
    with session_factory() as session, session.begin():
        session.add(
            RunRecord(
                run_id="run-r1",
                trace_id="trace-r1",
                owner_id="user-1",
                state="RUNNING",
                version=1,
                step_count=1,
                current_step_id=step_id,
                active_message="Сколько денег?",
            )
        )
        session.add(
            StepRecord(
                step_id=step_id,
                run_id="run-r1",
                step_number=1,
                trace_id="trace-r1",
                status="PENDING",
                request_json=json.dumps(
                    {
                        "schema_version": 1,
                        "run_id": "run-r1",
                        "step_id": step_id,
                        "trace_id": "trace-r1",
                        "message": "Сколько денег?",
                        "history": [],
                        "observations": [],
                        "allowed_actions": ["bank_read", "answer"],
                    }
                ),
                celery_dispatched=False,
            )
        )


def test_worker_retries_503_and_persists_once(session_factory, settings) -> None:
    _seed_pending_step(session_factory, "run-r1-s1")
    attempts = 0
    sleep_calls: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                503,
                json={
                    "code": "model_unavailable",
                    "message": "Model unavailable",
                    "trace_id": "trace-r1",
                    "step_id": "run-r1-s1",
                    "retryable": True,
                    "details": [],
                },
            )
        return httpx.Response(
            200,
            json={
                "step_id": "run-r1-s1",
                "action": "bank_read",
                "arguments": {"operation": "list_accounts", "filters": {}},
                "evidence": [],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res1 = execute_step(
        "run-r1-s1",
        session_factory=session_factory,
        settings=settings,
        http_client=client,
        sleep_fn=sleep_calls.append,
    )
    assert res1["status"] == "decided"
    assert attempts == 2
    assert len(sleep_calls) == 1

    # Idempotent re-execution must NOT call agent again or duplicate outbox
    res2 = execute_step(
        "run-r1-s1",
        session_factory=session_factory,
        settings=settings,
        http_client=client,
    )
    assert res2["status"] == "already_processed"
    assert attempts == 2
    with session_factory() as session:
        assert session.query(OutboxEvent).count() == 1


def test_worker_exhausts_504_retries_and_emits_retryable_agent_failed(session_factory, settings) -> None:
    _seed_pending_step(session_factory, "run-r1-s1")
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(
            504,
            json={
                "code": "model_timeout",
                "message": "Timed out",
                "trace_id": "trace-r1",
                "step_id": "run-r1-s1",
                "retryable": True,
                "details": [],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = execute_step(
        "run-r1-s1",
        session_factory=session_factory,
        settings=settings,
        http_client=client,
        sleep_fn=lambda _s: None,
    )
    assert res == {
        "status": "failed",
        "step_id": "run-r1-s1",
        "code": "model_timeout",
        "retryable": True,
    }
    assert attempts == 3  # 1 initial + 2 retries
    with session_factory() as session:
        outbox = session.query(OutboxEvent).one()
        evt = json.loads(outbox.payload_json)
        assert evt["type"] == "AgentFailed"
        assert evt["payload"]["step_id"] == "run-r1-s1"
        assert evt["payload"]["code"] == "model_timeout"
        assert evt["payload"]["retryable"] is True
        assert evt["payload"]["trace_id"] == "trace-r1"
        assert evt["payload"]["next_step"]


def test_worker_fails_immediately_on_401_and_400(session_factory, settings) -> None:
    for idx, (status_code, code) in enumerate([(401, "auth_invalid_credentials"), (400, "validation_error")], start=1):
        step_id = f"run-r1-s{idx}"
        if idx == 2:
            with session_factory() as session, session.begin():
                session.get(RunRecord, "run-r1").current_step_id = step_id
                session.add(
                    StepRecord(
                        step_id=step_id,
                        run_id="run-r1",
                        step_number=2,
                        trace_id="trace-r1",
                        status="PENDING",
                        request_json=json.dumps(
                            {
                                "schema_version": 1,
                                "run_id": "run-r1",
                                "step_id": step_id,
                                "trace_id": "trace-r1",
                                "message": "hi",
                                "history": [],
                                "observations": [],
                                "allowed_actions": ["answer"],
                            }
                        ),
                    )
                )
        else:
            _seed_pending_step(session_factory, step_id)

        attempts = 0

        def handler(_req: httpx.Request, sc: int = status_code, c: str = code, sid: str = step_id) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(
                sc,
                json={"code": c, "message": "err", "trace_id": "trace-r1", "step_id": sid, "retryable": False, "details": []},
            )

        client = httpx.Client(transport=httpx.MockTransport(handler))
        res = execute_step(step_id, session_factory=session_factory, settings=settings, http_client=client)
        assert attempts == 1
        assert res["status"] == "failed"
        assert res["code"] == code
        assert res["retryable"] is False


def test_event_dedup_and_crash_recovery_celery_dispatch(session_factory, settings) -> None:
    # Verify PostgreSQL connectivity on test schema
    pg_dsn = settings.db_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(pg_dsn) as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1

    evt = make_envelope(
        event_id="evt-dup-1",
        event_type="ChatSubmitted",
        run_id="run-dup",
        trace_id="trace-dup",
        payload={"command_id": "cmd-dup", "owner_id": "user-1", "message": "Баланс"},
    )
    with session_factory() as session, session.begin():
        assert process_incoming_event(session, "ui.commands", evt, settings) is True
        # Duplicate delivery of same event_id is ignored
        assert process_incoming_event(session, "ui.commands", evt, settings) is False

    dispatched_steps: list[str] = []
    count = dispatch_pending_steps(
        session_factory,
        settings,
        dispatcher=lambda sid, _q: dispatched_steps.append(sid) or "task-1",
    )
    assert count == 1
    assert dispatched_steps == ["run-dup-s1"]

    # Second pass immediately does NOT re-dispatch
    assert (
        dispatch_pending_steps(
            session_factory,
            settings,
            dispatcher=lambda sid, _q: dispatched_steps.append(sid) or "task-2",
        )
        == 0
    )

    # Simulate stale PENDING step after worker crash -> reclaimed after stale_step_timeout_seconds
    with session_factory() as session, session.begin():
        step = session.get(StepRecord, "run-dup-s1")
        assert step is not None
        step.updated_at = utcnow() - timedelta(seconds=settings.stale_step_timeout_seconds + 5)

    assert (
        dispatch_pending_steps(
            session_factory,
            settings,
            dispatcher=lambda sid, _q: dispatched_steps.append(sid) or "task-3",
        )
        == 1
    )
    assert dispatched_steps == ["run-dup-s1", "run-dup-s1"]
