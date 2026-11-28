"""Tests for the upgraded analyze stage (design 05 §5.3): guarded optional deps,
Hinglish vocabulary coverage, register-profile shape, intent clustering, typo ops."""
from app.core import analyze

TEXTS = [
    "return kar sakta hoon kya",
    "return window kya hai",
    "refund status please",
    "the refund is pending",
]


def _force_no_optional_deps(monkeypatch):
    """Point every capability flag at False: loaders must yield None and the
    pure-python fallbacks must take over."""
    for flag in ("KEYBERT_AVAILABLE", "SPACY_AVAILABLE", "MODEL2VEC_AVAILABLE", "SKLEARN_AVAILABLE"):
        monkeypatch.setattr(analyze, flag, False)
    monkeypatch.setattr(analyze, "_M2V", None)
    monkeypatch.setattr(analyze, "_KEYBERT", None)
    monkeypatch.setattr(analyze, "_SPACY_NLP", None)


def test_fallback_without_optional_deps(monkeypatch):
    _force_no_optional_deps(monkeypatch)
    lex = analyze.extract_lexicon(TEXTS, min_term_freq=2)
    assert any(t["term"] == "return" for t in lex)
    assert all({"term", "freq", "variants", "typo_forms"} <= set(t) for t in lex)
    assert len(lex) <= 60

    prof = analyze.register_profile(["kya main return kar sakta hoon"])
    assert prof["cmi_index"] > 0 and prof["default_cmd"] > 0

    clusters = analyze.cluster_intents(TEXTS, ["s1", "s2", "s3", "s4"])
    assert clusters and clusters[0]["size"] >= 2


def test_lazy_loaders_return_none_when_flags_off(monkeypatch):
    _force_no_optional_deps(monkeypatch)
    assert analyze._get_m2v() is None
    assert analyze._get_keybert() is None
    assert analyze._get_spacy() is None


def test_hinglish_vocab():
    assert len(analyze.HINGLISH_WORDS) >= 200
    assert all(w == w.lower() and w.isalpha() for w in analyze.HINGLISH_WORDS)
    # English loanwords/identical tokens must NOT count as transliterated Hindi
    for bad in ("the", "is", "do", "me", "or", "are", "order", "return", "refund", "delivery", "please", "status"):
        assert bad not in analyze.HINGLISH_WORDS
    # core Hinglish function words and verbs present
    for good in ("kya", "hai", "nahi", "kar", "karna", "chahiye", "sakta", "mujhe", "kyun", "kab", "aayega", "bhai"):
        assert good in analyze.HINGLISH_WORDS


def test_register_profile_shape():
    prof = analyze.register_profile([
        "kya main return kar sakta hoon",
        "order kab tak aayega bhai",
        "the refund is pending for days",
    ])
    assert set(prof) == {"language_pairs", "cmi_index", "default_cmd", "token_counts"}
    assert set(prof["token_counts"]) == {"hindi_script", "transliterated", "english"}
    assert 0 <= prof["cmi_index"] <= 100
    assert 0 <= prof["default_cmd"] <= 1
    assert prof["language_pairs"] and set(prof["language_pairs"][0]) == {"pair", "share"}
    assert prof["token_counts"]["transliterated"] > 0
    assert prof["language_pairs"][0]["pair"] == "hi-en"

    en = analyze.register_profile(["the refund is pending for days"])
    assert en["language_pairs"] == [{"pair": "en", "share": 1.0}]
    assert en["token_counts"]["transliterated"] == 0 and en["cmi_index"] == 0.0

    empty = analyze.register_profile([])
    assert empty["cmi_index"] == 0.0 and empty["token_counts"] == {"hindi_script": 0, "transliterated": 0, "english": 0}


def test_cluster_intents_valid_clusters():
    texts = [
        "refund kab tak aayega", "refund status pending hai", "refund chahiye abhi",
        "order track karo bhai", "order kahan pahuncha", "order late hai kya",
        "login nahi ho raha", "login error aa raha hai", "password reset karo",
    ]
    ids = [f"s{i}" for i in range(len(texts))]
    clusters = analyze.cluster_intents(texts, ids, min_cluster_size=2)
    assert clusters
    total = 0
    for c in clusters:
        assert set(c) == {"label", "size", "top_terms", "exemplar_ids"}  # IntentCluster columns
        assert isinstance(c["label"], str) and c["label"]
        assert isinstance(c["size"], int) and c["size"] >= 1
        assert isinstance(c["top_terms"], list)
        assert c["exemplar_ids"] and all(e in ids for e in c["exemplar_ids"])
        total += c["size"]
    assert total == len(texts)
    assert max(c["size"] for c in clusters) >= 2


def test_keybert_and_ner_paths_with_fakes(monkeypatch):
    """Exercise the KeyBERT/MMR + spaCy NER branch with stub backends (real keybert
    is not installed here); stopword phrases must be dropped, entities merged in."""

    class _FakeKB:
        def extract_keywords(self, doc, **kw):
            assert kw["use_mmr"] is True
            return [("refund status", 0.9), ("order kahan", 0.8), ("the refund", 0.7)]

    class _FakeEnt:
        def __init__(self, text):
            self.text = text

    class _FakeDoc:
        def __init__(self, ents):
            self.ents = ents

    class _FakeNLP:
        def pipe(self, texts, batch_size=32):
            for t in texts:
                ents = [_FakeEnt("Flipkart")] if "flipkart" in t.lower() else []
                yield _FakeDoc(ents)

    monkeypatch.setattr(analyze, "_get_keybert", lambda: _FakeKB())
    monkeypatch.setattr(analyze, "_get_spacy", lambda: _FakeNLP())
    texts = ["flipkart se order kahan pahuncha", "refund status please", "refund chahiye"]
    lex = analyze.extract_lexicon(texts, min_term_freq=1, top_k=10)
    terms = {t["term"] for t in lex}
    assert "refund status" in terms and "order kahan" in terms and "flipkart" in terms
    assert all("the" not in t["term"].split() for t in lex)
    assert all({"term", "freq", "variants", "typo_forms"} <= set(t) for t in lex)


def test_ner_merge_into_tf_fallback(monkeypatch):
    """With no KeyBERT, spaCy entities still enrich the TF fallback lexicon."""
    _force_no_optional_deps(monkeypatch)  # flags off, but NER stub injected directly

    class _FakeEnt:
        def __init__(self, text):
            self.text = text

    class _FakeDoc:
        def __init__(self, ents):
            self.ents = ents

    class _FakeNLP:
        def pipe(self, texts, batch_size=32):
            for t in texts:
                ents = [_FakeEnt("Paytm")] if "paytm" in t.lower() else []
                yield _FakeDoc(ents)

    monkeypatch.setattr(analyze, "_get_spacy", lambda: _FakeNLP())
    texts = ["paytm se refund aaya", "refund aaya kya", "refund status pending hai"]
    lex = analyze.extract_lexicon(texts, min_term_freq=2, top_k=20)
    terms = {t["term"] for t in lex}
    assert "paytm" in terms and "refund" in terms


def test_typo_forms_ops():
    forms = analyze._typo_forms("return")
    assert forms == analyze._typo_forms("return")  # deterministic
    assert all(f != "return" and f.isalpha() for f in forms)
    assert "retrun" in forms   # transposition
    assert "retrn" in forms    # deletion
    assert "retuurn" in forms  # doubled letter
    assert "riturn" in forms   # vowel swap
    assert "retyrn" in forms   # neighbor-key substitution (u -> y)
    assert analyze._typo_forms("ab") == []  # too short for realistic ops


def test_jobs_call_shapes_compat():
    """Exact call shapes used by app/jobs.py must keep working."""
    lex = analyze.extract_lexicon(TEXTS)
    assert isinstance(lex, list) and lex and isinstance(lex[0], dict)
    prof = analyze.register_profile(TEXTS)
    assert isinstance(prof, dict) and "cmi_index" in prof
    clusters = analyze.cluster_intents(TEXTS, ["s1", "s2", "s3", "s4"])
    assert isinstance(clusters, list) and clusters
    # optional kwargs with defaults
    assert analyze.extract_lexicon(TEXTS, diversity=0.5, use_ner=False) is not None
    assert analyze.cluster_intents(TEXTS, ["s1", "s2", "s3", "s4"], use_embeddings=False)
