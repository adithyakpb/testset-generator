# 7. Frontend Design

## 7.1 Stack

React + TypeScript + Vite, **shadcn/ui** (Radix + Tailwind) for components, **TanStack Query** for server state. No Redux, no router-heavy meta-framework — one SPA, hash-free client routing via React Router. Charts (coverage matrix) via a tiny table/heatmap, not a charting library.

## 7.2 Screen inventory

> **Updated Nov 2026 (UX consolidation):** the sidebar was reduced from 8 items to 6
> task-oriented destinations; the 7 pipeline stages live *inside* them and stay
> visible as a global strip under the top bar (`frontend/src/pipeline.tsx`). Legacy
> routes redirect. Screens per stage:

| # | Nav item | Route | Contains |
|---|---|---|---|
| 0 | Home | `/p/:pid` | "Next up" hero (real next-step guidance), pipeline overview, review-queue summary, spec summary. |
| 1 | Your data | `/p/:pid/data` | Stage 1 Upload (incl. collapsible "Upload issues" rejects), stage 2 Mask personal data (run anonymization + progress), stage 3 Vocabulary & intents (lexicon/intents tabs, run extraction, inline rename — absorbed the old `/analysis` screen). |
| 2 | Good responses | `/p/:pid/spec` | Response spec editor (tone, structure, must/must-not include, format, refusal, golden examples — examples collapse when empty). Save → diff modal → new version. |
| 3 | Test cases | `/p/:pid/cases/generate`, `/p/:pid/cases/review` | Generate: readiness gate + real 3-step wizard (volume → realism → confirm) + job progress; Review: filters, keyboard curation (j/k/a/r/e), bulk approve, modal reject reason. |
| 4 | Export | `/p/:pid/export` | Download-first (JSONL / CSV / DeepEval / Promptfoo), guided bundle ("testset") creation from approved cases, bundle table, persisted recent-exports history. |
| 5 | Advanced | `/p/:pid/advanced` | Collapsible per-stage default panels (ingest, anonymize, analysis, generation defaults, transforms, export, privacy) with plain-language hints. |

Legacy routes kept working: `/analysis` → `/data`, `/generate` → `/cases/generate`,
`/review` → `/cases/review`, `/testsets` → `/export`, `/settings` → `/advanced`.

## 7.3 User flows

**First run (developer):** Login → create project → Connect/Upload (1) → run anonymization (2, poll job) → Analysis (3, skim lexicon/intents) → Wizard (5): single-turn, 200 cases, moderate messiness → Review queue (6): approve/reject/edit, pin good cases as examples → Testsets (7) → Export (8) JSONL. Total: one sitting, no YAML touched.

**SME flow:** Login → lands directly on **Response spec editor** (4) — their home view. Author spec via form, save → diff preview → v2. Optionally visit Review queue to approve/edit cases and "pin as example" (feeding §6 examples). Never sees prompts, connectors, or admin screens.

**Same app, two landings:** one SPA; role from the auth key decides the default route (`/p/:pid/generate` for admin/dev-oriented users, `/p/:pid/spec` for SMEs) and hides admin-only screens. No separate build or user-type toggles.

## 7.4 Key UX details

| Detail | Why it matters | How |
|---|---|---|
| **Before/after transform inspection** | Trust builder — shows *how* messiness corruption was applied to user turns | In review cards: click a user turn → side-by-side clean seed text vs. generated noisy text, with the corruption ops applied listed (typo, casing, code-mix…). |
| **Diff preview on spec save** | SMEs must see exactly what changed before a new version is committed | Save button → modal with field-level diff v(n-1)→v(n) (added/removed must-include rows, tone change…) → confirm creates version. |
| **"Pin as example" one-click** | Human-approved cases become few-shot anchors (§6.2c) | On approve/edit success: toast + card action "Pin as example" → prompts for intent + optional "why" → adds to `examples[]` in current spec draft. |
| **Progress polling on async jobs** | Anonymization & generation are 202+jobs (§4.5) | TanStack Query `refetchInterval` on `GET /jobs/{id}` (e.g. 2s while running), progress bar from `{done, total}`, cancel button, error state surfaces `error`. |
| Inline lint on spec form | Catch errors before save (§6.3) | Field-level errors block save; warnings (duplicates, vague tone) shown as yellow hints. |
| Keyboard-first review queue | Bulk curation speed | `a` approve, `r` reject, `e` edit, `j/k` navigate; batch actions on filtered selection. |
| Empty-state checklists | First-run guidance | Data screen shows "1. upload → 2. anonymize → 3. analyze → 4. generate" progress checklist per project. |

## 7.5 State & data layer

- **TanStack Query** for all server state: projects, seeds, lexicon, intents, spec versions, cases, jobs. Query keys namespaced per project (`['p', pid, 'test-cases', filters]`).
- Mutations invalidate the relevant keys; review actions optimistically update the case card, reconcile on refetch.
- **Local state only** for form drafts (spec editor keeps a draft in component state + `localStorage` per project for crash safety; save → server version).
- No global store, no client-side caching beyond Query, no websockets — polling is sufficient at this scale.
