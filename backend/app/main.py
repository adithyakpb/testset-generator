import asyncio
import contextlib
import logging
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .core.crypto import assert_secure_config
from .core.demo import seed_demo
from .db import SessionLocal, init_db
from .jobs import poller
from .routers import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
log = logging.getLogger("api")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # Fail-loud startup gates (audit: silent crypto degradation): a production
    # boot with an unset/weak SECRET_KEY or a missing cryptography stack must
    # refuse to start rather than store raw PII in the open.
    assert_secure_config()
    if not _cors_origins():
        log.warning("CORS_ORIGINS is unset — allowing all origins (dev convenience; "
                    "set an explicit allowlist for anything internet-facing)")
    # Ordering (design §2.4): the schema must exist before anything touches the
    # DB — init_db first, then the opt-in demo seed, then the poller task.
    init_db()
    if _demo_seed_enabled():
        # Synchronous here is acceptable because seeding only happens when an
        # operator explicitly sets SEED_DEMO: seed_demo precomputes the
        # anonymize+analyze stages so a demo boot can generate immediately.
        # Measured cost ~3.6s with the optional nlp extras installed (model2vec
        # loads cached models); the pure-python fallback path is faster. An
        # unseeded boot (the default) opens no session here at all.
        db = SessionLocal()
        try:
            seed_demo(db)
        finally:
            db.close()
    # Retained reference: a bare create_task() result can be garbage-collected
    # mid-flight (asyncio docs); app.state keeps the task alive for the process
    # lifetime and cancels it cleanly on shutdown.
    _app.state.poller_task = asyncio.create_task(poller())
    yield
    _app.state.poller_task.cancel()
    with contextlib.suppress(BaseException):  # shutdown is best-effort: cancellation noise must never mask the exit
        await _app.state.poller_task


app = FastAPI(title="testset-generator API", version="0.1.0", lifespan=lifespan)


def _cors_origins() -> list[str]:
    """CORS_ORIGINS is a comma-separated allowlist (design 08 §8.1: locked to
    the served SPA origin); empty/unset falls back to open "*" for local dev
    only (the startup warning in lifespan makes that fallback visible)."""
    return [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]


app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins() or ["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(router)
# GCP deployment path (deploy/google/): the Cloud Tasks push target, mounted
# only when explicitly enabled — docker-compose self-hosts never see it.
if os.environ.get("ENABLE_INTERNAL_JOB_RUNNER", "").strip().lower() in ("1", "true", "yes"):
    from .internal_jobs import router as internal_router

    app.include_router(internal_router)


def _demo_seed_enabled() -> bool:
    """SEED_DEMO is opt-in ("1"/"true"/"yes"; default OFF): a real deployment boots
    with zero projects and creates its project via POST /v1/projects. The fabricated
    demo dataset exists only so a fresh dev/demo install has UI-ready data —
    single-project real deployments are the current shape and multi-tenant/auth
    work is a documented deferral (AUDIT §3.1b, roadmap §9.5 #8)."""
    return os.environ.get("SEED_DEMO", "").strip().lower() in ("1", "true", "yes")


@app.get("/health")
def health():
    """Liveness + DB-usability probe (the compose smoke test and self-hosters
    rely on this meaning something): a real `SELECT 1` inside a session.
    200 {"ok": true, "db": "up"} only when the DB answers; 503 otherwise.
    The failure detail is logged server-side, never returned: exception strings
    can carry the DB URL (credentials), and /health is unauthenticated."""
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
    except Exception:  # any failure at all means "not healthy" — deliberate
        log.exception("health probe: DB unreachable")
        return JSONResponse(status_code=503, content={"ok": False, "db": "down"})
    return {"ok": True, "db": "up"}
