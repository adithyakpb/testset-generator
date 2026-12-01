// Port of the generation-jobs + jobs/{id} section of backend/app/routers.py.
// BYOK keys are persisted ONLY encrypted (jobs.config.llm.api_key_enc).

import { Hono } from "hono";
import { encrypt } from "../crypto";
import { first, fromJson } from "../db";
import { notFound, readJson, validationDetail, enqueueJob, type AppEnv } from "./util";
import { guardAnonymized } from "./seeds";
import { resolveEffective, type ValidationIssue } from "../settings";

export const generation = new Hono<AppEnv>();

const GEN_KEYS = ["mode", "count", "messiness", "cmd", "register", "intent_ids", "use_llm", "variant_mode", "seed", "llm"] as const;

/** Pragmatic GenJobIn port: extra="forbid", mode pinned to single_turn,
 * llm.api_key min_length 20 with extra-forbid shape. */
function validateGenJobIn(
  body: Record<string, unknown> | null
): { ok: true; value: Record<string, unknown> } | { ok: false; errors: ValidationIssue[] } {
  const errors: ValidationIssue[] = [];
  if (body === null) return { ok: false, errors: [{ path: "", msg: "Input should be a valid dictionary" }] };
  for (const k of Object.keys(body)) {
    if (!GEN_KEYS.includes(k as (typeof GEN_KEYS)[number]))
      errors.push({ path: k, msg: "Extra inputs are not permitted" });
  }
  const mode = body["mode"] ?? "single_turn";
  if (mode !== "single_turn") {
    errors.push({
      path: "mode",
      msg: "Value error, multi_turn is deferred to the roadmap (v1 #1) — only 'single_turn' is supported",
    });
  }
  if ("count" in body && body["count"] !== null && !Number.isInteger(body["count"]))
    errors.push({ path: "count", msg: "Input should be a valid integer" });
  if ("messiness" in body && body["messiness"] !== null && !["mild", "moderate", "heavy"].includes(String(body["messiness"])))
    errors.push({ path: "messiness", msg: "Input should be 'mild', 'moderate' or 'heavy'" });
  if ("cmd" in body && body["cmd"] !== null && typeof body["cmd"] !== "number")
    errors.push({ path: "cmd", msg: "Input should be a valid number" });
  if ("use_llm" in body && body["use_llm"] !== null && typeof body["use_llm"] !== "boolean")
    errors.push({ path: "use_llm", msg: "Input should be a valid boolean" });
  if ("variant_mode" in body && body["variant_mode"] !== null &&
      !["paraphrase", "edge_case", "negative"].includes(String(body["variant_mode"])))
    errors.push({ path: "variant_mode", msg: "Input should be 'paraphrase', 'edge_case' or 'negative'" });
  if ("seed" in body && !Number.isInteger(body["seed"]))
    errors.push({ path: "seed", msg: "Input should be a valid integer" });
  if ("register" in body && body["register"] !== null && typeof body["register"] !== "string")
    errors.push({ path: "register", msg: "Input should be a valid string" });
  if ("intent_ids" in body && body["intent_ids"] !== null &&
      (!Array.isArray(body["intent_ids"]) || (body["intent_ids"] as unknown[]).some((x) => typeof x !== "string")))
    errors.push({ path: "intent_ids", msg: "Input should be a valid list of strings" });
  const llm = body["llm"];
  if (llm !== null && llm !== undefined) {
    if (typeof llm !== "object" || Array.isArray(llm)) {
      errors.push({ path: "llm", msg: "Input should be a valid dictionary" });
    } else {
      const l = llm as Record<string, unknown>;
      for (const k of Object.keys(l)) {
        if (k !== "api_key" && k !== "model") errors.push({ path: `llm.${k}`, msg: "Extra inputs are not permitted" });
      }
      if (typeof l["api_key"] !== "string" || l["api_key"].length < 20) {
        errors.push({ path: "llm.api_key", msg: "String should have at least 20 characters" });
      }
      if ("model" in l && l["model"] !== null && typeof l["model"] !== "string")
        errors.push({ path: "llm.model", msg: "Input should be a valid string" });
    }
  }
  if (errors.length) return { ok: false, errors };
  return { ok: true, value: body };
}

generation.post("/projects/:pid/generation-jobs", async (c) => {
  const pid = c.req.param("pid");
  const project = await first(c.env.DB, "SELECT id, settings FROM projects WHERE id = ?", pid);
  if (!project) return notFound(c, "project not found");
  const parsed = validateGenJobIn(await readJson(c));
  if (!parsed.ok) return validationDetail(c, parsed.errors);
  const body = parsed.value;

  const cfg: Record<string, unknown> = { mode: body["mode"] ?? "single_turn" };
  for (const key of ["count", "messiness", "cmd", "register", "intent_ids", "use_llm", "variant_mode"]) {
    const v = body[key];
    if (v !== null && v !== undefined) cfg[key] = v; // only explicit job-level keys go in
  }
  const llm = body["llm"] as Record<string, unknown> | undefined;
  if (llm) {
    // BYOK: the plaintext key dies with this request — only the encrypted
    // token is stored; llm_mode="byok" makes the path visible from accept time.
    cfg["llm"] = { api_key_enc: await encrypt(c.env, llm["api_key"] as string), model: llm["model"] ?? null };
    cfg["llm_mode"] = "byok";
  }
  // §8.4: validate the effective job config NOW — 422 with field paths
  const eff = resolveEffective(fromJson(project.settings, {}), cfg);
  if (!eff.ok) return validationDetail(c, eff.errors);
  // §8.1 structural ordering: generation requires the anonymize stage
  const guard = await guardAnonymized(c, pid, "generate");
  if (guard) return guard;
  const job = await enqueueJob(c, "generate", pid, cfg, (body["seed"] as number) ?? 42);
  return c.json({ id: job.id, job_id: job.id, status: job.status }, 202);
});

generation.get("/jobs/:job_id", async (c) => {
  // Job row plus `usage` — the §8.2 rolled-up gateway totals (pinned UI
  // contract: exact keys prompt_tokens/completion_tokens/llm_calls).
  const j = await first(c.env.DB, "SELECT * FROM jobs WHERE id = ?", c.req.param("job_id"));
  if (!j) return notFound(c);
  const config = fromJson<Record<string, unknown>>(j.config, {});
  return c.json({
    id: j.id,
    type: j.type,
    status: j.status,
    progress: { done: j.progress_done, total: j.progress_total },
    error: j.error,
    llm_mode: config["llm_mode"] ?? null,
    usage: {
      prompt_tokens: j.prompt_tokens ?? 0,
      completion_tokens: j.completion_tokens ?? 0,
      llm_calls: j.llm_calls ?? 0,
    },
  });
});
