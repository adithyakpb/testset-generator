"""Upgrade tests for the transform chain (design 05 §5.5, RESEARCH §2.1/§2.2):
determinism, offline fallbacks, ATA weighting, CMD measurement, transliteration
guard, validators. Zero optional deps required — every test runs on fallbacks.
"""
import random
import re

import pytest

from app.core import llm, transforms

TEXT = "Hello, I want to know what is the status of my order 12345"
LEX = [{"term": "order", "typo_forms": ["odr"]}, {"term": "status", "typo_forms": ["sttus"]}]
OP_ORDER = ["typos", "grammar", "code_mix", "register", "mangle"]


def test_determinism_same_seed_mock_llm():
    params = {"preset": "moderate", "cmd": 0.4, "register": "whatsapp-casual", "use_llm": True}
    t1, tr1 = transforms.apply_chain(TEXT, params, 1234, LEX)
    t2, tr2 = transforms.apply_chain(TEXT, params, 1234, LEX)
    assert t1 == t2 and tr1 == tr2


def test_determinism_same_seed_fallback(monkeypatch):
    monkeypatch.setattr(transforms, "NLPAUG_AVAILABLE", False)
    monkeypatch.setattr(transforms, "INDIC_TRANSLIT_AVAILABLE", False)
    params = {"preset": "heavy", "cmd": 0.5, "register": "whatsapp-casual", "use_llm": False}
    t1, tr1 = transforms.apply_chain(TEXT, params, 77, LEX)
    t2, tr2 = transforms.apply_chain(TEXT, params, 77, LEX)
    assert t1 == t2 and tr1 == tr2
    assert not re.search(r"[\u0900-\u097F]", t1)
    assert t1 != TEXT or tr1  # something happened, or decisions were logged


def test_fallback_path_with_all_optional_deps_off(monkeypatch):
    """Zero optional deps + LLM off: chain still runs end-to-end via fallbacks."""
    monkeypatch.setattr(transforms, "NLPAUG_AVAILABLE", False)
    monkeypatch.setattr(transforms, "INDIC_TRANSLIT_AVAILABLE", False)
    params = {"preset": "heavy", "cmd": 0.4, "register": "whatsapp-casual", "use_llm": False}
    out, trace = transforms.apply_chain(TEXT, params, 5, LEX)
    assert isinstance(out, str) and out
    ops = [t["op"] for t in trace]
    assert set(ops) <= set(OP_ORDER)
    cm = [t for t in trace if t["op"] == "code_mix"]
    assert cm and cm[0]["via"] == "fallback" and cm[0]["measured_cmd"] >= 0
    ty = [t for t in trace if t["op"] == "typos"]
    assert ty and ty[0]["via"] == "python"
    gr = [t for t in trace if t["op"] == "grammar"]  # heavy preset fires it for this seed
    assert gr and gr[0]["via"] == "fallback"


def test_typos_fallback_when_nlpaug_off(monkeypatch):
    monkeypatch.setattr(transforms, "NLPAUG_AVAILABLE", False)
    out = transforms.keyboard_typos("hello world this is a test", 0.5, random.Random(1))
    assert out != "hello world this is a test"


@pytest.mark.skipif(not transforms.NLPAUG_AVAILABLE, reason="nlpaug not installed")
def test_nlpaug_baseline_path_deterministic():
    base = "please check the refund status of my order 12345 now"
    a = transforms.keyboard_typos(base, 0.3, random.Random(5), lexicon_terms=LEX)
    b = transforms.keyboard_typos(base, 0.3, random.Random(5), lexicon_terms=LEX)
    assert a == b and a != base


def test_ata_importance_weights():
    lex = transforms._lex_tokens(LEX)
    assert transforms._word_weight("order", lex) > transforms._word_weight("package", lex)
    assert transforms._word_weight("package", lex) > transforms._word_weight("the", lex) > 0
    # digit IDs are spared rather than targeted: corrupting them would silently
    # break required entities (validate() keeps the digit exemption by design)
    assert transforms._word_weight("the", lex) < transforms._word_weight("12345", lex) < transforms._word_weight("package", lex)
    assert transforms._word_weight("is", lex) == 0.0  # too short -> never hit


def test_typos_prefer_important_words():
    """Behavioral ATA check over fixed seeds: lexicon words are corrupted far
    more often than function words; too-short words are never corrupted."""
    text = "please check the refund status is ok now"
    lex = [{"term": "refund"}]
    orig = text.split(" ")
    hits = {w: 0 for w in orig}
    for s in range(60):
        out = transforms.keyboard_typos(text, 0.5, random.Random(s), lexicon_terms=lex).split(" ")
        assert len(out) == len(orig)  # ops never add/remove words
        for _i, (a, b) in enumerate(zip(orig, out, strict=True)):
            if a != b:
                hits[a] += 1
    assert hits["is"] == 0 and hits["ok"] == 0  # zero-weight tokens untouched
    assert hits["refund"] >= 30
    assert hits["refund"] > 2 * hits["the"]
    assert hits["refund"] > 2 * hits["please"]


def test_cmd_measurement_sanity():
    base = "what is the status please help me quickly"
    assert transforms._measured_cmd(base) == 0.0
    mixed, m = transforms.code_mix(base, 0.5, use_llm=False)
    assert mixed != base and 0 < m <= 1 and m > transforms._measured_cmd(base)
    _mixed2, m2 = transforms.code_mix(base, 0.9, use_llm=False)
    assert m2 >= m  # higher target mixes at least as much


def test_existing_hinglish_counts_toward_budget():
    en, m_en = transforms.code_mix("what is the status of my order", 0.3, use_llm=False)
    hi, m_hi = transforms.code_mix("kya is the status of my order", 0.3, use_llm=False)
    assert m_en > 0 and m_hi > 0
    changed_en = sum(1 for a, b in zip(en.split(), ["what", "is", "the", "status", "of", "my", "order"], strict=False) if a != b)
    changed_hi = sum(1 for a, b in zip(hi.split(), ["kya", "is", "the", "status", "of", "my", "order"], strict=False) if a != b)
    assert changed_hi < changed_en  # pre-existing Hinglish reduces the budget


def test_cmd_tolerance_logic_in_chain():
    params = {"preset": "moderate", "cmd": 0.6, "cmd_tolerance": 0.0, "strict_cmd": True, "use_llm": False}
    _, trace = transforms.apply_chain("please tell me the status of my order 12345 today", params, 11, [])
    cm = [t for t in trace if t["op"] == "code_mix"]
    assert cm
    e = cm[0]
    assert e["ok"] == (abs(e["measured_cmd"] - e["target"]) <= 0.0)


def test_transliteration_guard_noop_without_package(monkeypatch):
    monkeypatch.setattr(transforms, "INDIC_TRANSLIT_AVAILABLE", False)
    dev = "मेरा order क्या है"
    assert transforms._transliterate_roman(dev) == dev
    # LLM path returning Devanagari also stays untouched when the package is missing
    monkeypatch.setattr(llm, "complete", lambda s, u: "मेरा order क्या है")
    out, m = transforms.code_mix("what is the status of my order", 0.4, use_llm=True)
    assert out == "मेरा order क्या है" and m > 0


@pytest.mark.skipif(not transforms.INDIC_TRANSLIT_AVAILABLE, reason="indic-transliteration not installed")
def test_transliteration_romanizes_devanagari():
    out = transforms._transliterate_roman("मेरा order क्या है")
    assert not re.search(r"[\u0900-\u097F]", out)
    assert "order" in out and "kya" in out


def test_validator_catches_destroyed_text():
    orig = "hey my order 12345 is still missing please check the refund status"
    v = transforms.validate("hey my order is still missing please check the status", orig, ["refund"])
    assert not v["ok"] and any(r.startswith("entity lost") for r in v["reasons"])
    v2 = transforms.validate("hi", orig, [])
    assert not v2["ok"] and any("short" in r for r in v2["reasons"])
    assert transforms.validate(orig, orig, ["12345"])["ok"]


def test_trace_shapes_and_op_order():
    _, trace = transforms.apply_chain(TEXT, {"preset": "heavy", "cmd": 0.5, "use_llm": False}, 9, LEX)
    ops = [t["op"] for t in trace]
    assert ops == [o for o in OP_ORDER if o in ops]  # execution order preserved
    for t in trace:
        assert isinstance(t["ok"], bool)
    ty = next(t for t in trace if t["op"] == "typos")
    assert ty["via"] in {"python", "nlpaug", "nlpaug+python"}  # per-word provenance


def test_signature_and_preset_compat():
    assert set(transforms.PRESETS) >= {"mild", "moderate", "heavy"}
    assert isinstance(transforms.keyboard_typos("hello world this is a test", 0.5, random.Random(1)), str)
    g, via = transforms.grammar_degrade("What is the status of my order", 0.5, use_llm=False)
    assert via == "fallback" and isinstance(g, str)
    out, m = transforms.code_mix("please help me quickly", 0.4, use_llm=False)
    assert isinstance(out, str) and isinstance(m, float)
    assert isinstance(transforms.register_shift("Where is my order?", "whatsapp-casual", random.Random(3)), str)
    out, via = transforms.grammar_degrade("What is the status", 0.5, use_llm=True)
    assert via == "llm"  # mock provider answers


def test_substitution_map_size_and_shape():
    assert len(transforms.HINGLISH_SUBS) >= 250
    assert all(re.fullmatch(r"[a-z']+", k) for k in transforms.HINGLISH_SUBS)
    assert all(v and " " not in v and re.fullmatch(r"[a-z]+", v) for v in transforms.HINGLISH_SUBS.values())
