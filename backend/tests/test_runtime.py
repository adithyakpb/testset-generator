"""Runtime wiring tests (design/08): §8.2 LLM gateway usage logging + job
rollup + the /jobs/{id} usage contract, §8.1 raw-text retention policies,
§8.4 upload-reject persistence, and crypto roundtrip/degradation.

All app imports are function-level: importing app.db binds the DATABASE_URL
env var at import time, and this file must not race the other files' temp-DB
setup. DB assertions are scoped to ids created here, so whichever temp DB the
process is bound to works.
"""
import hashlib
import io

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select


def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
    from app.main import app
    return TestClient(app).__enter__()  # enter ctx so startup (init_db; demo seed only if SEED_DEMO) runs


def wait_job(client, job_id, timeout=30):
    import time
    for _ in range(timeout * 10):
        r = client.get(f"/v1/jobs/{job_id}").json()
        if r["status"] in ("succeeded", "failed"):
            return r
        time.sleep(0.1)
    raise AssertionError("job timeout")


def _mk_project(c, name="runtime-test", settings=None):
    r = c.post("/v1/projects", json={"name": name, "settings": settings or {}})
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _orm_seed(db, pid, text):
    """SeedRecord the way upload_seeds persists it (§8.1, audit P1-2): raw text
    ONLY in raw_text_enc (encrypted); the plaintext `text` column stays NULL."""
    from app.core.crypto import encrypt
    from app.db import SeedRecord
    from app.db import id as new_id
    db.add(SeedRecord(id=new_id("seed"), project_id=pid, text=None,
                      content_hash=hashlib.sha256(text.encode()).hexdigest()[:16],
                      raw_text_enc=encrypt(text)))


def _run_anonymize(pid):
    """Queue + execute an anonymize job directly (no API/poller)."""
    from app.db import Job, SessionLocal
    from app.db import id as new_id
    from app.jobs import execute_job
    db = SessionLocal()
    job = Job(id=new_id("job"), project_id=pid, type="anonymize", status="queued")
    db.add(job)
    db.commit()
    job_id = job.id
    db.close()
    execute_job(job_id)
    return job_id


def _seed_row(pid, index=0):
    from app.db import SeedRecord, SessionLocal
    db = SessionLocal()
    try:
        row = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid)).all()[index]
        db.expunge(row)
        return row
    finally:
        db.close()


# ---- §8.2 LLM cost logging ----

def test_generate_job_logs_usage_rollup_and_api_contract():
    c = client()
    pid = _mk_project(c, "usage-e2e")
    r = c.post(f"/v1/projects/{pid}/seeds",
               files={"file": ("seeds.txt", io.BytesIO(b"where is my order 12345\nmy order 12345 is late\n"
                                                        b"refund status for order\nI want a refund for my order"))})
    assert r.json()["ingested"] == 4
    # §8.1 (audit P1-2): raw plaintext is never stored — only the encrypted form
    seed = _seed_row(pid)
    assert seed.raw_text_enc and seed.text is None
    assert "order 12345" not in seed.raw_text_enc

    spec = c.post(f"/v1/projects/{pid}/response-specs",
                  json={"name": "s", "doc": {"must_include": ["refund in 5 days"], "must_not_include": []}})
    assert spec.status_code == 201, spec.text
    assert wait_job(c, c.post(f"/v1/projects/{pid}/seeds/anonymize").json()["id"])["status"] == "succeeded"
    assert wait_job(c, c.post(f"/v1/projects/{pid}/lexicon").json()["id"])["status"] == "succeeded"

    job = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 4, "seed": 42}).json()
    r = wait_job(c, job["id"])
    assert r["status"] == "succeeded", r

    from app.core import llm
    from app.db import Job, LLMCall, SessionLocal
    db = SessionLocal()
    try:
        rows = db.scalars(select(LLMCall).where(LLMCall.job_id == job["id"])).all()
        assert rows, "gateway calls inside the job must log llm_calls rows (§8.2)"
        assert all(row.stage in ("draft_query", "expected", "grammar", "code_mix") for row in rows)
        assert all(row.model == llm._temp_state["model"] for row in rows)
        assert all(row.prompt_hash for row in rows)
        assert all(row.prompt_tokens > 0 for row in rows)  # mock len//4 estimates
        assert sum(row.completion_tokens for row in rows) > 0
        assert all(row.project_id == pid for row in rows)
        # rollup columns match the llm_calls rows
        j = db.get(Job, job["id"])
        assert j.prompt_tokens == sum(row.prompt_tokens for row in rows)
        assert j.completion_tokens == sum(row.completion_tokens for row in rows)
        assert j.llm_calls == len(rows)
        totals = {"prompt_tokens": j.prompt_tokens, "completion_tokens": j.completion_tokens,
                  "llm_calls": j.llm_calls}
    finally:
        db.close()
    # pinned frontend contract: exact usage keys on GET /v1/jobs/{id}
    api = c.get(f"/v1/jobs/{job['id']}").json()
    assert api["usage"] == totals


def test_gateway_failure_logs_zero_row(monkeypatch):
    import time

    from app.core import llm
    from app.core.llm import set_job_context
    from app.db import Job, LLMCall, Project, SessionLocal
    from app.db import id as new_id

    monkeypatch.setattr(time, "sleep", lambda s: None)  # skip retry backoff

    class Boom:
        def complete(self, system, user):
            raise RuntimeError("provider down")

    monkeypatch.setattr(llm, "get_provider", lambda: Boom())

    db = SessionLocal()
    try:
        pid = new_id("proj")
        db.add(Project(id=pid, name="failure-path"))
        db.commit()
        job = Job(id=new_id("job"), project_id=pid, type="generate", status="queued")
        db.add(job)
        db.commit()
        job_id = job.id
    finally:
        db.close()

    # no job context: logging still happens (job_id NULL) and never crashes the caller
    with pytest.raises(RuntimeError):
        llm.complete("You draft queries", "TERMS: return")

    raised = []
    with set_job_context(job_id, pid):
        try:
            llm.complete("You draft queries", "TERMS: return")
        except RuntimeError as e:
            raised.append(e)
    assert raised, "total provider failure must raise"

    db = SessionLocal()
    try:
        rows = db.scalars(select(LLMCall).where(LLMCall.job_id == job_id)).all()
        assert len(rows) == 1  # exactly one zero-token row for the failed call
        assert rows[0].prompt_tokens == 0 and rows[0].completion_tokens == 0
        assert rows[0].stage == "draft_query" and rows[0].project_id == pid
    finally:
        db.close()


# ---- §8.1 raw-text retention ----

def test_retention_never_blanks_raw_but_generation_survives():
    from app.core.demo import DEMO_SPEC
    from app.db import Job, Project, ResponseSpec, SessionLocal, TestCase
    from app.db import id as new_id
    from app.jobs import execute_job, run_analysis

    db = SessionLocal()
    try:
        pid = new_id("proj")
        db.add(Project(id=pid, name="retention-never", settings={"privacy": {"retain_raw": "never"}}))
        db.commit()
        _orm_seed(db, pid, "my email is a@b.com and my order 123 is late")
        db.commit()
    finally:
        db.close()

    _run_anonymize(pid)
    seed = _seed_row(pid)
    assert seed.anon_text  # anonymized view always retained (§8.1)
    assert "a@b.com" not in seed.anon_text
    assert seed.text is None and seed.raw_text_enc is None  # raw purged

    # purged seeds still generate (generate reads anon_text first)
    db = SessionLocal()
    try:
        run_analysis(db, pid, {})
        db.add(ResponseSpec(id=new_id("spec"), project_id=pid, name="s",
                            version=1, doc=DEMO_SPEC, is_active=True))
        job = Job(id=new_id("job"), project_id=pid, type="generate", status="queued")
        db.add(job)
        db.commit()
        job_id = job.id
    finally:
        db.close()
    execute_job(job_id)
    db = SessionLocal()
    try:
        assert db.get(Job, job_id).status == "succeeded"
        cases = db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()
        assert cases and all(case.turns[0]["text"] for case in cases)
    finally:
        db.close()


def test_retention_until_curated_purges_only_after_approval():
    from app.db import Project, SessionLocal, TestCase
    from app.db import id as new_id

    db = SessionLocal()
    try:
        pid = new_id("proj")
        db.add(Project(id=pid, name="retention-curated",
                       settings={"privacy": {"retain_raw": "until_curated"}}))
        db.commit()
        _orm_seed(db, pid, "call me at 9812345670 about order 777")
        db.commit()
    finally:
        db.close()

    _run_anonymize(pid)  # nothing approved yet: raw kept (encrypted)
    seed = _seed_row(pid)
    assert seed.text is None and seed.raw_text_enc and seed.anon_text

    db = SessionLocal()
    try:
        db.add(TestCase(id=new_id("tc"), project_id=pid, review_state="approved"))
        db.commit()
    finally:
        db.close()

    _run_anonymize(pid)  # an approval exists now: raw purged this run
    seed = _seed_row(pid)
    assert seed.text is None and seed.raw_text_enc is None
    assert seed.anon_text  # second run must not blank the retained anon view


def test_retention_forever_keeps_raw():
    from app.db import Project, SessionLocal
    from app.db import id as new_id

    db = SessionLocal()
    try:
        pid = new_id("proj")
        db.add(Project(id=pid, name="retention-forever",
                       settings={"privacy": {"retain_raw": "forever"}}))
        db.commit()
        _orm_seed(db, pid, "order 555 is late, please help")
        db.commit()
    finally:
        db.close()

    _run_anonymize(pid)
    seed = _seed_row(pid)
    assert seed.text is None and seed.raw_text_enc and seed.anon_text
    # §8.1 (audit P1-2): "forever" keeps the raw view encrypted-at-rest, and
    # decrypt() realizes the keep-for-reruns value (P1-2 reader path)
    from app.core.crypto import decrypt
    assert decrypt(seed.raw_text_enc) == "order 555 is late, please help"


# ---- §8.4 upload rejects ----

def test_rejects_persist_and_listing():
    c = client()
    pid = _mk_project(c, "rejects-test")
    payload = b'{"text": "hello there"}\n{"text": "hello there"}\nnot json\n{"text": ""}\n'
    r = c.post(f"/v1/projects/{pid}/seeds", files={"file": ("messy.jsonl", io.BytesIO(payload))})
    body = r.json()
    assert r.status_code == 201
    assert body["ingested"] == 1 and body["rejected"] == 3  # response shape unchanged
    assert body["seed_ids"] and len(body["rejects"]) == 3

    rows = c.get(f"/v1/projects/{pid}/rejects").json()
    assert len(rows) == 3
    assert all(set(row) == {"id", "source", "row_index", "reason", "raw_excerpt", "created_at"}
               for row in rows)
    assert all(row["source"] == "messy.jsonl" for row in rows)
    assert {row["reason"] for row in rows} == {"duplicate", "invalid json", "empty or too long"}
    assert all(row["raw_excerpt"] for row in rows if row["reason"] != "empty or too long")

    from app.db import SessionLocal, UploadReject
    db = SessionLocal()
    try:
        stored = db.scalars(select(UploadReject).where(UploadReject.project_id == pid)).all()
        assert len(stored) == 3
        assert all(row.source == "messy.jsonl" for row in stored)
    finally:
        db.close()


# ---- crypto (§8.1) ----

def test_crypto_roundtrip_and_degradation(monkeypatch):
    from cryptography.fernet import Fernet as RealFernet

    from app.core import crypto

    monkeypatch.setenv("SECRET_KEY", "unit-test-secret")
    raw = "my email is a@b.com, order 12345 is late"
    token = crypto.encrypt(raw)
    assert token != raw
    assert crypto.decrypt(token) == raw

    # missing cryptography: encryption skipped entirely, raw stored plainly
    monkeypatch.setattr(crypto, "Fernet", None)
    assert crypto.encrypt(raw) == raw
    assert crypto.decrypt(raw) == raw

    # a plaintext stored while cryptography was missing decrypts fine later
    monkeypatch.setattr(crypto, "Fernet", RealFernet)
    assert crypto.decrypt(raw) == raw  # legacy plaintext passes through, never raises

    # stale key: a value that is STRUCTURALLY a Fernet token but fails
    # authentication raises loudly — never silently served as "plaintext"
    # (audit: fail-open crypto was the highest-severity finding)
    monkeypatch.setenv("SECRET_KEY", "a-different-secret")
    with pytest.raises(crypto.CryptoError):
        crypto.decrypt(token)
    # ...while a non-token value (legacy plaintext) still passes through
    assert crypto.decrypt(raw) == raw


def test_assert_secure_config_production_gate(monkeypatch):
    """ENVIRONMENT=production refuses to boot on an unset/weak SECRET_KEY or a
    missing cryptography stack; every other environment is untouched."""
    from app.core import crypto

    monkeypatch.setenv("ENVIRONMENT", "production")
    monkeypatch.setenv("SECRET_KEY", "change-me-in-production")  # the compose placeholder
    with pytest.raises(RuntimeError, match="refusing to boot"):
        crypto.assert_secure_config()

    monkeypatch.setenv("SECRET_KEY", "a-real-long-random-secret-value")
    crypto.assert_secure_config()  # no raise: the gate is satisfied

    monkeypatch.delenv("SECRET_KEY")  # unset falls back to the dev constant
    with pytest.raises(RuntimeError, match="refusing to boot"):
        crypto.assert_secure_config()

    # non-production environments never gate (dev/CI convenience)
    monkeypatch.delenv("ENVIRONMENT")
    crypto.assert_secure_config()
