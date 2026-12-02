"""Index approved, active rules by embedding model revision."""

from alembic import op

revision = "0003_embedding_coverage"
down_revision = "0002_pgvector_optional"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute(
            "CREATE INDEX CONCURRENTLY IF NOT EXISTS ix_rules_active_embedding_model "
            "ON knowledge.rules (embedding_model) WHERE approved IS TRUE AND status = 'active'"
        )


def downgrade() -> None:
    with op.get_context().autocommit_block():
        op.execute("DROP INDEX CONCURRENTLY IF EXISTS knowledge.ix_rules_active_embedding_model")
