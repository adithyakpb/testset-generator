// Port of the response-specs section of backend/app/routers.py, including the
// save-time lint from backend/app/core/spec_compiler.validate_spec.

import { Hono } from "hono";
import { first, all, run, fromJson, id } from "../db";
import { readJson, validateBody, validationDetail, type AppEnv } from "./util";

export const specs = new Hono<AppEnv>();

/** Save-time lint (port of spec_compiler.validate_spec): returns (errors, warnings). */
export function validateSpec(doc: Record<string, unknown>): [string[], string[]] {
  const errors: string[] = [];
  const warnings: string[] = [];
  const mi = (doc["must_include"] as unknown[] | undefined) ?? [];
  const mni = (doc["must_not_include"] as unknown[] | undefined) ?? [];
  if (mi.some((f) => !String(f).trim())) errors.push("must_include contains an empty value");
  const inc = new Set(mi.map((f) => String(f).trim().toLowerCase()));
  for (const x of mni) {
    const v = typeof x === "object" && x !== null ? (x as Record<string, unknown>)["phrase"] : x;
    if (v && String(v).trim().toLowerCase() && inc.has(String(v).trim().toLowerCase())) {
      errors.push(`phrase also in must_include: ${v}`);
    }
  }
  for (const f of mi) {
    if (String(f).length > 200) warnings.push("very long must_include item — likely a paragraph, not a fact");
  }
  // duplicate facts (§6.3 warning; mirrors the frontend lint)
  const seen = new Set<string>();
  const dupes: string[] = [];
  for (const f of mi) {
    const key = String(f).trim().toLowerCase();
    if (seen.has(key) && !dupes.includes(key)) dupes.push(key);
    seen.add(key);
  }
  for (const d of dupes) warnings.push(`duplicate must_include fact: ${d}`);
  // golden examples must not violate their own spec (§6.3 warning)
  for (const ex of (doc["examples"] as unknown[] | undefined) ?? []) {
    if (typeof ex !== "object" || ex === null) continue;
    const e = ex as Record<string, unknown>;
    const exId = (e["id"] as string) || "example";
    const resp = String(e["ideal_response"] ?? "").toLowerCase();
    for (const f of mi) {
      const fact = String(f).trim();
      if (fact && !resp.includes(fact.toLowerCase()))
        warnings.push(`example ${exId}: ideal_response missing must_include fact: ${fact}`);
    }
    for (const x of mni) {
      const v = typeof x === "object" && x !== null ? (x as Record<string, unknown>)["phrase"] : x;
      if (v && resp.includes(String(v).toLowerCase()))
        warnings.push(`example ${exId}: ideal_response contains must_not_include phrase: ${v}`);
    }
  }
  const toneRaw = doc["tone"];
  const tone =
    typeof toneRaw === "object" && toneRaw !== null
      ? String((toneRaw as Record<string, unknown>)["description"] ?? "")
      : String(toneRaw ?? "");
  if (["good", "nice", "great"].includes(tone.trim().toLowerCase()))
    warnings.push('vague tone description ("good"/"nice")');
  return [errors, warnings];
}

specs.get("/projects/:pid/response-specs", async (c) => {
  const rows = await all(
    c.env.DB,
    "SELECT id, name, version, is_active, doc FROM response_specs WHERE project_id = ?",
    c.req.param("pid")
  );
  return c.json(
    rows.map((r) => ({
      id: r.id,
      name: r.name,
      version: r.version,
      is_active: Boolean(r.is_active),
      doc: fromJson(r.doc, {}),
    }))
  );
});

specs.post("/projects/:pid/response-specs", async (c) => {
  const pid = c.req.param("pid");
  const parsed = validateBody(await readJson(c), { name: "str", doc: "dict" });
  if (!parsed.ok) return validationDetail(c, parsed.errors);
  const name = typeof parsed.value.name === "string" ? parsed.value.name : "default";
  const doc = parsed.value.doc as Record<string, unknown>;
  if (doc === undefined) return validationDetail(c, [{ path: "doc", msg: "Field required" }]);
  const [errors, warnings] = validateSpec(doc);
  if (errors.length) return c.json({ detail: { errors, warnings } }, 422);
  const last = await first(
    c.env.DB,
    "SELECT id, version FROM response_specs WHERE project_id = ? ORDER BY version DESC LIMIT 1",
    pid
  );
  if (last) await run(c.env.DB, "UPDATE response_specs SET is_active = 0 WHERE id = ?", last.id); // versions on save: deactivate old
  const specId = id("spec");
  const version = last ? Number(last.version) + 1 : 1;
  await run(
    c.env.DB,
    "INSERT INTO response_specs (id, project_id, name, version, doc, is_active) VALUES (?, ?, ?, ?, ?, 1)",
    specId,
    pid,
    name,
    version,
    JSON.stringify(doc)
  );
  return c.json({ id: specId, version, warnings }, 201);
});
