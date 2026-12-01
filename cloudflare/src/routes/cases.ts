// Port of the test-cases (+review) section of backend/app/routers.py.

import { Hono } from "hono";
import { first, all, run, fromJson } from "../db";
import { notFound, readJson, validateBody, validationDetail, type AppEnv } from "./util";

export const cases = new Hono<AppEnv>();

interface Turn {
  role?: string;
  text?: string;
}

function caseOut(row: Record<string, unknown>, intentLabel: string | null = null): Record<string, unknown> {
  return {
    id: row.id,
    kind: row.kind,
    intent_cluster_id: row.intent_cluster_id,
    intent: intentLabel,
    persona: fromJson(row.persona, {}),
    cmd: row.cmd,
    turns: fromJson<Turn[]>(row.turns, []),
    expected: fromJson(row.expected, {}),
    transform_trace: fromJson(row.transform_trace, []),
    review_state: row.review_state,
    provenance: fromJson(row.provenance, {}),
  };
}

async function intentLabels(c: { env: { DB: D1Database } }, pid: string): Promise<Map<string, string>> {
  const rows = await all(c.env.DB, "SELECT id, label FROM intent_clusters WHERE project_id = ?", pid);
  return new Map(rows.map((r) => [r.id as string, r.label as string]));
}

cases.get("/projects/:pid/test-cases", async (c) => {
  const pid = c.req.param("pid");
  const reviewState = c.req.query("review_state");
  const rows = reviewState
    ? await all(c.env.DB, "SELECT * FROM test_cases WHERE project_id = ? AND review_state = ?", pid, reviewState)
    : await all(c.env.DB, "SELECT * FROM test_cases WHERE project_id = ?", pid);
  const labels = await intentLabels(c, pid);
  return c.json(rows.map((r) => caseOut(r, labels.get(r.intent_cluster_id as string) ?? null)));
});

cases.get("/projects/:pid/test-cases/:cid", async (c) => {
  const row = await first(c.env.DB, "SELECT * FROM test_cases WHERE id = ?", c.req.param("cid"));
  if (!row || row.project_id !== c.req.param("pid")) return notFound(c);
  let label: string | null = null;
  if (row.intent_cluster_id) {
    const cluster = await first(c.env.DB, "SELECT label FROM intent_clusters WHERE id = ?", row.intent_cluster_id);
    label = cluster ? (cluster.label as string) : null;
  }
  return c.json(caseOut(row, label));
});

/** Pragmatic ReviewIn port: decision approve|reject|edit; edits shape-checked. */
function validateReviewIn(body: Record<string, unknown> | null): Record<string, unknown> | null {
  if (body === null) return null;
  if (typeof body["decision"] !== "string") return null;
  if ("edits" in body && body["edits"] !== null) {
    const e = body["edits"];
    if (typeof e !== "object" || Array.isArray(e)) return null;
    const edits = e as Record<string, unknown>;
    if ("expected_response" in edits && edits["expected_response"] !== null && typeof edits["expected_response"] !== "string") return null;
    if ("user_turns" in edits && edits["user_turns"] !== null) {
      if (!Array.isArray(edits["user_turns"])) return null;
      for (const u of edits["user_turns"] as unknown[]) {
        if (typeof u !== "object" || u === null) return null;
        const t = u as Record<string, unknown>;
        if (!Number.isInteger(t["turn"]) || (t["turn"] as number) < 1 || typeof t["text"] !== "string") return null;
      }
    }
  }
  if ("reason" in body && body["reason"] !== null && typeof body["reason"] !== "string") return null;
  return body;
}

cases.post("/projects/:pid/test-cases/:cid/review", async (c) => {
  const pid = c.req.param("pid");
  const cid = c.req.param("cid");
  const row = await first(c.env.DB, "SELECT * FROM test_cases WHERE id = ?", cid);
  if (!row || row.project_id !== pid) return notFound(c);
  const body = validateReviewIn(await readJson(c));
  if (!body) return validationDetail(c, [{ path: "decision", msg: "Input should be a valid dictionary or string" }]);
  const decision = body["decision"] as string;
  const expected = fromJson<Record<string, unknown>>(row.expected, {});
  const turns = fromJson<Turn[]>(row.turns, []);
  let reviewState = row.review_state as string;
  if (decision === "approve") reviewState = "approved";
  else if (decision === "reject") reviewState = "rejected";
  else if (decision === "edit") {
    reviewState = "human_revised";
    const edits = body["edits"] as Record<string, unknown> | undefined;
    if (edits) {
      if (typeof edits["expected_response"] === "string") expected["response"] = edits["expected_response"];
      const userTurns = edits["user_turns"] as Record<string, unknown>[] | undefined;
      if (userTurns) {
        for (const u of userTurns) {
          const idx = (u["turn"] as number) - 1;
          if (idx >= 0 && idx < turns.length) turns[idx]["text"] = u["text"] as string;
        }
      }
    }
  } else {
    return detail422(c);
  }
  const provenance = fromJson<Record<string, unknown>>(row.provenance, {});
  provenance["review_reason"] = body["reason"] ?? null;
  await run(
    c.env.DB,
    "UPDATE test_cases SET review_state = ?, expected = ?, turns = ?, provenance = ? WHERE id = ?",
    reviewState,
    JSON.stringify(expected),
    JSON.stringify(turns),
    JSON.stringify(provenance),
    cid
  );
  const updated = await first(c.env.DB, "SELECT * FROM test_cases WHERE id = ?", cid);
  return c.json(caseOut(updated!, null));
});

function detail422(c: { json: (o: unknown, s: number) => Response }): Response {
  return c.json({ detail: "decision must be approve|reject|edit" }, 422);
}
