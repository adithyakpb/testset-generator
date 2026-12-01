// Port of the projects + demo-project section of backend/app/routers.py.

import { Hono } from "hono";
import { encrypt } from "../crypto";
import { id, first, all, run, fromJson } from "../db";
import { resolve, migrateLegacy, deepMerge, type ValidationIssue } from "../settings";
import { notFound, readJson, validateBody, validationDetail, countWhere, enqueueJob, type AppEnv } from "./util";

export const projects = new Hono<AppEnv>();

// ---- one-click demo project data (port of core/demo.py) ----

const DEMO_TEXTS = [
  "my order 12345 has not arrived yet, it has been 10 days. please help",
  "kya main 40 din baad return kar sakta hoon? order was a kurta",
  "Hi, I received a wrong item in order 98765. I ordered shoes but got sandals",
  "refund kab tak aayega? I returned the phone cover last week",
  "My name is Riya and my email is riya@gmail.com, please update my phone number to +919812345670",
  "the delivery guy did not call me, package showing out for delivery since 3 days",
  "I want to cancel order 55555 and get a refund to my card",
  "payment deduct ho gaya but order confirm nahi hua, bahut dikkat ho rahi hai",
  "do you have this t-shirt in XL size? want to exchange",
  "courier ne bola parcel street pe rakh diya but mujhe kuch nahi mila",
  "invoice chahiye order 71234 ke liye, GST number add karna hai",
  "product quality is very bad, fabric tore after one wash, want refund",
  "can I change delivery address after shipping? order is in transit",
  "app se coupon apply nahi ho raha hai, discount code INVALID dikha raha hai",
  "when will my sofa cover be back in stock? out of stock since long",
  "return window khatam ho gaya but item damaged aaya tha, kya kar sakte hain?",
  "track order 45678 - tracking link not working, showing error",
  "mera refund 15 din se pending hai, bank me credit nahi hua abhi tak",
  "exchange ke liye pickup kab aayega? Yaar jaldi batao please",
  "I was charged twice for the same order, please refund extra payment",
];

const DEMO_SPEC: Record<string, unknown> = {
  schema_version: 1,
  spec_id: "ecommerce-support-bot",
  version: 1,
  tone: {
    preset: "friendly-professional",
    description: "Warm, patient, never robotic. Use 'aap' for Hindi words.",
    banned_styles: ["sarcastic", "condescending"],
  },
  structure: { flow: ["acknowledge", "answer", "next_step"], max_sentences: 5 },
  must_include: [
    "return window is 30 days from delivery",
    "refund goes to original payment method within 5-7 business days",
  ],
  must_not_include: ["giving legal advice about consumer court", { phrase: "as an AI" }, { phrase: "I don't know" }],
  format: { output: "plain", max_length_chars: 800 },
  refusal_policy: {
    behavior: "redirect-to-human",
    trigger_hints: ["consumer court", "sue"],
    message: "I'm not able to help with that, but I can connect you to our team.",
  },
  examples: [
    {
      id: "EX-1",
      intent: "return_policy",
      user: "kya main 40 din baad return kar sakta hoon?",
      ideal_response:
        "I understand the concern. Our return window is 30 days from delivery, so this order is not eligible. However, if the item is damaged, warranty claims are still open — would you like me to check?",
      why: "Polite refusal beyond window + cites exact policy + offers alternative.",
    },
  ],
  intent_overrides: [],
};

const DEMO_PROJECT_NAME = "Demo project";

// ---- routes ----

projects.get("/projects", async (c) => {
  const rows = await all(c.env.DB, "SELECT id, name, settings FROM projects");
  return c.json(rows.map((r) => ({ id: r.id, name: r.name, settings: fromJson(r.settings, {}) })));
});

projects.post("/projects", async (c) => {
  const parsed = validateBody(await readJson(c), { name: "str", settings: "dict" });
  if (!parsed.ok) return validationDetail(c, parsed.errors);
  if (typeof parsed.value.name !== "string")
    return validationDetail(c, [{ path: "name", msg: "Field required" }]);
  const settings = (parsed.value.settings ?? {}) as Record<string, unknown>;
  // §8.6: settings validated on write; unknown keys rejected
  const r = resolve(settings);
  if (!r.ok) return validationDetail(c, r.errors);
  const pid = id("proj");
  await run(
    c.env.DB,
    "INSERT INTO projects (id, name, settings) VALUES (?, ?, ?)",
    pid,
    parsed.value.name,
    JSON.stringify(migrateLegacy(settings))
  );
  return c.json({ id: pid, name: parsed.value.name }, 201);
});

projects.get("/projects/:pid/settings", async (c) => {
  const pid = c.req.param("pid");
  const p = await first(c.env.DB, "SELECT id, settings FROM projects WHERE id = ?", pid);
  if (!p) return notFound(c, "project not found");
  const stored = fromJson<Record<string, unknown>>(p.settings, {});
  const r = resolve(stored);
  if (!r.ok) return validationDetail(c, r.errors);
  return c.json({ project_id: pid, settings: stored, resolved: r.value });
});

projects.put("/projects/:pid/settings", async (c) => {
  const pid = c.req.param("pid");
  const p = await first(c.env.DB, "SELECT id, settings FROM projects WHERE id = ?", pid);
  if (!p) return notFound(c, "project not found");
  const body = await readJson(c);
  if (body === null) return validationDetail(c, [{ path: "", msg: "Input should be a valid dictionary" }]);
  // Partial settings update: deep-merge the patch per group over the stored
  // settings, validate the RESULT (§8.6), persist the merged document.
  const merged = deepMerge(migrateLegacy(fromJson(p.settings, {})), migrateLegacy(body));
  const r = resolve(merged);
  if (!r.ok) return validationDetail(c, r.errors);
  await run(c.env.DB, "UPDATE projects SET settings = ? WHERE id = ?", JSON.stringify(merged), pid);
  return c.json({ project_id: pid, settings: merged, resolved: r.value });
});

projects.get("/projects/:pid", async (c) => {
  const p = await first(c.env.DB, "SELECT id, name, settings FROM projects WHERE id = ?", c.req.param("pid"));
  if (!p) return notFound(c);
  return c.json({ id: p.id, name: p.name, settings: fromJson(p.settings, {}) });
});

// ---- one-click demo project ----

const DEMO_CAP = 20; // spam damper — a cap, not security

projects.post("/demo-project", async (c) => {
  // optional body: only the display name
  let name = DEMO_PROJECT_NAME;
  const body = await readJson(c);
  if (body) {
    const parsed = validateBody(body, { name: "str" });
    if (!parsed.ok) return validationDetail(c, parsed.errors);
    if (typeof parsed.value.name === "string") name = parsed.value.name;
  }
  const n = await countWhere(c.env.DB, "SELECT COUNT(*) AS n FROM projects WHERE name LIKE 'Demo%'");
  if (n > DEMO_CAP) {
    return c.json(
      {
        detail: `demo project cap reached (${n} Demo* projects already exist) — delete old demo projects first`,
      },
      429
    );
  }
  const pid = id("proj");
  const db = c.env.DB;
  await run(db, "INSERT INTO projects (id, name, settings) VALUES (?, ?, ?)", pid, name, JSON.stringify({ default_cmd: 0.35, preset: "moderate" }));
  // the demo texts flow through the exact upload storage contract (§8.1):
  // text=None, raw_text_enc=encrypt(raw), content_hash; rejects persisted.
  const lines = DEMO_TEXTS.map((t) => JSON.stringify({ text: t })).join("\n");
  const { parseUpload } = await import("../ingest");
  const [records, rejects] = await parseUpload("demo.jsonl", new TextEncoder().encode(lines));
  for (let i = 0; i < records.length; i++) {
    const r = records[i];
    await run(
      db,
      "INSERT INTO seed_records (id, project_id, text, session_id, content_hash, raw_text_enc, meta) VALUES (?, ?, NULL, ?, ?, ?, ?)",
      id("seed"),
      pid,
      `demo-${i}`,
      r.content_hash,
      await encrypt(c.env, r.text),
      JSON.stringify(r.meta)
    );
  }
  for (const r of rejects) {
    await run(
      db,
      "INSERT INTO upload_rejects (id, project_id, source, row_index, reason, raw_excerpt) VALUES (?, ?, ?, ?, ?, ?)",
      id("rej"),
      pid,
      "demo.jsonl",
      r.row_index,
      r.reason,
      await encrypt(c.env, r.raw_excerpt ?? "")
    );
  }
  await run(
    db,
    "INSERT INTO response_specs (id, project_id, name, version, doc, is_active) VALUES (?, ?, ?, 1, ?, 1)",
    id("spec"),
    pid,
    "E-commerce support spec",
    JSON.stringify(DEMO_SPEC)
  );
  const job = await enqueueJob(c, "anonymize", pid, {}, null);
  // Pinned response shape: only the anonymize job is enqueued; the UI chains
  // analyze (the §8.1 runner guard would fail a racing analyze job outright).
  return c.json({ id: pid, name, jobs: { anonymize: job.id, analyze: null }, next: { analyze_after: "anonymize" } }, 201);
});

// re-exported for tests
export { DEMO_SPEC, DEMO_TEXTS };
export type { ValidationIssue };
