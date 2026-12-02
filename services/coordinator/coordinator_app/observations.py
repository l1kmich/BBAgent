from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from .schemas import scrub_secrets


def _decimal_str(value: Any, default: str = "0.00") -> str:
    if value is None or value == "":
        return default
    try:
        dec = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return default
    return f"{dec:.2f}"


def bank_result_to_observation(payload: dict[str, Any], obs_id: str) -> dict[str, Any]:
    """Map BankResult payload to Observation format matching services/agent/CONTRACT.md §2.3."""
    clean = scrub_secrets(payload)
    op = clean.get("operation")
    command_id = clean.get("command_id")

    obs: dict[str, Any] = {"id": obs_id, "source": "bank"}
    if command_id:
        obs["command_id"] = command_id

    if op == "FindCounterparty":
        obs["kind"] = "counterparty_candidates"
        obs["candidates"] = clean.get("candidates", [])
        if "reason" in clean and clean["reason"]:
            obs["reason"] = clean["reason"]
        return obs

    if op == "Balance":
        if "balance" in clean and isinstance(clean["balance"], (str, dict)):
            obs["kind"] = "balance"
            if isinstance(clean["balance"], dict):
                obs["balance"] = clean["balance"]
            else:
                bal: dict[str, Any] = {
                    "currency": clean.get("currency", "BYN"),
                    "balance": clean["balance"],
                }
                for field in ("account_id", "available", "reserved", "as_of"):
                    if field in clean and clean[field] is not None:
                        bal[field] = clean[field]
                obs["balance"] = bal
            return obs

        if clean.get("missing_fields") or clean.get("status") in ("UNAVAILABLE", "ERROR", "FAILED"):
            obs["kind"] = "balance"
            for field in ("account_id", "accounts", "missing_fields", "status", "error_code", "reason", "next_step"):
                if field in clean and clean[field] is not None:
                    obs[field] = clean[field]
            return obs

        obs["kind"] = "accounts"
        obs["accounts"] = clean.get("accounts", [])
        if clean.get("as_of"):
            obs["as_of"] = clean["as_of"]
        if "reason" in clean and clean["reason"]:
            obs["reason"] = clean["reason"]
        return obs

    if op == "Transactions":
        if "document" in clean and isinstance(clean["document"], dict):
            obs["kind"] = "payment_document"
            obs["document"] = clean["document"]
            return obs
        obs["kind"] = "transactions"
        obs["transactions"] = clean.get("transactions", [])
        for field in ("missing_fields", "reason"):
            if field in clean and clean[field] is not None:
                obs[field] = clean[field]
        return obs

    if op == "Forecast":
        obs["kind"] = "forecast"
        forecast_fields = (
            "account_id",
            "account_scope_label",
            "currency",
            "balance_as_of",
            "horizon_days",
            "target_date",
            "starting_balance",
            "expected_inflows",
            "expected_outflows",
            "projected_balance",
            "planned_purchase_amount",
            "shortfall_amount",
            "components",
            "assumptions",
            "data_gaps",
        )
        forecast = {
            field: clean[field]
            for field in forecast_fields
            if field in clean and clean[field] is not None
        }
        forecast["status"] = clean.get("forecast_status") or clean.get("status", "OK")
        obs["forecast"] = forecast
        return obs

    if op in ("CreateDraft", "EditDraft", "CancelDraft"):
        if clean.get("status") == "REJECTED" and clean.get("rejection_reasons"):
            obs["kind"] = "policy_refusal"
            for field in ("account_id", "counterparty_id"):
                if field in clean and clean[field] is not None:
                    obs[field] = clean[field]
            first = clean["rejection_reasons"][0]
            rejection: dict[str, Any] = {
                "rule_id": first.get("rule_id", "POLICY_REJECTED"),
                "reason": first.get("reason", clean.get("reason", "Платёж отклонён")),
            }
            for field in ("rule_version", "severity"):
                if first.get(field) is not None:
                    rejection[field] = first[field]
            for field in ("available_amount", "requested_amount", "deficit_amount", "currency"):
                if clean.get(field) is not None:
                    rejection[field] = clean[field]
            obs["rejection"] = rejection
            return obs

        obs["kind"] = "draft_result"
        draft_data = clean.get("draft") if isinstance(clean.get("draft"), dict) else {}
        account_check = clean.get("recipient_account_check") or draft_data.get("recipient_account_check")
        observed_check = (
            {key: account_check[key] for key in ("status", "source_document_id") if key in account_check}
            if isinstance(account_check, dict)
            else None
        )
        draft = {
            k: v
            for k, v in (
                ("draft_id", clean.get("draft_id") or draft_data.get("draft_id")),
                ("payment_id", clean.get("payment_id") or draft_data.get("payment_id")),
                ("account_id", clean.get("account_id") or draft_data.get("account_id")),
                ("counterparty_id", clean.get("counterparty_id") or draft_data.get("counterparty_id")),
                ("recipient", clean.get("recipient") or draft_data.get("recipient")),
                ("recipient_account_check", observed_check),
                ("created_at", clean.get("created_at") or draft_data.get("created_at")),
                ("amount", clean.get("amount") or draft_data.get("amount")),
                ("currency", clean.get("currency") or draft_data.get("currency")),
                ("purpose", clean.get("purpose") or draft_data.get("purpose")),
                ("execution_date", clean.get("execution_date") or draft_data.get("execution_date")),
                ("status", clean.get("status") or draft_data.get("status")),
                ("draft_version", clean.get("draft_version") or draft_data.get("draft_version")),
                ("min_balance", clean.get("min_balance") or draft_data.get("min_balance")),
                ("policy_checks", clean.get("policy_checks") or draft_data.get("policy_checks")),
            )
            if v is not None
        }
        obs["draft"] = draft
        return obs

    if op == "PaymentStatus":
        obs["kind"] = "payment_status"
        for field in (
            "payment_id",
            "document_id",
            "status",
            "display_status",
            "stage",
            "reason_code",
            "reason",
            "next_step",
            "draft_version",
            "state_version",
            "document_date",
            "signed_at",
            "bank_accepted_at",
            "settled_at",
            "credited_at",
            "returned_at",
            "reconciliation",
            "amount",
            "currency",
            "account_balance_after",
        ):
            if field in clean and clean[field] is not None:
                obs[field] = clean[field]
        return obs

    obs["kind"] = "bank_result"
    obs["result"] = clean
    return obs


def rules_found_to_observation(payload: dict[str, Any], obs_id: str) -> dict[str, Any]:
    """Map RulesFound payload (canonical or knowledge flat shape) to Observation."""
    clean = scrub_secrets(payload)
    rules_out: list[dict[str, Any]] = []
    for item in clean.get("rules", [])[:3]:
        if not isinstance(item, dict):
            continue
        excerpt = item.get("excerpt") or item.get("explanation") or ""
        source = item.get("source") or item.get("source_ref") or ""
        rule_entry: dict[str, Any] = {
            "rule_id": item.get("rule_id", ""),
            "version": item.get("version", "v1"),
            "excerpt": excerpt,
            "source": source,
        }
        if item.get("title"):
            rule_entry["title"] = item["title"]
        rules_out.append(rule_entry)

    obs: dict[str, Any] = {
        "id": obs_id,
        "kind": "rules_found",
        "source": "knowledge",
        "rules": rules_out,
    }
    if clean.get("command_id"):
        obs["command_id"] = clean["command_id"]
    empty_reason = clean.get("empty_reason") or clean.get("reason")
    if not rules_out and empty_reason:
        obs["empty_reason"] = empty_reason
    return obs


def draft_result_to_card(
    payload: dict[str, Any],
    fallback_arguments: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build kafka.schema.json#/$defs/Card from CreateDraft/EditDraft BankResult."""
    args = fallback_arguments or {}
    amount = _decimal_str(payload.get("amount") or args.get("amount"), "0.01")
    if Decimal(amount) <= Decimal("0.00"):
        amount = "0.01"
    fee = _decimal_str(payload.get("fee"), "0.00")
    if payload.get("total") is not None:
        total = _decimal_str(payload.get("total"))
    else:
        total = f"{(Decimal(amount) + Decimal(fee)):.2f}"

    recipient = (
        payload.get("recipient")
        or payload.get("counterparty_name")
        or payload.get("counterparty_id")
        or args.get("counterparty_id")
        or "Получатель"
    )
    account_id = (
        payload.get("account_id")
        or payload.get("payer_account_id")
        or args.get("account_id")
        or "default"
    )
    purpose = (
        payload.get("purpose")
        or args.get("purpose")
        or "Оплата по счёту"
    )
    currency = payload.get("currency") or args.get("currency") or "BYN"

    card: dict[str, Any] = {
        "payment_id": str(payload["payment_id"]),
        "draft_version": int(payload.get("draft_version", 1)),
        "recipient": str(recipient),
        "account_id": str(account_id),
        "purpose": str(purpose),
        "amount": amount,
        "currency": str(currency),
        "fee": fee,
        "total": total,
    }
    min_balance = payload.get("min_balance") or args.get("min_balance")
    if min_balance is not None and str(min_balance).strip():
        card["min_balance"] = _decimal_str(min_balance)
    document_id = payload.get("document_id") or (
        payload.get("draft", {}).get("document_id") if isinstance(payload.get("draft"), dict) else None
    )
    if document_id is not None and str(document_id).strip():
        card["document_id"] = str(document_id)
    if isinstance(payload.get("recipient_account"), str) and payload["recipient_account"].strip():
        card["recipient_account"] = payload["recipient_account"]
    check = payload.get("recipient_account_check")
    if isinstance(check, dict) and check.get("status") in {"NO_HISTORY", "UNCHANGED", "CHANGED"}:
        card["recipient_account_check"] = check
    if isinstance(payload.get("created_at"), str):
        card["created_at"] = payload["created_at"]
    policy_checks = payload.get("policy_checks")
    if isinstance(policy_checks, list):
        card["policy_checks"] = [item for item in policy_checks[:20] if isinstance(item, dict)]
    return card
