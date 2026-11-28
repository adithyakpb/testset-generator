"""LLM gateway: single client, provider backends. OPENAI-compatible HTTP
provider (generic `openai` alias, OpenRouter, Ollama) + built-in MOCK provider
(deterministic canned generations, keyed on prompt hash) so the demo works with
zero API keys.

BYOK (bring-your-own-key): a job may bind per-job credentials via
set_job_context(..., llm_creds={api_key, model}) — the runner decrypts the
job's api_key_enc in memory and the gateway prefers them over the env key/model.
The key reaches only the provider call: it is never stored plaintext, never
written to llm_calls, never logged.

Free-model fallback (§8.2 resilience): OpenRouter's free tier saturates
unpredictably — a model can 429 for minutes — so when the openrouter /
openai-compat path exhausts its retries on 429 for a FREE primary model,
complete() fails over to up to 2 alternative free models from OpenRouter's
public catalog (10-minute in-process cache; recently successful models stay
sticky and are tried first). Paid models never fall back in either direction —
a paid primary is served or fails as-is, and candidates are free-only — so the
operator's credit is never spent by a fallback. mock/anthropic/ollama never
fall back.

§8.2 token/cost logging: every complete() appends one `llm_calls` row —
stage (derived from the system prompt), model, prompt_hash, token usage,
latency. Jobs bind their identity via set_job_context; logging is best-effort
and never fails the call it observes. On total provider failure a zero-token
row is still written so failures are visible in the audit trail.
"""
import hashlib
import inspect
import logging
import os
import random
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Protocol

log = logging.getLogger("llm")

PROVIDER = os.environ.get("LLM_PROVIDER", "mock")
# Per-provider gateway default models: openrouter ships a live free model so a
# zero-config deployment still drafts with an LLM (env LLM_MODEL overrides).
# Free default + free-model fallback: when the default saturates (persistent
# 429s), the gateway fails over to other free models instead of failing the
# call — the default no longer has to be whichever model happens to be healthy
# on a given day.
_DEFAULT_MODELS = {"openrouter": "baidu/ernie-5.5-flash-preview:free"}


def default_model(provider: str) -> str:
    """Gateway default model per provider (§ model precedence: BYOK model >
    env LLM_MODEL > this gateway default)."""
    return _DEFAULT_MODELS.get(provider, "mock-1")


MODEL = os.environ.get("LLM_MODEL") or default_model(PROVIDER)
API_KEY = os.environ.get("LLM_API_KEY", "")
# §8.1 (P1-4): the offline profile must make zero external calls. LLM_BASE_URL
# is an explicit override; LLM_PROVIDER=ollama uses the documented
# OLLAMA_BASE_URL (compose wires the bundled sidecar to it) at its
# OpenAI-compatible /v1; anthropic defaults to its native API root; openrouter
# to its OpenAI-compatible v1 root (the `openai` alias stays the generic
# api.openai.com default, still overridable by LLM_BASE_URL).
_BASE_DEFAULTS = {"ollama": "http://localhost:11434/v1",
                  "anthropic": "https://api.anthropic.com/v1",
                  "openrouter": "https://openrouter.ai/api/v1"}


def _base_url(provider: str) -> str:
    """Provider's default OpenAI-compatible root; LLM_BASE_URL (checked by the
    caller) always wins when set."""
    if provider == "ollama" and os.environ.get("OLLAMA_BASE_URL"):
        return os.environ.get("OLLAMA_BASE_URL").rstrip("/") + "/v1"
    return _BASE_DEFAULTS.get(provider, "https://api.openai.com/v1")


BASE_URL = os.environ.get("LLM_BASE_URL") or _base_url(PROVIDER)

# OpenRouter app attribution (their API contract): sent on EVERY openrouter call.
_OPENROUTER_ATTRIBUTION = {"HTTP-Referer": "https://testsets-generator.adithyakpb.com",
                           "X-Title": "Testset Generator"}

_temp_state = {"provider": PROVIDER, "model": MODEL}

# §8.2: {job_id, project_id, llm_creds} bound by the job runner so gateway calls
# inside a job are attributed to it in the llm_calls audit trail; llm_creds is
# the optional BYOK override ({api_key, model}), decrypted in memory only.
_job_ctx: ContextVar[dict | None] = ContextVar("llm_job_ctx", default=None)


@contextmanager
def set_job_context(job_id: str, project_id: str, llm_creds: dict | None = None):
    """Bind the running job to this context's gateway calls (§8.2): every
    complete() inside the block logs an llm_calls row carrying job/project.
    `llm_creds` ({api_key, model}) is the BYOK override — it outranks the env
    key/model for every call inside the block and is never persisted/logged."""
    token = _job_ctx.set({"job_id": job_id, "project_id": project_id,
                          "llm_creds": llm_creds})
    try:
        yield
    finally:
        _job_ctx.reset(token)


class Provider(Protocol):
    """A provider backend. complete() returns the generated text (mock) or the
    full OpenAI-compat response json (HTTP backends, so the gateway can read
    usage); complete() normalizes both. Providers MAY additionally accept the
    per-call BYOK kwargs (api_key, model, headers) — the gateway passes only
    what each provider's signature accepts, so plain (system, user) backends
    and test stubs keep working."""
    def complete(self, system: str, user: str) -> str | dict: ...


def _hash(s: str) -> int:
    return int(hashlib.sha256(s.encode()).hexdigest()[:8], 16)


class MockProvider:
    """Deterministic mock: same prompt -> same plausible output. Canned
    response bank selected by prompt hash; echoes lexicon terms passed in."""

    def complete(self, system: str, user: str) -> str:
        h = _hash(system + "\x00" + user)
        kind = _intent_of(system)
        if kind == "grammar":
            return _mock_degrade(user)
        if kind == "codemix":
            return _mock_codemix(user)
        if kind == "expected":
            return _mock_expected(user, h)
        # query drafting
        return _mock_query(user, h)


def _intent_of(system: str) -> str:
    if "rewrite informally with grammatical errors" in system:
        return "grammar"
    if "code-mix" in system:
        return "codemix"
    if "EXPECTED RESPONSE" in system:
        return "expected"
    return "query"


_STAGE_OF = {"query": "draft_query", "grammar": "grammar", "codemix": "code_mix", "expected": "expected"}


def _stage_of(system: str) -> str:
    """llm_calls stage name (§8.2), derived from the system prompt the way
    _intent_of routes the mock — one classifier, two consumers."""
    return _STAGE_OF.get(_intent_of(system), "draft_query")


def _prompt_hash(system: str, user: str, model: str) -> str:
    """§8.2 prompt_content_hash: sha256 over the canonical prompt + model."""
    return hashlib.sha256((system + "\x00" + user + model).encode()).hexdigest()


def _usage_of(raw, system: str, user: str) -> tuple[str, int, int]:
    """Extract (text, prompt_tokens, completion_tokens) from a provider result.
    OpenAI-compat response json carries usage.prompt_tokens/completion_tokens;
    plain-string providers (mock) get a len//4 estimate."""
    if isinstance(raw, dict):
        usage = raw.get("usage") or {}
        return (raw["choices"][0]["message"]["content"], int(usage.get("prompt_tokens") or 0),
                int(usage.get("completion_tokens") or 0))
    return raw, (len(system) + 1 + len(user)) // 4, len(raw) // 4


def _log_call(*, system: str, user: str, model: str, prompt_tokens: int, completion_tokens: int,
              latency_ms: int) -> None:
    """Append one llm_calls row (§8.2 token/cost logging). Best-effort: the
    insert uses its own short-lived session and never fails the call."""
    try:
        from ..db import LLMCall, SessionLocal, id as new_id
        ctx = _job_ctx.get() or {}
        with SessionLocal() as db:
            db.add(LLMCall(
                id=new_id("llmc"),
                job_id=ctx.get("job_id"), project_id=ctx.get("project_id"),
                stage=_stage_of(system), model=model,
                prompt_hash=_prompt_hash(system, user, model),
                prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                latency_ms=latency_ms))
            db.commit()
    except Exception:  # noqa: BLE001 — §8.2: logging must never fail the call
        log.warning("llm_calls row not persisted", exc_info=True)


def _pick(seed: int, items: list[str]) -> str:
    return items[seed % len(items)]


def _mock_query(user: str, h: int) -> str:
    terms = re.findall(r"(?:TERMS|LEXICON):\s*(.*)", user)
    lex = [t.strip() for t in (terms[0].split(",") if terms and terms[0] else [])]
    topic = lex[0] if lex else "the order"
    openers = ["hi", "hello", "hey", "excuse me", "sir"]
    closers = ["please help", "kya karein?", "any update?", "jaldi batao", "thanks in advance"]
    q = f"{_pick(h, openers)}, I have a question about {topic} on my order {_pick(h >> 1, ['12345', '98765', '43210'])} — {_pick(h >> 2, ['it is not working', 'status dikha do', 'I need to change it', 'still waiting'])}, {_pick(h >> 3, closers)}"
    return q


def _mock_expected(user: str, h: int) -> str:
    # The generator embeds must-include facts; mock writes a compliant response.
    facts = re.findall(r"- (.+)", user)
    body = "I understand. "
    for f in facts[:2]:
        body += f.strip() + ". "
    body += _pick(h, ["Would you like me to check further?", "Let me know if you need anything else.", "Anything else I can help with?"])
    return body


def _mock_degrade(user: str) -> str:
    text = user.strip().splitlines()[-1]
    text = text.replace(" is ", " ")
    text = re.sub(r"\bI am\b", "im", text)
    text = text.replace(".", "").replace(",", "")
    return text.lower()


def _mock_codemix(user: str) -> str:
    """Substitute a few English words with Hinglish equivalents, drawn from the
    shared vocabulary (vocab.HINGLISH_SUBS) so the mock mix and the chain's
    fallback mix come from the same word list (audit R1 — no private pairs,
    no no-op entries, no leading-space values)."""
    from .vocab import HINGLISH_SUBS  # lazy: keeps vocab importable from anywhere
    text = user.strip().splitlines()[-1]
    n = 0
    for en, hi in HINGLISH_SUBS.items():
        if n >= 3:
            break
        if re.search(rf"\b{re.escape(en)}\b", text, flags=re.I):
            text = re.sub(rf"\b{re.escape(en)}\b", hi, text, count=1, flags=re.I)
            n += 1
    return text


class OpenAICompatProvider:
    """Minimal OpenAI-compatible /chat/completions client (works for Ollama,
    OpenRouter and the generic `openai` alias). Returns the raw response json so
    the gateway can log token usage (§8.2). Per-call BYOK: when the gateway
    passes api_key/model/headers they win; a bare call keeps the env-key /
    env-model behavior byte-for-byte."""

    def complete(self, system: str, user: str, api_key: str = "", model: str = "",
                 headers: dict | None = None) -> dict:
        import httpx
        if headers is None:
            headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        resp = httpx.post(
            f"{BASE_URL}/chat/completions",
            headers=headers,
            json={"model": model or _temp_state["model"], "temperature": 0.7,
                  "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]},
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json()


class AnthropicProvider:
    """Minimal Anthropic /v1/messages client (P1-4: 'anthropic' was advertised
    but previously routed through the OpenAI-compat client — wrong endpoint,
    wrong auth). Returns an OpenAI-shaped response so the gateway's usage
    logging stays uniform. Accepts the BYOK api_key/model kwargs (its auth
    header shape differs, so the gateway's Bearer `headers` do not apply)."""

    def complete(self, system: str, user: str, api_key: str = "", model: str = "") -> dict:
        import httpx
        resp = httpx.post(
            f"{BASE_URL}/messages",
            headers={"x-api-key": api_key or API_KEY, "anthropic-version": "2023-06-01"},
            json={"model": model or _temp_state["model"], "max_tokens": 1024, "system": system,
                  "messages": [{"role": "user", "content": user}]},
            timeout=120,
        )
        resp.raise_for_status()
        data = resp.json()
        usage = data.get("usage") or {}
        return {"choices": [{"message": {"content": data["content"][0]["text"]}}],
                "usage": {"prompt_tokens": usage.get("input_tokens", 0),
                          "completion_tokens": usage.get("output_tokens", 0)}}


def get_provider() -> Provider:
    """Provider mapping (§ provider list mock|openai|openrouter|anthropic|ollama):
    openai and openrouter (and ollama) are all OpenAI-compatible — openrouter
    additionally carries the attribution headers, added per call by the
    gateway's _call_headers."""
    p = _temp_state["provider"]
    if p == "mock":
        return MockProvider()
    if p == "anthropic":
        return AnthropicProvider()
    return OpenAICompatProvider()


def _accepted_kwargs(fn, kwargs: dict) -> dict:
    """Keep only the kwargs `fn`'s signature accepts (plus **kwargs catch-alls).
    Same contract as jobs._accepted_kwargs, local to avoid a circular import:
    the BYOK-enabled gateway passes per-call creds only to providers whose
    signatures accept them."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return dict(kwargs)
    ok = (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY)
    return {k: v for k, v in kwargs.items() if k in params and params[k].kind in ok}


def _call_headers(api_key: str) -> dict:
    """Per-call auth headers: Bearer for the resolved key (BYOK creds or env
    LLM_API_KEY), plus OpenRouter's attribution headers on every openrouter
    call (their app-attribution contract)."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    if _temp_state["provider"] == "openrouter":
        headers.update(_OPENROUTER_ATTRIBUTION)
    return headers


# Providers that cannot serve without a key — mock and ollama (local sidecar)
# never degrade (§ llm_mode: "off" only applies to key-requiring providers).
_NEEDS_KEY = {"openai", "openrouter", "anthropic"}


def env_key_available() -> bool:
    """Whether the server-side provider can serve WITHOUT a user-supplied key:
    mock/ollama need no key at all; keyed providers need env LLM_API_KEY.
    Drives the llm_mode server|off decision (§8.4: degradation is visible)."""
    return _temp_state["provider"] not in _NEEDS_KEY or bool(API_KEY)


def _retry_delay(e: Exception, attempt: int) -> float | None:
    """§8.2 retry policy (audit fix: 'retries all exceptions incl. 4xx' — no more).
    Returns seconds to wait, or None for hopeless errors.

    - 429: honor Retry-After; else escalating waits long enough to clear
      per-minute free-model windows (OpenRouter free tier) — short backoffs
      just 429-loop.
    - 5xx / connection errors: exponential backoff with jitter.
    - other 4xx (401 auth, 422 validation): fail fast — retrying cannot help.
    """
    resp = getattr(e, "response", None)
    status = getattr(resp, "status_code", None)
    if status is not None and status != 429 and status < 500:
        return None
    if status == 429:
        retry_after = None
        try:
            retry_after = float((resp.headers or {}).get("retry-after", ""))
        except (TypeError, ValueError):
            retry_after = None
        base = retry_after if retry_after else min(45.0, 10.0 * attempt)
    else:
        base = min(20.0, 2.0 ** attempt)
    return base * (0.8 + 0.4 * random.random())  # jitter (§8.2)


# ---- free-model fallback (§8.2 resilience) ---------------------------------
# OpenRouter's free tier saturates unpredictably (a model can 429 for minutes).
# When the primary FREE model exhausts its retries on 429, the gateway fails
# over to alternative free models instead of failing the logical call. Guards:
# openrouter/openai-compat paths only (never mock/anthropic/ollama), free
# primaries only (a paid primary never falls back — the operator's credit is
# protected), and candidates are free-only by construction (drawn from the
# free catalog below). BYOK jobs participate: the fallback rides the same
# per-call key/headers as the primary (same OpenRouter account class).

_FALLBACK_PROVIDERS = {"openrouter", "openai"}
_FREE_LIST_TTL = 600.0  # seconds the fetched free-model catalog stays fresh
_MODELS_URL = "https://openrouter.ai/api/v1/models"
# In-process catalog cache {fetched_at: monotonic, models: [id, ...]} and the
# sticky-success map {model: last_ok_monotonic} — a model that recently served
# sorts first in future fallback selections, for the process lifetime.
_free_models_cache: dict | None = None
_sticky_ok: dict[str, float] = {}


def _free_model_list() -> list[str]:
    """OpenRouter's free catalog (public GET, no key): models whose
    pricing.prompt and pricing.completion are both exactly "0", sorted by
    context_length desc. Cached in-process for _FREE_LIST_TTL; a failed fetch
    keeps serving a stale cache (or an empty list when nothing is cached —
    fallback then simply doesn't trigger) and never raises into the retry
    path."""
    global _free_models_cache
    now = time.monotonic()
    if _free_models_cache is not None and now - _free_models_cache["fetched_at"] < _FREE_LIST_TTL:
        return _free_models_cache["models"]
    try:
        import httpx
        resp = httpx.get(_MODELS_URL, timeout=10)
        resp.raise_for_status()
        free = sorted(((m.get("context_length") or 0, m["id"])
                       for m in resp.json().get("data", [])
                       if str((m.get("pricing") or {}).get("prompt")) == "0"
                       and str((m.get("pricing") or {}).get("completion")) == "0"),
                      key=lambda t: t[0], reverse=True)
        _free_models_cache = {"fetched_at": now, "models": [mid for _, mid in free]}
    except Exception:  # noqa: BLE001 — the catalog is an optimization, not a dependency
        log.warning("free-model catalog fetch failed; fallback may be unavailable",
                    exc_info=True)
        if _free_models_cache is None:
            return []
    return _free_models_cache["models"]


def _fallback_candidates(primary: str, tried: set[str]) -> list[str]:
    """At most 2 fallback models for this logical call: free-catalog entries,
    minus the failed primary and anything already tried in this call, sticky
    models (recent successes) first, then the catalog's context_length-desc
    order. Never returns a paid model — the pool is free-only by construction
    (protect the operator's credit)."""
    pool = [m for m in _free_model_list() if m not in tried]
    pool.sort(key=lambda m: -_sticky_ok.get(m, 0.0))  # sticky first; stable sort keeps context order
    return pool[:2]


class _ModelExhausted(Exception):
    """Internal: one model consumed its full §8.2 retry budget (its llm_calls
    row — real or zero-token — is already written); carries the final provider
    error. Never escapes complete()."""

    def __init__(self, err: Exception):
        super().__init__(str(err))
        self.err = err


def _run_model(provider, extra: dict, system: str, user: str, model: str) -> str:
    """One model's complete §8.2 retry loop (the same policy complete() always
    had): up to 5 attempts spaced per _retry_delay (Retry-After honored on
    429), one llm_calls row per logical call — real tokens on success, a
    zero-token row when every attempt failed. Success marks the model sticky.
    Raises _ModelExhausted carrying the final error."""
    last_err: Exception | None = None
    attempt = 0
    delay: float | None = 0.0
    while delay is not None:
        t0 = time.perf_counter()
        try:
            text, prompt_tokens, completion_tokens = _usage_of(
                provider.complete(system, user, **extra), system, user)
            _log_call(system=system, user=user, model=model, prompt_tokens=prompt_tokens,
                      completion_tokens=completion_tokens,
                      latency_ms=int((time.perf_counter() - t0) * 1000))
            _sticky_ok[model] = time.monotonic()  # recently-serving models rank first
            return text
        except Exception as e:  # noqa: BLE001
            last_err = e
            attempt += 1
            delay = _retry_delay(e, attempt) if attempt < 5 else None
            if delay:
                time.sleep(delay)
    _log_call(system=system, user=user, model=model, prompt_tokens=0, completion_tokens=0,
              latency_ms=int((time.perf_counter() - t0) * 1000))
    raise _ModelExhausted(last_err)


def complete(system: str, user: str) -> str:
    """Gateway entry (§8.2): retries per _retry_delay (mock never fails); logs
    one llm_calls row per attempted model — real tokens when it served, zero
    tokens when all of a model's attempts failed — so the audit shows what
    actually served.

    BYOK precedence: ContextVar creds' api_key > env LLM_API_KEY; creds' model
    > env LLM_MODEL (_temp_state) > gateway default. The key itself never
    reaches _log_call or the logs — only the model does.

    Free-model fallback: when the openrouter/openai-compat path exhausts its
    retries on 429 for a FREE primary model (":free" id or in OpenRouter's
    free catalog), the same retry policy runs against up to 2 alternative free
    models (sticky successes first), each logging its own llm_calls row. Paid
    primaries never fall back; candidates are free-only; mock/anthropic/
    ollama never fall back.
    Reproducibility caveat (§8.2 prompt_content_hash): with fallback active,
    which model serves — and therefore the exact output — depends on live
    model availability; llm_calls.model records what actually served.
    """
    ctx = _job_ctx.get() or {}
    creds = ctx.get("llm_creds") or {}
    api_key = creds.get("api_key") or API_KEY
    model = creds.get("model") or _temp_state["model"]
    provider = get_provider()
    extra = _accepted_kwargs(provider.complete, {
        "api_key": api_key, "model": model, "headers": _call_headers(api_key)})
    try:
        return _run_model(provider, extra, system, user, model)
    except _ModelExhausted as failed:
        err = failed.err
        # Fallback gates, in order: provider path, saturation (429), free model.
        if _temp_state["provider"] not in _FALLBACK_PROVIDERS:
            raise RuntimeError(f"llm gateway failed: {err}") from err
        if getattr(getattr(err, "response", None), "status_code", None) != 429:
            raise RuntimeError(f"llm gateway failed: {err}") from err
        if not (model.endswith(":free") or model in _free_model_list()):
            raise RuntimeError(f"llm gateway failed: {err}") from err  # paid primary: no fallback
        candidates = _fallback_candidates(model, tried={model})
        if not candidates:
            raise RuntimeError(f"llm gateway failed: {err}") from err
        log.warning("model %s exhausted retries on 429; falling back to free models %s",
                    model, candidates)
        last_err: Exception = err
        for fallback_model in candidates:
            fb_extra = {**extra, **({"model": fallback_model} if "model" in extra else {})}
            try:
                return _run_model(provider, fb_extra, system, user, fallback_model)
            except _ModelExhausted as fb_failed:
                last_err = fb_failed.err
        raise RuntimeError(f"llm gateway failed: {last_err}") from last_err
