from __future__ import annotations

import json
from typing import Any

import httpx
from conftest import validate_agent_request, validate_kafka_topic
from sqlalchemy import select

from coordinator_app.models import OutboxEvent, RunRecord, StepRecord
from coordinator_app.orchestrator import process_incoming_event
from coordinator_app.runner import fetch_pending_outbox, handle_kafka_batch, mark_outbox_published
from coordinator_app.schemas import make_envelope
from coordinator_app.tasks import execute_step


def _drain_outbox(session_factory) -> list[tuple[str, dict[str, Any]]]:
    items = fetch_pending_outbox(session_factory, 100)
    published: list[tuple[str, dict[str, Any]]] = []
    for outbox_id, _eid, topic, _key, payload_json in items:
        published.append((topic, json.loads(payload_json)))
        mark_outbox_published(session_factory, outbox_id)
    return published


def test_s1_balance_end_to_end(session_factory, settings) -> None:
    agent_calls: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Service-Token"] == "secret-service-token"
        body = json.loads(request.content)
        validate_agent_request(body)
        agent_calls.append(body)
        if len(agent_calls) == 1:
            assert body["observations"] == []
            assert set(body["allowed_actions"]) == {"bank_read", "clarify", "answer"}
            return httpx.Response(
                200,
                json={
                    "step_id": body["step_id"],
                    "action": "bank_read",
                    "arguments": {"operation": "list_accounts", "filters": {}},
                    "evidence": [],
                },
            )
        assert len(body["observations"]) == 1
        obs = body["observations"][0]
        assert obs["kind"] == "accounts"
        assert obs["accounts"][0]["balance"] == "3000.00"
        return httpx.Response(
            200,
            json={
                "step_id": body["step_id"],
                "action": "answer",
                "arguments": {
                    "text": "На счёте acc_byn_01 доступно 3000.00 BYN.",
                    "sources": [obs["id"], "acc_byn_01"],
                },
                "evidence": [obs["id"]],
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))

    # 1. ChatSubmitted arrives on ui.commands
    chat_evt = make_envelope(
        event_id="evt-chat-s1",
        event_type="ChatSubmitted",
        run_id="run-s1",
        trace_id="trace-s1",
        payload={
            "command_id": "cmd-chat-s1",
            "owner_id": "user-1",
            "message": "Сколько у меня сейчас денег?",
        },
    )
    assert handle_kafka_batch(session_factory, settings, [("ui.commands", json.dumps(chat_evt).encode())]) == 1

    outbox_1 = _drain_outbox(session_factory)
    assert len(outbox_1) == 1
    assert outbox_1[0][0] == "ui.events"
    validate_kafka_topic("ui.events", outbox_1[0][1])
    assert outbox_1[0][1]["payload"]["state"] == "RUNNING"
    assert outbox_1[0][1]["payload"]["activity"] == "assistant"

    # 2. Celery worker executes step 1
    res1 = execute_step("run-s1-s1", session_factory=session_factory, settings=settings, http_client=client)
    assert res1["status"] == "decided"
    outbox_2 = _drain_outbox(session_factory)
    assert len(outbox_2) == 1
    topic, agent_dec_evt = outbox_2[0]
    assert topic == "agent.events"
    validate_kafka_topic("agent.events", agent_dec_evt)

    # 3. Orchestrator consumes AgentDecision -> emits Balance to bank.commands
    handle_kafka_batch(session_factory, settings, [("agent.events", json.dumps(agent_dec_evt).encode())])
    outbox_3 = _drain_outbox(session_factory)
    assert len(outbox_3) == 2
    _, bank_progress = next(item for item in outbox_3 if item[0] == "ui.events")
    validate_kafka_topic("ui.events", bank_progress)
    assert bank_progress["payload"]["activity"] == "bank"
    topic, bank_cmd_evt = next(item for item in outbox_3 if item[0] == "bank.commands")
    assert topic == "bank.commands"
    validate_kafka_topic("bank.commands", bank_cmd_evt)
    assert bank_cmd_evt["type"] == "Balance"
    assert bank_cmd_evt["payload"]["owner_id"] == "user-1"

    # 4. Bank returns Balance BankResult -> orchestrator creates step 2
    bank_res_evt = make_envelope(
        event_id="evt-bank-s1",
        event_type="BankResult",
        run_id="run-s1",
        trace_id="trace-s1",
        causation_id=bank_cmd_evt["payload"]["command_id"],
        payload={
            "command_id": bank_cmd_evt["payload"]["command_id"],
            "operation": "Balance",
            "status": "OK",
            "accounts": [
                {
                    "account_id": "acc_byn_01",
                    "currency": "BYN",
                    "balance": "3000.00",
                    "available": "3000.00",
                }
            ],
        },
    )
    handle_kafka_batch(session_factory, settings, [("bank.events", json.dumps(bank_res_evt).encode())])

    # 5. Celery worker executes step 2 -> answer
    res2 = execute_step("run-s1-s2", session_factory=session_factory, settings=settings, http_client=client)
    assert res2["action"] == "answer"
    outbox_4 = [item for item in _drain_outbox(session_factory) if item[0] == "agent.events"]
    assert outbox_4[0][0] == "agent.events"
    handle_kafka_batch(session_factory, settings, [("agent.events", json.dumps(outbox_4[0][1]).encode())])

    outbox_5 = _drain_outbox(session_factory)
    assert len(outbox_5) == 1
    assert outbox_5[0][0] == "ui.events"
    validate_kafka_topic("ui.events", outbox_5[0][1])
    assert outbox_5[0][1]["payload"]["state"] == "COMPLETED"
    assert "3000.00 BYN" in outbox_5[0][1]["payload"]["message"]


def test_s4_draft_approval_and_mx_status_flow(session_factory, settings) -> None:
    step_answers = [
        {
            "action": "bank_read",
            "arguments": {"operation": "find_counterparty", "filters": {"query": "ООО Ромашка"}},
            "evidence": [],
        },
        {
            "action": "draft",
            "arguments": {
                "account_id": "acc_byn_01",
                "counterparty_id": "cp_romashka_01",
                "amount": "1500.00",
                "currency": "BYN",
                "purpose": "Оплата по счёту за услуги",
            },
            "evidence_idx": 0,
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        validate_agent_request(body)
        idx = len(body["observations"])
        spec = step_answers[idx]
        evidence = [body["observations"][spec["evidence_idx"]]["id"]] if "evidence_idx" in spec else []
        return httpx.Response(
            200,
            json={
                "step_id": body["step_id"],
                "action": spec["action"],
                "arguments": spec["arguments"],
                "evidence": evidence,
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))

    chat_evt = make_envelope(
        event_id="evt-chat-s4",
        event_type="ChatSubmitted",
        run_id="run-s4",
        trace_id="trace-s4",
        payload={
            "command_id": "cmd-chat-s4",
            "owner_id": "user-1",
            "message": "Оплати счёт ООО Ромашка на 1500 BYN за услуги",
        },
    )
    handle_kafka_batch(session_factory, settings, [("ui.commands", json.dumps(chat_evt).encode())])
    _drain_outbox(session_factory)

    # Step 1: find_counterparty
    execute_step("run-s4-s1", session_factory=session_factory, settings=settings, http_client=client)
    _, dec1 = _drain_outbox(session_factory)[0]
    handle_kafka_batch(session_factory, settings, [("agent.events", json.dumps(dec1).encode())])
    _, find_cp_cmd = next(item for item in _drain_outbox(session_factory) if item[0] == "bank.commands")
    validate_kafka_topic("bank.commands", find_cp_cmd)

    cp_res = make_envelope(
        event_id="evt-cp-s4",
        event_type="BankResult",
        run_id="run-s4",
        trace_id="trace-s4",
        causation_id=find_cp_cmd["payload"]["command_id"],
        payload={
            "command_id": find_cp_cmd["payload"]["command_id"],
            "operation": "FindCounterparty",
            "status": "OK",
            "candidates": [{"id": "cp_romashka_01", "name": "ООО Ромашка"}],
        },
    )
    handle_kafka_batch(session_factory, settings, [("bank.events", json.dumps(cp_res).encode())])

    # Step 2: create draft
    execute_step("run-s4-s2", session_factory=session_factory, settings=settings, http_client=client)
    _, dec2 = next(item for item in _drain_outbox(session_factory) if item[0] == "agent.events")
    handle_kafka_batch(session_factory, settings, [("agent.events", json.dumps(dec2).encode())])
    _, draft_cmd = next(item for item in _drain_outbox(session_factory) if item[0] == "bank.commands")
    validate_kafka_topic("bank.commands", draft_cmd)
    assert draft_cmd["type"] == "CreateDraft"

    draft_res = make_envelope(
        event_id="evt-draft-s4",
        event_type="BankResult",
        run_id="run-s4",
        trace_id="trace-s4",
        causation_id=draft_cmd["payload"]["command_id"],
        payload={
            "command_id": draft_cmd["payload"]["command_id"],
            "operation": "CreateDraft",
            "status": "AWAITING_CONFIRMATION",
            "payment_id": "pay-s4-1",
            "draft_version": 1,
            "recipient": "ООО Ромашка",
            "account_id": "acc_byn_01",
            "amount": "1500.00",
            "currency": "BYN",
            "purpose": "Оплата по счёту за услуги",
            "fee": "0.00",
        },
    )
    handle_kafka_batch(session_factory, settings, [("bank.events", json.dumps(draft_res).encode())])
    ui_evts = _drain_outbox(session_factory)
    assert len(ui_evts) == 1
    validate_kafka_topic("ui.events", ui_evts[0][1])
    assert ui_evts[0][1]["payload"]["state"] == "WAITING_CONFIRMATION"
    assert ui_evts[0][1]["payload"]["card"]["total"] == "1500.00"

    # Duplicate PaymentApproved must not dispatch any bank command
    for idx in (1, 2):
        approved_evt = make_envelope(
            event_id=f"evt-approved-{idx}",
            event_type="PaymentApproved",
            run_id="run-s4",
            trace_id="trace-s4",
            payload={
                "command_id": f"cmd-app-{idx}",
                "payment_id": "pay-s4-1",
                "draft_version": 1,
                "decision_id": "dec-s4-1",
            },
        )
        handle_kafka_batch(session_factory, settings, [("ui.commands", json.dumps(approved_evt).encode())])

    post_approve_outbox = _drain_outbox(session_factory)
    assert all(topic != "bank.commands" for topic, _ in post_approve_outbox)

    # Async MX status update: ACCEPTED_BY_BANK (v1) then CREDITED (v2)
    mx_v1 = make_envelope(
        event_id="evt-mx-1",
        event_type="BankResult",
        run_id="run-s4",
        trace_id="trace-s4",
        payload={
            "operation": "PaymentStatus",
            "status": "ACCEPTED_BY_BANK",
            "display_status": "Принят банком",
            "payment_id": "pay-s4-1",
            "draft_version": 1,
            "state_version": 1,
            "amount": "1500.00",
            "currency": "BYN",
            "account_balance_after": "1500.00",
        },
    )
    mx_v2 = make_envelope(
        event_id="evt-mx-2",
        event_type="BankResult",
        run_id="run-s4",
        trace_id="trace-s4",
        payload={
            "operation": "PaymentStatus",
            "status": "CREDITED",
            "display_status": "Зачислен",
            "payment_id": "pay-s4-1",
            "draft_version": 1,
            "state_version": 2,
            "amount": "1500.00",
            "currency": "BYN",
            "account_balance_after": "1500.00",
        },
    )
    # Deliver v2 first, then stale v1 -> only v2 must apply
    handle_kafka_batch(session_factory, settings, [("bank.events", json.dumps(mx_v2).encode())])
    handle_kafka_batch(session_factory, settings, [("bank.events", json.dumps(mx_v1).encode())])
    mx_outbox = _drain_outbox(session_factory)
    assert len(mx_outbox) == 1
    assert mx_outbox[0][0] == "ui.events"
    payload = mx_outbox[0][1]["payload"]
    assert payload["state"] == "COMPLETED"
    assert payload["bank_result"]["status"] == "CREDITED"
    assert payload["payment_status"]["kind"] == "payment_status"
    assert payload["payment_status"]["account_balance_after"] == "1500.00"


def test_s7_policy_refusal_and_rules_found_and_clarify_resume(session_factory, settings) -> None:
    with session_factory() as session, session.begin():
        # Step 1: ChatSubmitted -> clarify
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="evt-c1",
                event_type="ChatSubmitted",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={"command_id": "c1", "owner_id": "u1", "message": "Оплати Ромашке 1500"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="evt-a1",
                event_type="AgentDecision",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={
                    "step_id": "run-s7-s1",
                    "action": "clarify",
                    "arguments": {"question": "Подтвердите назначение платежа."},
                    "evidence": [],
                },
            ),
            settings,
        )
        run = session.get(RunRecord, "run-s7")
        assert run is not None and run.state == "WAITING_CLARIFICATION"

        # Resume after clarify
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="evt-c2",
                event_type="ChatSubmitted",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={"command_id": "c2", "owner_id": "u1", "message": "За услуги"},
            ),
            settings,
        )
        assert run.state == "RUNNING"
        assert run.current_step_id == "run-s7-s2"

        # Step 2: draft -> CreateDraft rejected POL-003 -> search_rules -> RulesFound -> answer
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="evt-a2",
                event_type="AgentDecision",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={
                    "step_id": "run-s7-s2",
                    "action": "draft",
                    "arguments": {
                        "account_id": "acc_byn_01",
                        "counterparty_id": "cp_romashka_01",
                        "amount": "1500.00",
                        "currency": "BYN",
                        "purpose": "За услуги",
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="evt-b-rej",
                event_type="BankResult",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={
                    "command_id": "cmd-run-s7-s2",
                    "operation": "CreateDraft",
                    "status": "REJECTED",
                    "account_id": "acc_byn_01",
                    "counterparty_id": "cp_romashka_01",
                    "requested_amount": "1500.00",
                    "available_amount": "800.00",
                    "deficit_amount": "700.00",
                    "currency": "BYN",
                    "rejection_reasons": [
                        {
                            "rule_id": "POL-003",
                            "rule_version": "v1",
                            "severity": "block",
                            "reason": "Недостаточно средств",
                        }
                    ],
                },
            ),
            settings,
        )
        assert run.current_step_id == "run-s7-s3"

        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="evt-a3",
                event_type="AgentDecision",
                run_id="run-s7",
                trace_id="trace-s7",
                payload={
                    "step_id": "run-s7-s3",
                    "action": "search_rules",
                    "arguments": {"query": "POL-003", "rule_id": "POL-003", "rule_version": "v1"},
                    "evidence": [],
                },
            ),
            settings,
        )
        # Verify legacy flat knowledge response is also accepted cleanly
        process_incoming_event(
            session,
            "knowledge.events",
            {
                "event_id": "evt-k1",
                "event_type": "RulesFound",
                "schema_version": "1.0",
                "command_id": "cmd-run-s7-s3",
                "run_id": "run-s7",
                "trace_id": "trace-s7",
                "rules": [
                    {
                        "rule_id": "POL-003",
                        "version": "v1",
                        "title": "Достаточность средств",
                        "severity": "block",
                        "explanation": "Блокировка при нехватке средств.",
                        "source_ref": "Регламент СДБО §3.3",
                        "source_version": "1",
                    }
                ],
            },
            settings,
        )
        step4 = session.get(StepRecord, "run-s7-s4")
        assert step4 is not None
        req4 = json.loads(step4.request_json)
        validate_agent_request(req4)
        kinds = [obs["kind"] for obs in req4["observations"]]
        assert kinds == ["policy_refusal", "rules_found"]
        assert req4["observations"][1]["rules"][0]["excerpt"] == "Блокировка при нехватке средств."


def test_max_steps_limit_enforced(session_factory, settings) -> None:
    settings_2 = settings.model_copy(update={"max_steps_per_run": 2})
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-chat",
                event_type="ChatSubmitted",
                run_id="run-limit",
                trace_id="trace-limit",
                payload={"command_id": "c-1", "owner_id": "u1", "message": "Баланс"},
            ),
            settings_2,
        )
        for step_num in (1, 2):
            step_id = f"run-limit-s{step_num}"
            process_incoming_event(
                session,
                "agent.events",
                make_envelope(
                    event_id=f"e-dec-{step_num}",
                    event_type="AgentDecision",
                    run_id="run-limit",
                    trace_id="trace-limit",
                    payload={
                        "step_id": step_id,
                        "action": "bank_read",
                        "arguments": {"operation": "list_accounts", "filters": {}},
                        "evidence": [],
                    },
                ),
                settings_2,
            )
            process_incoming_event(
                session,
                "bank.events",
                make_envelope(
                    event_id=f"e-bank-{step_num}",
                    event_type="BankResult",
                    run_id="run-limit",
                    trace_id="trace-limit",
                    payload={
                        "command_id": f"cmd-{step_id}",
                        "operation": "Balance",
                        "status": "OK",
                        "accounts": [],
                    },
                ),
                settings_2,
            )
        run = session.get(RunRecord, "run-limit")
        assert run is not None
        assert run.state == "FAILED"
        outbox_rows = session.query(OutboxEvent).filter(OutboxEvent.topic == "ui.events").all()
        last_ui = json.loads(outbox_rows[-1].payload_json)
        assert last_ui["payload"]["state"] == "FAILED"
        assert "лимит шагов" in last_ui["payload"]["rejection"]


def test_run_updated_emits_structured_clarify_forecast_sources_and_trace(session_factory, settings) -> None:
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-fc-chat",
                event_type="ChatSubmitted",
                run_id="run-fc",
                trace_id="trace-fc",
                payload={"command_id": "c-fc", "owner_id": "u1", "message": "Хватит ли денег к пятнице?"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-fc-d1",
                event_type="AgentDecision",
                run_id="run-fc",
                trace_id="trace-fc",
                payload={
                    "step_id": "run-fc-s1",
                    "action": "bank_read",
                    "arguments": {
                        "operation": "calculate_forecast",
                        "filters": {"currency": "BYN", "target_date": "2026-12-04"},
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-fc-b1",
                event_type="BankResult",
                run_id="run-fc",
                trace_id="trace-fc",
                payload={
                    "command_id": "cmd-run-fc-s1",
                    "operation": "Forecast",
                    "status": "OK",
                    "currency": "BYN",
                    "balance_as_of": "2026-12-03",
                    "target_date": "2026-12-04",
                    "starting_balance": "3000.00",
                    "expected_inflows": "500.00",
                    "expected_outflows": "700.00",
                    "projected_balance": "2800.00",
                    "assumptions": ["Ожидается аренда 700 BYN"],
                    "data_gaps": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-fc-d2",
                event_type="AgentDecision",
                run_id="run-fc",
                trace_id="trace-fc",
                payload={
                    "step_id": "run-fc-s2",
                    "action": "answer",
                    "arguments": {
                        "text": "Прогноз на 2026-12-04: 2800.00 BYN.",
                        "sources": ["obs_1_1_cmd-run-fc-s1"],
                        "next_step": "Уточните сумму покупки при необходимости.",
                    },
                    "evidence": ["obs_1_1_cmd-run-fc-s1"],
                },
            ),
            settings,
        )

    outbox = _drain_outbox(session_factory)
    ui_events = [evt for topic, evt in outbox if topic == "ui.events"]
    assert [event["payload"].get("activity") for event in ui_events] == ["assistant", "bank", "assistant", None]
    for evt in ui_events:
        validate_kafka_topic("ui.events", evt)
    final_payload = ui_events[-1]["payload"]
    assert final_payload["state"] == "COMPLETED"
    assert final_payload["forecast"]["expected"] == "2800.00"
    assert final_payload["forecast"]["horizon"] == "До 2026-12-04"
    assert final_payload["forecast"]["assumptions"] == ["Ожидается аренда 700 BYN"]
    assert final_payload["sources"][0]["id"] == "obs_1_1_cmd-run-fc-s1"
    assert final_payload["next_step"] == "Уточните сумму покупки при необходимости."
    assert len(final_payload["trace"]) >= 3
    assert 2 <= len(final_payload["plan"]) <= 5
    assert all(item["status"] == "completed" for item in final_payload["plan"])
    assert all("purpose" in step and "status" in step for step in final_payload["trace"])
    assert any(step.get("arguments") for step in final_payload["trace"])
    assert any(entry["action"] == "ChatSubmitted" for entry in final_payload["audit"])
    assert any(entry["action"].startswith("AgentDecision") for entry in final_payload["audit"])
    assert any(entry["action"].startswith("BankResult") for entry in final_payload["audit"])

    # Also verify clarify emits structured choices
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-cl-chat",
                event_type="ChatSubmitted",
                run_id="run-cl",
                trace_id="trace-cl",
                payload={"command_id": "c-cl", "owner_id": "u1", "message": "Оплати Агро"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-cl-d1",
                event_type="AgentDecision",
                run_id="run-cl",
                trace_id="trace-cl",
                payload={
                    "step_id": "run-cl-s1",
                    "action": "clarify",
                    "arguments": {
                        "question": "Какого контрагента выбрать?",
                        "candidate_ids": ["cp_agro_1", "cp_agro_2"],
                        "options": ["ООО Агро-Плюс", "ООО Агро Сервис"],
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
    outbox_cl = _drain_outbox(session_factory)
    cl_ui = [evt for topic, evt in outbox_cl if topic == "ui.events"][-1]
    validate_kafka_topic("ui.events", cl_ui)
    assert cl_ui["payload"]["choices"] == [
        {"id": "cp_agro_1", "label": "ООО Агро-Плюс", "message": "ООО Агро-Плюс"},
        {"id": "cp_agro_2", "label": "ООО Агро Сервис", "message": "ООО Агро Сервис"},
    ]


def test_choice_id_continuation_filters_candidates_and_preserves_context(session_factory, settings) -> None:
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-choice-1",
                event_type="ChatSubmitted",
                run_id="run-choice-1",
                trace_id="trace-choice",
                payload={"command_id": "c-choice-1", "owner_id": "u-choice", "message": "Заплати Агро 3000"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-choice-2",
                event_type="AgentDecision",
                run_id="run-choice-1",
                trace_id="trace-choice",
                payload={
                    "step_id": "run-choice-1-s1",
                    "action": "clarify",
                    "arguments": {
                        "question": "Кого выбрать?",
                        "candidate_ids": ["cp-agro-1", "cp-agro-2"],
                        "options": ["Агро-Плюс", "Агро Сервис"],
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
        previous = session.get(RunRecord, "run-choice-1")
        previous.observations_json = json.dumps([{
            "id": "obs-cp",
            "kind": "counterparty_candidates",
            "candidates": [
                {"id": "cp-agro-1", "name": "Агро-Плюс"},
                {"id": "cp-agro-2", "name": "Агро Сервис"},
            ],
        }], ensure_ascii=False)
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-choice-3",
                event_type="ChatSubmitted",
                run_id="run-choice-2",
                trace_id="trace-choice-2",
                payload={
                    "command_id": "c-choice-3",
                    "owner_id": "u-choice",
                    "message": "Агро-Плюс",
                    "continuation_id": "run-choice-1",
                    "choice_id": "cp-agro-1",
                },
            ),
            settings,
        )
        run = session.get(RunRecord, "run-choice-2")
        assert run is not None
        assert "Заплати Агро 3000" in run.active_message and "Агро-Плюс" in run.active_message
        observations = json.loads(run.observations_json)
        assert observations[0]["candidates"] == [{"id": "cp-agro-1", "name": "Агро-Плюс"}]
        step = session.scalars(select(StepRecord).where(StepRecord.run_id == "run-choice-2")).first()
        assert step is not None
        request = json.loads(step.request_json)
        assert request["observations"][0]["candidates"][0]["id"] == "cp-agro-1"


def test_textual_cancel_revokes_otp_and_is_idempotent(session_factory, settings) -> None:
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-1",
                event_type="ChatSubmitted",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={"command_id": "c-tc-1", "owner_id": "u1", "message": "Оплати 100 BYN"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-tc-2",
                event_type="AgentDecision",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={
                    "step_id": "run-tc-s1",
                    "action": "draft",
                    "arguments": {
                        "account_id": "acc_1",
                        "counterparty_id": "cp_1",
                        "amount": "100.00",
                        "currency": "BYN",
                        "purpose": "Услуги",
                        "reserve_amount": "500.00",
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-tc-3",
                event_type="BankResult",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={
                    "command_id": "cmd-run-tc-s1",
                    "operation": "CreateDraft",
                    "status": "AWAITING_CONFIRMATION",
                    "payment_id": "pay-tc-1",
                    "document_id": 20095,
                    "draft_version": 1,
                    "min_balance": "500.00",
                },
            ),
            settings,
        )
        # User approves (OTP) first
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-4",
                event_type="PaymentApproved",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={
                    "command_id": "c-tc-4",
                    "payment_id": "pay-tc-1",
                    "draft_version": 1,
                    "decision_id": "dec-1",
                },
            ),
            settings,
        )
        # Textual decline "Нет" cancels the draft.
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-5",
                event_type="ChatSubmitted",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={"command_id": "c-tc-5", "owner_id": "u1", "message": "Нет"},
            ),
            settings,
        )
        run = session.get(RunRecord, "run-tc")
        assert run is not None
        assert run.payment_approved_json is None
        card = json.loads(run.payment_card_json or "{}")
        assert card["min_balance"] == "500.00"
        assert card["document_id"] == "20095"

    outbox = _drain_outbox(session_factory)
    create_cmds = [evt for topic, evt in outbox if topic == "bank.commands" and evt["type"] == "CreateDraft"]
    assert create_cmds[0]["payload"]["arguments"]["min_balance"] == "500.00"
    validate_kafka_topic("bank.commands", create_cmds[0])
    cancel_cmds = [evt for topic, evt in outbox if topic == "bank.commands" and evt["type"] == "CancelDraft"]
    assert len(cancel_cmds) == 1
    validate_kafka_topic("bank.commands", cancel_cmds[0])

    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-tc-6",
                event_type="BankResult",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={
                    "command_id": cancel_cmds[0]["payload"]["command_id"],
                    "operation": "CancelDraft",
                    "status": "CANCELLED",
                    "payment_id": "pay-tc-1",
                    "draft_version": 1,
                },
            ),
            settings,
        )
        # Repeated textual cancel on terminal CANCELLED must be idempotent
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-7",
                event_type="ChatSubmitted",
                run_id="run-tc",
                trace_id="trace-tc",
                payload={"command_id": "c-tc-7", "owner_id": "u1", "message": "Отмени"},
            ),
            settings,
        )
        run = session.get(RunRecord, "run-tc")
        assert run is not None and run.state == "CANCELLED"

    outbox2 = _drain_outbox(session_factory)
    assert [evt for topic, evt in outbox2 if topic == "bank.commands"] == []
    ui2 = [evt for topic, evt in outbox2 if topic == "ui.events"]
    assert ui2[-1]["payload"]["state"] == "CANCELLED"
    validate_kafka_topic("ui.events", ui2[-1])

    # Also verify continuation_id cancel on a new run_id and repeated continuation_id cancel
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-cont-1",
                event_type="ChatSubmitted",
                run_id="run-tc-draft2",
                trace_id="trace-tc-2",
                payload={"command_id": "c-tc-d2", "owner_id": "u1", "message": "Оплати 50 BYN"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-tc-cont-2",
                event_type="AgentDecision",
                run_id="run-tc-draft2",
                trace_id="trace-tc-2",
                payload={
                    "step_id": "run-tc-draft2-s1",
                    "action": "draft",
                    "arguments": {
                        "account_id": "acc_1",
                        "counterparty_id": "cp_1",
                        "amount": "50.00",
                        "currency": "BYN",
                        "purpose": "Услуги",
                    },
                    "evidence": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-tc-cont-3",
                event_type="BankResult",
                run_id="run-tc-draft2",
                trace_id="trace-tc-2",
                payload={
                    "command_id": "cmd-run-tc-draft2-s1",
                    "operation": "CreateDraft",
                    "status": "AWAITING_CONFIRMATION",
                    "payment_id": "pay-tc-2",
                    "document_id": 20096,
                    "draft_version": 1,
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-cont-4",
                event_type="ChatSubmitted",
                run_id="run-tc-cancel-cont",
                trace_id="trace-tc-2b",
                payload={
                    "command_id": "c-tc-cont-4",
                    "owner_id": "u1",
                    "message": "Отмени",
                    "continuation_id": "run-tc-draft2",
                },
            ),
            settings,
        )
    outbox_c1 = _drain_outbox(session_factory)
    cancel_cont_cmds = [evt for topic, evt in outbox_c1 if topic == "bank.commands" and evt["type"] == "CancelDraft"]
    assert len(cancel_cont_cmds) == 1
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-tc-cont-5",
                event_type="BankResult",
                run_id="run-tc-cancel-cont",
                trace_id="trace-tc-2b",
                payload={
                    "command_id": cancel_cont_cmds[0]["payload"]["command_id"],
                    "operation": "CancelDraft",
                    "status": "CANCELLED",
                    "payment_id": "pay-tc-2",
                    "draft_version": 1,
                },
            ),
            settings,
        )
        # Repeated cancel referencing the original draft run_id via continuation_id
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-tc-cont-6",
                event_type="ChatSubmitted",
                run_id="run-tc-cancel-repeat",
                trace_id="trace-tc-2c",
                payload={
                    "command_id": "c-tc-cont-6",
                    "owner_id": "u1",
                    "message": "Отмени",
                    "continuation_id": "run-tc-draft2",
                },
            ),
            settings,
        )
        assert session.get(RunRecord, "run-tc-draft2").state == "CANCELLED"
        assert session.get(RunRecord, "run-tc-cancel-repeat").state == "CANCELLED"
    outbox_c2 = _drain_outbox(session_factory)
    assert [evt for topic, evt in outbox_c2 if topic == "bank.commands"] == []
    ui_c2 = [evt for topic, evt in outbox_c2 if topic == "ui.events"]
    assert ui_c2[-1]["payload"]["state"] == "CANCELLED"
    validate_kafka_topic("ui.events", ui_c2[-1])


def test_bank_error_surfaces_trace_id_and_next_step(session_factory, settings) -> None:
    with session_factory() as session, session.begin():
        process_incoming_event(
            session,
            "ui.commands",
            make_envelope(
                event_id="e-err-1",
                event_type="ChatSubmitted",
                run_id="run-err",
                trace_id="trace-err-503",
                payload={"command_id": "c-err-1", "owner_id": "u1", "message": "Баланс"},
            ),
            settings,
        )
        process_incoming_event(
            session,
            "agent.events",
            make_envelope(
                event_id="e-err-2",
                event_type="AgentDecision",
                run_id="run-err",
                trace_id="trace-err-503",
                payload={
                    "step_id": "run-err-s1",
                    "action": "bank_read",
                    "arguments": {"operation": "get_balance", "filters": {}},
                    "evidence": [],
                },
            ),
            settings,
        )
        process_incoming_event(
            session,
            "bank.events",
            make_envelope(
                event_id="e-err-3",
                event_type="BankResult",
                run_id="run-err",
                trace_id="trace-err-503",
                payload={
                    "command_id": "cmd-run-err-s1",
                    "operation": "Balance",
                    "status": "ERROR",
                    "error_code": "HTTP_503",
                    "reason": "Банк временно недоступен (503)",
                    "next_step": "Повторите запрос через минуту.",
                },
            ),
            settings,
        )
    outbox = _drain_outbox(session_factory)
    ui_err = [evt for topic, evt in outbox if topic == "ui.events"][-1]
    validate_kafka_topic("ui.events", ui_err)
    assert ui_err["payload"]["state"] == "FAILED"
    assert "trace-err-503" in ui_err["payload"]["rejection"]
    assert ui_err["payload"]["next_step"] == "Повторите запрос через минуту."
