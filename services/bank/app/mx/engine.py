from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

from psycopg import Connection

from app.errors import BankError
from app.mx.codec import (
    PAIN,
    REPORT,
    RETURN,
    SCHEMA_NAMES,
    TRANSFER,
    InvalidMx,
    MxCodec,
)
from app.mx.domain import (
    REASONS,
    STAGES,
    TRANSITIONS,
    Party,
    PaymentData,
    Status,
    canonical_text,
    money_text,
    utc_text,
)

CURRENCY_ALPHA = {"933": "BYN", "840": "USD", "978": "EUR", "643": "RUB"}


def _encode(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _iso_date(raw_date: str | None, fallback: str) -> str:
    if not raw_date:
        return fallback
    raw = str(raw_date).strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m.%Y %H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).date().isoformat()
    except ValueError:
        return fallback


def _amount_minor(amount: str | Decimal) -> int:
    value = Decimal(str(amount)).quantize(Decimal("0.01"))
    return int((value * 100).to_integral_value())


def document_digest(
    payment_id: str,
    draft_version: int,
    document_date: str,
    client_id: int,
    data: PaymentData,
) -> bytes:
    contract = {
        "payment_id": payment_id,
        "draft_version": draft_version,
        "document_date": document_date,
        "client_id": client_id,
        "currency": data.currency,
        "data": asdict(data),
    }
    return hashlib.sha256(_encode(contract).encode("utf-8")).digest()


class MxEngine:
    """ISO 20022 MX lifecycle, ledger, reconciliation, and transactional outbox."""

    def __init__(self, schema_dir: Path | None = None) -> None:
        env_dir = os.getenv("BANK_MX_SCHEMA_DIR")
        resolved = Path(env_dir) if env_dir else schema_dir
        self.codec = MxCodec(resolved)

    def create_schema(self, db: Connection) -> None:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS mx_payments (
                document_id BIGINT PRIMARY KEY,
                payment_id TEXT NOT NULL UNIQUE,
                trace_id TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                client_id BIGINT NOT NULL,
                draft_version INTEGER NOT NULL DEFAULT 1,
                state_version INTEGER NOT NULL DEFAULT 0,
                mx_status TEXT NOT NULL,
                reason_code TEXT,
                stage TEXT,
                payer_name TEXT NOT NULL,
                payer_iban TEXT NOT NULL,
                payer_bic TEXT NOT NULL,
                recipient_name TEXT NOT NULL,
                recipient_iban TEXT NOT NULL,
                recipient_bic TEXT NOT NULL,
                amount_minor BIGINT NOT NULL,
                currency TEXT NOT NULL DEFAULT 'BYN',
                purpose TEXT NOT NULL,
                document_date TEXT NOT NULL,
                signed_at TEXT,
                signed_by BIGINT,
                signed_digest BYTEA,
                accepted_at TEXT,
                settled_at TEXT,
                credited_at TEXT,
                returned_at TEXT,
                reconciliation TEXT NOT NULL DEFAULT 'PENDING' CHECK (
                    reconciliation IN ('PENDING', 'MATCHED', 'EXCEPTION')
                ),
                screening TEXT NOT NULL DEFAULT 'PASS' CHECK (
                    screening IN ('PASS', 'REVIEW', 'BISS_REJECT')
                ),
                recipient_active INTEGER NOT NULL DEFAULT 1 CHECK (recipient_active IN (0, 1))
            );
            CREATE INDEX IF NOT EXISTS ix_mx_payments_client ON mx_payments(client_id, document_id);
            CREATE TABLE IF NOT EXISTS mx_messages (
                payment_id TEXT NOT NULL,
                version TEXT NOT NULL,
                created_at TEXT NOT NULL,
                xml BYTEA NOT NULL,
                PRIMARY KEY (payment_id, version)
            );
            CREATE TABLE IF NOT EXISTS mx_ledger (
                payment_id TEXT NOT NULL,
                entry_type TEXT NOT NULL CHECK (entry_type IN ('DEBIT', 'CREDIT', 'REVERSAL', 'RETURN')),
                iban TEXT NOT NULL,
                amount_minor BIGINT NOT NULL,
                booked_at TEXT NOT NULL,
                PRIMARY KEY (payment_id, entry_type)
            );
            CREATE TABLE IF NOT EXISTS mx_settlements (
                payment_id TEXT NOT NULL,
                direction TEXT NOT NULL CHECK (direction IN ('FORWARD', 'RETURN')),
                debit_bic TEXT NOT NULL,
                credit_bic TEXT NOT NULL,
                amount_minor BIGINT NOT NULL CHECK (amount_minor > 0),
                settled_at TEXT NOT NULL,
                PRIMARY KEY (payment_id, direction)
            );
            CREATE TABLE IF NOT EXISTS mx_payment_events (
                payment_id TEXT NOT NULL,
                state_version INTEGER NOT NULL,
                envelope TEXT NOT NULL,
                PRIMARY KEY (payment_id, state_version)
            );
            CREATE TABLE IF NOT EXISTS mx_review_actions (
                payment_id TEXT PRIMARY KEY,
                actor_id BIGINT NOT NULL,
                decision INTEGER NOT NULL CHECK (decision IN (0, 1)),
                evidence_type TEXT NOT NULL,
                reference TEXT NOT NULL,
                reviewed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS bank_outbox (
                id BIGSERIAL PRIMARY KEY,
                event_id TEXT NOT NULL UNIQUE,
                run_id TEXT NOT NULL,
                topic TEXT NOT NULL DEFAULT 'bank.events',
                envelope TEXT NOT NULL,
                created_at TEXT NOT NULL,
                published_at TEXT
            );
            CREATE INDEX IF NOT EXISTS ix_bank_outbox_pending
                ON bank_outbox(id) WHERE published_at IS NULL;
            CREATE TABLE IF NOT EXISTS kafka_processed_commands (
                command_id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                run_id TEXT NOT NULL,
                processed_at TEXT NOT NULL,
                response_envelope TEXT NOT NULL
            );
            """
        )

    def clear_state(self, db: Connection) -> None:
        for table in (
            "kafka_processed_commands",
            "bank_outbox",
            "mx_review_actions",
            "mx_payment_events",
            "mx_settlements",
            "mx_ledger",
            "mx_messages",
            "mx_payments",
        ):
            db.execute(f"DELETE FROM {table}")

    def enqueue_outbox_event(
        self,
        db: Connection,
        *,
        run_id: str,
        trace_id: str,
        causation_id: str | None,
        payload: dict[str, Any],
        event_type: str = "BankResult",
        event_id: str | None = None,
        timestamp: str | None = None,
        topic: str = "bank.events",
    ) -> dict[str, Any]:
        eid = event_id or uuid4().hex
        ts = timestamp or utc_text(datetime.now(UTC))
        envelope = {
            "event_id": eid,
            "type": event_type,
            "schema_version": 1,
            "run_id": run_id,
            "trace_id": trace_id,
            "causation_id": causation_id,
            "timestamp": ts,
            "payload": payload,
        }
        db.execute(
            """INSERT INTO bank_outbox(event_id, run_id, topic, envelope, created_at)
               VALUES (%s, %s, %s, %s, %s)""",
            (eid, run_id, topic, _encode(envelope), ts),
        )
        return envelope

    def _payment_data_from_doc(
        self,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
    ) -> tuple[PaymentData, str, bool]:
        attrs = json.loads(doc_row["attributes"])
        currency_code = str(attrs.get("COMMON_COLUMNS_CUSTOMER_CURRENCY_CODE") or "933")
        currency = CURRENCY_ALPHA.get(currency_code, "BYN")
        payer_bic = str((client_info.get("branch") or {}).get("bic") or "BPSBBY2X")
        payer_iban = str(attrs.get("COMMON_COLUMNS_CUSTOMER_ACCOUNT") or "")
        recipient_name = str(attrs.get("COMMON_COLUMNS_CONTRAGENT") or "Получатель")
        recipient_iban = str(attrs.get("COMMON_COLUMNS_CONTRAGENT_ACCOUNT") or "")
        recipient_bic = str(attrs.get("COMMON_COLUMNS_CONTRAGENT_BANK_BIC") or "BPSBBY2X")
        amount_str = str(attrs.get("COMMON_COLUMNS_AMOUNT") or "0.00")
        purpose = canonical_text(str(attrs.get("PAYMENT_PURPOSE") or "Платеж"))
        doc_date = _iso_date(attrs.get("COMMON_COLUMNS_DOC_DATE"), today_iso)
        data = PaymentData(
            payer=Party(name=str(client_info["name"]), iban=payer_iban, bic=payer_bic),
            recipient=Party(name=recipient_name, iban=recipient_iban, bic=recipient_bic),
            amount_minor=_amount_minor(amount_str),
            purpose=purpose or "Платеж",
            execution_date=doc_date,
            currency=currency,
        )
        screening = str((counterparty_meta or {}).get("screening", "PASS"))
        active = bool((counterparty_meta or {}).get("active", True))
        return data, screening, active

    def ensure_draft(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        *,
        run_id: str | None = None,
        trace_id: str | None = None,
    ) -> dict[str, Any]:
        document_id = int(doc_row["id"])
        existing = db.execute(
            "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
        ).fetchone()
        data, screening, active = self._payment_data_from_doc(
            doc_row, client_info, counterparty_meta, today_iso
        )
        draft_version = int(doc_row["version"])
        if existing is None:
            payment_id = uuid4().hex
            resolved_trace = trace_id or uuid4().hex
            resolved_run = run_id or resolved_trace
            db.execute(
                """INSERT INTO mx_payments(
                    document_id, payment_id, trace_id, run_id, client_id,
                    draft_version, state_version, mx_status,
                    payer_name, payer_iban, payer_bic,
                    recipient_name, recipient_iban, recipient_bic,
                    amount_minor, currency, purpose, document_date,
                    screening, recipient_active
                ) VALUES (%s, %s, %s, %s, %s, %s, 0, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    document_id,
                    payment_id,
                    resolved_trace,
                    resolved_run,
                    int(doc_row["client_id"]),
                    draft_version,
                    Status.DRAFT.value,
                    data.payer.name,
                    data.payer.iban,
                    data.payer.bic,
                    data.recipient.name,
                    data.recipient.iban,
                    data.recipient.bic,
                    data.amount_minor,
                    data.currency,
                    data.purpose,
                    data.execution_date,
                    screening,
                    int(active),
                ),
            )
            return db.execute(
                "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
            ).fetchone()

        db.execute(
            """UPDATE mx_payments
               SET draft_version = %s, payer_name = %s, payer_iban = %s, payer_bic = %s,
                   recipient_name = %s, recipient_iban = %s, recipient_bic = %s,
                   amount_minor = %s, currency = %s, purpose = %s, document_date = %s,
                   screening = %s, recipient_active = %s
               WHERE document_id = %s""",
            (
                draft_version,
                data.payer.name,
                data.payer.iban,
                data.payer.bic,
                data.recipient.name,
                data.recipient.iban,
                data.recipient.bic,
                data.amount_minor,
                data.currency,
                data.purpose,
                data.execution_date,
                screening,
                int(active),
                document_id,
            ),
        )
        return db.execute(
            "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
        ).fetchone()

    def _row_payment_data(self, row: dict[str, Any]) -> PaymentData:
        return PaymentData(
            payer=Party(row["payer_name"], row["payer_iban"], row["payer_bic"]),
            recipient=Party(row["recipient_name"], row["recipient_iban"], row["recipient_bic"]),
            amount_minor=int(row["amount_minor"]),
            purpose=row["purpose"],
            execution_date=row["document_date"],
            currency=row["currency"],
        )

    def _add_mx(
        self, db: Connection, payment_id: str, version: str, at: str, xml: bytes
    ) -> None:
        db.execute(
            "INSERT INTO mx_messages(payment_id, version, created_at, xml) VALUES (%s, %s, %s, %s) ON CONFLICT (payment_id, version) DO UPDATE SET created_at = EXCLUDED.created_at, xml = EXCLUDED.xml",
            (payment_id, version, at, xml),
        )

    def _book(
        self,
        db: Connection,
        payment_id: str,
        entry_type: str,
        iban: str,
        amount_minor: int,
        at: str,
    ) -> None:
        db.execute(
            """INSERT INTO mx_ledger(payment_id, entry_type, iban, amount_minor, booked_at)
               VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
            (payment_id, entry_type, iban, amount_minor, at),
        )

    def _transition(
        self,
        db: Connection,
        document_id: int,
        status: Status,
        at: str,
        balance_after: str,
        *,
        reason: str | None = None,
        stage: str | None = None,
        emit_outbox: bool = True,
    ) -> dict[str, Any]:
        row = db.execute(
            "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
        ).fetchone()
        current_status = Status(row["mx_status"])
        version = int(row["state_version"]) + 1
        if version != 1 and status not in TRANSITIONS.get(current_status, set()):
            raise RuntimeError(f"Forbidden MX transition {current_status} -> {status}")

        previous = db.execute(
            "SELECT envelope FROM mx_payment_events WHERE payment_id = %s AND state_version = %s",
            (row["payment_id"], version - 1),
        ).fetchone()
        default_stage, label, next_step = STAGES[status]
        resolved_stage = stage or default_stage
        db.execute(
            """UPDATE mx_payments SET mx_status = %s, state_version = %s, reason_code = %s, stage = %s
               WHERE document_id = %s""",
            (status.value, version, reason, resolved_stage, document_id),
        )
        updated = db.execute(
            "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
        ).fetchone()

        event_id = uuid4().hex
        causation_id = (
            json.loads(previous["envelope"])["event_id"] if previous else updated["trace_id"]
        )
        payload = {
            "operation": "PaymentStatus",
            "status": status.value,
            "display_status": label,
            "stage": resolved_stage,
            "reason_code": reason,
            "reason": REASONS.get(reason) if reason else None,
            "next_step": (
                "Передайте платёж на сверку."
                if updated["reconciliation"] == "EXCEPTION"
                else next_step
            ),
            "payment_id": updated["payment_id"],
            "document_id": int(updated["document_id"]),
            "draft_version": int(updated["draft_version"]),
            "state_version": version,
            "document_date": updated["document_date"],
            "signed_at": updated["signed_at"],
            "bank_accepted_at": updated["accepted_at"],
            "settled_at": updated["settled_at"],
            "credited_at": updated["credited_at"],
            "returned_at": updated["returned_at"],
            "reconciliation": updated["reconciliation"],
            "amount": money_text(int(updated["amount_minor"])),
            "currency": updated["currency"],
            "account_balance_after": balance_after,
        }
        envelope = {
            "event_id": event_id,
            "type": "BankResult",
            "schema_version": 1,
            "run_id": updated["run_id"],
            "trace_id": updated["trace_id"],
            "causation_id": causation_id,
            "timestamp": at,
            "payload": payload,
        }
        db.execute(
            "INSERT INTO mx_payment_events(payment_id, state_version, envelope) VALUES (%s, %s, %s)",
            (updated["payment_id"], version, _encode(envelope)),
        )
        if emit_outbox:
            self.enqueue_outbox_event(
                db,
                run_id=updated["run_id"],
                trace_id=updated["trace_id"],
                causation_id=causation_id,
                payload=payload,
                event_id=event_id,
                timestamp=at,
            )
        return envelope

    def on_document_signed(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        signer_id: int,
        signed_at: str,
        available_after: str,
        *,
        awaiting_second_signature: bool = False,
    ) -> dict[str, Any] | None:
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        if awaiting_second_signature:
            return None

        now_iso = utc_text(datetime.now(UTC))
        payment_id = mx_row["payment_id"]
        data = self._row_payment_data(mx_row)
        digest = document_digest(
            payment_id,
            int(mx_row["draft_version"]),
            mx_row["document_date"],
            int(mx_row["client_id"]),
            data,
        )
        signed_iso = _iso_timestamp(signed_at, now_iso)
        try:
            pain_xml = self.codec.initiation(data, payment_id, signed_iso)
        except InvalidMx:
            db.execute(
                "UPDATE mx_payments SET signed_at = %s, signed_by = %s, signed_digest = %s WHERE payment_id = %s",
                (signed_iso, signer_id, digest, payment_id),
            )
            return self._transition(
                db,
                int(doc_row["id"]),
                Status.REJECTED,
                now_iso,
                available_after,
                reason="INVALID_MX",
                stage="АБС",
            )

        self._add_mx(db, payment_id, PAIN, signed_iso, pain_xml)
        db.execute(
            "UPDATE mx_payments SET signed_at = %s, signed_by = %s, signed_digest = %s WHERE payment_id = %s",
            (signed_iso, signer_id, digest, payment_id),
        )

        if mx_row["screening"] == "REVIEW":
            return self._transition(
                db,
                int(doc_row["id"]),
                Status.HELD,
                now_iso,
                available_after,
                reason="DOCUMENT_REVIEW",
            )

        try:
            transfer_xml = self.codec.transfer(data, payment_id, now_iso)
        except InvalidMx:
            return self._transition(
                db,
                int(doc_row["id"]),
                Status.REJECTED,
                now_iso,
                available_after,
                reason="INVALID_MX",
                stage="АБС",
            )
        self._add_mx(db, payment_id, TRANSFER, now_iso, transfer_xml)
        self._book(db, payment_id, "DEBIT", data.payer.iban, -data.amount_minor, now_iso)
        db.execute(
            "UPDATE mx_payments SET accepted_at = %s WHERE payment_id = %s",
            (now_iso, payment_id),
        )
        return self._transition(
            db,
            int(doc_row["id"]),
            Status.ACCEPTED,
            now_iso,
            available_after,
        )

    def on_document_executed(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        balance_after: str,
    ) -> None:
        document_id = int(doc_row["id"])
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        now_iso = utc_text(datetime.now(UTC))
        payment_id = mx_row["payment_id"]
        data = self._row_payment_data(mx_row)

        if mx_row["mx_status"] in (Status.DRAFT.value, Status.SIGNED.value):
            if not mx_row["signed_at"]:
                db.execute(
                    "UPDATE mx_payments SET signed_at = %s, accepted_at = %s WHERE payment_id = %s",
                    (now_iso, now_iso, payment_id),
                )
            self._add_mx(db, payment_id, PAIN, now_iso, self.codec.initiation(data, payment_id, now_iso))
            self._add_mx(
                db, payment_id, TRANSFER, now_iso, self.codec.transfer(data, payment_id, now_iso)
            )
            self._book(db, payment_id, "DEBIT", data.payer.iban, -data.amount_minor, now_iso)
            self._transition(db, document_id, Status.ACCEPTED, now_iso, balance_after)
            mx_row = db.execute(
                "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
            ).fetchone()

        if mx_row["mx_status"] == Status.ACCEPTED.value:
            self._transition(db, document_id, Status.SENT, now_iso, balance_after)
            mx_row = db.execute(
                "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
            ).fetchone()

        if mx_row["mx_status"] == Status.SENT.value:
            self._add_mx(
                db, payment_id, REPORT, now_iso, self.codec.report(payment_id, now_iso, accepted=True)
            )
            db.execute(
                """INSERT INTO mx_settlements(payment_id, direction, debit_bic, credit_bic, amount_minor, settled_at)
                   VALUES (%s, 'FORWARD', %s, %s, %s, %s) ON CONFLICT (payment_id, direction) DO NOTHING""",
                (payment_id, data.payer.bic, data.recipient.bic, data.amount_minor, now_iso),
            )
            db.execute(
                "UPDATE mx_payments SET settled_at = %s WHERE payment_id = %s", (now_iso, payment_id)
            )
            self._transition(db, document_id, Status.SETTLED, now_iso, balance_after)
            mx_row = db.execute(
                "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
            ).fetchone()

        if mx_row["mx_status"] == Status.SETTLED.value:
            self._book(db, payment_id, "CREDIT", data.recipient.iban, data.amount_minor, now_iso)
            db.execute(
                "UPDATE mx_payments SET credited_at = %s WHERE payment_id = %s", (now_iso, payment_id)
            )
            self._transition(db, document_id, Status.CREDITED, now_iso, balance_after)
            self._reconcile(db, document_id, now_iso, balance_after)

    def on_document_rejected(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        balance_after: str,
        reason_code: str = "BANK_REJECTED",
    ) -> None:
        document_id = int(doc_row["id"])
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        if mx_row["mx_status"] == Status.REJECTED.value:
            return
        now_iso = utc_text(datetime.now(UTC))
        payment_id = mx_row["payment_id"]
        data = self._row_payment_data(mx_row)
        self._add_mx(
            db,
            payment_id,
            REPORT,
            now_iso,
            self.codec.report(payment_id, now_iso, accepted=False, reason_code=reason_code),
        )
        has_debit = (
            db.execute(
                "SELECT 1 FROM mx_ledger WHERE payment_id = %s AND entry_type = 'DEBIT'",
                (payment_id,),
            ).fetchone()
            is not None
        )
        if has_debit:
            self._book(db, payment_id, "REVERSAL", data.payer.iban, data.amount_minor, now_iso)
        self._transition(
            db,
            document_id,
            Status.REJECTED,
            now_iso,
            balance_after,
            reason=reason_code,
            stage="Банк",
        )

    def on_document_cancelled(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        balance_after: str,
    ) -> None:
        document_id = int(doc_row["id"])
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        if mx_row["mx_status"] == Status.CANCELLED.value:
            return
        now_iso = utc_text(datetime.now(UTC))
        self._transition(
            db,
            document_id,
            Status.CANCELLED,
            now_iso,
            balance_after,
            reason="CANCELLED_BY_USER",
            stage="СДБО",
        )

    def advance_one_stage(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        current_balance: str,
        on_credit: Callable[[Connection, int], str],
        on_reject_or_return: Callable[[Connection, int, str], str],
    ) -> dict[str, Any]:
        document_id = int(doc_row["id"])
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        status = Status(mx_row["mx_status"])
        now_iso = utc_text(datetime.now(UTC))
        payment_id = mx_row["payment_id"]
        data = self._row_payment_data(mx_row)

        if status == Status.ACCEPTED:
            self._transition(db, document_id, Status.SENT, now_iso, current_balance)
        elif status == Status.SENT:
            biss_reject = mx_row["screening"] == "BISS_REJECT"
            self._add_mx(
                db,
                payment_id,
                REPORT,
                now_iso,
                self.codec.report(
                    payment_id,
                    now_iso,
                    accepted=not biss_reject,
                    reason_code="PURPOSE_NOT_ALLOWED" if biss_reject else "OK",
                ),
            )
            if biss_reject:
                self._book(db, payment_id, "REVERSAL", data.payer.iban, data.amount_minor, now_iso)
                balance_after = on_reject_or_return(db, document_id, "PURPOSE_NOT_ALLOWED")
                self._transition(
                    db,
                    document_id,
                    Status.REJECTED,
                    now_iso,
                    balance_after,
                    reason="PURPOSE_NOT_ALLOWED",
                    stage="BISS",
                )
            else:
                db.execute(
                    """INSERT INTO mx_settlements(payment_id, direction, debit_bic, credit_bic, amount_minor, settled_at)
                       VALUES (%s, 'FORWARD', %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (payment_id, data.payer.bic, data.recipient.bic, data.amount_minor, now_iso),
                )
                db.execute(
                    "UPDATE mx_payments SET settled_at = %s WHERE payment_id = %s",
                    (now_iso, payment_id),
                )
                self._transition(db, document_id, Status.SETTLED, now_iso, current_balance)
        elif status == Status.SETTLED:
            if not int(mx_row["recipient_active"]):
                self._add_mx(
                    db,
                    payment_id,
                    RETURN,
                    now_iso,
                    self.codec.payment_return(data, payment_id, now_iso),
                )
                self._transition(
                    db,
                    document_id,
                    Status.RETURN_PENDING,
                    now_iso,
                    current_balance,
                    reason="ACCOUNT_CLOSED",
                )
            else:
                self._book(db, payment_id, "CREDIT", data.recipient.iban, data.amount_minor, now_iso)
                db.execute(
                    "UPDATE mx_payments SET credited_at = %s WHERE payment_id = %s",
                    (now_iso, payment_id),
                )
                balance_after = on_credit(db, document_id)
                self._transition(db, document_id, Status.CREDITED, now_iso, balance_after)
                self._reconcile(db, document_id, now_iso, balance_after)
        elif status == Status.RETURN_PENDING:
            db.execute(
                """INSERT INTO mx_settlements(payment_id, direction, debit_bic, credit_bic, amount_minor, settled_at)
                   VALUES (%s, 'RETURN', %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                (payment_id, data.recipient.bic, data.payer.bic, data.amount_minor, now_iso),
            )
            self._book(db, payment_id, "RETURN", data.payer.iban, data.amount_minor, now_iso)
            db.execute(
                "UPDATE mx_payments SET returned_at = %s WHERE payment_id = %s",
                (now_iso, payment_id),
            )
            balance_after = on_reject_or_return(db, document_id, "ACCOUNT_CLOSED")
            self._transition(
                db,
                document_id,
                Status.RETURNED,
                now_iso,
                balance_after,
                reason="ACCOUNT_CLOSED",
            )
            self._reconcile(db, document_id, now_iso, balance_after)
        else:
            raise BankError(
                409,
                "MX_ADVANCE_NOT_ALLOWED",
                f"Платеж в статусе {status.value} нельзя продвинуть дальше",
            )
        return self.get_summary(db, int(mx_row["client_id"]), document_id)

    def review_held(
        self,
        db: Connection,
        doc_row: dict[str, Any],
        client_info: dict[str, Any],
        counterparty_meta: dict[str, Any] | None,
        today_iso: str,
        actor_id: int,
        approved: bool,
        evidence_type: str,
        reference: str,
        balance_after: str,
        on_approved: Callable[[Connection, int], None],
        on_rejected: Callable[[Connection, int, str], None],
    ) -> dict[str, Any]:
        document_id = int(doc_row["id"])
        mx_row = self.ensure_draft(db, doc_row, client_info, counterparty_meta, today_iso)
        if mx_row["mx_status"] != Status.HELD.value:
            raise BankError(
                409,
                "PAYMENT_NOT_HELD",
                "Платёж уже обработан или не ожидает проверки документов",
            )
        prior = db.execute(
            "SELECT payment_id FROM mx_review_actions WHERE payment_id = %s",
            (mx_row["payment_id"],),
        ).fetchone()
        if prior is not None:
            raise BankError(
                409, "REVIEW_ALREADY_RECORDED", "Решение по документам уже записано"
            )
        now_iso = utc_text(datetime.now(UTC))
        payment_id = mx_row["payment_id"]
        data = self._row_payment_data(mx_row)
        if approved:
            amount = Decimal(str(data.amount_minor)) / Decimal("100")
            available = Decimal(str(balance_after))
            if amount > available:
                raise BankError(
                    422,
                    "INSUFFICIENT_FUNDS_AT_REVIEW",
                    f"Недостаточно средств для подтверждения: доступно {available:.2f}, "
                    f"требуется {amount:.2f}",
                    rule_id="POL-003",
                    severity="BLOCK",
                    details={
                        "available_amount": f"{available:.2f}",
                        "requested_amount": f"{amount:.2f}",
                        "deficit_amount": f"{amount - available:.2f}",
                    },
                )
        db.execute(
            """INSERT INTO mx_review_actions(payment_id, actor_id, decision, evidence_type, reference, reviewed_at)
               VALUES (%s, %s, %s, %s, %s, %s)""",
            (payment_id, actor_id, int(approved), evidence_type, reference, now_iso),
        )
        if approved:
            on_approved(db, document_id)
            self._add_mx(
                db, payment_id, TRANSFER, now_iso, self.codec.transfer(data, payment_id, now_iso)
            )
            self._book(db, payment_id, "DEBIT", data.payer.iban, -data.amount_minor, now_iso)
            db.execute(
                "UPDATE mx_payments SET accepted_at = %s WHERE payment_id = %s",
                (now_iso, payment_id),
            )
            self._transition(db, document_id, Status.ACCEPTED, now_iso, balance_after)
        else:
            on_rejected(db, document_id, REASONS["DOCUMENTS_REJECTED"])
            self._transition(
                db,
                document_id,
                Status.REJECTED,
                now_iso,
                balance_after,
                reason="DOCUMENTS_REJECTED",
                stage="АБС",
            )
        return self.get_summary(db, int(mx_row["client_id"]), document_id)

    def _reconcile(
        self, db: Connection, document_id: int, now_iso: str, balance_after: str
    ) -> None:
        row = db.execute(
            "SELECT * FROM mx_payments WHERE document_id = %s", (document_id,)
        ).fetchone()
        payment_id = row["payment_id"]
        data = self._row_payment_data(row)
        entries = {
            item["entry_type"]: (item["iban"], int(item["amount_minor"]))
            for item in db.execute(
                "SELECT entry_type, iban, amount_minor FROM mx_ledger WHERE payment_id = %s",
                (payment_id,),
            )
        }
        placements = {
            item["direction"]: (
                item["debit_bic"],
                item["credit_bic"],
                int(item["amount_minor"]),
            )
            for item in db.execute(
                "SELECT direction, debit_bic, credit_bic, amount_minor FROM mx_settlements WHERE payment_id = %s",
                (payment_id,),
            )
        }
        returned = row["mx_status"] == Status.RETURNED.value
        expected_entries = {
            "DEBIT": (data.payer.iban, -data.amount_minor),
            "RETURN" if returned else "CREDIT": (
                data.payer.iban if returned else data.recipient.iban,
                data.amount_minor,
            ),
        }
        expected_placements: dict[str, tuple[str, str, int]] = {
            "FORWARD": (data.payer.bic, data.recipient.bic, data.amount_minor)
        }
        if returned:
            expected_placements["RETURN"] = (
                data.recipient.bic,
                data.payer.bic,
                data.amount_minor,
            )
        report = db.execute(
            "SELECT xml, created_at FROM mx_messages WHERE payment_id = %s AND version = %s",
            (payment_id, REPORT),
        ).fetchone()
        confirmed = False
        if report is not None:
            try:
                self.codec.assert_matches(
                    REPORT,
                    report["xml"],
                    self.codec.report(payment_id, report["created_at"], accepted=True),
                )
                confirmed = True
            except InvalidMx:
                confirmed = False
        matched = confirmed and entries == expected_entries and placements == expected_placements
        db.execute(
            "UPDATE mx_payments SET reconciliation = %s WHERE payment_id = %s",
            ("MATCHED" if matched else "EXCEPTION", payment_id),
        )
        self._transition(
            db,
            document_id,
            Status(row["mx_status"]),
            now_iso,
            balance_after,
            reason=row["reason_code"] if matched else "RECONCILIATION_DIFFERENCE",
            stage="Сверка",
        )

    def get_summary(
        self, db: Connection, client_id: int, document_id: int
    ) -> dict[str, Any]:
        row = db.execute(
            "SELECT * FROM mx_payments WHERE client_id = %s AND document_id = %s",
            (client_id, document_id),
        ).fetchone()
        if row is None:
            raise BankError(404, "MX_PAYMENT_NOT_FOUND", f"MX запись для документа id={document_id} не найдена")
        payment_id = row["payment_id"]
        mx_versions = [
            item["version"]
            for item in db.execute(
                "SELECT version FROM mx_messages WHERE payment_id = %s ORDER BY created_at, version",
                (payment_id,),
            )
        ]
        bookings = [
            {
                "entry_type": item["entry_type"],
                "iban": item["iban"],
                "amount": money_text(int(item["amount_minor"])),
                "at": item["booked_at"],
            }
            for item in db.execute(
                "SELECT entry_type, iban, amount_minor, booked_at FROM mx_ledger WHERE payment_id = %s ORDER BY booked_at, entry_type",
                (payment_id,),
            )
        ]
        settlements = [
            {
                "direction": item["direction"],
                "debit_bic": item["debit_bic"],
                "credit_bic": item["credit_bic"],
                "amount": money_text(int(item["amount_minor"])),
                "settled_at": item["settled_at"],
            }
            for item in db.execute(
                "SELECT direction, debit_bic, credit_bic, amount_minor, settled_at FROM mx_settlements WHERE payment_id = %s ORDER BY settled_at",
                (payment_id,),
            )
        ]
        status = Status(row["mx_status"])
        default_stage, label, next_step = STAGES[status]
        return {
            "payment_id": payment_id,
            "document_id": int(row["document_id"]),
            "run_id": row["run_id"],
            "trace_id": row["trace_id"],
            "draft_version": int(row["draft_version"]),
            "state_version": int(row["state_version"]),
            "status": status.value,
            "display_status": label,
            "stage": row["stage"] or default_stage,
            "reason_code": row["reason_code"],
            "reason": REASONS.get(row["reason_code"]) if row["reason_code"] else None,
            "next_step": (
                "Передайте платёж на сверку."
                if row["reconciliation"] == "EXCEPTION"
                else next_step
            ),
            "reconciliation": row["reconciliation"],
            "amount": money_text(int(row["amount_minor"])),
            "currency": row["currency"],
            "document_date": row["document_date"],
            "signed_at": row["signed_at"],
            "bank_accepted_at": row["accepted_at"],
            "settled_at": row["settled_at"],
            "credited_at": row["credited_at"],
            "returned_at": row["returned_at"],
            "mx": mx_versions,
            "bookings": bookings,
            "settlements": settlements,
        }

    def get_xml(
        self, db: Connection, client_id: int, document_id: int, version: str
    ) -> bytes:
        if version not in SCHEMA_NAMES:
            raise BankError(404, "MX_NOT_FOUND", "Сообщение MX не найдено")
        row = db.execute(
            "SELECT payment_id FROM mx_payments WHERE client_id = %s AND document_id = %s",
            (client_id, document_id),
        ).fetchone()
        if row is None:
            raise BankError(404, "MX_NOT_FOUND", "MX запись не найдена")
        msg = db.execute(
            "SELECT xml FROM mx_messages WHERE payment_id = %s AND version = %s",
            (row["payment_id"], version),
        ).fetchone()
        if msg is None:
            raise BankError(404, "MX_NOT_FOUND", "Сообщение MX ещё не сформировано")
        return bytes(msg["xml"])

    def get_events(
        self, db: Connection, client_id: int, document_id: int, after: int = 0
    ) -> list[dict[str, Any]]:
        row = db.execute(
            "SELECT payment_id FROM mx_payments WHERE client_id = %s AND document_id = %s",
            (client_id, document_id),
        ).fetchone()
        if row is None:
            return []
        rows = db.execute(
            """SELECT envelope FROM mx_payment_events
               WHERE payment_id = %s AND state_version > %s
               ORDER BY state_version LIMIT 100""",
            (row["payment_id"], after),
        ).fetchall()
        return [json.loads(item["envelope"]) for item in rows]


def _iso_timestamp(raw: str | None, fallback: str) -> str:
    if not raw:
        return fallback
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=UTC)
        return utc_text(dt.astimezone(UTC))
    except ValueError:
        return fallback
