"""initial schema — full current model (design §3.2/§3.3)

Captures every table in app/db.py: projects, seed_records (incl. raw_text_enc),
surrogate_maps, lexicon_terms, intent_clusters, register_profile, response_specs,
jobs (with §8.2 token rollups), test_cases, testsets, llm_calls, upload_rejects.

Embedding columns are added conditionally (§3.3: vectors live on the rows that
need them): postgres + pgvector extension gets real `vector(256)` columns
(model2vec potion-base-8M dim) with HNSW indexes; everything else gets a
portable JSON stand-in (see app/core/vectors.py). SQLite normally never runs
this migration (create_all path), but it stays dialect-harmless for tests.

Revision ID: 0001
Revises: None
"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TS = sa.text("CURRENT_TIMESTAMP")


def _ensure_vector_extension(bind) -> bool:
    """True iff the `vector` extension is (or can be) loaded in this database."""
    if bind.dialect.name != "postgresql":
        return False
    try:
        bind.execute(sa.text("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception:  # noqa: BLE001,S110
        pass  # requires superuser in some setups; extension may be pre-installed
    return (
        bind.execute(sa.text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first()
        is not None
    )


def upgrade() -> None:
    bind = op.get_bind()

    op.create_table(
        "projects",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("settings", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=_TS, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "seed_records",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("text", sa.Text(), nullable=True),  # §8.1: NULL on ingest — raw lives only in raw_text_enc
        sa.Column("anon_text", sa.Text(), nullable=True),
        sa.Column("pii_spans", sa.JSON(), nullable=True),
        sa.Column("role", sa.String(), nullable=True),
        sa.Column("turn_index", sa.Integer(), nullable=True),
        sa.Column("session_id", sa.String(), nullable=True),
        sa.Column("meta", sa.JSON(), nullable=True),
        sa.Column("content_hash", sa.String(), nullable=False),  # dedup (§3.2)
        sa.Column("raw_text_enc", sa.Text(), nullable=True),  # §8.1 at-rest encryption
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_seed_records_content_hash", "seed_records", ["content_hash"])
    op.create_table(
        "surrogate_maps",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("mapping", sa.JSON(), nullable=True),  # real entity -> surrogate
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "lexicon_terms",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("term", sa.String(), nullable=False),
        sa.Column("freq", sa.Integer(), nullable=True),
        sa.Column("variants", sa.JSON(), nullable=True),
        sa.Column("typo_forms", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "intent_clusters",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=True),
        sa.Column("top_terms", sa.JSON(), nullable=True),
        sa.Column("exemplar_ids", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "register_profile",
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("stats", sa.JSON(), nullable=True),  # {language_pairs, cmi_index, default_cmd}
        sa.PrimaryKeyConstraint("project_id"),
    )
    op.create_table(
        "response_specs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=True),
        sa.Column("doc", sa.JSON(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("type", sa.String(), nullable=False),  # anonymize|analyze|generate
        sa.Column("config", sa.JSON(), nullable=True),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(), nullable=True),  # queued|running|succeeded|failed|partial
        sa.Column("progress_done", sa.Integer(), nullable=True),
        sa.Column("progress_total", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        # §8.2: rolled-up gateway usage per job
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("llm_calls", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=_TS, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "test_cases",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("job_id", sa.String(), sa.ForeignKey("jobs.id"), nullable=True),
        sa.Column("kind", sa.String(), nullable=True),  # single_turn|multi_turn
        sa.Column("intent_cluster_id", sa.String(), nullable=True),
        sa.Column("persona", sa.JSON(), nullable=True),
        sa.Column("cmd", sa.Float(), nullable=True),
        sa.Column("turns", sa.JSON(), nullable=True),  # [{role, text}]
        sa.Column("expected", sa.JSON(), nullable=True),  # {response, assertions, spec_version}
        sa.Column("transform_trace", sa.JSON(), nullable=True),
        sa.Column("review_state", sa.String(), nullable=True),  # draft|approved|rejected|human_revised
        sa.Column("provenance", sa.JSON(), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "testsets",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("case_ids", sa.JSON(), nullable=True),  # thin slice: case id list
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "llm_calls",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("job_id", sa.String(), sa.ForeignKey("jobs.id"), nullable=True),
        sa.Column("project_id", sa.String(), nullable=True),
        sa.Column("stage", sa.String(), nullable=False),  # draft_query|expected|grammar|code_mix
        sa.Column("model", sa.String(), nullable=False),
        sa.Column("prompt_hash", sa.String(), nullable=True),  # §8.2 reproducibility
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=_TS, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_table(
        "upload_rejects",
        sa.Column("id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), sa.ForeignKey("projects.id"), nullable=False),
        sa.Column("source", sa.String(), nullable=True),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("raw_excerpt", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=_TS, nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )

    # §3.3 embeddings: pgvector columns when available, portable JSON otherwise.
    if _ensure_vector_extension(bind):
        for table in ("lexicon_terms", "seed_records"):
            op.execute(f"ALTER TABLE {table} ADD COLUMN embedding vector(256)")
            try:  # HNSW needs pgvector >= 0.5; exact scan still works without it
                op.execute(
                    f"CREATE INDEX ix_{table}_embedding ON {table} "
                    "USING hnsw (embedding vector_l2_ops)"
                )
            except Exception:  # noqa: BLE001,S110
                pass
    else:
        for table in ("lexicon_terms", "seed_records"):
            op.execute(f"ALTER TABLE {table} ADD COLUMN embedding JSON")


def downgrade() -> None:
    bind = op.get_bind()
    for table in ("lexicon_terms", "seed_records"):
        if bind.dialect.name == "postgresql":
            op.execute(f"DROP INDEX IF EXISTS ix_{table}_embedding")
        op.execute(f"ALTER TABLE {table} DROP COLUMN embedding")
    op.drop_table("upload_rejects")
    op.drop_table("llm_calls")
    op.drop_table("testsets")
    op.drop_table("test_cases")
    op.drop_table("jobs")
    op.drop_table("response_specs")
    op.drop_table("register_profile")
    op.drop_table("intent_clusters")
    op.drop_table("lexicon_terms")
    op.drop_table("surrogate_maps")
    op.drop_index("ix_seed_records_content_hash", table_name="seed_records")
    op.drop_table("seed_records")
    op.drop_table("projects")
