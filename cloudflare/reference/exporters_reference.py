"""Export formats: DeepEval JSONL + Promptfoo YAML.

Plugin in the Exporter registry (docs/design/08-cross-cutting.md §8.5):
``export(cases, name, format) -> (filename, content, media_type)`` — the same
envelope the router's jsonl/csv branch returns. Input case dicts are the
``_case_out`` shape produced by the API. Pure functions: no DB, no LLM.
"""
import json
import re

import yaml

SUPPORTED = ("deepeval", "promptfoo")

_MEDIA_TYPES = {"deepeval": "application/jsonl", "promptfoo": "application/x-yaml"}


def export(cases: list[dict], name: str, format: str) -> tuple[str, str, str]:
    if format not in SUPPORTED:
        raise ValueError(f"format must be one of: {'|'.join(SUPPORTED)}")
    if format == "deepeval":
        content = "\n".join(json.dumps(_deepeval_record(c), default=str) for c in cases)
        return f"{name}.jsonl", content, _MEDIA_TYPES[format]
    content = yaml.safe_dump(_promptfoo_doc(cases), sort_keys=False,
                             default_flow_style=False, allow_unicode=True, width=4096)
    return f"{name}.yaml", content, _MEDIA_TYPES[format]


# ---- deepeval ----------------------------------------------------------
def _first_user_text(turns: list[dict] | None) -> str | None:
    for t in turns or []:
        if t.get("role") == "user":
            return t.get("text")
    return turns[0].get("text") if turns else None


def _deepeval_record(case: dict) -> dict:
    turns = case.get("turns") or []
    expected = case.get("expected") or {}
    rec = {"input": _first_user_text(turns), "expected_output": expected.get("response")}
    rec = {k: v for k, v in rec.items() if v}
    meta = {"id": case.get("id"), "intent": case.get("intent"), "cmd": case.get("cmd"),
            "review_state": case.get("review_state"),
            "assertions": expected.get("assertions") or [],
            "provenance": case.get("provenance") or {}}
    meta = {k: v for k, v in meta.items() if v not in (None, [], {})}
    if case.get("kind") == "multi_turn" and turns:
        rec["turns"] = turns
    if meta:
        rec["additional_metadata"] = meta
    return rec


# ---- promptfoo ---------------------------------------------------------
def _phrase(pattern: str) -> str:
    """Undo re.escape on a must_include/must_not_include pattern (first alternate)."""
    return re.sub(r"\\(.)", r"\1", pattern.split("|", 1)[0])


def _dump(a: dict) -> str:
    return json.dumps(a, sort_keys=True, default=str)


def _canonical(a: dict) -> tuple[str, str | None]:
    """Normalize an assertion to (type, value). Accepts both the {"type", "value"}
    shape and every shape compile_assertions() emits (scorer-based)."""
    if "type" in a:
        v = a.get("value", a.get("description", a.get("criterion")))
        return str(a["type"]), v if v is not None else _dump(a)
    scorer, src = str(a.get("scorer") or ""), str(a.get("source") or "")
    if scorer == "regex":
        pattern = str(a.get("pattern") or "")
        if a.get("negate") and src == "must_not_include":
            return "must_not_include", _phrase(pattern)
        if src == "must_include":
            return "must_include", _phrase(pattern)
        if src == "refusal_policy":
            return "refusal", a.get("message") or _dump(a)
        return "regex", pattern
    if scorer == "llm_judge":
        return ("tone" if src == "tone" else
                "structure" if src == "structure" else "llm_rubric"), a.get("criterion")
    return scorer or "unknown", None


_LLM_RUBRIC_TYPES = {"tone", "structure", "refusal", "llm_rubric"}


def _promptfoo_assert(a: dict) -> dict:
    t, v = _canonical(a)
    if t == "must_include":
        return {"type": "contains", "value": v}
    if t == "must_not_include":
        return {"type": "not-contains", "value": v}
    if t == "regex":
        return {"type": "regex", "value": v}
    if t in _LLM_RUBRIC_TYPES and v is not None:
        return {"type": "llm-rubric", "value": v}
    return {"type": "llm-rubric", "value": _dump(a)}  # unknown type -> json dump


def _promptfoo_doc(cases: list[dict]) -> dict:
    tests = []
    for case in cases:
        test = {"vars": {"query": _first_user_text(case.get("turns")) or ""}}
        if case.get("intent"):
            test["vars"]["intent"] = case.get("intent")
        asserts = [_promptfoo_assert(a)
                   for a in (case.get("expected") or {}).get("assertions") or []]
        if asserts:
            test["assert"] = asserts
        tests.append(test)
    return {"tests": tests}
