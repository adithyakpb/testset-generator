// Port of backend/app/settings_schema.py + the resolve_effective slice of
// backend/app/jobs.py. Pragmatic pydantic replacement: same defaults, same
// unknown-keys-rejected rule, validation errors shaped {path, msg} so the API
// 422 detail matches FastAPI's {errors: [{path, msg}]}.

export type ValidationIssue = { path: string; msg: string };

export type FieldSpec = {
  type:
    | "int"
    | "float"
    | "bool"
    | "str"
    | "str_list"
    | "int_list"
    | "enum"
    | "float_or_null"
    | "str_or_null"
    | "group";
  values?: string[]; // enum
};

const OPS_FIELDS: Record<string, FieldSpec> = {
  typos: { type: "group" },
  grammar: { type: "group" },
  code_mix: { type: "group" },
  register: { type: "group" },
  mangle: { type: "group" },
};

const OP_FIELDS: Record<string, FieldSpec> = {
  probability: { type: "float" },
  intensity: { type: "float" },
};

const GROUPS: Record<string, Record<string, FieldSpec>> = {
  ingest: { max_record_chars: { type: "int" } },
  anonymize: {
    entity_types: { type: "str_list" },
    allow_list: { type: "str_list" },
    use_presidio: { type: "bool" },
    confidence_threshold: { type: "float" },
  },
  analyze: {
    min_term_freq: { type: "int" },
    ngram_range: { type: "int_list" },
    top_k: { type: "int" },
    min_cluster_size: { type: "int" },
    max_clusters: { type: "int" },
    embedding_backend: { type: "enum", values: ["auto", "model2vec", "tfidf"] },
  },
  generation: {
    count: { type: "int" },
    messiness: { type: "enum", values: ["mild", "moderate", "heavy"] },
    cmd: { type: "float_or_null" },
    register: { type: "str_or_null" },
    use_llm: { type: "bool" },
    variant_mode: { type: "enum", values: ["paraphrase", "edge_case", "negative"] },
  },
  transform: {
    preset: { type: "enum", values: ["mild", "moderate", "heavy", "custom"] },
    language_pair: { type: "enum", values: ["hi-en", "en"] },
    use_llm: { type: "bool" },
    cmd_tolerance: { type: "float" },
    strict_cmd: { type: "bool" },
    ops: { type: "group" },
  },
  export: { default_format: { type: "enum", values: ["jsonl", "csv"] } },
  privacy: { retain_raw: { type: "enum", values: ["never", "until_curated", "forever"] } },
};

export const GROUP_NAMES = Object.keys(GROUPS);

// ---- defaults (mirrors ProjectSettings().model_dump()) ---------------------

export const DEFAULTS: Record<string, Record<string, unknown>> = {
  ingest: { max_record_chars: 8000 },
  anonymize: {
    entity_types: ["email", "phone", "card", "name", "date"],
    allow_list: [],
    use_presidio: true,
    confidence_threshold: 0.5,
  },
  analyze: {
    min_term_freq: 2,
    ngram_range: [1, 3],
    top_k: 60,
    min_cluster_size: 2,
    max_clusters: 12,
    embedding_backend: "auto",
  },
  generation: {
    count: 5,
    messiness: "moderate",
    cmd: null,
    register: null,
    use_llm: true,
    variant_mode: "paraphrase",
  },
  transform: {
    preset: "moderate",
    language_pair: "hi-en",
    use_llm: true,
    cmd_tolerance: 0.25,
    strict_cmd: false,
    ops: {
      typos: { probability: 1.0, intensity: 0.15 },
      grammar: { probability: 0.5, intensity: 0.5 },
      code_mix: { probability: 1.0, intensity: 1.0 },
      register: { probability: 1.0, intensity: 0.5 },
      mangle: { probability: 0.6, intensity: 0.6 },
    },
  },
  export: { default_format: "jsonl" },
  privacy: { retain_raw: "until_curated" },
};

// ---- merge / legacy migration ----------------------------------------------

function isPlainObj(v: unknown): v is Record<string, unknown> {
  return typeof v === "object" && v !== null && !Array.isArray(v);
}

export function deepMerge(
  base: Record<string, unknown>,
  overlay: Record<string, unknown>
): Record<string, unknown> {
  const out: Record<string, unknown> = { ...base };
  for (const [k, v] of Object.entries(overlay)) {
    if (isPlainObj(v) && isPlainObj(out[k])) out[k] = deepMerge(out[k], v);
    else out[k] = v;
  }
  return out;
}

const LEGACY_FLAT_KEYS: Record<string, [string, string]> = {
  count: ["generation", "count"],
  n_per_cluster: ["generation", "count"],
  messiness: ["generation", "messiness"],
  cmd: ["generation", "cmd"],
  default_cmd: ["generation", "cmd"],
  register: ["generation", "register"],
  use_llm: ["generation", "use_llm"],
  preset: ["transform", "preset"],
  entity_types: ["anonymize", "entity_types"],
  allow_list: ["anonymize", "allow_list"],
};

export function migrateLegacy(
  stored: Record<string, unknown> | null | undefined
): Record<string, unknown> {
  const legacy: Record<string, Record<string, unknown>> = {};
  const rest: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(stored ?? {})) {
    if (!isPlainObj(v) && k in LEGACY_FLAT_KEYS) {
      const [group, field] = LEGACY_FLAT_KEYS[k];
      (legacy[group] ??= {})[field] = v;
    } else {
      rest[k] = v;
    }
  }
  return deepMerge(legacy, rest);
}

// ---- validation ------------------------------------------------------------

const TYPE_NAMES: Record<string, string> = {
  int: "an integer",
  float: "a number",
  bool: "a boolean",
  str: "a string",
  str_list: "a list of strings",
  int_list: "a list of integers",
  enum: "one of",
  float_or_null: "a number or null",
  str_or_null: "a string or null",
  group: "a valid object",
};

function checkField(group: string, field: string, spec: FieldSpec, v: unknown, errors: ValidationIssue[]): void {
  const path = `${group}.${field}`;
  const bad = (msg: string) => errors.push({ path, msg });
  if (v === null && (spec.type === "float_or_null" || spec.type === "str_or_null")) return;
  switch (spec.type) {
    case "int":
      if (!Number.isInteger(v)) bad(`Input should be ${TYPE_NAMES.int}`);
      return;
    case "float":
      if (typeof v !== "number" || Number.isNaN(v)) bad(`Input should be ${TYPE_NAMES.float}`);
      return;
    case "bool":
      if (typeof v !== "boolean") bad(`Input should be ${TYPE_NAMES.bool}`);
      return;
    case "str":
      if (typeof v !== "string") bad(`Input should be ${TYPE_NAMES.str}`);
      return;
    case "str_list":
      if (!Array.isArray(v) || v.some((x) => typeof x !== "string"))
        bad(`Input should be ${TYPE_NAMES.str_list}`);
      return;
    case "int_list":
      if (!Array.isArray(v) || v.some((x) => !Number.isInteger(x)))
        bad(`Input should be ${TYPE_NAMES.int_list}`);
      return;
    case "enum":
      if (typeof v !== "string" || !(spec.values ?? []).includes(v))
        bad(`Input should be ${TYPE_NAMES.enum}: ${(spec.values ?? []).join("|")}`);
      return;
    case "float_or_null":
      if (typeof v !== "number" || Number.isNaN(v)) bad(`Input should be ${TYPE_NAMES.float_or_null}`);
      return;
    case "str_or_null":
      if (typeof v !== "string") bad(`Input should be ${TYPE_NAMES.str_or_null}`);
      return;
    case "group":
      if (!isPlainObj(v)) bad(`Input should be ${TYPE_NAMES.group}`);
      return;
  }
}

function validateGroups(doc: Record<string, unknown>, errors: ValidationIssue[]): void {
  for (const group of GROUP_NAMES) {
    const gdoc = doc[group];
    if (gdoc === undefined) continue; // defaults fill it in resolve()
    if (!isPlainObj(gdoc)) {
      errors.push({ path: group, msg: "Input should be a valid dictionary" });
      continue;
    }
    const fields = GROUPS[group];
    for (const key of Object.keys(gdoc)) {
      if (!(key in fields)) {
        errors.push({ path: `${group}.${key}`, msg: "Extra inputs are not permitted" });
      }
    }
    for (const [field, spec] of Object.entries(fields)) {
      if (!(field in gdoc)) continue;
      const v = gdoc[field];
      if (group === "transform" && field === "ops" && isPlainObj(v)) {
        for (const key of Object.keys(v)) {
          if (!(key in OPS_FIELDS)) {
            errors.push({ path: `transform.ops.${key}`, msg: "Extra inputs are not permitted" });
          }
        }
        for (const [op, opSpec] of Object.entries(OPS_FIELDS)) {
          const od = v[op];
          if (od === undefined) continue;
          if (!isPlainObj(od)) {
            errors.push({ path: `transform.ops.${op}`, msg: "Input should be a valid dictionary" });
            continue;
          }
          for (const k2 of Object.keys(od)) {
            if (!(k2 in OP_FIELDS)) {
              errors.push({ path: `transform.ops.${op}.${k2}`, msg: "Extra inputs are not permitted" });
            }
          }
          for (const [f2, s2] of Object.entries(OP_FIELDS)) {
            if (f2 in od) checkField(`transform.ops.${op}`, f2, s2, od[f2], errors);
          }
        }
        continue;
      }
      checkField(group, field, spec, v, errors);
    }
  }
  for (const key of Object.keys(doc)) {
    if (!(key in GROUPS)) {
      errors.push({ path: key, msg: "Extra inputs are not permitted" });
    }
  }
}

export type ResolveResult =
  | { ok: true; value: Record<string, unknown> }
  | { ok: false; errors: ValidationIssue[] };

/** defaults <- stored, legacy flats migrated, validated against the schema.
 * Unknown keys or bad values are rejected (§8.6). */
export function resolve(stored: Record<string, unknown> | null | undefined): ResolveResult {
  const merged = deepMerge(
    DEFAULTS as unknown as Record<string, unknown>,
    migrateLegacy(stored)
  );
  const errors: ValidationIssue[] = [];
  validateGroups(merged, errors);
  if (errors.length) return { ok: false, errors };
  return { ok: true, value: structuredClone(merged) };
}

// ---- §8.6 job-level precedence (port of jobs.resolve_effective) ------------

const JOB_GROUP_KEYS: Record<string, string> = {
  count: "generation",
  messiness: "generation",
  cmd: "generation",
  register: "generation",
  use_llm: "generation",
  variant_mode: "generation",
};

/** defaults <- project.settings <- job config. Returns {ok, value} with the
 * seven resolved groups plus job-only config keys passed through, or the
 * validation errors (§8.4: fail loudly at accept time). */
export function resolveEffective(
  projectSettings: Record<string, unknown> | null | undefined,
  jobConfig: Record<string, unknown>
): ResolveResult {
  const ps = migrateLegacy(projectSettings);
  const eff = resolve(ps);
  if (!eff.ok) return eff;
  const doc = eff.value as Record<string, Record<string, unknown>>;
  for (const [key, group] of Object.entries(JOB_GROUP_KEYS)) {
    const v = jobConfig[key];
    if (v === null || v === undefined) continue;
    doc[group][key] = v;
    if (key === "messiness") doc.transform["preset"] = v;
    else if (key === "use_llm") doc.transform["use_llm"] = v;
  }
  if (jobConfig["messiness"] == null) {
    const psTransform = (ps["transform"] ?? {}) as Record<string, unknown>;
    const psGeneration = (ps["generation"] ?? {}) as Record<string, unknown>;
    if (!("preset" in psTransform) && "messiness" in psGeneration) {
      doc["transform"]["preset"] = doc["generation"]["messiness"];
    }
  }
  // validate the seven groups so bad job-level values fail loudly (§8.4)
  const errors: ValidationIssue[] = [];
  validateGroups(doc, errors);
  if (errors.length) return { ok: false, errors };
  const out: Record<string, unknown> = {};
  for (const [k, v] of Object.entries(jobConfig)) if (!(k in JOB_GROUP_KEYS)) out[k] = v;
  for (const g of GROUP_NAMES) out[g] = doc[g];
  return { ok: true, value: out };
}

/** Ingest knob used by the seeds upload route. */
export function maxRecordChars(resolved: Record<string, unknown>): number {
  const ingest = resolved.ingest as Record<string, unknown> | undefined;
  return Number(ingest?.max_record_chars ?? 8000);
}
