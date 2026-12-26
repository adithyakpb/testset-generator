# 9. MVP Cut & Milestones

## 9.1 Demo / MVP — "the demo webpage"

One guided flow, end to end, that shows both differentiators (realistic noise + measured code-mixing):

**Upload → anonymize → lexicon/intents → single-turn generate (noise + CMD) → review → JSONL export.**

Uses, from the other sections:

| Layer | MVP slice |
|---|---|
| Modules (§5) | `ingest` (file upload only, CSV/JSONL/Parquet/txt), `anonymize` (Presidio + surrogates), `analyze` — lexicon + intents + register profile only, `generate` (single-turn, one expansion mode: paraphrase), `transform` (full chain incl. code-mixing, presets mild/moderate/heavy), `curate` (review queue, approve/edit/reject), `export` (JSONL only) |
| Tables (§3) | `users`, `projects`, `data_sources` (type=`upload`), `seed_records`, `anonymized_records`, `surrogate_maps`, `lexicon_terms`, `intent_clusters`, `register_profile`, `generation_jobs`, `test_cases`, `testsets` + one implicit v1 snapshot |
| APIs | auth, project CRUD, upload, job submit/poll (`anonymize`, `analyze`, `generate`), case list/update (review state), JSONL export |
| UI | upload page, run config (n per cluster, CMD slider, noise preset), progress view, review queue, export button |

**Deferred from MVP:** personas (use a default card), response specs (no assertions beyond must-include from lexicon), multi-turn/`dialogue_stats`, rollout, spec compiler, connectors, testset versioning, coverage, provenance UI beyond inline JSON, API keys/SDK/CLI. Schema keeps columns for these so no migrations break later — they're just unused.

## 9.2 v1

1. **Multi-turn rollout** (§5.6): user simulator + verifier + behavior dials seeded from `dialogue_stats`; `personas` table activated; generation jobs gain `rollout`.
2. **Response Spec authoring UI** (§5.4/5.7): SME-facing editor (style, tone, structure, must-include) compiled to generation constraints + `assertions[]`; `response_specs`, `spec_examples`; human-revised cases become few-shot anchors.
3. **Testset versioning**: `testset_versions`/`testset_cases`, publish/immutable snapshots, diff view.
4. **Connectors**: Postgres, S3, webhook push; per-connector field maps.
5. **Full exports**: CSV, DeepEval, Promptfoo formats; assertions travel with cases.
6. **SDK/CLI**: pip-installable `testset_gen` package; CLI wraps jobs; API keys (`users.api_key_hash`).
7. **Coverage analytics v0**: intents × CMD × noise-level matrix with gap flags (from existing tables — cheap once cases exist).

## 9.3 Later

- **Eval runner** — run testsets against endpoints and score (LLM-as-judge, rubric, regex). Assertions already exported in v1, so this adds no upstream changes.
- **Coverage analytics** full version + auto-suggested scenarios.
- **Collaboration extras**: workspaces, review-queue assignment, changelogs, richer audit trail.
- **Domain presets**: vertical packs (fintech/healthcare/support) for lexicon fallback + typical failure modes.
- **More language pairs** for code-mixing beyond Hinglish; pluggable pair config (LID model, transliteration, LID-tuned verification).
- Regression dashboards; SSO/multi-tenancy if self-host demand appears.

## 9.3b Deferred platform work (documented deferrals)

Promises made in design/04 §4, design/08 §8, and GOALS §3 that the MVP slice
does not implement. Recorded here — per the build audit (§3.1b
"missing-undocumented") — so each absence is a decision with a target phase,
not silent drift. **v1.x** = the next build phase, interleaved with the §9.2
list; **Later** = §9.3.

| Deferred | Source | Target | Rationale |
|---|---|---|---|
| Session auth, `users` table, two roles, `AUTH_DISABLED` | §8.1, §8.6 | v1.x | ~~demo runs single-tenant~~ **partially shipped 2026-12-26**: opt-in static API-key auth (`API_KEY` env → `X-API-Key`/Bearer gate on `/v1/*`, see commit 00d1369). Still deferred: real `users` table, per-user roles, session auth |
| Test-case revisions (edits create a revision; never silently overwritten) | §4.1, design/03 §3.3 | v1.x | needs a `test_case_revisions` table + review write path; review edits currently mutate cases in place |
| Jobs cancel + `partial` artifacts | §2.2, §4.5, §8.4 | v1.x | the `partial` status exists in the schema but nothing sets it; needs a cancel flag checked between steps |
| Pagination (`?limit&cursor`) + RFC 7807 `problem+json` error shape | §4.1, §8.4 | v1.x | list endpoints are unbounded and errors use FastAPI's `{"detail"}` shape — fine at demo scale, not at self-host scale |
| Scheduled retention purge of raw views | §8.1 | v1.x | purge currently happens only when an anonymize job runs; the §8.1 scheduler tick is missing |
| Pin-as-example flow (`use_as_example` → few-shot anchors) | §5.7, §6.2c | v1 (§9.2 #2) | ships with the spec authoring UI: `spec_examples` + human-revised anchors are that item's declared scope |
| Eval-metric concept (choose a generic/BYO metric; generate for it) | GOALS §3 | v1.x | small schema + prompt wiring riding on response specs; the eval *runner* itself stays §9.3 Later |
| Pasted-text + Parquet ingest | §5.1, §9.1 | v1.x | ingest handles csv/jsonl/txt only, yet Parquet is named in the MVP slice — a format branch + a paste-textarea path |
| Knobs: `surrogate_locale`, `sample_size`, `auto_approve`, `dedup_threshold`, `temperature` | §5.1, §5.4, §5.7 | v1.x | mostly schema/UI plumbing; `temperature` is a one-line gateway param, `surrogate_locale` needs a per-locale surrogate bank |
| Structured JSON logs, `request_id` propagation, `/metrics` | §8.3 | v1.x | self-host ops hardening; plain-text logging is acceptable for the demo |
| `LANGUAGE_PAIRS` / `TransformOp` registries | §8.5 | Later | extensibility substrate for §9.3 "more language pairs" and the §9.5 #3 transform-configurability question |

**Shipped from this ledger (2026-11-28):** the self-host LLM BYO-key flow
(§9.5 #7) — SHIPPED as BYOK: per-generation OpenRouter keys entered in the
Generate screen (stored browser-side by default, encrypted at rest in the job
config, never returned or logged), `openrouter` as a first-class server
provider (free-model default `google/gemma-4-26b-a4b-it:free`), and
deterministic degradation (`llm_mode="off"`) when no key exists anywhere —
resolving §9.5 open question #7 in favor of "own keys alongside every
provider".

**Shipped from this ledger (2026-12-26):** opt-in static API-key auth —
SHIPPED as `API_KEY` env → header gate on the `/v1` surface (commit 00d1369;
see the updated row above). Real session auth / `users` table / roles remain
deferred to v1.x.

## 9.4 Sequencing rationale

- **Differentiators first**: anonymize→lexicon→noise+CMD is the demo thesis; everything else is commodity testset tooling.
- **Single-turn machinery is the substrate for multi-turn** — rollout reuses personas, register, transform chain, and the job model; building it second is pure addition, not rework.
- **Spec editor before eval matters**: once assertions are compiled and exported at v1, an external eval runner is unnecessary; a built-in runner only earns its place when customers ask.
- **Versioning precedes eval/regression**: you can't track regressions across runs without immutable testset snapshots.
- **Analytics/presets ride on existing data**: coverage and presets need tables the MVP already populates, so they're cheap afterthoughts, not design drivers.

## 9.5 Open questions

1. **Language pairs at launch**: Hinglish only (best resources: L3Cube, GLUECoS, MeCorpus)? Or Hinglish + one more (Ta-En?); each pair needs LID + transliteration validation.
2. **Local-LLM quality bar for simulation**: multi-turn rollout and grammar-degradation are LLM-heavy — what minimum model size/quality do we certify for the Ollama offline profile?
3. **Transform chain configurability**: how much is UI-exposed (per-op sliders) vs preset-only? More knobs = more SME confusion; fewer = power-user complaints.
4. **Raw text retention**: is `raw_text_enc` kept by default, opt-in, or never — and what's the default TTL/purge policy for strict deployments?
5. **Anonymization threshold defaults**: conservative (more masked, less realistic) vs permissive (better synthesis, more leak risk) — where do we set the factory default?
6. **Intent cluster editing scope at MVP**: rename-only, or merge/split in the demo UI (adds API surface)?
7. **Self-host LLM BYO-key flow**: support own OpenAI/Anthropic keys alongside the offline profile, or offline-only for the demo deployment?
8. **Demo tenancy**: single shared demo project on testsets-generator.adithyakpb.com, or per-signup projects (needs user lifecycle earlier than otherwise planned)?
