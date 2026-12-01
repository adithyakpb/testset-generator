# testset-generator — Cloudflare Worker migration

Same-origin deployment of the testset-generator app on Cloudflare: the built SPA
and the `/api/v1` API run in one Worker; project data lives in **D1**; long jobs
run in **Workflows**; the Python pipeline runs in a **Cloudflare Container**
(the existing `backend/app/core/*` code, unchanged, behind `container/job_runner.py`).

## Layout

- `src/index.ts` — Worker entry: Access verification, `/api/health`, mounts all 7 route modules under `/api/v1`, serves the SPA via the assets binding. Re-exports `TestsetWorkflow`, `JobProgress`, `PipelineContainer`.
- `src/routes/*` — FastAPI-parity API (projects, seeds, analysis, specs, generation, cases, testsets/exports).
- `src/workflow.ts` — job orchestration (anonymize → analyze → generate) around D1.
- `src/container.ts` — `PipelineContainer` DO wrapping the runner HTTP shim.
- `src/job-progress.ts` — `JobProgress` DO (progress snapshots for polling).
- `src/crypto.ts` — AES-GCM at-rest encryption keyed by `sha256(SECRET_KEY)`; token format base64(JSON `{iv, ct}`). `container/job_runner.py` decrypts the same format with Python `cryptography` (AESGCM), plus Fernet for backend-era rows.
- `container/` — Dockerfile + `job_runner.py`; `stage_backend.sh` copies backend sources into `container/.stage/` (gitignored) as the image build context.
- `migrations/` — D1 schema (0001) + cancel flag (0002).

## Prerequisites

- **Workers Paid plan** (required for Containers).
- Node 20+, npm, Docker (for the container image build), `wrangler` (in devDependencies).
- A frontend build first: `npm run build --workspace ../frontend` (the Worker serves `../frontend/dist`).

## Setup (one-time)

```sh
npm install
npx wrangler d1 create testset-generator   # copy the id into wrangler.jsonc d1_databases
npx wrangler d1 migrations apply testset-generator --remote
npx wrangler secret put LLM_API_KEY          # provider gateway key (optional with BYOK)
npx wrangler secret put SECRET_KEY           # 32+ random bytes; at-rest encryption (mandatory)
npx wrangler secret put WORKFLOW_AUTH_TOKEN  # token gating /run + DO endpoints (recommended)
```

Still needs dashboard clicks: set the D1 `database_id` in `wrangler.jsonc`,
create the **Cloudflare Access** application in front of the app (set
`CF_ACCESS_TEAM` / `CF_ACCESS_AUD` as Worker vars), and attach a custom domain
if you want one.

## Deploy

```sh
npm run build --workspace ../frontend
npm run deploy        # predeploy stages the backend, wrangler builds + deploys
```

## Local development

```sh
npm run build --workspace ../frontend
npm run dev           # predev stages the backend, then wrangler dev
npm run test          # vitest (workflow unit tests + API integration tests)
npx tsc --noEmit      # typecheck
```

Tests use `@cloudflare/vitest-plugin` (workerd + local D1); no Docker needed.

Manual container image build (what wrangler does automatically):

```sh
sh container/stage_backend.sh
docker build -f container/Dockerfile -t testset-pipeline container
```

Note the build context is `container/` (where `.stage/` lives), matching
wrangler's fixed image-dir context.

## Security model

- No CORS middleware — same origin only.
- Cloudflare Access JWT verified on `/api/*` when `CF_ACCESS_TEAM` is set.
- Raw seed text stored only encrypted; never returned by the API.
- BYOK LLM keys stored only as `jobs.config.llm.api_key_enc` (encrypted); decrypted in-memory inside the container, never logged, never returned by `GET /jobs`.
- Upload size cap (`MAX_UPLOAD_BYTES`, 413), sanitized `/health`, token-gated container `/run` and DO endpoints when `WORKFLOW_AUTH_TOKEN` is set.
