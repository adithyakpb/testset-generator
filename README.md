# testset-generator

A guided web tool that turns your raw support/product conversation data into
production-shaped **LLM evaluation test cases**: anonymize → analyze (lexicon,
intents, register) → generate realistic noisy + code-mixed cases → review →
export (JSONL).

Full design docs live in [`docs/`](docs/) — start with
[`docs/design/02-architecture.md`](docs/design/02-architecture.md) and
[`docs/design/09-mvp-roadmap.md`](docs/design/09-mvp-roadmap.md).

## Run for real (Docker)

The Docker compose stack **is** the real website: a real Postgres (pgvector)
database, real background jobs, real exports — running on **your data**, with
no extra services to run. There is no mock fallback: if the backend is down
you get a visible "backend unavailable" error, never a demo silently taking
over.

```bash
cp .env.example .env          # optional: set LLM_API_KEY for LLM-written drafts
docker compose up --build -d
```

- **Web UI:** http://localhost:8096 — the SPA calls same-origin `/api`, which
  the web image's nginx proxies to the api container. One origin, no CORS
  setup, no extra env vars: this same-origin proxy is the default self-host
  path, out of the box.
- **API:** http://localhost:8095 (also reachable directly, e.g. for scripting).
- **First visit creates your project** — a fresh boot starts with zero
  projects.
- The pipeline is fully real even with `LLM_PROVIDER=mock` (real DB, real
  jobs, real exports); set a real `LLM_API_KEY`, or `LLM_PROVIDER=ollama`
  with `docker compose --profile local up`, for LLM-written drafts.

> Hosting this on a server? See **Deploy → 3. Backend → self-host** below
> (set a real `SECRET_KEY` — it's required for raw-text encryption at rest).
> Note the MVP is deliberately single-tenant with no auth
> ([docs/design/09-mvp-roadmap.md §9.3b](docs/design/09-mvp-roadmap.md));
> put it behind your own network boundary if that matters for your data.

### Bring your own key (BYOK)

LLM-written drafts need an OpenRouter key, and you decide whose:

- **Users (per generation):** paste an OpenRouter key into the Generate
  screen's **LLM access** card. It stays in your browser — it is sent only
  with each generation job (encrypted at rest with the job config, never
  logged or returned), and the **Clear** button forgets it. Leave it empty to
  fall back to the operator's server key.
- **Operators (server-wide):** set `LLM_PROVIDER=openrouter` + `LLM_API_KEY`
  in `.env`. OpenRouter's free models cost nothing (rate-limited); the server
  default model is `baidu/ernie-5.5-flash-preview:free`, and the Generate screen's
  model picker lists live free models straight from OpenRouter's public
  models endpoint (no key needed for the listing itself).

With no key anywhere — no server key, no BYOK — the backend auto-degrades to
deterministic generation instead of failing (the job reports
`llm_mode: "off"`), so the pipeline keeps working end to end.

### Hosting from this machine (Cloudflare Tunnel)

This repo's own deployment is exactly that shape: the compose stack above,
running on the developer's machine, exposed to the internet through a
**Cloudflare Tunnel** — no open ports, no rented server.
[`scripts/go-live-cloudflared.sh`](scripts/go-live-cloudflared.sh) sets it up
(one-time `tunnel login` in a browser, then it creates the tunnel, routes
DNS, hardens `.env` and boots the stack); this subsection is the runbook.

- **No open ports.** Compose binds `127.0.0.1` only; the only public path is
  the tunnel (`testsets-generator.adithyakpb.com` → `http://localhost:8096`).
  The go-live script replaces the placeholder `SECRET_KEY` /
  `POSTGRES_PASSWORD` with generated values on first run.
- **Up whenever the machine is up.** Every container is
  `restart: unless-stopped`, and docker + cloudflared run as systemd
  services (`sudo cloudflared service install`, after the one-time login) —
  reboots and wakes bring the site back by themselves. The honest caveat:
  **machine asleep or off = site down** (the tunnel reconnects on wake).
  Personal-deployment uptime, not an SLA.
- **One-command health check:** `bash scripts/status.sh
  [testsets-generator.adithyakpb.com]` — containers, api `/health`, web,
  tunnel, public URL.
- **Update:** `git pull && docker compose up -d --build`.
- **Put Cloudflare Access in front** (recommended until app auth lands —
  [docs/design/09-mvp-roadmap.md §9.3b](docs/design/09-mvp-roadmap.md)):
  Zero Trust dashboard → **Access → Applications → Add → Self-hosted**,
  domain `testsets-generator.adithyakpb.com`, policy **Allow** your email
  with **One-time PIN**. Two minutes, gates the whole site.
- **Remote access from your other devices** is just the public URL — LAN
  binds are closed by default; set `BIND_IP=0.0.0.0` only if you want other
  machines on your network to reach the ports directly.

## Demo mode

The public Cloudflare Pages demo
([testsets-generator.adithyakpb.com](https://testsets-generator.adithyakpb.com))
is **demo by declaration**: the Pages build sets `VITE_DEMO=1`
([`.github/workflows/deploy-pages.yml`](.github/workflows/deploy-pages.yml)),
so the SPA runs entirely on mock data — no backend probe, no fallback
ambiguity. Anyone can click through the full guided flow without a backend.

Demo data inside a compose stack is separate and opt-in per boot: set
`SEED_DEMO=1` in your `.env` to seed the fabricated demo project. Without it
(the default), the stack above is strictly the real thing.

## Deploy

### 1. Create the GitHub repo & push

```bash
git remote add origin git@github.com:<owner>/testset-generator.git
git push -u origin main
```

CI (`.github/workflows/ci.yml`) runs on every PR and push to main:
backend pytest, a docker-compose smoke boot of the api image (waits for
`GET /health` against Postgres), and the frontend build.

### 2. Frontend → Cloudflare Pages

Handled automatically by `.github/workflows/deploy-pages.yml` on push to main.

1. Create a Cloudflare API token with **Cloudflare Pages — Edit** permission
   and grab your Account ID (dash.cloudflare.com → right sidebar).
2. Repo → Settings → Secrets and variables → Actions, add:
   - `CLOUDFLARE_API_TOKEN`
   - `CLOUDFLARE_ACCOUNT_ID`
3. Create the Pages project named **`testsets-generator`** (or let the first
   workflow run create it).
4. Custom domain `testsets-generator.adithyakpb.com`: add it once in
   **Workers & Pages → testsets-generator → Custom domains** (wrangler can't
   do this; the domain zone must be on the same account).
5. Push to main → Pages deploy runs, built in demo mode (`VITE_DEMO=1`).
   To point a Pages deployment at a live backend instead, drop `VITE_DEMO`
   and set `VITE_API_URL` in the workflow.

### 3. Backend → self-host

`.github/workflows/deploy-server.yml` builds the backend image on push to
main/tags and pushes it to GHCR (`ghcr.io/<owner>/<testset-generator>/api`).

To self-host: copy `docker-compose.yml` + a real `.env` to the server
(`/opt/testset-generator`), switch the `api` service from `build:` to the
pushed GHCR image, and `docker compose up -d`. An SSH auto-deploy job
placeholder (needs `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY` secrets) is
included, commented out, in the workflow.

Env vars to be aware of on a real deployment (see `.env.example`):

- `SECRET_KEY` — set a real value; required for raw-text encryption at rest.
- `SEED_DEMO` — leave unset. It only opts a boot into the fabricated demo
  project; a real instance starts empty and your first visit creates your
  project.
- `VITE_API_URL` / `VITE_DEMO` — leave both empty for the compose web image:
  the SPA then uses the same-origin `/api` nginx proxy and runs in real mode
  (visible error if the api is down — no demo fallback). `VITE_DEMO=1` is for
  the hosted Pages demo only.
