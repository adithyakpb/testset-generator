"""Cloudflare Container job runner: a thin HTTP shim over the existing backend
pipeline (backend/app/core/* — reused, not rewritten).

Containers cannot reach D1, so this runner is stateless w.r.t. project data:
- it RECEIVES everything a stage needs in the request payload (seed rows,
  lexicon state, spec doc, resolved-config inputs) — the Workflow step (TS)
  does the D1 reads/writes around each call;
- it RETURNS results + §8.2 usage rollups as JSON for the Workflow to persist.

Stage contract (POST /run):
  body: {job_id, project_id, stage: anonymize|analyze|generate_batch,
         config (job config), payload {...stage-specific}}

  anonymize      payload: {seeds: [{id, session_id, raw_enc, legacy_text}],
                          surrogate_mapping, curated}
                 → {results: [{id, anon_text, pii_spans, raw_enc|None}],
                    surrogate_mapping, prompt_tokens, completion_tokens, llm_calls}
                 (raw_enc is the re-encrypted raw after the legacy-lift, or
                  None when the retention policy purges it — §8.1)

  analyze        payload: {seeds: [{id, anon_text}]}
                 → {lexicon_terms, register_profile, intent_clusters,
                    prompt_tokens, completion_tokens, llm_calls}

  generate_batch payload: {spec_doc (with version), lexicon_terms,
                           register_profile, intent, count, base_seed,
                           llm_creds|None, degraded}
                 → {cases: [...], llm_rows: [...], prompt_tokens,
                    completion_tokens, llm_calls}

Run inside the container with WORKFLOW_AUTH_TOKEN set to require
`Authorization: Bearer <token>` on /run (mirrored by the TS PipelineContainer DO).
"""
import os

# Must precede any app.db import: the runner keeps its own throwaway sqlite for
# §8.2 llm_calls logging (the backend gateway writes rows there best-effort and
# we read the rollup back to the Workflow; D1 stays the source of truth).
os.environ.setdefault("DATABASE_URL", "sqlite:////tmp/runner.db")

from typing import Any

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel

TOKEN = os.environ.get("WORKFLOW_AUTH_TOKEN") or ""
TOKEN_ENV_DONE = bool(TOKEN)


def _webcrypto_decrypt(token: str) -> str | None:
    """Decrypt a WebCrypto token produced by the Worker's crypto.ts: base64 of
    JSON {"iv": <b64>, "ct": <b64>} — AES-256-GCM with the key derived as
    sha256(SECRET_KEY) (ct carries the appended 16-byte GCM tag, exactly the
    layout `cryptography`'s AESGCM expects). Returns None when the token is not
    this format or does not decrypt under the current key (Fernet tokens and
    stored-plain values then fall through to the backend's decrypt)."""
    import base64
    import hashlib
    import json

    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    secret = os.environ.get("SECRET_KEY") or ""
    if not secret:
        return None
    try:
        raw = base64.b64decode(token, validate=True)
        doc = json.loads(raw.decode("utf-8"))
        if not isinstance(doc, dict) or not isinstance(doc.get("iv"), str) or not isinstance(doc.get("ct"), str):
            return None
        key = hashlib.sha256(secret.encode()).digest()
        return AESGCM(key).decrypt(base64.b64decode(doc["iv"]), base64.b64decode(doc["ct"]), None).decode("utf-8")
    except Exception:
        return None


def _decrypt(token: str) -> str:
    """Worker- and backend-compatible decrypt: {iv,ct} tokens (written by the
    TS API) use AES-GCM; Fernet tokens / plaintext (backend era, legacy lift)
    go through app.core.crypto, which never raises (passthrough contract)."""
    if not token:
        return token
    plain = _webcrypto_decrypt(token)
    if plain is not None:
        return plain
    from app.core import crypto

    return crypto.decrypt(token)


def _check_token(authorization: str | None) -> None:
    if TOKEN_ENV_DONE and authorization != f"Bearer {TOKEN}":
        raise HTTPException(status_code=401, detail="unauthorized")


class RunRequest(BaseModel):
    job_id: str
    project_id: str
    stage: str
    config: dict[str, Any] = {}
    payload: dict[str, Any] = {}


app = FastAPI(title="testset-pipeline-runner")


@app.get("/health")
def health() -> dict[str, Any]:
    return {"ok": True, "stages": ["anonymize", "analyze", "generate_batch"]}


# --- stage implementations ---------------------------------------------------

def _resolve(project_settings: dict, job_config: dict) -> dict:
    """§8.6 precedence chain, straight from the backend (no re-implementation).
    The workflow sends both halves: project settings ride config.project_settings,
    the job's own config keys are the remainder."""
    from app.jobs import resolve_effective

    return resolve_effective(project_settings or {}, job_config or {})


def _split_config(req: "RunRequest") -> tuple[dict, dict]:
    cfg = dict(req.config or {})
    project_settings = cfg.pop("project_settings", None) or {}
    return project_settings, cfg


def _usage(job_id: str) -> dict[str, Any]:
    """§8.2 rollup: SUM/READ llm_calls rows this run's gateway logged into the
    runner-local sqlite. Returns totals plus the rows (the Workflow inserts
    them into D1 so the audit trail survives container churn)."""
    from sqlalchemy import func, select

    from app.db import LLMCall, SessionLocal

    with SessionLocal() as db:
        totals = db.execute(
            select(func.sum(LLMCall.prompt_tokens), func.sum(LLMCall.completion_tokens), func.count())
            .where(LLMCall.job_id == job_id)
        ).one()
        rows = db.scalars(select(LLMCall).where(LLMCall.job_id == job_id)).all()
        return {
            "prompt_tokens": int(totals[0] or 0),
            "completion_tokens": int(totals[1] or 0),
            "llm_calls": int(totals[2] or 0),
            "llm_rows": [
                {
                    "id": r.id,
                    "stage": r.stage,
                    "model": r.model,
                    "prompt_hash": r.prompt_hash,
                    "prompt_tokens": r.prompt_tokens,
                    "completion_tokens": r.completion_tokens,
                    "latency_ms": r.latency_ms,
                }
                for r in rows
            ],
        }


def _zero_usage() -> dict[str, Any]:
    return {"prompt_tokens": 0, "completion_tokens": 0, "llm_calls": 0, "llm_rows": []}


def run_anonymize(req: RunRequest) -> dict[str, Any]:
    """Port of jobs.py anonymize branch: detection + surrogate replacement with
    conversation-scope context, retention policy, legacy raw lift. Raw text is
    decrypted here in memory only (§8.1 audit P1-2)."""
    import inspect

    from app.core import anonymize, crypto
    from app.jobs import _accepted_kwargs

    payload = req.payload
    seeds = payload.get("seeds") or []
    project_settings, job_config = _split_config(req)
    eff = _resolve(project_settings, job_config)
    retention = eff["privacy"]["retain_raw"]
    purge_raw = retention == "never" or (retention == "until_curated" and bool(payload.get("curated")))

    surrogates = anonymize._Surrogates(dict(payload.get("surrogate_mapping") or {}))
    anon = eff["anonymize"]
    accepts_context = "context" in inspect.signature(anonymize.detect_and_anonymize).parameters
    anon_kwargs = _accepted_kwargs(anonymize.detect_and_anonymize, {k: v for k, v in {
        "entity_types": anon.get("entity_types"),
        "allow_list": anon.get("allow_list"),
        "use_presidio": anon.get("use_presidio"),
        "confidence_threshold": anon.get("confidence_threshold"),
    }.items() if v is not None})

    # decrypt in memory; legacy rows lift their plaintext into raw (re-encrypted
    # on the way out so the D1 raw_text_enc contract holds uniformly)
    raw_of: dict[str, str] = {}
    lifted: dict[str, str] = {}
    for s in seeds:
        raw_enc = s.get("raw_enc")
        if raw_enc:
            raw_of[s["id"]] = _decrypt(raw_enc)
        elif s.get("legacy_text"):
            raw_of[s["id"]] = s["legacy_text"]
            lifted[s["id"]] = crypto.encrypt(s["legacy_text"])

    by_session: dict[str, list[str]] = {}
    for s in seeds:
        raw = raw_of.get(s["id"], "")
        if s.get("session_id") and raw:
            by_session.setdefault(s["session_id"], []).append(raw)

    results = []
    for s in seeds:
        sid = s["id"]
        raw = raw_of.get(sid, "")
        if not raw:
            results.append({"id": sid, "anon_text": None, "pii_spans": [], "raw_enc": None})
            continue
        call_kwargs = dict(anon_kwargs)
        if accepts_context and s.get("session_id"):
            siblings = [t for t in by_session[s["session_id"]] if t != raw][:8]
            if siblings:
                call_kwargs["context"] = siblings
        text, spans = anonymize.detect_and_anonymize(raw, surrogates, **call_kwargs)
        results.append({
            "id": sid,
            "anon_text": text,
            "pii_spans": spans,
            # purge (§8.1) → None; else the (possibly newly lifted) encrypted raw
            "raw_enc": None if purge_raw else lifted.get(sid, s.get("raw_enc")),
        })

    out = _zero_usage()
    out["results"] = results
    out["surrogate_mapping"] = surrogates.mapping
    return out


def run_analyze(req: RunRequest) -> dict[str, Any]:
    """Port of jobs.py run_analysis: lexicon, register profile, intent clusters
    — computed in the container, written to D1 by the Workflow."""
    from app.core import analyze
    from app.jobs import _accepted_kwargs

    seeds = req.payload.get("seeds") or []
    texts = [s.get("anon_text") for s in seeds]
    missing = sum(1 for t in texts if not t)
    if missing:
        raise HTTPException(status_code=409, detail=f"anonymize stage incomplete: {missing} seed(s) have no anonymized view")
    ids = [s["id"] for s in seeds]

    project_settings, job_config = _split_config(req)
    eff = _resolve(project_settings, job_config)
    knobs = eff["analyze"]

    lex_kwargs = _accepted_kwargs(analyze.extract_lexicon, {k: v for k, v in {
        "min_term_freq": knobs.get("min_term_freq"),
        "ngram_range": knobs.get("ngram_range"),
        "top_k": knobs.get("top_k"),
        "embedding_backend": knobs.get("embedding_backend"),
    }.items() if v is not None})
    if "ngram_range" in lex_kwargs:
        lex_kwargs["ngram_range"] = tuple(lex_kwargs["ngram_range"])
    lexicon_terms = [t for t in analyze.extract_lexicon(texts, **lex_kwargs)]

    profile = analyze.register_profile(texts)

    cluster_kwargs = _accepted_kwargs(analyze.cluster_intents, {k: v for k, v in {
        "min_cluster_size": knobs.get("min_cluster_size"),
        "max_clusters": knobs.get("max_clusters"),
        "embedding_backend": knobs.get("embedding_backend"),
    }.items() if v is not None})
    clusters = analyze.cluster_intents(texts, ids, **cluster_kwargs)

    out = _zero_usage()
    out["lexicon_terms"] = lexicon_terms
    out["register_profile"] = profile
    out["intent_clusters"] = clusters
    return out


def run_generate_batch(req: RunRequest) -> dict[str, Any]:
    """Port of the jobs.py generate branch, per intent cluster: generate_single_turn
    → transforms.apply_chain → provenance. Usage comes from the runner-local
    llm_calls table (the gateway logs there under set_job_context)."""
    from app.core import generate, llm, transforms
    from app.core.spec_compiler import compile_anchors
    from app.jobs import _accepted_kwargs

    p = req.payload
    project_settings, job_config = _split_config(req)
    eff = _resolve(project_settings, job_config)
    gen, tr = eff["generation"], eff["transform"]
    spec_doc = p.get("spec_doc") or {}
    intent = p.get("intent") or {}
    ctx = {
        "lexicon_terms": p.get("lexicon_terms") or [],
        "register_profile": p.get("register_profile") or {},
        "personas": generate.PERSONAS,
    }
    count = int(p.get("count") or 1)
    seed_val = int(p.get("base_seed") or 42)
    cmd = p.get("cmd", gen.get("cmd"))

    gen_kwargs = _accepted_kwargs(generate.generate_single_turn, {k: v for k, v in {
        "use_llm": p.get("use_llm", gen.get("use_llm")),
        "variant_mode": p.get("variant_mode", gen.get("variant_mode")),
    }.items()})
    gen_kwargs = {k: v for k, v in gen_kwargs.items() if v is not None}
    degraded = bool(p.get("degraded")) or req.config.get("llm_mode") == "off"
    if degraded:  # §8.4: visible deterministic degradation, zero gateway calls
        gen_kwargs["use_llm"] = False

    creds = p.get("llm_creds")
    llm_creds = None
    if creds and creds.get("api_key_enc"):
        llm_creds = {"api_key": _decrypt(creds["api_key_enc"]), "model": creds.get("model")}

    doc = {**spec_doc, "version": spec_doc.get("version", 1)}

    # Bind the job so every gateway call inside generate_single_turn attributes
    # its llm_calls row (§8.2) and uses the BYOK creds — the context must be
    # active DURING generation, not only when the rollup is read back.
    with llm.set_job_context(req.job_id, req.project_id, llm_creds=llm_creds):
        cases = generate.generate_single_turn(
            ctx, doc, intent, count, seed_val,
            cmd=cmd, register=p.get("register", gen.get("register")), **gen_kwargs,
        )
        for c in cases:
            # §8.6: transform knobs ride the extensible params dict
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
                c["turns"][0]["text"], params, chain_seed=c["seed"] ^ 0xBEEF,
                lexicon_terms=ctx["lexicon_terms"],
            )
            c["turns"][0] = {"role": "user", "text": noisy, "clean": c["turns"][0]["text"]}
            c["transform_trace"] = trace
            c["provenance"] = {
                "seed_ids": c["seed_ids"],
                "job_id": req.job_id,
                "spec_version": spec_doc.get("version", 1),
                "chain_seed": c["seed"] ^ 0xBEEF,
                "anchors_used": len(compile_anchors(doc)),
            }
            if degraded:
                c["provenance"]["llm_note"] = "deterministic path (no LLM key configured)"

        usage = _usage(req.job_id)

    # The runner sqlite is throwaway but lives as long as the (warm) container:
    # consume the rows this batch logged so the next batch's rollup only counts
    # its own calls (the Workflow persists them into D1, the audit trail).
    from sqlalchemy import delete

    from app.db import LLMCall, SessionLocal

    with SessionLocal() as db:
        db.execute(delete(LLMCall).where(LLMCall.job_id == req.job_id))
        db.commit()

    return {"cases": cases, **usage}


_STAGES = {"anonymize": run_anonymize, "analyze": run_analyze, "generate_batch": run_generate_batch}


@app.post("/run")
def run(req: RunRequest, authorization: str | None = Header(default=None)) -> dict[str, Any]:
    _check_token(authorization)
    handler = _STAGES.get(req.stage)
    if handler is None:
        raise HTTPException(status_code=400, detail=f"unknown stage: {req.stage}")
    if req.stage == "generate_batch":
        # llm_calls scratch table must exist before the gateway logs into it
        from app.db import Base, engine, LLMCall

        Base.metadata.create_all(engine, tables=[LLMCall.__table__], checkfirst=True)
    result = handler(req)
    result.setdefault("job_id", req.job_id)
    result.setdefault("project_id", req.project_id)
    return result
