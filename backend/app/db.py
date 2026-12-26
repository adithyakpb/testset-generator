"""Database setup: SQLAlchemy engine/session + models. SQLite by default,
DATABASE_URL env swaps to Postgres later (pgvector skipped; embeddings as JSON)."""
import os
from pathlib import Path

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    event,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

DATABASE_URL = os.environ.get("DATABASE_URL", "sqlite:///./data/testset.db")
os.makedirs("data", exist_ok=True)

# Alembic assets live next to the app package so init_db() can find them from
# any cwd (design §2.4: migrations run on api startup).
_BACKEND_DIR = Path(__file__).resolve().parent.parent
_ALEMBIC_INI = _BACKEND_DIR / "alembic.ini"
_ALEMBIC_DIR = _BACKEND_DIR / "alembic"

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
if DATABASE_URL.startswith("sqlite"):
    # busy timeout (seconds): concurrent writer/reader threads (request threads +
    # the job-poller thread committing per case) WAIT for the write lock instead
    # of failing fast with "database is locked".
    connect_args["timeout"] = 30
engine = create_engine(DATABASE_URL, connect_args=connect_args)

if DATABASE_URL.startswith("sqlite"):
    @event.listens_for(engine, "connect")
    def _fk_on(dbapi_conn, _):
        dbapi_conn.execute("PRAGMA foreign_keys=ON")

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


class Base(DeclarativeBase):
    pass


def id(prefix: str) -> str:
    import uuid
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


class Project(Base):
    __tablename__ = "projects"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    settings = Column(JSON, default=dict)
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class SeedRecord(Base):
    __tablename__ = "seed_records"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    # §8.1 (audit P1-2): raw text is NEVER stored plaintext — ingest writes only
    # raw_text_enc (encrypted); `text` stays NULL for the row's whole life. The
    # anonymized view lives in anon_text and is the only working copy.
    text = Column(Text, nullable=True)           # legacy plaintext copies only; NULL on ingest
    anon_text = Column(Text, nullable=True)      # anonymized view
    pii_spans = Column(JSON, default=list)
    role = Column(String, nullable=True)
    turn_index = Column(Integer, nullable=True)
    session_id = Column(String, nullable=True)
    meta = Column(JSON, default=dict)
    content_hash = Column(String, index=True)
    raw_text_enc = Column(Text, nullable=True)   # encrypted raw (§8.1); NULL = purged / never kept
    # §3.3: embedding lives on the row. JSON portable default; postgres+pgvector
    # deployments get a real vector(256) column via the Alembic migration
    # (app/core/vectors.py handles either physical shape).
    embedding = Column(JSON, nullable=True)


class SurrogateMap(Base):
    __tablename__ = "surrogate_maps"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    mapping = Column(JSON, default=dict)   # real entity -> surrogate


class LexiconTerm(Base):
    __tablename__ = "lexicon_terms"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    term = Column(String, nullable=False)
    freq = Column(Integer, default=0)
    variants = Column(JSON, default=list)
    typo_forms = Column(JSON, default=list)
    # §3.3: same portable-JSON / pgvector split as SeedRecord.embedding.
    embedding = Column(JSON, nullable=True)


class IntentCluster(Base):
    __tablename__ = "intent_clusters"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    label = Column(String, nullable=False)
    size = Column(Integer, default=0)
    top_terms = Column(JSON, default=list)
    exemplar_ids = Column(JSON, default=list)


class RegisterProfile(Base):
    __tablename__ = "register_profile"
    project_id = Column(String, ForeignKey("projects.id"), primary_key=True)
    stats = Column(JSON, default=dict)  # {language_pairs, cmi_index, default_cmd}


class ResponseSpec(Base):
    __tablename__ = "response_specs"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    name = Column(String, nullable=False)
    version = Column(Integer, default=1)
    doc = Column(JSON, default=dict)
    is_active = Column(Boolean, default=True)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    type = Column(String, nullable=False)     # anonymize | analyze | generate
    config = Column(JSON, default=dict)
    seed = Column(Integer, nullable=True)
    status = Column(String, default="queued")  # queued|running|succeeded|failed|partial
    progress_done = Column(Integer, default=0)
    progress_total = Column(Integer, default=0)
    error = Column(Text, nullable=True)
    # §8.2: rolled-up gateway usage for this job (UI shows tokens per job)
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    llm_calls = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class TestCase(Base):
    __tablename__ = "test_cases"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    job_id = Column(String, ForeignKey("jobs.id"), nullable=True)
    kind = Column(String, default="single_turn")
    intent_cluster_id = Column(String, nullable=True)
    persona = Column(JSON, default=dict)
    cmd = Column(Float, default=0.0)
    turns = Column(JSON, default=list)            # [{role, text}]
    expected = Column(JSON, default=dict)         # {response, assertions, spec_version}
    transform_trace = Column(JSON, default=list)
    review_state = Column(String, default="draft")  # draft|approved|rejected|human_revised
    provenance = Column(JSON, default=dict)


class Testset(Base):
    __tablename__ = "testsets"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    name = Column(String, nullable=False)
    description = Column(Text, default="")
    case_ids = Column(JSON, default=list)   # thin slice: list of case ids instead of versions/join table


class LLMCall(Base):
    """One LLM gateway call (design §8.2) — the audit trail for tokens/cost.
    Callers never touch provider SDKs; the gateway appends a row per call."""
    __tablename__ = "llm_calls"
    id = Column(String, primary_key=True)
    job_id = Column(String, ForeignKey("jobs.id"), nullable=True)
    project_id = Column(String, nullable=True)
    stage = Column(String, nullable=False)        # draft_query | expected | grammar | code_mix
    model = Column(String, nullable=False)
    prompt_hash = Column(String, nullable=True)   # sha256 of canonical prompt+params (§8.2 reproducibility)
    prompt_tokens = Column(Integer, default=0)
    completion_tokens = Column(Integer, default=0)
    latency_ms = Column(Integer, default=0)
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


class UploadReject(Base):
    """Malformed/duplicate upload rows — never silently dropped (§8.4);
    viewable and re-exportable from the UI."""
    __tablename__ = "upload_rejects"
    id = Column(String, primary_key=True)
    project_id = Column(String, ForeignKey("projects.id"), nullable=False)
    source = Column(String, default="")           # filename the row came from
    row_index = Column(Integer, nullable=False)
    reason = Column(String, nullable=False)
    raw_excerpt = Column(Text, default="")  # §8.1: encrypted at rest; decrypted on read
    created_at = Column(DateTime, server_default=text("CURRENT_TIMESTAMP"))


def init_db() -> None:
    """Create/upgrade the schema at startup (design §2.4).

    Postgres deployments (production shape, §2.1) go through Alembic
    `upgrade head` so the migration history is recorded and the pgvector
    columns/indexes from 0001 get created (§3.3). SQLite dev/test runs skip
    Alembic entirely and build straight from the models with create_all —
    hermetic, no migration machinery, and the migration's postgres-flavored
    branch is never exercised. Both paths yield the equivalent current schema;
    once a deployment exists the migration is the source of truth.

    The DATABASE_URL env var is re-read here (rather than using the import-time
    constant) so tests can monkeypatch the target backend per case.
    """
    url = os.environ.get("DATABASE_URL", DATABASE_URL)
    if url.startswith("postgres"):
        from alembic.config import Config

        from alembic import command

        cfg = Config(str(_ALEMBIC_INI))
        cfg.set_main_option("script_location", str(_ALEMBIC_DIR))
        command.upgrade(cfg, "head")
    else:
        Base.metadata.create_all(engine)


def get_db():
    db: Session = SessionLocal()
    try:
        yield db
    finally:
        db.close()
