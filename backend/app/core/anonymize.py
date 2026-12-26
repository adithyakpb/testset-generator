"""Anonymize: PII detection + consistent per-project surrogates.

Detection uses Presidio's AnalyzerEngine (NER + patterns) when presidio-analyzer
and its spaCy model are available (optional `nlp` extra); the regexes below run
in that case too as a safety net, and alone — with zero optional deps and zero
network — as the guaranteed-offline baseline. Substitution is always our own
format-preserving surrogates: one real value -> one fake value for the lifetime
of the _Surrogates instance (design 05 §5.2; PII posture in design 08 §8.1).
"""
import hashlib
import re
from collections.abc import Collection

EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}")
PHONE_RE = re.compile(r"(?:\+91[\-\s]?)?[6-9]\d{4}[\-\s]?\d{5}|\b\d{3}[\-\s]\d{3}[\-\s]\d{4}\b")
# name-ish: "I am/bought by <Capitalized Name>" style — deliberately crude
NAME_RE = re.compile(r"\b(?:my name is|name:|I am|this is)\s+([A-Z][a-z]+(?:\s[A-Z][a-z]+)?)\b")
CARD_RE = re.compile(r"\b(?:\d[ -]?){12,15}\d\b")  # 13-16 digits, ends on a digit
# dates: 2024-11-27 | 12/05/2027 | June 12th, 2024 | 12 June 2024; candidates
# are range-checked by _plausible_date so phone fragments don't pass as dates
_MON = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept|Sep|Oct|Nov|Dec)[a-z]*"
DATE_RE = re.compile(
    rf"\b\d{{4}}[-/]\d{{1,2}}[-/]\d{{1,2}}\b"
    rf"|\b\d{{1,2}}[-/]\d{{1,2}}[-/]\d{{2,4}}\b"
    rf"|\b{_MON}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b"
    rf"|\b\d{{1,2}}(?:st|nd|rd|th)?\s+{_MON}\.?,?\s+\d{{4}}\b",
    re.IGNORECASE,
)
# order/ticket ids only when explicitly labeled ("order #12345") — bare numbers
# are left alone so quantities and years never get mangled
ORDER_RE = re.compile(
    r"\b(?:orders?|tickets?)\s*(?:id|num(?:ber)?|no\.?)?\s*[:#]?\s*#?\s*(\d{4,16})\b",
    re.IGNORECASE,
)

try:  # optional detection engine (`nlp` extra); never required for install/runtime
    import presidio_analyzer  # noqa: F401

    PRESIDIO_AVAILABLE = True
except Exception:  # pragma: no cover  # noqa: BLE001
    PRESIDIO_AVAILABLE = False

# Presidio entity type -> surrogate kind ("DATE" is the pre-2.0 name).
_PRESIDIO_KINDS = {
    "PERSON": "name",
    "PHONE_NUMBER": "phone",
    "EMAIL_ADDRESS": "email",
    "CREDIT_CARD": "card",
    "DATE_TIME": "date",
    "DATE": "date",
    "LOCATION": "location",
    "IBAN_CODE": "iban",
}
_MIN_SCORE = 0.4  # below this a Presidio hit is noise; the regexes still cover it

_analyzer = None  # lazily built (AnalyzerEngine, [entity types]); None = regex path
_analyzer_failed = False  # sticky: a failed build (no spaCy model) never retries


def _get_analyzer():
    """Build the Presidio AnalyzerEngine once; None means regex-only.

    Presidio needs a spaCy model at runtime; if the import or the model is
    missing we degrade to the regex path silently."""
    global _analyzer, _analyzer_failed
    if _analyzer is not None or _analyzer_failed:
        return _analyzer
    if not PRESIDIO_AVAILABLE:
        _analyzer_failed = True
        return None
    try:
        from presidio_analyzer import AnalyzerEngine

        engine = AnalyzerEngine()  # loads en_core_web_sm; raises if not downloaded
        supported = set(engine.get_supported_entities(language="en"))
        _analyzer = (engine, [e for e in _PRESIDIO_KINDS if e in supported])
    except Exception:  # pragma: no cover - only exercisable with the nlp extra  # noqa: BLE001
        _analyzer_failed = True  # degrade to regex silently
        _analyzer = None
    return _analyzer


_FIRST = ["Riya", "Arjun", "Priya", "Rohan", "Neha", "Sameer", "Ananya", "Kabir"]
_DOMAINS = ["example.com", "mail.example.com", "test.example.in"]
_FLOOR = ["2A", "3B", "4C", "5D", "6E"]
_PLACES = ["Pune", "Indore", "Nagpur", "Kochi", "Surat"]
_MONTHS = ["January", "February", "March", "April", "May", "June",
           "July", "August", "September", "October", "November", "December"]


def _phone_fake(real: str, h: bytes) -> str:
    """Keep the matched shape: +91 prefix, separators and digit count. Indian
    mobiles keep the 98xx lead the baseline has always used."""
    prefix, body = ("+91", real[3:]) if real.startswith("+91") else ("", real)
    digits = [ch for ch in body if ch.isdigit()]
    lead = "98" if len(digits) == 10 and digits[0] in "6789" else ""
    fake = (lead + "".join(str(b % 10) for b in h[: len(digits)]))[: len(digits)]
    it = iter(fake)
    return prefix + "".join(next(it) if ch.isdigit() else ch for ch in body)


def _card_fake(real: str, h: bytes) -> str:
    """Keep grouping/separators and length; everything but the last 4 digits
    is masked so the fake is visibly not a real card."""
    keep = {i for i, ch in enumerate(real) if ch.isdigit()}
    keep = set(sorted(keep)[-4:])
    out, ki = [], 0
    for i, ch in enumerate(real):
        if i in keep:
            out.append(str(h[ki % len(h)] % 10))
            ki += 1
        else:
            out.append("X" if ch.isdigit() else ch)
    return "".join(out)


def _month_fake(real: str, h: bytes) -> str:
    fake = _MONTHS[h[6] % len(_MONTHS)]
    if real.isupper():
        return fake.upper()
    if real.islower():
        return fake.lower()
    return fake if real.capitalize() in _MONTHS else fake[:3]  # abbrev stays abbrev


def _date_fake(real: str, h: bytes) -> str:
    """Date-shaped fake: same layout (component order, separators, padding),
    new plausible values."""
    d = lambda i: h[i % len(h)]
    m = re.fullmatch(r"(\d{4})([/-])(\d{1,2})([/-])(\d{1,2})", real)
    if m:  # ISO: year-month-day
        year, month, day = 1950 + d(2) % 76, 1 + d(3) % 12, 1 + d(4) % 28
        return (f"{year:04d}{m.group(2)}{month:0{len(m.group(3))}d}"
                f"{m.group(4)}{day:0{len(m.group(5))}d}")
    m = re.fullmatch(r"(\d{1,2})([/-])(\d{1,2})([/-])(\d{2,4})", real)
    if m:  # d/m/y or m/d/y — mirror whichever reading the original implies
        _first, b = int(m.group(1)), int(m.group(3))
        day, month = 1 + d(3) % 28, 1 + d(4) % 12
        first, second = (month, day) if b > 12 else (day, month)
        year = f"{d(5) % 100:0{len(m.group(5))}d}" if len(m.group(5)) == 2 \
            else f"{1950 + d(5) % 76:04d}"
        return (f"{first:0{len(m.group(1))}d}{m.group(2)}"
                f"{second:0{len(m.group(3))}d}{m.group(4)}{year}")
    m = re.fullmatch(r"([A-Za-z]+)(\.?)(\s+)(\d{1,2})(st|nd|rd|th)?(,?)(\s+)(\d{4})", real)
    if m:  # "June 12th, 2024"
        return (f"{_month_fake(m.group(1), h)}{m.group(2) or ''}{m.group(3)}"
                f"{1 + d(6) % 28:0{len(m.group(4))}d}{m.group(5) or ''}"
                f"{m.group(6) or ''}{m.group(7)}{1950 + d(7) % 76}")
    m = re.fullmatch(r"(\d{1,2})(st|nd|rd|th)?(\s+)([A-Za-z]+)(\.?)(,?)(\s+)(\d{4})", real)
    if m:  # "12 June 2024"
        return (f"{1 + d(6) % 28:0{len(m.group(1))}d}{m.group(2) or ''}{m.group(3)}"
                f"{_month_fake(m.group(4), h)}{m.group(5) or ''}"
                f"{m.group(6) or ''}{m.group(7)}{1950 + d(7) % 76}")
    return f"<date-{h[0]:x}>"  # unmatched shape: opaque fallback


def _digits_fake(real: str, h: bytes) -> str:
    """Same-length digit run for labeled ids (order/ticket); no leading zero."""
    rest = "".join(str(b % 10) for b in h[1 : len(real)])
    return (str(1 + h[0] % 9) + rest)[: len(real)]


class _Surrogates:
    """Deterministic per-project surrogate store (thin slice: in-memory per job,
    persisted into SurrogateMap by the caller). Keys are "<kind>:<real>" so the
    same string detected as two kinds gets a shape-correct fake for each."""

    def __init__(self, mapping: dict | None = None):
        self.mapping = mapping or {}

    def get(self, real: str, kind: str) -> str:
        key = f"{kind}:{real}"
        if key in self.mapping:
            return self.mapping[key]
        h = hashlib.sha256(f"{kind}:{real}".encode()).digest()
        if kind == "email":
            fake = f"user{h[0]}@{_DOMAINS[h[1] % len(_DOMAINS)]}"
        elif kind == "phone":
            fake = _phone_fake(real, h)
        elif kind == "card":
            fake = _card_fake(real, h)
        elif kind == "date":
            fake = _date_fake(real, h)
        elif kind == "order":
            fake = _digits_fake(real, h)
        elif kind == "name":
            pool = [n for n in _FIRST if n.lower() != real.strip().lower()] or _FIRST
            fake = pool[h[0] % len(pool)]
        elif kind == "location":
            fake = _PLACES[h[0] % len(_PLACES)]
        else:
            fake = f"<{kind}-{h[0]:x}>"
        if fake == real:  # a surrogate must never equal the real value (PII leak)
            fake = f"<{kind}-{h[1]:x}>"
        self.mapping[key] = fake
        return fake


_REGEX_PATTERNS = (
    (EMAIL_RE, "email", 0),
    (CARD_RE, "card", 0),
    (ORDER_RE, "order", 1),
    (PHONE_RE, "phone", 0),
    (NAME_RE, "name", 1),
    (DATE_RE, "date", 0),
)

_KIND_PRIORITY = {"email": 0, "card": 1, "order": 2, "phone": 3,
                  "name": 4, "date": 5, "location": 6, "iban": 7}


def _plausible_date(parts: list[str]) -> bool:
    """Numeric date triple — d/m/y, m/d/y or ISO y/m/d; rejects digit runs that
    only look dateish (e.g. fragments inside phone numbers)."""
    if len(parts[0]) == 4:  # ISO: year first
        y, mth, day = int(parts[0]), int(parts[1]), int(parts[2])
        return 1900 <= y <= 2100 and 1 <= mth <= 12 and 1 <= day <= 31
    a, b, y = parts
    if len(y) == 4 and not 1900 <= int(y) <= 2100:
        return False
    av, bv = int(a), int(b)
    return (1 <= av <= 31 and 1 <= bv <= 12) or (1 <= bv <= 31 and 1 <= av <= 12)


def _regex_candidates(text: str) -> list[dict]:
    cands: list[dict] = []
    for pattern, kind, group in _REGEX_PATTERNS:
        for m in pattern.finditer(text):
            if kind == "date":
                parts = re.findall(r"\d+", m.group(0))
                if len(parts) == 3 and not _plausible_date(parts):
                    continue
            start, end = (m.start(group), m.end(group)) if group else (m.start(), m.end())
            cands.append({"kind": kind, "start": start, "end": end,
                          "value": m.group(group), "full": m.group(0)})
    return cands


def _presidio_candidates(text: str, engine, entities: list[str],
                         context: list[str] | None,
                         confidence_threshold: float | None = None) -> list[dict]:
    try:
        results = engine.analyze(text=text, language="en", entities=entities,
                                 context=list(context) if context else None)
    except Exception:  # noqa: BLE001 - a bad engine call must never fail the job
        return _regex_candidates(text)
    floor = _MIN_SCORE if confidence_threshold is None else max(0.0, confidence_threshold)
    cands = [
        {"kind": _PRESIDIO_KINDS[r.entity_type], "start": r.start, "end": r.end,
         "value": text[r.start:r.end], "full": text[r.start:r.end]}
        for r in results
        if r.score >= floor and r.entity_type in _PRESIDIO_KINDS
    ]
    return cands + _regex_candidates(text)  # regexes stay as the safety net


def _keep_piece(text: str, kind: str, start: int, end: int, chosen: list[dict]) -> None:
    piece = text[start:end]
    if end - start >= 2 and any(ch.isalnum() for ch in piece):
        chosen.append({"kind": kind, "start": start, "end": end,
                       "value": piece, "full": piece})


def _resolve(text: str, cands: list[dict]) -> list[dict]:
    """Pick at most one winner per span. A candidate fully inside another is
    dropped (replacing the container covers it); a partially overlapping
    lower-priority candidate is trimmed to its leftover so no PII fragment
    escapes beside a stronger match."""
    todo = sorted(cands, key=lambda c: (_KIND_PRIORITY.get(c["kind"], 9),
                                        c["start"], c["start"] - c["end"]))
    todo = [c for c in todo if not any(
        o is not c and (o["start"], o["end"]) != (c["start"], c["end"])
        and o["start"] <= c["start"] and c["end"] <= o["end"] for o in todo)]
    chosen: list[dict] = []
    for c in todo:
        s, e = c["start"], c["end"]
        overlapping = sorted((k for k in chosen if k["start"] < e and s < k["end"]),
                             key=lambda k: k["start"])
        if not overlapping:
            chosen.append(c)
            continue
        left = s
        for k in overlapping:
            if left < k["start"]:
                _keep_piece(text, c["kind"], left, k["start"], chosen)
            left = max(left, k["end"])
        if left < e:
            _keep_piece(text, c["kind"], left, e, chosen)
    return chosen


def detect_and_anonymize(
    text: str,
    surrogates: _Surrogates | None = None,
    allow_list: Collection[str] | None = None,
    context: list[str] | None = None,
    entity_types: Collection[str] | None = None,
    use_presidio: bool = True,
    confidence_threshold: float | None = None,
) -> tuple[str, list[dict]]:
    """Return (anonymized_text, pii_spans). Spans reference the ORIGINAL text.

    allow_list: exact (case-insensitive) strings that are never anonymized;
    None keeps the default behavior. context: sibling turns of the same
    conversation, passed to Presidio's context-aware scoring when that engine
    runs (the regex path ignores it) — PII in multi-turn text is
    context-dependent (RESEARCH §2.5). entity_types: keep only these surrogate
    kinds (email/phone/card/name/date/order/location/iban); None keeps all.
    use_presidio: False forces the regex path even when the engine is built.
    confidence_threshold: minimum Presidio score for a hit (regex hits are
    unscored and always kept); None uses the built-in floor."""
    surrogates = surrogates or _Surrogates()
    analyzer = _get_analyzer() if use_presidio else None
    cands = _presidio_candidates(text, *analyzer, context, confidence_threshold) if analyzer \
        else _regex_candidates(text)
    if entity_types:
        wanted = set(entity_types)
        cands = [c for c in cands if c["kind"] in wanted]
    allowed = {a.lower() for a in allow_list} if allow_list else set()
    out, spans, pos = [], [], 0
    for c in sorted(_resolve(text, cands), key=lambda c: c["start"]):
        if c["value"].lower() in allowed or c["full"].lower() in allowed:
            continue  # allow-listed: leave the text as-is, emit no span
        out.append(text[pos:c["start"]])
        out.append(surrogates.get(c["value"], c["kind"]))
        spans.append({"type": c["kind"], "start": c["start"], "end": c["end"]})
        pos = c["end"]
    out.append(text[pos:])
    return "".join(out), spans
