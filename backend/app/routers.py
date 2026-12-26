"""API surface per design/04 (subset): projects, seeds, anonymize, lexicon,
intents (+PATCH rename), response-specs, generation-jobs, test-cases (+review),
testsets, exports (jsonl/csv/deepeval/promptfoo), jobs/{id}.

§8.1 guards (audit P1-1/P1-2): seeds/rejects endpoints never return or store
raw plaintext (encrypted at rest, decrypted on read only); the analyze and
generation routes answer 409 naming the missing stage until the project's
anonymize stage has covered every seed."""
import csv
import io
import json
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, UploadFile
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from .auth import require_api_key
from .core import exporters
from .core.crypto import decrypt, encrypt
from .core.demo import DEMO_PROJECT_NAME, build_demo_project
from .core.ingest import parse_upload
from .core.spec_compiler import validate_spec
from .db import (
    IntentCluster,
    Job,
    LexiconTerm,
    Project,
    RegisterProfile,
    ResponseSpec,
    SeedRecord,
    TestCase,
    Testset,
    UploadReject,
    get_db,
)
from .db import id as new_id
from .internal_jobs import maybe_enqueue
from .jobs import StageOrderError, require_anonymized, resolve_effective
from .settings_schema import deep_merge, migrate_legacy, resolve

# Router-level dependency: every /v1 route is gated by the optional static API
# key (app/auth.py — open when API_KEY is unset, 401 otherwise).
router = APIRouter(prefix="/v1", dependencies=[Depends(require_api_key)])


def _validation_detail(e: ValidationError) -> dict:
    """422 detail with field paths (§8.4: validation errors include field paths)."""
    return {"errors": [{"path": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
                       for err in e.errors()]}


def _job(db: Session, jtype: str, pid: str, config: dict, seed: int | None) -> Job:
    job = Job(id=new_id("job"), project_id=pid, type=jtype, config=config, seed=seed, status="queued")
    db.add(job)
    db.commit()
    return job


# ---- projects ----
class ProjectIn(BaseModel):
    name: str
    settings: dict = {}


@router.get("/projects")
def list_projects(db: Session = Depends(get_db)):
    return [{"id": p.id, "name": p.name, "settings": p.settings} for p in db.scalars(select(Project))]


@router.post("/projects", status_code=201)
def create_project(body: ProjectIn, db: Session = Depends(get_db)):
    try:
        resolve(body.settings)  # §8.6: settings validated on write; unknown keys rejected
    except ValidationError as e:
        raise HTTPException(422, detail=_validation_detail(e)) from e
    p = Project(id=new_id("proj"), name=body.name, settings=migrate_legacy(body.settings))
    db.add(p)
    db.commit()
    return {"id": p.id, "name": p.name}


@router.get("/projects/{pid}/settings")
def get_settings(pid: str, db: Session = Depends(get_db)):
    """Stored settings plus the fully resolved document (defaults <- stored, §8.6)."""
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "project not found")
    return {"project_id": pid, "settings": p.settings or {}, "resolved": resolve(p.settings)}


@router.put("/projects/{pid}/settings")
def put_settings(pid: str, body: dict, db: Session = Depends(get_db)):
    """Partial settings update: deep-merge the patch per group over the stored
    settings, validate the RESULT against ProjectSettings (§8.6: unknown keys
    rejected with 422 + field paths), persist the merged document."""
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "project not found")
    merged = deep_merge(migrate_legacy(p.settings), migrate_legacy(body))
    try:
        resolved = resolve(merged)
    except ValidationError as e:
        raise HTTPException(422, detail=_validation_detail(e)) from e
    p.settings = merged
    db.commit()
    return {"project_id": pid, "settings": merged, "resolved": resolved}


@router.get("/projects/{pid}")
def get_project(pid: str, db: Session = Depends(get_db)):
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404)
    return {"id": p.id, "name": p.name, "settings": p.settings}


# ---- one-click demo project ----
DEMO_CAP = 20  # spam damper threshold (see create_demo_project) — a cap, not security


class DemoProjectIn(BaseModel):
    """Optional body of POST /v1/demo-project — only the display name."""
    name: str = DEMO_PROJECT_NAME


@router.post("/demo-project", status_code=201)
def create_demo_project(body: DemoProjectIn | None = None, db: Session = Depends(get_db)):
    """One-click demo project (explore the full pipeline without uploading
    data): creates a NEW project — a fresh id, never the fixed boot demo id —
    pre-loaded with the synthetic Hinglish support seeds and the active demo
    response spec, loaded through the exact upload storage contract (§8.1:
    text=None, raw_text_enc=encrypt(raw), content_hash; the text is fabricated,
    so no PII risk, but it flows through the same encrypt path for
    consistency), then enqueues the anonymize job.

    Pinned response shape (201):
        {"id": "<proj_id>", "name": "<name>",
         "jobs": {"anonymize": "<job_id>", "analyze": null},
         "next": {"analyze_after": "anonymize"}}

    Sequencing (§8.1): the runner's require_anonymized guard FAILS an analyze
    job outright while any seed still lacks its anonymized view — it does not
    wait for the anonymize job to finish. Enqueueing analyze here would
    therefore race the poller (pickup order is created_at, second-granularity)
    and fail outright on any deployment with more than one worker. So this
    endpoint enqueues ONLY anonymize (jobs.analyze is null) and hands the
    sequencing to the UI: poll jobs.anonymize, then POST
    /v1/projects/{id}/lexicon to start analyze (the frontend's existing flow).
    `next` carries that hint machine-readably.

    Spam damper (a cheap cap for a no-auth single-tenant site — NOT security):
    429 once more than DEMO_CAP projects whose name starts with "Demo" exist.
    """
    n = db.scalar(select(func.count()).select_from(Project).where(Project.name.like("Demo%"))) or 0
    if n > DEMO_CAP:
        raise HTTPException(429, f"demo project cap reached ({n} Demo* projects already exist) "
                                 f"— delete old demo projects first")
    project = build_demo_project(db, (body or DemoProjectIn()).name)
    job = _job(db, "anonymize", project.id, {}, None)
    maybe_enqueue(job.id)
    return {"id": project.id, "name": project.name,
            "jobs": {"anonymize": job.id, "analyze": None},
            "next": {"analyze_after": "anonymize"}}


# ---- seeds ----
@router.get("/projects/{pid}/seeds")
def list_seeds(pid: str, db: Session = Depends(get_db)):
    """§8.1 (audit P1-1): raw text is never returned — the anonymized view
    (null before the anonymize stage) plus the PII span map."""
    rows = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid)).all()
    return [{"id": s.id, "anon_text": s.anon_text, "pii_spans": s.pii_spans} for s in rows]


@router.post("/projects/{pid}/seeds", status_code=201)
async def upload_seeds(pid: str, file: UploadFile, db: Session = Depends(get_db)):
    p = db.get(Project, pid)
    if not p:
        raise HTTPException(404, "project not found")
    data = await file.read()
    max_chars = resolve(p.settings)["ingest"]["max_record_chars"]
    records, rejects = parse_upload(file.filename or "upload.txt", data, max_record_chars=max_chars)
    out = []
    for r in records:
        # §8.1 (audit P1-2): raw text is stored ONLY encrypted (raw_text_enc) —
        # the plaintext `text` column stays NULL for the row's whole life; the
        # anonymize job decrypts in memory and applies the retention policy.
        s = SeedRecord(id=new_id("seed"), project_id=pid, text=None,
                       raw_text_enc=encrypt(r["text"]), content_hash=r["content_hash"],
                       role=r["role"], turn_index=r["turn_index"],
                       session_id=r["session_id"], meta=r["meta"])
        db.add(s)
        out.append(s.id)
    # §8.4: rejects are persisted per project, never silently dropped — the
    # response shape is unchanged; rows are viewable via GET /projects/{pid}/rejects.
    # §8.1: the excerpt is encrypted at rest (decrypted only on read).
    source = file.filename or "upload.txt"
    for r in rejects:
        db.add(UploadReject(id=new_id("rej"), project_id=pid, source=source,
                            row_index=r["row_index"], reason=r["reason"],
                            raw_excerpt=encrypt(r.get("raw_excerpt", ""))))
    db.commit()
    return {"ingested": len(out), "rejected": len(rejects), "seed_ids": out, "rejects": rejects}


@router.get("/projects/{pid}/rejects")
def list_rejects(pid: str, db: Session = Depends(get_db)):
    """Persisted upload rejects (§8.4): malformed/duplicate rows with per-row
    reasons, viewable and re-exportable from the UI; excerpts decrypt for the
    response only — at rest they are encrypted (§8.1)."""
    return [{"id": r.id, "source": r.source, "row_index": r.row_index, "reason": r.reason,
             "raw_excerpt": decrypt(r.raw_excerpt or ""), "created_at": r.created_at}
            for r in db.scalars(select(UploadReject).where(UploadReject.project_id == pid))]


def _409_unless_anonymized(db: Session, pid: str, stage: str) -> None:
    """§8.1 structural stage ordering (audit P1-1): 409 naming the missing
    stage until every seed carries its anonymized view."""
    try:
        require_anonymized(db, pid, stage)
    except StageOrderError as e:
        raise HTTPException(409, detail=str(e)) from e


@router.post("/projects/{pid}/seeds/anonymize")
def anonymize_seeds(pid: str, db: Session = Depends(get_db)):
    job = _job(db, "anonymize", pid, {}, None)
    maybe_enqueue(job.id)
    return {"id": job.id, "status": job.status}


# ---- lexicon / register / intents ----
@router.get("/projects/{pid}/lexicon")
def get_lexicon(pid: str, db: Session = Depends(get_db)):
    return [{"id": t.id, "term": t.term, "freq": t.freq, "variants": t.variants, "typo_forms": t.typo_forms}
            for t in db.scalars(select(LexiconTerm).where(LexiconTerm.project_id == pid))]


@router.post("/projects/{pid}/lexicon")
def extract_lexicon(pid: str, db: Session = Depends(get_db)):
    _409_unless_anonymized(db, pid, "analyze")
    job = _job(db, "analyze", pid, {}, None)
    maybe_enqueue(job.id)
    return {"id": job.id, "status": job.status}


@router.get("/projects/{pid}/intents")
def get_intents(pid: str, db: Session = Depends(get_db)):
    return [{"id": c.id, "label": c.label, "size": c.size, "top_terms": c.top_terms, "exemplar_ids": c.exemplar_ids}
            for c in db.scalars(select(IntentCluster).where(IntentCluster.project_id == pid))]


class IntentRenameIn(BaseModel):
    label: str


@router.patch("/projects/{pid}/intents/{iid}")
def rename_intent(pid: str, iid: str, body: IntentRenameIn, db: Session = Depends(get_db)):
    """Intent rename (design/04 §4.3): persists the label on the cluster row.
    The next analyze job rebuilds clusters from data and resets labels."""
    c = db.get(IntentCluster, iid)
    if not c or c.project_id != pid:
        raise HTTPException(404, "intent not found")
    c.label = body.label
    db.commit()
    return {"id": c.id, "label": c.label, "size": c.size, "top_terms": c.top_terms, "exemplar_ids": c.exemplar_ids}


@router.get("/projects/{pid}/register")
def get_register(pid: str, db: Session = Depends(get_db)):
    rp = db.get(RegisterProfile, pid)
    return rp.stats if rp else {}


# ---- response specs ----
class SpecIn(BaseModel):
    name: str = "default"
    doc: dict


@router.get("/projects/{pid}/response-specs")
def list_specs(pid: str, db: Session = Depends(get_db)):
    return [{"id": s.id, "name": s.name, "version": s.version, "is_active": s.is_active, "doc": s.doc}
            for s in db.scalars(select(ResponseSpec).where(ResponseSpec.project_id == pid))]


@router.post("/projects/{pid}/response-specs", status_code=201)
def create_spec(pid: str, body: SpecIn, db: Session = Depends(get_db)):
    errors, warnings = validate_spec(body.doc)
    if errors:
        raise HTTPException(422, detail={"errors": errors, "warnings": warnings})
    last = db.scalar(select(ResponseSpec).where(ResponseSpec.project_id == pid).order_by(ResponseSpec.version.desc()))  # type: ignore
    if last:  # versions on save: deactivate old
        last.is_active = False
    s = ResponseSpec(id=new_id("spec"), project_id=pid, name=body.name,
                     version=(last.version + 1 if last else 1), doc=body.doc, is_active=True)
    db.add(s)
    db.commit()
    return {"id": s.id, "version": s.version, "warnings": warnings}


# ---- generation jobs ----
class LLMCredsIn(BaseModel):
    """BYOK (bring-your-own-key) credentials, scoped to this one job. The
    plaintext key exists only inside this request — the router persists ONLY
    api_key_enc (Fernet token via core.crypto); it is never stored plaintext,
    returned, or logged (§ at-rest contract)."""

    model_config = ConfigDict(extra="forbid")

    api_key: str = Field(min_length=20, description="User's provider API key (stored encrypted only).")
    model: str | None = None


class GenJobIn(BaseModel):
    """Job-level knobs are optional: unset keys fall back to project settings
    and then built-in defaults at run time (§8.6 precedence, jobs.resolve_effective).

    Unknown keys are rejected (§8.6), `mode` is limited to the implemented
    single-turn stage (multi_turn is a documented roadmap deferral), and the
    effective config is validated at ACCEPT time (§8.4: a 202 that would only
    fail later inside the runner is a silent failure surface)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["single_turn"] = "single_turn"
    count: int | None = None
    messiness: Literal["mild", "moderate", "heavy"] | None = None
    cmd: float | None = None
    register_name: str | None = Field(default=None, alias="register")
    intent_ids: list[str] | None = None
    use_llm: bool | None = None
    variant_mode: Literal["paraphrase", "edge_case", "negative"] | None = None
    seed: int = 42
    llm: LLMCredsIn | None = None

    @field_validator("mode", mode="before")
    @classmethod
    def _single_turn_only(cls, v):
        if v != "single_turn":
            raise ValueError("multi_turn is deferred to the roadmap (v1 #1) — only 'single_turn' is supported")
        return v


@router.post("/projects/{pid}/generation-jobs", status_code=202)
def create_generation_job(pid: str, body: GenJobIn, db: Session = Depends(get_db)):
    project = db.get(Project, pid)
    if not project:
        raise HTTPException(404, "project not found")
    cfg = {"mode": body.mode}
    for key in ("count", "messiness", "cmd", "register", "intent_ids", "use_llm", "variant_mode"):
        v = getattr(body, "register_name" if key == "register" else key)
        if v is not None:  # only explicit job-level keys go in; unset -> project/defaults
            cfg[key] = v
    if body.llm is not None:
        # BYOK (§ credentials flow): the plaintext key dies with this request —
        # only the Fernet token is stored, and llm_mode="byok" makes the path
        # visible on the job from accept time.
        cfg["llm"] = {"api_key_enc": encrypt(body.llm.api_key), "model": body.llm.model}
        cfg["llm_mode"] = "byok"
    # §8.4: validate the effective job config NOW — 422 with field paths
    # instead of accepting a 202 that fails inside the runner
    try:
        resolve_effective(project.settings or {}, cfg)
    except ValidationError as e:
        raise HTTPException(422, detail=_validation_detail(e)) from e
    # §8.1 structural ordering: generation requires the anonymize stage
    _409_unless_anonymized(db, pid, "generate")
    job = _job(db, "generate", pid, cfg, body.seed)
    maybe_enqueue(job.id)
    return {"id": job.id, "status": job.status}


@router.get("/jobs/{job_id}")
def job_status(job_id: str, db: Session = Depends(get_db)):
    """Job row plus `usage` — the §8.2 rolled-up gateway totals (pinned UI
    contract: exact keys prompt_tokens/completion_tokens/llm_calls)."""
    job = db.get(Job, job_id)
    if not job:
        raise HTTPException(404)
    return {"id": job.id, "type": job.type, "status": job.status,
            "progress": {"done": job.progress_done, "total": job.progress_total}, "error": job.error,
            "llm_mode": (job.config or {}).get("llm_mode"),
            "usage": {"prompt_tokens": job.prompt_tokens or 0,
                      "completion_tokens": job.completion_tokens or 0,
                      "llm_calls": job.llm_calls or 0}}


# ---- test cases ----
@router.get("/projects/{pid}/test-cases")
def list_cases(pid: str, review_state: str | None = None, db: Session = Depends(get_db)):
    q = select(TestCase).where(TestCase.project_id == pid)
    if review_state:
        q = q.where(TestCase.review_state == review_state)
    labels = {c.id: c.label for c in db.scalars(select(IntentCluster).where(IntentCluster.project_id == pid))}
    return [_case_out(c, labels.get(c.intent_cluster_id)) for c in db.scalars(q)]


def _case_out(c: TestCase, intent_label: str | None = None) -> dict:
    return {"id": c.id, "kind": c.kind, "intent_cluster_id": c.intent_cluster_id, "intent": intent_label,
            "persona": c.persona, "cmd": c.cmd, "turns": c.turns, "expected": c.expected,
            "transform_trace": c.transform_trace, "review_state": c.review_state, "provenance": c.provenance}


@router.get("/projects/{pid}/test-cases/{cid}")
def get_case(pid: str, cid: str, db: Session = Depends(get_db)):
    c = db.get(TestCase, cid)
    if not c or c.project_id != pid:
        raise HTTPException(404)
    label = None
    if c.intent_cluster_id:
        cluster = db.get(IntentCluster, c.intent_cluster_id)
        label = cluster.label if cluster else None
    return _case_out(c, label)


class TurnEdit(BaseModel):
    """One user-turn rewrite (§4.4 review edit); `turn` is 1-based."""

    turn: int = Field(default=1, ge=1)
    text: str


class ReviewEdits(BaseModel):
    """Typed review-edit payload (§3.2): malformed input is a 422 with field
    paths, never a 500 from `int(...)` on unvalidated data."""

    expected_response: str | None = None
    user_turns: list[TurnEdit] | None = None


class ReviewIn(BaseModel):
    decision: str  # approve | reject | edit
    edits: ReviewEdits | None = None
    reason: str | None = None


@router.post("/projects/{pid}/test-cases/{cid}/review")
def review_case(pid: str, cid: str, body: ReviewIn, db: Session = Depends(get_db)):
    c = db.get(TestCase, cid)
    if not c or c.project_id != pid:
        raise HTTPException(404)
    if body.decision == "approve":
        c.review_state = "approved"
    elif body.decision == "reject":
        c.review_state = "rejected"
    elif body.decision == "edit":
        c.review_state = "human_revised"
        if body.edits:
            if body.edits.expected_response is not None:
                c.expected = {**c.expected, "response": body.edits.expected_response}
            if body.edits.user_turns:
                for u in body.edits.user_turns:
                    if 0 <= u.turn - 1 < len(c.turns):
                        c.turns[u.turn - 1]["text"] = u.text
                # in-place JSON mutation is invisible to the SQLAlchemy change
                # tracker — without this the edit vanishes on reload
                flag_modified(c, "turns")
    else:
        raise HTTPException(422, "decision must be approve|reject|edit")
    c.provenance = {**c.provenance, "review_reason": body.reason}
    db.commit()
    return _case_out(c)


# ---- testsets + exports ----
class TestsetIn(BaseModel):
    name: str
    description: str = ""
    case_ids: list[str] = []


@router.post("/projects/{pid}/testsets", status_code=201)
def create_testset(pid: str, body: TestsetIn, db: Session = Depends(get_db)):
    t = Testset(id=new_id("ts"), project_id=pid, name=body.name, description=body.description, case_ids=body.case_ids)
    db.add(t)
    db.commit()
    return {"id": t.id, "name": t.name, "case_count": len(t.case_ids)}


@router.get("/projects/{pid}/testsets")
def list_testsets(pid: str, db: Session = Depends(get_db)):
    return [{"id": t.id, "name": t.name, "description": t.description, "case_ids": t.case_ids}
            for t in db.scalars(select(Testset).where(Testset.project_id == pid))]


@router.post("/projects/{pid}/testsets/{tid}/exports")
def export_testset(pid: str, tid: str, format: str = "jsonl", db: Session = Depends(get_db)):
    t = db.get(Testset, tid)
    if not t or t.project_id != pid:
        raise HTTPException(404)
    cases = [db.get(TestCase, cid) for cid in t.case_ids]
    cases = [c for c in cases if c]
    if format == "jsonl":
        lines = [json.dumps({**_case_out(c), "project_id": c.project_id}, default=str) for c in cases]
        return {"filename": f"{t.name}.jsonl", "content": "\n".join(lines), "media_type": "application/jsonl"}
    elif format == "csv":
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["id", "user_text", "expected_response", "review_state", "cmd", "intent"])
        for c in cases:
            w.writerow([c.id, c.turns[0]["text"] if c.turns else "", c.expected.get("response", ""),
                        c.review_state, c.cmd, c.intent_cluster_id])
        return {"filename": f"{t.name}.csv", "content": buf.getvalue(), "media_type": "text/csv"}
    elif format in exporters.SUPPORTED:  # deepeval | promptfoo (§8.5 Exporter registry)
        labels = {i.id: i.label for i in db.scalars(select(IntentCluster).where(IntentCluster.project_id == pid))}
        filename, content, media_type = exporters.export(
            [_case_out(c, labels.get(c.intent_cluster_id)) for c in cases], t.name, format)
        return {"filename": filename, "content": content, "media_type": media_type}
    raise HTTPException(422, "format must be jsonl|csv|deepeval|promptfoo")
