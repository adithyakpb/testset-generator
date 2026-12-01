# GCP deployment runbook — $0/month (Cloud Run + Cloud Tasks + Neon/Supabase)

Target: the existing FastAPI backend (`backend/Dockerfile`) on **Cloud Run**,
jobs executed via **Cloud Tasks** HTTP pushes (no always-on poller), Postgres
on **Neon or Supabase free tier**, image in **Artifact Registry**, secrets in
**Secret Manager**. The frontend stays on **Cloudflare Pages + Cloudflare
Access** (your working Google login) — see "Frontend options" below.

All research claims verified against official pricing pages, Nov 2026.

---

## 1. Research summary (why this is $0/month)

| Service | Free tier (always free) | Source |
|---|---|---|
| Cloud Run services (request-based billing) | 180,000 vCPU-seconds, 360,000 GiB-seconds, **2 million requests/month**; idle time billed **only for min-instances > 0** — with min-instances=0 you pay nothing between requests | https://cloud.google.com/run/pricing |
| Cloud Run request timeout | max 3600s per request (default 900s); we use 1800s | https://cloud.google.com/run/docs/configuring/request-timeout |
| Cloud Tasks | **1,000,000 billable operations/month free** ($0.40 per million after). HTTP target tasks to Cloud Run with OIDC service-account auth are standard | https://cloud.google.com/tasks/pricing |
| Artifact Registry | **0.5 GB-month storage free**; one ~500 MB–1 GB image fits (prune old tags to stay under) | https://cloud.google.com/artifact-registry/pricing |
| Cloud Build | **2,500 build-minutes/month** on e2-standard-2 default pool | https://cloud.google.com/build/pricing |
| Secret Manager | 6 active secret versions + 10,000 access operations/month free | https://cloud.google.com/secret-manager/pricing |

### IAP for Cloud Run — the load balancer cost problem

IAP on Cloud Run via the classic route requires an **External Application Load
Balancer with a Serverless NEG backend**. An external forwarding rule bills
~$0.025/hour ≈ **$18.40/month minimum** (plus data-processing charges), so
the classic IAP+LB route is **out for a $0 budget** — confirmed.

Nuance (2025+): IAP can now be enabled **directly on a Cloud Run service**
without a load balancer (see "Directly on your Cloud Run services" in the IAP
concepts doc: https://cloud.google.com/iap/docs/concepts-overview, and
https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run).
If you ever want a pure-GCP auth stack, that is the $0-compatible route. But
it is unnecessary here: you already have a working Google login via
Cloudflare Access, and Cloudflare Access protects the SPA origin for free.

### Postgres free tiers (either works; pick one)

| | Neon Free | Supabase Free |
|---|---|---|
| Price | $0 permanent, no card | $0 |
| Compute | 100 CU-hours/project/mo, **scales to zero after 5 min idle, cold wake ~<1s**; NOT paused for inactivity | Shared CPU, 500 MB RAM; **paused after 1 week of inactivity** (manual unpause; API traffic doesn't necessarily keep it warm) |
| Storage | 1 GB/project (20 GB account) | 500 MB |
| Egress | 5 GB/project/mo | 5 GB/mo |
| Projects | up to 100 free | 2 active |
| pgvector | ✅ included on all plans | ✅ supported |

Sources: https://neon.com/pricing · https://supabase.com/pricing

**Recommendation: Neon.** Its free plan never pauses for inactivity (Supabase
pauses after 7 idle days), scales to zero, and cold wake is a few hundred ms
— perfect for a low-traffic single-tenant API behind Cloudflare Access.

**pgvector is NOT required.** `backend/app/core/vectors.py` defines two
backends: postgres + pgvector (physical `vector(256)` columns from Alembic
migration 0001) and a fallback that stores embeddings as plain JSON columns
with brute-force cosine search in Python. `backend_is_vector()` only flips to
pgvector when the dialect is postgres **and** the `vector` extension is
installed. So: plain Neon/Supabase Postgres works out of the box and the app
degrades to JSON embeddings; optionally run `CREATE EXTENSION vector;` if the
provider offers it (Neon and Supabase both do) to get index-accelerated
search.

### What breaks the free tier (cost table footnotes)

- `--min-instances=1` → idle billing at $0.0000025/vCPU-s and GiB-s 24/7 ≈ **$6+/mo**. Keep 0.
- `--max-instances` > 1 isn't itself a cost problem, but 1 caps runaway usage.
- Network **egress**: only 1 GiB/month North-America-internal egress is free; response-heavy endpoints (test-case lists/exports) are small JSON — a single-user app stays far under, but a public blast of exports could exceed it (then ~$0.12/GB Tier 1 premium).
- Artifact Registry: delete old image tags or storage exceeds 0.5 GB.
- Cloud Build over 2,500 build-minutes (unlikely; one build ≈ 5–10 min).
- Secret Manager beyond 6 versions / 10k accesses (we use 3 secrets × 1 version).
- Supabase specifically: 7 days without API traffic → project paused (another reason to prefer Neon).
- Neon specifically: 100 CU-hours/mo ≈ 0.25 CU running ~13 h/day — generous for scale-to-zero single-tenant traffic; a run-out **suspends compute until next month** (does not bill you).

### Monthly cost table

| Item | Rate | Est. monthly cost |
|---|---|---|
| Cloud Run (min-instances 0, ~few hundred requests/day, 1 vCPU/512 MiB) | 2M req + 180k vCPU-s + 360k GiB-s free | **$0.00** |
| Cloud Tasks (~10 jobs/day, 1 op each) | 1M free | **$0.00** |
| Neon Free (scale-to-zero, 1 GB) | — | **$0.00** |
| Artifact Registry (1 image < 0.5 GB) | 0.5 GB free | **$0.00** |
| Cloud Build (~30 CI builds × 8 min) | 2,500 min free | **$0.00** |
| Secret Manager (3 versions, few 100 accesses) | 6 versions / 10k ops free | **$0.00** |
| Cloudflare Pages + Access (unchanged) | — | **$0.00** |
| **Total** | | **$0.00/month** |

---

## 2. One-time project setup (gcloud)

```bash
export PROJECT_ID=your-project-id
export REGION=us-central1   # Tier 1 pricing; free tier figures are based on it
gcloud config set project $PROJECT_ID

gcloud services enable \
  run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com \
  secretmanager.googleapis.com cloudtasks.googleapis.com iamcredentials.googleapis.com

# Artifact Registry repo (same region as Cloud Run → zero transfer cost)
gcloud artifacts repositories create testset-generator \
  --repository-format=docker --location=$REGION

# Least-privilege runtime service account (no project-level editor!)
gcloud iam service-accounts create testset-generator-run --display-name "testset-generator runtime"

# It only needs to read its own secrets; DB/LLM access goes over public
# HTTPS with credentials from those secrets. Nothing else at runtime.
# (run.invoker is granted to the Cloud Tasks invoker SA in step 5.)

# Secrets (free tier: 6 active versions)
printf '%s' "$(openssl rand -hex 32)" | gcloud secrets create secret-key --data-file=-
printf '%s' "sk-or-..."        | gcloud secrets create llm-api-key --data-file=-
printf '%s' "postgresql+psycopg://user:pass@ep-xxx.neon.tech/dbname?sslmode=require" \
  | gcloud secrets create database-url --data-file=-

gcloud secrets add-iam-policy-binding secret-key --member \
  "serviceAccount:testset-generator-run@$PROJECT_ID.iam.gserviceaccount.com" \
  --role roles/secretmanager.secretAccessor
# repeat for llm-api-key and database-url
```

Note `postgresql+psycopg://` (SQLAlchemy 2 + psycopg3) as the scheme.

## 3. Deploy

Either via Cloud Build (needs the run SA to have roles/run.admin +
roles/iam.serviceAccountUser, or let the Cloud Build SA do it — see the CI
workflow) or directly:

```bash
gcloud builds submit --config deploy/google/cloudbuild.yaml \
  --substitutions=_REGION=$REGION,_SERVICE=testset-generator-api,_SA=testset-generator-run .
```

The cloudbuild.yaml sets: region us-central1, min-instances 0, max-instances
1, timeout 1800s (justification: under Cloud Run's 3600s max and exactly the
30-min Cloud Tasks HTTP dispatch deadline — the longest generate job must fit
inside both), default concurrency, `--allow-unauthenticated` (the public URL
is gated by Cloudflare Access at the edge on the SPA; the API itself is
fine to expose for this single-tenant app — its only state-changing surface
besides the demo cap is the OIDC-verified /internal path), secrets mounted as
env vars `SECRET_KEY`, `LLM_API_KEY`, `DATABASE_URL`, and env
`LLM_PROVIDER=openrouter`, `ENABLE_INTERNAL_JOB_RUNNER=1`,
`CORS_ORIGINS=https://testsets-generator.adithyakpb.com`.

Migrations: `init_db()` runs `alembic upgrade head` on boot against Postgres
(db.py resolves /app/alembic), so the schema self-applies on first cold start.

## 4. Cloud Tasks queue + push wiring

```bash
export SA=testset-generator-run@$PROJECT_ID.iam.gserviceaccount.com
export SERVICE_URL=https://testset-generator-api-xxxxx-uc.a.run.app  # from deploy output

gcloud tasks queues create jobs --location=$REGION \
  --max-dispatches-per-second=5 --max-concurrent-dispatches=1

# The queue's OIDC tokens are minted for this SA; grant it invoke rights on itself
gcloud run services add-iam-policy-binding testset-generator-api \
  --region=$REGION --member "serviceAccount:$SA" --role roles/run.invoker
```

Set these env vars on the service (one-time `gcloud run services update ... --update-env-vars`):

- `GOOGLE_CLOUD_PROJECT=$PROJECT_ID`
- `CLOUD_RUN_SERVICE_URL=$SERVICE_URL` (also the OIDC audience)
- `CLOUD_TASKS_INVOKER_SA=$SA`
- `CLOUD_TASKS_QUEUE=jobs`, `CLOUD_TASKS_LOCATION=$REGION`

After that, each enqueue endpoint (`POST /v1/projects/{pid}/seeds/anonymize`,
`/lexicon`, `/generation-jobs`, `/v1/demo-project`) inserts the queued row and
pushes an HTTP task to `POST /internal/jobs/{job_id}/run` with an OIDC token
(audience = service URL). The route verifies the token via google-auth, then
calls the same `jobs.execute_job` the in-process poller uses — status,
progress, and usage rollups stream to the `jobs` table identically, so the
frontend contract is unchanged.

**Double-execution is safe by construction** (verified in `backend/app/jobs.py`,
`execute_job` §8.4): the claim is a single atomic
`UPDATE jobs SET status='running' WHERE id=? AND status='queued'`, and the
runner bails when `rowcount == 0`. If both the poller and a pushed task race,
exactly one wins the claim.

## 5. Frontend options

**(a) Keep Cloudflare Pages + Cloudflare Access — RECOMMENDED.**
Your Google login already works, costs $0, and adds zero GCP surface. Rebuild
the SPA with `VITE_API_URL=https://testset-generator-api-xxxxx-uc.a.run.app`
and redeploy Pages. Make sure the Cloud Run `CORS_ORIGINS` env matches the
Pages origin (already set in cloudbuild.yaml). Cloudflare Access protects the
SPA; if you also want the API origin behind Access, add a Cloudflare
Access self-hosted app for the `*.run.app` hostname — but note the SPA calls
the API with same-user cookies, which Access handles transparently.

**(b) Pure-GCP alternative (for reference):** IAP on the Cloud Run service.
The classic LB + Serverless NEG route costs ~$18.40/mo minimum (external
forwarding rule $0.025/h + data processing) — out of budget. The newer
"enable IAP directly on the Cloud Run service" path (no LB,
https://docs.cloud.google.com/run/docs/securing/identity-aware-proxy-cloud-run)
is $0-compatible but replaces your working Cloudflare Access Google login
with Google-IAM-based auth and would require re-pointing the SPA. Not
recommended unless you want to leave Cloudflare entirely.

---

## 6. Verification checklist

1. `gcloud run services describe testset-generator-api --region $REGION --format 'value(status.url)'`
2. `curl $SERVICE_URL/health` → `{"ok": true, "db": "up"}` (DB reachable, alembic applied)
3. Create a demo project from the SPA → job appears; watch it flip
   queued → running → succeeded within seconds (Cloud Task push).
4. `gcloud tasks queues list-tasks jobs --location=$REGION` should drain to empty.
5. Check Billing → Reports after a week: expect $0.00.
