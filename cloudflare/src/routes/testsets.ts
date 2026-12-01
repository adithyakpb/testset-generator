// Port of the testsets + exports section of backend/app/routers.py.
// Exports build {filename, content, media_type} in memory exactly like the
// Python route (jsonl/csv here, deepeval/promptfoo via src/export).

import { Hono } from "hono";
import { first, all, run, fromJson, id } from "../db";
import { notFound, readJson, validateBody, validationDetail, type AppEnv } from "./util";
import { exportCases } from "../export";
import { csvWriteRow } from "../ingest";

export const testsets = new Hono<AppEnv>();

function caseOut(row: Record<string, unknown>, intentLabel: string | null = null): Record<string, unknown> {
  return {
    id: row.id,
    kind: row.kind,
    intent_cluster_id: row.intent_cluster_id,
    intent: intentLabel,
    persona: fromJson(row.persona, {}),
    cmd: row.cmd,
    turns: fromJson<Record<string, unknown>[]>(row.turns, []),
    expected: fromJson(row.expected, {}),
    transform_trace: fromJson(row.transform_trace, []),
    review_state: row.review_state,
    provenance: fromJson(row.provenance, {}),
  };
}

testsets.post("/projects/:pid/testsets", async (c) => {
  const pid = c.req.param("pid");
  const parsed = validateBody(await readJson(c), { name: "str", description: "str", case_ids: "str_list" });
  if (!parsed.ok) return validationDetail(c, parsed.errors);
  const body = parsed.value;
  if (typeof body["name"] !== "string") return validationDetail(c, [{ path: "name", msg: "Field required" }]);
  const name = body["name"] as string;
  const description = typeof body["description"] === "string" ? body["description"] : "";
  const caseIds = Array.isArray(body["case_ids"]) ? (body["case_ids"] as string[]) : [];
  const tid = id("ts");
  await run(
    c.env.DB,
    "INSERT INTO testsets (id, project_id, name, description, case_ids) VALUES (?, ?, ?, ?, ?)",
    tid,
    pid,
    name,
    description,
    JSON.stringify(caseIds)
  );
  return c.json({ id: tid, name, case_count: caseIds.length }, 201);
});

testsets.get("/projects/:pid/testsets", async (c) => {
  const rows = await all(
    c.env.DB,
    "SELECT id, name, description, case_ids FROM testsets WHERE project_id = ?",
    c.req.param("pid")
  );
  return c.json(
    rows.map((r) => ({
      id: r.id,
      name: r.name,
      description: r.description,
      case_ids: fromJson<string[]>(r.case_ids, []),
    }))
  );
});

testsets.post("/projects/:pid/testsets/:tid/exports", async (c) => {
  const pid = c.req.param("pid");
  const tid = c.req.param("tid");
  const format = c.req.query("format") ?? "jsonl";
  const t = await first(c.env.DB, "SELECT * FROM testsets WHERE id = ?", tid);
  if (!t || t.project_id !== pid) return notFound(c);
  const caseIds = fromJson<string[]>(t.case_ids, []);
  const rows: (Record<string, unknown> | null)[] = [];
  for (const cid of caseIds) rows.push(await first(c.env.DB, "SELECT * FROM test_cases WHERE id = ?", cid));
  const cases = rows.filter((r): r is Record<string, unknown> => r !== null);

  if (format === "jsonl") {
    const lines = cases.map((row) => JSON.stringify({ ...caseOut(row), project_id: row.project_id }));
    return c.json({ filename: `${t.name}.jsonl`, content: lines.join("\n"), media_type: "application/jsonl" });
  }
  if (format === "csv") {
    const lines = [csvWriteRow(["id", "user_text", "expected_response", "review_state", "cmd", "intent"])];
    for (const row of cases) {
      const turns = fromJson<Record<string, unknown>[]>(row.turns, []);
      lines.push(
        csvWriteRow([
          row.id,
          turns[0]?.["text"] ?? "",
          (fromJson(row.expected, {}) as Record<string, unknown>)["response"] ?? "",
          row.review_state,
          row.cmd,
          row.intent_cluster_id,
        ])
      );
    }
    return c.json({ filename: `${t.name}.csv`, content: lines.join("\n"), media_type: "text/csv" });
  }
  if (format === "deepeval" || format === "promptfoo") {
    // §8.5 Exporter registry
    const clusterRows = await all(c.env.DB, "SELECT id, label FROM intent_clusters WHERE project_id = ?", pid);
    const labels = new Map(clusterRows.map((r) => [r.id as string, r.label as string]));
    const { filename, content, media_type } = exportCases(
      cases.map((row) => caseOut(row, labels.get(row.intent_cluster_id as string) ?? null)),
      t.name as string,
      format
    );
    return c.json({ filename, content, media_type });
  }
  return c.json({ detail: "format must be jsonl|csv|deepeval|promptfoo" }, 422);
});
