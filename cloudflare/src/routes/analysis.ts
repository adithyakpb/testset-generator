// Port of the lexicon / intents / register section of backend/app/routers.py.

import { Hono } from "hono";
import { first, all, run, fromJson } from "../db";
import { notFound, readJson, validateBody, validationDetail, enqueueJob, type AppEnv } from "./util";
import { guardAnonymized } from "./seeds";

export const analysis = new Hono<AppEnv>();

analysis.get("/projects/:pid/lexicon", async (c) => {
  const rows = await all(
    c.env.DB,
    "SELECT id, term, freq, variants, typo_forms FROM lexicon_terms WHERE project_id = ?",
    c.req.param("pid")
  );
  return c.json(
    rows.map((r) => ({
      id: r.id,
      term: r.term,
      freq: r.freq,
      variants: fromJson(r.variants, []),
      typo_forms: fromJson(r.typo_forms, []),
    }))
  );
});

analysis.post("/projects/:pid/lexicon", async (c) => {
  const pid = c.req.param("pid");
  const guard = await guardAnonymized(c, pid, "analyze"); // §8.1 stage ordering
  if (guard) return guard;
  const job = await enqueueJob(c, "analyze", pid, {}, null);
  return c.json({ id: job.id, status: job.status });
});

analysis.get("/projects/:pid/intents", async (c) => {
  const rows = await all(
    c.env.DB,
    "SELECT id, label, size, top_terms, exemplar_ids FROM intent_clusters WHERE project_id = ?",
    c.req.param("pid")
  );
  return c.json(
    rows.map((r) => ({
      id: r.id,
      label: r.label,
      size: r.size,
      top_terms: fromJson(r.top_terms, []),
      exemplar_ids: fromJson(r.exemplar_ids, []),
    }))
  );
});

analysis.patch("/projects/:pid/intents/:iid", async (c) => {
  const { pid, iid } = c.req.param();
  const row = await first(c.env.DB, "SELECT id, project_id, label, size, top_terms, exemplar_ids FROM intent_clusters WHERE id = ?", iid);
  if (!row || row.project_id !== pid) return notFound(c, "intent not found");
  const parsed = validateBody(await readJson(c), { label: "str" });
  if (!parsed.ok) return validationDetail(c, parsed.errors);
  if (typeof parsed.value.label !== "string")
    return validationDetail(c, [{ path: "label", msg: "Field required" }]);
  await run(c.env.DB, "UPDATE intent_clusters SET label = ? WHERE id = ?", parsed.value.label, iid);
  // the next analyze job rebuilds clusters from data and resets labels
  return c.json({
    id: iid,
    label: parsed.value.label,
    size: row.size,
    top_terms: fromJson(row.top_terms, []),
    exemplar_ids: fromJson(row.exemplar_ids, []),
  });
});

analysis.get("/projects/:pid/register", async (c) => {
  const rp = await first(c.env.DB, "SELECT stats FROM register_profile WHERE project_id = ?", c.req.param("pid"));
  return c.json(rp ? fromJson(rp.stats, {}) : {});
});
