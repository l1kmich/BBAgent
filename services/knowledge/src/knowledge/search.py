import hashlib
import math
import re
from collections import Counter

from pgvector.sqlalchemy import Vector
from sqlalchemy import Text, case, cast, func, select, text
from sqlalchemy.orm import Session

from knowledge.config import settings
from knowledge.contracts import RuleFragment, SearchRulesRequest, SearchRulesResponse
from knowledge.embeddings import DIMENSIONS, MODEL_ID, embed_text, embedding_enabled
from knowledge.models import Rule

STOP_WORDS = {
    "а", "без", "быть", "в", "во", "для", "до", "если", "за", "и", "из", "или", "как", "когда",
    "на", "надо", "не", "но", "о", "об", "от", "по", "под", "при", "про", "с", "со", "так", "то",
    "у", "что", "это", "я", "вы", "мне", "могу", "можно", "почему", "правило", "сработало",
}


def tokens(value: str) -> list[str]:
    """Tokenize Russian/ASCII text and filter stop words."""
    return [
        word
        for word in re.findall(r"[a-zа-яё0-9-]+", value.casefold())
        if word not in STOP_WORDS
    ]


def text_hash(value: str) -> str:
    """Return deterministic SHA-256 hex digest of rule search text."""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _version_candidates(version: str) -> list[str]:
    cleaned = version.strip()
    candidates = [cleaned]
    if cleaned.lower().startswith("v") and cleaned[1:].isdigit():
        candidates.append(f"{int(cleaned[1:])}.0")
    elif re.fullmatch(r"\d+\.0", cleaned):
        candidates.append(f"v{cleaned.split('.', 1)[0]}")
    return candidates


def _fragment(rule: Rule, relevance: float | None) -> RuleFragment:
    return RuleFragment(
        rule_id=rule.rule_id,
        version=rule.version,
        title=rule.title,
        severity=rule.severity,
        explanation=rule.explanation,
        source_ref=rule.source_ref,
        source_version=rule.source_version,
        relevance=round(relevance, 4) if relevance is not None else None,
    )


def _rule_base():
    return select(Rule).where(Rule.approved.is_(True), Rule.status == "active")


def vector_ready(session: Session) -> bool:
    has_vector = session.scalar(
        text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")
    )
    if not has_vector:
        return False
    valid = case(
        (func.jsonb_typeof(Rule.embedding) == "array",
         func.jsonb_array_length(Rule.embedding) == DIMENSIONS),
        else_=False,
    )
    active = _rule_base().with_only_columns(Rule.rule_id)
    missing = active.where(Rule.embedding_model.is_distinct_from(MODEL_ID) | ~valid)
    return bool(session.scalar(select(active.exists() & ~missing.exists())))


def _semantic(session: Session, query: str, limit: int) -> list[tuple[Rule, float]] | None:
    if not embedding_enabled() or not vector_ready(session):
        return None
    query_vector = embed_text(query, query=True)
    if query_vector is None:
        return None
    distance = cast(cast(Rule.embedding, Text), Vector(DIMENSIONS)).cosine_distance(query_vector)
    rows = session.execute(
        _rule_base().add_columns(distance.label("distance"))
        .where(Rule.embedding_model == MODEL_ID)
        .order_by(distance, Rule.rule_id, Rule.version_seq.desc())
        .limit(limit)
    ).all()
    return [(rule, 1.0 - float(value)) for rule, value in rows
            if value is not None and math.isfinite(float(value))
            and 1.0 - float(value) >= settings.embedding_min_similarity]


def search_rules(session: Session, request: SearchRulesRequest) -> SearchRulesResponse:
    """Search approved active rules by exact ID/version, optional local embeddings, or keywords."""
    if request.rule_id:
        stmt = _rule_base().where(Rule.rule_id == request.rule_id.strip().upper())
        requested_version = request.requested_version
        if requested_version:
            stmt = stmt.where(Rule.version.in_(_version_candidates(requested_version)))
            rule = session.scalar(stmt.order_by((Rule.version == requested_version).desc(),
                                                Rule.version_seq.desc()).limit(1))
        else:
            rule = session.scalar(stmt.order_by(Rule.version_seq.desc()).limit(1))
        rules = [_fragment(rule, 1.0)] if rule else []
        reason = (
            None
            if rules
            else "RULE_VERSION_NOT_FOUND"
            if requested_version
            else "RULE_NOT_FOUND"
        )
        return SearchRulesResponse(
            command_id=request.command_id,
            correlation_id=request.correlation_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            rules=rules,
            reason=reason,
        )

    query = request.query.strip()
    if not query:
        return SearchRulesResponse(
            command_id=request.command_id,
            correlation_id=request.correlation_id,
            run_id=request.run_id,
            trace_id=request.trace_id,
            rules=[],
            reason="EMPTY_QUERY",
        )

    semantic = _semantic(session, query, 10) if settings.search_mode != "lexical" else None
    if settings.search_mode == "semantic" and semantic is not None:
        selected = semantic[:request.limit]
    else:
        lexical = _lexical(session, query)
        selected = (_hybrid(lexical, semantic) if semantic else lexical)[:request.limit]
    return SearchRulesResponse(
        command_id=request.command_id,
        correlation_id=request.correlation_id,
        run_id=request.run_id,
        trace_id=request.trace_id,
        rules=[_fragment(rule, score) for rule, score in selected],
        reason=None if selected else "NO_CONFIRMED_SOURCE",
    )


def _lexical(session: Session, query: str) -> list[tuple[Rule, float]]:
    query_terms = Counter(tokens(query))
    if not query_terms:
        return []
    candidates = session.scalars(
        _rule_base().order_by(Rule.rule_id, Rule.version_seq.desc()).limit(1000)
    ).all()
    scored_rules: list[tuple[Rule, float]] = []
    total_query_terms = sum(query_terms.values())
    for rule in candidates:
        rule_terms = Counter(tokens(f"{rule.search_text} {rule.title} {rule.explanation}"))
        overlap = sum(min(count, rule_terms[term]) for term, count in query_terms.items())
        score = overlap / total_query_terms
        if score >= 0.20:
            scored_rules.append((rule, score))
    scored_rules.sort(key=lambda pair: (-pair[1], pair[0].rule_id, -pair[0].version_seq))
    return scored_rules[:10]


def _hybrid(
    lexical: list[tuple[Rule, float]], semantic: list[tuple[Rule, float]]
) -> list[tuple[Rule, float]]:
    scores: dict[tuple[str, str], tuple[Rule, float]] = {}
    for ranking in (lexical, semantic):
        for rank, (rule, _) in enumerate(ranking, start=1):
            key = (rule.rule_id, rule.version)
            weight = 1 / (10 + rank)
            scores[key] = (rule, scores.get(key, (rule, 0.0))[1] + weight)
    return sorted(
        scores.values(), key=lambda pair: (-pair[1], pair[0].rule_id, -pair[0].version_seq)
    )
