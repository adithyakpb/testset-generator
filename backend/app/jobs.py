"""Job runner: a `jobs` table polled by a background asyncio task in-process.
No Celery/Redis. Job types: anonymize | analyze | generate.

Stage knobs flow through the §8.6 precedence chain (defaults <- project.settings
<- job config) via resolve_effective. Core-stage calls receive knobs only when
their current signatures accept them (the core modules are being upgraded
concurrently — see _accepted_kwargs), so settings can never crash a stage that
does not know a knob yet.

§8.1 stage ordering is structural, not a convention (audit P1-1): the analyze
and generate branches of run_job refuse (StageOrderError, §8.4 "fail loudly
naming the stage") unless every seed carries its anonymized view, and raw text
is only ever read from the encrypted raw_text_enc column, decrypted in memory
inside the anonymize branch (audit P1-2). analyze/generate read anon_text
strictly — there is no raw fallback.
"""
import asyncio
import inspect
import logging
import traceback

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .core import analyze, anonymize, crypto, generate, llm, transforms
from .db import IntentCluster, Job, LexiconTerm, LLMCall, Project, RegisterProfile, SeedRecord, SessionLocal, TestCase
from .db import id as new_id
from .settings_schema import ProjectSettings, migrate_legacy, resolve

log = logging.getLogger("jobs")

# Job-config keys that override a settings-group field (§8.6: job-level >
# project settings > defaults). A None value means "not specified".
_JOB_GROUP_KEYS = {"count": "generation", "messiness": "generation", "cmd": "generation",
                   "register": "generation", "use_llm": "generation", "variant_mode": "generation"}
_GROUPS = ("ingest", "anonymize", "analyze", "generation", "transform", "export", "privacy")


def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Keep only the kwargs `fn`'s signature accepts (plus **kwargs catch-alls).

    The core modules are being upgraded concurrently; knobs are passed only
    where supported so settings never crash a stage that lacks them yet.
    """
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return {}
    params = sig.parameters
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(kwargs)
    ok_kinds = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    return {k: v for k, v in kwargs.items() if k in params and params[k].kind in ok_kinds}


def resolve_effective(project_settings: dict, job_config: dict) -> dict:
    """Pure §8.6 precedence helper: defaults <- project.settings <- job config.

Returns the seven resolved settings groups plus job-only config keys (mode,
intent_ids, seed, ...) passed through untouched. Flat job keys
(count/messiness/cmd/register/use_llm) win over the project's generation
group; None means "not specified" and never overrides. `messiness` and
`use_llm` also write through to the transform group, since the pipeline
treats them as aliases of transform.preset / transform.use_llm. With no
job-level messiness, an explicit project transform.preset outranks a
project generation.messiness alias. Raises pydantic.ValidationError for
unknown project keys or job values that violate the schema (rejected, not
ignored, §8.6; jobs surface the failure loudly, §8.4).
"""
    ps = migrate_legacy(project_settings or {})
    jc = job_config or {}
    eff = resolve(ps)
    for key, group in _JOB_GROUP_KEYS.items():
        v = jc.get(key)
        if v is None:
            continue
        eff[group][key] = v
        if key == "messiness":
            eff["transform"]["preset"] = v
        elif key == "use_llm":
            eff["transform"]["use_llm"] = v
    if jc.get("messiness") is None and "preset" not in (ps.get("transform") or {}) \
            and "messiness" in (ps.get("generation") or {}):
        eff["transform"]["preset"] = eff["generation"]["messiness"]
    # validate the six groups so bad job-level values fail loudly (§8.4)
    ProjectSettings.model_validate({g: eff[g] for g in _GROUPS})
    out = {k: v for k, v in jc.items() if k not in _JOB_GROUP_KEYS}
    out.update({g: eff[g] for g in _GROUPS})
    return out


class StageOrderError(RuntimeError):
    """§8.1 stage-ordering violation: analyze/generate demanded before the
    project's anonymize stage completed. Raised by require_anonymized — the
    routes map it to HTTP 409, the runner lets it fail the job (§8.4)."""


def unanonymized_seed_count(db: Session, pid: str) -> int:
    """Seed rows still missing their anonymized view — the §8.1 structural
    guard's single source of truth (simplest robust check: anon_text non-null)."""
    return int(db.scalar(
        select(func.count()).select_from(SeedRecord).where(
            SeedRecord.project_id == pid, SeedRecord.anon_text.is_(None))) or 0)


def require_anonymized(db: Session, pid: str, stage: str) -> None:
    """§8.1 "anonymization-before-LLM ordering is structural, not a convention":
    analyze/generate cannot run until EVERY seed carries its anonymized view.
    Enforced for both stages — analyze-on-raw lifts real NER names into the
    lexicon that generate then injects into gateway prompts. Raises
    StageOrderError naming the missing stage (§8.4)."""
    n = unanonymized_seed_count(db, pid)
    if n:
        raise StageOrderError(
            f"anonymize stage incomplete: {n} seed record(s) have no anonymized view — "
            f"run the anonymize job before {stage} (design/08 §8.1)")


def run_analysis(db: Session, pid: str, knobs: dict | None = None) -> None:
    """Recompute lexicon, register profile, and intent clusters for a project.
    `knobs` is the resolved analyze settings group (§8.6); knobs the current
    analyze.* signatures do not accept are dropped defensively.

    Reads anon_text strictly (§8.1, audit P1-1): job paths are guarded by
    require_anonymized; direct callers (demo seed) must anonymize first."""
    knobs = knobs or {}
    seeds = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid)).all()
    texts = [s.anon_text for s in seeds]
    for t in db.scalars(select(LexiconTerm).where(LexiconTerm.project_id == pid)).all():
        db.delete(t)
    lex_kwargs = _accepted_kwargs(analyze.extract_lexicon, {k: v for k, v in {
        "min_term_freq": knobs.get("min_term_freq"),
        "ngram_range": knobs.get("ngram_range"),
        "top_k": knobs.get("top_k"),
        "embedding_backend": knobs.get("embedding_backend"),
    }.items() if v is not None})
    if "ngram_range" in lex_kwargs:
        lex_kwargs["ngram_range"] = tuple(lex_kwargs["ngram_range"])
    for lt in analyze.extract_lexicon(texts, **lex_kwargs):
        db.add(LexiconTerm(id=new_id("lex"), project_id=pid, **lt))
    profile = analyze.register_profile(texts)
    rp = db.get(RegisterProfile, pid) or RegisterProfile(project_id=pid)
    rp.stats = profile
    db.merge(rp)
    for c in db.scalars(select(IntentCluster).where(IntentCluster.project_id == pid)).all():
        db.delete(c)
    cluster_kwargs = _accepted_kwargs(analyze.cluster_intents, {k: v for k, v in {
        "min_cluster_size": knobs.get("min_cluster_size"),
        "max_clusters": knobs.get("max_clusters"),
        "embedding_backend": knobs.get("embedding_backend"),
    }.items() if v is not None})
    for c in analyze.cluster_intents(texts, [s.id for s in seeds], **cluster_kwargs):
        db.add(IntentCluster(id=new_id("int"), project_id=pid, **c))
    db.commit()


def run_job(db: Session, job: Job) -> None:
    job.status = "running"
    db.commit()
    pid = job.project_id
    cfg = job.config or {}
    seed_val = job.seed or 42
    project = db.get(Project, pid)
    eff = resolve_effective((project.settings if project else None) or {}, cfg)

    if job.type == "anonymize":
        seeds = db.scalars(select(SeedRecord).where(SeedRecord.project_id == pid)).all()
        job.progress_total = len(seeds)
        surrogates = anonymize._Surrogates()
        anon = eff["anonymize"]
        # §8.1 raw-text retention: "never" always purges; "until_curated" purges
        # once the project has at least one approved/human_revised test case
        # (curated enough to no longer need the raw view); "forever" keeps both.
        retention = eff["privacy"]["retain_raw"]
        curated = db.scalar(
            select(TestCase.id).where(
                TestCase.project_id == pid,
                TestCase.review_state.in_(("approved", "human_revised")),
            ).limit(1)
        ) is not None
        purge_raw = retention == "never" or (retention == "until_curated" and curated)
        # conversation-scope context (design §5.2, RESEARCH §2.5): sibling turns of
        # the same session feed Presidio's context-aware scoring; the regex path
        # ignores it. Bounded so one huge session can't blow up a detector call.
        # §8.1 (audit P1-2): the raw view exists ONLY as raw_text_enc (encrypted
        # at rest) — it is decrypted here, in memory, for detection and never
        # touches the plaintext `text` column again.
        for s in seeds:
            if not s.raw_text_enc and s.text:
                # legacy row written before the encrypted-at-rest contract:
                # lift the plaintext raw into raw_text_enc so retention
                # ("never"/"until_curated") applies uniformly on this run
                s.raw_text_enc = crypto.encrypt(s.text)
        raw_of = {s.id: crypto.decrypt(s.raw_text_enc or "") for s in seeds}
        by_session: dict[str, list[str]] = {}
        for s in seeds:
            raw = raw_of[s.id]
            if s.session_id and raw:
                by_session.setdefault(s.session_id, []).append(raw)
        accepts_context = "context" in inspect.signature(anonymize.detect_and_anonymize).parameters
        anon_kwargs = _accepted_kwargs(anonymize.detect_and_anonymize, {k: v for k, v in {
            "entity_types": anon.get("entity_types"),
            "allow_list": anon.get("allow_list"),
            "use_presidio": anon.get("use_presidio"),
            "confidence_threshold": anon.get("confidence_threshold"),
        }.items() if v is not None})
        for s in seeds:
            raw = raw_of[s.id]
            if not raw:
                # raw already purged (§8.1): the anonymized view is the retained
                # one; detection without the raw view would blank it
                job.progress_done += 1
                continue
            call_kwargs = dict(anon_kwargs)
            if accepts_context and s.session_id:
                siblings = [t for t in by_session[s.session_id] if t != raw][:8]
                if siblings:
                    call_kwargs["context"] = siblings
            text, spans = anonymize.detect_and_anonymize(raw, surrogates, **call_kwargs)
            s.anon_text = text
            s.pii_spans = spans
            if purge_raw:  # §8.1: drop raw (encrypted, plus any legacy plaintext copy)
                s.text = None
                s.raw_text_enc = None
            job.progress_done += 1
        db.commit()
        # persist surrogate mapping — designed provenance (design/03 §3.3);
        # write-only today, downstream readers are a documented deferral
        from .db import SurrogateMap
        db.add(SurrogateMap(id=new_id("sur"), project_id=pid, mapping=surrogates.mapping))

    elif job.type == "analyze":
        # §8.1 structural ordering (§8.4: fail loudly naming the stage)
        require_anonymized(db, pid, "analyze")
        job.progress_total = 3
        job.progress_done = 1
        db.commit()
        run_analysis(db, pid, eff["analyze"])
        job.progress_done = 3

    elif job.type == "generate":
        from .core.spec_compiler import compile_anchors
        from .db import ResponseSpec

        require_anonymized(db, pid, "generate")
        spec = db.scalar(select(ResponseSpec).where(ResponseSpec.project_id == pid).order_by(ResponseSpec.version.desc()))  # type: ignore
        if spec is None:
            raise RuntimeError("no response spec for project")
        lex = db.scalars(select(LexiconTerm).where(LexiconTerm.project_id == pid)).all()
        intents = db.scalars(select(IntentCluster).where(IntentCluster.project_id == pid)).all()
        if not intents:
            raise RuntimeError("run analyze job first (no intent clusters)")
        profile = (db.get(RegisterProfile, pid).stats if db.get(RegisterProfile, pid) else {})
        ctx = {
            "lexicon_terms": [{"term": t.term, "typo_forms": t.typo_forms} for t in lex],
            "register_profile": profile,
            "personas": generate.PERSONAS,
        }
        gen, tr = eff["generation"], eff["transform"]
        count = int(gen["count"])
        cmd = gen["cmd"]
        gen_kwargs = _accepted_kwargs(generate.generate_single_turn, {
            "use_llm": gen.get("use_llm"),
            "variant_mode": gen.get("variant_mode"),
        })
        gen_kwargs = {k: v for k, v in gen_kwargs.items() if v is not None}
        # llm_mode "off" (key-requiring provider, no key anywhere): force the
        # deterministic path — zero gateway calls, the degradation stays
        # visible in each case's provenance (§8.4).
        degraded = cfg.get("llm_mode") == "off"
        if degraded:
            gen_kwargs["use_llm"] = False
        # §3.2 count bug: per_cluster derives from the FILTERED list — selecting
        # 2 of 12 intents with count=200 must still yield ~200 cases, not 33.
        selected = [i for i in intents
                    if not eff.get("intent_ids") or i.id in eff["intent_ids"]]
        per_cluster = max(1, count // max(1, len(selected)))
        # §3.2 stamping drift: inject the ROW version into the doc copy so
        # prompts/expected.spec_version agree with provenance.spec_version.
        doc = {**spec.doc, "version": spec.version}
        cases = []
        for intent in selected:
            intent_d = {"id": intent.id, "label": intent.label, "top_terms": intent.top_terms, "exemplar_ids": intent.exemplar_ids}
            for c in generate.generate_single_turn(ctx, doc, intent_d, per_cluster, seed_val + len(cases),
                                                   cmd=cmd, register=gen["register"], **gen_kwargs):
                # §8.6: transform knobs ride the extensible params dict — job-level
                # messiness/use_llm already wrote through to tr via resolve_effective
                params = {
                    "preset": tr["preset"],
                    "cmd": c["cmd"],
                    "register": c["register"],
                    "use_llm": False if degraded else tr["use_llm"],
                    "language_pair": tr["language_pair"],
                    "cmd_tolerance": tr["cmd_tolerance"],
                    "strict_cmd": tr.get("strict_cmd", False),
                    "ops": tr["ops"],
                }
                noisy, trace = transforms.apply_chain(
                    c["turns"][0]["text"],
                    params,
                    chain_seed=c["seed"] ^ 0xBEEF,
                    lexicon_terms=ctx["lexicon_terms"],
                )
                c["turns"][0] = {"role": "user", "text": noisy, "clean": c["turns"][0]["text"]}
                c["transform_trace"] = trace
                c["provenance"] = {"seed_ids": c["seed_ids"], "job_id": job.id, "spec_version": spec.version,
                                   "chain_seed": c["seed"] ^ 0xBEEF, "anchors_used": len(compile_anchors(doc))}
                if degraded:  # §8.4: the deterministic degradation is visible on every case
                    c["provenance"]["llm_note"] = "deterministic path (no LLM key configured)"
                db.add(TestCase(id=new_id("tc"), project_id=pid, job_id=job.id, **{
                    k: c[k] for k in ("kind", "intent_cluster_id", "persona", "cmd", "turns", "expected", "transform_trace", "provenance")
                }))
                cases.append(c)
                job.progress_total = count
                job.progress_done = len(cases)
                db.commit()
                if len(cases) >= count:
                    break
            if len(cases) >= count:
                break
        job.progress_total = count
        job.progress_done = len(cases)
    else:
        raise ValueError(f"unknown job type: {job.type}")


def _rollup_usage(db: Session, job: Job) -> None:
    """§8.2: roll SUM(prompt_tokens), SUM(completion_tokens), COUNT(*) from
    llm_calls for this job onto the Job row (UI shows tokens/cost per job).
    llm_calls rows are committed by the gateway's own session, so the totals
    are visible regardless of the job's terminal status."""
    totals = db.execute(
        select(func.sum(LLMCall.prompt_tokens), func.sum(LLMCall.completion_tokens), func.count())
        .where(LLMCall.job_id == job.id)
    ).one()
    job.prompt_tokens = int(totals[0] or 0)
    job.completion_tokens = int(totals[1] or 0)
    job.llm_calls = int(totals[2] or 0)


def _llm_creds_for(cfg: dict) -> tuple[dict | None, str]:
    """BYOK credentials + the job's llm_mode (§ credentials flow, §8.4).

    "byok" — the job carries an encrypted user key: decrypt it here, in memory
    only (the plaintext never touches the DB again, the logs, or llm_calls).
    "server" — no user key, but the provider can serve on the server's own env
    key (mock/ollama need no key at all, so they are always "server").
    "off" — a key-requiring provider with no key anywhere: the caller must
    degrade to the deterministic path, visibly.
    """
    llm_cfg = cfg.get("llm") or {}
    if llm_cfg.get("api_key_enc"):
        return ({"api_key": crypto.decrypt(llm_cfg["api_key_enc"]),
                 "model": llm_cfg.get("model")}, "byok")
    return None, ("server" if llm.env_key_available() else "off")


def execute_job(job_id: str) -> None:
    db = SessionLocal()
    try:
        # §8.4: atomic claim — flip queued→running in one statement so two live
        # pollers can never both claim (and double-run) the same job. The plain
        # get-then-check raced: a leaked TestClient poller plus the real one ran
        # one job twice, duplicating every case (and every LLM call).
        claimed = db.execute(
            update(Job).where(Job.id == job_id, Job.status == "queued").values(status="running")
        )
        if claimed.rowcount == 0:
            return
        db.commit()
        job = db.get(Job, job_id)
        # BYOK creds (decrypted in memory only) + llm_mode stamped on the job
        # config so GET /jobs/{id} shows which path ran (§8.4: degradation is
        # visible, not silent).
        creds, llm_mode = _llm_creds_for(job.config or {})
        job.config = {**(job.config or {}), "llm_mode": llm_mode}
        # §8.2: every gateway call inside the job logs an llm_calls row
        # attributed to this job/project; BYOK creds ride the context (the key
        # is never persisted plaintext or logged).
        with llm.set_job_context(job.id, job.project_id, llm_creds=creds):
            try:
                run_job(db, job)
                job.status = "succeeded"
            except Exception as e:  # noqa: BLE001
                job.status = "failed"
                job.error = f"{e}\n{traceback.format_exc(limit=4)}"
                log.error("job %s failed: %s", job_id, e)
        _rollup_usage(db, job)  # succeeded or failed alike
        db.commit()
    finally:
        db.close()


async def poller(poll_interval: float = 1.0) -> None:
    """Background asyncio task polling the jobs table."""
    while True:
        try:
            db = SessionLocal()
            try:
                job = db.scalar(select(Job).where(Job.status == "queued").order_by(Job.created_at).limit(1))
                if job:
                    job_id = job.id
                else:
                    job_id = None
            finally:
                db.close()
            if job_id:
                await asyncio.to_thread(execute_job, job_id)
            else:
                await asyncio.sleep(poll_interval)
        except Exception:
            log.exception("poller error")
            await asyncio.sleep(2)
