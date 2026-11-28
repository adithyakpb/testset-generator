"""Engine-layer coherence tests (audit R1/R3/R4/R5 + §3.1d dead knobs).

Guards the invariants the consolidation introduced:
- one Hinglish vocabulary (vocab.py) shared by analyze/transforms/llm;
- one CMD measurement (vocab.measure_cmd) behind the two documented levels
  (corpus CMI profile vs per-utterance token share);
- settings_schema op defaults == the chain's own derivation (no silent drift);
- spec lint parity with the frontend (duplicate facts, self-violating examples);
- the user-reachable knobs language_pair / strict_cmd / embedding_backend are
  live, not silently dropped;
- value preservation: named presets produce byte-identical chains for fixed
  seeds (captured from the pre-consolidation engine).
"""
import inspect
import random

import pytest

from app.core import analyze, llm, transforms, vocab
from app.core.spec_compiler import compile_assertions, validate_spec
from app.settings_schema import OpsSettings, TransformSettings

TEXT = "Hello, I want to know what is the status of my order 12345"
LEX = [{"term": "order", "typo_forms": ["odr"]}, {"term": "status", "typo_forms": ["sttus"]}]

# Captured from the pre-consolidation engine (fallback path, optional deps off):
# the consolidation must be value-preserving, so these chains may never change.
_PRE_CONSOLIDATION_GOLDENS = {
    "heavy|1234": {"text": "Hello mujhe chahiye to know kya yatus of mera or5der 12345 yaar",
                   "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                             {"ok": True, "op": "grammar", "reasons": [], "via": "fallback"},
                             {"measured_cmd": 0.455, "ok": True, "op": "code_mix", "target": 0.52, "via": "fallback"},
                             {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
    "heavy|7": {"text": "Hello mujhe chahiye to knmow kya stfatus of mera oredr 12345 yaar",
                "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                          {"ok": True, "op": "grammar", "reasons": [], "via": "fallback"},
                          {"measured_cmd": 0.4, "ok": True, "op": "code_mix", "target": 0.52, "via": "fallback"},
                          {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
    "mild|1234": {"text": "Hello, mujhe chahiye to know kya hai the sttus of my order 12345 yaar",
                  "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                            {"measured_cmd": 0.333, "ok": True, "op": "code_mix", "target": 0.2, "via": "fallback"},
                            {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
    "mild|7": {"text": "Hello, mujhe chahiye to know kya hai the status of my order 12345 yaar",
               "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                         {"measured_cmd": 0.333, "ok": True, "op": "code_mix", "target": 0.2, "via": "fallback"},
                         {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
    "moderate|1234": {"text": "Hello, mujhe chahiye to know kya hai the sttusz of mera order 12345 yaar",
                      "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                                {"measured_cmd": 0.417, "ok": True, "op": "code_mix", "target": 0.4, "via": "fallback"},
                                {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
    "moderate|7": {"text": "Hello, mujhe chahiye to konw kya hai the status of mera order 12345 yaar",
                   "trace": [{"ok": True, "op": "typos", "reasons": [], "via": "python"},
                             {"measured_cmd": 0.417, "ok": True, "op": "code_mix", "target": 0.4, "via": "fallback"},
                             {"ok": True, "op": "register"}, {"ok": True, "op": "mangle"}]},
}


def _fallback_env(monkeypatch):
    """Pin the env-independent path: no optional deps, no LLM gateway."""
    monkeypatch.setattr(transforms, "NLPAUG_AVAILABLE", False)
    monkeypatch.setattr(transforms, "INDIC_TRANSLIT_AVAILABLE", False)


# ---- R1: one Hinglish vocabulary -------------------------------------------------

def test_vocab_single_source_identity():
    """analyze/transforms resolve to vocab's data objects — not copies."""
    assert analyze.HINGLISH_WORDS is vocab.HINGLISH_WORDS
    assert transforms.HINGLISH_SUBS is vocab.HINGLISH_SUBS
    assert transforms.HINGLISH_PHRASES is vocab.HINGLISH_PHRASES
    # the verification vocabulary is exactly canonical + producible tokens
    assert vocab.CMD_VOCAB == (vocab.HINGLISH_WORDS | set(vocab.HINGLISH_SUBS.values())
                               | {w for v in vocab.HINGLISH_PHRASES.values() for w in v.split()})
    assert len(vocab.HINGLISH_WORDS) >= 400 and len(vocab.HINGLISH_SUBS) >= 250


def test_no_duplicate_vocab_literals_left_behind():
    """The 400+-entry word lists exist exactly once: in vocab.py."""
    assert "HINGLISH_WORDS = set(" not in inspect.getsource(analyze)
    assert "HINGLISH_SUBS = {" not in inspect.getsource(transforms)
    mock_src = inspect.getsource(llm._mock_codemix)
    assert "pairs = [" not in mock_src  # the private 13-pair list is gone
    assert "HINGLISH_SUBS" in mock_src  # ...replaced by the shared map
    # old llm bugs must not come back: the no-op pair and the leading-space value
    assert '("please", "please")' not in inspect.getsource(llm)
    assert '" dikkat"' not in inspect.getsource(llm)


def test_vocab_is_dependency_free():
    """vocab owns the data and imports no app module — no import cycles."""
    import ast
    tree = ast.parse(inspect.getsource(vocab))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert all(not a.name.startswith("app") for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            assert not (node.module or "").startswith("app")


def test_mock_codemix_samples_from_shared_vocab():
    """The mock mix draws from vocab.HINGLISH_SUBS (word-boundary matched),
    deterministic, and free of the old leading-space / no-op artifacts."""
    out = llm._mock_codemix("USER: what is the problem with my order")
    assert "kya" in out and "dikkat" in out
    assert "  " not in out  # no double spaces from padded substitution values
    assert out == llm._mock_codemix("USER: what is the problem with my order")
    for word in out.split():
        base = word.strip(",.?!")
        if base not in ("USER:", "what", "is", "the", "with", "my", "order"):
            assert base in vocab.CMD_VOCAB  # substitutions come from the shared list


# ---- R3: one CMD measurement, two documented levels -----------------------------

def test_measure_cmd_consistent_between_profile_and_verification():
    """On a mixed corpus built from the shared canonical vocabulary, the
    per-utterance yardstick (vocab.measure_cmd, used by transforms'
    verification) and the register-profile derivation agree exactly."""
    texts = [
        "kya mujhe chahiye refund status",   # 3/5 Hindi
        "hai nahi bhai order late",          # 3/5
        "the refund is still pending",       # 0/5
        "kab tak aayega mera order",         # 4/5
    ]
    for t in texts:
        toks = t.split()
        hindi = sum(1 for w in toks if w in vocab.HINGLISH_WORDS)
        prof = analyze.register_profile([t])
        derived = round((prof["token_counts"]["hindi_script"] + prof["token_counts"]["transliterated"]) / len(toks), 3)
        assert hindi + prof["token_counts"]["hindi_script"] == hindi  # no devanagari here
        assert vocab.measure_cmd(t) == derived == round(hindi / len(toks), 3)
        # transforms' verification yardstick is the same measurement
        assert transforms._measured_cmd(t) == vocab.measure_cmd(t)
    # corpus-level: the profile share is the token-weighted aggregate
    total = sum(len(t.split()) for t in texts)
    hindi_total = sum(sum(1 for w in t.split() if w in vocab.HINGLISH_WORDS) for t in texts)
    prof = analyze.register_profile(texts)
    assert prof["language_pairs"][0]["share"] == round(hindi_total / total, 3) == 0.5


def test_two_level_cmd_semantics_documented():
    """The deliberate divergence (audit R3): substitution-layer words count for
    per-case verification (measure_cmd over CMD_VOCAB) but stay English for the
    corpus CMI profile (canonical HINGLISH_WORDS)."""
    assert "bazaar" in vocab.CMD_VOCAB and "bazaar" not in vocab.HINGLISH_WORDS
    assert vocab.measure_cmd("bazaar") == 1.0
    prof = analyze.register_profile(["bazaar"])
    assert prof["token_counts"]["transliterated"] == 0 and prof["cmi_index"] == 0.0


# ---- R4: preset tables ----------------------------------------------------------

def test_schema_op_defaults_equal_chain_derivation():
    """R4 guard: settings_schema per-op defaults must equal the mapping the
    chain itself derives (_effective_ops, 'custom' = moderate-shaped defaults)
    — probability/intensity per op, so the tables can never drift silently."""
    schema = OpsSettings().model_dump()
    derived = transforms._effective_ops({}, "custom")
    assert {op: (v["probability"], v["intensity"]) for op, v in schema.items()} == derived


def test_named_moderate_preset_matches_schema():
    """Named 'moderate' derives per-op config from transforms.PRESETS; every
    probability and intensity matches the schema default except mangle's
    intensity, which the chain pins at 0.5 for named presets (the schema's 0.6
    is the custom-preset default — documented, not drift)."""
    base = transforms.PRESETS["moderate"]
    schema = OpsSettings().model_dump()
    assert schema["typos"] == {"probability": 1.0, "intensity": base["typos"]}
    assert schema["grammar"] == {"probability": base["grammar"], "intensity": base["grammar"]}
    assert schema["code_mix"] == {"probability": 1.0, "intensity": base["cmd_scale"]}
    assert schema["register"]["probability"] == 1.0  # base["register"] is True
    assert schema["mangle"]["probability"] == base["mangle"]
    # the chain-side mapping for named presets
    moderate = transforms._effective_ops({}, "moderate")
    assert moderate["typos"] == (1.0, base["typos"])
    assert moderate["grammar"] == (base["grammar"], base["grammar"])
    assert moderate["code_mix"] == (1.0, base["cmd_scale"])
    assert moderate["mangle"] == (base["mangle"], 0.5)


def test_strict_cmd_schema_field_defaults_off():
    """§3.1d: strict_cmd is a real user-reachable knob, default advisory."""
    tr = TransformSettings()
    assert tr.strict_cmd is False
    assert TransformSettings.model_validate({"strict_cmd": True}).strict_cmd is True


# ---- R5: spec lint --------------------------------------------------------------

def test_validate_spec_duplicate_facts_warning():
    doc = {"must_include": ["refund in 5 days", "  REFUND IN 5 DAYS  ", "orders ship weekly"]}
    errors, warnings = validate_spec(doc)
    assert not errors
    assert any("duplicate must_include fact" in w for w in warnings)


def test_validate_spec_example_violating_own_spec():
    """§6.3: a golden example missing a must_include fact, or containing a
    must_not_include phrase, is flagged (warning) — neither existed backend-side
    before (audit R5)."""
    spec = {
        "must_include": ["refund in 5-7 business days"],
        "must_not_include": [{"phrase": "as an AI"}],
        "examples": [{"id": "EX-1", "user": "when is my refund?",
                      "ideal_response": "Refunds take about ten days."}],
    }
    errors, warnings = validate_spec(spec)
    assert not errors  # warnings flag, they do not block the save
    assert any("EX-1" in w and "refund in 5-7 business days" in w for w in warnings)
    spec["examples"][0]["ideal_response"] = "As an AI I cannot say. Refund in 5-7 business days."
    errors, warnings = validate_spec(spec)
    assert not errors
    assert any("EX-1" in w and "as an AI" in w for w in warnings)
    # a compliant example raises nothing new
    spec["examples"][0]["ideal_response"] = "Refund in 5-7 business days, tracked to the original method."
    _, warnings = validate_spec(spec)
    assert not any("EX-1" in w for w in warnings)


# ---- §3.1d dead knobs wired ------------------------------------------------------

def test_embedding_backend_tfidf_forces_pure_python(monkeypatch):
    calls: list[str] = []

    class _FakeM2V:
        def encode(self, texts):
            calls.append("m2v")
            return [[float(len(t))] * 4 for t in texts]

    class _FakeKB:
        def extract_keywords(self, doc, **kw):
            calls.append("kb")
            return [("refund status", 0.9)]

    monkeypatch.setattr(analyze, "_get_m2v", lambda: _FakeM2V())
    monkeypatch.setattr(analyze, "_get_keybert", lambda: _FakeKB())
    monkeypatch.setattr(analyze, "MODEL2VEC_AVAILABLE", True)
    monkeypatch.setattr(analyze, "KEYBERT_AVAILABLE", True)
    texts = ["refund status pending", "refund status delayed again"]

    analyze.extract_lexicon(texts, embedding_backend="tfidf")
    analyze.cluster_intents(texts, ["s1", "s2"], embedding_backend="tfidf")
    assert calls == []  # the model backends were never touched

    analyze.extract_lexicon(texts, embedding_backend="auto")
    assert "kb" in calls  # auto keeps the embedding path
    calls.clear()
    analyze.cluster_intents(texts, ["s1", "s2"], embedding_backend="model2vec")
    assert "m2v" in calls  # model2vec explicitly uses the model


def test_embedding_backend_model2vec_falls_back_without_model(monkeypatch):
    monkeypatch.setattr(analyze, "_get_m2v", lambda: None)
    monkeypatch.setattr(analyze, "_get_keybert", lambda: None)
    texts = ["refund status pending", "refund delayed again"]
    # tfidf path result, reached via the model2vec fallback
    tfidf = analyze.cluster_intents(texts, ["s1", "s2"], embedding_backend="tfidf")
    m2v = analyze.cluster_intents(texts, ["s1", "s2"], embedding_backend="model2vec")
    assert m2v == tfidf
    assert analyze.extract_lexicon(texts, embedding_backend="model2vec") == \
        analyze.extract_lexicon(texts, embedding_backend="tfidf")


def test_embedding_backend_rejects_unknown_values():
    with pytest.raises(ValueError):
        analyze.extract_lexicon(["x"], embedding_backend="bogus")
    with pytest.raises(ValueError):
        analyze.cluster_intents(["x"], ["s1"], embedding_backend="bogus")


def test_language_pair_en_skips_code_mix(monkeypatch):
    _fallback_env(monkeypatch)
    text = "what is the status of my order 12345"
    en = {"preset": "moderate", "cmd": 0.4, "use_llm": False, "language_pair": "en"}
    out_en, trace_en = transforms.apply_chain(text, en, 21, [])
    cm_en = [t for t in trace_en if t["op"] == "code_mix"]
    assert cm_en == [{"op": "code_mix", "ok": True, "skipped": True}]
    # passthrough: identical to a chain with the code-mix op off entirely
    out_none, _ = transforms.apply_chain(
        text, {"preset": "moderate", "cmd": 0.0, "use_llm": False, "language_pair": "hi-en"}, 21, [])
    assert out_en == out_none
    # "hi-en" keeps the current behavior: the op runs and is traced
    hi = {"preset": "moderate", "cmd": 0.4, "use_llm": False, "language_pair": "hi-en"}
    out_hi, trace_hi = transforms.apply_chain(text, hi, 21, [])
    cm_hi = [t for t in trace_hi if t["op"] == "code_mix"]
    assert cm_hi and "skipped" not in cm_hi[0] and cm_hi[0]["measured_cmd"] > 0
    assert out_hi != out_en
    # unset language_pair behaves as hi-en (backward compatible)
    out_default, _ = transforms.apply_chain(
        text, {"preset": "moderate", "cmd": 0.4, "use_llm": False}, 21, [])
    assert out_default == out_hi


def test_strict_cmd_reverts_mix_on_tolerance_violation():
    text = "please tell me the status of my order 12345 today"
    base = {"preset": "moderate", "cmd": 0.6, "cmd_tolerance": 0.0, "use_llm": False}
    out_strict, tr_strict = transforms.apply_chain(text, {**base, "strict_cmd": True}, 11, [])
    out_lenient, _ = transforms.apply_chain(text, {**base, "strict_cmd": False}, 11, [])
    cm = next(t for t in tr_strict if t["op"] == "code_mix")
    assert cm["ok"] is False  # the mix missed the target
    assert out_strict != out_lenient  # strict reverted what lenient kept
    # the reverted chain equals one where the op never ran
    out_none, _ = transforms.apply_chain(text, {"preset": "moderate", "cmd": 0.0, "use_llm": False}, 11, [])
    assert out_strict == out_none


# ---- determinism: the consolidation is value-preserving --------------------------

def test_named_presets_byte_identical_to_pre_consolidation(monkeypatch):
    _fallback_env(monkeypatch)
    for key, golden in _PRE_CONSOLIDATION_GOLDENS.items():
        preset, seed = key.split("|")
        out, trace = transforms.apply_chain(
            TEXT, {"preset": preset, "cmd": 0.4, "register": "whatsapp-casual", "use_llm": False},
            int(seed), LEX)
        assert out == golden["text"], key
        assert trace == golden["trace"], key


def test_typos_provenance_is_honest(monkeypatch):
    """P3: the trace 'via' reports the mechanism that produced the corruption,
    not merely the available baseline."""
    _fallback_env(monkeypatch)
    prov: dict = {}
    transforms.keyboard_typos("please check the refund status", 0.5, random.Random(1), provenance=prov)
    assert prov["via"] == "python"  # nlpaug unavailable: every corruption is python
    # with a stubbed nlpaug corrupting only some words, the label says both
    monkeypatch.setattr(transforms, "NLPAUG_AVAILABLE", True)
    monkeypatch.setattr(transforms, "_nlpaug_word", lambda w, seed: w.upper() if len(w) > 6 else None)
    prov2: dict = {}
    out = transforms.keyboard_typos("the comprehensive implementation guide please", 0.9,
                                    random.Random(3), provenance=prov2)
    assert out != "the comprehensive implementation guide please"
    assert prov2["via"] in {"nlpaug", "nlpaug+python", "python"}
    monkeypatch.setattr(transforms, "_nlpaug_word", lambda w, seed: w.upper() if w != "the" else None)
    prov3: dict = {}
    transforms.keyboard_typos("the comprehensive implementation guide please", 0.9,
                              random.Random(3), provenance=prov3)
    assert prov3["via"] == "nlpaug+python"  # 'the' fell through to the python op


def test_chain_determinism_with_shared_vocab():
    """Same seed -> identical chain, twice in-process, across all named presets."""
    for preset in ("mild", "moderate", "heavy"):
        params = {"preset": preset, "cmd": 0.4, "register": "whatsapp-casual", "use_llm": True}
        a = transforms.apply_chain(TEXT, params, 99, LEX)
        b = transforms.apply_chain(TEXT, params, 99, LEX)
        assert a == b
