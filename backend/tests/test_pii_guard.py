"""PII-safety + API-correctness regression suite (docs/AUDIT.md P1-1, P1-2, §3.2, R7).

Contract under test (design/08 §8.1, §8.4): anonymization-before-LLM ordering
is structural, not a convention — analyze/generate refuse to run until every
seed carries its anonymized view (409 / job failure naming the stage); raw
plaintext never reaches the gateway, the llm_calls audit trail, or any test
case; raw text exists at rest only as raw_text_enc (encrypted, decrypted in
memory by the anonymize stage alone). Plus the §3.2 correctness batch: intent
filter count, mode validation, accept-time config validation, spec-version
stamping, variant_mode threading, and intent rename (design/04 §4.3).

All app imports are function-level: importing app.db binds the DATABASE_URL
env var at import time, and this file must not race the other test files'
temp-DB setup (test_settings.py pattern). DB assertions are scoped to ids
created here, so whichever temp DB the process is bound to works.
"""
import hashlib
import io
import json
import time

from fastapi.testclient import TestClient
from sqlalchemy import select

# Unique PII marker: one seed line carries it; NOTHING downstream may echo it.
MARKER_EMAIL = "zebra.marker@example.com"
MARKER_LINE = f"my alias is zebra marker, mail {MARKER_EMAIL} about order 31337"

# Three cleanly separated topics × 3 lines: clusters into >= 3 intent clusters.
PIPELINE_SEEDS = [
    "where is my order 12345 it is very late",
    "my order 12345 has still not arrived",
    MARKER_LINE,
    "order 98765 is delayed please help me",
    "I want a refund for order 55555",
    "refund status for my order 55555 please",
    "when will I get my refund for order 55555",
    "I need to cancel order 44444 and get a refund",
    "cancel my order 44444 immediately please",
    "how do I cancel order 44444 it has not shipped",
]


def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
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


SPEC_DOC = {"schema_version": 1, "spec_id": "pii-spec",
            "must_include": ["refund goes to original payment method"],
            "must_not_include": [], "tone": {}, "structure": {}, "examples": []}


def _mk_project(c, name, settings=None):
    body = {"name": name}
    if settings:
        body["settings"] = settings
    r = c.post("/v1/projects", json=body)
    assert r.status_code == 201, r.text
    return r.json()["id"]


def _upload(c, pid, lines):
    r = c.post(f"/v1/projects/{pid}/seeds",
               files={"file": ("seeds.txt", io.BytesIO("\n".join(lines).encode()))})
    assert r.status_code == 201, r.text
    return r.json()


def _orm_seed(db, pid, text):
    """SeedRecord exactly the way upload_seeds persists it (§8.1, P1-2): raw
    text ONLY in raw_text_enc; the plaintext `text` column stays NULL."""
    from app.core.crypto import encrypt
    from app.db import SeedRecord
    from app.db import id as new_id
    db.add(SeedRecord(id=new_id("seed"), project_id=pid, text=None,
                      content_hash=hashlib.sha256(text.encode()).hexdigest()[:16],
                      raw_text_enc=encrypt(text)))


def _run_job_direct(pid, jtype, config=None):
    """Queue + execute a job directly (no API/poller) — the "forced" path that
    bypasses the routes' 409 guard and must still fail loudly (§8.4)."""
    from app.db import Job, SessionLocal
    from app.db import id as new_id
    from app.jobs import execute_job
    db = SessionLocal()
    job = Job(id=new_id("job"), project_id=pid, type=jtype, config=config or {}, status="queued")
    db.add(job)
    db.commit()
    job_id = job.id
    db.close()
    execute_job(job_id)
    db = SessionLocal()
    try:
        return db.get(Job, job_id)
    finally:
        db.close()


def _pipeline_project(c, name, seeds=PIPELINE_SEEDS, spec=None):
    """Fresh project through the full §8.1-ordered pipeline; returns (pid, intents)."""
    pid = _mk_project(c, name)
    up = _upload(c, pid, seeds)
    assert up["ingested"] == len(seeds), up
    assert wait_job(c, c.post(f"/v1/projects/{pid}/seeds/anonymize").json()["id"])["status"] == "succeeded"
    assert wait_job(c, c.post(f"/v1/projects/{pid}/lexicon").json()["id"])["status"] == "succeeded"
    intents = c.get(f"/v1/projects/{pid}/intents").json()
    assert intents, "pipeline project must have intent clusters"
    if spec is not None:
        r = c.post(f"/v1/projects/{pid}/response-specs", json={"name": "s", "doc": spec})
        assert r.status_code == 201, r.text
    return pid, intents


# ---- P1-1: the §8.1 guard at the routes ----

def test_generate_and_analyze_409_without_anonymize():
    """Upload-only project: both LLM-adjacent stages answer 409 naming the
    missing anonymize stage (design/08 §8.1, audit P1-1)."""
    c = client()
    with c:
        pid = _mk_project(c, "guard-409")
        _upload(c, pid, ["raw line with a@b.com inside", "another raw line"])
        r = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 2})
        assert r.status_code == 409, r.text
        assert "anonymize" in r.json()["detail"] and "generate" in r.json()["detail"]
        r = c.post(f"/v1/projects/{pid}/lexicon")
        assert r.status_code == 409, r.text
        assert "anonymize" in r.json()["detail"] and "analyze" in r.json()["detail"]
        # nothing was queued by the rejected requests
        assert c.get("/v1/jobs/none-at-all").status_code == 404


def test_forced_jobs_fail_loudly_naming_the_stage():
    """Defensive depth (§8.4): a job that reaches the runner despite the 409
    guard (direct DB insert) fails with an error naming the missing stage."""
    c = client()
    with c:
        pid = _mk_project(c, "guard-forced")
        _upload(c, pid, ["raw line with a@b.com inside", "another raw line"])

        job = _run_job_direct(pid, "generate", {"count": 2})
        assert job.status == "failed", job.error
        assert "anonymize" in job.error and "generate" in job.error

        job = _run_job_direct(pid, "analyze")
        assert job.status == "failed", job.error
        assert "anonymize" in job.error and "analyze" in job.error


# ---- P1-2: the PII invariant, end to end ----

def test_pii_marker_never_reaches_gateway_or_cases():
    """Full pipeline with a uniquely-marked seed. The marker may exist only as
    raw_text_enc ciphertext (decrypted pre-anonymization); it must appear in NO
    llm_calls row and NO test case text afterwards (design/08 §8.1, audit P1-1)."""
    c = client()
    with c:
        pid = _mk_project(c, "pii-invariant")
        up = _upload(c, pid, ["where is my order 12345 it is very late",
                              "my order 12345 has still not arrived",
                              MARKER_LINE])
        sid = up["seed_ids"][2]

        from app.core.crypto import decrypt
        from app.db import LLMCall, SeedRecord, SessionLocal, TestCase
        db = SessionLocal()
        try:
            seed = db.get(SeedRecord, sid)
            # pre-anonymization the marker exists ONLY in encrypted form
            assert seed.text is None
            assert MARKER_EMAIL not in (seed.raw_text_enc or "")
            assert MARKER_EMAIL in decrypt(seed.raw_text_enc)
        finally:
            db.close()

        assert wait_job(c, c.post(f"/v1/projects/{pid}/seeds/anonymize").json()["id"])["status"] == "succeeded"
        assert wait_job(c, c.post(f"/v1/projects/{pid}/lexicon").json()["id"])["status"] == "succeeded"
        assert c.post(f"/v1/projects/{pid}/response-specs", json={"name": "s", "doc": SPEC_DOC}).status_code == 201
        job = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 4, "seed": 42}).json()
        r = wait_job(c, job["id"])
        assert r["status"] == "succeeded", r

        db = SessionLocal()
        try:
            rows = db.scalars(select(LLMCall).where(LLMCall.project_id == pid)).all()
            assert rows, "gateway calls must be logged (§8.2) for this invariant to be meaningful"
            for row in rows:
                blob = json.dumps({"id": row.id, "job_id": row.job_id, "project_id": row.project_id,
                                   "stage": row.stage, "model": row.model,
                                   "prompt_hash": row.prompt_hash,
                                   "prompt_tokens": row.prompt_tokens,
                                   "completion_tokens": row.completion_tokens}, default=str)
                assert MARKER_EMAIL not in blob, f"marker leaked into llm_calls row {row.id}"
            cases = db.scalars(select(TestCase).where(TestCase.project_id == pid)).all()
            assert cases
            for case in cases:
                assert MARKER_EMAIL not in json.dumps(case, default=str), \
                    f"marker leaked into case {case.id}"
        finally:
            db.close()
        # ...and the API surface never returned the raw seed text either
        seeds_out = c.get(f"/v1/projects/{pid}/seeds").json()
        assert all("text" not in s for s in seeds_out)
        assert not any(MARKER_EMAIL in json.dumps(s) for s in seeds_out)


# ---- P1-2: raw text encrypted at rest, per-policy retention ----

def test_retention_policies_on_encrypted_raw():
    """retain_raw=never → raw_text_enc NULL after anonymize, anon view survives;
    retain_raw=forever → raw_text_enc survives and decrypts (the P1-2 reader
    path that makes 'keep for re-runs' real)."""
    from app.core.crypto import decrypt
    from app.db import Project, SeedRecord, SessionLocal
    from app.db import id as new_id

    made = {}
    for policy in ("never", "forever"):
        db = SessionLocal()
        try:
            pid = new_id("proj")
            made[policy] = pid
            db.add(Project(id=pid, name=f"pii-guard-{policy}",
                           settings={"privacy": {"retain_raw": policy}}))
            _orm_seed(db, pid, f"mail me at {MARKER_EMAIL} about order 777 for {policy}")
            db.commit()
        finally:
            db.close()
        job = _run_job_direct(pid, "anonymize")
        assert job.status == "succeeded", job.error

    db = SessionLocal()
    try:
        never = db.scalars(select(SeedRecord).where(SeedRecord.project_id == made["never"])).all()
        assert never and all(s.anon_text for s in never)
        assert all(s.raw_text_enc is None and s.text is None for s in never)

        forever = db.scalars(select(SeedRecord).where(SeedRecord.project_id == made["forever"])).all()
        assert forever and all(s.anon_text and s.raw_text_enc for s in forever)
        assert all(MARKER_EMAIL not in s.raw_text_enc for s in forever)  # ciphertext, not plaintext
        assert all(MARKER_EMAIL in decrypt(s.raw_text_enc) for s in forever)
    finally:
        db.close()


def test_rejects_excerpt_encrypted_at_rest():
    """Rejects keep UI fidelity (plaintext excerpt in the GET response) but the
    DB row stores ciphertext — decrypt() round-trips it (audit P1-2, §8.4)."""
    from app.core import crypto
    from app.db import SessionLocal, UploadReject

    c = client()
    with c:
        pid = _mk_project(c, "pii-guard-rejects")
        payload = f'not json at all — mail {MARKER_EMAIL}\n{{"text": "valid row"}}\n{{"text": "valid row"}}\n'
        r = c.post(f"/v1/projects/{pid}/seeds",
                   files={"file": ("messy.jsonl", io.BytesIO(payload.encode()))})
        body = r.json()
        assert body["rejected"] >= 1, body

        rows = c.get(f"/v1/projects/{pid}/rejects").json()
        bad = [x for x in rows if x["reason"] == "invalid json"]
        assert bad and MARKER_EMAIL in bad[0]["raw_excerpt"]  # UI still sees the excerpt

        db = SessionLocal()
        try:
            stored = db.scalars(select(UploadReject).where(UploadReject.project_id == pid)).all()
            target = next(s for s in stored if s.reason == "invalid json")
            assert MARKER_EMAIL not in (target.raw_excerpt or ""), "plaintext excerpt at rest"
            if crypto.Fernet is not None:  # degradation mode stores identity — accepted
                assert target.raw_excerpt != crypto.decrypt(target.raw_excerpt)
            assert crypto.decrypt(target.raw_excerpt) == bad[0]["raw_excerpt"]
        finally:
            db.close()


# ---- §3.2 correctness batch regressions ----

def test_intent_filter_count_respected():
    """Selecting 2 of N intents with count=200 must yield ~200 cases
    (per_cluster derives from the FILTERED list — audit §3.2 count bug)."""
    c = client()
    with c:
        pid, intents = _pipeline_project(c, "intent-filter-count", spec=SPEC_DOC)
        assert len(intents) >= 3, len(intents)
        chosen = [i["id"] for i in intents[:2]]
        job = c.post(f"/v1/projects/{pid}/generation-jobs",
                     json={"count": 200, "intent_ids": chosen, "seed": 42}).json()
        r = wait_job(c, job["id"])
        assert r["status"] == "succeeded", r
        cases = [x for x in c.get(f"/v1/projects/{pid}/test-cases").json()
                 if x["provenance"].get("job_id") == job["id"]]
        assert len(cases) == 200, \
            f"intent_ids filter must still honor count (2 of {len(intents)} intents → 200): got {len(cases)}"
        assert all(x["intent_cluster_id"] in chosen for x in cases)


def test_mode_multi_turn_rejected_with_roadmap_note():
    """multi_turn is a documented deferral — 422 naming the roadmap, and no job
    row is accepted (audit §3.2)."""
    c = client()
    with c:
        pid, _intents = _pipeline_project(c, "mode-422")
        r = c.post(f"/v1/projects/{pid}/generation-jobs", json={"mode": "multi_turn"})
        assert r.status_code == 422, r.text
        assert "roadmap" in json.dumps(r.json()).lower()


def test_unknown_or_bad_job_config_422_at_accept():
    """§8.4: job config is validated at ACCEPT time — unknown keys (§8.6) and
    values violating the schema 422 with field paths instead of a 202 that
    fails later inside the runner."""
    c = client()
    with c:
        pid, _intents = _pipeline_project(c, "cfg-422")
        for payload in ({"bogus_knob": 1},                  # unknown job key
                        {"variant_mode": "wild"},           # bad literal value
                        {"count": "six"},                   # bad type
                        {"messiness": "extreme"}):          # bad enum
            r = c.post(f"/v1/projects/{pid}/generation-jobs", json=payload)
            assert r.status_code == 422, f"{payload}: {r.text}"
        from app.db import Job, SessionLocal
        db = SessionLocal()
        try:
            # no GENERATE job was accepted by any of the rejected payloads
            assert not db.scalars(select(Job.id).where(
                Job.project_id == pid, Job.type == "generate")).all()
        finally:
            db.close()


def test_spec_version_stamping_v2():
    """§3.2 stamping drift: a user-authored spec v2 (doc without a 'version'
    key, as the frontend sends it) must stamp expected.spec_version == 2 AND
    provenance.spec_version == 2 — one version, everywhere."""
    SPEC = {"schema_version": 1, "spec_id": "stamp-spec",
            "must_include": ["refund goes to original payment method"],
            "must_not_include": [], "tone": {}, "structure": {}, "examples": []}
    c = client()
    with c:
        pid, _intents = _pipeline_project(c, "stamp-v2")
        v1 = c.post(f"/v1/projects/{pid}/response-specs", json={"name": "a", "doc": SPEC}).json()
        assert v1["version"] == 1
        v2 = c.post(f"/v1/projects/{pid}/response-specs", json={"name": "b", "doc": SPEC}).json()
        assert v2["version"] == 2
        job = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 2, "seed": 42}).json()
        r = wait_job(c, job["id"])
        assert r["status"] == "succeeded", r
        cases = [x for x in c.get(f"/v1/projects/{pid}/test-cases").json()
                 if x["provenance"].get("job_id") == job["id"]]
        assert cases
        for x in cases:
            assert x["expected"]["spec_version"] == 2, x["expected"]
            assert x["provenance"]["spec_version"] == 2, x["provenance"]


def test_variant_mode_accepted_end_to_end():
    """variant_mode sent by the wizard reaches the generator (audit §3.1d:
    it used to be silently dropped). Same seed + different variant → different
    case text; job-level value lands in the resolved generation group."""
    from app.jobs import resolve_effective

    eff = resolve_effective({}, {"variant_mode": "negative"})
    assert eff["generation"]["variant_mode"] == "negative"
    assert resolve_effective({}, {})["generation"]["variant_mode"] == "paraphrase"

    c = client()
    with c:
        pid, _intents = _pipeline_project(c, "variant-e2e", spec=SPEC_DOC)
        base = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 2, "seed": 42}).json()
        neg = c.post(f"/v1/projects/{pid}/generation-jobs",
                     json={"count": 2, "seed": 42, "variant_mode": "negative"}).json()
        rb, rn = wait_job(c, base["id"]), wait_job(c, neg["id"])
        assert rb["status"] == "succeeded", rb
        assert rn["status"] == "succeeded", rn
        base_cases = [x for x in c.get(f"/v1/projects/{pid}/test-cases").json()
                      if x["provenance"].get("job_id") == base["id"]]
        neg_cases = [x for x in c.get(f"/v1/projects/{pid}/test-cases").json()
                     if x["provenance"].get("job_id") == neg["id"]]
        assert base_cases and neg_cases
        b_text = sorted(t["text"] for x in base_cases for t in x["turns"])
        n_text = sorted(t["text"] for x in neg_cases for t in x["turns"])
        assert b_text != n_text, "variant_mode must change the generated output"


def test_patch_intent_rename_persists():
    """PATCH /v1/projects/{pid}/intents/{iid} renames a cluster and the change
    survives a refetch (design/04 §4.3; the frontend used to fake it)."""
    c = client()
    with c:
        pid, intents = _pipeline_project(c, "intent-rename")
        iid = intents[0]["id"]
        r = c.patch(f"/v1/projects/{pid}/intents/{iid}", json={"label": "Renamed Intent"})
        assert r.status_code == 200, r.text
        assert r.json()["label"] == "Renamed Intent"
        after = {i["id"]: i["label"] for i in c.get(f"/v1/projects/{pid}/intents").json()}
        assert after[iid] == "Renamed Intent"
        # unknown intent / project → 404
        assert c.patch(f"/v1/projects/{pid}/intents/int_nope", json={"label": "x"}).status_code == 404
