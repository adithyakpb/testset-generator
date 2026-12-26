"""Generation prompt tests (design 05 §5.4/§5.7, 06 §6.2): drafting and
expected-response prompts must carry the compiled spec constraints and few-shot
anchors, and stay mock-compatible (literal TERMS line, "- " fact bullets)."""
import pytest

from app.core import generate, llm
from app.core.demo import DEMO_SPEC

CTX = {
    "lexicon_terms": [{"term": "return", "typo_forms": ["retrun"]}, {"term": "refund", "typo_forms": []}],
    "register_profile": {"default_cmd": 0.35},
    "personas": generate.PERSONAS,
}
INTENT = {"id": "int_test", "label": "return_policy",
          "top_terms": ["return", "refund", "order"], "exemplar_ids": ["s1", "s2"]}


@pytest.fixture()
def capture(monkeypatch):
    """Record every (system, user) pair; delegate to the deterministic mock."""
    calls = []

    def spy(system, user):
        calls.append((system, user))
        return llm.MockProvider().complete(system, user)

    monkeypatch.setattr(llm, "complete", spy)
    return calls


def test_draft_prompt_terms_constraints_anchors(capture):
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42)
    assert len(capture) == 2  # one drafting call + one expected-response call
    system, user = capture[0]
    # mock compat: literal TERMS line first
    assert user.startswith("TERMS: return, refund, order")
    assert "PERSONA:" in user and "REGISTER:" in user and "CMD:" in user
    # compiled spec constraints live in the system prompt (§6.2a)
    assert "[RESPONSE SPEC v1]" in system and "MUST INCLUDE" in system and "TONE" in system
    # register guide + drafting role present (§5.4)
    assert "whatsapp-casual" in system and "customer" in system.lower()
    # few-shot anchors injected (§5.7)
    assert "EXAMPLES:" in user
    assert "kya main 40 din baad return kar sakta hoon?" in user


def test_expected_prompt_must_include_bullets(capture):
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42)
    system, user = capture[1]
    assert "EXPECTED RESPONSE" in system
    # must-include facts as "- " bullets — what the mock parses
    assert "- return window is 30 days from delivery" in user
    assert "- refund goes to original payment method within 5-7 business days" in user
    assert "TONE:" in user and "STRUCTURE:" in user
    assert "EXAMPLES:" in user
    assert "so this order is not eligible" in user  # anchor ideal side
    assert "WHY:" in user  # anchor rationale carried through


def test_mock_routing_contract(capture):
    """llm._intent_of keys on system-prompt substrings; prompts must keep the
    markers intact or the mock misroutes (query vs expected vs transforms)."""
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42)
    draft_system, _ = capture[0]
    exp_system, _ = capture[1]
    assert "EXPECTED RESPONSE" in exp_system
    assert "EXPECTED RESPONSE" not in draft_system
    assert "code-mix" not in draft_system


def test_mock_cases_plausible_and_complete(capture):
    cases = generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 2, 7)
    assert len(cases) == 2
    for c in cases:
        for k in ("kind", "intent_cluster_id", "intent_label", "persona", "cmd", "register",
                  "turns", "expected", "seed_ids", "seed", "variant_mode"):
            assert k in c, k
        assert c["kind"] == "single_turn"
        assert c["turns"][0]["role"] == "user" and c["turns"][0]["text"]
        assert c["cmd"] == 0.35
        assert c["expected"]["spec_version"] == 1
        assert c["expected"]["assertions"]
        assert c["seed_ids"] == ["s1", "s2"]
        # mock writes the must-include facts into the response
        assert "30 days" in c["expected"]["response"]
        assert "5-7 business days" in c["expected"]["response"]


def test_determinism_same_seed_same_prompts(capture):
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 2, 42)
    first = list(capture)
    capture.clear()
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 2, 42)
    assert first == capture


def test_variant_modes(capture):
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42, variant_mode="edge_case")
    _edge_system, edge_user = capture[0]
    assert "VARIANT: edge_case" in edge_user
    capture.clear()
    generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42)  # default = paraphrase
    _, para_user = capture[0]
    assert "VARIANT: paraphrase" in para_user
    assert edge_user != para_user
    capture.clear()
    cases = generate.generate_single_turn(CTX, DEMO_SPEC, INTENT, 1, 42, variant_mode="negative")
    assert "VARIANT: negative" in capture[0][1]
    assert cases[0]["variant_mode"] == "negative"


def test_anchors_bounded_and_intent_ranked(capture):
    spec = dict(DEMO_SPEC)
    spec["examples"] = [
        {"id": f"EX-{i}", "intent": "return_policy" if i < 2 else "other",
         "user": f"user variant {i}", "ideal_response": f"ideal {i}", "why": "w"}
        for i in range(5)
    ]
    generate.generate_single_turn(CTX, spec, INTENT, 1, 42)
    _, draft_user = capture[0]
    assert draft_user.count("USER: ") == generate.MAX_ANCHORS
    _, exp_user = capture[1]
    assert exp_user.count("IDEAL RESPONSE: ") == generate.MAX_ANCHORS
    # intent-matching anchors rank first (§5.7)
    assert draft_user.index("USER: user variant 0") < draft_user.index("USER: user variant 2")


def test_anchor_ranking_helper():
    anchors = [{"intent": "other", "user": "a"}, {"intent": "return_policy", "user": "b"}, {"user": "c"}]
    ranked = generate._rank_anchors(anchors, "return_policy")
    assert ranked[0]["user"] == "b"


def test_spec_without_examples_or_facts(capture):
    bare = {"version": 2, "must_include": [], "tone": {}, "structure": {}, "examples": []}
    cases = generate.generate_single_turn(CTX, bare, INTENT, 1, 42)
    _, draft_user = capture[0]
    assert "EXAMPLES:" not in draft_user
    _, exp_user = capture[1]
    assert "- " not in exp_user  # no fact bullets when the spec has none
    assert cases[0]["expected"]["spec_version"] == 2
    assert cases[0]["expected"]["response"]  # mock still answers plausibly
