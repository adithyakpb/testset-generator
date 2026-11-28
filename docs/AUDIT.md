# Build Audit — testset-generator

Audit of the two build phases (MVP thin slice + integration/upgrade phases) against
`docs/GOALS.md`, `docs/design/01–09`, and `docs/RESEARCH.md` §1. Every finding cites
`file:line`. Severity: **P1** correctness/PII/product-integrity bug · **P2** gap vs goal
(promised but missing/partial) or redundant/duplicated logic · **P3** polish.
Verification method: static review of all backend/frontend sources (AST-parse clean),
cross-checked against docker/deploy/config files and the design docs. Backend tests
could not be executed in the audit sandbox (no venv with deps); test-code citations are
from reading the tests.

---

## 1) Executive summary

- **The §8.1 headline claim is false in code**: "anonymization-before-LLM ordering is structural" — nothing enforces it. `jobs.py` generate branch happily falls back to raw text (`s.anon_text or s.text`, jobs.py:92,208) and neither the router (routers.py:212) nor the runner checks that anonymize succeeded. A concrete PII path exists: analyze-before-anonymize puts spaCy-NER *entity terms* (real names) into the lexicon, and generation injects lexicon terms into the gateway prompt (`TERMS:` line, generate.py:91).
- **Raw PII is stored in plaintext in two places** despite §8.1's encryption-at-rest promise: `upload_rejects.raw_excerpt` (db.py:179) and `seed_records.text` until an anonymize run purges it (routers.py:116) — a project that never runs anonymize keeps raw text forever regardless of `retain_raw`.
- **The shipped Docker image cannot boot against Postgres**: `backend/Dockerfile:13` copies only `app/`, so `alembic.ini` + `alembic/` are absent and `init_db()`'s postgres path (db.py:198–204) crashes on startup. GHCR deploys (deploy-server.yml) ship this image.
- **The offline/Ollama profile is broken by env-var drift**: code reads `LLM_BASE_URL` (llm.py:25) while compose/.env.example/design docs specify `OLLAMA_BASE_URL` — `LLM_PROVIDER=ollama` would call api.openai.com, violating §8.1 "zero external calls". `anthropic` is advertised but unimplemented (routed through the OpenAI-compat client).
- **The MVP flow cannot be completed from the UI against a real backend**: no code path calls the anonymize job, the analyze "Re-extract" button is dead (Analysis.tsx:28), intent rename mutates only client state (Analysis.tsx:74–79), and **there is no create-testset API method at all** — so no testset ⇒ no export. Demo mode's pre-seeded store masks all of this.
- **Refusal assertions are exported broken**: spec_compiler.py:89 builds the pattern `re.escape(message)[:0] or "refusal expected"` — always the literal string `"refusal expected"`, which downstream eval tooling will treat as a regex that must match the response.
- **Review edits silently overwrite cases** (routers.py:282–293), violating design/04 §4.1 "never silently overwritten — edits create a new revision" and design/03 §3.3 full-snapshot revisions; `test_case_revisions` doesn't exist.
- **Several user-reachable knobs are silently dead**: `variant_mode` sent by the wizard is dropped by the backend model (routers.py:198–209); `embedding_backend` and `language_pair` settings are accepted then discarded (jobs.py `_accepted_kwargs`; transforms `apply_chain` never reads `language_pair`); the wizard offers registers/variant values that don't exist backend-side.
- **Documented deferrals are respected** (multi-turn, connectors, versioning tables, eval runner, SDK/CLI, vectors wiring, BYO-key/demo tenancy) — but auth (§8.1/§8.6), pagination/cursors, RFC7807 errors, and jobs-cancel are **missing without deferral documentation**.
- Redundancy cluster: four separate Hinglish vocabularies, duplicated export builders (frontend demo vs backend), two divergent CMD measurement formulas, triple-sourced preset tables, and a handful of dead code paths (`set_provider`, `ctx["seeds"]`, `SurrogateMap`, `DATA_DIR`).

---

## 2) P1 findings

### P1-1 — "Anonymization-before-LLM is structural" is not enforced; raw text can reach the gateway
Design/08 §8.1 (design/08-cross-cutting.md:5) claims the ordering "is enforced by the job scheduler: `generate` … cannot run until the project's `anonymize` job has succeeded."
Reality:
- `jobs.py:191–261` (generate branch) has **no guard** on anonymization state.
- `routers.py:212–222` `create_generation_job` has **no guard** either.
- `jobs.py:92` and `jobs.py:208` both use `s.anon_text or s.text` — i.e. **raw text is the fallback**, not the exception, whenever anonymize hasn't run.
- Concrete leak path today: upload → analyze job (jobs.py:86–118 uses the same raw fallback) → `analyze._ner_terms` (analyze.py:287–304) lifts *real person names* into `lexicon_terms` → generate job injects them into the gateway prompt (`TERMS:` line, generate.py:91, via jobs.py:205,241) → LLM gateway. Also `GET /projects/{pid}/seeds` returns raw `text` to any caller (routers.py:101).
- No test covers generate-without-anonymize (test_api.py always anonymizes first) — which is why this survived.

**fix:** in `create_generation_job` (and defensively in `run_job`'s generate branch) require that every `SeedRecord` in the project has `anon_text` (or that an anonymize job succeeded after the last upload); raise a 409/job-failure that names the missing stage (§8.4). Delete the `or s.text` fallbacks in jobs.py:92,208. Add a regression test: create project → upload → generate must fail; add a test asserting no raw seed substring ever appears in any `llm_calls` prompt hash input (gateway-level guard in `set_job_context`).

### P1-2 — Raw PII stored unencrypted: `upload_rejects.raw_excerpt`, and `seed_records.text` pre-anonymize
Design/08 §8.1:6 "uploads and raw views are encrypted at rest"; design/03 §3.3:46 "raw text lives only in `seed_records.raw_text_enc` (encrypted …); every downstream table holds anonymized data only."
Reality:
- `db.py:179` `raw_excerpt = Column(Text)` — populated with **plaintext raw text** (120 chars) by ingest (ingest.py:21,40,50,62) and persisted by the router (routers.py:122–125). Malformed rows are exactly the rows most likely to contain messy PII.
- `routers.py:116` stores raw text in **both** `raw_text_enc=encrypt(...)` and plaintext `text` (ingest puts it there, ingest.py `_add`). The in-code comment (routers.py:114–115) admits "s.text stays the working copy until the anonymize job applies the retention policy" — so any project that never runs anonymize keeps raw plaintext at rest forever, and `retain_raw=never` is not honored until an anonymize job happens to run.
- `raw_text_enc`/`text` are never even decrypted on read paths that need the raw view (no reader for `raw_text_enc` exists — the "keep for re-runs/audit" value of `retain_raw: forever` is unrealized: jobs.py:161–166 skips re-anonymizing rows with empty `text`, and nothing restores from `raw_text_enc`).

**fix:** store only `raw_text_enc` at ingest and leave `text` NULL until the anonymize job fills the anon view (drop the dual-write); encrypt or mask `raw_excerpt` (e.g. store first 40 chars with PII kinds redacted, or encrypt the excerpt); honor `retain_raw=never` at ingest time; add a `decrypt` reader path or drop `retain_raw: forever` from the schema until it does something.

### P1-3 — Backend Docker image is missing Alembic assets → Postgres deployments crash at startup
`backend/Dockerfile:13` copies only `app ./app`. `init_db()` (db.py:197–204) resolves `_ALEMBIC_INI = /app/alembic.ini` and `_ALEMBIC_DIR = /app/alembic` (db.py:15–17); neither exists in the image, so on the compose default (`DATABASE_URL=postgresql+psycopg://…`, docker-compose.yml:17) `command.upgrade(cfg, "head")` raises (missing script directory) and the API never boots. `deploy-server.yml` pushes exactly this image to GHCR for self-hosters. CI never builds the image (ci.yml runs pytest + frontend build only), so nothing catches it.

**fix:** add `COPY alembic.ini ./` and `COPY alembic ./alembic` to backend/Dockerfile (before/with `COPY app`); add a compose smoke test to CI (`docker compose up api` + `GET /health`) so image-level breakage is caught.

### P1-4 — Ollama/offline profile wired to the wrong env var; `anthropic` advertised but not implemented
- Code: `BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.openai.com/v1")` (llm.py:25).
- Documented/wired everywhere else: `OLLAMA_BASE_URL` (docker-compose.yml:25, .env.example:19, design/02 §2.4:57, design/08 §8.6:56).
- Consequence: the documented offline profile (`LLM_PROVIDER=ollama` + `--profile local`) leaves BASE_URL at api.openai.com — external calls from a supposedly offline deployment (§8.1:9 "offline profile … makes zero external calls"), then 3 retries and a failed job.
- `anthropic` is listed as a provider in docker-compose.yml:22, .env.example:15, design/08 §8.5:43, but `get_provider()` (llm.py:200–202) routes anything ≠ mock through `OpenAICompatProvider` → Anthropic keys would be sent to OpenAI's endpoint. Design/02 §2.1:16 also promises "OpenAI/Anthropic".

**fix:** read `OLLAMA_BASE_URL` (keep `LLM_BASE_URL` as an override) and default BASE_URL to the Ollama endpoint when `LLM_PROVIDER=ollama`; either implement an Anthropic backend or remove `anthropic` from compose/.env.example/docs and track it as a deferral.

### P1-5 — HTTP-mode product flow is not completable from the UI (anonymize/analyze untriggerable, no testset creation)
The MVP slice (design/09 §9.1:16) promises "upload page … run anonymization → job progress bar … review queue, export button"; design/07 §7.2 screen 2/3 promise "Run anonymization" and a lexicon "extract" button, screen 7 testsets with creation.
Reality:
- **No frontend code calls `POST /seeds/anonymize` or `POST /lexicon`** (grep over `frontend/src` shows zero call sites; `api.ts` `ApiClient` at api.ts:283–306 has no such methods). Data.tsx:66 instead claims "Files are PII-scanned then anonymized automatically" and upload success says "queued for PII scan" (Data.tsx:37) — nothing is queued.
- `Analysis.tsx:28` "Re-extract" button has **no onClick**; `Analysis.tsx:74–79` "Rename" mutates the local query-cache object only (`i.name = name`) — no API call, lost on refetch.
- **No `createTestset` exists anywhere in the frontend** (grep: 0 hits); `Testsets.tsx` empty state says "approve cases in the review queue and create one" (Testsets.tsx:66) but offers no creation. Backend `POST /projects/{pid}/testsets` (routers.py:308) is unreachable from the UI ⇒ in HTTP mode **export is impossible** (exports require a testset id, routers.py:322–327).
- Demo mode works only because `api.ts` pre-seeds two testsets (api.ts:876–891).
- Dashboard hardcodes pipeline status ("4/5 sources anonymized", "10 lexicon terms · 6 intents", "v3 saved", counts) even in HTTP mode (Dashboard.tsx:13–15,51–59) — the §7.4 "empty-state checklist per project" is faked.

**fix:** add ApiClient methods + buttons: run-anonymize (per-project, with job progress per §7.4), run-analyze (wire the existing button), and a testset-creation flow (e.g. "create testset from approved cases" on Testsets screen); drive the Dashboard checklist from real query data; correct the "automatically anonymized" copy.

### P1-6 — Refusal-policy assertion compiles to a nonsense regex
`spec_compiler.py:89`:
```python
assertions.append({"scorer": "regex", "pattern": re.escape(refusal.get("message", ""))[:0] or "refusal expected", ...})
```
`[:0]` always yields `""` (falsy), so `pattern` is **always the literal string `"refusal expected"`**. These assertions are stored on cases and exported (design/06 §6.2b; exporters map regex → promptfoo `regex`/deepeval metadata), so every case whose user turn mentions a trigger hint ships a matcher that can only pass if the assistant literally writes "refusal expected". Design/06 §6.2 requires "expectation that the response refuses; otherwise vacuous".

**fix:** emit `{"scorer": "llm_judge", "criterion": "must refuse/redirect: <message>", "source": "refusal_policy", "expect_refusal": True}` (and keep `message`), or map behavior→ a real deterministic check; add a golden test for refusal assertions in test_exporters.py.

---

## 3) P2 gaps vs goal

### 3.1 GOALS.md §1–9 / design-doc promise → status matrix

| Goal / promise (source) | Status | Evidence |
|---|---|---|
| §1 realistic noise: typos/grammar/register (GOALS §1) | **implemented** | transforms.py ops 1/2/4; presets mild/moderate/heavy (transforms.py:482–486) |
| §1 code-mixing derived from dataset + CMD slider | **implemented** (measurement divergence, see 3.2) | analyze.register_profile (analyze.py:348–369); transforms `_code_mix_full` (transforms.py:389–423); CMD knob jobs.py→generate |
| §1 terminology auto-extracted from dataset incl. typo forms | **implemented** | analyze.py `extract_lexicon`/`_typo_forms` (analyze.py:200–337) |
| §1 configurable messiness per testset | **implemented** | job `messiness` → transform.preset (jobs.py:67–78) |
| §2 multi-turn conversations, dials, verifier | **missing-documented-deferral** (roadmap v1 #1) — but UI *offers* multi_turn and backend silently generates single-turn | App/Generate.tsx:76–81; jobs.py generate branch ignores `mode`; GenJobIn.mode is a bare `str` (routers.py:202) |
| §3 SME response-spec workflow | **implemented/partial** | spec editor (Spec.tsx), compiler+assertions (spec_compiler.py); missing: intent_overrides UI (§6.4), pin-as-example (see 3.1b), "check against spec" button |
| §3 "choose a generic eval metric or BYO; generate cases for that metric" | **missing-undocumented** | no metric concept anywhere in code/schema |
| §3 review queue approve/reject/edit | **implemented/partial** | routers.py:273–298; no reason capture in UI (Review.tsx:42 sends no `reason`), no batch ops/keyboard shortcuts (§7.4), no `in_review` state ever set |
| §4 deterministic seeded generation | **implemented** | generate.py seeds; test_determinism.py |
| §4 exports JSONL/CSV/DeepEval/Promptfoo | **implemented** | routers.py:322–345, exporters.py |
| §4 API/SDK/CLI; git-friendly project files; CI | **partial** — API yes; SDK/CLI **missing-documented-deferral** (roadmap v1 #6); "project files" concept absent | — |
| §5 data connectivity | upload-only; connectors **missing-documented-deferral** (roadmap v1 #4); §5.1 "pasted text" and **Parquet** (§9.1 MVP row explicitly lists Parquet) **missing-undocumented** | ingest.py handles csv/jsonl/txt only (ingest.py:16–63) |
| §5 PII anonymization pipeline | **implemented with P1 caveats** (P1-1, P1-2) | anonymize.py; jobs.py anonymize branch |
| §6 eval integration | out of scope (design/01:15) — assertions exported ✓ (modulo P1-6) | — |
| §7 coverage analytics | **missing-documented** (roadmap v1 #7 "cheap once cases exist") | — |
| §8 roles/projects/versioning/audit | **partial**: provenance inline ✓ (jobs.py:245–246); versioning **missing-documented-deferral**; **auth/roles/users missing-undocumented** (see 3.1b); changelogs/review-queue assignment "Later" ✓ | db.py has no `users`/`projects.roles` |
| §9 domain presets | **missing-documented** (roadmap "Later", design/09 §9.3:35) | — |

### 3.1b Design/04 §4 + design/08 §8 specific promises → status

| Promise | Status | Evidence |
|---|---|---|
| Session-cookie auth, two roles, `users` table, `AUTH_DISABLED` (design/08 §8.1:8, §8.6:57; design/04 §4.1–4.2) | **missing-undocumented** | no `users` table (db.py), no auth middleware/dependency, `AUTH_DISABLED` read nowhere; frontend "role" is a localStorage toggle (api.ts:322–331, App.tsx:113–130) |
| Error shape `{"error": {...}}` (design/04 §4.1:9) / RFC 7807 problem+json (§8.4:28) | **missing-undocumented** | plain `HTTPException(404)`/`detail` (FastAPI `{"detail": …}`); `_validation_detail` emits `{"errors":[{path,msg}]}` (routers.py:26–29) — neither shape |
| Pagination `?limit&cursor` (§4.1:10) | **missing-undocumented** | all list endpoints unbounded (routers.py:98–101,240–246,316–319) |
| ULID ids with prefixes (§4.1:8) | **partial** | prefixes ✓ (`proj_/job_/tc_/ts_…`, db.py:34–36) but uuid4-hex, not ULID |
| Edits create a revision; never silently overwritten (§4.1:11; design/03 §3.3) | **missing-undocumented (violated)** | review edit mutates `c.turns`/`c.expected` in place, only `flag_modified` (routers.py:285–293); no `test_case_revisions` |
| Intents PATCH rename/merge (§4.3; design/05 §5.3 "clusters are editable") | **missing** (fake client-only rename) | no PATCH route; Analysis.tsx:74–79 |
| Jobs cancel + partial-artifact `partial` status (§2.2:39, §4.5:74, §8.4:29) | **missing-undocumented** | no cancel endpoint/flag; Job.status comment lists "partial" (db.py:118) but nothing ever sets it |
| `response_spec_version` in generate payload (§4.4:49) | **missing** — jobs always use the newest spec | jobs.py:195 picks latest; GenJobIn has no field |
| `use_as_example` in review payload (§4.4:64); human_revised cases become few-shot anchors (design/05 §5.7:139) | **missing** — anchors come only from spec doc examples | `compile_anchors` reads `doc["examples"]` only (spec_compiler.py:95–97); Review.tsx:135 claims "can be pinned as spec examples" — no such action exists |
| `llm_calls` audit + rollups + prompt_hash (§8.2) | **implemented** | llm.py:115–132; jobs.py:264–275; test_runtime.py:78–123 |
| Retries: backoff **with jitter**, **no retry on 4xx** (§8.2:15) | **partial** | retries all exceptions incl. 4xx, no jitter (llm.py:212–226) |
| Structured JSON logs, request_id propagation, /metrics (§8.3:23–24) | **missing-undocumented** | `logging.basicConfig` plain text (main.py:13); no middleware, no /metrics |
| CORS locked to SPA origin; LAN-only binding (§8.1:9) | **partial** | `CORS_ORIGINS` supported but falls back to `["*"]` (main.py:18–21); compose publishes `0.0.0.0`-bound ports (docker-compose.yml:37–38,49–50) |
| Separate `worker` component (design/02 §2.1/§2.4) | **deviation, documented in compose comment only** | jobs polled in-process (main.py:36; docker-compose.yml:6–10) |
| §8.5 registries (LANGUAGE_PAIRS, TransformOp registry, Exporter registry) | **partial** | exporters.SUPPORTED ✓ (exporters.py:16); no LANGUAGE_PAIRS registry; transform ops hardcoded in `apply_chain` |

### 3.1c Data model vs design/03 §3.2

| Promised table | Status | Evidence |
|---|---|---|
| `users` | **missing-undocumented** (see auth) | — |
| `projects` | ✓ (+settings JSON) | db.py:39–44 |
| `data_sources` | **missing-undocumented** — it's in the *MVP* table list (design/09 §9.1:14), not just v1; seeds carry no source reference | — |
| `seed_records` | ✓ deviation: `anon_text`/`pii_spans` folded in; `anonymized_records` table dropped | db.py:47–63 |
| `anonymized_records` | **missing (folded into seed_records)** | db.py:52–53 |
| `surrogate_maps` | ✓ but **write-only** (never read anywhere) | db.py:66–70; jobs.py:181–182 |
| `lexicon_terms`, `intent_clusters`, `register_profile` | ✓ | db.py:73–98 |
| `dialogue_stats`, `personas` | **missing-documented-deferral** (roadmap v1) | generate.PERSONAS hardcoded (generate.py:16–21) |
| `response_specs` | ✓ (versioned rows) | db.py:101–108 |
| `generation_jobs` | ✓ as `jobs` (renamed; fine) | db.py:111–126 |
| `test_cases` | ✓ | db.py:129–142 |
| `test_case_revisions` | **missing-undocumented** (see P2-revisions) | — |
| `testsets`, `testset_versions`, `testset_cases` | **partial-documented-deferral** — thin `case_ids` slice (db.py:145–151) | — |
| `spec_examples` | **missing-undocumented** — examples live inside `spec.doc` JSON; pin-from-case flow absent | api.ts:561–576; spec_compiler.py:95–97 |

### 3.1d Knobs: design/05 "**Knobs:**" lines vs `settings_schema.py` + jobs plumbing

| Stage | Knob (design/05) | Status |
|---|---|---|
| §5.1 | `sample_size` | **missing** (no schema field, no sampling/stratification code — §5.1 "stratification guard" unimplemented) |
| §5.1 | `max_record_chars` | ✓ user-reachable (IngestSettings; used routers.py:110) |
| §5.1 | per-connector `field_map` | deferral (connectors) |
| §5.2 | `entity_types[]`, `allow_list[]`, `confidence_threshold` | ✓ (AnonymizeSettings; honored in detect_and_anonymize) |
| §5.2 | `surrogate_locale` | **missing-undocumented** (surrogates hardcoded Indian names/+91, anonymize.py:83–99) |
| §5.3 | `min_term_freq`, `ngram_range`, `min_cluster_size` | ✓ |
| §5.3 | `embedding_backend` | **in schema + UI but silently dropped**: jobs passes it, `analyze.extract_lexicon`/`cluster_intents` have no such parameter (analyze.py:200,375) so `_accepted_kwargs` discards it (jobs.py:95–115); Settings.tsx:11 exposes a dropdown for it |
| §5.4 | `n_per_cluster`→count, `cmd`, `register`, `variant_mode` | ✓ at project level; **job-level `variant_mode` silently dropped** — the wizard sends it (api.ts:436) but `GenJobIn` (routers.py:198–209) lacks the field, pydantic ignores extras |
| §5.4 | `temperature` | **missing** — hardcoded 0.7 (llm.py:192) |
| §5.4 | `dedup_threshold` (+ §5.4 diversity: dedupe near-identical drafts, lexicon-hit-rate retry, flag verbatim seed copies) | **missing-undocumented** — no dedupe/hit-rate anywhere in generate.py/jobs.py |
| §5.5 | per-op probability/intensity, `preset`, `cmd`, `cmd_tolerance` | ✓ (TransformSettings; `_effective_ops`) |
| §5.5 | `language_pair` | **in schema + UI, silently ignored** — `apply_chain` never reads `language_pair` (grep: no `params.get("language_pair")` in transforms.py) |
| §5.5 | `chain_seed` | **not user-reachable** — derived per case (`c["seed"] ^ 0xBEEF`, jobs.py:240); acceptable but undocumented |
| §5.6 | rollout dials/stopping rules | deferral (multi-turn) |
| §5.7 | `auto_approve` | **missing-undocumented** |
| §5.7 | `anchor_k` | **partial** — `MAX_ANCHORS=3` constant (generate.py:39), not a knob |
| §5.7 | retention of raw views | ✓ schema, **partial behavior**: purge only happens when an anonymize job runs (jobs.py:139–177); §8.1:6 "a scheduled purge deletes raw blobs when the policy expires" — **no scheduler exists**; `until_curated` needs a manual re-run after approval (test_runtime.py:219–247 documents this as intended) |
| — | `transform.strict_cmd` | **computed-but-unreachable**: transforms.py:556 honors it, but no schema field/job key sets it — CMD-tolerance violations are therefore always advisory (trace logs `ok:false` but the mixed text is kept) |

### 3.2 Behavior/consistency gaps (not already covered above)

- **Spec version stamping drift (P2)**: `create_spec` stores `version` on the row only (routers.py:190–191); the frontend payload omits `version` (api.ts:561–576). `generate_single_turn` reads `spec_doc.get("version", 1)` (generate.py:208) and `compile_constraints` prints `[RESPONSE SPEC v{doc.get('version',1)}]` (spec_compiler.py:34) — so **every user-authored spec v≥2 is stamped "v1"** in prompts and in `expected.spec_version`, while `provenance.spec_version` (jobs.py:245) carries the true row version. Two disagreeing provenance values on the same case. **fix:** inject `version` into `doc` at save time (or pass the row version through jobs.py and thread it into the prompts).
- **Intent filter breaks `count` (P2)**: `per_cluster = max(1, count // len(all_intents))` is computed *before* `intent_ids` filtering (jobs.py:218–223) — selecting 2 of 12 intents with `count=200` yields ~2·(200/12)=33 cases, silently far below the requested count. **fix:** compute `per_cluster` from the filtered intent list.
- **`mode` is not validated (P2)**: `GenJobIn.mode: str` accepts anything; `multi_turn` is accepted and silently produces single-turn cases (P2 even with the multi-turn deferral — the API should reject unsupported modes). **fix:** `Literal["single_turn"]` until rollout ships.
- **`§8.4` jobs "never fail silently"** ✓ mostly (error + traceback stored, jobs.py:298–301) — but `resolve_effective`'s ValidationError for a *job* config (§8.4 "surface loudly") happens inside `run_job` only after the job is claimed; the API accepted it with 202. **fix:** validate job config against the schema in the router too (routers.py:212–222) and 422 immediately.
- **Rejects "re-exportable from the UI" (§8.4:30) — partial**: viewable ✓ (Data.tsx:99–141, GET /rejects routers.py:130–136); no export path. **fix:** add CSV download on the rejects panel or de-promise.
- **Review edit input validation (P2-minor)**: `int(u.get("turn", 1))` on unvalidated input can raise ValueError → 500 (routers.py:289). **fix:** pydantic model for `edits.user_turns`.

---

## 4) P2 redundancies / duplicated logic / dead code

| # | Redundancy | Evidence | Impact |
|---|---|---|---|
| R1 | **Four Hinglish vocabularies** | analyze.HINGLISH_WORDS (analyze.py:46–120); transforms.HINGLISH_SUBS + HINGLISH_PHRASES (transforms.py:234–350; deliberately extends analyze's — OK); **llm._mock_codemix pairs** (llm.py:169–171) re-implement a subset of HINGLISH_SUBS incl. a no-op pair `("please","please")` and a bug: `("problem", " dikkat")` inserts a leading space; **frontend ui.tsx regex** (ui.tsx:61) is a fourth mini-vocab | drift: mock codemix and fallback codemix produce different mixes; fix: `_mock_codemix` should sample from `transforms.HINGLISH_SUBS` |
| R2 | **Export logic duplicated frontend vs backend with divergent shapes** | api.ts:1016–1085 (exportJsonl/Csv/DeepevalJsonl/PromptfooYaml) vs routers.py:329–344 + exporters.py: backend CSV columns `[id,user_text,expected_response,review_state,cmd,intent]` vs frontend `[id,intent,persona,register,cmd,user_turns,expected_response,status]`; frontend deepeval adds `context`; frontend promptfoo maps negated regex → `not-contains` of the raw pattern (backend carefully un-escapes via `_phrase`) | demo-mode exports ≠ real exports; fix: have demo mode reuse the backend shapes or drop demo exporters to JSONL/CSV only |
| R3 | **Two CMD measurement formulas** | analyze.register_profile CMI = `100·(hi + mixed/2)/total`, `default_cmd = min(0.6, share·0.9)` (analyze.py:348–369) vs transforms._measured_cmd = naive `hi-token share` over a *different* vocabulary (`_HINGLISH_OK`, transforms.py:354–366) | the "verify measured mixing against target CMD" (§5.5) is checked against a different yardstick than the profile that set the target; fix: share one measurement function (or document the two-level semantics) |
| R4 | **Preset tables triplicated** | transforms.PRESETS (482–486) + `_effective_ops` defaults (495–513) + settings_schema op defaults (92–134, "mirror PRESETS") + frontend PRESET_OPS (Settings.tsx:20–46); already drifted: schema MangleOpSettings intensity default 0.6 vs `_effective_ops` mangle intensity 0.5 for named presets | switching moderate→custom changes behavior; fix: generate schema defaults from PRESETS at import or add a unit test asserting equality |
| R5 | **Spec lint duplicated frontend/backend, rules diverge** | Spec.tsx lint (24–35) has duplicate-facts warning; backend `validate_spec` (spec_compiler.py:6–27) doesn't — and §6.3:93 promises it, plus "golden example violates its own spec" (§6.3:94) which **neither** implements | fix: port the two missing checks into validate_spec |
| R6 | **Demo data duplicated backend/frontend and drifted** | backend demo.py DEMO_SPEC v1 / demo texts vs api.ts DEMO_SPEC v3 / different personas (`sms-terse`, `email-formal` — registers that don't exist backend-side, generate.py:31–37) / different case shapes | demo mode showcases registers the real pipeline can't produce; fix: single source (serve demo dataset from the backend, or mark the frontend store as illustrative-only) |
| R7 | **Dead code / write-only artifacts** | `llm.set_provider` + `_temp_state` provider half (llm.py:27,45–49 — never called in app or tests); `ctx["seeds"]` built but never read (jobs.py:208; generate.py:176 docstring advertises it); `rng = random.Random(seed_val)` unused (jobs.py:127); `SurrogateMap` write-only (jobs.py:181–182); `DATA_DIR` env dead (docker-compose.yml:26, .env.example, design §8.6:53 — read nowhere); `presidio-anonymizer` main dep imported nowhere (pyproject.toml:20); `Job.status` "partial" never set (db.py:118) | fix: delete or wire each; remove presidio-anonymizer from main deps (presidio-analyzer already in `nlp`) |
| R8 | **Frontend-internal vocabulary duplication with drift** | Generate.tsx registers `["whatsapp-casual","sms-terse","email-formal"]` + `VARIANT_MODES=["paraphrase","synonym_swap","none"]` (Generate.tsx:13,120–124,13) vs Settings.tsx's correct lists (`REGISTERS` = backend set, `VARIANT_MODES=["paraphrase","edge_case","negative"]`, Settings.tsx:10–12) vs backend REGISTER_GUIDE/VARIANT_MODES (generate.py:24–37) | two of three wizard register options are no-ops (`register_shift` handles only whatsapp-casual/polite-formal, transforms.py:434–451); the real edge_case/negative modes are unreachable from the wizard; fix: import both lists from a shared constants module mirroring the backend |
| R9 | **Frontend type drift vs backend** | `Assertion.scorer: "regex"\|"llm_judge"` (api.ts:60) misses backend's `"length"` (spec_compiler.py:87) — demo promptfoo export silently drops length assertions, backend promptfoo export degrades them to a JSON-dump llm-rubric (exporters.py:97–101) rather than a deterministic check (§6.2b promises deterministic checks); `Job.kind` union `"generation"\|"anonymize"\|"lexicon"` (api.ts:126) but backend type `analyze` is passed through unmapped (api.ts:447); `Testset` type fields (`created_at`, `spec_version`, `counts`) fabricated client-side (api.ts:475–489) | fix: extend the scorer union + map analyze→lexicon or align naming; either implement deterministic length assertion mapping or drop `format.max_length_chars` from compile_assertions |

---

## 5) P3 polish

- **Stale docstrings/comments contradicting code**: db.py:1–2 "pgvector skipped; embeddings as JSON" (the migration *does* create vector(256)+HNSW on postgres, 0001_initial.py:196–206; vectors.py exists); routers.py:1–3 "exports (jsonl/csv)" (four formats since the deepeval/promptfoo phase); settings_schema.py:231 "all six groups" (there are seven; jobs.py:53 says seven).
- **Dead/misleading details**: transforms.py:538 typos trace `"via": "nlpaug" if NLPAUG_AVAILABLE else "python"` claims nlpaug even when `_corrupt_word` fell back per-word (nlpaug only 70% of words, transforms.py:173–177) — provenance field lies; ingest.py:62 duplicate-reject `row_index` records `len(deduped)` instead of the source row index; llm.py `_mock_codemix` leading-space `" dikkat"`; jobs.py:127 unused `rng`; Generate.tsx:183 `<a href="#/review">` is dead under BrowserRouter (main.tsx uses BrowserRouter).
- **ID scheme**: uuid4-hex not ULID (db.py:34–36) vs design/04 §4.1:8.
- **Config/doc drift**: README Quickstart ports 8000/8080 vs compose defaults 8095/8096 (docker-compose.yml:45,52) vs .env.example 8000/8080; README demo domain `testsets-generator.adithyakpb.com` vs GOALS.md:3 `testsets.adithyakpb.com`; compose comment says "worker merged into api" (fine) but design/02 §2.4:56 still promises a `worker` service.
- **Frontend**: hardcoded project title "Project: E-commerce Support Bot" (App.tsx:47) and `/` → `/p/proj_demo01` hardcoded id that doesn't exist in HTTP mode (App.tsx:140; real ids are `proj_<hex>`); demo-mode `exportTestset` exports only approved cases (api.ts:1229) while backend exports whatever case_ids the testset holds — same button, different results; spec draft not persisted to localStorage (§7.5:47); flow chips show template order, not actual `flow` order (Spec.tsx:157–165); review filters lack persona/cmd (§7.2:16); no `reason` prompt on reject.
- **Backend**: `@app.on_event("startup")` deprecated (main.py:28); `db.py:11` `os.makedirs("data")` runs even on postgres deployments; CORS fallback `["*"]` (main.py:21) vs §8.1 "locked"; `pytest` listed as a *runtime* dependency (pyproject.toml:19); test_api.py `client()` sets `DATABASE_URL` per test but module import caching means all tests share the first engine — hermetic by accident, not by design.
- **Analyzer output fields computed-but-unused**: `register_profile` returns `token_counts` (analyze.py:368) — no reader; `trace[].measured_cmd/target` shown nowhere in the UI (Review shows only op names, api.ts:579–581).
- **`main.py` startup ordering**: `seed_demo` runs before the poller starts (fine), but `run_analysis` inside `seed_demo` (demo.py:82–84) executes synchronously at boot — a slow analyze (KeyBERT load) delays first request.

### Documented deferrals (status check only — not counted as gaps)

| Deferral | Status |
|---|---|
| Multi-turn rollout + personas-from-data (roadmap v1 #1) | correctly absent (generate.PERSONAS default cards); UI shouldn't offer multi_turn until then (see 3.2) |
| Eval runner | correctly absent; assertions exported ✓ (modulo P1-6) |
| SDK/CLI (roadmap v1 #6) | correctly absent |
| Connectors Postgres/S3/webhook (roadmap v1 #4) | correctly absent; `field_map` knob correctly absent |
| Testset versioning tables (roadmap v1 #3) | thin `case_ids` slice documented in db.py:151 |
| vectors.py not wired into analyze/jobs | module docstring states it (vectors.py:15–17); embeddings columns exist with no writer (only tests write them) |
| BYO-key + demo tenancy (§9.5 #7/#8) | open decisions, no code promised |

### Test gaps (load-bearing behavior with no test)

- Generate-without-anonymize (would have caught P1-1); raw-text-never-in-prompt invariant.
- Alembic against **real Postgres** — test_migrations.py:72–94 monkeypatches `alembic.command.upgrade`; the migration's pgvector/HNSW branches (0001_initial.py:196–211) are never executed anywhere.
- Spec version ≥2 stamping (would catch 3.2 drift); job-level `variant_mode` acceptance (would catch the silent drop); intent_ids+count semantics.
- Docker image boots (would catch P1-3); no compose smoke in CI (ci.yml: backend pytest + frontend build only).
- No frontend tests at all (contract verified only by tsc); no CI contract check of api.ts shapes vs backend responses.
- `llm_calls` failure row: covered ✓ (test_runtime.py:125). Retention purge-on-second-run: covered ✓ (test_runtime.py:219–247). Cancel: nothing to test (feature absent).

---

## 6) Recommended fix order

1. **P1-3** (Dockerfile alembic copy) — one-line fix, unblocks every Postgres deployment; do it with the compose smoke test in CI.
2. **P1-4** (OLLAMA_BASE_URL / anthropic) — small llm.py change + doc/compose alignment; makes the offline thesis demoable.
3. **P1-6** (refusal assertion) — one-line compiler fix + golden exporter test; stops shipping broken eval assertions.
4. **P1-1** (anonymize-before-LLM guard + drop raw fallbacks) — small guard in router + jobs; this is the product's central promise; include the two regression tests.
5. **P1-2** (encrypt/mask rejects excerpt; stop dual-writing raw `text`) — medium; touches ingest+routers+jobs retention.
6. **P1-5** (wire anonymize/analyze/testset creation into the UI) — largest P1 but mostly mechanical ApiClient + buttons; makes the HTTP-mode demo flow real.
7. **P2 batch (cheap correctness)**: spec-version stamping (3.2), intent-filter count (3.2), `mode` Literal + job-config 422 (3.2), wizard register/variant lists (R8), `embedding_backend`/`language_pair` either wire or remove from schema+UI (3.1d), `strict_cmd` wire or delete (3.1d).
8. **P2 structural (schedule next phase)**: auth/users table + roles (§8.1), test-case revisions table + review writes revisions (§4.1), jobs cancel + `partial` handling (§2.2/§8.4), pagination + error-shape standardization (§4.1/§8.4), scheduled retention purge (§8.1), pin-as-example flow end-to-end (§5.7/§6.2c).
9. **P3 sweep**: stale docstrings (db.py, routers.py, settings_schema.py), dead code removal (set_provider, ctx["seeds"], rng, DATA_DIR, presidio-anonymizer dep), README/.env port alignment, Dashboard hardcoding, frontend `href="#/review"`, demo/backend demo-data convergence.

*End of audit.*

---

## 7) Resolution status (Nov 28 2026 — post-fix phases)

Fix phases landed after this audit; findings marked here with their resolution.

| Finding | Status | Resolution |
|---|---|---|
| P1-1 anonymize-before-LLM not enforced | **fixed** | `require_anonymized()` guard on analyze+generate (409 at accept, loud job failure at run); raw fallbacks deleted; `GET /seeds` no longer returns raw; regression: PII-marker invariant test |
| P1-2 raw PII plaintext | **fixed** | raw lives only in `raw_text_enc` (encrypted, decryptable reader); rejects excerpts encrypted at rest; legacy rows lifted on next anonymize |
| P1-3 Docker missing Alembic assets | **fixed** | Dockerfile copies `alembic.ini` + `alembic/`; CI gains compose smoke job (`/health`) |
| P1-4 env drift / anthropic fake | **fixed** | `OLLAMA_BASE_URL` honored (offline default `localhost:11434/v1`), `LLM_BASE_URL` explicit override, real `AnthropicProvider`; compose/.env/README aligned |
| P1-5 HTTP-mode flow uncompletable | **fixed** | UI: run-anonymize + run-analyze with progress, createTestset-from-approved → export reachable; Dashboard driven by real data; false copy removed |
| P1-6 refusal assertion broken | **fixed** | emits `llm_judge` rubric (`expect_refusal`), golden exporter test |
| §3.2 cheap batch | **fixed** | spec-version stamping unified; intent-filter count fixed; `mode` Literal; accept-time 422; review-edit validation; `variant_mode` accepted; PATCH intent rename |
| R1/R3 vocab + CMD duplication | **fixed** | single `core/vocab.py` (words, subs, `measure_cmd`); pre-captured goldens prove chains byte-identical |
| R4 preset triplication | **fixed** | drift-guard test pins schema defaults == transforms mapping |
| R5 spec lint | **fixed** | duplicate-facts + self-violating-example warnings in `validate_spec` |
| R2/R6/R8/R9 frontend drift | **fixed** | demo exporters match backend shapes; shared REGISTERS/VARIANT_MODES; type drift corrected; demo banner marked illustrative |
| R7 dead code | **fixed** (2 by-design exceptions) | `set_provider`, `ctx["seeds"]`, unused `rng`, `presidio-anonymizer` dep removed; `SurrogateMap` kept as designed provenance; `Job.status="partial"` tied to cancel → see deferral ledger |
| §3.1d dead knobs | **fixed** | `embedding_backend` honored by analyze; `language_pair` honored by apply_chain (en = skip+trace); `strict_cmd` schema+runtime wired |
| §3.1b/§3.1c undocumented gaps | **documented** | roadmap §9.3b "Deferred platform work" (11 items with rationale + target phase) |
| P3 polish | **partially fixed** | stale docstrings, port/domain drift, ingest row_index, dead href, mock-codemix bugs cleared; remaining: ULID ids, pytest as runtime dep, deprecated `on_event`, `os.makedirs` on postgres, seed_demo sync analyze delay |
| Test gaps | **partially closed** | PII invariant, spec stamping, variant_mode, intent count, compose smoke added; remaining: alembic on real Postgres, frontend test harness |

*Structural builds (auth, revisions, cancel+partial, pagination/RFC7807, scheduled purge, pin-as-example) are scheduled in roadmap §9.3b — not cleared by design.*
