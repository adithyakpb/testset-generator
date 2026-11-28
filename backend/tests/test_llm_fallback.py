"""Free-model fallback tests (§8.2 resilience): when the openrouter /
openai-compat path exhausts its §8.2 retries on 429 for a FREE primary model,
the gateway fails over to at most 2 alternative free models from OpenRouter's
public catalog — free-only filter (both prices exactly "0"), context_length
desc order, sticky successes tried first — and every attempted model logs its
own llm_calls row so the audit shows what actually served. Guards pinned here:
a paid primary never falls back (its 429 burst just fails the call), candidates
are free-only by construction, and the catalog cache expires after 10 minutes
(a failed fetch keeps serving the stale cache, or disables fallback cleanly).

Follows the test_byok.py patterns: httpx.post stubbed (no real network —
httpx.get is stubbed too, for the catalog fetch), _log_call stubbed to capture
rows (app.db is never imported here), retry sleep no-op'd, app imports at
function level, and the module-global fallback state reset per test.
"""
import time

import httpx
import pytest

PRIMARY = "google/gemma-4-26b-a4b-it:free"
STICKY = "baidu/ernie-5.5-flash-preview:free"
RIVAL = "zai/glm-4.6-air:free"  # outranks STICKY by context_length in the sticky scenario
PAID = "openai/gpt-4o-mini"
ENV_KEY = "sk-or-server-key-0123456789"

OK_BODY = {"choices": [{"message": {"content": "stub reply"}}],
           "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


def _resp(status=200, body=None, headers=None):
    return httpx.Response(status, headers=headers or {},
                          json=body if body is not None else OK_BODY,
                          request=httpx.Request("POST", "https://stub.test"))


def _catalog_response(entries):
    """OpenRouter /models payload: (id, context_length, prompt, completion) tuples."""
    return _resp(200, {"data": [
        {"id": mid, "context_length": ctx, "pricing": {"prompt": p, "completion": c}}
        for mid, ctx, p, c in entries]})


def _no_fetch(url, *args, **kwargs):
    raise AssertionError(f"unexpected catalog fetch: {url}")


@pytest.fixture(autouse=True)
def _clean_fallback_state(monkeypatch):
    """Fallback state is module-global (catalog cache + sticky map): reset per
    test so ordering assertions stay deterministic."""
    from app.core import llm
    monkeypatch.setattr(llm, "_sticky_ok", {})
    monkeypatch.setattr(llm, "_free_models_cache", None)


def _gateway(monkeypatch, model=PRIMARY):
    """Point the gateway at the openrouter path with the given primary model;
    no-op the §8.2 retry sleeps."""
    from app.core import llm
    monkeypatch.setattr(llm, "_temp_state", {"provider": "openrouter", "model": model})
    monkeypatch.setattr(llm, "BASE_URL", llm._base_url("openrouter"))
    monkeypatch.setattr(llm, "API_KEY", ENV_KEY)
    monkeypatch.setattr(time, "sleep", lambda s: None)


def _seed_cache(monkeypatch, models):
    """Pre-seed the in-process catalog cache (fetched_at=now) so no fetch fires."""
    from app.core import llm
    monkeypatch.setattr(llm, "_free_models_cache",
                        {"fetched_at": time.monotonic(), "models": models})


class _ChatStub:
    """Stubbed /chat/completions: per-model scripted outcome ("ok" / "429");
    records every attempted model in order plus the last call's kwargs (for
    header assertions). An unscripted model fails loudly — a leaked fallback
    candidate must not pass silently."""

    def __init__(self, script):
        self.script = script
        self.attempted = []
        self.last_kwargs = {}

    def __call__(self, url, **kwargs):
        model = kwargs["json"]["model"]
        self.attempted.append(model)
        self.last_kwargs = kwargs
        behavior = self.script.get(model)
        assert behavior is not None, f"unscripted model attempted: {model}"
        if behavior == "429":
            resp = _resp(429, headers={"retry-after": "1"})
            raise httpx.HTTPStatusError(f"429 for {model}", request=resp.request,
                                        response=resp)
        return _resp(200)


def _rows(rows):
    return [(r["model"], r["prompt_tokens"], r["completion_tokens"]) for r in rows]


# ---- the fallback path: primary 429s persistently, a free fallback serves ----

def test_primary_429_exhausts_fallback_serves_and_logs_both(monkeypatch):
    from app.core import llm
    _gateway(monkeypatch)
    rows = []
    monkeypatch.setattr(llm, "_log_call", lambda **k: rows.append(k))
    # cached catalog (context_length desc): STICKY outranks RIVAL, so the first
    # fallback candidate serves on its first attempt
    _seed_cache(monkeypatch, [STICKY, RIVAL])
    chat = _ChatStub({PRIMARY: "429", STICKY: "ok"})
    monkeypatch.setattr(httpx, "post", chat)
    monkeypatch.setattr(httpx, "get", _no_fetch)  # cache is fresh: no fetch may fire

    assert llm.complete("You draft queries", "TERMS: return") == "stub reply"

    # the saturated primary burned its full §8.2 retry budget, then the
    # fallback served — same endpoint, same per-call headers
    assert chat.attempted == [PRIMARY] * 5 + [STICKY]
    # §8.2 audit: one zero-token row for the exhausted primary, one real row
    # for the model that actually served
    assert _rows(rows) == [(PRIMARY, 0, 0), (STICKY, 3, 2)]
    # the fallback rode the openrouter call contract: attribution headers plus
    # the same key as the primary (BYOK jobs participate unchanged)
    assert chat.last_kwargs["headers"]["HTTP-Referer"] == "https://testsets-generator.adithyakpb.com"
    assert chat.last_kwargs["headers"]["Authorization"] == f"Bearer {ENV_KEY}"
    assert chat.last_kwargs["json"]["model"] == STICKY


def test_every_fallback_exhausted_raises_with_row_per_model(monkeypatch):
    from app.core import llm
    _gateway(monkeypatch)
    rows = []
    monkeypatch.setattr(llm, "_log_call", lambda **k: rows.append(k))
    _seed_cache(monkeypatch, [RIVAL, STICKY])
    chat = _ChatStub({PRIMARY: "429", RIVAL: "429", STICKY: "429"})
    monkeypatch.setattr(httpx, "post", chat)
    monkeypatch.setattr(httpx, "get", _no_fetch)

    with pytest.raises(RuntimeError, match="llm gateway failed"):
        llm.complete("You draft queries", "TERMS: return")

    # cost guard honored: primary + exactly 2 fallback models, each with its
    # own zero-token llm_calls row (the audit shows every attempt)
    assert chat.attempted == [PRIMARY] * 5 + [RIVAL] * 5 + [STICKY] * 5
    assert _rows(rows) == [(PRIMARY, 0, 0), (RIVAL, 0, 0), (STICKY, 0, 0)]


# ---- catalog: free-only filter, context order, primary skip ----

def test_catalog_free_only_filter_context_order_and_primary_skip(monkeypatch):
    from app.core import llm
    gets = []

    def fake_get(url, **kwargs):
        gets.append(url)
        return _catalog_response([
            (PAID, 128000, "0.00000015", "0.0000006"),  # paid: excluded
            (STICKY, 64000, "0", "0"),
            (RIVAL, 128000, "0", "0"),
            # half-free (paid completion): excluded despite the free prompt
            ("meta-llama/llama-3.3-70b-instruct", 200000, "0", "0.0000001"),
            (PRIMARY, 96000, "0", "0"),
        ])

    monkeypatch.setattr(httpx, "get", fake_get)

    models = llm._free_model_list()
    assert models == [RIVAL, PRIMARY, STICKY]  # free-only, context_length desc
    assert gets == [llm._MODELS_URL]
    # reads inside the TTL hit the cache — no second fetch
    assert llm._free_model_list() == models
    assert gets == [llm._MODELS_URL]

    # candidates skip the failed primary; at most 2, catalog order
    assert llm._fallback_candidates(PRIMARY, tried={PRIMARY}) == [RIVAL, STICKY]
    # a paid model can never become a candidate, whatever its context length
    cands = llm._fallback_candidates(RIVAL, tried={RIVAL})
    assert cands == [PRIMARY, STICKY]
    assert PAID not in cands


# ---- sticky success: a model that just served is tried first next time ----

def test_sticky_success_tried_first_on_next_429(monkeypatch):
    from app.core import llm
    _gateway(monkeypatch)
    monkeypatch.setattr(llm, "_log_call", lambda **k: None)

    def fake_get(url, **kwargs):
        return _catalog_response([
            (RIVAL, 128000, "0", "0"),
            (PRIMARY, 96000, "0", "0"),
            (STICKY, 64000, "0", "0"),
        ])

    monkeypatch.setattr(httpx, "get", fake_get)
    chat = _ChatStub({PRIMARY: "429", RIVAL: "429", STICKY: "ok"})
    monkeypatch.setattr(httpx, "post", chat)

    # call 1: no sticky knowledge — top-2 candidates in catalog order; the
    # context leader saturates too, the runner-up serves
    assert llm.complete("You draft queries", "TERMS: x") == "stub reply"
    assert chat.attempted == [PRIMARY] * 5 + [RIVAL] * 5 + [STICKY]

    chat.attempted.clear()
    # call 2: STICKY served call 1 -> sticky -> tried FIRST despite ranking
    # last by context_length (keeps a working model sticky for the process)
    assert llm.complete("You draft queries", "TERMS: x") == "stub reply"
    assert chat.attempted == [PRIMARY] * 5 + [STICKY]


# ---- guards: a paid primary never falls back ----

def test_paid_primary_429_never_falls_back(monkeypatch):
    from app.core import llm
    _gateway(monkeypatch, model=PAID)
    rows = []
    monkeypatch.setattr(llm, "_log_call", lambda **k: rows.append(k))
    _seed_cache(monkeypatch, [STICKY, RIVAL])  # candidates WOULD exist if the gate leaked
    chat = _ChatStub({PAID: "429"})
    monkeypatch.setattr(httpx, "post", chat)
    monkeypatch.setattr(httpx, "get", _no_fetch)

    with pytest.raises(RuntimeError, match="llm gateway failed"):
        llm.complete("You draft queries", "TERMS: return")

    # the paid primary ran its own retry budget and nothing else was tried:
    # the operator's credit is never spent chasing a saturated paid model
    assert chat.attempted == [PAID] * 5
    assert _rows(rows) == [(PAID, 0, 0)]


def test_unsuffixed_model_free_via_catalog_still_falls_back(monkeypatch):
    """The free-primary gate is ':free' suffix OR catalog membership: a free
    catalog model named without the suffix still falls back."""
    from app.core import llm
    plain_free = "zai/glm-4.6-air"  # free per catalog, no ":free" suffix
    _gateway(monkeypatch, model=plain_free)
    monkeypatch.setattr(llm, "_log_call", lambda **k: None)
    _seed_cache(monkeypatch, [plain_free, STICKY])
    chat = _ChatStub({plain_free: "429", STICKY: "ok"})
    monkeypatch.setattr(httpx, "post", chat)
    monkeypatch.setattr(httpx, "get", _no_fetch)

    assert llm.complete("You draft queries", "TERMS: return") == "stub reply"
    assert chat.attempted == [plain_free] * 5 + [STICKY]


# ---- catalog cache: 10-minute TTL, stale-on-failure ----

def test_catalog_cache_expires_after_ten_minutes(monkeypatch):
    from app.core import llm
    gets = []

    def fake_get(url, **kwargs):
        gets.append(url)
        return _catalog_response([(RIVAL, 128000, "0", "0")])

    monkeypatch.setattr(httpx, "get", fake_get)

    # inside the TTL: served from cache, no fetch
    monkeypatch.setattr(llm, "_free_models_cache",
                        {"fetched_at": time.monotonic() - 599.0, "models": ["stale/old:free"]})
    assert llm._free_model_list() == ["stale/old:free"]
    assert gets == []

    # past the 10-minute TTL: refetched and replaced
    monkeypatch.setattr(llm, "_free_models_cache",
                        {"fetched_at": time.monotonic() - 601.0, "models": ["stale/old:free"]})
    assert llm._free_model_list() == [RIVAL]
    assert gets == [llm._MODELS_URL]

    # a failed fetch keeps serving the stale cache...
    def broken_get(url, **kwargs):
        raise httpx.ConnectError("offline")

    monkeypatch.setattr(httpx, "get", broken_get)
    monkeypatch.setattr(llm, "_free_models_cache",
                        {"fetched_at": time.monotonic() - 601.0, "models": [RIVAL]})
    assert llm._free_model_list() == [RIVAL]
    # ...and with nothing cached, an empty list disables fallback instead of raising
    monkeypatch.setattr(llm, "_free_models_cache", None)
    assert llm._free_model_list() == []
