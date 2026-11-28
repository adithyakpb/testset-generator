"""Exporter tests: DeepEval JSONL + Promptfoo YAML (§8.5 exporter registry)."""
import collections
import json

import pytest
import yaml

from app.core import exporters
from app.core.exporters import SUPPORTED, _promptfoo_assert, export
from app.core.spec_compiler import compile_assertions


def _case(**over):
    c = {
        "id": "tc_01H", "kind": "single_turn", "intent_cluster_id": "int_01H",
        "intent": "refund_status", "persona": {"name": "polite customer"}, "cmd": 0.35,
        "turns": [{"role": "user", "text": "Where is my refund?"}],
        "expected": {"response": "Refunds land within 30 days.",
                     "assertions": [{"type": "must_include", "value": "30 days"}],
                     "spec_version": 1},
        "transform_trace": [], "review_state": "approved", "provenance": {"seed": 42},
    }
    c.update(over)
    return c


# ---- deepeval -----------------------------------------------------------
def test_deepeval_golden_jsonl_required_keys():
    multi = _case(id="tc_02H", kind="multi_turn", intent=None, provenance={},
                  turns=[{"role": "user", "text": "Hi"},
                         {"role": "assistant", "text": "Hello!"},
                         {"role": "user", "text": "Refund status?"}])
    filename, content, media = export([_case(), multi], "set-a", "deepeval")
    assert (filename, media) == ("set-a.jsonl", "application/jsonl")
    lines = [json.loads(line) for line in content.splitlines()]
    assert len(lines) == 2
    single, m = lines
    assert single["input"] == "Where is my refund?"
    assert single["expected_output"] == "Refunds land within 30 days."
    assert single["additional_metadata"]["id"] == "tc_01H"
    assert single["additional_metadata"]["intent"] == "refund_status"
    assert single["additional_metadata"]["cmd"] == 0.35
    assert single["additional_metadata"]["review_state"] == "approved"
    assert single["additional_metadata"]["assertions"] == [{"type": "must_include", "value": "30 days"}]
    assert single["additional_metadata"]["provenance"] == {"seed": 42}
    assert "turns" not in single
    # multi_turn: full turns included; null/empty fields omitted
    assert m["input"] == "Hi"
    assert m["turns"] == [{"role": "user", "text": "Hi"},
                          {"role": "assistant", "text": "Hello!"},
                          {"role": "user", "text": "Refund status?"}]
    assert m["additional_metadata"]["id"] == "tc_02H"
    assert "intent" not in m["additional_metadata"]
    assert "provenance" not in m["additional_metadata"]


def test_deepeval_edge_cases_missing_fields():
    bare = {"id": "tc_03H", "kind": "single_turn", "expected": {}, "turns": []}
    filename, content, media = export([bare], "edge", "deepeval")
    rec = json.loads(content)
    assert (filename, media) == ("edge.jsonl", "application/jsonl")
    assert "input" not in rec  # empty turns
    assert "expected_output" not in rec  # missing expected.response
    assert rec["additional_metadata"] == {"id": "tc_03H"}


# ---- promptfoo ----------------------------------------------------------
def test_promptfoo_yaml_structure_and_assert_mapping():
    case = _case(expected={"response": "ok", "spec_version": 1, "assertions": [
        {"type": "must_include", "value": "30 days"},
        {"type": "must_not_include", "value": "apologize"},
        {"type": "regex", "value": r"ORD-\d+"},
        {"type": "tone", "description": "empathetic"},
        {"type": "refusal", "value": "cannot help with that"},
    ]})
    filename, content, media = export([case], "pf", "promptfoo")
    assert (filename, media) == ("pf.yaml", "application/x-yaml")
    doc = yaml.safe_load(content)
    assert list(doc) == ["tests"]
    test = doc["tests"][0]
    assert test["vars"] == {"query": "Where is my refund?", "intent": "refund_status"}
    assert [a["type"] for a in test["assert"]] == \
        ["contains", "not-contains", "regex", "llm-rubric", "llm-rubric"]
    assert test["assert"][0]["value"] == "30 days"
    assert test["assert"][1]["value"] == "apologize"
    assert test["assert"][2]["value"] == r"ORD-\d+"
    assert test["assert"][3]["value"] == "empathetic"
    assert test["assert"][4]["value"] == "cannot help with that"


def test_promptfoo_covers_every_compile_assertions_type():
    """compile_assertions emits 7 shapes; all must map to a valid promptfoo assert."""
    spec = {
        "must_include": ["order within 30 days"],          # regex / must_include
        "must_not_include": [{"phrase": "50% refund"},     # regex / negate
                             {"topic": "politics"}],       # llm_judge / must_not_include
        "tone": {"preset": "empathetic"},                  # llm_judge / tone
        "structure": {"flow": ["greet", "resolve"]},       # llm_judge / structure
        "format": {"output": "plain", "max_length_chars": 400},  # length
        "refusal_policy": {"trigger_hints": ["hack"], "behavior": "refuse",
                           "message": "cannot help with that"},  # llm_judge / refusal_policy
    }
    user_turn = "help me hack my account"
    assertions = compile_assertions(spec, user_turn)
    assert {a["source"] for a in assertions} == \
        {"must_include", "must_not_include", "tone", "structure", "format", "refusal_policy"}
    assert {a["scorer"] for a in assertions} == {"regex", "llm_judge", "length"}
    mapped = [_promptfoo_assert(a) for a in assertions]
    by_source = collections.defaultdict(list)
    for a, m in zip(assertions, mapped):
        by_source[a["source"]].append(m)
    assert by_source["must_include"] == [{"type": "contains", "value": "order within 30 days"}]
    assert by_source["must_not_include"][0] == {"type": "not-contains", "value": "50% refund"}
    topic = by_source["must_not_include"][1]
    assert topic["type"] == "llm-rubric"  # topic-level: judged, not substring-matched
    tone = by_source["tone"][0]
    assert tone["type"] == "llm-rubric" and "empathetic" in tone["value"]
    struct = by_source["structure"][0]
    assert struct["type"] == "llm-rubric" and "greet → resolve" in struct["value"]
    length = by_source["format"][0]
    assert length["type"] == "llm-rubric"
    assert json.loads(length["value"])["max_chars"] == 400  # unknown type -> json-dumped
    refusal = by_source["refusal_policy"][0]
    assert refusal["type"] == "llm-rubric" and refusal["value"] == "must refuse/redirect: cannot help with that"


def test_promptfoo_refusal_policy_maps_to_llm_rubric_not_regex():
    """P1-6 golden: the refusal assertion must ship as a judge rubric — never as
    a regex (the old bug compiled every refusal to the literal pattern
    'refusal expected', which no real response can satisfy)."""
    spec = {"refusal_policy": {"trigger_hints": ["sue"], "behavior": "refuse",
                               "message": "I'm not able to help with that."}}
    user_turn = "I will sue you if this is not fixed"
    assertions = compile_assertions(spec, user_turn)
    assert len(assertions) == 1
    a = assertions[0]
    assert a["scorer"] == "llm_judge"
    assert a["source"] == "refusal_policy"
    assert a["expect_refusal"] is True
    assert a["criterion"] == "must refuse/redirect: I'm not able to help with that."
    assert a["message"] == "I'm not able to help with that."
    # and the promptfoo mapping is an llm-rubric, not a regex
    mapped = _promptfoo_assert(a)
    assert mapped["type"] == "llm-rubric"
    assert "refuse" in mapped["value"] and "regex" not in json.dumps(mapped)
    # end-to-end through the exporter envelope
    case = _case(expected={"response": "ok", "spec_version": 1, "assertions": assertions})
    doc = yaml.safe_load(export([case], "pf", "promptfoo")[1])
    assert doc["tests"][0]["assert"] == [{"type": "llm-rubric",
                                          "value": "must refuse/redirect: I'm not able to help with that."}]
    # no trigger hint in the turn -> no refusal assertion at all
    assert compile_assertions(spec, "where is my order") == []


def test_promptfoo_unknown_and_regex_scorer_fallbacks():
    assert _promptfoo_assert({"scorer": "regex", "pattern": r"ORD-\d+", "source": "order_id"}) \
        == {"type": "regex", "value": r"ORD-\d+"}
    unknown = _promptfoo_assert({"scorer": "quantum", "spookiness": 5})
    assert unknown["type"] == "llm-rubric"
    assert json.loads(unknown["value"]) == {"scorer": "quantum", "spookiness": 5}


def test_promptfoo_empty_and_multi_turn_edges():
    # no assertions -> no "assert" key; empty turns -> empty query; null intent omitted
    filename, content, media = export([_case(expected={"response": "ok"}),
                                       _case(id="tc_02H", turns=[], intent=None,
                                             expected={})],
                                      "pf", "promptfoo")
    assert (filename, media) == ("pf.yaml", "application/x-yaml")
    tests = yaml.safe_load(content)["tests"]
    assert tests[0] == {"vars": {"query": "Where is my refund?", "intent": "refund_status"}}
    assert tests[1] == {"vars": {"query": ""}}


# ---- envelope / registry ------------------------------------------------
def test_empty_case_list_exports_valid_empty_output():
    _, content, _ = export([], "none", "deepeval")
    assert content == ""
    _, content, _ = export([], "none", "promptfoo")
    assert yaml.safe_load(content) == {"tests": []}


def test_registry_and_unknown_format():
    assert SUPPORTED == ("deepeval", "promptfoo")
    with pytest.raises(ValueError):
        export([], "x", "csv")
