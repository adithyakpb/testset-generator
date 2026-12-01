// Port of backend/app/core/ingest.py: uploaded file bytes -> SeedRecord dicts.
// Malformed rows are collected as rejects, never silently dropped.

export interface ParsedRecord {
  text: string;
  content_hash: string;
  role: string | null;
  turn_index: number | null;
  session_id: string | null;
  meta: Record<string, unknown>;
}

export interface ParsedReject {
  row_index: number;
  reason: string;
  raw_excerpt: string;
}

async function sha256hex16(text: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("").slice(0, 16);
}

export async function parseUpload(
  filename: string,
  data: Uint8Array,
  maxRecordChars = 8000
): Promise<[ParsedRecord[], ParsedReject[]]> {
  const records: ParsedRecord[] = [];
  const recordRows: number[] = [];
  const rejects: ParsedReject[] = [];
  const name = (filename || "").toLowerCase();
  const text = new TextDecoder("utf-8").decode(data);

  async function add(raw: unknown, idx: number, kw: Partial<ParsedRecord> = {}): Promise<void> {
    const t = (typeof raw === "string" ? raw : raw == null ? "" : String(raw)).trim();
    if (!t || t.length > maxRecordChars) {
      rejects.push({ row_index: idx, reason: "empty or too long", raw_excerpt: t.slice(0, 120) });
      return;
    }
    records.push({
      text: t,
      content_hash: await sha256hex16(t),
      role: kw.role ?? null,
      turn_index: kw.turn_index ?? null,
      session_id: kw.session_id ?? null,
      meta: kw.meta ?? { source: name },
    });
    recordRows.push(idx);
  }

  if (name.endsWith(".jsonl") || name.endsWith(".json")) {
    const lines = text.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i].trim();
      if (!line) continue;
      let row: Record<string, unknown>;
      try {
        row = JSON.parse(line) as Record<string, unknown>;
      } catch {
        rejects.push({ row_index: i, reason: "invalid json", raw_excerpt: line.slice(0, 120) });
        continue;
      }
      const extra: Record<string, unknown> = {};
      for (const [k, v] of Object.entries(row)) {
        if (!["text", "role", "turn_index", "session_id"].includes(k)) extra[k] = v;
      }
      await add(row.text, i, {
        role: (row.role as string) ?? null,
        turn_index: typeof row.turn_index === "number" ? row.turn_index : null,
        session_id: (row.session_id as string) ?? null,
        meta: { source: name, ...extra },
      });
    }
  } else if (name.endsWith(".csv")) {
    const { fieldnames, rows } = parseCsv(text);
    const textCol =
      fieldnames.find((c) => ["text", "message", "utterance", "query", "body", "content"].includes(c.toLowerCase())) ??
      null;
    if (fieldnames.length === 1 && textCol === null && fieldnames[0] !== "") {
      // single unnamed-ish column: treat it as text
      for (let i = 0; i < rows.length; i++) await add(rows[i][fieldnames[0]], i + 1);
    } else if (textCol === null) {
      rejects.push({ row_index: 0, reason: "no recognizable text column", raw_excerpt: JSON.stringify(fieldnames).slice(0, 120) });
    } else {
      for (let i = 0; i < rows.length; i++) await add(rows[i][textCol], i + 1);
    }
  } else {
    // plain text: one non-empty line per record
    const lines = text.split(/\r?\n/);
    for (let i = 0; i < lines.length; i++) await add(lines[i], i);
  }

  // dedup by content hash (keep first); the reject cites the duplicate's true
  // source row index, not the running count of kept records
  const seen = new Set<string>();
  const deduped: ParsedRecord[] = [];
  for (let i = 0; i < records.length; i++) {
    const r = records[i];
    if (seen.has(r.content_hash)) {
      rejects.push({ row_index: recordRows[i], reason: "duplicate", raw_excerpt: r.text.slice(0, 120) });
      continue;
    }
    seen.add(r.content_hash);
    deduped.push(r);
  }
  return [deduped, rejects];
}

// ---- minimal RFC-4180 CSV (DictReader analog) -------------------------------

export function parseCsv(text: string): { fieldnames: string[]; rows: Record<string, string>[] } {
  const rows: string[][] = [];
  let field = "";
  let row: string[] = [];
  let inQuotes = false;
  for (let i = 0; i < text.length; i++) {
    const ch = text[i];
    if (inQuotes) {
      if (ch === '"') {
        if (text[i + 1] === '"') {
          field += '"';
          i++;
        } else inQuotes = false;
      } else field += ch;
    } else if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      row.push(field);
      field = "";
    } else if (ch === "\n" || ch === "\r") {
      if (ch === "\r" && text[i + 1] === "\n") i++;
      row.push(field);
      field = "";
      rows.push(row);
      row = [];
    } else field += ch;
  }
  if (field !== "" || row.length) {
    row.push(field);
    rows.push(row);
  }
  const fieldnames = rows.shift() ?? [];
  return {
    fieldnames,
    rows: rows
      .filter((r) => r.length > 1 || (r[0] ?? "") !== "")
      .map((r) => Object.fromEntries(fieldnames.map((f, i) => [f, r[i] ?? ""]))),
  };
}

/** RFC-4180 csv.writer analog (StringIO + csv.writer in Python). */
export function csvWriteRow(fields: unknown[]): string {
  return fields
    .map((f) => {
      const s = f === null || f === undefined ? "" : String(f);
      return /[",\r\n]/.test(s) ? `"${s.replaceAll('"', '""')}"` : s;
    })
    .join(",");
}
