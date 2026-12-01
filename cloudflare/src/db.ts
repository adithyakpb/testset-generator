// Tiny helpers over D1 (port of the bits of backend/app/db.py the routes need).
// JSON columns are TEXT-encoded JSON in D1 (see migrations/0001_schema.sql).

export function id(prefix: string): string {
  return `${prefix}_${crypto.randomUUID().replaceAll("-", "").slice(0, 16)}`;
}

/** Parse a TEXT JSON column; never throws — falls back to the given default. */
export function fromJson<T>(text: unknown, fallback: T): T {
  if (typeof text !== "string" || text === "") return fallback;
  try {
    return JSON.parse(text) as T;
  } catch {
    return fallback;
  }
}

/** Encode a value for a JSON TEXT column. */
export function toJson(value: unknown): string {
  return JSON.stringify(value ?? null);
}

/** A loosely-typed D1 row. */
export type Row = Record<string, unknown>;

/** Short-hand: run a query returning all rows. */
export async function all(db: D1Database, sql: string, ...params: unknown[]): Promise<Row[]> {
  const res = await db.prepare(sql).bind(...params).all();
  return (res.results ?? []) as Row[];
}

/** Short-hand: run a query returning the first row or null. */
export async function first(db: D1Database, sql: string, ...params: unknown[]): Promise<Row | null> {
  return (await db.prepare(sql).bind(...params).first()) as Row | null;
}

/** Short-hand: run a write statement and await its result. */
export async function run(db: D1Database, sql: string, ...params: unknown[]): Promise<D1Result> {
  return db.prepare(sql).bind(...params).run();
}

// ---- §8.1 stage-ordering guard (port of jobs.require_anonymized) ----

export async function unanonymizedSeedCount(db: D1Database, pid: string): Promise<number> {
  const row = await first(db, "SELECT COUNT(*) AS n FROM seed_records WHERE project_id = ? AND anon_text IS NULL", pid);
  return Number(row?.n ?? 0);
}

/** Raises StageOrderError-equivalent message via the returned string when the
 * project's anonymize stage has not covered every seed. */
export async function requireAnonymized(db: D1Database, pid: string, stage: string): Promise<string | null> {
  const n = await unanonymizedSeedCount(db, pid);
  if (n === 0) return null;
  return (
    `anonymize stage incomplete: ${n} seed record(s) have no anonymized view — ` +
    `run the anonymize job before ${stage} (design/08 §8.1)`
  );
}
