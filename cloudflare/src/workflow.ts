// TestsetWorkflow: port of backend/app/jobs.py run_job/execute_job to Cloudflare
// Workflows. Stage order per jobs.py: anonymize → analyze → generate (§8.1;
// analyze/generate are refused unless every seed carries its anonymized view).
//
// DB ownership split: containers cannot reach D1, so the Workflow does all
// reads/writes around each PipelineContainer call. The container receives the
// input data in the request payload (seed rows, lexicon, spec doc, …) and
// returns results + usage rollups as JSON (contract in container/job_runner.py).
//
// Cancel: jobs.cancel_requested (added by migrations/0002_cancel.sql) is
// checked before each stage/batch; a cancelled job ends as "partial" — the
// Python queue had no cancel, so this is a documented extension.
import { WorkflowEntrypoint, type WorkflowEvent, type WorkflowStep } from "cloudflare:workers";
import type { Env } from "./env";
import type { StageUsage } from "./container";

// --- params (what the API route passes to env.WORKFLOW.create) --------------
export interface JobParams {
  job_id: string;
  project_id: string;
  type: "anonymize" | "analyze" | "generate";
  config: Record<string, unknown>;
  // Reproducibility seed (jobs.seed column); falls back to config.seed.
  seed?: number;
}

// Step result contract: every step returns/merges this shape (§8.2 rollups).
export interface StepResult extends StageUsage {
  done: number;
  total: number;
}

export function emptyUsage(): StepResult {
  return { done: 0, total: 0, prompt_tokens: 0, completion_tokens: 0, llm_calls: 0 };
}

export function addUsage(a: StepResult, b: Partial<StepResult>): StepResult {
  return {
    done: a.done + (b.done ?? 0),
    total: b.total ?? a.total,
    prompt_tokens: a.prompt_tokens + (b.prompt_tokens ?? 0),
    completion_tokens: a.completion_tokens + (b.completion_tokens ?? 0),
    llm_calls: a.llm_calls + (b.llm_calls ?? 0),
  };
}

// Usage block the container attaches to every stage response.
export function usageOf(containerResult: Record<string, unknown>): Partial<StepResult> {
  return {
    prompt_tokens: Number(containerResult.prompt_tokens ?? 0),
    completion_tokens: Number(containerResult.completion_tokens ?? 0),
    llm_calls: Number(containerResult.llm_calls ?? 0),
  };
}

// --- generate fan-out planning (§3.2 count bug preserved) -------------------
// Python: per_cluster = max(1, count // len(selected)); generate per_cluster
// per cluster, stopping exactly at `count` (the last cluster may be partial).
export interface GenBatch {
  cluster_id: string;
  count: number; // cases this batch must produce
  base_seed: number; // seed_val + cases produced so far
}

export function planGenerateBatches(count: number, clusterIds: string[], seedVal: number): GenBatch[] {
  const per = Math.max(1, Math.floor(count / Math.max(1, clusterIds.length)));
  const batches: GenBatch[] = [];
  let remaining = count;
  for (const cluster_id of clusterIds) {
    if (remaining <= 0) break;
    const take = Math.min(per, remaining);
    batches.push({ cluster_id, count: take, base_seed: seedVal + (count - remaining) });
    remaining -= take;
  }
  return batches;
}

// Job-level `count` (§8.6): job config wins, then project settings generation
// group, then the backend default. (Full resolve_effective runs inside the
// container; the workflow only needs this one number for fan-out planning.)
export function computeCount(config: Record<string, unknown>, projectSettings: Record<string, unknown> | null): number {
  const fromJob = config["count"];
  if (typeof fromJob === "number" && fromJob > 0) return Math.floor(fromJob);
  const gen = (projectSettings?.["generation"] ?? {}) as Record<string, unknown>;
  const fromProject = gen["count"];
  if (typeof fromProject === "number" && fromProject > 0) return Math.floor(fromProject);
  return 50; // backend settings_schema default
}

// --- helpers -----------------------------------------------------------------
const STEP_RETRIES = {
  retries: { limit: 3, delay: "10 seconds" as const, backoff: "exponential" as const },
  timeout: "15 minutes" as const,
};

function newId(prefix: string): string {
  return `${prefix}_${crypto.randomUUID()}`;
}

// D1 write of the jobs row subset; also mirrors the snapshot into JobProgress.
async function writeJob(
  env: Env,
  jobId: string,
  patch: {
    status?: string;
    progress_done?: number;
    progress_total?: number;
    error?: string | null;
    prompt_tokens?: number;
    completion_tokens?: number;
    llm_calls?: number;
    stage?: string | null;
  },
): Promise<void> {
  const cur = await env.DB.prepare(
    "SELECT status, progress_done, progress_total, prompt_tokens, completion_tokens, llm_calls FROM jobs WHERE id = ?",
  )
    .bind(jobId)
    .first<Record<string, number | string | null>>();
  const status = patch.status ?? String(cur?.status ?? "running");
  await env.DB.prepare(
    `UPDATE jobs SET status = ?, progress_done = ?, progress_total = ?, error = ?,
       prompt_tokens = ?, completion_tokens = ?, llm_calls = ? WHERE id = ?`,
  )
    .bind(
      status,
      patch.progress_done ?? Number(cur?.progress_done ?? 0),
      patch.progress_total ?? Number(cur?.progress_total ?? 0),
      patch.error ?? (status === "failed" ? (cur?.error as string | null) ?? null : null),
      patch.prompt_tokens ?? Number(cur?.prompt_tokens ?? 0),
      patch.completion_tokens ?? Number(cur?.completion_tokens ?? 0),
      patch.llm_calls ?? Number(cur?.llm_calls ?? 0),
    )
    .run();
  // best-effort mirror for pollers
  try {
    const stub = env.JOB_PROGRESS.get(env.JOB_PROGRESS.idFromName(jobId));
    await stub.fetch(`http://job-progress/job/${jobId}`, {
      method: "PUT",
      headers: {
        "content-type": "application/json",
        ...(env.WORKFLOW_AUTH_TOKEN ? { authorization: `Bearer ${env.WORKFLOW_AUTH_TOKEN}` } : {}),
      },
      body: JSON.stringify({ ...patch, status }),
    });
  } catch {
    // progress mirror must never fail the job
  }
}

// Cancel flag (0002 migration may not be applied in old DBs → treat as off).
async function cancelRequested(env: Env, jobId: string): Promise<boolean> {
  try {
    const row = await env.DB.prepare("SELECT cancel_requested FROM jobs WHERE id = ?").bind(jobId).first<{ cancel_requested: number }>();
    return !!row?.cancel_requested;
  } catch {
    return false;
  }
}

// One PipelineContainer call (via the DO binding, token-checked).
async function callContainer(env: Env, jobId: string, body: Record<string, unknown>): Promise<Record<string, unknown>> {
  const stub = env.PIPELINE_CONTAINER.get(env.PIPELINE_CONTAINER.idFromName(jobId));
  const res = await stub.fetch("http://pipeline/run", {
    method: "POST",
    headers: {
      "content-type": "application/json",
      ...(env.WORKFLOW_AUTH_TOKEN ? { authorization: `Bearer ${env.WORKFLOW_AUTH_TOKEN}` } : {}),
    },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    throw new Error(`container stage ${(body.stage as string) ?? "?"} failed (HTTP ${res.status})`);
  }
  return (await res.json()) as Record<string, unknown>;
}

export class TestsetWorkflow extends WorkflowEntrypoint<Env, JobParams> {
  // The orchestration lives in runTestsetJob() so it can be unit-tested
  // without constructing the entrypoint (workerd validates the real
  // ExecutionContext type in the constructor).
  async run(event: WorkflowEvent<JobParams>, step: WorkflowStep): Promise<StepResult> {
    return runTestsetJob(this.env, event.payload, step);
  }
}

// Orchestration ported from backend/app/jobs.py run_job/execute_job.
export async function runTestsetJob(env: Env, params: JobParams, step: WorkflowStep): Promise<StepResult> {
  const { job_id, project_id, type, config } = params;
  const seedVal =
    typeof params.seed === "number" ? params.seed
    : typeof config["seed"] === "number" ? config["seed"]
    : 42;

  // Load job + project settings (the API route already wrote the jobs row).
  // Returns a JSON string because step results must be Rpc.Serializable.
  const settingsJson = await step.do(
    "load-job",
    async () => {
      const job = await env.DB.prepare("SELECT id, project_id, type, status FROM jobs WHERE id = ?").bind(job_id).first();
      if (!job) throw new Error(`job ${job_id} not found`);
      const project = await env.DB.prepare("SELECT settings FROM projects WHERE id = ?").bind(project_id).first();
      return String(project?.settings ?? "{}");
    },
  );
  await step.do("mark-running", async () => writeJob(env, job_id, { status: "running" }));
  const projectSettings = JSON.parse(settingsJson || "{}") as Record<string, unknown>;
  // The container runs resolve_effective(project_settings, job_config) itself,
  // so both halves of the §8.6 precedence chain ride the stage request.
  const containerConfig = { ...config, project_settings: projectSettings };

  const usage = emptyUsage();
  let cancelled = false;

  try {
    if (type === "anonymize") {
      usage.total = await step.do(
        "anonymize",
        STEP_RETRIES,
        async (): Promise<number> => {
          // Raw text only ever leaves D1 as the encrypted blob; decryption
          // (and the legacy-plaintext lift) happens in the container, in memory.
          const seeds = await env.DB.prepare(
            "SELECT id, session_id, raw_text_enc, text FROM seed_records WHERE project_id = ? ORDER BY rowid",
          )
            .bind(project_id)
            .all<{ id: string; session_id: string | null; raw_text_enc: string | null; text: string | null }>();
          const surrogate = await env.DB.prepare(
            "SELECT mapping FROM surrogate_maps WHERE project_id = ? ORDER BY rowid DESC LIMIT 1",
          )
            .bind(project_id)
            .first<{ mapping: string }>();
          const curated = await env.DB.prepare(
            "SELECT 1 FROM test_cases WHERE project_id = ? AND review_state IN ('approved','human_revised') LIMIT 1",
          )
            .bind(project_id)
            .first();
          const payloadSeeds = seeds.results.map((s) => ({
            id: s.id,
            session_id: s.session_id,
            raw_enc: s.raw_text_enc,
            legacy_text: s.text, // lifted + encrypted inside the runner (§8.1 P1-2)
          }));
          if (payloadSeeds.length === 0) return 0;

          const out = await callContainer(env, job_id, {
            job_id,
            project_id,
            stage: "anonymize",
            config: containerConfig,
            payload: {
              seeds: payloadSeeds,
              surrogate_mapping: surrogate ? JSON.parse(surrogate.mapping) : {},
              curated: !!curated,
            },
          });
          const results = (out.results ?? []) as Array<{
            id: string;
            anon_text: string;
            pii_spans: unknown[];
            raw_enc: string | null;
          }>;
          for (const r of results) {
            await env.DB.prepare("UPDATE seed_records SET anon_text = ?, pii_spans = ?, raw_text_enc = ?, text = NULL WHERE id = ?")
              .bind(r.anon_text, JSON.stringify(r.pii_spans ?? []), r.raw_enc, r.id)
              .run();
          }
          await env.DB.prepare("INSERT INTO surrogate_maps (id, project_id, mapping) VALUES (?, ?, ?)")
            .bind(newId("sur"), project_id, JSON.stringify(out.surrogate_mapping ?? {}))
            .run();
          await writeJob(env, job_id, {
            progress_done: results.length,
            progress_total: payloadSeeds.length,
            stage: "anonymize",
            ...usageOf(out),
          });
          return payloadSeeds.length;
        },
      );
    } else if (type === "analyze") {
      // §8.1 structural guard: refuse unless every seed has anon_text.
      const unanonymized = await step.do("require-anonymized", async () => {
        const row = await env.DB.prepare("SELECT COUNT(*) AS n FROM seed_records WHERE project_id = ? AND anon_text IS NULL")
          .bind(project_id)
          .first<{ n: number }>();
        return Number(row?.n ?? 0);
      });
      if (unanonymized > 0) {
        throw new Error(
          `anonymize stage incomplete: ${unanonymized} seed record(s) have no anonymized view — run the anonymize job before analyze (design/08 §8.1)`,
        );
      }
      usage.total = await step.do(
        "analyze",
        STEP_RETRIES,
        async (): Promise<number> => {
          const seeds = await env.DB.prepare("SELECT id, anon_text FROM seed_records WHERE project_id = ? ORDER BY rowid")
            .bind(project_id)
            .all<{ id: string; anon_text: string }>();
          const out = await callContainer(env, job_id, {
            job_id,
            project_id,
            stage: "analyze",
            config: containerConfig,
            payload: { seeds: seeds.results.map((s) => ({ id: s.id, anon_text: s.anon_text })) },
          });
          // Replace derived analysis state (run_analysis semantics: delete then re-insert).
          await env.DB.prepare("DELETE FROM lexicon_terms WHERE project_id = ?").bind(project_id).run();
          await env.DB.prepare("DELETE FROM intent_clusters WHERE project_id = ?").bind(project_id).run();
          const terms = (out.lexicon_terms ?? []) as Array<Record<string, unknown>>;
          for (const t of terms) {
            await env.DB.prepare("INSERT INTO lexicon_terms (id, project_id, term, freq, variants, typo_forms) VALUES (?, ?, ?, ?, ?, ?)")
              .bind(
                newId("lex"),
                project_id,
                String(t.term ?? ""),
                Number(t.freq ?? 0),
                JSON.stringify(t.variants ?? []),
                JSON.stringify(t.typo_forms ?? []),
              )
              .run();
          }
          const profile = (out.register_profile ?? {}) as Record<string, unknown>;
          await env.DB.prepare(
            `INSERT INTO register_profile (project_id, stats) VALUES (?, ?)
             ON CONFLICT (project_id) DO UPDATE SET stats = excluded.stats`,
          )
            .bind(project_id, JSON.stringify(profile))
            .run();
          const clusters = (out.intent_clusters ?? []) as Array<Record<string, unknown>>;
          for (const c of clusters) {
            await env.DB.prepare("INSERT INTO intent_clusters (id, project_id, label, size, top_terms, exemplar_ids) VALUES (?, ?, ?, ?, ?, ?)")
              .bind(newId("int"), project_id, String(c.label ?? "cluster"), Number(c.size ?? 0), JSON.stringify(c.top_terms ?? []), JSON.stringify(c.exemplar_ids ?? []))
              .run();
          }
          await writeJob(env, job_id, { progress_done: 3, progress_total: 3, stage: "analyze", ...usageOf(out) });
          return 3;
        },
      );
    } else if (type === "generate") {
      // §8.1 guard + context load: spec doc, lexicon, register profile, intents.
      const ctx = await step.do(
        "generate-load-context",
        async () => {
          const un = await env.DB.prepare("SELECT COUNT(*) AS n FROM seed_records WHERE project_id = ? AND anon_text IS NULL")
            .bind(project_id)
            .first<{ n: number }>();
          if (Number(un?.n ?? 0) > 0) {
            throw new Error(`anonymize stage incomplete: ${un?.n} seed record(s) have no anonymized view — run the anonymize job before generate (design/08 §8.1)`);
          }
          const spec = await env.DB.prepare(
            "SELECT id, name, version, doc FROM response_specs WHERE project_id = ? ORDER BY version DESC LIMIT 1",
          )
            .bind(project_id)
            .first<{ id: string; name: string; version: number; doc: string }>();
          if (!spec) throw new Error("no response spec for project");
          const lex = await env.DB.prepare("SELECT term, typo_forms FROM lexicon_terms WHERE project_id = ?")
            .bind(project_id)
            .all<{ term: string; typo_forms: string }>();
          const profileRow = await env.DB.prepare("SELECT stats FROM register_profile WHERE project_id = ?")
            .bind(project_id)
            .first<{ stats: string }>();
          const intents = await env.DB.prepare("SELECT id, label, top_terms, exemplar_ids FROM intent_clusters WHERE project_id = ?")
            .bind(project_id)
            .all<{ id: string; label: string; top_terms: string; exemplar_ids: string }>();
          if (intents.results.length === 0) throw new Error("run analyze job first (no intent clusters)");
          return {
            spec_doc: { ...(JSON.parse(spec.doc) as Record<string, unknown>), version: spec.version },
            lexicon_terms: lex.results.map((t) => ({ term: t.term, typo_forms: JSON.parse(t.typo_forms ?? "[]") })),
            register_profile: profileRow ? JSON.parse(profileRow.stats || "{}") : {},
            intents: intents.results.map((i) => ({
              id: i.id,
              label: i.label,
              top_terms: JSON.parse(i.top_terms ?? "[]"),
              exemplar_ids: JSON.parse(i.exemplar_ids ?? "[]"),
            })),
          };
        },
      );

      const selected = ctx.intents.filter((i) => !Array.isArray(config["intent_ids"]) || (config["intent_ids"] as string[]).includes(i.id));
      const count = computeCount(config, projectSettings);
      const degraded = config["llm_mode"] === "off";
      // BYOK: the encrypted key rides the job config; decryption happens in
      // the container (in memory only) using the SECRET_KEY it was launched with.
      const llmCfg = (config["llm"] ?? {}) as Record<string, unknown>;
      const llmCreds = llmCfg["api_key_enc"] ? { api_key_enc: llmCfg["api_key_enc"], model: llmCfg["model"] ?? null } : null;

      const batches = planGenerateBatches(count, selected.map((i) => i.id), seedVal);
      const intentById = new Map(selected.map((i) => [i.id, i]));
      usage.total = count;

      let doneCases = 0;
      let batchUsage = emptyUsage();
      for (const [i, batch] of batches.entries()) {
        // cancel check between batches (extension, see file header)
        if (await step.do(`cancel-check-${i}`, async () => cancelRequested(env, job_id))) {
          cancelled = true;
          break;
        }
        const intent = intentById.get(batch.cluster_id);
        if (!intent) continue;
        const res = await step.do(`generate-batch-${i}-${batch.cluster_id}`, STEP_RETRIES, async () => {
          const out = await callContainer(env, job_id, {
            job_id,
            project_id,
            stage: "generate_batch",
            config: containerConfig,
            payload: {
              spec_doc: ctx.spec_doc,
              lexicon_terms: ctx.lexicon_terms,
              register_profile: ctx.register_profile,
              intent,
              count: batch.count,
              base_seed: batch.base_seed,
              llm_creds: llmCreds,
              degraded,
            },
          });
          const cases = (out.cases ?? []) as Array<Record<string, unknown>>;
          for (const c of cases) {
            await env.DB.prepare(
              `INSERT INTO test_cases (id, project_id, job_id, kind, intent_cluster_id, persona, cmd, turns, expected,
                 transform_trace, review_state, provenance) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'draft', ?)`,
            )
              .bind(
                newId("tc"),
                project_id,
                job_id,
                String(c.kind ?? "single_turn"),
                c.intent_cluster_id ? String(c.intent_cluster_id) : null,
                JSON.stringify(c.persona ?? {}),
                Number(c.cmd ?? 0),
                JSON.stringify(c.turns ?? []),
                JSON.stringify(c.expected ?? {}),
                JSON.stringify(c.transform_trace ?? []),
                JSON.stringify(c.provenance ?? {}),
              )
              .run();
          }
          return { cases: cases.length, usage: usageOf(out), llm_rows: out.llm_rows ?? [] };
        });
        doneCases += res.cases;
        batchUsage = addUsage(batchUsage, res.usage);
        // per-batch progress + usage rollup onto the jobs row
        await step.do(`progress-${i}`, async () => {
          await writeJob(env, job_id, {
            progress_done: doneCases,
            progress_total: count,
            stage: `generate:${i + 1}/${batches.length}`,
            prompt_tokens: batchUsage.prompt_tokens,
            completion_tokens: batchUsage.completion_tokens,
            llm_calls: batchUsage.llm_calls,
          });
          // llm_calls rows logged by the gateway inside the container (§8.2)
          for (const row of res.llm_rows as Array<Record<string, unknown>>) {
            await env.DB.prepare(
              `INSERT INTO llm_calls (id, job_id, project_id, stage, model, prompt_hash, prompt_tokens, completion_tokens, latency_ms)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
            )
              .bind(
                String(row.id ?? newId("llmc")),
                job_id,
                project_id,
                String(row.stage ?? "unknown"),
                String(row.model ?? env.LLM_DEFAULT_MODEL),
                (row.prompt_hash as string | null) ?? null,
                Number(row.prompt_tokens ?? 0),
                Number(row.completion_tokens ?? 0),
                Number(row.latency_ms ?? 0),
              )
              .run();
          }
        });
        usage.done = doneCases;
        usage.prompt_tokens = batchUsage.prompt_tokens;
        usage.completion_tokens = batchUsage.completion_tokens;
        usage.llm_calls = batchUsage.llm_calls;
      }
    } else {
      throw new Error(`unknown job type: ${type}`);
    }
  } catch (e) {
    // All step retries exhausted → failed, loudly (§8.4), error stored.
    const message = e instanceof Error ? e.message : String(e);
    await writeJob(env, job_id, { status: "failed", error: message, ...usage });
    throw e;
  }

  if (cancelled) {
    await writeJob(env, job_id, {
      status: "partial",
      error: "cancelled by user (cancel_requested)",
      progress_done: usage.done,
      ...usage,
    });
  } else {
    await writeJob(env, job_id, { status: "succeeded", ...usage });
  }
  return usage;
}
