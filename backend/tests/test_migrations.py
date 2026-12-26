"""Migration + vector-backend tests (design §2.4 migrations on startup,
§3.3 embeddings on the rows that need them).

- alembic upgrade/downgrade round-trip against a scratch sqlite DB
- init_db() routes postgres DATABASE_URLs to Alembic, everything else to
  create_all (postgres branch verified with a mocked alembic.command.upgrade;
  no live postgres needed)
- vectors.py fallback correctness (JSON storage + python cosine nearest)
  on sqlite
"""
import os

import pytest
import sqlalchemy
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _alembic_cfg():
    from alembic.config import Config

    cfg = Config(os.path.join(BACKEND_DIR, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND_DIR, "alembic"))
    return cfg


def _inspector(url):
    return sqlalchemy.inspect(create_engine(url))


def test_migration_roundtrip_sqlite(tmp_path, monkeypatch):
    """upgrade head -> downgrade base -> upgrade head on a scratch sqlite DB."""
    url = f"sqlite:///{tmp_path}/mig.db"
    monkeypatch.setenv("DATABASE_URL", url)  # env.py prefers the env var (§8.6)
    cfg = _alembic_cfg()

    from alembic import command

    command.upgrade(cfg, "head")
    insp = _inspector(url)
    tables = set(insp.get_table_names())
    expected = {
        "projects", "seed_records", "surrogate_maps", "lexicon_terms",
        "intent_clusters", "register_profile", "response_specs", "jobs",
        "test_cases", "testsets", "llm_calls", "upload_rejects",
    }
    assert expected <= tables, f"missing tables: {expected - tables}"

    cols = {t: [c["name"] for c in insp.get_columns(t)] for t in expected}
    assert "embedding" in cols["lexicon_terms"]          # §3.3 (JSON fallback on sqlite)
    assert "embedding" in cols["seed_records"]
    assert "raw_text_enc" in cols["seed_records"]        # §8.1 encrypted-at-rest column
    assert {"prompt_tokens", "completion_tokens", "llm_calls"} <= set(cols["jobs"])  # §8.2 rollups
    assert cols["llm_calls"] == [
        "id", "job_id", "project_id", "stage", "model", "prompt_hash",
        "prompt_tokens", "completion_tokens", "latency_ms", "created_at",
    ]
    assert cols["upload_rejects"] == [
        "id", "project_id", "source", "row_index", "reason", "raw_excerpt", "created_at",
    ]
    assert "ix_seed_records_content_hash" in {i["name"] for i in insp.get_indexes("seed_records")}

    command.downgrade(cfg, "base")
    assert not (set(_inspector(url).get_table_names()) & expected)

    command.upgrade(cfg, "head")  # round-trip: base -> head is repeatable
    assert expected <= set(_inspector(url).get_table_names())


def test_init_db_postgres_uses_alembic(monkeypatch):
    """postgres DATABASE_URL -> alembic upgrade head, never create_all (§2.4)."""
    import alembic.command

    import app.db as appdb

    calls, create_all_calls = [], []
    monkeypatch.setattr(
        alembic.command, "upgrade", lambda cfg, rev: calls.append((cfg, rev))
    )
    monkeypatch.setattr(
        appdb.Base.metadata, "create_all", lambda *a, **k: create_all_calls.append(1)
    )
    monkeypatch.setenv("DATABASE_URL", "postgresql://u:p@localhost:5432/testset")

    appdb.init_db()

    assert len(calls) == 1
    cfg, rev = calls[0]
    assert rev == "head"
    assert os.path.basename(cfg.config_file_name or "") == "alembic.ini"
    assert os.path.isdir(cfg.get_main_option("script_location"))
    assert create_all_calls == []  # create_all must not run on the postgres path


def test_init_db_sqlite_uses_create_all(tmp_path, monkeypatch):
    """sqlite DATABASE_URL -> create_all on the app engine, alembic untouched."""
    import alembic.command

    import app.db as appdb

    upgrades, create_all_calls = [], []
    monkeypatch.setattr(alembic.command, "upgrade", lambda *a, **k: upgrades.append(1))
    _orig_create_all = appdb.Base.metadata.create_all

    def _spy_create_all(*a, **k):
        create_all_calls.append(1)
        return _orig_create_all(*a, **k)

    monkeypatch.setattr(appdb.Base.metadata, "create_all", _spy_create_all)
    eng = create_engine(f"sqlite:///{tmp_path}/dev.db")  # hermetic engine for create_all
    monkeypatch.setattr(appdb, "engine", eng)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/dev.db")

    appdb.init_db()

    assert create_all_calls == [1]
    assert upgrades == []
    assert "jobs" in sqlalchemy.inspect(eng).get_table_names()


def test_vectors_fallback_store_and_nearest(tmp_path):
    """Fallback path (sqlite): JSON storage + python-cosine nearest()."""
    from app.core import vectors
    from app.db import Base, LexiconTerm, Project, SeedRecord

    assert vectors.PGVECTOR_AVAILABLE  # installed in this venv; sqlite path still applies
    eng = create_engine(f"sqlite:///{tmp_path}/vec.db")
    Base.metadata.create_all(eng)
    assert vectors.backend_is_vector(eng) is False

    vecs = {"lt_a": [1.0, 0.0], "lt_b": [0.9, 0.1], "lt_c": [0.0, 1.0], "lt_d": [-1.0, 0.0]}
    with Session(eng) as db:
        db.add(Project(id="p1", name="t"))
        db.flush()
        for tid, v in vecs.items():
            t = LexiconTerm(id=tid, project_id="p1", term=tid)
            db.add(t)
            vectors.store_embedding(db, t, v)
        db.flush()

        hits = vectors.nearest(db, LexiconTerm, [1.0, 0.05], k=2)
        assert [o.id for o, _ in hits] == ["lt_a", "lt_b"]
        assert all(isinstance(d, float) for _, d in hits)
        # stored as a plain JSON list on fallback backends
        assert db.get(LexiconTerm, "lt_a").embedding == [1.0, 0.0]

        # k caps results; rows without embeddings are excluded
        no_vec = LexiconTerm(id="lt_plain", project_id="p1", term="plain")
        db.add(no_vec)
        db.flush()
        assert [o.id for o, _ in vectors.nearest(db, LexiconTerm, [1.0, 0.0], k=99)] == [
            "lt_a", "lt_b", "lt_c", "lt_d",
        ]

        # works for SeedRecord too (§3.3: embeddings live on both row types)
        sr = SeedRecord(id="s1", project_id="p1", text="x", content_hash="h")
        db.add(sr)
        vectors.store_embedding(db, sr, [0.0, 1.0])
        db.flush()
        assert [(o.id, d) for o, d in vectors.nearest(db, SeedRecord, [0.1, 1.0], k=3)] == [
            ("s1", pytest.approx(1.0 - 0.995037, abs=1e-5))
        ]


def test_vectors_flag_when_pgvector_missing(monkeypatch):
    """Capability flag mirrors anonymize.PRESIDIO_AVAILABLE: pgvector absent
    must disable the vector backend, not break imports."""
    from app.core import vectors

    monkeypatch.setattr(vectors, "PGVECTOR_AVAILABLE", False)
    assert vectors.backend_is_vector() is False  # sqlite app engine or not, never vector
