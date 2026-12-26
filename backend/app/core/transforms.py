"""Transform chain: seeded, ordered ops turning clean drafts into noisy human
input. Ops 1/4/5 pure python; grammar + code-mixing go via the LLM (mock-able),
with pure-python fallbacks. Validators log decisions.

Ops: 1 typos → 2 grammar degradation → 3 code-mixing → 4 register shift →
5 terminology mangling. Presets mild|moderate|heavy.

Upgrades per design §5.5 + RESEARCH §2.1/§2.2:
- nlpaug KeyboardAug is the char-noise baseline when importable (optional extra
  `nlp`), with a pure-python QWERTY fallback; MulTypo-style op variety
  (replace/insert/delete/transpose) and ATA-style importance weighting apply in
  both paths.
- code-mixing fallback uses a large embedded English→Hinglish substitution map
  (CodeMixBench v2 word-substitution recipe), credits Hinglish already present
  in the text toward the CMD budget, and every op result passes a guarded
  Devanagari→Roman transliteration guard (indic-transliteration, optional).
"""
import random
import re

from . import llm

# Single source of truth (audit R1): the Hinglish data and the CMD measurement
# live in vocab.py; transforms keeps only behavior, not word lists.
from .vocab import CMD_VOCAB as _HINGLISH_OK
from .vocab import HINGLISH_PHRASES, HINGLISH_SUBS
from .vocab import measure_cmd as _vocab_measure_cmd

try:  # optional baseline augmenter; guarded like anonymize.py — offline installs fall back
    import nlpaug.augmenter.char as _nach
    import numpy as _np
    NLPAUG_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    NLPAUG_AVAILABLE = False

try:  # optional Devanagari -> Roman (RESEARCH §2.2: GLUECoS / indic-trans)
    from indic_transliteration import sanscript as _sanscript
    from indic_transliteration.sanscript import transliterate as _itranslit
    INDIC_TRANSLIT_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    INDIC_TRANSLIT_AVAILABLE = False

_DEV_RUN = re.compile(r"[\u0900-\u097F]+")

# QWERTY adjacency: same-row neighbours + approximate rows above/below. Used by
# the pure-python fallback for replace/insert ops (extends the original
# single-neighbour ROW_NEIGHBORS; every key excludes itself so replace always
# mutates).
_KEYBOARD_ROWS = ("1234567890", "qwertyuiop", "asdfghjkl", "zxcvbnm")
ROW_NEIGHBORS: dict[str, str] = {}
for _r, _row in enumerate(_KEYBOARD_ROWS):
    for _c, _ch in enumerate(_row):
        _nb: list[str] = []
        if _c > 0:
            _nb.append(_row[_c - 1])
        if _c < len(_row) - 1:
            _nb.append(_row[_c + 1])
        if _r > 0:
            _up = _KEYBOARD_ROWS[_r - 1]
            for _dc in (0, 1):
                if 0 <= _c + _dc < len(_up):
                    _nb.append(_up[_c + _dc])
        if _r < len(_KEYBOARD_ROWS) - 1:
            _dn = _KEYBOARD_ROWS[_r + 1]
            for _dc in (-1, 0):
                if 0 <= _c + _dc < len(_dn):
                    _nb.append(_dn[_c + _dc])
        if _nb:
            ROW_NEIGHBORS[_ch] = "".join(_nb)

# Function words are spared by the ATA weighting (weight 0.2). Keys are stored
# apostrophe-stripped to match token normalization.
_FUNCTION_WORDS = frozenset(["a", "an", "the", "i", "me", "my", "we", "you", "your", "he", "she", "it", "him", "her", "hers", "they", "them", "their", "theirs", "its", "this", "that", "these", "those", "there", "here", "is", "am", "are", "was", "were", "be", "been", "being", "do", "does", "did", "done", "doing", "have", "has", "had", "having", "to", "of", "in", "on", "for", "with", "and", "or", "but", "not", "nor", "so", "if", "then", "than", "as", "at", "by", "from", "up", "down", "out", "off", "about", "into", "over", "under", "again", "further", "once", "what", "which", "who", "whom", "whose", "when", "where", "why", "how", "whatever", "whichever", "whoever", "wherever", "whenever", "can", "could", "will", "would", "shall", "should", "may", "might", "must", "please", "sir", "madam", "maam", "hi", "hello", "hey", "ok", "okay", "thanks", "thank", "sorry", "welcome", "very", "much", "many", "more", "most", "some", "any", "all", "both", "each", "every", "few", "several", "own", "same", "such", "too", "only", "just", "also", "now", "then", "today", "tomorrow", "yesterday", "still", "yet", "already", "always", "never", "sometimes", "often", "usually", "maybe", "perhaps", "probably", "definitely", "certainly", "actually", "really", "basically", "literally", "seriously", "honestly", "obviously", "apparently", "exactly", "totally", "completely", "absolutely", "quite", "rather", "almost", "enough", "less", "least", "dont", "cant", "wont", "didnt", "doesnt", "isnt", "arent", "wasnt", "werent", "couldnt", "shouldnt", "wouldnt", "im", "ive", "ill", "youre", "youve", "theyre", "thats", "whats", "lets", "heres", "theres"])


def _lex_tokens(lexicon_terms: list[dict] | None) -> frozenset[str]:
    """Lowercase alpha tokens of lexicon terms (multi-word terms split)."""
    if not lexicon_terms:
        return frozenset()
    out: set[str] = set()
    for t in lexicon_terms:
        term = t.get("term", "") if isinstance(t, dict) else str(t)
        for w in re.findall(r"[a-z]+", term.lower()):
            out.add(w)
    return frozenset(out)


def _word_weight(word: str, lex_tokens: frozenset[str]) -> float:
    """ATA-style importance weight (RESEARCH §2.1): lexicon/domain words are the
    task-important targets, other content words next, function words mostly
    spared, too-short tokens never hit."""
    key = re.sub(r"[^a-z0-9]", "", word.lower())
    if len(key) < 3:
        return 0.0
    if key in _FUNCTION_WORDS:
        return 0.2
    if key in lex_tokens:
        return 4.0
    if any(c.isdigit() for c in key):
        return 0.5  # IDs/order numbers: occasional typos are realistic, but
                    # sparing them protects required-entity survival
    return 1.0


_KB_AUG = None


def _nlpaug_word(word: str, seed: int) -> str | None:
    """One nlpaug KeyboardAug shot on a single word; None on any failure.
    Global RNGs are seeded then restored around the call so the corruption is
    reproducible and the chain's own rng is untouched (design §5.5)."""
    global _KB_AUG
    try:
        py_state, np_state = random.getstate(), _np.random.get_state()
        try:
            random.seed(seed)
            _np.random.seed(seed % (2**32))
            if _KB_AUG is None:
                _KB_AUG = _nach.KeyboardAug(aug_char_min=1, aug_char_p=0.2, min_char=3)
            out = _KB_AUG.augment(word)
        finally:
            random.setstate(py_state)
            _np.random.set_state(np_state)
        if isinstance(out, list):
            out = out[0] if out else None
        if isinstance(out, str):
            # KeyboardAug can inject whitespace into a space-free token ("rrf
            # Tnd"); the pure-python path never changes word count, so neither
            # should this — the invariant must hold with or without the extra.
            out = "".join(out.split())
        return out if isinstance(out, str) else None
    except Exception:  # noqa: BLE001
        return None


_OPS = ("replace", "insert", "delete", "transpose")


def _apply_op(w: str, op: str, rng: random.Random) -> str:
    """One MulTypo-style char edit (RESEARCH §2.1) at a QWERTY-plausible
    position; falls through to replace when the chosen op cannot mutate."""
    spots = [i for i, ch in enumerate(w) if ch.isalnum()]
    if not spots:
        return w
    i = rng.choice(spots)
    ch = w[i]
    if op == "transpose":
        pairs = [j for j in range(len(w) - 1) if w[j].isalnum() and w[j + 1].isalnum()]
        if pairs:
            j = rng.choice(pairs)
            return w[:j] + w[j + 1] + w[j] + w[j + 2:]
        op = "replace"
    if op == "insert":
        nb = ROW_NEIGHBORS.get(ch.lower())
        if nb:
            c = nb[rng.randrange(len(nb))]
            return w[:i + 1] + (c.upper() if ch.isupper() else c) + w[i + 1:]
        return w
    if op == "delete" and len(w) > 2:
        return w[:i] + w[i + 1:]
    nb = ROW_NEIGHBORS.get(ch.lower())  # replace (default)
    if not nb:
        return w
    c = nb[rng.randrange(len(nb))]
    return w[:i] + (c.upper() if ch.isupper() else c) + w[i + 1:]


def _corrupt_word(w: str, rng: random.Random) -> tuple[str, str]:
    """nlpaug KeyboardAug baseline (70%) with pure-python MulTypo ops for
    variety; degrades to python ops on any nlpaug failure or no-op result.
    Returns (corrupted, "nlpaug"|"python") so provenance stays honest."""
    if NLPAUG_AVAILABLE and rng.random() < 0.7:
        out = _nlpaug_word(w, rng.randrange(2**31))
        if out and out != w:
            return out, "nlpaug"
    return _apply_op(w, rng.choices(_OPS, weights=(4, 2, 2, 2))[0], rng), "python"


def keyboard_typos(text: str, intensity: float, rng: random.Random,
                   lexicon_terms: list[dict] | None = None,
                   provenance: dict | None = None) -> str:
    """Seeded typos with MulTypo-style op variety (replace/insert/delete/
    transpose) and ATA-style importance weighting (RESEARCH §2.1): typos land
    preferentially on content and lexicon words, sparing function words.
    nlpaug KeyboardAug supplies the char-level noise when importable (design
    §5.5 op 1 baseline); else the pure-python QWERTY map above. Deterministic
    given rng. When `provenance` is given, provenance["via"] reports which
    mechanism actually produced the corruptions ("nlpaug", "python", or
    "nlpaug+python" when both contributed) instead of merely naming the
    available baseline."""
    words = text.split(" ")
    n_typos = max(0, int(len(words) * intensity))
    lex = _lex_tokens(lexicon_terms)
    if provenance is not None:
        provenance["via"] = "nlpaug" if NLPAUG_AVAILABLE else "python"
    idxs: list[int] = []
    wts: list[float] = []
    for i, w in enumerate(words):
        wt = _word_weight(w, lex)
        if wt > 0:
            idxs.append(i)
            wts.append(wt)
    if not n_typos or not idxs:
        return text
    picks = rng.choices(idxs, weights=wts, k=n_typos)
    seen_via: set[str] = set()
    for i in picks:
        if len(words[i]) < 3:
            continue
        new, via = _corrupt_word(words[i], rng)
        if new != words[i]:
            words[i] = new
            seen_via.add(via)
    if provenance is not None and seen_via:
        provenance["via"] = next(iter(seen_via)) if len(seen_via) == 1 else "+".join(sorted(seen_via))
    return " ".join(words)


def grammar_degrade(text: str, intensity: float, use_llm: bool = True) -> tuple[str, str]:
    """LLM rewrite (mock-able; design §5.5 op 2); pure-python fallback when the
    gateway is off or fails: drop articles/auxiliaries, relax punctuation."""
    if use_llm:
        n = max(1, round(intensity * 3))
        system = f"rewrite informally with grammatical errors ({n} of them), keep meaning and entities"
        try:
            return llm.complete(system, text), "llm"
        except Exception:  # noqa: BLE001,S110
            pass
    out = re.sub(r"\b(the|a|an)\s+", "", text, flags=re.IGNORECASE)
    out = re.sub(r"\b(is|are)\b\s?", "", out, flags=re.IGNORECASE)
    if intensity >= 0.5:
        out = re.sub(r"\b(was|were|has|have|had)\b\s?", "", out, flags=re.IGNORECASE)
        out = re.sub(r"\bI am\b", "im", out, flags=re.IGNORECASE)
    if intensity >= 0.8:
        out = out.replace(",", "").replace(".", "")
    return out.rstrip(), "fallback"


# Large English→Hinglish substitution map for the offline fallback (RESEARCH
# §2.2: CodeMixBench v2 word-substitution recipe). Values are single romanized
# tokens; everyday vocabulary only — domain terms (order, refund, delivery…)
# stay English, as real Hinglish support chats do, and are mangled later by op 5.
# LID/CMD measurement vocabulary (RESEARCH §2.2) lives in vocab.py: the
# canonical HINGLISH_WORDS plus everything the substitution/phrase layer can
# itself produce, so substituted output is counted. Imported above as
# _HINGLISH_OK (audit R1: one vocabulary, zero local copies).


def _measured_cmd(text: str) -> float:
    """LID-style CMD measurement (RESEARCH §2.2 verification step): share of
    tokens that are Devanagari or known transliterated Hinglish — the shared
    vocab.measure_cmd yardstick (audit R3)."""
    return _vocab_measure_cmd(text, _HINGLISH_OK)


def _transliterate_roman(text: str) -> str:
    """Guard applied after any mixing op (RESEARCH §2.2): transliterate
    Devanagari runs to romanized ITRANS (lowercased; Latin/punct untouched) so
    output stays romanized Hinglish. No-op when the optional package is absent."""
    if not INDIC_TRANSLIT_AVAILABLE or not _DEV_RUN.search(text):
        return text

    def _roman(m: re.Match) -> str:
        try:
            return _itranslit(m.group(0), _from=_sanscript.DEVANAGARI,
                              _to=_sanscript.ITRANS).lower()
        except Exception:  # noqa: BLE001
            return m.group(0)

    try:
        return _DEV_RUN.sub(_roman, text)
    except Exception:  # noqa: BLE001
        return text


def _code_mix_full(text: str, target_cmd: float, use_llm: bool = True,
                   lexicon_terms: list[dict] | None = None) -> tuple[str, float, str]:
    """CMD-controlled mixing (design §5.5 op 3, RESEARCH §2.2): LLM-first
    (substitution + smoothing), pure-python word-substitution fallback with a
    per-utterance budget of `target * tokens` minus Hinglish already present.
    Returns (text, measured_cmd, via); output passes the transliteration guard."""
    lex = _lex_tokens(lexicon_terms)
    if use_llm:
        system = (f"code-mix the user text with natural Hinglish words (about "
                  f"{round(target_cmd * 100)}% Hindi words); keep domain terms in "
                  f"English; reply with only the rewritten text")
        try:
            out = _transliterate_roman(llm.complete(system, text))
            return out, _measured_cmd(out), "llm"
        except Exception:  # noqa: BLE001,S110
            pass
    s = text
    for ph, hi in HINGLISH_PHRASES.items():
        s = re.sub(rf"\b{re.escape(ph)}\b", hi, s, count=1, flags=re.IGNORECASE)
    toks = s.split(" ")

    def _hindi(t: str) -> bool:
        return bool(_DEV_RUN.search(t)) or re.sub(r"[^a-z]", "", t.lower()) in _HINGLISH_OK

    want = max(0, round(target_cmd * len(toks)) - sum(1 for t in toks if _hindi(t)))
    out, done = [], 0
    for t in toks:
        key = re.sub(r"[^a-z]", "", t.lower())
        if done < want and key not in lex and key in HINGLISH_SUBS:
            out.append(HINGLISH_SUBS[key])
            done += 1
        else:
            out.append(t)
    result = _transliterate_roman(" ".join(out))
    return result, _measured_cmd(result), "fallback"


def code_mix(text: str, target_cmd: float, use_llm: bool = True,
             lexicon_terms: list[dict] | None = None) -> tuple[str, float]:
    """CMD-controlled substitution; LLM first, pure-python fallback. Returns
    (text, measured_cmd) — shape consumed by jobs.py and tests."""
    out, measured, _ = _code_mix_full(text, target_cmd, use_llm, lexicon_terms)
    return out, measured


def register_shift(text: str, register: str, rng: random.Random) -> str:
    """Pure python light register tweaks (design §5.5 op 4; Hinglish-Bench
    register templates, RESEARCH §2.2). Deterministic given rng."""
    if not text:
        return text
    if register == "whatsapp-casual":
        text = text.rstrip(".")
        if text.endswith("?"):
            text += "??"
        elif rng.random() < 0.3:
            text += " yaar"
        if rng.random() < 0.5:
            text = "arre " + (text[0].lower() + text[1:] if text[0].isupper() else text)
    elif register == "polite-formal":
        text = "Hi, " + (text[0].lower() + text[1:] if text else text)
        if not text.rstrip().endswith((".", "?", "!")):
            text += "."
    return text


def mangle_terms(text: str, lexicon_terms: list[dict], rng: random.Random,
                 term_prob: float = 0.5) -> str:
    """Runs last: substitute domain terms with lexicon typo_surface_forms.
    term_prob: chance each candidate term is mangled (custom-preset intensity)."""
    out = text
    for t in lexicon_terms:
        forms = t.get("typo_forms") or []
        if not forms or rng.random() >= term_prob:
            continue
        pat = re.compile(re.escape(t["term"]), re.IGNORECASE)
        if pat.search(out):
            out = pat.sub(forms[rng.randrange(len(forms))], out, count=1)
    return out


def validate(text: str, original: str, required_entities: list[str], max_ratio: float = 0.6) -> dict:
    """Length + entity-survival checks. Returns {ok, reasons}."""
    reasons = []
    if len(text) < max(4, len(original) * 0.3):
        reasons.append("too short")
    if len(text) > len(original) * 4 + 40:
        reasons.append("too long")
    for e in required_entities or []:
        if e.lower() not in text.lower() and e.isdigit() is False:
            reasons.append(f"entity lost: {e}")
    return {"ok": not reasons, "reasons": reasons}


PRESETS = {
    "mild": {"typos": 0.05, "grammar": 0.2, "cmd_scale": 0.5, "register": True, "mangle": 0.3},
    "moderate": {"typos": 0.15, "grammar": 0.5, "cmd_scale": 1.0, "register": True, "mangle": 0.6},
    "heavy": {"typos": 0.3, "grammar": 0.8, "cmd_scale": 1.3, "register": True, "mangle": 1.0},
}


def _op_rng(chain_seed: int, op_index: int) -> random.Random:
    """Design §5.5 reproducibility: one chain seed expands into per-op seeds,
    so an op's output never shifts when another op's internals change."""
    return random.Random(chain_seed * 1_000_003 + op_index)


def _effective_ops(params: dict, preset_name: str) -> dict:
    """Per-op (probability, intensity) config (§5.5 knobs). Named presets map
    from PRESETS exactly as the chain has always behaved; 'custom' defers to the
    transform.ops overrides (settings schema), with moderate-shaped defaults."""
    if preset_name == "custom":
        ops = params.get("ops") or {}

        def _op(name: str, prob: float, intensity: float) -> tuple[float, float]:
            o = ops.get(name) or {}
            return (float(o.get("probability", prob)), float(o.get("intensity", intensity)))

        return {"typos": _op("typos", 1.0, 0.15), "grammar": _op("grammar", 0.5, 0.5),
                "code_mix": _op("code_mix", 1.0, 1.0), "register": _op("register", 1.0, 0.5),
                "mangle": _op("mangle", 0.6, 0.6)}
    base = PRESETS[preset_name]
    return {"typos": (1.0, base["typos"]), "grammar": (base["grammar"], base["grammar"]),
            "code_mix": (1.0, base["cmd_scale"]),
            "register": (1.0 if base["register"] else 0.0, 0.5),
            "mangle": (base["mangle"], 0.5)}


def apply_chain(text: str, params: dict, chain_seed: int, lexicon_terms: list[dict]) -> tuple[str, list[dict]]:
    """Ordered, seeded, reproducible chain (design §5.5): typos → grammar →
    code-mix → register → mangle. Validators log every decision; the grammar op
    is reverted when validation fails. preset mild|moderate|heavy keeps the
    historical per-op behavior byte-for-byte; preset 'custom' takes per-op
    probability/intensity from params["ops"] (gates run on their own rng
    streams so one op's knob never shifts another op's output).
    Returns (final_text, trace)."""
    preset_name = params.get("preset", "moderate")
    if preset_name not in PRESETS and preset_name != "custom":
        preset_name = "moderate"
    ops_cfg = _effective_ops(params, preset_name)
    trace: list[dict] = []
    cur = text
    required = re.findall(r"\d+", text)
    lex = lexicon_terms or []
    use_llm = params.get("use_llm", True)

    # 1 typos — gate on its own stream; op rng stream untouched
    if _op_rng(chain_seed, 11).random() < ops_cfg["typos"][0]:
        prov: dict = {}
        cur2 = keyboard_typos(cur, ops_cfg["typos"][1], _op_rng(chain_seed, 1), lexicon_terms=lex, provenance=prov)
        v = validate(cur2, cur, required)
        trace.append({"op": "typos", "ok": v["ok"], "via": prov["via"],
                      "reasons": v["reasons"]})
        cur = cur2

    # 2 grammar — gate stays on the op stream (named-preset thresholds unchanged)
    grng = _op_rng(chain_seed, 2)
    if grng.random() < ops_cfg["grammar"][0]:
        g, via = grammar_degrade(cur, ops_cfg["grammar"][1], use_llm=use_llm)
        v = validate(g, cur, required)
        if v["ok"]:
            cur = g
        trace.append({"op": "grammar", "via": via, "ok": v["ok"], "reasons": v["reasons"]})

    # 3 code-mixing — CMD verification kept as designed: measure, compare, decide.
    # language_pair "en" (§5.5 knob) skips the op entirely: pure-English chains
    # pass through untouched and the trace records the skip.
    target = min(0.8, params.get("cmd", 0.3) * ops_cfg["code_mix"][1])
    if target > 0.05 and _op_rng(chain_seed, 13).random() < ops_cfg["code_mix"][0]:
        if params.get("language_pair", "hi-en") == "en":
            trace.append({"op": "code_mix", "ok": True, "skipped": True})
        else:
            c, measured, via = _code_mix_full(cur, target, use_llm=use_llm, lexicon_terms=lex)
            ok = abs(measured - target) <= params.get("cmd_tolerance", 0.25)
            if ok or not params.get("strict_cmd", False):
                cur = c
            trace.append({"op": "code_mix", "measured_cmd": measured, "target": target, "ok": ok, "via": via})

    # 4 register shift
    if _op_rng(chain_seed, 14).random() < ops_cfg["register"][0]:
        cur2 = register_shift(cur, params.get("register", "whatsapp-casual"), _op_rng(chain_seed, 4))
        v = validate(cur2, cur, required)
        trace.append({"op": "register", "ok": v["ok"]})
        cur = cur2

    # 5 terminology mangling (last)
    mrng = _op_rng(chain_seed, 5)
    if mrng.random() < ops_cfg["mangle"][0]:
        cur2 = mangle_terms(cur, lex, mrng, term_prob=ops_cfg["mangle"][1])
        v = validate(cur2, cur, required)
        trace.append({"op": "mangle", "ok": v["ok"]})
        cur = cur2

    return cur, trace
