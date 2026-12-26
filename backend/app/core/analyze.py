"""Analyze: domain lexicon, register profile, intent clusters (design 05 §5.3).

Lexicon: KeyBERT (MMR diversity) with spaCy NER entity terms merged in;
falls back to TF n-grams when the optional `nlp` deps are absent (RESEARCH
§2.4, §3 "adopt" choices). Intents: Model2Vec/TF-IDF embeddings + sklearn
HDBSCAN; the original keyword-bucket implementation stays as fallback.
Every heavy import is guarded (pattern: anonymize.py) and models load from
the local HF cache only — zero optional deps and zero network still work.
"""
import re
from collections import Counter

# --- guarded optional imports; capability flags, never required (anonymize.py pattern) ---
try:  # pulls sentence-transformers; may fail even when keybert is present
    import keybert  # noqa: F401
    KEYBERT_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    KEYBERT_AVAILABLE = False

try:
    import spacy  # noqa: F401
    SPACY_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    SPACY_AVAILABLE = False

try:
    from model2vec import StaticModel
    MODEL2VEC_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    MODEL2VEC_AVAILABLE = False

try:
    from sklearn.cluster import HDBSCAN
    from sklearn.feature_extraction.text import TfidfVectorizer
    SKLEARN_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    SKLEARN_AVAILABLE = False

STOP = {"a", "an", "the", "i", "me", "my", "we", "you", "your", "he", "she", "it", "is", "am", "are", "was", "were", "be", "been", "do", "does", "did", "to", "of", "in", "on", "for", "with", "and", "or", "but", "not", "this", "that", "what", "where", "how", "can", "could", "will", "would", "should", "please", "sir", "ma'am", "hi", "hello", "hey", "ok", "okay", "so", "very", "much", "at", "from", "as", "by"}

# Single source of truth (audit R1): the Hinglish vocabulary lives in vocab.py;
# analyze (and jobs.py / transforms.py via this re-export) read it from there.
from .vocab import DEVANAGARI_RE, HINGLISH_WORDS

M2V_MODEL_ID = "minishlab/potion-base-8M"

# lazy singletons: models are loaded at most once, from local cache only
_M2V = None
_m2v_tried = False
_KEYBERT = None
_keybert_tried = False
_SPACY_NLP = None
_spacy_tried = False


def _get_m2v():
    """Model2Vec StaticModel from the local HF cache, or None. Never downloads."""
    global _M2V, _m2v_tried
    if not MODEL2VEC_AVAILABLE:
        return None
    if _m2v_tried:
        return _M2V
    _m2v_tried = True
    try:
        import huggingface_hub
        folder = huggingface_hub.snapshot_download(M2V_MODEL_ID, local_files_only=True)
        _M2V = StaticModel.from_pretrained(folder, force_download=False)
    except Exception:  # noqa: BLE001
        _M2V = None
    return _M2V


def _get_keybert():
    """KeyBERT backed by the cached Model2Vec model, or None.

    KeyBERT is only wired up when a local embedding backend is present: its
    default backend (sentence-transformers) would download a model, which the
    offline constraint forbids.
    """
    global _KEYBERT, _keybert_tried
    if not KEYBERT_AVAILABLE:
        return None
    if _keybert_tried:
        return _KEYBERT
    _keybert_tried = True
    m2v = _get_m2v()
    if m2v is None:
        return None
    try:
        from keybert import KeyBERT
        _KEYBERT = KeyBERT(model=m2v)
    except Exception:  # noqa: BLE001
        _KEYBERT = None
    return _KEYBERT


def _get_spacy():
    """spaCy NER pipeline (en_core_web_sm) if installed, else None. Never downloads."""
    global _SPACY_NLP, _spacy_tried
    if not SPACY_AVAILABLE:
        return None
    if _spacy_tried:
        return _SPACY_NLP
    _spacy_tried = True
    try:
        import spacy
        if not spacy.util.is_package("en_core_web_sm"):
            raise OSError("en_core_web_sm not installed")
        _SPACY_NLP = spacy.load("en_core_web_sm", disable=["parser", "lemmatizer", "tagger", "attribute_ruler"])
    except Exception:  # noqa: BLE001
        _SPACY_NLP = None
    return _SPACY_NLP


def tokenize(text: str) -> list[str]:
    return re.findall(r"[a-z\u0900-\u097F']+", text.lower())


# --- lexicon (design 05 §5.3; RESEARCH §2.4) ---


def extract_lexicon(texts: list[str], min_term_freq: int = 2, ngram_range: tuple[int, int] = (1, 3), top_k: int = 60,
                    diversity: float = 0.65, use_ner: bool = True,
                    embedding_backend: str = "auto") -> list[dict]:
    """Domain lexicon: {term, freq, variants, typo_forms} rows (LexiconTerm columns).

    KeyBERT with MMR diversity + spaCy NER entity terms when the optional deps
    and a locally cached embedding model are available; TF n-grams otherwise.

    embedding_backend (§5.3 knob): "auto" keeps the historical behavior (KeyBERT
    when a locally cached model is present); "tfidf" forces the pure-python TF
    path; "model2vec" requires the cached model and falls back to TF when it is
    unavailable.
    """
    if embedding_backend not in ("auto", "model2vec", "tfidf"):
        raise ValueError(f"embedding_backend must be auto|model2vec|tfidf, got {embedding_backend!r}")
    if not texts:
        return []
    counts = _ngram_counts(texts, ngram_range)
    entities = _ner_terms(texts) if use_ner else {}
    kb = _get_keybert() if embedding_backend in ("auto", "model2vec") else None
    if kb is not None:
        try:
            rows = _lexicon_from_keybert(kb, texts, counts, ngram_range, min_term_freq, top_k, diversity, entities)
            if rows:
                return rows
        except Exception:  # noqa: BLE001,S110
            pass  # any embedding/KeyBERT failure degrades to the TF path
    rows = _lexicon_from_tf(counts, min_term_freq, top_k)
    if entities:
        rows = _merge_entities(rows, entities, counts, top_k)
    return rows


def _ngram_counts(texts: list[str], ngram_range: tuple[int, int]) -> Counter:
    counts: Counter = Counter()
    for t in texts:
        toks = tokenize(t)
        for n in range(ngram_range[0], ngram_range[1] + 1):
            for i in range(len(toks) - n + 1):
                gram = " ".join(toks[i:i + n])
                if any(w in STOP for w in toks[i:i + n]):
                    continue
                counts[gram] += 1
    return counts


def _variants(term: str) -> list[str]:
    """Morphological variant: simple plural suffix."""
    return [] if term.endswith("s") else [term + "s"]


def _lexicon_from_tf(counts: Counter, min_term_freq: int, top_k: int) -> list[dict]:
    out = []
    for term, freq in counts.most_common():
        if freq < min_term_freq and len(out) > 10:
            break
        out.append({"term": term, "freq": freq, "variants": _variants(term), "typo_forms": _typo_forms(term)})
        if len(out) >= top_k:
            break
    return out


def _lexicon_from_keybert(kb, texts: list[str], counts: Counter, ngram_range: tuple[int, int],
                          min_term_freq: int, top_k: int, diversity: float, entities: dict[str, int]) -> list[dict]:
    """KeyBERT + MMR keyphrases over the whole corpus, freq counted from n-grams."""
    doc = "\n".join(texts)
    n_top = max(10, min(3 * top_k, 150))
    kws = kb.extract_keywords(
        doc,
        keyphrase_ngram_range=tuple(ngram_range),
        use_mmr=True,
        diversity=diversity,
        nr_candidates=max(2 * n_top, 40),
        top_n=n_top,
    )
    scored: dict[str, float] = {}
    for phrase, score in kws:
        phrase = " ".join(str(phrase).lower().split())
        words = phrase.split()
        if not words or any(w in STOP for w in words) or all(w in HINGLISH_WORDS for w in words):
            continue  # stopword phrases and pure register phrases aren't domain terms
        scored.setdefault(phrase, float(score))
    for ent in entities:
        scored.setdefault(ent, 1.0)  # entities enter the pool regardless of MMR
    rows: list[dict] = []
    for phrase, _score in sorted(scored.items(), key=lambda kv: (-kv[1], kv[0])):
        freq = max(counts.get(phrase, 0), entities.get(phrase, 0))
        if freq < min_term_freq and phrase not in entities and len(rows) >= 10:
            continue
        rows.append({"term": phrase, "freq": freq, "variants": _variants(phrase), "typo_forms": _typo_forms(phrase)})
        if len(rows) >= top_k:
            break
    return sorted(rows, key=lambda r: -r["freq"])


def _ner_terms(texts: list[str]) -> dict[str, int]:
    """Entity terms from spaCy NER (design 05 §5.3: entity dictionary)."""
    nlp = _get_spacy()
    if nlp is None:
        return {}
    ents: Counter = Counter()
    try:
        for doc in nlp.pipe(texts, batch_size=32):
            for ent in doc.ents:
                term = " ".join(ent.text.lower().split())
                if len(term) < 2 or not re.search(r"[a-z0-9\u0900-\u097F]", term):
                    continue
                if all(w in STOP or w in HINGLISH_WORDS for w in term.split()):
                    continue
                ents[term] += 1
    except Exception:  # noqa: BLE001
        return ents  # partial results beat none
    return ents


def _merge_entities(rows: list[dict], entities: dict[str, int], counts: Counter, top_k: int) -> list[dict]:
    seen = {r["term"] for r in rows}
    extra = [{"term": ent, "freq": max(cnt, counts.get(ent, 0)), "variants": _variants(ent),
              "typo_forms": _typo_forms(ent)} for ent, cnt in entities.items() if ent not in seen]
    if not extra:
        return rows
    return sorted(rows + extra, key=lambda r: -r["freq"])[:top_k]


def _typo_forms(term: str) -> list[str]:
    """Deterministic typo surface forms seeded from WikiTypo-style edit-op priors
    (design 05 §5.3; RESEARCH §2.1): neighbor-key substitution, letter deletion,
    transposition, doubled letter, vowel swap. No RNG — same term, same forms."""
    forms: set[str] = set()
    for w in term.split():
        lw = w.lower()
        if len(lw) < 4:
            continue
        i = len(lw) // 2
        c = lw[i]
        nb = _QWERTY_NEIGHBORS.get(c, "")
        if nb:  # neighbor-key substitution
            forms.add(w[:i] + nb[0] + w[i + 1:])
        forms.add(w[:i] + w[i + 1:])  # deletion
        if i + 1 < len(lw):  # transposition with the next char
            forms.add(w[:i] + lw[i + 1] + c + w[i + 2:])
        forms.add(w[:i] + c + c + w[i + 1:])  # doubled letter
        vi = next((k for k, ch in enumerate(lw) if ch in "aeiou"), -1)
        if vi >= 0:  # vowel swap: rotate a->e->i->o->u->a
            forms.add(w[:vi] + "aeiou"[("aeiou".index(lw[vi]) + 1) % 5] + w[vi + 1:])
    return sorted(f for f in forms if f and f != term)


_QWERTY_NEIGHBORS = {
    "q": "wa", "w": "qeas", "e": "wrsd", "r": "etdf", "t": "ryfg", "y": "tugh", "u": "yihj", "i": "uojk",
    "o": "ipkl", "p": "ol", "a": "qwsz", "s": "awedzx", "d": "esrfxc", "f": "rdtgcv", "g": "tfyhvb",
    "h": "ygujbn", "j": "uhiknm", "k": "ijolm", "l": "okp", "z": "asx", "x": "zsadc", "c": "xdfv",
    "v": "cfgb", "b": "vghn", "n": "bhjm", "m": "njk",
}


def register_profile(texts: list[str]) -> dict:
    """CMI-style estimate: fraction of tokens that are Hindi-script or transliterated
    Hindi wordlist hits, per CMI = 100 * (Hi + (Hm/2)) / (Hi + Hm + En).

    This is the corpus-level register statistic that seeds the project's default
    CMD; per-case verification in the transform chain uses the 0–1 token share
    vocab.measure_cmd over the wider CMD_VOCAB instead — see vocab.py's
    docstring for the two-level semantics (audit R3). Both classify against the
    shared vocabulary in vocab.py."""
    hi = en = mixed_tokens = 0
    for t in texts:
        for tok in tokenize(t):
            if DEVANAGARI_RE.search(tok):
                hi += 1
            elif tok in HINGLISH_WORDS:
                mixed_tokens += 1
            else:
                en += 1
    total = hi + mixed_tokens + en
    hindi_like = hi + mixed_tokens
    cmi = round(100.0 * (hi + mixed_tokens / 2) / total, 2) if total else 0.0
    share = round(hindi_like / total, 3) if total else 0.0
    return {
        "language_pairs": [{"pair": "hi-en", "share": share}] if share > 0.05 else [{"pair": "en", "share": 1.0}],
        "cmi_index": cmi,
        "default_cmd": round(min(0.6, share * 0.9), 3),
        "token_counts": {"hindi_script": hi, "transliterated": mixed_tokens, "english": en},
    }


# --- intent clustering (design 05 §5.3) ---


def cluster_intents(texts: list[str], ids: list[str], min_cluster_size: int = 2, max_clusters: int = 12,
                    use_embeddings: bool = True, embedding_backend: str = "auto") -> list[dict]:
    """Intent clusters: embeddings (Model2Vec when cached, else TF-IDF) +
    sklearn HDBSCAN when available; keyword-bucket fallback otherwise.
    Shape (IntentCluster columns): {label, size, top_terms, exemplar_ids}.

    embedding_backend (§5.3 knob): "auto" keeps the historical behavior (cached
    Model2Vec first, TF-IDF second); "tfidf" forces the pure-python TF-IDF
    path; "model2vec" requires the cached model and falls back to TF-IDF when
    unavailable."""
    if embedding_backend not in ("auto", "model2vec", "tfidf"):
        raise ValueError(f"embedding_backend must be auto|model2vec|tfidf, got {embedding_backend!r}")
    if use_embeddings and SKLEARN_AVAILABLE and texts:
        try:
            clusters = _cluster_hdbscan(texts, ids, min_cluster_size, max_clusters, embedding_backend)
            if clusters:
                return clusters
        except Exception:  # noqa: BLE001,S110
            pass  # any embedding/clustering failure degrades to keyword buckets
    return _cluster_keywords(texts, ids, min_cluster_size, max_clusters)


def _embed(texts: list[str], embedding_backend: str = "auto"):
    """Vectors for clustering: cached Model2Vec first, else TF-IDF; None -> fallback.
    "tfidf" skips the Model2Vec attempt entirely (pure-python path)."""
    m = None if embedding_backend == "tfidf" else _get_m2v()
    if m is not None:
        try:
            return m.encode(texts)
        except Exception:  # noqa: BLE001,S110
            pass
    try:
        X = TfidfVectorizer(ngram_range=(1, 2), sublinear_tf=True).fit_transform(texts)
        if X.shape[0] * X.shape[1] > 20_000_000:
            return None  # too big to densify; use the keyword fallback
        return X.toarray()
    except Exception:  # noqa: BLE001
        return None


def _cluster_hdbscan(texts: list[str], ids: list[str], min_cluster_size: int, max_clusters: int,
                     embedding_backend: str = "auto") -> list[dict]:
    X = _embed(texts, embedding_backend)
    if X is None:
        return []
    labels = HDBSCAN(min_cluster_size=max(2, min_cluster_size), metric="euclidean",
                     cluster_selection_method="eom").fit_predict(X)
    groups: dict[int, list[int]] = {}
    for i, lab in enumerate(labels):
        groups.setdefault(int(lab), []).append(i)
    noise = groups.pop(-1, [])
    ordered = sorted(groups.values(), key=len, reverse=True)
    kept = ordered[:max(1, max_clusters - 1)]
    leftover = noise + [i for g in ordered[len(kept):] for i in g]
    clusters = []
    for k, g in enumerate(kept):
        terms = _top_terms(texts, g)
        clusters.append({
            "label": "-".join(terms[:2]) or f"cluster_{k}",
            "size": len(g),
            "top_terms": terms,
            "exemplar_ids": [ids[i] for i in g[:10]],
        })
    if leftover:
        clusters.append({"label": "misc", "size": len(leftover), "top_terms": [],
                         "exemplar_ids": [ids[i] for i in leftover[:10]]})
    if not clusters:
        clusters = [{"label": "general", "size": len(texts), "top_terms": [], "exemplar_ids": ids[:10]}]
    return clusters


def _top_terms(texts: list[str], idxs: list[int], k: int = 8) -> list[str]:
    c: Counter = Counter()
    for i in idxs:
        c.update(w for w in tokenize(texts[i]) if w not in STOP and w not in HINGLISH_WORDS and len(w) > 2)
    return [w for w, _ in c.most_common(k)]


def _cluster_keywords(texts: list[str], ids: list[str], min_cluster_size: int, max_clusters: int) -> list[dict]:
    """Fallback clustering via a keyword inverted index: every significant
    keyword proposes a bucket of the seeds containing it; buckets are taken
    largest-first and each seed joins at most one cluster. Leftovers -> 'misc'."""
    kw_to_idxs: dict[str, set[int]] = {}
    for idx, t in enumerate(texts):
        toks = {w for w in tokenize(t) if w not in STOP and w not in HINGLISH_WORDS and len(w) > 2}
        for w in toks:
            kw_to_idxs.setdefault(w, set()).add(idx)

    clusters: list[dict] = []
    used: set[int] = set()
    for kw, idxs in sorted(kw_to_idxs.items(), key=lambda kv: -len(kv[1])):
        if len(idxs) < min_cluster_size:
            break
        remaining = idxs - used
        if len(remaining) < min_cluster_size:
            continue
        kw_counts: Counter = Counter()
        for i in remaining:
            kw_counts.update(w for w in tokenize(texts[i]) if w not in STOP and w not in HINGLISH_WORDS)
        clusters.append({
            "label": kw,
            "size": len(remaining),
            "top_terms": [w for w, _ in kw_counts.most_common(8)],
            "exemplar_ids": [ids[i] for i in sorted(remaining)[:10]],
        })
        used |= remaining
        if len(clusters) >= max_clusters:
            break

    leftover = [i for i in range(len(texts)) if i not in used]
    if leftover:
        clusters.append({"label": "misc", "size": len(leftover), "top_terms": [],
                         "exemplar_ids": [ids[i] for i in leftover[:10]]})
    if not clusters:
        clusters = [{"label": "general", "size": len(texts), "top_terms": [], "exemplar_ids": ids[:10]}]
    return clusters
