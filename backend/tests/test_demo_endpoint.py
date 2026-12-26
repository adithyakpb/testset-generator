"""POST /v1/demo-project: one-click demo project (explore the full pipeline
without uploading data). Pins the UI contract and the §8.1 sequencing decision:

  201 {"id", "name",
       "jobs": {"anonymize": "<job_id>", "analyze": null},
       "next": {"analyze_after": "anonymize"}}

analyze is NOT auto-enqueued because the runner's require_anonymized guard
FAILS an early analyze job outright (jobs.py §8.1: it does not wait for the
anonymize job) — the UI chains analyze after the anonymize job succeeds.
Also pinned here: demo seeds flow through the exact upload storage contract
(§8.1: text=None, raw_text_enc=encrypt(raw), content_hash), the demo spec is
saved active + versioned, and the >20 Demo* projects spam damper answers 429
(a cap, not security). test_boot.py keeps covering the boot-side semantics of
seed_demo; a direct unit test here re-checks its idempotency after the
build_demo_project refactor.

All app imports are function-level and always AFTER client() (which sets
DATABASE_URL before app.db is first imported — test_settings.py pattern):
app.db binds the env var at import time and the whole pytest process shares
that one engine, so DB assertions are scoped to ids created here.
"""
import time

from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.core.demo import DEMO_SPEC, DEMO_TEXTS


def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
    os.environ.pop("SEED_DEMO", None)  # keep the boot demo out of the damper counts
    from app.main import app
    return TestClient(app)  # tests `with` this so startup runs AND the poller dies at exit


def wait_job(c, job_id, timeout=60):
    """Poll a job to completion; tolerate transient sqlite reader contention."""
    for _ in range(timeout * 5):
        try:
            r = c.get(f"/v1/jobs/{job_id}").json()
        except Exception as e:
            if "database is locked" not in str(e):
                raise
            time.sleep(0.2)
            continue
        if r["status"] in ("succeeded", "failed"):
            return r
        time.sleep(0.2)
    raise AssertionError("job timeout")


def _demo(c, name=None):
    r = c.post("/v1/demo-project", json={"name": name}) if name else c.post("/v1/demo-project")
    assert r.status_code == 201, r.text
    return r.json()


def test_demo_project_response_shape_and_storage_contract():
    """201 shape exactly as pinned; seeds stored via the upload contract (§8.1:
    text=None, encrypted raw, content_hash); the spec is active + versioned;
    and NO analyze job is auto-enqueued (the UI chains it — sequencing decision)."""
    c = client()
    with c:
        from app.core import crypto
        from app.db import Job, ResponseSpec, SeedRecord, SessionLocal

        body = _demo(c)  # no body at all -> the default demo name
        assert body["name"] == "Demo project"
        assert body["id"].startswith("proj_")
        assert body["jobs"]["anonymize"].startswith("job_")
        assert body["jobs"]["analyze"] is None
        assert body["next"] == {"analyze_after": "anonymize"}

        # every call creates a NEW project with a fresh id (not the boot demo's)
        other = _demo(c, "Second demo")
        assert other["id"] != body["id"] and other["name"] == "Second demo"

        pid = body["id"]
        marker = next(t for t in DEMO_TEXTS if "riya@gmail.com" in t)
        db = SessionLocal()
        try:
            seeds = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid)).all()
            assert len(seeds) == len(DEMO_TEXTS)
            decoded = []
            for s in seeds:
                # §8.1: the plaintext column stays NULL for the row's whole life
                assert s.text is None
                assert s.content_hash and s.raw_text_enc
                raw = crypto.decrypt(s.raw_text_enc)
                decoded.append(raw)
                if crypto.Fernet is not None:  # degradation mode stores identity (accepted)
                    assert marker not in s.raw_text_enc  # ciphertext at rest, not plaintext
            # the demo dataset round-trips: every DEMO_TEXTS line, exactly once
            assert sorted(decoded) == sorted(DEMO_TEXTS)
            assert marker in decoded  # the PII-looking line is present (and synthetic)

            specs = db.scalars(select(ResponseSpec).where(ResponseSpec.project_id == pid)).all()
            assert len(specs) == 1
            spec = specs[0]
            assert spec.is_active is True and spec.version == 1 and spec.doc == DEMO_SPEC

            # sequencing: the endpoint enqueued ONLY the anonymize job
            types = db.scalars(select(Job.type).where(Job.project_id == pid)).all()
            assert types == ["anonymize"]
        finally:
            db.close()


def test_demo_anonymize_runs_then_ui_chained_analyze_succeeds():
    """The enqueued anonymize job succeeds via the real poller and every seed
    gains its anonymized view; the UI-chained analyze (POST /lexicon — what
    the frontend does once anonymize succeeds) then succeeds too."""
    c = client()
    with c:
        body = _demo(c, "demo-flow")
        pid = body["id"]
        r = wait_job(c, body["jobs"]["anonymize"])
        assert r["status"] == "succeeded", r
        seeds = c.get(f"/v1/projects/{pid}/seeds").json()
        assert len(seeds) == len(DEMO_TEXTS)
        assert all(s["anon_text"] for s in seeds)
        # ...and with the §8.1 guard satisfied, the chained analyze succeeds
        r = wait_job(c, c.post(f"/v1/projects/{pid}/lexicon").json()["id"])
        assert r["status"] == "succeeded", r
        assert c.get(f"/v1/projects/{pid}/lexicon").json()
        assert c.get(f"/v1/projects/{pid}/intents").json()
        assert "cmi_index" in c.get(f"/v1/projects/{pid}/register").json()


def test_demo_spam_damper_caps_demo_projects():
    """Spam damper (not security): >20 Demo* projects -> 429 and nothing is
    created; normal project creation is untouched by the damper."""
    c = client()
    with c:
        from app.db import Project, SessionLocal
        from app.db import id as new_id
        from app.routers import DEMO_CAP

        def demo_count(db):
            return int(db.scalar(select(func.count()).select_from(Project)
                                 .where(Project.name.like("Demo%"))) or 0)

        db = SessionLocal()
        try:
            # top up to exactly the cap (earlier tests here already created some —
            # the damper counts every Demo* project in the DB, so count with the
            # same predicate it uses)
            for i in range(max(0, DEMO_CAP - demo_count(db))):
                db.add(Project(id=new_id("proj"), name=f"Demo filler {i}"))
            db.commit()
            assert demo_count(db) == DEMO_CAP

            # at the cap: still allowed (the check is strictly > DEMO_CAP)...
            _body = _demo(c, "Demo at the cap")
            assert demo_count(db) == DEMO_CAP + 1
            # ...one past the cap: 429, and nothing was created
            r = c.post("/v1/demo-project", json={"name": "Demo over the cap"})
            assert r.status_code == 429, r.text
            assert "demo" in r.json()["detail"].lower()
            assert demo_count(db) == DEMO_CAP + 1

            # normal project creation is not dampened
            assert c.post("/v1/projects", json={"name": "not a demo"}).status_code == 201
        finally:
            db.close()


def test_boot_seed_demo_refactor_keeps_idempotency_and_precompute():
    """seed_demo (boot, SEED_DEMO-gated) now delegates to build_demo_project:
    still idempotent by name, still precomputes the anonymize stage (§8.1
    ordering) so test_boot's semantics are unchanged by the refactor."""
    from app.core.demo import BOOT_DEMO_NAME, seed_demo

    c = client()  # binds the process-wide app.db engine to a fresh sqlite first
    with c:
        pass
    from app.db import Project, SeedRecord, SessionLocal

    db = SessionLocal()
    try:
        pid1 = seed_demo(db)
        pid2 = seed_demo(db)  # second call short-circuits on the existing name
        assert pid1 == pid2
        boots = db.scalars(select(Project).where(Project.name == BOOT_DEMO_NAME)).all()
        assert len(boots) == 1
        seeds = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid1)).all()
        assert len(seeds) == len(DEMO_TEXTS)
        assert all(s.anon_text for s in seeds)  # anonymize precomputed at boot
    finally:
        db.close()
