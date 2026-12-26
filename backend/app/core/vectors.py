"""Vector storage/search abstraction (design 3.3: embeddings live on the rows
that need them -- lexicon terms and seed records -- not a separate store).

Two backends behind one API:

- postgres + pgvector: physical ``vector(256)`` columns and HNSW indexes are
  created by the initial Alembic migration; writes go through a text-cast
  UPDATE and search uses the native ``<->`` operator (index-accelerated).
- everything else (sqlite dev/tests, postgres without the extension):
  embeddings are plain JSON lists on the model column and search is
  brute-force cosine in Python. No pgvector dependency, same call sites.

Distances returned by nearest() are backend-native: L2 on pgvector, cosine
distance (1 - sim) on the fallback -- ranking order is comparable, absolute
values are not. Callers in analyze/jobs wire this in; nothing here touches
the pipeline (section 5 ownership split).
"""
from __future__ import annotations

import math

from sqlalchemy import text

try:  # optional dep; never required for sqlite/dev (mirrors PRESIDIO_AVAILABLE)
    from pgvector.sqlalchemy import Vector  # noqa: F401

    PGVECTOR_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    PGVECTOR_AVAILABLE = False

# model2vec potion-base-8M output dimension; matches migration 0001's vector(256)
EMBEDDING_DIM = 256


def _pg_literal(vec: list[float]) -> str:
    """Serialize a vector as pgvector's text literal, e.g. '[1.0,2.0]'."""
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"


def backend_is_vector(engine=None) -> bool:
    """True when the target database physically stores vector columns:
    postgres dialect + pgvector importable + ``vector`` extension installed
    (design 8.6: DATABASE_URL selects the backend)."""
    from ..db import engine as default_engine

    eng = engine or default_engine
    if not PGVECTOR_AVAILABLE or eng.dialect.name != "postgresql":
        return False
    try:
        with eng.connect() as conn:
            return (
                conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")).first()
                is not None
            )
    except Exception:  # noqa: BLE001
        return False


def store_embedding(db, obj, vec) -> None:
    """Persist ``vec`` on ``obj``'s embedding column (design 3.3).

    Fallback backends: set the JSON column directly (committed by the caller).
    pgvector backends: the physical column is vector(256), invisible to the
    JSON-typed model, so the row is flushed first and the value written via a
    cast UPDATE; the ORM attribute is expired so reads re-fetch the stored
    vector (pgvector's text output parses back as a JSON float list).
    """
    vals = [float(x) for x in vec]
    if backend_is_vector():
        db.flush()  # row must exist before the raw UPDATE
        # table name is a class-defined constant (never user input) — safe to
        # interpolate; the VALUE rides a bound parameter
        db.execute(
            text(f"UPDATE {obj.__tablename__} SET embedding = CAST(:v AS vector) WHERE id = :id"),
            {"v": _pg_literal(vals), "id": obj.id},
        )
        db.expire(obj, ["embedding"])
    else:
        obj.embedding = vals


def nearest(db, model, vec, k: int = 5) -> list:
    """Top-k rows of ``model`` closest to ``vec``, as [(obj, distance), ...]
    sorted nearest-first. pgvector uses ``<->`` (L2, index-accelerated); the
    fallback computes cosine distance over JSON embeddings in Python -- fine
    at dev scale, and swap-compatible since ranking order matches.

    Rows without an embedding are excluded; the fallback skips embeddings
    whose dimension differs from the query vector.
    """
    vals = [float(x) for x in vec]
    if backend_is_vector():
        rows = db.execute(
            text(
                f"SELECT id, embedding <-> CAST(:v AS vector) AS dist FROM {model.__tablename__} "
                "WHERE embedding IS NOT NULL ORDER BY dist LIMIT :k"
            ),
            {"v": _pg_literal(vals), "k": k},
        ).fetchall()
        dists = {r[0]: float(r[1]) for r in rows}
        objs = {o.id: o for o in db.query(model).filter(model.id.in_(dists)).all()}
        return [(objs[i], dists[i]) for i in dists if i in objs]

    def _cos_dist(a: list[float]) -> float:
        if len(a) != len(vals):
            return float("inf")  # incomparable dimension -- never ranks
        num = sum(x * y for x, y in zip(a, vals, strict=True))
        na = math.sqrt(sum(x * x for x in a))
        nv = math.sqrt(sum(y * y for y in vals))
        if na == 0.0 or nv == 0.0:
            return 1.0
        return 1.0 - num / (na * nv)

    scored = [(o, _cos_dist(o.embedding)) for o in db.query(model).all() if o.embedding]
    scored.sort(key=lambda t: t[1])
    return scored[:k]
