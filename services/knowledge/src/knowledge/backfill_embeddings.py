import json

from sqlalchemy import func, or_, select, update

from knowledge.db import SessionLocal
from knowledge.embeddings import MODEL_ID, embed_text
from knowledge.models import Rule
from knowledge.search import vector_ready


def backfill() -> dict:
    written = 0
    while True:
        with SessionLocal() as session:
            rows = session.execute(
                select(Rule.rule_id, Rule.version, Rule.text_hash, Rule.search_text)
                .where(
                    Rule.approved.is_(True),
                    Rule.status == "active",
                    or_(
                        Rule.embedding_model.is_distinct_from(MODEL_ID),
                        Rule.embedding.is_(None),
                    ),
                )
                .order_by(Rule.rule_id, Rule.version)
                .limit(25)
            ).all()
        if not rows:
            break
        for rule_id, version, digest, text in rows:
            vector = embed_text(text)
            if vector is None:
                raise ValueError("OpenRouter embedding unavailable")
            with SessionLocal.begin() as session:
                result = session.execute(
                    update(Rule)
                    .where(
                        Rule.rule_id == rule_id,
                        Rule.version == version,
                        Rule.text_hash == digest,
                        Rule.approved.is_(True),
                        Rule.status == "active",
                        Rule.embedding_model.is_distinct_from(MODEL_ID)
                        | Rule.embedding.is_(None),
                    )
                    .values(embedding=vector, embedding_model=MODEL_ID, updated_at=func.now())
                )
                written += result.rowcount
    with SessionLocal() as session:
        return {"model": MODEL_ID, "written": written, "ready": vector_ready(session)}


if __name__ == "__main__":
    report = backfill()
    print(json.dumps(report))
    if not report["ready"]:
        raise SystemExit(1)
