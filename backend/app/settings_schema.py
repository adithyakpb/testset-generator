"""Per-project settings schema (design/08 §8.6): one `settings` JSON column on
the project row, validated against these Pydantic v2 models on every write.

Rules (§8.6):
- every stage knob is user-configurable with a sane default (the defaults are
  the values the pipeline used as hardcoded constants);
- unknown keys are REJECTED, not ignored (extra="forbid" everywhere);
- precedence: job-level params > project settings > built-in defaults —
  implemented by jobs.resolve_effective on top of resolve().

Field inventory follows the per-stage **Knobs:** lines in design/05. Group and
field names are the UI contract — do not rename.
"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class _StrictModel(BaseModel):
    """Base for all settings models: unknown keys are rejected (§8.6)."""

    model_config = ConfigDict(extra="forbid")


# ---- per-stage groups ----


class IngestSettings(_StrictModel):
    """§5.1 ingest knobs."""

    max_record_chars: int = Field(default=8000, description="Reject records longer than this many characters.")


class AnonymizeSettings(_StrictModel):
    """§5.2 anonymization knobs."""

    entity_types: list[str] = Field(
        default_factory=lambda: ["email", "phone", "card", "name", "date"],
        description="PII types to detect and replace with surrogates.")
    allow_list: list[str] = Field(
        default_factory=list,
        description="Exact values never treated as PII (kept verbatim).")
    use_presidio: bool = Field(
        default=True,
        description="Use the presidio enhancement when importable.")
    confidence_threshold: float = Field(
        default=0.5,
        description="Minimum detector score for a PII hit to be accepted.")


class AnalyzeSettings(_StrictModel):
    """§5.3 lexicon / register / intent knobs."""

    min_term_freq: int = Field(default=2, description="Minimum corpus frequency for a lexicon term.")
    ngram_range: list[int] = Field(
        default_factory=lambda: [1, 3],
        description="Inclusive [min, max] n-gram lengths for lexicon extraction.")
    top_k: int = Field(default=60, description="Keep at most this many lexicon terms.")
    min_cluster_size: int = Field(default=2, description="Minimum seeds per intent cluster.")
    max_clusters: int = Field(default=12, description="At most this many intent clusters.")
    embedding_backend: Literal["auto", "model2vec", "tfidf"] = Field(
        default="auto",
        description="Embedding backend for clustering; auto prefers model2vec when installed.")


class GenerationSettings(_StrictModel):
    """§5.4 generation knobs."""

    count: int = Field(default=5, description="Default number of cases per generation job.")
    messiness: Literal["mild", "moderate", "heavy"] = Field(
        default="moderate",
        description="Noise level alias for the transform preset (kept for the legacy job key).")
    cmd: float | None = Field(
        default=None,
        description="Fixed code-mix degree; None derives it from the register profile.")
    register: str | None = Field(
        default=None,
        description="Default register (e.g. whatsapp-casual); None uses the pipeline default.")
    use_llm: bool = Field(
        default=True,
        description="Use the LLM for drafting; False keeps deterministic fallbacks only.")
    variant_mode: Literal["paraphrase", "edge_case", "negative"] = Field(
        default="paraphrase",
        description="Variant strategy for generated cases.")


# ---- transform per-op sub-models ----
# Defaults mirror transforms.PRESETS["moderate"]: probability = chance the op
# runs on a case, intensity = how hard it bites when it runs.


class TyposOpSettings(_StrictModel):
    """Op 1 keyboard typos (moderate: always on, intensity 0.15)."""

    probability: float = Field(default=1.0, description="Chance the op runs on a given case.")
    intensity: float = Field(default=0.15, description="Fraction of words hit by typos.")


class GrammarOpSettings(_StrictModel):
    """Op 2 grammar degradation (moderate: 0.5 gate, 0.5 strength)."""

    probability: float = Field(default=0.5, description="Chance the op runs on a given case.")
    intensity: float = Field(default=0.5, description="Degradation strength (errors per rewrite).")


class CodeMixOpSettings(_StrictModel):
    """Op 3 code-mixing (moderate: always on, cmd_scale 1.0)."""

    probability: float = Field(default=1.0, description="Chance the op runs on a given case.")
    intensity: float = Field(default=1.0, description="Multiplier on the target CMD (preset cmd_scale).")


class RegisterOpSettings(_StrictModel):
    """Op 4 register shift (moderate: always on, light touch)."""

    probability: float = Field(default=1.0, description="Chance the op runs on a given case.")
    intensity: float = Field(default=0.5, description="Shift strength (no moderate-preset analog; 0.5 = light).")


class MangleOpSettings(_StrictModel):
    """Op 5 terminology mangling (moderate: 0.6 gate and strength)."""

    probability: float = Field(default=0.6, description="Chance the op runs on a given case.")
    intensity: float = Field(default=0.6, description="Fraction of lexicon terms mangled.")


class OpsSettings(_StrictModel):
    """Per-op probability/intensity overrides (preset "custom" uses these directly)."""

    typos: TyposOpSettings = Field(default_factory=TyposOpSettings, description="Op 1 keyboard typos.")
    grammar: GrammarOpSettings = Field(default_factory=GrammarOpSettings, description="Op 2 grammar degradation.")
    code_mix: CodeMixOpSettings = Field(default_factory=CodeMixOpSettings, description="Op 3 code-mixing.")
    register: RegisterOpSettings = Field(default_factory=RegisterOpSettings, description="Op 4 register shift.")
    mangle: MangleOpSettings = Field(default_factory=MangleOpSettings, description="Op 5 terminology mangling.")


class TransformSettings(_StrictModel):
    """§5.5 transform-chain knobs."""

    preset: Literal["mild", "moderate", "heavy", "custom"] = Field(
        default="moderate",
        description="Noise preset; 'custom' defers to the ops overrides.")
    language_pair: Literal["hi-en", "en"] = Field(
        default="hi-en",
        description="Code-mixing language pair for the chain.")
    use_llm: bool = Field(
        default=True,
        description="Use the LLM for grammar/code-mix ops; False uses pure-python fallbacks.")
    cmd_tolerance: float = Field(
        default=0.25,
        description="Max |measured - target| CMD before the code-mix op is flagged.")
    strict_cmd: bool = Field(
        default=False,
        description="Revert the code-mix op when the measured CMD misses the target "
                    "by more than cmd_tolerance (§5.5 verification; default keeps the "
                    "mixed text and only flags the trace).")
    ops: OpsSettings = Field(default_factory=OpsSettings, description="Per-op probability/intensity overrides.")


class ExportSettings(_StrictModel):
    """§5.7 export knobs."""

    default_format: Literal["jsonl", "csv"] = Field(
        default="jsonl",
        description="Format preselected in the UI export dialog.")


class PrivacySettings(_StrictModel):
    """§8.1 raw-text retention."""

    retain_raw: Literal["never", "until_curated", "forever"] = Field(
        default="until_curated",
        description="Raw upload text: never keep it, keep it (encrypted) until the "
                    "project is curated, or keep it forever.")


class ProjectSettings(_StrictModel):
    """Root settings document stored on Project.settings (§8.6)."""

    ingest: IngestSettings = Field(default_factory=IngestSettings, description="§5.1 ingest knobs.")
    anonymize: AnonymizeSettings = Field(default_factory=AnonymizeSettings, description="§5.2 anonymization knobs.")
    analyze: AnalyzeSettings = Field(default_factory=AnalyzeSettings, description="§5.3 analysis knobs.")
    generation: GenerationSettings = Field(default_factory=GenerationSettings, description="§5.4 generation knobs.")
    transform: TransformSettings = Field(default_factory=TransformSettings, description="§5.5 transform knobs.")
    export: ExportSettings = Field(default_factory=ExportSettings, description="§5.7 export knobs.")
    privacy: PrivacySettings = Field(default_factory=PrivacySettings, description="§8.1 raw-text retention.")


DEFAULTS: dict = ProjectSettings().model_dump()

# Legacy flat keys written before grouping (e.g. the demo project's
# {"default_cmd": 0.35, "preset": "moderate"}); lifted into their group on read
# so pre-schema projects keep working (§8.6: validated on write, migrated on read).
_LEGACY_FLAT_KEYS: dict[str, tuple[str, str]] = {
    "count": ("generation", "count"),
    "n_per_cluster": ("generation", "count"),
    "messiness": ("generation", "messiness"),
    "cmd": ("generation", "cmd"),
    "default_cmd": ("generation", "cmd"),
    "register": ("generation", "register"),
    "use_llm": ("generation", "use_llm"),
    "preset": ("transform", "preset"),
    "entity_types": ("anonymize", "entity_types"),
    "allow_list": ("anonymize", "allow_list"),
}


def deep_merge(base: dict, overlay: dict) -> dict:
    """Recursive merge: overlay wins; dicts merge, scalars and lists replace."""
    out = dict(base)
    for k, v in overlay.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def migrate_legacy(stored: dict | None) -> dict:
    """Lift legacy flat knobs into their group; explicit grouped values win."""
    legacy: dict = {}
    rest: dict = {}
    for k, v in (stored or {}).items():
        if not isinstance(v, dict) and k in _LEGACY_FLAT_KEYS:
            group, field = _LEGACY_FLAT_KEYS[k]
            legacy.setdefault(group, {})[field] = v
        else:
            rest[k] = v
    return deep_merge(legacy, rest)


def resolve(stored: dict | None) -> dict:
    """defaults <- stored, legacy flats migrated, validated against the schema.

    Returns the fully resolved settings document (all seven groups). Unknown keys
    or bad values raise pydantic.ValidationError — rejected, not ignored (§8.6).
    """
    merged = deep_merge(DEFAULTS, migrate_legacy(stored))
    return ProjectSettings.model_validate(merged).model_dump()
