// API tests for the /api/v1 Worker port (vitest-pool-workers + D1).
// Covers: project CRUD, seeds upload + encryption + rejects, settings merge,
// exports (jsonl/csv), demo cap 429, stage-order 409s, job enqueue, and
// Cloudflare Access gate behavior with/without CF_ACCESS_TEAM.

/// <reference types="@cloudflare/vitest-plugin/types" />
import { SELF, env, applyD1Migrations } from "cloudflare:test";
import { describe, it, expect, beforeAll } from "vitest";
import { verifyAccess, testHooks, resetJwksCacheForTests } from "../src/auth";
import type { Env } from "../src/env";
import type { D1Migration } from "@cloudflare/vitest-plugin";

// cloudflare:test types env as Cloudflare.Env (wrangler-generated); cast to
// our Env plus the injected TEST_MIGRATIONS binding.
const testEnv = env as unknown as Env & { TEST_MIGRATIONS: D1Migration[] };

const BASE = "https://example.com/api/v1";

// api.test.ts runs inside workerd (vitest.api.config.ts). When the repo's
// default node-pool config (vitest.config.ts, used by the workflow/container
// tests) picks this file up, skip it — cloudflare:test only exists in workerd.
const inWorkers =
  typeof (globalThis as { WebSocketPair?: unknown }).WebSocketPair !== "undefined" ||
  navigator.userAgent.includes("Cloudflare-Workers");
const d = inWorkers ? describe : describe.skip;

beforeAll(async () => {
  await applyD1Migrations(testEnv.DB, testEnv.TEST_MIGRATIONS);
});

async function createProject(name = "p1", settings: Record<string, unknown> = {}): Promise<string> {
  const res = await SELF.fetch(`${BASE}/projects`, {
    method: "POST",
    body: JSON.stringify({ name, settings }),
  });
  expect(res.status).toBe(201);
  const body = (await res.json()) as { id: string };
  return body.id;
}

async function uploadSeeds(pid: string, content: string, filename = "seeds.jsonl"): Promise<Response> {
  const form = new FormData();
  form.append("file", new File([content], filename, { type: "text/plain" }));
  return SELF.fetch(`${BASE}/projects/${pid}/seeds`, { method: "POST", body: form });
}

// ---- projects CRUD ----

d("projects CRUD", () => {
  it("creates, lists, gets a project (dev-mode Access gate lets requests through)", async () => {
    const pid = await createProject("crud-proj", { generation: { count: 3 } });
    const list = (await (await SELF.fetch(`${BASE}/projects`)).json()) as { id: string; name: string }[];
    expect(list.some((p) => p.id === pid)).toBe(true);
    const got = (await (await SELF.fetch(`${BASE}/projects/${pid}`)).json()) as {
      id: string;
      name: string;
      settings: Record<string, unknown>;
    };
    expect(got.name).toBe("crud-proj");
    expect(got.settings).toMatchObject({ generation: { count: 3 } });
  });

  it("404s for a missing project", async () => {
    const res = await SELF.fetch(`${BASE}/projects/proj_missing`);
    expect(res.status).toBe(404);
  });

  it("rejects unknown settings keys with 422 + field paths (§8.6)", async () => {
    const res = await SELF.fetch(`${BASE}/projects`, {
      method: "POST",
      body: JSON.stringify({ name: "bad", settings: { bogus_key: 1 } }),
    });
    expect(res.status).toBe(422);
    const body = (await res.json()) as { detail: { errors: { path: string; msg: string }[] } };
    expect(body.detail.errors[0].path).toBe("bogus_key");
  });
});

// ---- settings deep-merge + validation ----

d("settings merge", () => {
  it("deep-merges a partial patch per group and returns the resolved doc", async () => {
    const pid = await createProject("merge-proj", { generation: { count: 2 }, transform: { preset: "mild" } });
    const res = await SELF.fetch(`${BASE}/projects/${pid}/settings`, {
      method: "PUT",
      body: JSON.stringify({ generation: { count: 9 } }),
    });
    expect(res.status).toBe(200);
    const body = (await res.json()) as {
      settings: Record<string, Record<string, unknown>>;
      resolved: Record<string, Record<string, unknown>>;
    };
    expect(body.settings.generation.count).toBe(9);
    expect(body.settings.transform.preset).toBe("mild"); // untouched group survives the merge
    expect(body.resolved.generation.count).toBe(9);
    expect(body.resolved.anonymize.entity_types).toEqual(["email", "phone", "card", "name", "date"]);
    expect(body.resolved.ingest.max_record_chars).toBe(8000);
  });

  it("migrates legacy flat keys and validates the merged result", async () => {
    const pid = await createProject("legacy-proj", { default_cmd: 0.35, preset: "moderate" });
    const res = await SELF.fetch(`${BASE}/projects/${pid}/settings`);
    const body = (await res.json()) as { resolved: Record<string, Record<string, unknown>> };
    expect(body.resolved.generation.cmd).toBe(0.35);
    expect(body.resolved.transform.preset).toBe("moderate");
  });

  it("rejects a bad enum value in the patch (422, result validated)", async () => {
    const pid = await createProject("enum-proj");
    const res = await SELF.fetch(`${BASE}/projects/${pid}/settings`, {
      method: "PUT",
      body: JSON.stringify({ transform: { preset: "wat" } }),
    });
    expect(res.status).toBe(422);
    const body = (await res.json()) as { detail: { errors: { path: string }[] } };
    expect(body.detail.errors[0].path).toBe("transform.preset");
  });
});

// ---- seeds upload, encryption at rest, rejects ----

d("seeds upload", () => {
  it("ingests jsonl, stores raw text ENCRYPTED ONLY, returns ids (§8.1)", async () => {
    const pid = await createProject("seeds-proj");
    const res = await uploadSeeds(pid, JSON.stringify({ text: "hello world" }) + "\n");
    expect(res.status).toBe(201);
    const body = (await res.json()) as { ingested: number; rejected: number; seed_ids: string[]; rejects: unknown[] };
    expect(body.ingested).toBe(1);
    expect(body.rejected).toBe(0);
    expect(body.seed_ids).toHaveLength(1);
    // at rest: no plaintext, raw_text_enc is an encrypted {iv,ct} token
    const row = await testEnv.DB.prepare("SELECT text, raw_text_enc FROM seed_records WHERE id = ?")
      .bind(body.seed_ids[0])
      .first<{ text: string | null; raw_text_enc: string }>();
    expect(row?.text).toBeNull();
    expect(row?.raw_text_enc).not.toContain("hello world");
    const enc = JSON.parse(atob(row!.raw_text_enc));
    expect(Object.keys(enc).sort()).toEqual(["ct", "iv"]);
    // the list endpoint never returns raw text
    const seeds = (await (await SELF.fetch(`${BASE}/projects/${pid}/seeds`)).json()) as {
      id: string;
      anon_text: string | null;
      pii_spans: unknown[];
    }[];
    expect(seeds).toHaveLength(1);
    expect(seeds[0].anon_text).toBeNull();
  });

  it("rejects malformed/duplicate rows and decrypts excerpts on GET /rejects (§8.4)", async () => {
    const pid = await createProject("reject-proj");
    const content = [
      JSON.stringify({ text: "dup line" }),
      "{not json",
      JSON.stringify({ text: "dup line" }),
      JSON.stringify({ text: "x".repeat(9000) }),
    ].join("\n");
    const res = await uploadSeeds(pid, content);
    const body = (await res.json()) as { ingested: number; rejected: number; rejects: { reason: string }[] };
    expect(body.ingested).toBe(1);
    expect(body.rejected).toBe(3);
    const reasons = body.rejects.map((r) => r.reason).sort();
    expect(reasons).toEqual(["duplicate", "empty or too long", "invalid json"]);
    const rejects = (await (await SELF.fetch(`${BASE}/projects/${pid}/rejects`)).json()) as {
      raw_excerpt: string;
      reason: string;
    }[];
    expect(rejects).toHaveLength(3);
    const dup = rejects.find((r) => r.reason === "duplicate");
    expect(dup?.raw_excerpt).toBe("dup line"); // decrypted for the response only
  });

  it("respects max_record_chars from project settings", async () => {
    const pid = await createProject("maxchars-proj", { ingest: { max_record_chars: 10 } });
    const res = await uploadSeeds(pid, JSON.stringify({ text: "this line is definitely longer than ten" }) + "\n");
    const body = (await res.json()) as { ingested: number; rejected: number };
    expect(body.ingested).toBe(0);
    expect(body.rejected).toBe(1);
  });

  it("413s uploads larger than MAX_UPLOAD_BYTES before parsing", async () => {
    const pid = await createProject("big-proj");
    const big = "a".repeat(11 * 1024 * 1024); // > 10 MiB
    const res = await uploadSeeds(pid, JSON.stringify({ text: big }) + "\n");
    expect(res.status).toBe(413);
  });

  it("404s for an unknown project", async () => {
    const form = new FormData();
    form.append("file", new File(["x"], "x.txt"));
    const res = await SELF.fetch(`${BASE}/projects/proj_missing/seeds`, { method: "POST", body: form });
    expect(res.status).toBe(404);
  });
});

// ---- stage-order 409 guards (§8.1) ----

d("stage guards", () => {
  it("409s analyze and generate while seeds lack their anonymized view", async () => {
    const pid = await createProject("guard-proj");
    await uploadSeeds(pid, JSON.stringify({ text: "one" }) + "\n");
    const lex = await SELF.fetch(`${BASE}/projects/${pid}/lexicon`, { method: "POST" });
    expect(lex.status).toBe(409);
    expect(((await lex.json()) as { detail: string }).detail).toContain("anonymize stage incomplete");
    const gen = await SELF.fetch(`${BASE}/projects/${pid}/generation-jobs`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    expect(gen.status).toBe(409);
  });

  it("passes the guard (and enqueues) once every seed is anonymized", async () => {
    const pid = await createProject("guard-ok-proj");
    await uploadSeeds(pid, JSON.stringify({ text: "one" }) + "\n");
    await testEnv.DB.prepare("UPDATE seed_records SET anon_text = 'anonymous' WHERE project_id = ?").bind(pid).run();
    const res = await SELF.fetch(`${BASE}/projects/${pid}/lexicon`, { method: "POST" });
    expect(res.status).toBe(200);
    const body = (await res.json()) as { id: string; status: string };
    expect(body.status).toBe("queued");
  });
});

// ---- generation jobs (BYOK encryption, validation, job status) ----

d("generation jobs", () => {
  it("accepts a job: 202, queued row in D1, BYOK key stored ENCRYPTED ONLY", async () => {
    const pid = await createProject("gen-proj");
    await testEnv.DB.prepare("INSERT INTO seed_records (id, project_id, content_hash, anon_text) VALUES (?, ?, ?, ?)")
      .bind("seed_g1", pid, "h1", "anon")
      .run();
    const res = await SELF.fetch(`${BASE}/projects/${pid}/generation-jobs`, {
      method: "POST",
      body: JSON.stringify({ count: 4, seed: 7, llm: { api_key: "sk-super-secret-key-123456", model: "m1" } }),
    });
    expect(res.status).toBe(202);
    const body = (await res.json()) as { id: string; status: string };
    expect(body.status).toBe("queued");
    const row = await testEnv.DB.prepare("SELECT config, seed, type FROM jobs WHERE id = ?").bind(body.id).first<{
      config: string;
      seed: number;
      type: string;
    }>();
    expect(row?.type).toBe("generate");
    expect(row?.seed).toBe(7);
    const cfg = JSON.parse(row!.config) as Record<string, never> & {
      llm: { api_key_enc: string; model: string };
      llm_mode: string;
    };
    expect(cfg.llm_mode).toBe("byok");
    expect(cfg.llm.api_key_enc).not.toContain("sk-super-secret-key-123456");
    expect(cfg.llm.model).toBe("m1");
  });

  it("422s on extra-forbid violations, short BYOK keys, and multi_turn mode", async () => {
    const pid = await createProject("gen422-proj");
    await testEnv.DB.prepare("INSERT INTO seed_records (id, project_id, content_hash, anon_text) VALUES (?, ?, ?, ?)")
      .bind("seed_g2", pid, "h2", "anon")
      .run();
    for (const body of [
      { bogus: 1 },
      { llm: { api_key: "short" } },
      { mode: "multi_turn" },
      { messiness: "extreme" },
    ]) {
      const res = await SELF.fetch(`${BASE}/projects/${pid}/generation-jobs`, {
        method: "POST",
        body: JSON.stringify(body),
      });
      expect(res.status, `body ${JSON.stringify(body)}`).toBe(422);
    }
  });

  it("GET /jobs/{id} exposes the pinned usage contract", async () => {
    const pid = await createProject("jobget-proj");
    await testEnv.DB.prepare("INSERT INTO seed_records (id, project_id, content_hash, anon_text) VALUES (?, ?, ?, ?)")
      .bind("seed_g3", pid, "h3", "anon")
      .run();
    const created = (await (
      await SELF.fetch(`${BASE}/projects/${pid}/generation-jobs`, { method: "POST", body: JSON.stringify({}) })
    ).json()) as { id: string };
    await testEnv.DB.prepare(
      "UPDATE jobs SET progress_done = 2, progress_total = 5, prompt_tokens = 11, completion_tokens = 22, llm_calls = 3 WHERE id = ?"
    )
      .bind(created.id)
      .run();
    const job = (await (await SELF.fetch(`${BASE}/jobs/${created.id}`)).json()) as {
      id: string;
      status: string;
      progress: { done: number; total: number };
      usage: { prompt_tokens: number; completion_tokens: number; llm_calls: number };
      llm_mode: string | null;
    };
    expect(job.status).toBe("queued");
    expect(job.progress).toEqual({ done: 2, total: 5 });
    expect(job.usage).toEqual({ prompt_tokens: 11, completion_tokens: 22, llm_calls: 3 });
    expect(job.llm_mode).toBeNull();
  });
});

// ---- testsets + exports ----

d("testsets + exports", () => {
  async function seedCase(pid: string, cid: string, text: string, response: string): Promise<void> {
    await testEnv.DB.prepare(
      "INSERT INTO test_cases (id, project_id, cmd, turns, expected, review_state) VALUES (?, ?, 0.5, ?, ?, 'approved')"
    )
      .bind(cid, pid, JSON.stringify([{ role: "user", text }]), JSON.stringify({ response }))
      .run();
  }

  it("creates a testset and exports jsonl + csv in memory", async () => {
    const pid = await createProject("export-proj");
    await seedCase(pid, "case_1", "what is a refund?", "money back within 30 days");
    await seedCase(pid, "case_2", "cancel my order", "done, order cancelled");
    const res = await SELF.fetch(`${BASE}/projects/${pid}/testsets`, {
      method: "POST",
      body: JSON.stringify({ name: "ts1", description: "d", case_ids: ["case_1", "case_2"] }),
    });
    expect(res.status).toBe(201);
    const ts = (await res.json()) as { id: string; case_count: number };
    expect(ts.case_count).toBe(2);

    const jsonl = await SELF.fetch(`${BASE}/projects/${pid}/testsets/${ts.id}/exports?format=jsonl`, { method: "POST" });
    expect(jsonl.status).toBe(200);
    const jsonlBody = (await jsonl.json()) as { filename: string; content: string; media_type: string };
    expect(jsonlBody.filename).toBe("ts1.jsonl");
    expect(jsonlBody.media_type).toBe("application/jsonl");
    const lines = jsonlBody.content.split("\n");
    expect(lines).toHaveLength(2);
    expect(JSON.parse(lines[0])).toMatchObject({
      id: "case_1",
      intent: null,
      project_id: pid,
      turns: [{ role: "user", text: "what is a refund?" }],
    });

    const csv = await SELF.fetch(`${BASE}/projects/${pid}/testsets/${ts.id}/exports?format=csv`, { method: "POST" });
    const csvBody = (await csv.json()) as { filename: string; content: string; media_type: string };
    expect(csvBody.filename).toBe("ts1.csv");
    expect(csvBody.media_type).toBe("text/csv");
    expect(csvBody.content.split("\n")[0]).toBe("id,user_text,expected_response,review_state,cmd,intent");
    expect(csvBody.content.split("\n")[1]).toContain("what is a refund?");

    const deepeval = (await (
      await SELF.fetch(`${BASE}/projects/${pid}/testsets/${ts.id}/exports?format=deepeval`, { method: "POST" })
    ).json()) as { filename: string; content: string; media_type: string };
    expect(deepeval.filename).toBe("ts1.jsonl");
    expect(deepeval.media_type).toBe("application/jsonl");
    expect(JSON.parse(deepeval.content.split("\n")[0])).toMatchObject({ input: "what is a refund?" });

    const promptfoo = (await (
      await SELF.fetch(`${BASE}/projects/${pid}/testsets/${ts.id}/exports?format=promptfoo`, { method: "POST" })
    ).json()) as { filename: string; content: string; media_type: string };
    expect(promptfoo.filename).toBe("ts1.yaml");
    expect(promptfoo.media_type).toBe("application/x-yaml");
    expect(promptfoo.content).toContain("query: what is a refund?");
  });

  it("422s on an unknown export format and 404s for a foreign testset", async () => {
    const pid = await createProject("export422-proj");
    const ts = (await (
      await SELF.fetch(`${BASE}/projects/${pid}/testsets`, {
        method: "POST",
        body: JSON.stringify({ name: "t", case_ids: [] }),
      })
    ).json()) as { id: string };
    const bad = await SELF.fetch(`${BASE}/projects/${pid}/testsets/${ts.id}/exports?format=xml`, { method: "POST" });
    expect(bad.status).toBe(422);
    const other = await createProject("other-proj");
    const foreign = await SELF.fetch(`${BASE}/projects/${other}/testsets/${ts.id}/exports`, { method: "POST" });
    expect(foreign.status).toBe(404);
  });
});

// ---- demo project + 429 cap ----

d("demo project", () => {
  it("creates the demo project through the upload storage contract + queues anonymize", async () => {
    const res = await SELF.fetch(`${BASE}/demo-project`, { method: "POST" });
    expect(res.status).toBe(201);
    const body = (await res.json()) as {
      id: string;
      name: string;
      jobs: { anonymize: string; analyze: null };
      next: { analyze_after: string };
    };
    expect(body.name).toBe("Demo project");
    expect(body.jobs.analyze).toBeNull();
    expect(body.next).toEqual({ analyze_after: "anonymize" });
    const n = await testEnv.DB.prepare("SELECT COUNT(*) AS n FROM seed_records WHERE project_id = ?")
      .bind(body.id)
      .first<{ n: number }>();
    expect(n?.n).toBe(20);
    const job = await testEnv.DB.prepare("SELECT status, type FROM jobs WHERE id = ?")
      .bind(body.jobs.anonymize)
      .first<{ status: string; type: string }>();
    expect(job).toMatchObject({ status: "queued", type: "anonymize" });
    const raw = await testEnv.DB.prepare("SELECT raw_text_enc FROM seed_records WHERE project_id = ? LIMIT 1")
      .bind(body.id)
      .first<{ raw_text_enc: string }>();
    expect(raw?.raw_text_enc).not.toContain("my order 12345"); // encrypted at rest
  });

  it("429s once more than 20 Demo* projects exist (spam damper)", async () => {
    for (let i = 0; i < 21; i++) {
      await testEnv.DB.prepare("INSERT INTO projects (id, name) VALUES (?, ?)").bind(`proj_d${i}`, `Demo ${i}`).run();
    }
    const res = await SELF.fetch(`${BASE}/demo-project`, { method: "POST" });
    expect(res.status).toBe(429);
    expect(((await res.json()) as { detail: string }).detail).toContain("demo project cap reached");
  });
});

// ---- Cloudflare Access gate ----

d("access gate", () => {
  it("dev mode: requests pass through when CF_ACCESS_TEAM is unset", async () => {
    const res = await SELF.fetch(`${BASE}/projects`);
    expect(res.status).toBe(200);
  });

  function fakeContext(headerValue?: string, team?: string, aud?: string) {
    return {
      env: { CF_ACCESS_TEAM: team, CF_ACCESS_AUD: aud },
      req: { header: (_n: string) => headerValue },
    };
  }

  it("enabled mode: 401 without the header, ok with a valid token", async () => {
    const kp = (await crypto.subtle.generateKey({ name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" }, true, ["sign", "verify"])) as CryptoKeyPair;
    const publicJwk = (await crypto.subtle.exportKey("jwk", kp.publicKey)) as unknown as Record<string, unknown>;
    const jwk = { ...publicJwk, kid: "kid1", alg: "RS256" };
    resetJwksCacheForTests();
    testHooks.fetchImpl = (async () => ({ ok: true, json: async () => ({ keys: [jwk] }) })) as unknown as typeof fetch;

    const signToken = async (aud: string, kid = "kid1"): Promise<string> => {
      const b64 = (o: unknown) => btoa(JSON.stringify(o)).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "");
      const head = b64({ alg: "RS256", kid });
      const payload = b64({ aud, exp: Math.floor(Date.now() / 1000) + 300 });
      const sig = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", kp.privateKey, new TextEncoder().encode(`${head}.${payload}`));
      return `${head}.${payload}.${btoa(String.fromCharCode(...new Uint8Array(sig))).replaceAll("+", "-").replaceAll("/", "_").replaceAll("=", "")}`;
    };

    // no header -> reason
    expect(await verifyAccess(fakeContext(undefined, "team.example.cloudflareaccess.com", "aud1"))).toBe(
      "missing Cf-Access-Jwt-Assertion header"
    );
    // valid token -> null
    const token = await signToken("aud1");
    expect(await verifyAccess(fakeContext(token, "team.example.cloudflareaccess.com", "aud1"))).toBeNull();
    // AUD mismatch -> reason
    expect(await verifyAccess(fakeContext(await signToken("other"), "team.example.cloudflareaccess.com", "aud1"))).toBe(
      "token AUD mismatch"
    );
    // wrong kid -> reason
    expect(await verifyAccess(fakeContext(await signToken("aud1", "kidX"), "team.example.cloudflareaccess.com", "aud1"))).toBe(
      "unknown token key id (kid)"
    );
  });
});
