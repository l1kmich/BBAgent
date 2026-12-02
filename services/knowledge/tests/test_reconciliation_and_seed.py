import json
import os
from pathlib import Path

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import Session

from alembic import command
from knowledge.config import settings
from knowledge.contracts import SearchRulesRequest
from knowledge.models import (
    Account,
    BankDocument,
    Client,
    ClientCounterparty,
    Counterparty,
    Rule,
)
from knowledge.reconciliation import build_reconciliation
from knowledge.search import search_rules
from knowledge.seed_data import load_seed
from knowledge.wait_for_db import wait_for_db

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = SERVICE_ROOT / "data"


def test_reconciliation_matches_committed_report() -> None:
    seed = json.loads((DATA_DIR / "organizer_synthetic_seed.json").read_text(encoding="utf-8-sig"))
    expected = json.loads((DATA_DIR / "reconciliation_report.json").read_text(encoding="utf-8-sig"))
    actual = build_reconciliation(seed)
    assert actual == expected
    assert actual["counts"] == {
        "clients": 10,
        "account_relationships": 18,
        "balance_records": 15,
        "counterparties": 15,
        "unique_counterparty_ids": 13,
        "client_counterparty_links": 15,
        "documents": 30,
        "clients_with_documents": 6,
    }


def test_reconciliation_rejects_malformed_seed() -> None:
    with pytest.raises(ValueError, match="JSON object"):
        build_reconciliation([])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="missing required keys"):
        build_reconciliation({"clients": []})


def test_postgres_migrations_idempotent_seed_and_search(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    db_url = os.getenv("KNOWLEDGE_TEST_DATABASE_URL")
    if not db_url:
        pytest.skip("Set KNOWLEDGE_TEST_DATABASE_URL to run live PostgreSQL integration tests")

    monkeypatch.setattr(settings, "database_url", db_url)
    import knowledge.db as db_mod
    import knowledge.seed_data as seed_mod

    test_engine = create_engine(settings.sqlalchemy_url(), pool_pre_ping=True)
    test_session_local = db_mod.sessionmaker(
        bind=test_engine, autoflush=False, expire_on_commit=False
    )
    monkeypatch.setattr(db_mod, "engine", test_engine)
    monkeypatch.setattr(db_mod, "SessionLocal", test_session_local)
    monkeypatch.setattr(seed_mod, "SessionLocal", test_session_local)

    wait_for_db(timeout_seconds=10.0)

    alembic_cfg = Config(str(SERVICE_ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(SERVICE_ROOT / "alembic"))
    command.upgrade(alembic_cfg, "head")

    seed_path = DATA_DIR / "organizer_synthetic_seed.json"
    report_out = tmp_path / "report.json"

    # Run twice to verify full idempotency on PostgreSQL.
    load_seed(seed_path, replace_source=False, with_embeddings=False, report_path=report_out)
    load_seed(seed_path, replace_source=False, with_embeddings=False, report_path=report_out)

    with Session(test_engine) as session:
        assert session.scalar(select(func.count()).select_from(Client)) == 10
        assert session.scalar(select(func.count()).select_from(Account)) == 18
        assert session.scalar(select(func.count()).select_from(Counterparty)) == 15
        assert session.scalar(select(func.count()).select_from(ClientCounterparty)) == 15
        assert session.scalar(select(func.count()).select_from(BankDocument)) == 30
        assert session.scalar(select(func.count()).select_from(Rule)) == 5

        exact = search_rules(
            session,
            SearchRulesRequest(
                command_id="cmd-pg-1",
                query="недостаточно средств",
                rule_id="POL-003",
                rule_version="v1",
            ),
        )
        assert len(exact.rules) == 1
        assert exact.rules[0].rule_id == "POL-003"

        lexical = search_rules(
            session,
            SearchRulesRequest(query="Почему не хватило денег на оплату?"),
        )
        assert lexical.rules and lexical.rules[0].rule_id == "POL-003"

        # If vector extension is enabled (pgvector/pgvector:pg17), test vector cast query path.
        has_vector = session.scalar(
            text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
        )
        if has_vector:
            from knowledge.embeddings import DIMENSIONS, MODEL_ID

            vec = [0.0] * DIMENSIONS
            vec[0] = 1.0
            pol_rule = session.get(Rule, ("POL-003", "1.0"))
            assert pol_rule is not None
            other = [0.0] * DIMENSIONS
            other[1] = 1.0
            for rule in session.scalars(select(Rule)):
                rule.embedding = vec if rule.rule_id == "POL-003" else other
                rule.embedding_model = MODEL_ID
            session.commit()

            monkeypatch.setattr("knowledge.search.embedding_enabled", lambda: True)
            monkeypatch.setattr(settings, "search_mode", "semantic")
            monkeypatch.setattr("knowledge.search.embed_text", lambda _text, *, query: vec)
            semantic = search_rules(
                session,
                SearchRulesRequest(query="семантический тест остатка"),
            )
            assert semantic.rules and semantic.rules[0].rule_id == "POL-003"
            pol_rule.embedding_model = "other-embedding-revision"
            session.commit()
            fallback = search_rules(
                session, SearchRulesRequest(query="Почему не хватило денег на оплату?")
            )
            assert fallback.rules and fallback.rules[0].rule_id == "POL-003"

    test_engine.dispose()
