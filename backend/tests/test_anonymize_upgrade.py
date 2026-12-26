"""Anonymize upgrade tests: regex-path detection breadth, surrogate shape and
consistency, allow_list suppression, span coordinates vs the original text,
and graceful degradation when Presidio is unavailable or misbehaving."""
import re

import pytest

from app.core import anonymize

PII_TEXT = (
    "Hi, I am Rohan Sharma, email rohan.sharma@gmail.com or call +91 98123 45670 "
    "about card 4111 1111 1111 1111 (due 12/08/2027). My order #45821 is late."
)


def test_regex_path_detects_all_kinds():
    out, spans = anonymize.detect_and_anonymize(PII_TEXT, anonymize._Surrogates())
    kinds = {sp["type"] for sp in spans}
    assert {"email", "phone", "card", "name", "date", "order"} <= kinds
    assert "rohan.sharma@gmail.com" not in out
    assert "gmail.com" not in out  # fakes only use example.* domains
    assert "Rohan Sharma" not in out
    assert "4111" not in out  # card head is masked
    assert "45821" not in out and "order #" in out  # label kept, digits faked
    assert "+91 98" in out  # phone prefix/lead preserved
    assert re.search(r"\d{2}/\d{2}/\d{4}", out)  # date shape preserved


def test_spans_reference_original_coordinates():
    # the email fake is longer than the real email: later spans must still
    # point at the ORIGINAL text (pii_spans is stored in the DB)
    text = "mail a@b.com then ring 9812345670 then card 4111111111111111"
    out, spans = anonymize.detect_and_anonymize(text, anonymize._Surrogates())
    assert [sp["start"] for sp in spans] == sorted(sp["start"] for sp in spans)
    assert [sp["type"] for sp in spans] == ["email", "phone", "card"]
    for sp in spans:
        raw = text[sp["start"]:sp["end"]]
        assert raw and raw not in out
    assert set(sp["type"] for sp in spans) == {"email", "phone", "card"}  # noqa: C401 — generator-in-set is the clearer form here


def test_name_span_covers_value_not_trigger():
    text = "name: Priya here"
    _, spans = anonymize.detect_and_anonymize(text, anonymize._Surrogates())
    assert len(spans) == 1 and spans[0]["type"] == "name"
    assert text[spans[0]["start"]:spans[0]["end"]] == "Priya"


def test_surrogates_consistent_across_calls():
    s = anonymize._Surrogates()
    t1, _ = anonymize.detect_and_anonymize("mail a@b.com", s)
    t2, _ = anonymize.detect_and_anonymize("again a@b.com", s)
    assert re.search(r"user\d+@", t1).group(0) == re.search(r"user\d+@", t2).group(0)
    t3, _ = anonymize.detect_and_anonymize("ref 9812345670", s)
    t4, _ = anonymize.detect_and_anonymize("ref 9812345670 please", s)
    f3 = re.search(r"\b\d{10}\b", t3).group(0)
    f4 = re.search(r"\b\d{10}\b", t4).group(0)
    assert f3 == f4 and f3 != "9812345670"
    t5, _ = anonymize.detect_and_anonymize("due 12/08/2027", s)
    t6, _ = anonymize.detect_and_anonymize("due 12/08/2027 again", s)
    assert re.search(r"\d{2}/\d{2}/\d{4}", t5).group(0) \
        == re.search(r"\d{2}/\d{2}/\d{4}", t6).group(0)


def test_surrogate_mapping_is_kind_scoped():
    s = anonymize._Surrogates()
    anonymize.detect_and_anonymize("call 9812345670", s)
    assert "phone:9812345670" in s.mapping


def test_format_preservation():
    out, _ = anonymize.detect_and_anonymize(
        "ph +91 98123 45670 / alt 9812345670 / card 4111 1111 1111 1111 "
        "and 4111-1111-1111-1111 / due 07/03/2027", anonymize._Surrogates())
    assert re.search(r"\+91 98\d{3} \d{5}", out)  # +91 prefix + spacing kept
    assert re.search(r"\b98\d{8}\b", out)  # bare 10-digit stays bare 10-digit
    assert "XXXX XXXX XXXX" in out and "XXXX-XXXX-XXXX" in out  # grouping kept
    assert "4111" not in out
    assert re.search(r"\d{2}/\d{2}/\d{4}", out)  # date shape kept


def test_date_fake_is_valid_date():
    text = "due 07/03/2027 and 2024-11-29 and 3 June 2049 and 12th June 2049"
    out, spans = anonymize.detect_and_anonymize(text, anonymize._Surrogates())
    assert {sp["type"] for sp in spans} == {"date"}
    for original in ("07/03/2027", "2024-11-29", "3 June 2049", "12th June 2049"):
        assert original not in out
    assert re.search(r"\d{1,2}th [A-Z][a-z]+ \d{4}", out)  # ordinal suffix kept
    for m in re.finditer(r"\b(\d{2})/(\d{2})/(\d{4})\b", out):
        assert 1 <= int(m.group(1)) <= 28 and 1 <= int(m.group(2)) <= 12
        assert 1900 <= int(m.group(3)) <= 2100
    for m in re.finditer(r"\b(\d{4})-(\d{2})-(\d{2})\b", out):
        assert 1900 <= int(m.group(1)) <= 2100
        assert 1 <= int(m.group(2)) <= 12 and 1 <= int(m.group(3)) <= 28
    assert re.search(r"\b\d{1,2} (January|February|March|April|May|June|July|"
                     r"August|September|October|November|December) \d{4}\b", out)


def test_allow_list_suppresses_matches():
    s = anonymize._Surrogates()
    text = "mail a@b.com, name: Priya, order 45001"
    base, _ = anonymize.detect_and_anonymize(text, s)
    assert "a@b.com" not in base and "Priya" not in base and "45001" not in base
    out, spans = anonymize.detect_and_anonymize(
        text, s, allow_list=["A@B.COM", "priya", "45001"])  # case-insensitive
    assert "a@b.com" in out and "Priya" in out and "45001" in out
    assert spans == []
    out2, spans2 = anonymize.detect_and_anonymize(
        "name: Priya from Pune", s, allow_list=["priya", "pune"])
    # "pune" is allow-listed too: with presidio installed the NER path
    # legitimately detects it as a location, and the allow-list must suppress
    # it exactly like the regex path's (non-)detection — spans stay empty in
    # both environments.
    assert "Priya" in out2 and "Pune" in out2 and spans2 == []


def test_order_ids_only_when_labeled():
    text = "my order #45821 is late"
    out, spans = anonymize.detect_and_anonymize(text, anonymize._Surrogates())
    order = [sp for sp in spans if sp["type"] == "order"]
    assert order and text[order[0]["start"]:order[0]["end"]] == "45821"
    assert "order #" in out and re.search(r"order #\d{5}\b", out)
    out2, spans2 = anonymize.detect_and_anonymize(
        "invoice total 4500 qty 12", anonymize._Surrogates())
    assert out2 == "invoice total 4500 qty 12" and spans2 == []


def test_no_date_false_positives_on_phone_shapes():
    text = "track 123-456-7890 and 98123-45670"
    out, spans = anonymize.detect_and_anonymize(text, anonymize._Surrogates())
    assert {sp["type"] for sp in spans} == {"phone"}
    assert "123-456-7890" not in out and "98123-45670" not in out


def test_empty_text():
    assert anonymize.detect_and_anonymize("") == ("", [])


def test_existing_caller_contract():
    # jobs.py calls it positionally with just the shared surrogates store
    out, spans = anonymize.detect_and_anonymize("mail a@b.com", anonymize._Surrogates())
    assert spans and "@" in out
    assert all(set(sp) == {"type", "start", "end"} for sp in spans)


class _Broken:
    def analyze(self, **kw):
        raise RuntimeError("boom")


def test_degrades_silently_when_engine_raises(monkeypatch):
    monkeypatch.setattr(anonymize, "_analyzer", (_Broken(), ["EMAIL_ADDRESS"]))
    monkeypatch.setattr(anonymize, "_analyzer_failed", False)
    out, spans = anonymize.detect_and_anonymize("mail a@b.com call 9812345670")
    assert "a@b.com" not in out  # regex safety net still ran
    assert {sp["type"] for sp in spans} == {"email", "phone"}


def test_regex_path_used_when_presidio_build_fails(monkeypatch):
    # pretend the package is importable; if the engine can't actually be built
    # (no spaCy model), detection must still work via the regex path
    monkeypatch.setattr(anonymize, "PRESIDIO_AVAILABLE", True)
    monkeypatch.setattr(anonymize, "_analyzer", None)
    monkeypatch.setattr(anonymize, "_analyzer_failed", False)
    out, spans = anonymize.detect_and_anonymize("mail a@b.com call 9812345670")
    assert "a@b.com" not in out and len(spans) >= 2


def test_fallback_with_capability_flag_off(monkeypatch):
    monkeypatch.setattr(anonymize, "PRESIDIO_AVAILABLE", False)
    monkeypatch.setattr(anonymize, "_analyzer", None)
    monkeypatch.setattr(anonymize, "_analyzer_failed", False)
    out, spans = anonymize.detect_and_anonymize(PII_TEXT, anonymize._Surrogates())
    assert "rohan.sharma@gmail.com" not in out and spans


@pytest.mark.skipif(anonymize._get_analyzer() is None,
                    reason="presidio-analyzer + spaCy model not installed")
def test_presidio_path_detection_with_context():
    engine, entities = anonymize._get_analyzer()
    assert engine and entities  # real AnalyzerEngine with the mapped entity list
    s = anonymize._Surrogates()
    text = "Riya wrote to riya@example.com about order #77821 on 12/08/2024."
    out1, _ = anonymize.detect_and_anonymize(
        text, s, context=["Earlier: Riya shared +91 98123 45670"])
    out2, _ = anonymize.detect_and_anonymize(
        text, s, context=["Earlier: Riya shared +91 98123 45670"])
    assert "riya@example.com" not in out1
    assert out1 == out2  # context does not break surrogate consistency
