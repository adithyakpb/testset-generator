"""Integration knobs on detect_and_anonymize (design §5.2 / §8.6): entity_types,
use_presidio, confidence_threshold, and conversation context — the settings the
schema exposes must actually reach the engine."""
import re

import pytest

from app.core import anonymize


_TEXT = "contact me at riya@example.com or call 9876543210 about order #12345"


def test_entity_types_filters_kinds():
    out, spans = anonymize.detect_and_anonymize(_TEXT, entity_types=["email"])
    assert "riya@example.com" not in out
    assert "9876543210" in out          # phone untouched
    assert "12345" in out               # order id untouched
    assert [s["type"] for s in spans] == ["email"]


def test_entity_types_default_keeps_all():
    out, _ = anonymize.detect_and_anonymize(_TEXT)
    assert "riya@example.com" not in out
    assert "9876543210" not in out


def test_use_presidio_false_forces_regex_path(monkeypatch):
    """Even with a built engine, use_presidio=False must produce regex-path output.
    Text has NO regex name trigger (NAME_RE needs 'my name is' etc.) so only the
    presidio stub can flag it."""
    class _Hit:
        def __init__(self, start, end):
            self.entity_type, self.start, self.end, self.score = "PERSON", start, end, 0.9

    class _StubEngine:
        def analyze(self, text, language, entities, context=None):
            m = re.search(r"Riya", text)
            return [_Hit(m.start(), m.end())] if m else []

    text = "Riya here, I need help with my order"
    monkeypatch.setattr(anonymize, "_analyzer", (_StubEngine(), ["PERSON"]))
    monkeypatch.setattr(anonymize, "_analyzer_failed", False)
    with_presidio, _ = anonymize.detect_and_anonymize(text)
    without, _ = anonymize.detect_and_anonymize(text, use_presidio=False)
    assert "Riya" not in with_presidio   # stub engine flags the name
    assert "Riya" in without             # regex path has no name hit here


def test_confidence_threshold_gates_presidio_hits(monkeypatch):
    class _Hit:
        def __init__(self, start, end, score):
            self.entity_type, self.start, self.end, self.score = "PERSON", start, end, score

    class _StubEngine:
        def analyze(self, text, language, entities, context=None):
            m = re.search(r"Riya", text)
            return [_Hit(m.start(), m.end(), 0.45)] if m else []

    text = "Riya here, I need help with my order"
    monkeypatch.setattr(anonymize, "_analyzer", (_StubEngine(), ["PERSON"]))
    monkeypatch.setattr(anonymize, "_analyzer_failed", False)
    strict, _ = anonymize.detect_and_anonymize(text, confidence_threshold=0.5)
    lenient, _ = anonymize.detect_and_anonymize(text, confidence_threshold=0.4)
    assert "Riya" in strict    # 0.45 < 0.5: rejected
    assert "Riya" not in lenient


def test_context_accepted_and_regex_ignores_it():
    a, _ = anonymize.detect_and_anonymize(_TEXT)
    b, _ = anonymize.detect_and_anonymize(_TEXT, context=["kya status hai bhai"])
    assert a == b
    assert "context" in anonymize.detect_and_anonymize.__doc__


@pytest.mark.parametrize("text,expected_kind", [
    ("mail me at a@b.com now", "email"),
    ("call +91 98765 43210 please", "phone"),
    ("card 4111 1111 1111 1111 charged", "card"),
    ("my name is Arjun regarding the order", "name"),
    ("it broke on 12/06/2024 completely", "date"),
])
def test_span_coordinates_reference_original(text, expected_kind):
    out, spans = anonymize.detect_and_anonymize(text)
    assert spans, f"no spans for {expected_kind} in {text!r}"
    assert spans[0]["type"] == expected_kind
    s = spans[0]
    original = text[s["start"]:s["end"]]
    assert original                      # span points at real content
    assert original not in out           # and never survives anonymization
