# Testset Generator — Goals & Sub-Goals

A self-hostable tool (Docker) with a web demo UI hosted at testsets-generator.adithyakpb.com for generating test datasets ("testsets") for LLM-powered applications.

> **Status legend** (updated 2026-11-29): ✅ shipped · 🟡 partial · ⏳ planned/deferred
> (deferral rationale lives in `docs/design/09-mvp-roadmap.md` §9.3b; audit trail in `docs/AUDIT.md`).
> The site is **live and non-demo**: real Postgres, real pipeline, OpenRouter LLM (free model +
> fallback chain), BYOK for visitors, one-click demo project without uploading.

## 1. Core: Realistic Human-Input Test Cases
- ✅ Mimic real human input, seeded by **anonymised production data** (logs, chats, tickets).
  *(upload CSV/JSONL/txt → Presidio anonymization is structurally enforced before any LLM call; consistent format-preserving surrogates; raw text only encrypted at rest)*
- ✅ **Code-mixing** (e.g. Hinglish / regional language + English blends) derived from the dataset.
  *(CMD measured from the corpus, word-substitution + LLM smoothing, LID verification, transliteration guard; `hi-en` shipped — additional language pairs are a pluggable later item)*
- ✅ **Improper grammar** — typos, missing punctuation, informal phrasing, run-ons, casing errors.
  *(ordered transform chain: nlpaug/MulTypo-style typos with importance weighting → LLM grammar degradation → code-mix → register shift → terminology mangling; validators + per-op trace; mild/moderate/heavy presets + fully custom per-op knobs)*
- ✅ **Context-aware keywords & terminology** — auto-extract domain vocabulary, entities, jargon, and abbreviations *from the dataset itself* (including stemming/variant generation).
  *(KeyBERT+spaCy lexicon with frequencies/variants/typo'd surface forms mined from the user's corpus; typo forms feed the mangling op)*
- ✅ Configurable "messiness" levels (mild → heavy corruption) per testset.
  *(presets and per-op probability/intensity sliders in the Settings UI; every knob user-reachable per §8.6)*

## 2. Multi-Turn Conversations — ⏳ **next build phase (v1 #1)**
- ⏳ Generate realistic multi-turn dialogues (user + assistant), not just single prompts. Ease of annotation by the MSE/stakeholder
  *(single-turn machinery is complete and proven; simulator/verifier/rollout is the remaining build — prerequisites all in place: cost logging, transform chain, personas, multi-turn-aware exports)*
- ⏳ Generate good-bad-mid / tiered examples for custom metrics/LLM-as-a-judge
- ⏳ Support persona / intent drift across turns, follow-ups, clarifications, and context carry-over.
  *(designed: behavior dials — resistance, topic drift, frustration, clarification rate — seeded from measured dialogue stats)*
- ⏳ Golden / expected assistant behavior specified per turn or per conversation.
- ⏳ settings to adjust parameters of the generation: think _resistance, shifting intents, emotional dynamics_and other advanced stuff

## 3. Business Stakeholder & SME Workflow
- 🟡 eval criteria is generic. use that(choose from a list) or bring your own metric. BUT this only generates test cases for that metric.
  *(the Response Spec compiles to constraints + exported assertions [promptfoo `llm-rubric`, DeepEval metadata]; a pick-from-list "metric" concept is deferred to the ledger)*
- ✅ Non-technical users can define **"this is how I want responses to look"** — expected style, tone, structure, must-include facts.
  *(Response Spec: guided form UI, versioned rows, compiles into generation constraints + assertions + few-shot anchors)*
- 🟡 Simple UI for reviewing, editing, approving, and rejecting generated test cases (human-in-the-loop curation).
  *(review queue shipped: approve/reject/edit with reason, persona/cmd filters; missing: revision snapshots on edit, batch actions, pin-as-example — next-phase quick wins)*
- 🟡 Rubric / acceptance-criteria builder that compiles into evaluation criteria.
  *(spec form covers tone/structure/must-include/must-not-include/refusal with live lint; a fuller rubric builder rides on the metric concept)*

## 4. Developer Workflow
- ✅ Seed-based expansion: generate **more examples from seed data** (paraphrase, edge cases, negatives, adversarial).
  *(variant modes `paraphrase | edge_case | negative` wired end to end, deterministic per seed)*
- 🟡 Programmatic access: API / SDK / export (JSONL, CSV, Harbor-style eval formats).
  *(REST `/v1` API complete; exports shipped for JSONL, CSV, **DeepEval goldens**, **Promptfoo YAML**; SDK/CLI deferred to the ledger)*
- ⏳ Git-friendly project files; scriptable pipelines; CI integration.
  *(rides on the SDK/CLI item; exports are CI-consumable today)*

## 5. Data Connectivity (self-hosted instance)
- ⏳ Connect to your own data sources: databases, data warehouses, files (CSV/JSON/Parquet), object storage, chat logs, ticketing systems. - either over MCP or REST HTTPS. in your own cloud.
  *(files CSV/JSONL/txt shipped; Parquet + pasted-text and DB/S3/ticketing connectors are ledger items; **one-click demo project** shipped so the pipeline can be explored with zero data)*
- ✅ PII anonymisation / masking pipeline before data is used as seed material.
  *(conversation-aware detection planned at Presidio level; raw plaintext never stored, never sent to any LLM — enforced, with tests)*
- ✅ Data stays local — a key selling point vs. SaaS.
  *(self-hosted compose; loopback-only binds + tunnel posture; BYOK keeps visitor keys in their own browser)*

## 6. Evaluation Integration (recommended addition) — ⏳ intentionally out of scope (v1)
- ⏳ Run generated testsets against a deployed LLM app / endpoint and score responses (LLM-as-judge, rubric scoring, regex/keyword assertions, similarity thresholds).
  *(bridge shipped instead: assertions travel with every export in DeepEval/Promptfoo shapes)*
- ⏳ Regression tracking across versions.
  *(needs testset versioning — Phase C of the next plan)*

## 7. Coverage & Quality Analytics (recommended addition) — ⏳ deferred (cheap once cases exist)
- ⏳ Coverage matrix: intents × personas × languages × edge cases; flag gaps in the testset.
  *(all dimensions already stored per case — the matrix is a query + UI away; scheduled Phase C)*
- ⏳ Auto-suggest underrepresented scenarios.

## 8. Collaboration & Governance (recommended addition)
- 🟡 Projects/workspaces, roles (SME vs. developer), review queues, versioning of testsets, changelogs.
  *(single-tenant project shipped with demo-on-demand; roles/auth ledgered with Cloudflare Access as stopgap; versioning scheduled Phase C)*
- ✅ Audit trail of how a test case was generated (provenance).
  *(per-case provenance: seed ids, chain params, spec version, prompt hash, job id — plus a per-call `llm_calls` audit table with tokens/latency/model, never keys)*

## 9. Domain Presets (recommended addition) — ⏳ Later

## Shipped beyond the original goals
- **BYOK** — visitors bring their own OpenRouter key (browser-only storage, encrypted at rest per job, never logged) and pick from live free models; server default is a free model with an automatic fallback chain when one saturates; with no key anywhere, generation degrades visibly to deterministic drafts (`llm_mode: byok | server | off`).
- **One-click demo** — `Explore with demo data` creates a fully-seeded demo project and runs the visible pipeline (no upload), verified end to end on the live site.
- **Operations** — hardened self-host posture (loopback + Cloudflare Tunnel), real `/health`, compose smoke in CI, `status.sh`, go-live/server-bootstrap scripts, per-job token/cost accounting.

## Non-Goals (v1)
- Full observability/tracing platform (assume integration, e.g. export to existing tools).
- General-purpose data labelling/annotation tooling.
