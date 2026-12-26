"""BYOK (bring-your-own-key) + OpenRouter provider tests (§ credentials flow,
§8.4 degradation): the openrouter provider mapping (OpenAI-compat client at
openrouter's v1 root, attribution headers on every call, the free default
model), creds precedence (job-bound ContextVar creds > env), the end-to-end
BYOK path (key encrypted at rest, decrypted in memory only, llm_mode=byok on
the job), and the visible auto-degradation to the deterministic path when no
key exists anywhere.

All app imports are function-level: importing app.db binds the DATABASE_URL
env var at import time, and this file must not race the other files' temp-DB
setup (test_runtime.py pattern). DB assertions are scoped to ids created here,
so whichever temp DB the process is bound to works.
"""
import io
import json

from fastapi.testclient import TestClient
from sqlalchemy import select

BYOK_KEY = "sk-or-v1-byok-test-key-0123456789abcdef"
BYOK_MODEL = "byok/test-model"
ENV_KEY = "env-server-key-0123456789abcdef"

SPEC_DOC = {"schema_version": 1, "spec_id": "byok-spec",
            "must_include": ["refund goes to original payment method"],
            "must_not_include": [], "tone": {}, "structure": {}, "examples": []}


def client():
    import os
    import tempfile
    os.environ["DATABASE_URL"] = f"sqlite:///{tempfile.mkdtemp()}/t.db"
    from app.main import app
    return TestClient(app)


def wait_job(c, job_id, timeout=30):
    import time
    for _ in range(timeout * 10):
        r = c.get(f"/v1/jobs/{job_id}").json()
        if r["status"] in ("succeeded", "failed"):
            return r
        time.sleep(0.1)
    raise AssertionError("job timeout")


class _CapturingProvider:
    """Stub provider: records every per-call kwarg the gateway passes (BYOK
    creds arrive this way), returns an OpenAI-shaped response so the gateway's
    usage logging stays uniform."""

    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def complete(self, system, user, api_key="", model="", headers=None):
        self.calls.append({"api_key": api_key, "model": model,
                           "headers": dict(headers or {})})
        if self.fail:
            raise RuntimeError("provider down")
        return {"choices": [{"message": {"content": "stub reply"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


def _pipeline(c, name):
    """Project through the §8.1-ordered pipeline up to (not incl.) generation;
    returns the project id."""
    r = c.post("/v1/projects", json={"name": name})
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    seeds = "\n".join([  # noqa: FLY002 — a joined list of one-per-line seeds reads better than an f-string with embedded \n
        "where is my order 12345 it is very late",
        "my order 12345 has still not arrived",
        "I want a refund for order 55555",
        "refund status for my order 55555 please"])
    r = c.post(f"/v1/projects/{pid}/seeds",
               files={"file": ("seeds.txt", io.BytesIO(seeds.encode()))})
    assert r.status_code == 201, r.text
    assert wait_job(c, c.post(f"/v1/projects/{pid}/seeds/anonymize").json()["id"])["status"] == "succeeded"
    assert wait_job(c, c.post(f"/v1/projects/{pid}/lexicon").json()["id"])["status"] == "succeeded"
    assert c.post(f"/v1/projects/{pid}/response-specs",
                  json={"name": "s", "doc": SPEC_DOC}).status_code == 201
    return pid


# ---- provider mapping: openrouter -> OpenAI-compat + attribution ----

def test_openrouter_provider_mapping_and_attribution_headers(monkeypatch):
    import httpx

    from app.core import llm
    from app.core.llm import OpenAICompatProvider

    # stub the §8.2 logging: this test must not import app.db (which would bind
    # the engine to the default dev DB before client() points it at a temp DB)
    monkeypatch.setattr(llm, "_log_call", lambda **k: None)

    monkeypatch.setattr(llm, "_temp_state",
                        {"provider": "openrouter", "model": llm.default_model("openrouter")})
    monkeypatch.setattr(llm, "BASE_URL", llm._base_url("openrouter"))
    monkeypatch.setattr(llm, "API_KEY", "")  # keyless: attribution headers still ride along

    captured = {}

    class _Resp:
        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 1}}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return _Resp()

    monkeypatch.setattr(httpx, "post", fake_post)

    # mapping: openrouter routes through the OpenAI-compat client, at
    # openrouter's v1 root, with the operator's free default model
    assert isinstance(llm.get_provider(), OpenAICompatProvider)
    assert llm._base_url("openrouter") == "https://openrouter.ai/api/v1"
    assert llm.default_model("openrouter") == "baidu/ernie-5.5-flash-preview:free"

    assert llm.complete("sys", "user") == "ok"
    assert captured["url"] == "https://openrouter.ai/api/v1/chat/completions"
    headers = captured["headers"]
    assert headers["HTTP-Referer"] == "https://testsets-generator.adithyakpb.com"
    assert headers["X-Title"] == "Testset Generator"
    assert captured["json"]["model"] == "baidu/ernie-5.5-flash-preview:free"

    # the generic `openai` alias keeps its compat contract: same client class,
    # no attribution headers, env/model state untouched
    monkeypatch.setattr(llm, "_temp_state", {"provider": "openai", "model": "gpt-4o-mini"})
    assert isinstance(llm.get_provider(), OpenAICompatProvider)
    assert llm.complete("sys", "user") == "ok"
    assert "HTTP-Referer" not in captured["headers"]
    assert "X-Title" not in captured["headers"]
    assert captured["json"]["model"] == "gpt-4o-mini"


# ---- creds precedence: ContextVar creds > env ----

def test_creds_precedence_contextvar_over_env(monkeypatch):
    from app.core import llm
    from app.core.llm import set_job_context

    # stub the §8.2 logging: this test must not import app.db (which would bind
    # the engine to the default dev DB before client() points it at a temp DB)
    monkeypatch.setattr(llm, "_log_call", lambda **k: None)

    monkeypatch.setattr(llm, "API_KEY", ENV_KEY)
    monkeypatch.setattr(llm, "_temp_state", {"provider": "openai", "model": "env-model"})
    stub = _CapturingProvider()
    monkeypatch.setattr(llm, "get_provider", lambda: stub)

    # BYOK creds outrank BOTH the env key and the env model — the key rides the
    # Authorization header into the provider call
    with set_job_context("job-precedence", "proj-precedence",
                         llm_creds={"api_key": BYOK_KEY, "model": BYOK_MODEL}):
        llm.complete("sys", "user")
    call = stub.calls[-1]
    assert call["api_key"] == BYOK_KEY
    assert call["model"] == BYOK_MODEL
    assert call["headers"]["Authorization"] == f"Bearer {BYOK_KEY}"

    # no creds -> env key + env model
    with set_job_context("job-precedence", "proj-precedence"):
        llm.complete("sys", "user")
    call = stub.calls[-1]
    assert call["api_key"] == ENV_KEY
    assert call["model"] == "env-model"

    # creds carrying only a key keep the env model (model precedence chain:
    # BYOK model > env LLM_MODEL > gateway default)
    with set_job_context("job-precedence", "proj-precedence", llm_creds={"api_key": BYOK_KEY}):
        llm.complete("sys", "user")
    call = stub.calls[-1]
    assert call["api_key"] == BYOK_KEY
    assert call["model"] == "env-model"


# ---- BYOK end-to-end: encrypted at rest, decrypted in memory, visible mode ----

def test_byok_end_to_end_encrypted_creds_and_visible_mode(monkeypatch):
    c = client()
    with c:
        pid = _pipeline(c, "byok-e2e")
        from app.core import llm
        stub = _CapturingProvider()
        monkeypatch.setattr(llm, "get_provider", lambda: stub)

        r = c.post(f"/v1/projects/{pid}/generation-jobs",
                   json={"count": 2, "seed": 42,
                         "llm": {"api_key": BYOK_KEY, "model": BYOK_MODEL}})
        assert r.status_code == 202, r.text
        job_id = r.json()["id"]
        body = wait_job(c, job_id)
        assert body["status"] == "succeeded", body
        # pinned contract: llm_mode is exposed on GET /v1/jobs/{id}
        assert body["llm_mode"] == "byok"

        from app.core.crypto import decrypt
        from app.db import Job, LLMCall, SessionLocal
        db = SessionLocal()
        try:
            job = db.get(Job, job_id)
            llm_cfg = (job.config or {}).get("llm") or {}
            # the plaintext key exists NOWHERE in the row — only the Fernet token
            assert llm_cfg.get("api_key_enc"), job.config
            assert BYOK_KEY not in json.dumps(job.__dict__, default=str)
            assert decrypt(llm_cfg["api_key_enc"]) == BYOK_KEY
            assert job.config["llm_mode"] == "byok"
            rows = db.scalars(select(LLMCall).where(LLMCall.job_id == job_id)).all()
            assert rows, "a byok job must log llm_calls rows (§8.2)"
            assert all(row.model == BYOK_MODEL for row in rows)
            # ...and the key never leaks into any llm_calls column
            blob = json.dumps([{c: getattr(row, c) for c in ("id", "job_id", "project_id", "stage",
                                                             "model", "prompt_hash", "prompt_tokens",
                                                             "completion_tokens")} for row in rows],
                              default=str)
            assert BYOK_KEY not in blob
        finally:
            db.close()
        # the execution path decrypted the key: the stub received the plaintext
        assert stub.calls, "the gateway must be called with the BYOK creds"
        assert all(call["api_key"] == BYOK_KEY for call in stub.calls)
        assert all(call["model"] == BYOK_MODEL for call in stub.calls)
        # ...and never leaked into the API surface either
        assert BYOK_KEY not in json.dumps(c.get(f"/v1/jobs/{job_id}").json())


def test_byok_key_validation_422():
    """An llm.api_key shorter than 20 chars is rejected at accept time (422),
    as are unknown keys inside the llm object (extra=forbid, nested too)."""
    c = client()
    with c:
        pid = _pipeline(c, "byok-422")
        for payload in ({"llm": {"api_key": "short"}},
                        {"llm": {"api_key": "x" * 19}},
                        {"llm": {"api_key": BYOK_KEY, "bogus": 1}}):
            r = c.post(f"/v1/projects/{pid}/generation-jobs", json=payload)
            assert r.status_code == 422, f"{payload}: {r.text}"
        # exactly 20 chars passes validation and is accepted (202)
        ok = c.post(f"/v1/projects/{pid}/generation-jobs",
                    json={"llm": {"api_key": "x" * 20}})
        assert ok.status_code == 202, ok.text


# ---- auto-degradation: no key anywhere -> deterministic path, visibly ----

def test_no_key_anywhere_degrades_to_deterministic(monkeypatch):
    c = client()
    with c:
        from app.core import llm
        pid = _pipeline(c, "degrade-off")

        # keyed provider, no env key, no BYOK: if the degrade logic ever
        # regresses, the stub below fails the job loudly instead of dialing
        # the real openrouter endpoint from a test
        monkeypatch.setattr(llm, "API_KEY", "")
        monkeypatch.setattr(llm, "_temp_state",
                            {"provider": "openrouter", "model": llm.default_model("openrouter")})

        class _MustNotCall:
            def complete(self, system, user, **kwargs):
                raise RuntimeError("gateway must not be called when degraded")

        monkeypatch.setattr(llm, "get_provider", lambda: _MustNotCall())

        r = c.post(f"/v1/projects/{pid}/generation-jobs", json={"count": 2, "seed": 42})
        assert r.status_code == 202, r.text
        job_id = r.json()["id"]
        body = wait_job(c, job_id)
        assert body["status"] == "succeeded", body
        assert body["llm_mode"] == "off"

        from app.db import Job, LLMCall, SessionLocal, TestCase
        db = SessionLocal()
        try:
            # the gateway is never called: zero llm_calls rows for this job
            assert db.scalars(select(LLMCall).where(LLMCall.job_id == job_id)).all() == []
            job = db.get(Job, job_id)
            assert job.config["llm_mode"] == "off"
            cases = db.scalars(select(TestCase).where(TestCase.job_id == job_id)).all()
            assert cases
            for case in cases:
                assert case.provenance.get("llm_note") == "deterministic path (no LLM key configured)"
                # the deterministic expected-response template, not an LLM draft
                assert case.expected["response"].startswith("I understand your concern.")
        finally:
            db.close()

        # mock/ollama never degrade (they need no key) — "off" only applies to
        # key-requiring providers
        monkeypatch.setattr(llm, "_temp_state", {"provider": "mock", "model": "mock-1"})
        assert llm.env_key_available() is True
        monkeypatch.setattr(llm, "_temp_state",
                            {"provider": "openrouter", "model": llm.default_model("openrouter")})
        assert llm.env_key_available() is False
        monkeypatch.setattr(llm, "API_KEY", "sk-or-server-key-0123456789")
        assert llm.env_key_available() is True


# ---- the key never leaks, even on the failure path ----

def test_byok_key_never_leaks_on_failure_path(monkeypatch):
    import time as time_mod
    c = client()
    with c:
        pid = _pipeline(c, "byok-fail")
        from app.core import llm
        stub = _CapturingProvider(fail=True)
        monkeypatch.setattr(llm, "get_provider", lambda: stub)
        monkeypatch.setattr(time_mod, "sleep", lambda s: None)  # skip retry backoff

        r = c.post(f"/v1/projects/{pid}/generation-jobs",
                   json={"count": 1, "seed": 42,
                         "llm": {"api_key": BYOK_KEY, "model": BYOK_MODEL}})
        assert r.status_code == 202, r.text
        job_id = r.json()["id"]
        body = wait_job(c, job_id, timeout=60)
        assert body["status"] == "failed", body

        from app.db import Job, LLMCall, SessionLocal
        db = SessionLocal()
        try:
            job = db.get(Job, job_id)
            assert BYOK_KEY not in (job.error or ""), "plaintext key leaked into job.error"
            assert BYOK_KEY not in json.dumps(job.__dict__, default=str)
            rows = db.scalars(select(LLMCall).where(LLMCall.job_id == job_id)).all()
            assert rows, "failed calls still log zero-token rows (§8.2)"
            for row in rows:
                assert BYOK_KEY not in json.dumps(row.__dict__, default=str)
                assert row.prompt_tokens == 0 and row.completion_tokens == 0
        finally:
            db.close()
