// Shared helpers for the /api/v1 route modules (FastAPI-parity responses).

import type { Context } from "hono";
import type { Env } from "../env";
import type { ValidationIssue } from "../settings";
import { id } from "../db";

export type AppEnv = { Bindings: Env };
export type AppCtx = Context<AppEnv>;

export function notFound(c: AppCtx, detail = "Not Found"): Response {
  return c.json({ detail }, 404);
}

export function detail(c: AppCtx, status: 400 | 401 | 404 | 409 | 413 | 422 | 429 | 500, detail: string): Response {
  return c.json({ detail }, status);
}

/** §8.4: validation errors include field paths. */
export function validationDetail(c: AppCtx, errors: ValidationIssue[]): Response {
  return c.json({ detail: { errors } }, 422);
}

/** Parse a JSON body; null on malformed/absent. */
export async function readJson(c: AppCtx): Promise<Record<string, unknown> | null> {
  try {
    const body = await c.req.json();
    return typeof body === "object" && body !== null && !Array.isArray(body)
      ? (body as Record<string, unknown>)
      : null;
  } catch {
    return null;
  }
}

/** Pragmatic pydantic `extra="forbid"` + required/typed-field check for small
 * request models. Returns the list of 422 issues (empty = accepted). */
export function validateBody(
  body: Record<string, unknown> | null,
  spec: Record<string, "str" | "dict" | "str_list" | "any">
): { ok: true; value: Record<string, unknown> } | { ok: false; errors: ValidationIssue[] } {
  const errors: ValidationIssue[] = [];
  if (body === null) {
    return { ok: false, errors: [{ path: "", msg: "Input should be a valid dictionary" }] };
  }
  for (const [k, v] of Object.entries(body)) {
    if (!(k in spec)) errors.push({ path: k, msg: "Extra inputs are not permitted" });
  }
  for (const [k, t] of Object.entries(spec)) {
    if (!(k in body)) continue; // required-ness checked by callers where it matters
    const v = body[k];
    if (t === "str" && typeof v !== "string") errors.push({ path: k, msg: "Input should be a valid string" });
    else if (t === "dict" && (typeof v !== "object" || v === null || Array.isArray(v)))
      errors.push({ path: k, msg: "Input should be a valid dictionary" });
    else if (t === "str_list" && (!Array.isArray(v) || v.some((x) => typeof x !== "string")))
      errors.push({ path: k, msg: "Input should be a valid list of strings" });
  }
  if (errors.length) return { ok: false, errors };
  return { ok: true, value: body };
}

export async function countWhere(db: D1Database, sql: string, ...params: unknown[]): Promise<number> {
  const row = await db.prepare(sql).bind(...params).first<{ n: number }>();
  return Number(row?.n ?? 0);
}

/** Insert a queued `jobs` row and create the Workflow instance that runs it.
 * The DB row is the source of truth: if the Workflow binding is unavailable
 * (tests/dev) the enqueue still succeeds. */
export async function enqueueJob(
  c: AppCtx,
  jtype: string,
  pid: string,
  config: Record<string, unknown>,
  seed: number | null
): Promise<{ id: string; status: string }> {
  const jobId = id("job");
  await c.env.DB.prepare(
    "INSERT INTO jobs (id, project_id, type, config, seed, status) VALUES (?, ?, ?, ?, ?, 'queued')"
  )
    .bind(jobId, pid, jtype, JSON.stringify(config), seed)
    .run();
  if (c.env.WORKFLOW) {
    try {
      await c.env.WORKFLOW.create({
        id: jobId,
        // Must match JobParams in workflow.ts (snake_case).
        params: { job_id: jobId, project_id: pid, type: jtype, config, seed: seed ?? undefined },
      });
    } catch (e) {
      console.error(`workflow create failed for job ${jobId}`, e);
    }
  }
  return { id: jobId, status: "queued" };
}
