// Port of the seeds section of backend/app/routers.py: list/upload seeds,
// persisted rejects, anonymize enqueue. §8.1: raw text is stored ONLY as
// raw_text_enc (encrypted); rejects' excerpts decrypt for the response only.

import { Hono } from "hono";
import { decrypt, encrypt } from "../crypto";
import { id, first, all, run, fromJson, requireAnonymized } from "../db";
import { parseUpload } from "../ingest";
import { resolve, maxRecordChars } from "../settings";
import { notFound, detail, enqueueJob, type AppEnv } from "./util";

export const seeds = new Hono<AppEnv>();

// ---- upload size cap (§ security): 413 BEFORE reading the body fully ----

class PayloadTooLarge extends Error {}

async function readBodyCapped(stream: ReadableStream<Uint8Array> | null, maxBytes: number): Promise<Uint8Array> {
  if (!stream) return new Uint8Array(0);
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    total += value.byteLength;
    if (total > maxBytes) {
      await reader.cancel();
      throw new PayloadTooLarge();
    }
    chunks.push(value);
  }
  const out = new Uint8Array(total);
  let off = 0;
  for (const chunk of chunks) {
    out.set(chunk, off);
    off += chunk.byteLength;
  }
  return out;
}

seeds.get("/projects/:pid/seeds", async (c) => {
  // §8.1 (audit P1-1): raw text is never returned — the anonymized view (null
  // before the anonymize stage) plus the PII span map.
  const rows = await all(
    c.env.DB,
    "SELECT id, anon_text, pii_spans FROM seed_records WHERE project_id = ?",
    c.req.param("pid")
  );
  return c.json(
    rows.map((r) => ({ id: r.id, anon_text: r.anon_text, pii_spans: fromJson(r.pii_spans, []) }))
  );
});

seeds.post("/projects/:pid/seeds", async (c) => {
  const pid = c.req.param("pid");
  const p = await first(c.env.DB, "SELECT id, settings FROM projects WHERE id = ?", pid);
  if (!p) return notFound(c, "project not found");

  const maxBytes = parseInt(c.env.MAX_UPLOAD_BYTES || "10485760", 10);
  const contentLength = c.req.raw.headers.get("content-length");
  if (contentLength && Number(contentLength) > maxBytes) {
    return detail(c, 413, `upload too large (max ${maxBytes} bytes)`);
  }
  let form: FormData;
  try {
    const body = await readBodyCapped(c.req.raw.body, maxBytes);
    form = await new Request(c.req.url, {
      method: "POST",
      headers: { "content-type": c.req.raw.headers.get("content-type") ?? "multipart/form-data" },
      body,
    }).formData();
  } catch (e) {
    if (e instanceof PayloadTooLarge) return detail(c, 413, `upload too large (max ${maxBytes} bytes)`);
    return detail(c, 422, "invalid multipart form upload");
  }
  const file = form.get("file");
  if (!(file instanceof File)) return detail(c, 422, "field required: file");

  const resolved = resolve(fromJson(p.settings, {}));
  if (!resolved.ok) return detail(c, 422, "project settings are invalid");
  const maxChars = maxRecordChars(resolved.value);

  const filename = file.name || "upload.txt";
  const data = new Uint8Array(await file.arrayBuffer());
  const [records, rejects] = await parseUpload(filename, data, maxChars);

  const db = c.env.DB;
  const stmt = db.prepare(
    "INSERT INTO seed_records (id, project_id, text, raw_text_enc, content_hash, role, turn_index, session_id, meta) VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)"
  );
  const out: string[] = [];
  for (const r of records) {
    // §8.1 (audit P1-2): raw text stored ONLY encrypted; plaintext column NULL.
    const seedId = id("seed");
    await stmt.bind(seedId, pid, await encrypt(c.env, r.text), r.content_hash, r.role, r.turn_index, r.session_id, JSON.stringify(r.meta)).run();
    out.push(seedId);
  }
  // §8.4: rejects are persisted per project, never silently dropped; §8.1:
  // the excerpt is encrypted at rest (decrypted only on read).
  for (const r of rejects) {
    await run(
      db,
      "INSERT INTO upload_rejects (id, project_id, source, row_index, reason, raw_excerpt) VALUES (?, ?, ?, ?, ?, ?)",
      id("rej"),
      pid,
      filename,
      r.row_index,
      r.reason,
      await encrypt(c.env, r.raw_excerpt ?? "")
    );
  }
  return c.json({ ingested: out.length, rejected: rejects.length, seed_ids: out, rejects }, 201);
});

seeds.get("/projects/:pid/rejects", async (c) => {
  // §8.4: persisted upload rejects; excerpts decrypt for the response only.
  const rows = await all(
    c.env.DB,
    "SELECT id, source, row_index, reason, raw_excerpt, created_at FROM upload_rejects WHERE project_id = ?",
    c.req.param("pid")
  );
  const out = [];
  for (const r of rows) {
    out.push({
      id: r.id,
      source: r.source,
      row_index: r.row_index,
      reason: r.reason,
      raw_excerpt: await decrypt(c.env, (r.raw_excerpt as string) ?? ""),
      created_at: r.created_at,
    });
  }
  return c.json(out);
});

seeds.post("/projects/:pid/seeds/anonymize", async (c) => {
  const job = await enqueueJob(c, "anonymize", c.req.param("pid"), {}, null);
  return c.json({ id: job.id, job_id: job.id, status: job.status }, 202);
});

// shared 409 guard for downstream stages
export async function guardAnonymized(
  c: { env: { DB: D1Database } },
  pid: string,
  stage: string
): Promise<Response | null> {
  const err = await requireAnonymized(c.env.DB, pid, stage);
  if (err) {
    return Response.json({ detail: err }, { status: 409 });
  }
  return null;
}
