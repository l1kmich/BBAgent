import argparse
import json
import logging
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy import delete

from knowledge.db import SessionLocal
from knowledge.embeddings import MODEL_ID, embed_text, embedding_enabled
from knowledge.models import (
    Account,
    BankDocument,
    Client,
    ClientCounterparty,
    Counterparty,
    Rule,
)
from knowledge.reconciliation import build_reconciliation
from knowledge.search import text_hash

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
REPORT_PATH = DATA_DIR / "reconciliation_report.json"

logger = logging.getLogger("knowledge.seed")


def _date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%d.%m.%Y").date()
    except ValueError:
        return None


def load_seed(
    path: Path,
    replace_source: bool,
    with_embeddings: bool,
    report_path: Path | None = REPORT_PATH,
) -> dict:
    """Idempotently load organizer synthetic seed data and rules into PostgreSQL."""
    seed = json.loads(path.read_text(encoding="utf-8-sig"))
    if with_embeddings and not embedding_enabled():
        raise ValueError("Set OPENROUTER_API_KEY before --with-embeddings")
    with SessionLocal.begin() as session:
        if replace_source:
            session.execute(delete(BankDocument))
            session.execute(delete(ClientCounterparty))
            session.execute(delete(Counterparty))
            session.execute(delete(Account))
            session.execute(delete(Client))

        for row in seed["clients"]:
            session.merge(
                Client(
                    client_id=row["id"],
                    name=row["name"],
                    unp=row.get("unp"),
                    client_type=row.get("type", {}).get("nameShort"),
                    branch=row.get("branch"),
                    legal_address=row.get("lawAddress"),
                    chief_name=row.get("contacts", {}).get("chiefName"),
                    chief_phone=row.get("contacts", {}).get("chiefPhone"),
                    payload=row,
                    source_file="Клиенты список.docx",
                )
            )
        session.flush()
        for row in seed["accounts"]:
            session.merge(
                Account(
                    client_id=row["client_id"],
                    account_number=row["account_number"],
                    balance=Decimal(row["balance"]) if row.get("balance") is not None else None,
                    currency_code=row.get("currency_code"),
                    currency_alpha_code=row.get("currency_alpha_code"),
                    balance_as_of=None,
                    source_declared=row["source_declared"],
                    appears_in_documents=row["appears_in_documents"],
                    currency_candidates=row["currency_candidates"],
                    source_file="; ".join(row.get("source_files", [])) or "Не указано",
                )
            )
        session.flush()
        for row in seed["counterparties"]:
            session.merge(
                Counterparty(
                    source_key=row["source_key"],
                    counterparty_id=row["counterparty_id"],
                    name=row["name"],
                    unp=row.get("unp"),
                    account_number=row.get("account"),
                    bank=row.get("bank"),
                    bic=row.get("bic"),
                    payload=row,
                    source_file="Контрагенты список.docx",
                )
            )
        session.flush()
        for row in seed["client_counterparties"]:
            session.merge(
                ClientCounterparty(
                    client_id=row["client_id"],
                    counterparty_id=row["counterparty_id"],
                    source_file=row.get("source_file", "Контрагенты список.docx"),
                )
            )
        session.flush()
        for row in seed["documents"]:
            session.merge(
                BankDocument(
                    client_id=row["client_id"],
                    document_id=row["document_id"],
                    doc_type=row.get("doc_type"),
                    status_id=row.get("status_id"),
                    status_name=row.get("status_name"),
                    document_date=_date(row.get("document_date")),
                    document_number=row.get("document_number"),
                    account_number=row.get("account_number"),
                    currency_code=row.get("currency_code"),
                    counterparty_name=row.get("counterparty_name"),
                    counterparty_unp=row.get("counterparty_unp"),
                    counterparty_account=row.get("counterparty_account"),
                    amount=Decimal(row["amount"]) if row.get("amount") is not None else None,
                    purpose=row.get("purpose"),
                    received_at_raw=row.get("received_at"),
                    execution_at_raw=row.get("execution_at"),
                    reference=row.get("reference"),
                    payload=row["payload"],
                    source_file=row["source_file"],
                )
            )

        seed_rules(session, with_embeddings)
    report = build_reconciliation(seed)
    if report_path is not None:
        try:
            report_path.write_text(
                json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        except OSError as exc:
            logger.warning(
                "reconciliation_report_write_skipped",
                extra={"reason_type": type(exc).__name__},
            )
    return report


def seed_rules(session, with_embeddings: bool) -> int:
    rules = json.loads((DATA_DIR / "rules_seed.json").read_text(encoding="utf-8-sig"))
    for row in rules:
        search_text = f"{row['search_text']} {row['title']} {row['explanation']}"
        digest = text_hash(search_text)
        existing = session.get(Rule, (row["rule_id"], row["version"]))
        vector = existing.embedding if existing and existing.text_hash == digest else None
        model_name = existing.embedding_model if vector is not None else None
        if (
            with_embeddings
            and row["approved"]
            and row["status"] == "active"
            and model_name != MODEL_ID
        ):
            vector = embed_text(search_text)
            model_name = MODEL_ID if vector else None
        session.merge(
            Rule(
                rule_id=row["rule_id"],
                version=row["version"],
                version_seq=row["version_seq"],
                title=row["title"],
                severity=row["severity"],
                explanation=row["explanation"],
                search_text=search_text,
                source_ref=row["source_ref"],
                source_version=row["source_version"],
                status=row["status"],
                approved=row["approved"],
                embedding=vector,
                embedding_model=model_name,
                text_hash=digest,
            )
        )
    return len(rules)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Import organizer synthetic dataset into PostgreSQL"
    )
    parser.add_argument(
        "--seed", type=Path, default=DATA_DIR / "organizer_synthetic_seed.json"
    )
    parser.add_argument(
        "--replace-source-data",
        action="store_true",
        help="Delete and reload only source_* data tables",
    )
    parser.add_argument(
        "--with-embeddings",
        action="store_true",
        help="Build vectors using OpenRouter",
    )
    args = parser.parse_args()
    if os.environ.get("KNOWLEDGE_RULES_ONLY", "").lower() == "true":
        if args.replace_source_data:
            parser.error("--replace-source-data requires the full synthetic fixture importer")
        with SessionLocal.begin() as session:
            report = {"rules_seeded": seed_rules(session, args.with_embeddings)}
        print(json.dumps(report))
        return
    report = load_seed(args.seed, args.replace_source_data, args.with_embeddings)
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
