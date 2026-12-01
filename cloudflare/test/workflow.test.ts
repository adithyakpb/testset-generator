// Workflow step-logic tests with a fully mocked container DO + D1 env.
// (vitest-pool-workers isn't needed here: the Workflow's D1/container calls
// are stubbed, so plain node vitest keeps this fast.)
import { describe, expect, it, vi } from "vitest";
import { addUsage, computeCount, planGenerateBatches, runTestsetJob, usageOf, type JobParams } from "../src/workflow";

// ---------- pure helpers ----------

describe("planGenerateBatches (§3.2 count semantics preserved)", () => {
  it("matches python per_cluster = max(1, count // len(selected)) with a partial tail", () => {
    // 7 cases / 3 clusters → per=2 → 2+2+2 (python also stops at 6, never 7)
    const batches = planGenerateBatches(7, ["a", "b", "c"], 42);
    expect(batches.map((b) => b.count)).toEqual([2, 2, 2]);
    expect(batches.map((b) => b.cluster_id)).toEqual(["a", "b", "c"]);
    expect(batches[1].base_seed).toBe(44); // seed_val + cases so far
  });

  it("one cluster gets the whole count", () => {
    expect(planGenerateBatches(5, ["only"], 1).map((b) => b.count)).toEqual([5]);
  });

  it("count < clusters: first clusters only, none skipped empty", () => {
    expect(planGenerateBatches(2, ["a", "b", "c"], 1).map((b) => b.count)).toEqual([1, 1]);
  });
});

describe("computeCount (§8.6 job > project > default)", () => {
  it("job config wins", () => {
    expect(computeCount({ count: 12 }, { generation: { count: 3 } })).toBe(12);
  });
  it("falls back to project settings then the backend default", () => {
    expect(computeCount({}, { generation: { count: 3 } })).toBe(3);
    expect(computeCount({}, null)).toBe(50);
  });
});

describe("usage rollup helpers", () => {
  it("addUsage accumulates and keeps the newest total", () => {
    expect(addUsage({ done: 2, total: 10, prompt_tokens: 5, completion_tokens: 3, llm_calls: 2 }, { done: 3, prompt_tokens: 7, llm_calls: 1 })).toEqual({
      done: 5,
      total: 10,
      prompt_tokens: 12,
      completion_tokens: 3,
      llm_calls: 3,
    });
  });
  it("usageOf normalizes missing container fields to 0", () => {
    expect(usageOf({})).toEqual({ prompt_tokens: 0, completion_tokens: 0, llm_calls: 0 });
  });
});

// ---------- fakes ----------

type Row = Record<string, unknown>;

function fakeDb(rows: Record<string, Row[] | ((sql: string) => Row[])>) {
  const executed: Array<{ sql: string; params: unknown[] }> = [];
  const handle = (sql: string) => {
    for (const key of Object.keys(rows)) {
      if (sql.includes(key)) {
        const v = rows[key];
        return typeof v === "function" ? v(sql) : v;
      }
    }
    return [];
  };
  return {
    executed,
    prepare(sql: string) {
      let params: unknown[] = [];
      return {
        bind: (...p: unknown[]) => {
          params = p;
          return {
            first: async <T>(): Promise<T | null> => (handle(sql)[0] as T) ?? null,
            all: async <T>(): Promise<{ results: T[] }> => ({ results: handle(sql) as T[] }),
            run: async () => {
              executed.push({ sql, params });
              return { success: true };
            },
          };
        },
        // unbound .first()/.run() not used by the workflow
        first: async () => null,
        run: async () => ({ success: true }),
        all: async () => ({ results: [] }),
      };
    },
  };
}

const CONTAINER_RESULT = {
  cases: [
    { kind: "single_turn", intent_cluster_id: "c1", persona: { name: "p" }, cmd: 0.3, turns: [{ role: "user", text: "noisy" }], expected: { response: "r" }, transform_trace: [], provenance: {} },
    { kind: "single_turn", intent_cluster_id: "c1", persona: { name: "p" }, cmd: 0.3, turns: [{ role: "user", text: "noisy2" }], expected: { response: "r" }, transform_trace: [], provenance: {} },
  ],
  prompt_tokens: 10,
  completion_tokens: 4,
  llm_calls: 2,
  llm_rows: [{ id: "llmc_1", stage: "draft_query", model: "m", prompt_hash: null, prompt_tokens: 10, completion_tokens: 4, latency_ms: 12 }],
};

function makeEnv(db: ReturnType<typeof fakeDb>, containerResult: Record<string, unknown> = CONTAINER_RESULT, cancel = false) {
  return {
    DB: db,
    ASSETS: {} as never,
    WORKFLOW: {} as never,
    SECRET_KEY: "x".repeat(32),
    LLM_DEFAULT_MODEL: "test-model",
    MAX_UPLOAD_BYTES: "1",
    JOB_PROGRESS: {
      idFromName: (n: string) => n,
      get: () => ({ fetch: async () => new Response("{}") }),
    } as never,
    PIPELINE_CONTAINER: {
      idFromName: (n: string) => n,
      get: () => ({
        fetch: async (_url: string, init?: RequestInit) => {
          const body = JSON.parse(String(init?.body));
          expect(body.stage).toBe("generate_batch");
          expect(body.payload.intent.id).toBeTruthy();
          return new Response(JSON.stringify(containerResult), { status: 200 });
        },
      }),
    } as never,
    __cancel: cancel,
  } as unknown as Parameters<typeof runTestsetJob>[0];
}

function makeStep() {
  const calls: string[] = [];
  const step = {
    do: async (name: string, cfgOrFn: unknown, fn?: unknown) => {
      calls.push(name);
      const runnable = (fn ?? cfgOrFn) as () => Promise<unknown>;
      return await runnable();
    },
    sleep: async () => undefined,
  };
  return { step: step as never, calls };
}

const EVENT = (params: JobParams) =>
  ({ payload: params, timestamp: new Date(), instanceId: "inst", workflowName: "testset-jobs" }) as never;


const INTENTS = [
  { id: "c1", label: "orders", top_terms: "[]", exemplar_ids: "[]" },
  { id: "c2", label: "billing", top_terms: "[]", exemplar_ids: "[]" },
  { id: "c3", label: "misc", top_terms: "[]", exemplar_ids: "[]" },
];

function generateDb(extra: Record<string, Row[] | ((sql: string) => Row[])> = {}) {
  return fakeDb({
    "SELECT id, project_id, type, status FROM jobs": [{ id: "j1", project_id: "p1", type: "generate", status: "queued" }],
    "SELECT settings FROM projects": [{ settings: "{}" }],
    "SELECT COUNT(*) AS n FROM seed_records": [{ n: 0 }],
    "SELECT id, name, version, doc FROM response_specs": [{ id: "s1", name: "n", version: 2, doc: "{}" }],
    "SELECT term, typo_forms FROM lexicon_terms": [{ term: "refund", typo_forms: "[]" }],
    "SELECT stats FROM register_profile": [],
    "SELECT id, label, top_terms, exemplar_ids FROM intent_clusters": INTENTS,
    "SELECT cancel_requested FROM jobs": [{ cancel_requested: 0 }],
    ...extra,
  });
}

// ---------- workflow run() ----------

describe("TestsetWorkflow.run — generate fan-out", () => {
  it("runs one container call per cluster, inserts cases, and ends succeeded with usage rollup", async () => {
    const db = generateDb();
    const wf = { env: makeEnv(db) };
    const { step, calls } = makeStep();

    const result = await runTestsetJob(wf.env, ({ job_id: "j1", project_id: "p1", type: "generate", config: { count: 6 } }), step);

    // 3 clusters, per=2 → 3 container batches (one per cluster)
    const batchCalls = calls.filter((c) => c.startsWith("generate-batch-"));
    expect(batchCalls).toHaveLength(3);
    // §3.2: 6 cases across 3 clusters (2 each), not 33-style drift
    expect(result.done).toBe(6);
    expect(result.total).toBe(6);
    expect(result.prompt_tokens).toBe(30); // 3 batches × 10
    expect(result.llm_calls).toBe(6);
    // final status write
    const statusWrite = db.executed.filter((e) => e.sql.startsWith("UPDATE jobs")).at(-1);
    expect(statusWrite?.params[0]).toBe("succeeded");
    expect(statusWrite?.params[4]).toBe(30); // prompt_tokens
    // cases written to D1 with job attribution
    const caseInserts = db.executed.filter((e) => e.sql.includes("INSERT INTO test_cases"));
    expect(caseInserts).toHaveLength(6);
    expect(caseInserts[0].params[2]).toBe("j1"); // job_id column
    // llm_calls audit rows copied back
    expect(db.executed.filter((e) => e.sql.includes("INSERT INTO llm_calls")).length).toBeGreaterThan(0);
    // cancel was checked between batches
    expect(calls.filter((c) => c.startsWith("cancel-check-")).length).toBe(3);
  });

  it("honours intent_ids filtering (selected clusters only)", async () => {
    const db = generateDb();
    const wf = { env: makeEnv(db) };
    const { step } = makeStep();
    const result = await runTestsetJob(wf.env, ({ job_id: "j1", project_id: "p1", type: "generate", config: { count: 4, intent_ids: ["c1", "c2"] } }), step);
    expect(result.done).toBe(4); // 2 clusters × 2
  });

  it("marks a cancelled job partial with the error recorded", async () => {
    const db = generateDb({ "SELECT cancel_requested FROM jobs": [{ cancel_requested: 1 }] });
    const wf = { env: makeEnv(db, CONTAINER_RESULT, true) };
    const { step } = makeStep();
    const result = await runTestsetJob(wf.env, ({ job_id: "j1", project_id: "p1", type: "generate", config: { count: 2 } }), step);
    expect(result.done).toBe(0);
    const statusWrite = db.executed.filter((e) => e.sql.startsWith("UPDATE jobs")).at(-1);
    expect(statusWrite?.params[0]).toBe("partial");
    expect(String(statusWrite?.params[3])).toContain("cancel_requested");
  });

  it("fails loudly (§8.4) when no intent clusters exist", async () => {
    const db = generateDb({ "SELECT id, label, top_terms, exemplar_ids FROM intent_clusters": [] });
    const wf = { env: makeEnv(db) };
    const { step } = makeStep();
    await expect(runTestsetJob(wf.env, ({ job_id: "j1", project_id: "p1", type: "generate", config: { count: 2 } }), step)).rejects.toThrow(
      "run analyze job first",
    );
    const statusWrite = db.executed.filter((e) => e.sql.startsWith("UPDATE jobs")).at(-1);
    expect(statusWrite?.params[0]).toBe("failed");
  });

  it("enforces the §8.1 anonymize-before-generate guard", async () => {
    const db = generateDb({ "SELECT COUNT(*) AS n FROM seed_records": [{ n: 3 }] });
    const wf = { env: makeEnv(db) };
    const { step } = makeStep();
    await expect(runTestsetJob(wf.env, ({ job_id: "j1", project_id: "p1", type: "generate", config: { count: 2 } }), step)).rejects.toThrow(
      "anonymize stage incomplete",
    );
  });
});
