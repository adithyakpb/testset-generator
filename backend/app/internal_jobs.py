"""Cloud Run job execution without the in-process poller (GCP deployment path).

Two additive pieces, both inert unless explicitly configured:

1. POST /internal/jobs/{job_id}/run — mounted ONLY when
   ENABLE_INTERNAL_JOB_RUNNER=1. Cloud Tasks pushes an HTTP task here with an
   OIDC token minted for the invoker service account; the route verifies the
   token (google-auth, lazy import) against the service's own URL as audience,
   then runs the exact same execute_job path the in-process poller uses —
   no duplicated pipeline logic. Status/progress land in the `jobs` table
   exactly as today, so the frontend polling contract is unchanged.

2. maybe_enqueue() — called by routers after inserting a queued job row. When
   GOOGLE_CLOUD_PROJECT + CLOUD_RUN_SERVICE_URL + CLOUD_TASKS_INVOKER_SA are
   set, enqueues an HTTP task to the /internal/jobs/{id}/run endpoint (with
   OIDC auth); otherwise it is a no-op and the in-process poller picks the
   job up as before. Both paths coexist safely: jobs.execute_job claims the
   row with a single atomic UPDATE ... WHERE status='queued' (§8.4), so a
   poller and a pushed task racing on the same job can never both run it —
   the second claimer sees rowcount==0 and returns.

google-cloud-tasks / google-auth are imported lazily inside the functions so
docker-compose self-hosts never need them (they stay lean) — but they are in
pyproject dependencies, which are pure python.
"""
import logging
import os

from fastapi import APIRouter, Header, HTTPException
from sqlalchemy import asc, select

from .db import Job, SessionLocal
from .jobs import execute_job

log = logging.getLogger("internal-jobs")

router = APIRouter(prefix="/internal")


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in ("1", "true", "yes")


def _service_url() -> str:
    return (os.environ.get("CLOUD_RUN_SERVICE_URL") or "").rstrip("/")


def verify_oidc_token(authorization: str) -> None:
    """Verify a Bearer OIDC token minted by Cloud Tasks for this service.

Audience must equal the service URL (CLOUD_RUN_SERVICE_URL) — the same value
the enqueue path sets on the task. Any failure is a 401; we never fall back
to an unverified run.
"""
    from google.oauth2 import id_token as google_id_token
    from google.auth.transport import requests as google_requests

    audience = _service_url()
    if not audience or not authorization.startswith("Bearer "):
        raise HTTPException(401, "missing OIDC token")
    token = authorization.removeprefix("Bearer ").strip()
    try:
        google_id_token.verify_oauth2_token(token, google_requests.Request(), audience)
    except Exception as e:  # noqa: BLE001 — any verification failure rejects
        raise HTTPException(401, f"OIDC verification failed: {e}") from e


@router.post("/jobs/{job_id}/run", status_code=200)
def run_job(job_id: str, authorization: str = Header(default="")) -> dict:
    """Cloud Tasks push target: run one queued job and report its final status.

Verifies the GCP OIDC token (audience = service URL), confirms the job row
exists, then delegates to jobs.execute_job — whose atomic queued→running
claim makes double execution impossible even when the in-process poller is
also alive. Returns the final status so the Tasks response is inspectable.
"""
    verify_oidc_token(authorization)
    db = SessionLocal()
    try:
        if not db.get(Job, job_id):
            raise HTTPException(404, "job not found")
    finally:
        db.close()
    execute_job(job_id)  # atomic claim inside — safe vs. the poller (§8.4)
    db = SessionLocal()
    try:
        job = db.get(Job, job_id)
        return {"id": job_id, "status": job.status if job else "unknown"}
    finally:
        db.close()


@router.get("/jobs/queued")
def queued_ids() -> list[str]:
    """Diagnostic: ids of rows still queued (should drain to empty)."""
    db = SessionLocal()
    try:
        return list(db.scalars(select(Job.id).where(Job.status == "queued").order_by(asc(Job.created_at))))
    finally:
        db.close()


def maybe_enqueue(job_id: str) -> None:
    """Best-effort Cloud Tasks push for a just-created queued job.

No-op unless GOOGLE_CLOUD_PROJECT, CLOUD_RUN_SERVICE_URL and
CLOUD_TASKS_INVOKER_SA are all set (then the in-process poller handles the
job as today — the atomic claim makes both paths coexist). Enqueue failures
are logged, never raised: the poller fallback covers them.
"""
    if not (_truthy("GOOGLE_CLOUD_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT")):
        return
    project = os.environ.get("GOOGLE_CLOUD_PROJECT")
    url = _service_url()
    sa = os.environ.get("CLOUD_TASKS_INVOKER_SA")
    if not (project and url and sa):
        return
    if not _truthy("ENABLE_INTERNAL_JOB_RUNNER"):
        return  # push target not mounted; leave it to the poller
    try:
        from google.cloud import tasks_v2

        client = tasks_v2.CloudTasksClient()
        parent = client.queue_path(
            project, os.environ.get("CLOUD_TASKS_LOCATION", "us-central1"),
            os.environ.get("CLOUD_TASKS_QUEUE", "jobs"))
        task = tasks_v2.Task(http_request=tasks_v2.HttpRequest(
            http_method=tasks_v2.HttpMethod.POST,
            url=f"{url}/internal/jobs/{job_id}/run",
            oidc_token=tasks_v2.OidcToken(service_account_email=sa, audience=url),
        ))
        client.create_task(parent=parent, task=task)
        log.info("enqueued Cloud Task for job %s", job_id)
    except Exception:  # noqa: BLE001 — poller fallback covers this
        log.exception("cloud tasks enqueue failed for job %s (poller fallback)", job_id)
