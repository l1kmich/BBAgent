from __future__ import annotations

import json
import logging
import re
from datetime import timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import JSON, cast, func, select
from sqlalchemy.orm import Session

from mx_projection import RUN_STATE
from mx_projection import status_update as mx_status_update

from .audit import emit_audit_log, extract_rule_ids, mask_pii
from .config import Settings
from .models import (
    AuditEvent,
    OutboxEvent,
    PendingCommand,
    ProcessedEvent,
    RunRecord,
    StepRecord,
    utcnow,
)
from .observations import (
    bank_result_to_observation,
    draft_result_to_card,
    rules_found_to_observation,
)
from .scenario import (
    action_fingerprint,
    allowed_actions,
    continues_previous,
    current_scenario,
    permits,
    public_text,
)
from .scenario import (
    plan as scenario_plan,
)
from .schemas import (
    KafkaEnvelope,
    StepRequest,
    StepResponse,
    make_envelope,
    scrub_secrets,
)

logger = logging.getLogger(__name__)

_SAFE_STEP_CHARS = re.compile(r"[^A-Za-z0-9._:/-]+")

_BANK_READ_TO_COMMAND: dict[str, str] = {
    "list_accounts": "Balance",
    "get_balance": "Balance",
    "get_transactions": "Transactions",
    "find_counterparty": "FindCounterparty",
    "calculate_forecast": "Forecast",
    "get_payment_status": "PaymentStatus",
}


def _dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _loads_list(raw: str | None) -> list[dict[str, Any]]:
    if not raw:
        return []
    parsed = json.loads(raw)
    return parsed if isinstance(parsed, list) else []


def _make_step_id(run_id: str, step_number: int) -> str:
    safe = _SAFE_STEP_CHARS.sub("-", run_id).strip("-") or "run"
    suffix = f"-s{step_number}"
    max_prefix = 128 - len(suffix)
    return f"{safe[:max_prefix]}{suffix}"


def _make_obs_id(run: RunRecord, command_id: str, existing: list[dict[str, Any]]) -> str:
    used = {item.get("id") for item in existing if isinstance(item, dict)}
    safe_cmd = _SAFE_STEP_CHARS.sub("-", command_id).strip("-") or "cmd"
    idx = len(existing) + 1
    candidate = f"obs_{run.step_count}_{idx}_{safe_cmd}"[:64]
    while candidate in used:
        idx += 1
        candidate = f"obs_{run.step_count}_{idx}_{safe_cmd}"[:64]
    return candidate


def _enqueue_outbox(
    session: Session,
    *,
    topic: str,
    event_type: str,
    run_id: str,
    trace_id: str,
    payload: dict[str, Any],
    causation_id: str | None = None,
) -> dict[str, Any]:
    envelope = make_envelope(
        event_type=event_type,
        run_id=run_id,
        trace_id=trace_id,
        causation_id=causation_id,
        payload=payload,
    )
    session.add(
        OutboxEvent(
            event_id=envelope["event_id"],
            topic=topic,
            partition_key=run_id,
            payload_json=_dumps(envelope),
        )
    )
    return envelope


def _is_textual_cancel(message: str) -> bool:
    normalized = re.sub(r"[^\w\s-]+", "", message.lower()).strip()
    return normalized in {
        "нет",
        "нет спасибо",
        "не надо",
        "отмени",
        "отмена",
        "отменить",
        "отмени платёж",
        "отмени платеж",
        "отмени черновик",
        "отменить платёж",
        "отменить платеж",
        "отменить черновик",
        "cancel",
        "cancel draft",
        "cancel payment",
    }


_TRACE_PURPOSE = {
    "ChatSubmitted": "Запрос пользователя",
    "Assistant": "Ответ пользователя",
    "bank_read:list_accounts": "Получить счета клиента",
    "bank_read:get_balance": "Проверить остаток по счёту",
    "bank_read:find_counterparty": "Найти получателя в справочнике",
    "bank_read:get_transactions": "Найти операции или документ в выписке",
    "bank_read:get_payment_status": "Проверить статус платежа в банке",
    "bank_read:calculate_forecast": "Рассчитать прогноз остатка",
    "draft": "Подготовить черновик платежа",
    "search_rules": "Найти банковское правило",
    "answer": "Сформировать ответ с источниками",
    "clarify": "Запросить недостающие параметры",
    "cancel_draft": "Отменить черновик платежа",
}


def _bounded(value: Any, *, depth: int = 0) -> Any:
    if depth > 4:
        return "…"
    if isinstance(value, str):
        return value[:160] + ("…" if len(value) > 160 else "")
    if isinstance(value, list):
        return [_bounded(item, depth=depth + 1) for item in value[:5]]
    if isinstance(value, dict):
        return {str(key)[:64]: _bounded(item, depth=depth + 1) for key, item in list(value.items())[:20]}
    return value


def _build_trace(run: RunRecord) -> list[dict[str, Any]]:
    trace: list[dict[str, Any]] = []
    items = [item for item in _loads_list(run.history_json) if isinstance(item, dict)]
    for index, item in enumerate(items):
        role = item.get("role")
        content = str(item.get("content") or "")
        entry: dict[str, Any]
        if role == "user":
            entry = {
                "operation": "ChatSubmitted",
                "purpose": _TRACE_PURPOSE["ChatSubmitted"],
                "outcome": "Запрос получен",
                "status": "COMPLETED",
                "actor": "user",
            }
        elif role == "step":
            action = str(item.get("action") or "step")
            args = item.get("arguments")
            if action == "bank_read" and isinstance(args, dict) and args.get("operation"):
                op = f"bank_read:{args['operation']}"
            else:
                op = action
            entry = {
                "operation": op,
                "purpose": _TRACE_PURPOSE.get(op, "Выполнить шаг агента"),
                "outcome": content,
                "status": "COMPLETED",
                "actor": "agent",
            }
            if args is not None:
                entry["arguments"] = _bounded(mask_pii(args))
            rule_ids = extract_rule_ids(args)
            if rule_ids:
                entry["rule_ids"] = rule_ids
            evidence = item.get("evidence")
            if isinstance(evidence, list) and evidence:
                entry["evidence"] = [str(value) for value in evidence[:10]]
        elif role == "assistant":
            entry = {
                "operation": "Assistant",
                "purpose": _TRACE_PURPOSE["Assistant"],
                "outcome": content[:200],
                "status": "COMPLETED",
                "actor": "agent",
            }
        else:
            continue
        if item.get("step_id"):
            entry["step_id"] = str(item["step_id"])
        if item.get("recorded_at"):
            entry["at"] = item["recorded_at"]
        if index + 1 < len(items):
            try:
                from datetime import datetime

                started = datetime.fromisoformat(str(item["recorded_at"]))
                finished = datetime.fromisoformat(str(items[index + 1]["recorded_at"]))
                entry["duration_ms"] = max(0, round((finished - started).total_seconds() * 1000))
            except (KeyError, TypeError, ValueError):
                pass
        trace.append(entry)
    return trace


def _build_plan(run: RunRecord, session: Session) -> list[dict[str, Any]]:
    history = _loads_list(run.history_json)
    observations = _loads_list(run.observations_json)
    scenario = current_scenario(run.active_message, history, observations)
    actions: list[str] = []
    current_prefix = f"{run.run_id}-s"
    for item in history:
        if not isinstance(item, dict) or item.get("role") != "step":
            continue
        step_id = str(item.get("step_id") or "")
        if step_id and not step_id.startswith(current_prefix):
            continue
        action = str(item.get("action") or "")
        args = item.get("arguments")
        if action == "bank_read" and isinstance(args, dict) and args.get("operation"):
            actions.append(f"bank_read:{args['operation']}")
        elif action:
            actions.append(action)
    counts: dict[str, int] = {}
    for action in actions:
        counts[action] = counts.get(action, 0) + 1
    has_history = any(item.get("role") in {"assistant", "step"} for item in history)

    plan: list[dict[str, Any]] = []
    first_open = True
    for item_id, label, requirements in scenario_plan(scenario):
        completed = False
        if any(action == "__confirm__" for action, _ in requirements):
            completed = run.state == "COMPLETED"
            waiting = run.state == "WAITING_CONFIRMATION"
        elif any(action == "__history__" for action, _ in requirements):
            completed = has_history
            waiting = False
        else:
            completed = any(counts.get(action, 0) >= minimum for action, minimum in requirements)
            waiting = False
        if run.state in {"COMPLETED", "CANCELLED"}:
            completed = True
        if completed:
            status = "completed"
        elif waiting or first_open and run.state in {
            "RUNNING", "PROCESSING", "WAITING_DOCUMENTS", "WAITING_CLARIFICATION", "WAITING_CONFIRMATION",
        }:
            status = "in_progress"
        elif first_open and run.state == "FAILED":
            status = "failed"
        else:
            status = "pending"
        if status in {"in_progress", "failed"}:
            first_open = False
        elif status == "completed" and first_open is False:
            pass
        plan.append({"id": item_id, "label": label, "status": status})
    return plan


def _build_audit(session: Session, run: RunRecord) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    rows = session.execute(
        select(AuditEvent).where(AuditEvent.run_id == run.run_id).order_by(AuditEvent.id.asc()).limit(40)
    ).scalars().all()
    for row in rows:
        try:
            entry = json.loads(row.entry_json)
        except (TypeError, ValueError):
            continue
        if not isinstance(entry, dict):
            continue
        entries.append(
            {
                "at": entry.get("timestamp"),
                "actor": "user" if str(entry.get("actor") or "").startswith("subject:") else entry.get("actor"),
                "action": entry.get("action"),
                "rule_ids": entry.get("rule_ids") or [],
                **({"duration_ms": entry["duration_ms"]} if entry.get("duration_ms") is not None else {}),
                **({"details": entry["details"]} if entry.get("details") else {}),
            }
        )
    return entries


def _build_choices(run: RunRecord, arguments: dict[str, Any]) -> list[dict[str, Any]]:
    options = arguments.get("options") or []
    candidate_ids = arguments.get("candidate_ids") or []
    cand_map: dict[str, dict[str, Any]] = {}
    acc_map: dict[str, dict[str, Any]] = {}
    transaction_map: dict[str, dict[str, Any]] = {}
    for obs in _loads_list(run.observations_json):
        if not isinstance(obs, dict):
            continue
        if obs.get("kind") == "counterparty_candidates":
            for cand in obs.get("candidates") or []:
                if isinstance(cand, dict):
                    candidate_id = cand.get("id") or cand.get("counterparty_id")
                    if candidate_id:
                        cand_map[str(candidate_id)] = cand
        elif obs.get("kind") == "accounts":
            for acc in obs.get("accounts") or []:
                if isinstance(acc, dict) and acc.get("account_id"):
                    acc_map[str(acc["account_id"])] = acc
        elif obs.get("kind") == "transactions":
            for transaction in obs.get("transactions") or []:
                if isinstance(transaction, dict) and transaction.get("document_id"):
                    transaction_map[str(transaction["document_id"])] = transaction

    choices: list[dict[str, Any]] = []
    if candidate_ids and all(str(candidate_id) in transaction_map for candidate_id in candidate_ids):
        options = []
    if isinstance(options, list) and options:
        for idx, opt in enumerate(options):
            if isinstance(opt, dict):
                label = str(opt.get("label") or opt.get("name") or opt.get("id") or "").strip()
                msg = str(opt.get("message") or label).strip()
                opt_id = str(opt.get("id") or (candidate_ids[idx] if idx < len(candidate_ids) else label))
            else:
                label = str(opt).strip()
                msg = label
                opt_id = str(candidate_ids[idx]) if idx < len(candidate_ids) else label
            if label:
                choices.append({"id": opt_id, "label": label, "message": msg})
        return choices

    if isinstance(candidate_ids, list):
        for cid in candidate_ids:
            cid_str = str(cid).strip()
            if not cid_str:
                continue
            if cid_str in cand_map:
                name = str(cand_map[cid_str].get("name") or cid_str)
                choices.append({"id": cid_str, "label": name, "message": name})
            elif cid_str in transaction_map:
                tx = transaction_map[cid_str]
                label = " · ".join(str(value) for value in (
                    tx.get("counterparty_name"), tx.get("date"), tx.get("amount"), tx.get("currency")
                ) if value)
                choices.append({"id": cid_str, "label": label or cid_str, "message": f"Повтори документ {cid_str}"})
            elif cid_str in acc_map:
                acc = acc_map[cid_str]
                label = f"{cid_str} ({acc.get('currency', '')})".strip()
                choices.append({"id": cid_str, "label": label, "message": cid_str})
            else:
                choices.append({"id": cid_str, "label": cid_str, "message": cid_str})
    return choices


def _tx_to_source(tx: dict[str, Any], step_id: str) -> dict[str, Any] | None:
    tx_id = tx.get("document_id") or tx.get("transaction_id") or tx.get("id")
    if not tx_id:
        return None
    entry: dict[str, Any] = {
        "id": str(tx_id),
        "type": "transaction",
        "label": f"Документ №{tx_id}",
        "step_id": step_id,
        "operation": "Transactions",
    }
    for src_key, dst_key in (
        ("date", "date"),
        ("document_date", "date"),
        ("amount", "amount"),
        ("currency", "currency"),
        ("counterparty_name", "recipient"),
        ("recipient", "recipient"),
        ("purpose", "purpose"),
    ):
        if tx.get(src_key) is not None and dst_key not in entry:
            entry[dst_key] = str(tx[src_key])
    if "recipient" not in entry and tx.get("counterparty_id"):
        entry["recipient"] = str(tx["counterparty_id"])
    return entry


def _build_sources(
    run: RunRecord,
    source_ids: list[str],
    evidence_ids: list[str],
    step_id: str,
) -> list[dict[str, Any]]:
    observations = _loads_list(run.observations_json)
    obs_by_id = {
        str(obs["id"]): obs
        for obs in observations
        if isinstance(obs, dict) and obs.get("id")
    }
    ordered_refs = list(source_ids) + [eid for eid in evidence_ids if eid not in source_ids]
    sources: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    def _add(item: dict[str, Any] | None) -> None:
        if (len(sources) < 10 and item and item.get("id") and item["id"] not in seen_ids
                and all(public_text(value, scrub_secrets) is not None
                        for value in item.values() if isinstance(value, str))):
            seen_ids.add(item["id"])
            sources.append(item)

    for ref in ordered_refs:
        ref_str = str(ref).strip()
        if not ref_str:
            continue
        obs = obs_by_id.get(ref_str)
        if obs is not None:
            kind = obs.get("kind")
            if kind == "transactions":
                for tx in (obs.get("transactions") or [])[:5]:
                    if isinstance(tx, dict):
                        _add(_tx_to_source(tx, step_id))
            elif kind == "payment_document" and isinstance(obs.get("document"), dict):
                doc = obs["document"]
                item = _tx_to_source(doc, step_id)
                if item:
                    item["type"] = "document"
                    _add(item)
            elif kind == "balance" and isinstance(obs.get("balance"), dict):
                bal = obs["balance"]
                _add(
                    {
                        "id": str(bal.get("account_id") or ref_str),
                        "type": "balance",
                        "label": f"Баланс {bal.get('account_id', '')}".strip(),
                        "amount": str(bal.get("balance", "")),
                        "currency": str(bal.get("currency", "BYN")),
                        **({"date": str(bal["as_of"])} if bal.get("as_of") else {}),
                        "step_id": step_id,
                        "operation": "Balance",
                    }
                )
            elif kind == "accounts":
                for acc in (obs.get("accounts") or [])[:5]:
                    if isinstance(acc, dict) and acc.get("account_id"):
                        _add(
                            {
                                "id": str(acc["account_id"]),
                                "type": "account",
                                "label": f"Счёт {acc['account_id']}",
                                "amount": str(acc.get("available") or acc.get("balance", "")),
                                "currency": str(acc.get("currency", "BYN")),
                                "step_id": step_id,
                                "operation": "Balance",
                            }
                        )
            elif kind == "forecast" and isinstance(obs.get("forecast"), dict):
                fc = obs["forecast"]
                _add(
                    {
                        "id": ref_str,
                        "type": "forecast",
                        "label": "Прогноз остатка",
                        "amount": str(fc.get("projected_balance", "")),
                        "currency": str(fc.get("currency", "BYN")),
                        **({"date": str(fc.get("target_date") or fc.get("balance_as_of"))} if (fc.get("target_date") or fc.get("balance_as_of")) else {}),
                        "step_id": step_id,
                        "operation": "Forecast",
                    }
                )
            elif kind == "rules_found":
                for rule in obs.get("rules") or []:
                    if isinstance(rule, dict) and rule.get("rule_id"):
                        _add(
                            {
                                "id": str(rule["rule_id"]),
                                "type": "rule",
                                "label": str(rule.get("title") or rule["rule_id"]),
                                "version": str(rule.get("version") or ""),
                                "source_ref": str(rule.get("source") or ""),
                                "purpose": str(rule.get("excerpt") or ""),
                                "step_id": step_id,
                                "operation": "SearchRules",
                            }
                        )
            elif kind == "payment_status":
                _add(
                    {
                        "id": str(obs.get("document_id") or obs.get("payment_id") or ref_str),
                        "type": "payment_status",
                        "label": str(obs.get("display_status") or obs.get("status") or ""),
                        **({"amount": str(obs["amount"])} if obs.get("amount") is not None else {}),
                        **({"currency": str(obs["currency"])} if obs.get("currency") is not None else {}),
                        **({"date": str(obs["document_date"])} if obs.get("document_date") is not None else {}),
                        "step_id": step_id,
                        "operation": "PaymentStatus",
                    }
                )
            else:
                _add({"id": ref_str, "type": str(kind or "observation"), "step_id": step_id})
            continue

        matched = False
        for item_obs in observations:
            if not isinstance(item_obs, dict):
                continue
            for tx in item_obs.get("transactions") or []:
                if isinstance(tx, dict) and ref_str in (
                    str(tx.get("document_id") or ""),
                    str(tx.get("transaction_id") or ""),
                    str(tx.get("id") or ""),
                ):
                    _add(_tx_to_source(tx, step_id))
                    matched = True
            doc = item_obs.get("document")
            if isinstance(doc, dict) and ref_str in (str(doc.get("document_id") or ""), str(doc.get("id") or "")):
                doc_src = _tx_to_source(doc, step_id)
                if doc_src:
                    doc_src["type"] = "document"
                    _add(doc_src)
                    matched = True
            for rule in item_obs.get("rules") or []:
                if isinstance(rule, dict) and str(rule.get("rule_id") or "") == ref_str:
                    _add(
                        {
                            "id": ref_str,
                            "type": "rule",
                            "label": str(rule.get("title") or ref_str),
                            "version": str(rule.get("version") or ""),
                            "source_ref": str(rule.get("source") or ""),
                            "purpose": str(rule.get("excerpt") or ""),
                            "step_id": step_id,
                            "operation": "SearchRules",
                        }
                    )
                    matched = True
        if not matched:
            _add({"id": ref_str, "type": "reference", "label": ref_str, "step_id": step_id})
    return sources


def _build_forecast(
    run: RunRecord,
    arguments: dict[str, Any],
    sources: list[dict[str, Any]],
) -> dict[str, Any] | None:
    for obs in reversed(_loads_list(run.observations_json)):
        if not isinstance(obs, dict):
            continue
        if obs.get("kind") == "forecast" and isinstance(obs.get("forecast"), dict):
            fc = obs["forecast"]
            target_date = fc.get("target_date")
            horizon_days = fc.get("horizon_days")
            horizon = (
                f"До {target_date}"
                if target_date
                else (f"{horizon_days} дн." if horizon_days else "Прогноз")
            )
            result: dict[str, Any] = {
                "currency": str(fc.get("currency", "BYN")),
                "balance": str(fc.get("starting_balance", "0.00")),
                "incoming": str(fc.get("expected_inflows", "0.00")),
                "outgoing": str(fc.get("expected_outflows", "0.00")),
                "expected": str(fc.get("projected_balance", "0.00")),
                "horizon": horizon,
                "assumptions": list(fc.get("assumptions") or arguments.get("assumptions") or []),
                "gaps": list(fc.get("data_gaps") or []),
                "components": list(fc.get("components") or []),
            }
            if fc.get("balance_as_of"):
                result["balance_date"] = str(fc["balance_as_of"])
            if target_date:
                result["target_date"] = str(target_date)
            if fc.get("shortfall_amount") is not None:
                result["shortfall_amount"] = str(fc["shortfall_amount"])
            if fc.get("status"):
                result["status"] = str(fc["status"])
            if sources:
                result["sources"] = [s["id"] for s in sources if s.get("id")]
            return result
    return None


def _emit_run_updated(
    session: Session,
    run: RunRecord,
    *,
    settings: Settings,
    trace_id: str,
    causation_id: str | None,
    message: str | None = None,
    card: dict[str, Any] | None = None,
    rejection: str | None = None,
    bank_result: dict[str, Any] | None = None,
    payment_status: dict[str, Any] | None = None,
    choices: list[dict[str, Any]] | None = None,
    sources: list[dict[str, Any]] | None = None,
    forecast: dict[str, Any] | None = None,
    trace: list[dict[str, Any]] | None = None,
    next_step: str | None = None,
    activity: str | None = None,
) -> None:
    run.version += 1
    payload: dict[str, Any] = {
        "version": run.version,
        "state": run.state,
    }
    if message:
        payload["message"] = message
    if card is not None:
        payload["card"] = card
    if rejection:
        payload["rejection"] = rejection
    if bank_result is not None:
        payload["bank_result"] = bank_result
    if payment_status is not None:
        payload["payment_status"] = payment_status
    if choices:
        payload["choices"] = choices
    if sources:
        payload["sources"] = sources
    if forecast is not None:
        payload["forecast"] = forecast
    effective_trace = _build_trace(run) if trace is None else trace
    if effective_trace:
        payload["trace"] = effective_trace
    payload["plan"] = _build_plan(run, session)
    audit = _build_audit(session, run)
    if audit:
        payload["audit"] = audit
    if next_step:
        payload["next_step"] = next_step
    if activity:
        payload["activity"] = activity

    _enqueue_outbox(
        session,
        topic=settings.ui_events_topic,
        event_type="RunUpdated",
        run_id=run.run_id,
        trace_id=trace_id,
        causation_id=causation_id,
        payload=payload,
    )


def _trim_context_to_budget(
    message: str,
    history: list[dict[str, Any]],
    observations: list[dict[str, Any]],
    max_chars: int,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Deterministically trim/summarize oldest history and observations to fit max_chars."""
    hist = [dict(item) for item in history]
    obs = list(observations)

    def _size() -> int:
        return len(_dumps({"message": message, "history": hist, "observations": obs}))

    if _size() <= max_chars:
        return hist, obs

    dropped = 0
    while len(hist) > 1 and _size() > max_chars:
        hist.pop(0)
        dropped += 1
    if dropped > 0:
        summary = {
            "role": "step",
            "content": f"[Сводка: пропущено {dropped} ранних шагов из-за лимита контекста]",
        }
        candidate = [summary, *hist]
        if len(_dumps({"message": message, "history": candidate, "observations": obs})) <= max_chars:
            hist = candidate

    while len(obs) > 1 and _size() > max_chars:
        obs.pop(0)

    if _size() > max_chars:
        for item in hist:
            if isinstance(item, dict) and isinstance(item.get("content"), str) and len(item["content"]) > 200:
                item["content"] = item["content"][:200] + "…"
            if _size() <= max_chars:
                break
    while hist and _size() > max_chars:
        hist.pop(0)
    while obs and _size() > max_chars:
        obs.pop(0)

    return hist, obs


def _enqueue_next_step(
    session: Session,
    run: RunRecord,
    *,
    settings: Settings,
    trace_id: str,
    causation_id: str | None,
) -> str | None:
    if utcnow() >= run.created_at + timedelta(seconds=settings.run_deadline_seconds):
        run.state = "FAILED"
        run.current_step_id = None
        _emit_run_updated(
            session, run, settings=settings, trace_id=trace_id, causation_id=causation_id,
            rejection="Время запроса истекло. Начните новый запрос.",
        )
        return None

    raw_history = [
        {key: value for key, value in item.items() if key not in {"recorded_at", "fingerprint"}}
        for item in _loads_list(run.history_json)[-50:]
    ]
    raw_observations = _loads_list(run.observations_json)[-20:]
    scenario = current_scenario(run.active_message, raw_history, raw_observations)
    if scenario == "blocked":
        run.state = "WAITING_CLARIFICATION"
        run.current_step_id = None
        _emit_run_updated(
            session, run, settings=settings, trace_id=trace_id, causation_id=causation_id,
            message="Что нужно сделать: проверить остаток, найти операцию, подготовить платёж или объяснить правило?",
        )
        return None

    if run.step_count >= settings.max_steps_per_run:
        run.state = "FAILED"
        run.current_step_id = None
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=trace_id,
            causation_id=causation_id,
            rejection=f"Достигнут лимит шагов ({settings.max_steps_per_run}) для одного запуска.",
        )
        return None

    step_number = run.step_count + 1
    step_id = _make_step_id(run.run_id, step_number)
    used = session.scalar(select(func.coalesce(func.sum(func.length(StepRecord.request_json)), 0))
                          .where(StepRecord.run_id == run.run_id))
    remaining = settings.max_run_prompt_chars - used
    action_names = allowed_actions(scenario, raw_observations)
    request_metadata = {
        "schema_version": 1, "run_id": run.run_id, "step_id": step_id, "trace_id": trace_id,
        "allowed_actions": action_names,
    }
    history, observations = _trim_context_to_budget(
        run.active_message,
        raw_history,
        raw_observations,
        remaining - len(_dumps(request_metadata)),
    )

    request_obj = StepRequest.model_validate(
        scrub_secrets(
            {
                **request_metadata,
                "message": run.active_message,
                "history": history,
                "observations": observations,
            }
        )
    )

    request_json = _dumps(request_obj.model_dump(exclude_none=True))
    if len(request_json) > remaining:
        run.state = "FAILED"
        run.current_step_id = None
        _emit_run_updated(
            session, run, settings=settings, trace_id=trace_id, causation_id=causation_id,
            rejection="Достигнут лимит контекста. Начните новый запрос.",
        )
        return None

    run.step_count = step_number
    session.add(
        StepRecord(
            step_id=step_id,
            run_id=run.run_id,
            step_number=run.step_count,
            trace_id=trace_id,
            status="PENDING",
            request_json=request_json,
            celery_dispatched=False,
        )
    )
    run.current_step_id = step_id
    _emit_run_updated(
        session, run, settings=settings, trace_id=trace_id, causation_id=causation_id,
        activity="assistant",
    )
    return step_id


def _append_history(run: RunRecord, item: dict[str, Any]) -> None:
    history = _loads_list(run.history_json)
    history.append(scrub_secrets(item | {"recorded_at": utcnow().isoformat()}))
    run.history_json = _dumps(history[-50:])


def _append_observation(run: RunRecord, observation: dict[str, Any]) -> None:
    observations = _loads_list(run.observations_json)
    observations.append(scrub_secrets(observation))
    run.observations_json = _dumps(observations[-20:])


def _normalize_inbound_event(topic: str, raw_event: dict[str, Any], settings: Settings) -> dict[str, Any]:
    if (
        topic == settings.knowledge_events_topic
        and "payload" not in raw_event
        and raw_event.get("event_type") == "RulesFound"
    ):
        rules = raw_event.get("rules") or []
        return {
            "event_id": raw_event.get("event_id") or raw_event.get("command_id") or "kn-evt",
            "type": "RulesFound",
            "schema_version": 1,
            "run_id": raw_event.get("run_id") or "unknown",
            "trace_id": raw_event.get("trace_id") or "unknown",
            "causation_id": raw_event.get("command_id") or raw_event.get("correlation_id"),
            "timestamp": raw_event.get("occurred_at") or utcnow().isoformat(),
            "payload": {
                "command_id": raw_event.get("command_id"),
                "status": "FOUND" if rules else "EMPTY",
                "rules": rules,
                "empty_reason": None if rules else (raw_event.get("reason") or "Правила не найдены"),
            },
        }
    return raw_event


def _issue_cancel_draft(
    session: Session,
    run: RunRecord,
    *,
    settings: Settings,
    trace_id: str,
    causation_id: str,
    command_id: str,
    payment_id: str,
    draft_version: int,
    step_id: str | None = None,
) -> None:
    """Revoke any pending OTP/approval and dispatch CancelDraft to Bank once."""
    run.payment_approved_json = None
    if session.get(PendingCommand, command_id) is not None:
        return
    session.add(
        PendingCommand(
            command_id=command_id,
            run_id=run.run_id,
            step_id=step_id,
            target_topic=settings.bank_commands_topic,
            command_type="CancelDraft",
            status="PENDING",
        )
    )
    _enqueue_outbox(
        session,
        topic=settings.bank_commands_topic,
        event_type="CancelDraft",
        run_id=run.run_id,
        trace_id=trace_id,
        causation_id=causation_id,
        payload={
            "command_id": command_id,
            "owner_id": run.owner_id,
            "payment_id": payment_id,
            "draft_version": draft_version,
        },
    )


def _handle_chat_submitted(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    message = str(payload.get("message", "")).strip()
    owner_id = str(
        payload.get("owner_id")
        or payload.get("client_id")
        or payload.get("actor_id")
        or ""
    ).strip()
    if not message or not owner_id:
        raise ValueError("ChatSubmitted missing message or owner_id")

    is_cancel = _is_textual_cancel(message)
    choice_id = str(payload.get("choice_id") or "").strip()
    continuation_id = payload.get("continuation_id")
    prev_run: RunRecord | None = None
    if isinstance(continuation_id, str) and continuation_id.strip():
        candidate_prev = session.get(RunRecord, continuation_id.strip())
        if candidate_prev is not None and candidate_prev.owner_id == owner_id:
            prev_run = candidate_prev

    run = session.get(RunRecord, envelope.run_id)
    if run is None:
        initial_history: list[dict[str, Any]] = []
        initial_observations: list[dict[str, Any]] = []
        if prev_run is not None and (continues_previous(message) or prev_run.state == "WAITING_CLARIFICATION"):
            initial_history = _loads_list(prev_run.history_json)[-49:]
            initial_observations = _loads_list(prev_run.observations_json)[-20:]
        if prev_run is not None and choice_id:
            selected_label = None
            filtered_observations: list[dict[str, Any]] = []
            for observation in initial_observations:
                if not isinstance(observation, dict):
                    continue
                candidates = observation.get("candidates")
                if not isinstance(candidates, list):
                    filtered_observations.append(observation)
                    continue
                selected = [
                    candidate for candidate in candidates
                    if isinstance(candidate, dict) and str(candidate.get("id") or "") == choice_id
                ]
                if selected:
                    selected_label = str(selected[0].get("name") or selected[0].get("label") or choice_id)
                    filtered_observations.append({**observation, "candidates": selected})
            if selected_label is not None:
                initial_observations = filtered_observations
                message = f"{prev_run.active_message} {selected_label}".strip()

        run = RunRecord(
            run_id=envelope.run_id,
            trace_id=envelope.trace_id,
            owner_id=owner_id,
            state="RUNNING",
            version=0,
            step_count=0,
            active_message=message,
            payment_id=prev_run.payment_id if (is_cancel and prev_run is not None) else None,
            draft_version=prev_run.draft_version if (is_cancel and prev_run is not None) else 0,
            history_json=_dumps(initial_history),
            observations_json=_dumps(initial_observations),
        )
        session.add(run)
        session.flush()

        if prev_run is not None and prev_run.state == "WAITING_CONFIRMATION" and re.match(r"^да(?:\b|$)", message, re.I):
            run.state = "COMPLETED"
            answer = "Для подтверждения откройте карточку платежа и нажмите «Подписать и отправить» после ввода кода."
            _append_history(run, {"role": "user", "content": message})
            _append_history(run, {"role": "assistant", "content": answer})
            _emit_run_updated(session, run, settings=settings, trace_id=envelope.trace_id,
                              causation_id=envelope.event_id, message=answer)
            return

        if is_cancel and prev_run is not None:
            _append_history(run, {"role": "user", "content": message})
            already_cancelled = prev_run.state == "CANCELLED"
            if not already_cancelled and prev_run.payment_id:
                cancelled_peer = session.execute(
                    select(RunRecord).where(
                        RunRecord.owner_id == owner_id,
                        RunRecord.payment_id == prev_run.payment_id,
                        RunRecord.state == "CANCELLED",
                    )
                ).scalars().first()
                already_cancelled = cancelled_peer is not None
            if already_cancelled or prev_run.state in ("COMPLETED", "FAILED"):
                target_state = "CANCELLED" if already_cancelled else prev_run.state
                run.state = target_state
                msg = (
                    "Черновик уже отменён"
                    if target_state == "CANCELLED"
                    else "Платёж уже в финальном статусе, отмена не требуется"
                )
                _emit_run_updated(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    message=msg,
                )
                return
            if prev_run.payment_id:
                prev_run.payment_approved_json = None
                cmd_id = f"cmd-cancel-{envelope.event_id}"
                _issue_cancel_draft(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    command_id=cmd_id,
                    payment_id=prev_run.payment_id,
                    draft_version=prev_run.draft_version or 1,
                )
                _emit_run_updated(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    message="Отменяем черновик платежа",
                )
                return
    else:
        if run.owner_id != owner_id:
            raise ValueError("Run owner mismatch")
        if is_cancel:
            _append_history(run, {"role": "user", "content": message})
            if run.state in ("CANCELLED", "COMPLETED", "FAILED"):
                msg = (
                    "Черновик уже отменён"
                    if run.state == "CANCELLED"
                    else "Платёж уже в финальном статусе, отмена не требуется"
                )
                _emit_run_updated(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    message=msg,
                )
                return
            if run.payment_id and run.state in ("WAITING_CONFIRMATION", "RUNNING"):
                run.state = "RUNNING"
                run.trace_id = envelope.trace_id
                run.active_message = message
                cmd_id = f"cmd-cancel-{envelope.event_id}"
                _issue_cancel_draft(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    command_id=cmd_id,
                    payment_id=run.payment_id,
                    draft_version=run.draft_version or 1,
                )
                _emit_run_updated(
                    session,
                    run,
                    settings=settings,
                    trace_id=envelope.trace_id,
                    causation_id=envelope.event_id,
                    message="Отменяем черновик платежа",
                )
                return
        if run.state != "WAITING_CLARIFICATION":
            logger.info("Ignoring duplicate ChatSubmitted for run_id=%s state=%s", run.run_id, run.state)
            return
        run.state = "RUNNING"
        run.trace_id = envelope.trace_id
        run.active_message = message

    _append_history(
        run,
        {
            "role": "user",
            "content": message,
        },
    )
    _enqueue_next_step(
        session,
        run,
        settings=settings,
        trace_id=envelope.trace_id,
        causation_id=envelope.event_id,
    )


def _handle_payment_approved(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    run = session.get(RunRecord, envelope.run_id)
    if run is None:
        return
    payment_id = payload.get("payment_id")
    draft_version = payload.get("draft_version")
    if run.payment_id != payment_id or run.draft_version != draft_version:
        logger.info(
            "Ignoring stale PaymentApproved run_id=%s payment_id=%s draft_version=%s",
            run.run_id,
            payment_id,
            draft_version,
        )
        return
    if run.payment_approved_json is not None:
        existing = json.loads(run.payment_approved_json)
        if existing.get("payment_id") == payment_id and existing.get("draft_version") == draft_version:
            return

    run.payment_approved_json = _dumps(scrub_secrets(payload))
    _append_history(
        run,
        {
            "role": "step",
            "content": f"Подтверждение пользователя зафиксировано (decision_id={payload.get('decision_id')})",
        },
    )
    if run.state == "WAITING_CONFIRMATION" and run.payment_state_version == 0:
        run.state = "RUNNING"
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message="Подтверждение получено, ожидаем статус банка",
        )


def _handle_edit_draft(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    run = session.get(RunRecord, envelope.run_id)
    if run is None or run.state != "WAITING_CONFIRMATION":
        return
    payment_id = payload.get("payment_id")
    draft_version = payload.get("draft_version")
    if run.payment_id != payment_id or run.draft_version != draft_version:
        return

    changes = payload.get("changes")
    if not isinstance(changes, dict):
        purpose = payload.get("purpose")
        if not isinstance(purpose, str) or not purpose.strip():
            raise ValueError("EditDraft missing changes")
        changes = {"purpose": purpose.strip()}

    command_id = str(payload["command_id"])
    if session.get(PendingCommand, command_id) is not None:
        return

    edit_payload = {
        "command_id": command_id,
        "owner_id": run.owner_id,
        "payment_id": payment_id,
        "draft_version": draft_version,
        "changes": changes,
    }
    session.add(
        PendingCommand(
            command_id=command_id,
            run_id=run.run_id,
            step_id=None,
            target_topic=settings.bank_commands_topic,
            command_type="EditDraft",
            status="PENDING",
            payload_json=_dumps(edit_payload),
        )
    )
    _enqueue_outbox(
        session,
        topic=settings.bank_commands_topic,
        event_type="EditDraft",
        run_id=run.run_id,
        trace_id=envelope.trace_id,
        causation_id=envelope.event_id,
        payload=edit_payload,
    )


def _handle_cancel_draft(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    run = session.get(RunRecord, envelope.run_id)
    if run is None:
        return
    if run.state in ("CANCELLED", "COMPLETED", "FAILED"):
        msg = "Черновик уже отменён" if run.state == "CANCELLED" else "Платёж уже в финальном статусе"
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message=msg,
        )
        return
    if run.state not in ("WAITING_CONFIRMATION", "RUNNING"):
        return
    payment_id = payload.get("payment_id")
    draft_version = payload.get("draft_version")
    if run.payment_id != payment_id or run.draft_version != draft_version:
        return

    command_id = str(payload["command_id"])
    _issue_cancel_draft(
        session,
        run,
        settings=settings,
        trace_id=envelope.trace_id,
        causation_id=envelope.event_id,
        command_id=command_id,
        payment_id=str(payment_id),
        draft_version=int(draft_version),
    )


def _handle_payment_status_requested(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    run = session.get(RunRecord, envelope.run_id)
    if run is None:
        return
    payment_id = payload.get("payment_id") or run.payment_id
    if not payment_id:
        return

    command_id = str(payload["command_id"])
    if session.get(PendingCommand, command_id) is not None:
        return

    session.add(
        PendingCommand(
            command_id=command_id,
            run_id=run.run_id,
            step_id=None,
            target_topic=settings.bank_commands_topic,
            command_type="PaymentStatus",
            status="PENDING",
        )
    )
    _enqueue_outbox(
        session,
        topic=settings.bank_commands_topic,
        event_type="PaymentStatus",
        run_id=run.run_id,
        trace_id=envelope.trace_id,
        causation_id=envelope.event_id,
        payload={
            "command_id": command_id,
            "owner_id": run.owner_id,
            "payment_id": payment_id,
        },
    )


def _handle_agent_decision(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    step_id = str(payload.get("step_id", ""))
    run = session.get(RunRecord, envelope.run_id)
    if run is None or run.state != "RUNNING" or run.current_step_id != step_id:
        logger.info("Ignoring stale AgentDecision run_id=%s step_id=%s", envelope.run_id, step_id)
        return

    step = session.get(StepRecord, step_id)
    history = _loads_list(run.history_json)
    observations = _loads_list(run.observations_json)
    scenario = current_scenario(run.active_message, history, observations)
    try:
        if step is None:
            raise ValueError("missing step")
        request = StepRequest.model_validate_json(step.request_json)
        decision = StepResponse.model_validate(payload).validate_for_request(request)
        action, arguments, evidence = decision.action, decision.arguments, decision.evidence
        if not permits(scenario, action, arguments, observations):
            raise ValueError("operation outside scenario")
    except ValueError:
        logger.warning("Rejected out-of-scope or invalid decision step_id=%s", step_id)
        run.state = "FAILED"
        run.current_step_id = None
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            rejection="Действие недоступно для этого запроса. Уточните банковскую задачу.",
        )
        return

    fingerprint = None
    if action in {"bank_read", "search_rules", "draft"}:
        fingerprint = action_fingerprint(action, arguments, observations)
        if any(item.get("fingerprint") == fingerprint for item in history):
            run.state = "FAILED"
            run.current_step_id = None
            _emit_run_updated(
                session, run, settings=settings, trace_id=envelope.trace_id, causation_id=envelope.event_id,
                rejection="Повтор действия не дал новых данных. Уточните запрос или проверьте состояние платежа.",
            )
            return

    step.status = "DECIDED"
    if step.decision_json is None:
        step.decision_json = _dumps(decision.model_dump())

    run.current_step_id = None
    _append_history(
        run,
        {
            "role": "step",
            "content": f"Шаг {run.step_count}: {action}",
            "step_id": step_id,
            "action": action,
            "arguments": arguments if action in {"bank_read", "draft", "search_rules"} else None,
            "evidence": evidence,
        },
    )
    if fingerprint:
        recorded = _loads_list(run.history_json)
        recorded[-1]["fingerprint"] = fingerprint
        run.history_json = _dumps(recorded)

    if action == "bank_read":
        operation = arguments["operation"]
        command_type = _BANK_READ_TO_COMMAND[operation]
        command_id = f"cmd-{step_id}"
        filters = {k: v for k, v in (arguments.get("filters") or {}).items() if v is not None}
        if operation in {"find_counterparty", "get_transactions"}:
            filters["limit"] = min(filters.get("limit", 10), 10)
        if command_type == "PaymentStatus":
            cmd_payload: dict[str, Any] = {
                "command_id": command_id,
                "owner_id": run.owner_id,
                "payment_id": filters["payment_id"],
            }
        else:
            cmd_payload = {
                "command_id": command_id,
                "owner_id": run.owner_id,
                "filters": filters,
            }
        session.add(
            PendingCommand(
                command_id=command_id,
                run_id=run.run_id,
                step_id=step_id,
                target_topic=settings.bank_commands_topic,
                command_type=command_type,
                status="PENDING",
            )
        )
        _enqueue_outbox(
            session,
            topic=settings.bank_commands_topic,
            event_type=command_type,
            run_id=run.run_id,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            payload=cmd_payload,
        )
        _emit_run_updated(
            session, run, settings=settings, trace_id=envelope.trace_id, causation_id=envelope.event_id,
            activity="bank",
        )
        return

    if action == "search_rules":
        command_id = f"cmd-{step_id}"
        cmd_payload = {"command_id": command_id, "query": arguments.get("rule_id") or arguments["query"]}
        if arguments.get("rule_id"):
            cmd_payload["rule_id"] = arguments["rule_id"]
        if arguments.get("rule_version"):
            cmd_payload["rule_version"] = arguments["rule_version"]
        session.add(
            PendingCommand(
                command_id=command_id,
                run_id=run.run_id,
                step_id=step_id,
                target_topic=settings.knowledge_commands_topic,
                command_type="SearchRules",
                status="PENDING",
            )
        )
        _enqueue_outbox(
            session,
            topic=settings.knowledge_commands_topic,
            event_type="SearchRules",
            run_id=run.run_id,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            payload=cmd_payload,
        )
        _emit_run_updated(
            session, run, settings=settings, trace_id=envelope.trace_id, causation_id=envelope.event_id,
            activity="rules",
        )
        return

    if action == "draft":
        command_id = f"cmd-{step_id}"
        draft_args = {k: v for k, v in arguments.items() if v is not None}
        if "reserve_amount" in draft_args:
            draft_args.setdefault("min_balance", draft_args.pop("reserve_amount"))
        session.add(
            PendingCommand(
                command_id=command_id,
                run_id=run.run_id,
                step_id=step_id,
                target_topic=settings.bank_commands_topic,
                command_type="CreateDraft",
                status="PENDING",
            )
        )
        _enqueue_outbox(
            session,
            topic=settings.bank_commands_topic,
            event_type="CreateDraft",
            run_id=run.run_id,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            payload={
                "command_id": command_id,
                "owner_id": run.owner_id,
                "arguments": draft_args,
            },
        )
        _emit_run_updated(
            session, run, settings=settings, trace_id=envelope.trace_id, causation_id=envelope.event_id,
            activity="draft",
        )
        return

    if action == "clarify":
        question = public_text(arguments["question"], scrub_secrets) or "Уточните параметры банковской операции."
        choices = _build_choices(run, arguments)
        run.state = "WAITING_CLARIFICATION"
        _append_history(
            run,
            {
                "role": "assistant",
                "content": question,
                "step_id": step_id,
            },
        )
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message=question,
            choices=choices[:5] or None,
        )
        return

    if action == "answer":
        text = public_text(arguments["text"], scrub_secrets)
        if text is None:
            arguments = {"text": "Не удалось подтвердить ответ. Уточните запрос."}
            text = arguments["text"]
            evidence = []
        run.state = "COMPLETED"
        _append_history(
            run,
            {
                "role": "assistant",
                "content": text,
                "step_id": step_id,
            },
        )
        sources = _build_sources(
            run,
            [str(s) for s in (arguments.get("sources") or [])],
            [str(e) for e in evidence],
            step_id,
        )
        forecast = _build_forecast(run, arguments, sources)
        next_step = public_text(arguments["next_step"].strip(), scrub_secrets) if arguments.get("next_step") else None
        balance_result: dict[str, Any] | None = None
        for obs in reversed(_loads_list(run.observations_json)):
            if not isinstance(obs, dict):
                continue
            if obs.get("kind") == "balance" and isinstance(obs.get("balance"), dict):
                bal = obs["balance"]
                balance_result = {
                    "command_id": obs.get("command_id", step_id),
                    "operation": "Balance",
                    "status": "OK",
                    "currency": bal.get("currency", "BYN"),
                    "balance": str(bal.get("balance", "0.00")),
                    "available": str(bal.get("available", bal.get("balance", "0.00"))),
                }
                if bal.get("account_id"):
                    balance_result["account_id"] = str(bal["account_id"])
                break
            if obs.get("kind") == "accounts" and isinstance(obs.get("accounts"), list) and obs["accounts"]:
                balance_result = {
                    "command_id": obs.get("command_id", step_id),
                    "operation": "Balance",
                    "status": "OK",
                    "accounts": obs["accounts"],
                }
                break
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message=text,
            bank_result=balance_result,
            sources=sources or None,
            forecast=forecast,
            next_step=next_step,
        )


def _handle_agent_failed(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    step_id = str(payload.get("step_id", ""))
    code = str(payload.get("code", "agent_failed"))
    run = session.get(RunRecord, envelope.run_id)
    if run is None or run.state != "RUNNING" or run.current_step_id != step_id:
        return

    step = session.get(StepRecord, step_id)
    if step is not None:
        step.status = "FAILED"
        step.error_code = code

    run.state = "FAILED"
    run.current_step_id = None
    next_step = str(payload.get("next_step") or "").strip() or (
        "Повторите запрос через несколько секунд или проверьте статус сервиса."
        if payload.get("retryable")
        else "Уточните параметры запроса и попробуйте снова."
    )
    _emit_run_updated(
        session,
        run,
        settings=settings,
        trace_id=envelope.trace_id,
        causation_id=envelope.event_id,
        rejection=f"Не удалось выполнить шаг агента ({code}, trace_id={envelope.trace_id}). {next_step}",
        next_step=next_step,
    )


def _fallback_draft_arguments(
    session: Session,
    run: RunRecord,
    pending_cmd: PendingCommand,
) -> dict[str, Any] | None:
    base: dict[str, Any] = {}
    if pending_cmd.step_id:
        step = session.get(StepRecord, pending_cmd.step_id)
        if step and step.decision_json:
            decision = json.loads(step.decision_json)
            if isinstance(decision.get("arguments"), dict):
                base.update(decision["arguments"])
    if not base and run.payment_card_json:
        card = json.loads(run.payment_card_json)
        base.update(
            {
                "account_id": card.get("account_id"),
                "counterparty_id": card.get("recipient"),
                "amount": card.get("amount"),
                "currency": card.get("currency"),
                "purpose": card.get("purpose"),
            }
        )
    if pending_cmd.payload_json:
        cmd_payload = json.loads(pending_cmd.payload_json)
        changes = cmd_payload.get("changes")
        if isinstance(changes, dict):
            base.update({k: v for k, v in changes.items() if v is not None})
    return base or None


def _handle_bank_result(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    operation = payload.get("operation")

    if operation == "PaymentStatus" and "state_version" in payload:
        mx_update = mx_status_update(envelope.model_dump())
        if mx_update is None:
            return
        payment_id = payload.get("payment_id")
        run = session.get(RunRecord, envelope.run_id)
        if run is None and isinstance(payment_id, str):
            matches = session.execute(
                select(RunRecord).where(RunRecord.payment_id == payment_id)
            ).scalars().all()
            if len(matches) == 1:
                run = matches[0]
            elif len(matches) > 1:
                logger.warning("Ambiguous MX BankResult payment_id=%s", payment_id)
                return
        if run is None:
            logger.info("No matching run for MX BankResult payment_id=%s", payment_id)
            return

        state_version = int(payload["state_version"])
        if state_version <= run.payment_state_version:
            return
        run.payment_state_version = state_version

        command_id = payload.get("command_id")
        pending_cmd = session.get(PendingCommand, command_id) if isinstance(command_id, str) else None
        if pending_cmd is not None and (pending_cmd.run_id != run.run_id
                                       or pending_cmd.command_type != "PaymentStatus"):
            return
        is_agent_step_query = (
            pending_cmd is not None
            and pending_cmd.status == "PENDING"
            and pending_cmd.step_id is not None
            and run.state == "RUNNING"
        )
        if pending_cmd is not None and pending_cmd.status == "PENDING":
            pending_cmd.status = "COMPLETED"
            pending_cmd.completed_at = utcnow()

        _append_observation(run, mx_update["payload"]["payment_status"])
        existing_card = json.loads(run.payment_card_json) if run.payment_card_json else None

        if is_agent_step_query:
            _emit_run_updated(
                session,
                run,
                settings=settings,
                trace_id=envelope.trace_id,
                causation_id=envelope.event_id,
                card=existing_card,
                bank_result=mx_update["payload"]["bank_result"],
                payment_status=mx_update["payload"]["payment_status"],
            )
            _enqueue_next_step(
                session,
                run,
                settings=settings,
                trace_id=envelope.trace_id,
                causation_id=envelope.event_id,
            )
            return

        run.state = mx_update["payload"]["state"]
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message=mx_update["payload"]["bank_result"].get("display_status"),
            card=existing_card,
            bank_result=mx_update["payload"]["bank_result"],
            payment_status=mx_update["payload"]["payment_status"],
        )
        return

    command_id = payload.get("command_id")
    if not isinstance(command_id, str) or not command_id.strip():
        return
    pending_cmd = session.get(PendingCommand, command_id)
    if pending_cmd is None or pending_cmd.status != "PENDING":
        logger.info("Ignoring unexpected/duplicate BankResult command_id=%s", command_id)
        return

    if (pending_cmd.run_id != envelope.run_id or pending_cmd.command_type != operation
            or pending_cmd.target_topic != settings.bank_commands_topic):
        return
    run = session.get(RunRecord, pending_cmd.run_id)
    if run is None:
        return

    pending_cmd.status = "COMPLETED"
    pending_cmd.completed_at = utcnow()
    status_str = str(payload.get("status", "OK")).upper()

    if operation in ("CreateDraft", "EditDraft") and status_str not in ("REJECTED", "ERROR", "FAILED"):
        fallback_args = _fallback_draft_arguments(session, run, pending_cmd)
        card = draft_result_to_card(payload, fallback_args)
        run.payment_id = card["payment_id"]
        run.draft_version = card["draft_version"]
        run.payment_card_json = _dumps(card)
        run.state = "WAITING_CONFIRMATION"
        run.current_step_id = None

        obs_id = _make_obs_id(run, command_id, _loads_list(run.observations_json))
        _append_observation(run, bank_result_to_observation(payload, obs_id))
        source_id = (fallback_args or {}).get("source_document_id")
        document_refs = [
            str(observation["id"])
            for observation in _loads_list(run.observations_json)
            if isinstance(observation.get("document"), dict)
            and observation["document"].get("document_id") == source_id
        ] if source_id else []
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message="Черновик платежа подготовлен",
            card=card,
            sources=_build_sources(run, [], document_refs, pending_cmd.step_id or "") or None,
            bank_result=scrub_secrets(payload),
        )
        return

    if operation == "CancelDraft" and status_str not in ("REJECTED", "ERROR", "FAILED", "UNAVAILABLE"):
        obs_id = _make_obs_id(run, command_id, _loads_list(run.observations_json))
        _append_observation(run, bank_result_to_observation(payload, obs_id))
        run.payment_approved_json = None
        run.state = "CANCELLED"
        run.current_step_id = None
        cancelled_payment_id = payload.get("payment_id") or run.payment_id
        if cancelled_payment_id:
            peer_runs = session.execute(
                select(RunRecord).where(
                    RunRecord.owner_id == run.owner_id,
                    RunRecord.payment_id == str(cancelled_payment_id),
                    RunRecord.run_id != run.run_id,
                )
            ).scalars().all()
            for peer in peer_runs:
                if peer.state in ("WAITING_CONFIRMATION", "RUNNING"):
                    peer.state = "CANCELLED"
                    peer.payment_approved_json = None
                    peer.current_step_id = None
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            message="Черновик отменён",
        )
        return

    obs_id = _make_obs_id(run, command_id, _loads_list(run.observations_json))
    observation = bank_result_to_observation(payload, obs_id)

    if status_str in ("ERROR", "FAILED", "UNAVAILABLE") and not payload.get("missing_fields"):
        reason = str(payload.get("reason") or "Банк временно недоступен").strip()
        next_step = str(payload.get("next_step") or "").strip() or (
            "Повторите запрос позже или проверьте операцию по выписке."
        )
        _append_observation(run, {
            **observation, "bank_operation": operation, "status": status_str,
            "reason": reason, "next_step": next_step,
        })
        run.state = "FAILED"
        run.current_step_id = None
        existing_card = json.loads(run.payment_card_json) if run.payment_card_json else None
        _emit_run_updated(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            card=existing_card,
            rejection=f"{reason} (trace_id={envelope.trace_id}). {next_step}",
            next_step=next_step,
            bank_result=scrub_secrets(payload),
        )
        return

    _append_observation(run, observation)

    if pending_cmd.step_id is None:
        if operation in ("EditDraft", "CancelDraft"):
            reasons = payload.get("rejection_reasons") or []
            reason = (
                reasons[0].get("reason")
                if reasons and isinstance(reasons[0], dict)
                else payload.get("reason") or "Операция отклонена банком"
            )
            existing_card = json.loads(run.payment_card_json) if run.payment_card_json else None
            _emit_run_updated(
                session,
                run,
                settings=settings,
                trace_id=envelope.trace_id,
                causation_id=envelope.event_id,
                card=existing_card,
                rejection=reason,
            )
            return
        if operation == "PaymentStatus":
            if status_str in RUN_STATE:
                run.state = RUN_STATE[status_str]
            existing_card = json.loads(run.payment_card_json) if run.payment_card_json else None
            _emit_run_updated(
                session,
                run,
                settings=settings,
                trace_id=envelope.trace_id,
                causation_id=envelope.event_id,
                message=payload.get("display_status"),
                card=existing_card,
                bank_result=scrub_secrets(payload),
                payment_status=observation,
            )
            return

    if run.state == "RUNNING":
        _enqueue_next_step(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
        )


def _handle_rules_found(
    session: Session, envelope: KafkaEnvelope, settings: Settings
) -> None:
    payload = envelope.payload
    command_id = payload.get("command_id")
    if not isinstance(command_id, str) or not command_id.strip():
        return
    pending_cmd = session.get(PendingCommand, command_id)
    if pending_cmd is None or pending_cmd.status != "PENDING":
        logger.info("Ignoring unexpected/duplicate RulesFound command_id=%s", command_id)
        return

    if (pending_cmd.run_id != envelope.run_id or pending_cmd.command_type != "SearchRules"
            or pending_cmd.target_topic != settings.knowledge_commands_topic):
        return
    run = session.get(RunRecord, pending_cmd.run_id)
    if run is None:
        return

    pending_cmd.status = "COMPLETED"
    pending_cmd.completed_at = utcnow()

    obs_id = _make_obs_id(run, command_id, _loads_list(run.observations_json))
    _append_observation(run, rules_found_to_observation(payload, obs_id))
    if run.state == "RUNNING":
        _enqueue_next_step(
            session,
            run,
            settings=settings,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
        )


def recover_expired_runs(session: Session, settings: Settings) -> None:
    now = utcnow()
    deadline = timedelta(seconds=settings.run_deadline_seconds)
    command_timeout = timedelta(seconds=settings.command_timeout_seconds)
    deadline_runs = session.scalars(
        select(RunRecord).where(RunRecord.state == "RUNNING", RunRecord.created_at <= now - deadline)
        .order_by(RunRecord.created_at).with_for_update(skip_locked=True).limit(settings.outbox_batch_size)
    ).all()
    for run in deadline_runs:
        pending_write = session.scalar(select(PendingCommand.command_id).where(
            PendingCommand.run_id == run.run_id, PendingCommand.status == "PENDING",
            PendingCommand.command_type.in_(("CreateDraft", "EditDraft", "CancelDraft")),
        ).limit(1))
        run.state = "FAILED"
        run.current_step_id = None
        message = ("Банк ещё не подтвердил состояние черновика. Проверьте этот запрос перед повтором."
                   if pending_write else "Время запроса истекло. Начните новый запрос.")
        _emit_run_updated(session, run, settings=settings, trace_id=run.trace_id,
                          causation_id=None, rejection=message)

    pending = session.scalars(
        select(PendingCommand).join(RunRecord, RunRecord.run_id == PendingCommand.run_id)
        .where(RunRecord.state == "RUNNING", RunRecord.created_at > now - deadline,
               PendingCommand.status == "PENDING", PendingCommand.created_at <= now - command_timeout)
        .order_by(PendingCommand.created_at).with_for_update(of=PendingCommand, skip_locked=True)
        .limit(settings.outbox_batch_size)
    ).all()
    for command in pending:
        state = json.loads(command.payload_json) if command.payload_json else {}
        if state.get("recovery_sent"):
            continue
        original = session.scalar(
            select(OutboxEvent).where(OutboxEvent.topic == command.target_topic,
                                      OutboxEvent.partition_key == command.run_id,
                                      cast(OutboxEvent.payload_json, JSON)["payload"]["command_id"].as_string()
                                      == command.command_id)
            .order_by(OutboxEvent.id).limit(1)
        )
        if original is not None and original.published:
            original.published = False
            state["recovery_sent"] = True
            command.payload_json = _dumps(state)


def process_incoming_event(
    session: Session,
    topic: str,
    raw_event: dict[str, Any],
    settings: Settings,
) -> bool:
    """Validate, deduplicate, and atomically process one Kafka event into DB + outbox."""
    normalized = _normalize_inbound_event(topic, raw_event, settings)
    try:
        envelope = KafkaEnvelope.model_validate(normalized)
    except ValidationError as exc:
        logger.warning("Invalid envelope on topic=%s err=%s", topic, type(exc).__name__)
        run_id = str(raw_event.get("run_id") or "invalid")
        trace_id = str(raw_event.get("trace_id") or "invalid")
        _enqueue_outbox(
            session,
            topic=settings.dlq_topic,
            event_type="InvalidEnvelope",
            run_id=run_id,
            trace_id=trace_id,
            causation_id=raw_event.get("event_id"),
            payload={"source_topic": topic, "error": "schema_validation_failed"},
        )
        return False

    if session.get(ProcessedEvent, envelope.event_id) is not None:
        return False

    session.add(
        ProcessedEvent(
            event_id=envelope.event_id,
            topic=topic,
            event_type=envelope.type,
        )
    )

    try:
        if topic == settings.ui_commands_topic:
            if envelope.type == "ChatSubmitted":
                _handle_chat_submitted(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor=str(envelope.payload.get("owner_id") or "user"),
                    action="ChatSubmitted",
                    trace_id=envelope.trace_id,
                )
            elif envelope.type == "PaymentApproved":
                _handle_payment_approved(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="user",
                    action="PaymentApproved",
                    trace_id=envelope.trace_id,
                    details={
                        "payment_id": envelope.payload.get("payment_id"),
                        "draft_version": envelope.payload.get("draft_version"),
                        "decision_id": envelope.payload.get("decision_id"),
                        "signed_at": envelope.payload.get("signed_at"),
                    },
                )
            elif envelope.type in ("EditDraft", "PaymentEdited"):
                _handle_edit_draft(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="user",
                    action="EditDraft",
                    trace_id=envelope.trace_id,
                    details={"payment_id": envelope.payload.get("payment_id")},
                )
            elif envelope.type in ("CancelDraft", "PaymentCancelled"):
                _handle_cancel_draft(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="user",
                    action="CancelDraft",
                    trace_id=envelope.trace_id,
                    details={"payment_id": envelope.payload.get("payment_id")},
                )
            elif envelope.type == "PaymentStatusRequested":
                _handle_payment_status_requested(session, envelope, settings)
            else:
                logger.warning("Unknown ui.commands type=%s", envelope.type)
        elif topic == settings.agent_events_topic:
            if envelope.type == "AgentDecision":
                _handle_agent_decision(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="agent",
                    action=f"AgentDecision:{envelope.payload.get('action', '')}",
                    trace_id=envelope.trace_id,
                )
            elif envelope.type == "AgentFailed":
                _handle_agent_failed(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="agent",
                    action="AgentFailed",
                    trace_id=envelope.trace_id,
                    details={"code": envelope.payload.get("code")},
                )
            else:
                logger.warning("Unknown agent.events type=%s", envelope.type)
        elif topic == settings.bank_events_topic:
            if envelope.type == "BankResult":
                _handle_bank_result(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="bank",
                    action=f"BankResult:{envelope.payload.get('operation', '')}",
                    trace_id=envelope.trace_id,
                    rule_ids=extract_rule_ids(envelope.payload),
                    details={"status": envelope.payload.get("status")},
                )
            else:
                logger.warning("Unknown bank.events type=%s", envelope.type)
        elif topic == settings.knowledge_events_topic:
            if envelope.type == "RulesFound":
                _handle_rules_found(session, envelope, settings)
                emit_audit_log(
                    session=session,
                    run_id=envelope.run_id,
                    actor="knowledge",
                    action="RulesFound",
                    trace_id=envelope.trace_id,
                    rule_ids=extract_rule_ids(envelope.payload),
                )
            else:
                logger.warning("Unknown knowledge.events type=%s", envelope.type)
        else:
            logger.warning("Unhandled topic=%s", topic)
    except (ValueError, KeyError, TypeError) as exc:
        logger.warning(
            "Event handler rejected event_id=%s topic=%s type=%s err=%s",
            envelope.event_id,
            topic,
            envelope.type,
            type(exc).__name__,
        )
        _enqueue_outbox(
            session,
            topic=settings.dlq_topic,
            event_type="ProcessingRejected",
            run_id=envelope.run_id,
            trace_id=envelope.trace_id,
            causation_id=envelope.event_id,
            payload={
                "source_topic": topic,
                "source_type": envelope.type,
                "error": str(exc)[:200],
            },
        )
    session.flush()
    return True
