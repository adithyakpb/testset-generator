// Promptfoo YAML exporter (port of exporters.py promptfoo branch) plus a
// minimal yaml.safe_dump-compatible block-style writer (sort_keys=False,
// default_flow_style=False, PyYAML indentation: sequences at parent indent).

type Rec = Record<string, unknown>;

// ---- assertion canonicalization --------------------------------------------

function phrase(pattern: string): string {
  // Undo re.escape on a must_include/must_not_include pattern (first alternate).
  return pattern.split("|", 1)[0].replace(/\\(.)/g, "$1");
}

function dumpSorted(a: unknown): string {
  const o = (a ?? {}) as Rec;
  return JSON.stringify(a, Object.keys(o).sort());
}

function canonical(a: Rec): [string, unknown] {
  if ("type" in a) {
    const v = a["value"] ?? a["description"] ?? a["criterion"];
    return [String(a["type"]), v ?? dumpSorted(a)];
  }
  const scorer = String(a["scorer"] ?? "");
  const src = String(a["source"] ?? "");
  if (scorer === "regex") {
    const pattern = String(a["pattern"] ?? "");
    if (a["negate"] && src === "must_not_include") return ["must_not_include", phrase(pattern)];
    if (src === "must_include") return ["must_include", phrase(pattern)];
    if (src === "refusal_policy") return ["refusal", a["message"] ?? dumpSorted(a)];
    return ["regex", pattern];
  }
  if (scorer === "llm_judge") {
    return [src === "tone" ? "tone" : src === "structure" ? "structure" : "llm_rubric", a["criterion"]];
  }
  return [scorer || "unknown", null];
}

const LLM_RUBRIC_TYPES = new Set(["tone", "structure", "refusal", "llm_rubric"]);

function promptfooAssert(a: Rec): Rec {
  const [t, v] = canonical(a);
  if (t === "must_include") return { type: "contains", value: v };
  if (t === "must_not_include") return { type: "not-contains", value: v };
  if (t === "regex") return { type: "regex", value: v };
  if (LLM_RUBRIC_TYPES.has(t) && v !== null && v !== undefined) return { type: "llm-rubric", value: v };
  return { type: "llm-rubric", value: dumpSorted(a) }; // unknown type -> json dump
}

function firstUserText(turns: unknown): string | null {
  if (!Array.isArray(turns) || turns.length === 0) return null;
  for (const t of turns as Rec[]) {
    if (t && t["role"] === "user") return (t["text"] as string) ?? null;
  }
  return ((turns as Rec[])[0]["text"] as string) ?? null;
}

export function promptfooDoc(cases: Rec[]): Rec {
  const tests: Rec[] = [];
  for (const case_ of cases) {
    const vars: Rec = { query: firstUserText(case_["turns"]) ?? "" };
    const intent = case_["intent"];
    if (intent) vars["intent"] = intent;
    const test: Rec = { vars };
    const asserts = ((((case_["expected"] as Rec | null) ?? {})["assertions"] as Rec[] | undefined) ?? []).map(
      promptfooAssert
    );
    if (asserts.length) test["assert"] = asserts;
    tests.push(test);
  }
  return { tests };
}

// ---- minimal YAML dumper -----------------------------------------------------

const SIMPLE_KEY = /^[A-Za-z0-9_-]+$/;

function scalar(v: unknown): string {
  if (v === null || v === undefined) return "null";
  if (typeof v === "boolean") return v ? "true" : "false";
  if (typeof v === "number") return String(v);
  const s = String(v);
  const reserved = /^(true|false|null|~|yes|no|on|off|-?\d+(\.\d+)?)$/i.test(s);
  const needsQuote =
    s === "" ||
    s !== s.trim() ||
    s.includes("\n") ||
    /^[!&*\-?|>%@`"'#,[\]{}]/.test(s) ||
    /[: ]$/.test(s) ||
    s.includes(": ") ||
    s.includes(" #") ||
    /[\u0000-\u001f]/.test(s) ||
    reserved;
  return needsQuote ? JSON.stringify(s) : s;
}

function isEmptyContainer(v: unknown): boolean {
  return (
    (Array.isArray(v) && v.length === 0) ||
    (typeof v === "object" && v !== null && !Array.isArray(v) && Object.keys(v).length === 0)
  );
}

function isNonEmptyObj(v: unknown): v is Rec {
  return typeof v === "object" && v !== null && !Array.isArray(v) && Object.keys(v).length > 0;
}

/** Emit lines for a value; caller prepends indentation for maps/sequences. */
function emit(v: unknown, indent: number): string[] {
  if (!isNonEmptyObj(v) && !Array.isArray(v)) return [`${scalar(v)}`];
  const pad = "  ".repeat(indent);
  const lines: string[] = [];
  if (Array.isArray(v)) {
    if (v.length === 0) return [`${pad}[]`];
    for (const item of v) {
      if (isNonEmptyObj(item)) {
        const sub = emitObj(item, indent + 1);
        lines.push(`${pad}- ${sub[0].slice(pad.length + 2)}`);
        lines.push(...sub.slice(1));
      } else if (Array.isArray(item) && item.length > 0) {
        const sub = emit(item, indent + 1);
        lines.push(`${pad}- ${sub[0].slice(pad.length + 2)}`);
        lines.push(...sub.slice(1));
      } else {
        lines.push(`${pad}- ${scalar(item)}`);
      }
    }
    return lines;
  }
  for (const [k, val] of Object.entries(v)) {
    const key = SIMPLE_KEY.test(k) ? k : JSON.stringify(k);
    if (isNonEmptyObj(val)) {
      lines.push(`${pad}${key}:`);
      lines.push(...emitObj(val, indent + 1));
    } else if (Array.isArray(val) && val.length > 0) {
      // PyYAML block style: sequence items sit at the KEY's indentation
      lines.push(`${pad}${key}:`);
      lines.push(...emit(val, indent));
    } else {
      lines.push(`${pad}${key}: ${scalar(val)}`);
    }
  }
  return lines;
}

function emitObj(v: Rec, indent: number): string[] {
  if (Object.keys(v).length === 0) return [`${"  ".repeat(indent)}{}`];
  return emit(v, indent);
}

export function toYaml(doc: unknown): string {
  return emit(doc, 0).join("\n") + "\n";
}
