import asyncio
import logging
import os

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .core.demo import seed_demo
from .db import SessionLocal, init_db
from .jobs import poller
from .routers import router

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

app = FastAPI(title="testset-generator API", version="0.1.0")
# CORS_ORIGINS is a comma-separated allowlist (design 08 §8.1: locked to the served SPA
# origin); empty/unset falls back to open "*" for local dev only.
_cors_origins = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins or ["*"],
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


@app.on_event("startup")
async def startup() -> None:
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
    asyncio.create_task(poller())


@app.get("/health")
def health():
    """Liveness + DB-usability probe (the compose smoke test and self-hosters
    rely on this meaning something): a real `SELECT 1` inside a session.
    200 {"ok": true, "db": "up"} only when the DB answers; 503 with detail
    otherwise, so orchestrators can treat the container as unhealthy."""
    try:
        db = SessionLocal()
        try:
            db.execute(text("SELECT 1"))
        finally:
            db.close()
    except Exception as e:  # any failure at all means "not healthy" — deliberate
        return JSONResponse(status_code=503,
                            content={"ok": False, "db": "down", "detail": str(e)})
    return {"ok": True, "db": "up"}
