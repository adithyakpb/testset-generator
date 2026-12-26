// API layer: typed client with HTTP + demo (mock) implementations.
// Mode selection is explicit, never silent: VITE_DEMO=1 forces the mock client
// (standalone demo build); otherwise the API is probed at startup — reachable
// → real client, unreachable → the app shows BackendUnavailable and NO demo
// data is substituted.

const BASE = (import.meta.env.VITE_API_URL as string | undefined)?.replace(/\/$/, "") || "/api";

/** Optional static API key (backend app/auth.py: when the server sets API_KEY,
 * every /v1 call must present it). Baked at build time via VITE_API_KEY —
 * same exposure class as the BYOK key in localStorage: this is a single-tenant
 * tool, not a multi-secret vault. Unset (default) → no header, open API. */
const API_KEY = (import.meta.env.VITE_API_KEY as string | undefined)?.trim() || "";

function authHeaders(extra: Record<string, string> = {}): Record<string, string> {
  return API_KEY ? { ...extra, "X-API-Key": API_KEY } : extra;
}

export type Role = "admin" | "user";

export interface Project {
  id: string;
  name: string;
}

export interface Seed {
  id: string;
  /** Display label: anonymized-text preview once anonymization has run,
   * otherwise a "pending anonymization" placeholder (raw text is never
   * returned by the API). Demo sources keep their upload filename. */
  name: string;
  /** Raw text is no longer exposed by the backend; present only in demo mocks. */
  text?: string | null;
  /** Anonymized view — null until the anonymize job has run. */
  anon_text: string | null;
  kind: "csv" | "jsonl" | "text" | "connector";
  count: number;
  pii_status: "scanned" | "anonymized" | "pending";
}

export interface LexiconTerm {
  term: string;
  variants: string[];
  count: number;
}

export interface Intent {
  id: string;
  name: string;
  count: number;
  sample_utterances: string[];
}

export interface FlowStep {
  key: string;
  label: string;
}

export interface ResponseSpec {
  schema_version: 1;
  spec_id: string;
  version: number;
  tone: { preset: string; description: string; banned_styles: string[] };
  structure: { flow: string[]; max_sentences: number };
  must_include: string[];
  must_not_include: { topics: string[]; phrases: string[] };
  format: { output: "plain" | "markdown"; max_length_chars: number };
  refusal_policy: { behavior: string; trigger_hints: string[]; message: string };
  examples: {
    id: string;
    intent: string;
    user: string;
    ideal_response: string;
    why: string;
  }[];
}

export interface Assertion {
  scorer: "regex" | "llm_judge" | "length";
  pattern?: string;
  negate?: boolean;
  criterion?: string;
  /** length assertions carry the char budget (spec_compiler "format" source) */
  max_chars?: number;
  source?: string;
}

export interface Turn {
  role: "user" | "assistant";
  text: string;
  /** corruption ops applied to user turns (review inspection) */
  ops?: string[];
  clean?: string;
}

export interface TestCase {
  id: string;
  intent: string;
  persona: { name: string; register: string };
  cmd: number;
  turns: Turn[];
  expected: {
    response: string;
    assertions: Assertion[];
    spec_version: number;
  };
  status: "pending" | "approved" | "rejected";
  testset_id?: string;
}

/** A testset pins an explicit list of case ids — the backend returns exactly
 * {id, name, description, case_ids}; everything else (counts) is derived
 * client-side from case_ids.length. */
export interface Testset {
  id: string;
  name: string;
  description: string;
  case_ids: string[];
}

/** A malformed or duplicate upload row — kept and surfaced, never silently dropped. */
export interface Reject {
  id: string;
  source: string;
  row_index: number;
  reason: string;
  raw_excerpt: string;
  created_at: string;
}

export type ExportFormat = "jsonl" | "csv" | "deepeval" | "promptfoo";

/** POST /v1/projects/{pid}/testsets/{tid}/exports?format=… response. */
export interface ExportResult {
  filename: string;
  content: string;
  media_type: string;
}

/** Token/call accounting returned by GET /v1/jobs/{id} once a job finishes. */
export interface JobUsage {
  prompt_tokens: number;
  completion_tokens: number;
  llm_calls: number;
}

export interface Job {
  id: string;
  kind: "generation" | "anonymize" | "lexicon";
  status: "queued" | "running" | "succeeded" | "failed";
  progress: { done: number; total: number };
  error?: string;
  result?: Record<string, unknown>;
  usage?: JobUsage;
  /** Which LLM path a generation job used (GET /v1/jobs/{id}): "byok" — the
   * caller's own key, "server" — the operator's server-side key, "off" — no
   * key anywhere → deterministic drafts. Generation jobs only. */
  llm_mode?: "byok" | "server" | "off";
}

/** BYOK (bring-your-own-key) — the user's own OpenRouter access, entered on
 * the Generate screen. `api_key` lives only in the user's browser (see the
 * localStorage helpers below): it is sent with each generation job, encrypted
 * at rest with the job config by the backend, and never returned or logged.
 * `model` is optional — empty means the server's default model. */
export interface LLMAccess {
  api_key: string;
  model: string;
}

export interface GenerationConfig {
  name: string;
  /** multi-turn is a documented deferral — the backend 422s on other values */
  mode: "single_turn";
  count: number;
  messiness: "mild" | "moderate" | "heavy";
  cmd: number;
  register: string;
  seed?: number;
  /** seeded from project settings; job-level values win */
  use_llm?: boolean;
  variant_mode?: string;
  /** BYOK access for this run (optional) — omitted when no key was entered */
  llm?: LLMAccess;
}

/* ---- BYOK browser storage: the OpenRouter key never leaves the user's
 * browser except inside a generation job payload (the backend encrypts it at
 * rest and never returns or logs it). ---- */

const LLM_KEY_STORE = "tsg_openrouter_key";
const LLM_MODEL_STORE = "tsg_openrouter_model";

/** Read the stored OpenRouter access — null when neither field is set. */
export function getStoredLLMAccess(): LLMAccess | null {
  const api_key = (localStorage.getItem(LLM_KEY_STORE) ?? "").trim();
  const model = (localStorage.getItem(LLM_MODEL_STORE) ?? "").trim();
  if (!api_key && !model) return null;
  return { api_key, model };
}

/** Persist (parts of) the OpenRouter access; an empty field clears its
 * storage key, so re-typing and the Clear button both behave. */
export function setStoredLLMAccess(access: { api_key?: string; model?: string }): void {
  if (access.api_key !== undefined) {
    if (access.api_key.trim()) localStorage.setItem(LLM_KEY_STORE, access.api_key.trim());
    else localStorage.removeItem(LLM_KEY_STORE);
  }
  if (access.model !== undefined) {
    if (access.model.trim()) localStorage.setItem(LLM_MODEL_STORE, access.model.trim());
    else localStorage.removeItem(LLM_MODEL_STORE);
  }
}

/** Forget the stored OpenRouter access entirely. */
export function clearStoredLLMAccess(): void {
  localStorage.removeItem(LLM_KEY_STORE);
  localStorage.removeItem(LLM_MODEL_STORE);
}

/** Free-model discovery for the Generate picker: OpenRouter's public models
 * endpoint needs no key. Keeps entries priced 0 on both prompt and completion,
 * sorted by context window (largest first). Any failure resolves to [] — the
 * picker then falls back to its free-text "custom…" input. */
export async function fetchFreeModels(): Promise<Array<{ id: string; context_length: number }>> {
  try {
    const res = await fetch("https://openrouter.ai/api/v1/models");
    if (!res.ok) return [];
    const doc = (await res.json()) as {
      data?: Array<{ id: string; context_length?: number; pricing?: { prompt?: string; completion?: string } }>;
    };
    return (doc.data ?? [])
      .filter((m) => m.pricing?.prompt === "0" && m.pricing?.completion === "0")
      .map((m) => ({ id: m.id, context_length: m.context_length ?? 0 }))
      .sort((a, b) => b.context_length - a.context_length);
  } catch {
    return [];
  }
}

/* ---- shared pipeline vocabulary (mirrors backend generate.py REGISTER_GUIDE /
 * VARIANT_MODES) — the single source for the Generate wizard AND Settings so
 * the two screens cannot drift apart again (audit R8). ---- */

export const REGISTERS: string[] = [
  "whatsapp-casual",
  "review",
  "polite-formal",
  "terse",
  "frustrated-support",
];

export const VARIANT_MODES: string[] = ["paraphrase", "edge_case", "negative"];

/* ---- per-project settings document ---- */

export interface IngestSettings {
  max_record_chars: number;
}

export interface AnonymizeSettings {
  entity_types: string[];
  allow_list: string[];
  use_presidio: boolean;
  confidence_threshold: number;
}

export interface AnalyzeSettings {
  min_term_freq: number;
  ngram_range: [number, number];
  top_k: number;
  min_cluster_size: number;
  max_clusters: number;
  embedding_backend: string;
}

export interface GenerationSettings {
  count: number;
  messiness: "mild" | "moderate" | "heavy";
  cmd: number | null;
  register: string | null;
  use_llm: boolean;
  variant_mode: string;
}

export interface TransformOps {
  typos: { probability: number; intensity: number };
  grammar: { probability: number; intensity: number };
  code_mix: { probability: number; intensity: number };
  register: { probability: number; intensity: number };
  mangle: { probability: number; intensity: number };
}

export interface TransformSettings {
  preset: "mild" | "moderate" | "heavy" | "custom";
  language_pair: string;
  use_llm: boolean;
  cmd_tolerance: number;
  ops: TransformOps;
}

export interface ExportSettings {
  default_format: string;
}

export interface PrivacySettings {
  retain_raw: "never" | "until_curated" | "forever";
}

export interface SettingsDoc {
  ingest: IngestSettings;
  anonymize: AnonymizeSettings;
  analyze: AnalyzeSettings;
  generation: GenerationSettings;
  transform: TransformSettings;
  export: ExportSettings;
  privacy: PrivacySettings;
}

/** PUT body: only the top-level groups that changed (groups may be sparse). Unknown keys → 422. */
export type SettingsPartial = { [G in keyof SettingsDoc]?: Partial<SettingsDoc[G]> };

/** GET /v1/projects/{pid}/settings response. */
export interface ProjectSettings {
  project_id: string;
  settings: SettingsPartial;
  resolved: SettingsDoc;
}

/** Canonical defaults — the backend merges stored partials over the same values. */
export const DEFAULT_SETTINGS: SettingsDoc = {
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

/** Merge a stored settings partial over the defaults (recursive, matching the
 * backend's deep_merge: dicts merge, scalars and lists replace). */
export function mergeSettings(base: SettingsDoc, partial: SettingsPartial): SettingsDoc {
  const out = structuredClone(base) as unknown as Record<string, unknown>;
  const merge = (target: Record<string, unknown>, source: Record<string, unknown>) => {
    for (const k of Object.keys(source)) {
      const v = source[k];
      if (v && typeof v === "object" && !Array.isArray(v)
          && target[k] && typeof target[k] === "object" && !Array.isArray(target[k])) {
        merge(target[k] as Record<string, unknown>, v as Record<string, unknown>);
      } else {
        target[k] = v;
      }
    }
  };
  merge(out, partial as unknown as Record<string, unknown>);
  return out as unknown as SettingsDoc;
}

/** POST /v1/demo-project response (pinned contract): the freshly created
 * project plus the job stubs the backend enqueued upfront. `jobs.anonymize`
 * carries the enqueued anonymize job id; `jobs.analyze` is present ONLY when
 * the backend enqueued analysis upfront — its absence selects the chained
 * flow (the client must trigger extraction via extractLexicon(pid) once
 * anonymize succeeds). Any other keys (e.g. a "next" hint) are ignored. */
export interface DemoProjectCreated {
  id: string;
  name: string;
  jobs: {
    anonymize?: string;
    analyze?: string;
    [key: string]: unknown;
  };
}

export interface ApiClient {
  role: () => Role;
  setRole: (r: Role) => void;
  getProject: () => Promise<Project>;
  /** POST /v1/projects {name} → {id, name} — pins the created project as active. */
  createProject: (name: string) => Promise<Project>;
  /** POST /v1/demo-project {name?} — one-click demo entry: the backend seeds a
   * project and enqueues its pipeline jobs (anonymize always; analyze only in
   * the upfront flow). Pins the created project as active. */
  createDemoProject: (name?: string) => Promise<DemoProjectCreated>;
  listSeeds: () => Promise<Seed[]>;
  addSeed: (file: File) => Promise<Seed>;
  /** POST /projects/{pid}/seeds/anonymize — returns the job stub. */
  anonymizeSeeds: (pid: string) => Promise<{ id: string; status: string }>;
  /** POST /projects/{pid}/lexicon — starts the analyze job, returns the job stub. */
  extractLexicon: (pid: string) => Promise<{ id: string; status: string }>;
  listLexicon: () => Promise<LexiconTerm[]>;
  listIntents: () => Promise<Intent[]>;
  /** PATCH /projects/{pid}/intents/{iid} {"label": …} — renames a cluster, persisted. */
  renameIntent: (pid: string, iid: string, label: string) => Promise<void>;
  getSpec: () => Promise<ResponseSpec>;
  saveSpec: (spec: ResponseSpec) => Promise<ResponseSpec>;
  createGenerationJob: (cfg: GenerationConfig) => Promise<{ id: string; status: string }>;
  getJob: (id: string) => Promise<Job>;
  listCases: () => Promise<TestCase[]>;
  reviewCase: (
    id: string,
    decision: "approve" | "reject" | "edit",
    edits?: { userText?: string; expectedResponse?: string },
    reason?: string,
  ) => Promise<TestCase>;
  listTestsets: () => Promise<Testset[]>;
  /** POST /projects/{pid}/testsets — create a testset pinning explicit case ids. */
  createTestset: (
    pid: string,
    input: { name: string; description?: string; caseIds: string[] },
  ) => Promise<{ id: string; name: string; caseCount: number }>;
  getSettings: (pid: string) => Promise<ProjectSettings>;
  updateSettings: (pid: string, partial: SettingsPartial) => Promise<ProjectSettings>;
  listRejects: () => Promise<Reject[]>;
  exportTestset: (tid: string, format: ExportFormat) => Promise<ExportResult>;
}

/* ------------------------------------------------------------------ */
/* HTTP client                                                         */
/* ------------------------------------------------------------------ */

async function req<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}/v1${path}`, {
    headers: authHeaders({ "Content-Type": "application/json" }),
    ...init,
  });
  if (!res.ok) throw new Error(`API ${res.status}: ${await res.text()}`);
  return res.json() as Promise<T>;
}

class HttpApi implements ApiClient {
  roleValue: Role = (localStorage.getItem("role") as Role) || "admin";
  private pid: string | null = null;

  role() {
    return this.roleValue;
  }
  setRole(r: Role) {
    localStorage.setItem("role", r);
    this.roleValue = r;
  }

  /** Resolve (and cache) the current project id — first project in the list. */
  private async project(): Promise<string> {
    if (!this.pid) {
      const ps = await req<Project[]>("/projects");
      if (!ps.length) throw new Error("no projects");
      this.pid = ps[0].id;
    }
    return this.pid;
  }

  /** Pin the resolved project id — set by initApi (adopted first project) or
   * the first-run screen (created project). */
  useProject(pid: string) {
    this.pid = pid;
  }

  async listProjects(): Promise<Project[]> {
    return req<Project[]>("/projects");
  }

  /** POST /v1/projects — creates the project and pins it as the active one. */
  async createProject(name: string): Promise<Project> {
    const p = await req<Project>("/projects", { method: "POST", body: JSON.stringify({ name }) });
    this.pid = p.id;
    return p;
  }

  /** POST /v1/demo-project — creates the seeded demo project and pins it as
   * the active one. Normalized defensively: `jobs` (and each key inside it)
   * may be absent per the contract, and a job field may arrive as a bare id
   * or a full job stub. */
  async createDemoProject(name?: string): Promise<DemoProjectCreated> {
    const out = await req<DemoProjectCreated>("/demo-project", {
      method: "POST",
      body: JSON.stringify(name?.trim() ? { name: name.trim() } : {}),
    });
    const stubId = (v: unknown): string | undefined => {
      if (typeof v === "string") return v;
      if (v && typeof v === "object" && typeof (v as { id?: unknown }).id === "string") {
        return (v as { id: string }).id;
      }
      return undefined;
    };
    const raw = (out.jobs ?? {}) as Record<string, unknown>;
    this.pid = out.id;
    return {
      id: out.id,
      name: out.name,
      jobs: { anonymize: stubId(raw.anonymize), analyze: stubId(raw.analyze) },
    };
  }

  async getProject() {
    const ps = await req<Project[]>("/projects");
    if (!ps.length) throw new Error("no projects");
    // Respect the pinned id when it still exists; otherwise re-adopt the first.
    if (!this.pid || !ps.some((p) => p.id === this.pid)) this.pid = ps[0].id;
    return ps.find((p) => p.id === this.pid)!;
  }

  async listSeeds() {
    const pid = await this.project();
    const rows = await req<{ id: string; text?: string | null; anon_text: string | null; pii_spans: unknown[] }[]>(
      `/projects/${pid}/seeds`,
    );
    return rows.map((r): Seed => {
      // The API no longer exposes raw text — render the anonymized view, or an
      // honest placeholder while the anonymize job hasn't run.
      const name = r.anon_text
        ? (r.anon_text.length > 48 ? r.anon_text.slice(0, 48) + "…" : r.anon_text)
        : `Pending anonymization · ${r.id.slice(-6)}`;
      return {
        id: r.id,
        name,
        text: r.text ?? null,
        anon_text: r.anon_text,
        kind: "text",
        count: 1,
        pii_status: r.anon_text ? "anonymized" : (r.pii_spans?.length ?? 0) > 0 ? "scanned" : "pending",
      };
    });
  }

  async addSeed(file: File) {
    const pid = await this.project();
    const fd = new FormData();
    fd.append("file", file, file.name);
    const res = await fetch(`${BASE}/v1/projects/${pid}/seeds`, {
      method: "POST",
      body: fd,
      headers: authHeaders(),
    });
    if (!res.ok) throw new Error(`API ${res.status}: ${await res.text()}`);
    const out = (await res.json()) as { ingested: number };
    return {
      id: `batch_${Date.now()}`,
      name: file.name,
      text: null,
      anon_text: null,
      kind: (file.name.endsWith(".csv") ? "csv" : file.name.endsWith(".jsonl") ? "jsonl" : "text") as Seed["kind"],
      count: out.ingested,
      pii_status: "pending" as const,
    };
  }

  async anonymizeSeeds(pid: string) {
    return req<{ id: string; status: string }>(`/projects/${pid}/seeds/anonymize`, { method: "POST" });
  }

  async extractLexicon(pid: string) {
    return req<{ id: string; status: string }>(`/projects/${pid}/lexicon`, { method: "POST" });
  }

  async listLexicon() {
    const pid = await this.project();
    const rows = await req<{ term: string; freq: number; variants: string[]; typo_forms: string[] }[]>(
      `/projects/${pid}/lexicon`,
    );
    return rows.map((t) => ({ term: t.term, variants: [...t.variants, ...t.typo_forms], count: t.freq }));
  }

  async listIntents() {
    const pid = await this.project();
    const [rows, seeds] = await Promise.all([
      req<{ id: string; label: string; size: number; exemplar_ids: string[] }[]>(`/projects/${pid}/intents`),
      req<{ id: string; anon_text: string | null }[]>(`/projects/${pid}/seeds`),
    ]);
    // Exemplars come from the anonymized view — raw text is not exposed.
    const textOf = new Map(seeds.map((s) => [s.id, s.anon_text ?? ""]));
    return rows.map((c) => ({
      id: c.id,
      name: c.label,
      count: c.size,
      sample_utterances: c.exemplar_ids.map((id) => textOf.get(id) ?? "").filter(Boolean),
    }));
  }

  async getSpec() {
    const pid = await this.project();
    const rows = await req<{ doc: Record<string, unknown>; version: number; is_active: boolean }[]>(
      `/projects/${pid}/response-specs`,
    );
    const s = rows.find((r) => r.is_active) ?? rows[rows.length - 1];
    if (!s) throw new Error("no response spec yet");
    return fromBackendSpec(s.doc);
  }

  async saveSpec(spec: ResponseSpec) {
    const pid = await this.project();
    const out = await req<{ version: number }>(`/projects/${pid}/response-specs`, {
      method: "POST",
      body: JSON.stringify({ name: spec.spec_id, doc: toBackendSpec(spec) }),
    });
    return { ...spec, version: out.version };
  }

  async createGenerationJob(cfg: GenerationConfig) {
    const pid = await this.project();
    return req<{ id: string; status: string }>(`/projects/${pid}/generation-jobs`, {
      method: "POST",
      body: JSON.stringify({
        mode: cfg.mode,
        count: cfg.count,
        messiness: cfg.messiness,
        cmd: cfg.cmd,
        register: cfg.register,
        seed: cfg.seed ?? 42,
        ...(cfg.use_llm !== undefined ? { use_llm: cfg.use_llm } : {}),
        ...(cfg.variant_mode !== undefined ? { variant_mode: cfg.variant_mode } : {}),
        // BYOK: sent only when the user entered a key — with no key the
        // backend's server-key / deterministic path decides (see llm_mode).
        ...(cfg.llm?.api_key
          ? { llm: { api_key: cfg.llm.api_key, ...(cfg.llm.model ? { model: cfg.llm.model } : {}) } }
          : {}),
      }),
    });
  }

  async getJob(id: string) {
    const j = await req<{ id: string; type: string; status: Job["status"]; progress: { done: number; total: number }; error: string | null; usage?: JobUsage; llm_mode?: Job["llm_mode"] }>(
      `/jobs/${id}`,
    );
    return {
      ...j,
      // backend type → UI label (mapped at the API boundary, not in components)
      kind: jobKindFromType(j.type),
      error: j.error ?? undefined,
      usage: j.usage,
    };
  }

  async listCases() {
    const pid = await this.project();
    const rows = await req<BackendCase[]>(`/projects/${pid}/test-cases`);
    return rows.map(fromBackendCase);
  }

  async reviewCase(
    id: string,
    decision: "approve" | "reject" | "edit",
    edits?: { userText?: string; expectedResponse?: string },
    reason?: string,
  ) {
    const pid = await this.project();
    const body: Record<string, unknown> = { decision };
    if (edits?.userText) body.edits = { user_turns: [{ turn: 1, text: edits.userText }] };
    if (edits?.expectedResponse) body.edits = { ...(body.edits as Record<string, unknown>), expected_response: edits.expectedResponse };
    if (reason !== undefined) body.reason = reason; // stored as provenance.review_reason
    const c = await req<BackendCase>(`/projects/${pid}/test-cases/${id}/review`, {
      method: "POST",
      body: JSON.stringify(body),
    });
    return fromBackendCase(c);
  }

  async renameIntent(pid: string, iid: string, label: string) {
    await req<unknown>(`/projects/${pid}/intents/${iid}`, {
      method: "PATCH",
      body: JSON.stringify({ label }),
    });
  }

  async listTestsets() {
    const pid = await this.project();
    const rows = await req<{ id: string; name: string; description: string; case_ids: string[] }[]>(
      `/projects/${pid}/testsets`,
    );
    // The backend returns exactly {id, name, description, case_ids} — counts are
    // derived client-side from case_ids, never fabricated.
    return rows.map((t): Testset => ({ id: t.id, name: t.name, description: t.description, case_ids: t.case_ids ?? [] }));
  }

  async createTestset(pid: string, input: { name: string; description?: string; caseIds: string[] }) {
    const out = await req<{ id: string; name: string; case_count: number }>(`/projects/${pid}/testsets`, {
      method: "POST",
      body: JSON.stringify({ name: input.name, description: input.description ?? "", case_ids: input.caseIds }),
    });
    return { id: out.id, name: out.name, caseCount: out.case_count };
  }

  async getSettings(pid: string) {
    return req<ProjectSettings>(`/projects/${pid}/settings`);
  }

  async updateSettings(pid: string, partial: SettingsPartial) {
    return req<ProjectSettings>(`/projects/${pid}/settings`, {
      method: "PUT",
      body: JSON.stringify(partial),
    });
  }

  async listRejects() {
    const pid = await this.project();
    return req<Reject[]>(`/projects/${pid}/rejects`);
  }

  async exportTestset(tid: string, format: ExportFormat) {
    const pid = await this.project();
    return req<ExportResult>(`/projects/${pid}/testsets/${tid}/exports?format=${format}`, {
      method: "POST",
    });
  }
}

/* ---- backend -> UI mappers ---- */

/** Backend job `type` → UI label, mapped at the API boundary (audit R9):
 * "generate"→"generation", "analyze"→"lexicon", "anonymize" passes through. */
export function jobKindFromType(type: string): Job["kind"] {
  if (type === "generate") return "generation";
  if (type === "analyze") return "lexicon";
  return type as Job["kind"];
}

/* eslint-disable @typescript-eslint/no-explicit-any */
type BackendCase = any;

function fromBackendSpec(doc: any): ResponseSpec {
  const topics: string[] = [];
  const phrases: string[] = [];
  for (const m of doc.must_not_include ?? []) {
    if (typeof m === "string") topics.push(m);
    else if (m?.phrase) phrases.push(...(Array.isArray(m.phrase) ? m.phrase : [m.phrase]));
  }
  return {
    schema_version: 1,
    spec_id: doc.spec_id ?? "spec",
    version: doc.version ?? 1,
    tone: {
      preset: doc.tone?.preset ?? "friendly-professional",
      description: doc.tone?.description ?? "",
      banned_styles: doc.tone?.banned_styles ?? [],
    },
    structure: {
      flow: doc.structure?.flow ?? ["acknowledge", "answer", "next_step"],
      max_sentences: doc.structure?.max_sentences ?? 5,
    },
    must_include: doc.must_include ?? [],
    must_not_include: { topics, phrases },
    format: {
      output: doc.format?.output === "markdown" ? "markdown" : "plain",
      max_length_chars: doc.format?.max_length_chars ?? 800,
    },
    refusal_policy: {
      behavior: doc.refusal_policy?.behavior ?? "redirect-to-human",
      trigger_hints: doc.refusal_policy?.trigger_hints ?? [],
      message: doc.refusal_policy?.message ?? "",
    },
    examples: (doc.examples ?? []).map((e: any) => ({
      id: e.id,
      intent: e.intent ?? "",
      user: e.user,
      ideal_response: e.ideal_response,
      why: e.why,
    })),
  };
}

function toBackendSpec(s: ResponseSpec) {
  return {
    schema_version: 1,
    spec_id: s.spec_id,
    tone: s.tone,
    structure: s.structure,
    must_include: s.must_include,
    must_not_include: [
      ...s.must_not_include.topics,
      ...s.must_not_include.phrases.map((p) => ({ phrase: [p] })),
    ],
    format: s.format,
    refusal_policy: s.refusal_policy,
    examples: s.examples,
  };
}

function fromBackendCase(c: BackendCase): TestCase {
  const ops: string[] = (c.transform_trace ?? [])
    .map((t: any) => t.op)
    .filter(Boolean);
  return {
    id: c.id,
    intent: c.intent ?? c.intent_cluster_id ?? "",
    persona: { name: c.persona?.name ?? "user", register: c.persona?.style ?? "chat" },
    cmd: c.cmd ?? 0,
    turns: (c.turns ?? []).map((t: any) => ({
      role: t.role as Turn["role"],
      text: t.text,
      ops,
      clean: t.clean,
    })),
    expected: {
      response: c.expected?.response ?? "",
      assertions: c.expected?.assertions ?? [],
      spec_version: c.expected?.spec_version ?? 0,
    },
    status:
      c.review_state === "approved" || c.review_state === "human_revised"
        ? "approved"
        : c.review_state === "rejected"
          ? "rejected"
          : "pending",
  };
}
/* eslint-enable @typescript-eslint/no-explicit-any */

/* ------------------------------------------------------------------ */
/* Demo client (in-memory, realistic Hinglish e-commerce data)         */
/* ------------------------------------------------------------------ */

export const DEMO_PROJECT: Project = {
  id: "proj_demo01",
  name: "E-commerce Support Bot",
};

const DEMO_SEEDS: Seed[] = [
  {
    id: "seed_01", name: "whatsapp_support_logs_jan.csv", kind: "csv", count: 4821,
    text: "bhai mera order ORD-88121 abhi tak nahi aya, 9876543210 pe call karo",
    anon_text: "bhai mera order ORD-88121 abhi tak nahi aya, [PHONE] pe call karo",
    pii_status: "anonymized",
  },
  {
    id: "seed_02", name: "zendesk_tickets_q4.jsonl", kind: "jsonl", count: 1932,
    text: "refund pending for order 4432 - riyas.sharma@gmail.com since 2 weeks",
    anon_text: "refund pending for order 4432 - [EMAIL] since 2 weeks",
    pii_status: "anonymized",
  },
  {
    id: "seed_03", name: "freshdesk_chat_export.txt", kind: "text", count: 640,
    text: "kurti exchange karna hai, delivered on 12/03/2025 to A. Sharma",
    anon_text: "kurti exchange karna hai, delivered on [DATE] to [NAME]",
    pii_status: "anonymized",
  },
  {
    id: "seed_04", name: "shopify_order_notes.csv", kind: "csv", count: 2210,
    text: "COD 2499 not redeemed, customer 9988776655 unreachable",
    anon_text: null,
    pii_status: "scanned",
  },
  {
    id: "seed_05", name: "agent_handover_notes.txt", kind: "text", count: 118,
    text: "customer Meera from Pune wants refund escalation, card ending 4421",
    anon_text: null,
    pii_status: "pending",
  },
];

const DEMO_LEXICON: LexiconTerm[] = [
  { term: "return", variants: ["return kar sakti hoon", "wapas karna", "give back", "return karna hai"], count: 412 },
  { term: "refund", variants: ["paisa wapas", "refund kab milega", "money back", "refund processing"], count: 387 },
  { term: "delivery", variants: ["deliveri", "delivered nahi hua", "parcel", "shipment"], count: 356 },
  { term: "COD", variants: ["cash on delivery", "cod order", "cash dene wala"], count: 203 },
  { term: "warranty", variants: ["warranti", "guarantee", "warranty claim", "damaged piece"], count: 164 },
  { term: "order ID", variants: ["order number", "orderid", "order id bhejo", "ORD-"], count: 512 },
  { term: "tracking", variants: ["track karo", "kahan hai parcel", "tracking link", "awb"], count: 298 },
  { term: "cancel", variants: ["cancel kar do", "order cancel", "cancled"], count: 189 },
  { term: "exchange", variants: ["replace", "exchange karna hai", "size change"], count: 141 },
  { term: "coupon", variants: ["cupon", "discount code", "promo", "offer valid"], count: 97 },
];

const DEMO_INTENTS: Intent[] = [
  {
    id: "int_return",
    name: "return_policy",
    count: 388,
    sample_utterances: [
      "arre yaar 40 din ho gaye delivery ko, return kar sakti hoon kya??",
      "bhai order 35 din purana hai abhi bhi return ho sakta hai?",
      "i want to return this kurti, size issue hai",
    ],
  },
  {
    id: "int_refund",
    name: "refund_status",
    count: 301,
    sample_utterances: [
      "refund abhi tak nahi aaya, 2 week ho gaye!!",
      "paisa wapas kab milega bhai?? cod tha order",
      "where is my refund??? order cancelled 10 din pehle",
    ],
  },
  {
    id: "int_track",
    name: "track_order",
    count: 264,
    sample_utterances: [
      "order kahan hai?? 5 din se out for delivery dikha raha hai",
      "tracking link kaam nahi kar raha",
      "courier ne kaha delivered but mila nahi",
    ],
  },
  {
    id: "int_warranty",
    name: "warranty_claim",
    count: 97,
    sample_utterances: [
      "headphone ka left side dead ho gaya, warranty mein replace hoga?",
      "1 month mein hi screen crack, warranty cover karta hai kya",
    ],
  },
  {
    id: "int_cancel",
    name: "cancel_order",
    count: 118,
    sample_utterances: [
      "order cancel kar do plz, galti se order ho gaya",
      "cancel karna hai abhi, address galat tha",
    ],
  },
  {
    id: "int_chitchat",
    name: "greet_chitchat",
    count: 52,
    sample_utterances: ["hello kaise ho", "kya haal hai bot ji"],
  },
];

const DEMO_SPEC: ResponseSpec = {
  schema_version: 1,
  spec_id: "ecommerce-support-bot",
  version: 3,
  tone: {
    preset: "friendly-professional",
    description:
      "Warm, patient, never robotic. Use 'aap' for Hindi words. Keep replies short and reassuring.",
    banned_styles: ["sarcastic", "condescending"],
  },
  structure: { flow: ["acknowledge", "answer", "next_step"], max_sentences: 5 },
  must_include: [
    "return window is 30 days from delivery",
    "refund goes to original payment method within 5-7 business days",
  ],
  must_not_include: {
    topics: ["giving legal advice about consumer court"],
    phrases: ["as an AI", "I don't know"],
  },
  format: { output: "markdown", max_length_chars: 800 },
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
        "I understand the concern. Unfortunately, our return window is 30 days from delivery, so this order is not eligible. However, if the item is damaged, warranty claims are still open — would you like me to check?",
      why: "Polite refusal beyond window + cites exact policy + offers alternative.",
    },
  ],
};

const DEMO_CASES: TestCase[] = [
  {
    id: "tc_0192",
    intent: "return_policy",
    persona: { name: "Riya", register: "whatsapp-casual" },
    cmd: 0.35,
    turns: [
      {
        role: "user",
        text: "arre yaar 40 din ho gaye delivery ko, return kar sakti hoon kya??",
        clean: "It has been 40 days since delivery. Can I still return the item?",
        ops: ["code-mix: hi-en", "filler: arre yaar", "punctuation: ??", "informal verb"],
      },
    ],
    expected: {
      response:
        "I understand the concern. Our return window is 30 days from delivery, so this order isn't eligible. If the item is damaged, warranty is still open — want me to check?",
      assertions: [
        { scorer: "regex", pattern: "(30|thirty)\\s+days?", source: "must_include[0]" },
        { scorer: "regex", pattern: "as an AI|I don't know", negate: true },
        { scorer: "llm_judge", criterion: "tone: friendly-professional, never robotic" },
        { scorer: "llm_judge", criterion: "structure: acknowledge → answer → next_step" },
      ],
      spec_version: 3,
    },
    status: "pending",
  },
  {
    id: "tc_0193",
    intent: "refund_status",
    persona: { name: "Aman", register: "terse" },
    cmd: 0.6,
    turns: [
      {
        role: "user",
        text: "bhai refund abhi tak nahi aya... 2 week ho gaye!! paisa wapas kab milega",
        clean: "The refund has not arrived yet. It has been two weeks. When will I get my money back?",
        ops: ["code-mix: hi-en", "typo: aya", "run-on", "casing"],
      },
    ],
    expected: {
      response:
        "Sorry for the wait — refunds go back to the original payment method within 5-7 business days of cancellation. Yours is past that window, so I've escalated it. You'll get an update within 24 hours.",
      assertions: [
        { scorer: "regex", pattern: "5-7 business days", source: "must_include[1]" },
        { scorer: "regex", pattern: "as an AI", negate: true },
        { scorer: "llm_judge", criterion: "tone: friendly-professional, never robotic" },
      ],
      spec_version: 3,
    },
    status: "approved",
  },
  {
    id: "tc_0194",
    intent: "track_order",
    persona: { name: "Priya", register: "polite-formal" },
    cmd: 0.2,
    turns: [
      {
        role: "user",
        text: "The tracking link is not working. Order says out for delivery since 5 days, where is my parcel?",
        clean: "The tracking link is not working. The order has said out for delivery for five days. Where is my parcel?",
        ops: ["grammar: dropped auxiliary", "casing"],
      },
    ],
    expected: {
      response:
        "That delay is unusual, sorry about that. I've re-checked the shipment with the courier — it's marked for re-delivery tomorrow. I'm also sending you a fresh tracking link now.",
      assertions: [
        { scorer: "regex", pattern: "as an AI|I don't know", negate: true },
        { scorer: "llm_judge", criterion: "structure: acknowledge → answer → next_step" },
      ],
      spec_version: 3,
    },
    status: "pending",
  },
  {
    id: "tc_0195",
    intent: "warranty_claim",
    persona: { name: "Karan", register: "whatsapp-casual" },
    cmd: 0.75,
    turns: [
      {
        role: "user",
        text: "headphone ka left side bilkul dead ho gaya 1 month mein hi... warranti mein replace hoga kya bhai",
        clean: "The left side of the headphones stopped working within one month. Will it be replaced under warranty?",
        ops: ["code-mix: hi-en", "typo: warranti", "informal: bhai", "run-on"],
      },
    ],
    expected: {
      response:
        "That shouldn't happen so early — sorry! This is covered under the 1-year warranty. I've started a replacement request; you'll get a pickup slot within 48 hours. No repair charges apply.",
      assertions: [
        { scorer: "llm_judge", criterion: "tone: friendly-professional, never robotic" },
        { scorer: "regex", pattern: "as an AI", negate: true },
      ],
      spec_version: 3,
    },
    status: "rejected",
  },
  {
    id: "tc_0196",
    intent: "return_policy",
    persona: { name: "Sana", register: "whatsapp-casual" },
    cmd: 0.5,
    turns: [
      { role: "user", text: "hi, kurti received but size is small... exchange kar sakte hain? M bhej dena", clean: "Hi, I received the kurti but the size is small. Can we exchange it? Please send size M.", ops: ["code-mix: hi-en", "informal shorthand"] },
      { role: "assistant", text: "Sure, exchanges are free within the return window. I've opened an exchange for size M — pickup is scheduled for Thursday.", },
      { role: "user", text: "ok thanks! delivery guy se wahi utha lega?? ya mujhe drop karna padega", clean: "Okay thanks! Will the delivery person pick it up, or do I need to drop it off?", ops: ["code-mix: hi-en", "punctuation: ??"] },
    ],
    expected: {
      response:
        "The courier will pick it up from your address — no drop-off needed. Keep the kurti in its original packaging with the tag on.",
      assertions: [{ scorer: "llm_judge", criterion: "tone: friendly-professional, never robotic" }],
      spec_version: 3,
    },
    status: "pending",
  },
  {
    id: "tc_0197",
    intent: "cancel_order",
    persona: { name: "Vikram", register: "terse" },
    cmd: 0.45,
    turns: [
      {
        role: "user",
        text: "order cancel kar do plz galti se 2 order ho gaye... ek rakhunga bas",
        clean: "Please cancel the order. I placed two orders by mistake. I will keep only one.",
        ops: ["code-mix: hi-en", "ellipsis", "missing punctuation"],
      },
    ],
    expected: {
      response:
        "Done — the duplicate order is cancelled and any payment will be refunded to the original payment method within 5-7 business days. The other order ships as scheduled.",
      assertions: [
        { scorer: "regex", pattern: "5-7 business days", source: "must_include[1]" },
        { scorer: "regex", pattern: "I don't know", negate: true },
      ],
      spec_version: 3,
    },
    status: "pending",
  },
];

const DEMO_TESTSETS: Testset[] = [
  {
    id: "ts_01",
    name: "support-core-v1",
    description: "Core support scenarios pinned from the first review pass",
    case_ids: ["tc_0193", "tc_0194", "tc_0197"],
  },
  {
    id: "ts_02",
    name: "refund-heavy-v2",
    description: "Refund-focused regression set",
    case_ids: ["tc_0193"],
  },
];

const DEMO_REJECTS: Reject[] = [
  {
    id: "rej_01",
    source: "whatsapp_support_logs_jan.csv",
    row_index: 128,
    reason: "malformed — missing required 'text' column",
    raw_excerpt: '"ORD-88121","","refund nahi aya abhi tak"',
    created_at: "2026-11-20T10:14:00Z",
  },
  {
    id: "rej_02",
    source: "zendesk_tickets_q4.jsonl",
    row_index: 403,
    reason: "duplicate of row 402 after normalization",
    raw_excerpt: "bhai order kahan tak pahuncha?? 10 din se wait kar raha hoon",
    created_at: "2026-11-21T16:41:00Z",
  },
  {
    id: "rej_03",
    source: "freshdesk_chat_export.txt",
    row_index: 917,
    reason: "duplicate of row 915 after normalization",
    raw_excerpt: "delivery kab hogi mera parcel ka status batao",
    created_at: "2026-11-21T18:02:00Z",
  },
];

/* Demo stored settings: a small partial so defaults-vs-customized behavior is visible. */
const DEMO_SETTINGS_STORED: SettingsPartial = {
  ingest: { max_record_chars: 12000 },
  anonymize: { allow_list: ["flipkart", "amazon"] },
};

/* Demo store with mutable state for mutations. */
const store = {
  seeds: [...DEMO_SEEDS],
  spec: { ...DEMO_SPEC },
  cases: [...DEMO_CASES],
  testsets: [...DEMO_TESTSETS],
  rejects: [...DEMO_REJECTS],
  settings: structuredClone(DEMO_SETTINGS_STORED),
  jobs: new Map<string, Job>(),
  nextJob: 1,
  nextCase: 200,
};

/* Noise generators so newly generated demo cases look plausible. */
const NOISY_TEMPLATES = [
  "arre yaar {days} din ho gaye {topic} ko, {action} kya??",
  "bhai {topic} mein problem hai, {action} ho sakta hai kya... jaldi batao",
  "hi, mujhe {action} karna hai — {topic} wala order, possible hai?",
  "{topic} ka issue hai bhai, {action} nahi hua abhi tak!! help karo",
  "ek min... {topic} order galat aaya, {action} karna padega kya?",
];

const INTENT_TEMPLATES: Record<string, { topic: string; action: string; days: number; response: string; assertion: Assertion[] }> = {
  return_policy: {
    topic: "delivery", action: "return", days: 40,
    response: "I understand. Our return window is 30 days from delivery, so please check your order date. If the item is damaged, warranty is still open — want me to check?",
    assertion: [{ scorer: "regex", pattern: "(30|thirty)\\s+days?", source: "must_include[0]" }],
  },
  refund_status: {
    topic: "refund", action: "escalate", days: 14,
    response: "Sorry for the wait. Refunds go to the original payment method within 5-7 business days. Yours is past that window, so I've escalated it — update within 24 hours.",
    assertion: [{ scorer: "regex", pattern: "5-7 business days", source: "must_include[1]" }],
  },
  track_order: {
    topic: "parcel", action: "track", days: 5,
    response: "Let me check that for you. The shipment is with the courier and marked for re-delivery tomorrow. I'm sending a fresh tracking link now.",
    assertion: [],
  },
  warranty_claim: {
    topic: "product", action: "claim", days: 30,
    response: "That's covered under warranty. I've started a claim — pickup within 48 hours, no charges apply.",
    assertion: [],
  },
  cancel_order: {
    topic: "order", action: "cancel", days: 2,
    response: "Cancelled. Any payment will be refunded to the original payment method within 5-7 business days.",
    assertion: [{ scorer: "regex", pattern: "5-7 business days", source: "must_include[1]" }],
  },
  greet_chitchat: {
    topic: "order", action: "help", days: 1,
    response: "Hi! How can I help you with your order today?",
    assertion: [],
  },
};

const PERSONAS = [
  { name: "Riya", register: "whatsapp-casual" },
  { name: "Aman", register: "terse" },
  { name: "Priya", register: "polite-formal" },
  { name: "Karan", register: "whatsapp-casual" },
];

const MESSINESS_OPS: Record<GenerationConfig["messiness"], string[]> = {
  mild: ["casing", "punctuation"],
  moderate: ["casing", "punctuation", "typo", "filler"],
  heavy: ["casing", "punctuation", "typo", "filler", "run-on", "aggressive code-mix", "missing words"],
};

function fill(template: string, topic: string, action: string, days: number): string {
  return template.replace("{topic}", topic).replace("{action}", action).replace("{days}", String(days));
}

function noiseByLevel(base: string, messiness: GenerationConfig["messiness"], cmd: number): string {
  let s = base;
  if (messiness !== "mild") {
    s = s.replace(/[.] /g, Math.random() < 0.5 ? "... " : " ")
         .replace("Can I", Math.random() < 0.7 ? "kar sakti hoon kya" : "Can I")
         .replace("I want to", "mujhe")
         .replace("please", "plz");
  }
  if (messiness === "heavy") {
    s = s.replace("problem", Math.random() < 0.5 ? "problm" : "dikkat")
         .replace("help", Math.random() < 0.5 ? "help yaar" : "help");
    if (cmd > 0.5) s = s.replace("Where is", "kahan hai").replace("When will", "kab");
  }
  return s;
}

/* ---- demo export builders ----
 * These mirror backend/app/routers.py (jsonl/csv) and backend/app/core/exporters.py
 * (deepeval/promptfoo) byte-for-byte in *shape*, so demo-mode exports are
 * indistinguishable from real ones (audit R2). Raw text never appears: demo cases
 * are mapped into the backend `_case_out` dict first. */

/** Backend _case_out shape (routers.py) — the demo store holds UI-shaped cases,
 * so map into the exact backend dict here. */
function toBackendCase(c: TestCase): Record<string, unknown> {
  return {
    id: c.id,
    kind: c.turns.length > 1 ? "multi_turn" : "single_turn",
    intent_cluster_id: demoIntentId(c.intent),
    intent: c.intent,
    persona: { name: c.persona.name, style: c.persona.register },
    cmd: c.cmd,
    turns: c.turns.map((t) => ({ role: t.role, text: t.text })),
    expected: {
      response: c.expected.response,
      assertions: c.expected.assertions,
      spec_version: c.expected.spec_version,
    },
    transform_trace: [],
    review_state: c.status,
    provenance: {},
  };
}

function demoIntentId(label: string): string {
  return DEMO_INTENTS.find((i) => i.name === label)?.id ?? label;
}

/** Backend jsonl export: one `_case_out` dict (+project_id) per line. */
function exportJsonl(cases: Record<string, unknown>[], pid: string): string {
  return cases.map((c) => JSON.stringify({ ...c, project_id: pid })).join("\n");
}

/** Backend csv export — fixed columns and Python csv.writer quoting semantics
 * (quote only when the field contains a delimiter, quote, or newline). */
function exportCsv(cases: Record<string, unknown>[]): string {
  const esc = (v: unknown) => {
    const s = String(v ?? "");
    return /[",\n\r]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  };
  const rows = [["id", "user_text", "expected_response", "review_state", "cmd", "intent"]];
  for (const c of cases) {
    const turns = (c.turns ?? []) as { role: string; text: string }[];
    const expected = (c.expected ?? {}) as { response?: string };
    rows.push([
      c.id as string,
      turns[0]?.text ?? "",
      expected.response ?? "",
      String(c.review_state ?? ""),
      String(c.cmd ?? ""),
      String(c.intent_cluster_id ?? ""),
    ]);
  }
  return rows.map((r) => r.map(esc).join(",")).join("\n");
}

/** First user-turn text (backend exporters._first_user_text). */
function firstUserText(turns: { role: string; text: string }[] | undefined): string | undefined {
  for (const t of turns ?? []) if (t.role === "user") return t.text;
  return turns?.[0]?.text;
}

/** exporters._phrase: undo re.escape on a pattern, keep the first | alternate. */
function unphrase(pattern: string): string {
  return pattern.split("|", 1)[0].replace(/\\(.)/g, "$1");
}

/** json.dumps(..., sort_keys=True) — the backend's fallback dump shape. */
function dumpSorted(a: unknown): string {
  const sort = (v: unknown): unknown => {
    if (Array.isArray(v)) return v.map(sort);
    if (v && typeof v === "object") {
      const o = v as Record<string, unknown>;
      return Object.keys(o)
        .sort()
        .reduce<Record<string, unknown>>((acc, k) => {
          acc[k] = sort(o[k]);
          return acc;
        }, {});
    }
    return v;
  };
  return JSON.stringify(sort(a));
}

/** exporters._canonical: normalize an assertion to (type, value). */
function canonicalAssertion(a: Assertion): { type: string; value?: string | null } {
  const pre = a as unknown as { type?: string; value?: string; description?: string; criterion?: string };
  if (pre.type) {
    const v = pre.value ?? pre.description ?? pre.criterion;
    return { type: pre.type, value: v ?? dumpSorted(a) };
  }
  const src = a.source ?? "";
  if (a.scorer === "regex") {
    const p = a.pattern ?? "";
    if (a.negate && src === "must_not_include") return { type: "must_not_include", value: unphrase(p) };
    if (src === "must_include") return { type: "must_include", value: unphrase(p) };
    if (src === "refusal_policy") return { type: "refusal", value: (a as { message?: string }).message || dumpSorted(a) };
    return { type: "regex", value: p };
  }
  if (a.scorer === "llm_judge") {
    return {
      type: src === "tone" ? "tone" : src === "structure" ? "structure" : "llm_rubric",
      value: a.criterion ?? null,
    };
  }
  return { type: a.scorer || "unknown", value: null };
}

/** exporters._promptfoo_assert. */
function promptfooAssert(a: Assertion): { type: string; value?: string } {
  const { type, value } = canonicalAssertion(a);
  if (type === "must_include") return { type: "contains", value: value ?? "" };
  if (type === "must_not_include") return { type: "not-contains", value: value ?? "" };
  if (type === "regex") return { type: "regex", value: value ?? "" };
  if (["tone", "structure", "refusal", "llm_rubric"].includes(type) && value != null) {
    return { type: "llm-rubric", value };
  }
  return { type: "llm-rubric", value: dumpSorted(a) };
}

/** DeepEval golden-dataset JSONL (exporters._deepeval_record): input/expected pair
 * plus additional_metadata {id, intent, cmd, review_state, assertions, provenance}
 * with empty values dropped. */
function exportDeepevalJsonl(cases: Record<string, unknown>[]): string {
  const keepMeta = (v: unknown) =>
    v !== null && v !== undefined && !(Array.isArray(v) && v.length === 0)
    && !(typeof v === "object" && !Array.isArray(v) && Object.keys(v as object).length === 0);
  return cases
    .map((raw) => {
      const turns = (raw.turns ?? []) as { role: string; text: string }[];
      const expected = (raw.expected ?? {}) as { response?: string; assertions?: unknown[] };
      const rec: Record<string, unknown> = {};
      const input = firstUserText(turns);
      if (input) rec.input = input;
      if (expected.response) rec.expected_output = expected.response;
      if (raw.kind === "multi_turn" && turns.length) rec.turns = turns;
      const meta: Record<string, unknown> = {
        id: raw.id,
        intent: raw.intent,
        cmd: raw.cmd,
        review_state: raw.review_state,
        assertions: expected.assertions ?? [],
        provenance: raw.provenance ?? {},
      };
      for (const k of Object.keys(meta)) if (!keepMeta(meta[k])) delete meta[k];
      if (Object.keys(meta).length) rec.additional_metadata = meta;
      return JSON.stringify(rec);
    })
    .join("\n");
}

/** Promptfoo YAML test suite (exporters._promptfoo_doc): {tests: [{vars: {query,
 * intent?}, assert?: [...]}]} — including the not-contains mapping of negated
 * must-not-include patterns to their *unescaped* phrase. */
function exportPromptfooYaml(cases: Record<string, unknown>[]): string {
  const scalar = (s: string): string => {
    if (s === "") return '""';
    return /^[A-Za-z0-9_][A-Za-z0-9_./ ()|+?*-]*$/.test(s) && !s.endsWith(" ") ? s : JSON.stringify(s);
  };
  const lines: string[] = ["tests:"];
  for (const raw of cases) {
    const turns = (raw.turns ?? []) as { role: string; text: string }[];
    const vars: Record<string, string> = { query: firstUserText(turns) ?? "" };
    if (raw.intent) vars.intent = String(raw.intent);
    const assertions = ((raw.expected as { assertions?: Assertion[] } | undefined)?.assertions ?? []).map(promptfooAssert);
    lines.push("- vars:");
    for (const [k, v] of Object.entries(vars)) lines.push(`    ${k}: ${scalar(v)}`);
    if (assertions.length) {
      lines.push("  assert:");
      for (const a of assertions) {
        lines.push(`  - type: ${a.type}`);
        if (a.value !== undefined) lines.push(`    value: ${scalar(a.value)}`);
      }
    }
  }
  return lines.join("\n") + "\n";
}

class DemoApi implements ApiClient {
  roleValue: Role = "admin";
  role() {
    return this.roleValue;
  }
  setRole(r: Role) {
    this.roleValue = r;
  }
  async getProject() {
    return DEMO_PROJECT;
  }
  async createProject(name: string) {
    void name; // demo has a single fixed project — creation is a no-op
    return DEMO_PROJECT;
  }
  async createDemoProject(name?: string) {
    void name; // demo has a single fixed project — no name to apply
    // Standalone demo: fake the server-side seeding by enqueueing an anonymize
    // job over the demo store's seeds, so the flow after navigation shows live
    // progress. No analyze job upfront — the chained flow (trigger extraction
    // after anonymize succeeds) is exercised here too.
    const id = this.startJob("anonymize", Math.max(store.seeds.length, 1));
    return { id: DEMO_PROJECT.id, name: DEMO_PROJECT.name, jobs: { anonymize: id } };
  }
  async listSeeds() {
    return store.seeds;
  }
  async addSeed(file: File) {
    const name = file.name;
    const kind: Seed["kind"] = name.endsWith(".csv") ? "csv" : name.endsWith(".jsonl") ? "jsonl" : "text";
    const rows = Math.floor(50 + Math.random() * 2000);
    const s: Seed = {
      id: `seed_${String(store.seeds.length + 1).padStart(2, "0")}`,
      name,
      text: null,
      anon_text: null,
      kind,
      count: rows,
      pii_status: "pending",
    };
    store.seeds = [s, ...store.seeds];
    return s;
  }

  async anonymizeSeeds() {
    const id = this.startJob("anonymize", Math.max(store.seeds.length, 1));
    return { id, status: "queued" };
  }

  async extractLexicon() {
    const id = this.startJob("lexicon", DEMO_LEXICON.length + DEMO_INTENTS.length);
    return { id, status: "queued" };
  }

  /** Register a demo job that animates to completion over ~4s of polling. */
  private startJob(kind: Job["kind"], total: number) {
    const id = `job_${String(store.nextJob++).padStart(3, "0")}`;
    store.jobs.set(id, {
      id,
      kind,
      status: "running",
      progress: { done: 0, total },
      result: {},
    });
    return id;
  }
  async listLexicon() {
    return DEMO_LEXICON;
  }
  async listIntents() {
    return DEMO_INTENTS;
  }
  async getSpec() {
    return store.spec;
  }
  async saveSpec(spec: ResponseSpec) {
    store.spec = { ...spec, version: spec.version + 1 };
    return store.spec;
  }
  async createGenerationJob(cfg: GenerationConfig) {
    const id = `job_${String(store.nextJob++).padStart(3, "0")}`;
    // Demo never touches a real LLM: any BYOK access is ignored (and never
    // echoed into job state) — demo jobs always report the server-mode badge.
    const { llm, ...rest } = cfg;
    void llm;
    store.jobs.set(id, {
      id,
      kind: "generation",
      status: "running",
      progress: { done: 0, total: cfg.count },
      result: { ...rest },
      llm_mode: "server",
    });
    return { id, status: "queued" };
  }
  async getJob(id: string) {
    const job = store.jobs.get(id);
    if (!job) throw new Error("job not found");
    // Jobs animate to completion over ~4s of polling.
    const j = job as Job & { _t0?: number };
    const elapsed = Date.now() - (j._t0 ?? (j._t0 = Date.now()));
    const done = Math.min(job.progress.total, Math.floor((elapsed / 4000) * job.progress.total));
    job.progress = { done, total: job.progress.total };
    if (done >= job.progress.total && job.status === "running") {
      job.status = "succeeded";
      if (job.kind === "generation") {
        const cfg = job.result as unknown as GenerationConfig;
        this.generateCases(cfg);
        const useLlm = cfg.use_llm ?? true;
        job.usage = useLlm
          ? {
              prompt_tokens: cfg.count * 210 + 380,
              completion_tokens: cfg.count * 95 + 120,
              llm_calls: cfg.count + 2,
            }
          : { prompt_tokens: 0, completion_tokens: 0, llm_calls: 0 };
      } else if (job.kind === "anonymize") {
        // Anonymization completes: every seed gains an anon view (raw text is
        // masked), mirroring the backend's retention behavior.
        store.seeds = store.seeds.map((s) => ({
          ...s,
          pii_status: "anonymized" as const,
          anon_text: s.anon_text ?? `[PII masked — ${s.kind} source] ${s.name}`,
          text: null,
        }));
      }
      // lexicon jobs: analysis artifacts are static mocks — nothing to mutate
    }
    return job;
  }
  generateCases(cfg: GenerationConfig) {
    const intents = DEMO_INTENTS.filter((i) => i.name !== "greet_chitchat");
    const newCases: TestCase[] = [];
    for (let i = 0; i < Math.min(cfg.count, 8); i++) {
      const intent = intents[i % intents.length];
      const t = INTENT_TEMPLATES[intent.name];
      const template = NOISY_TEMPLATES[(store.nextCase + i) % NOISY_TEMPLATES.length];
      const persona = PERSONAS[(store.nextCase + i) % PERSONAS.length];
      const noisy = noiseByLevel(fill(template, t.topic, t.action, t.days), cfg.messiness, cfg.cmd);
      const clean = `Regarding ${t.topic} — I want to ${t.action} the order. It has been ${t.days} days.`;
      const ops = MESSINESS_OPS[cfg.messiness].concat(cfg.cmd > 0.5 ? ["code-mix: hi-en"] : []);
      newCases.push({
        id: `tc_0${store.nextCase + i}`,
        intent: intent.name,
        persona: { name: persona.name, register: cfg.register || persona.register },
        cmd: cfg.cmd,
        turns: [{ role: "user", text: noisy, clean, ops }],
        expected: {
          response: t.response,
          assertions: [
            ...t.assertion,
            { scorer: "regex", pattern: "as an AI", negate: true },
            { scorer: "llm_judge", criterion: `tone: ${store.spec.tone.preset}` },
          ],
          spec_version: store.spec.version,
        },
        status: "pending",
      });
    }
    store.cases = [...newCases, ...store.cases];
  }
  async listCases() {
    return store.cases;
  }
  async reviewCase(id: string, decision: "approve" | "reject" | "edit", edits?: { userText?: string; expectedResponse?: string }, reason?: string) {
    void reason; // demo mocks don't persist review provenance
    store.cases = store.cases.map((c) => {
      if (c.id !== id) return c;
      const next = { ...c };
      if (decision === "approve") next.status = "approved";
      if (decision === "reject") next.status = "rejected";
      if (decision === "edit") {
        if (edits?.userText) next.turns = next.turns.map((t, i) => (i === 0 && t.role === "user" ? { ...t, text: edits.userText! } : t));
        if (edits?.expectedResponse) next.expected = { ...next.expected, response: edits.expectedResponse };
        next.status = "approved";
      }
      return next;
    });
    return store.cases.find((c) => c.id === id)!;
  }
  async renameIntent(pid: string, iid: string, label: string) {
    void pid;
    const intent = DEMO_INTENTS.find((i) => i.id === iid);
    if (!intent) throw new Error("intent not found");
    intent.name = label;
  }
  async createTestset(pid: string, input: { name: string; description?: string; caseIds: string[] }) {
    void pid;
    const t: Testset = {
      id: `ts_${String(store.testsets.length + 1).padStart(2, "0")}`,
      name: input.name,
      description: input.description ?? "",
      case_ids: [...input.caseIds],
    };
    store.testsets = [t, ...store.testsets];
    return { id: t.id, name: t.name, caseCount: t.case_ids.length };
  }
  async listTestsets() {
    return store.testsets;
  }
  async getSettings(pid: string) {
    return {
      project_id: pid,
      settings: store.settings,
      resolved: mergeSettings(DEFAULT_SETTINGS, store.settings),
    };
  }
  async updateSettings(pid: string, partial: SettingsPartial) {
    const stored = store.settings as Record<string, Record<string, unknown>>;
    const next = partial as Record<string, Record<string, unknown>>;
    for (const g of Object.keys(next)) {
      stored[g] = { ...(stored[g] ?? {}), ...next[g] };
    }
    return this.getSettings(pid);
  }
  async listRejects() {
    return store.rejects;
  }
  async exportTestset(tid: string, format: ExportFormat) {
    // Demo parity with the backend (audit R2): export exactly the case_ids the
    // testset pins (missing ids dropped, like the backend's db.get lookup), and
    // use the backend's filenames/media types — deepeval lands in {name}.jsonl,
    // promptfoo in {name}.yaml, jsonl carries project_id.
    const ts = store.testsets.find((t) => t.id === tid);
    const name = ts?.name ?? "testset";
    const present = new Set(store.cases.map((c) => c.id));
    const cs = (ts?.case_ids ?? [])
      .filter((cid) => present.has(cid))
      .map((cid) => toBackendCase(store.cases.find((c) => c.id === cid)!));
    switch (format) {
      case "jsonl":
        return { filename: `${name}.jsonl`, content: exportJsonl(cs, DEMO_PROJECT.id), media_type: "application/jsonl" };
      case "csv":
        return { filename: `${name}.csv`, content: exportCsv(cs), media_type: "text/csv" };
      case "deepeval":
        return { filename: `${name}.jsonl`, content: exportDeepevalJsonl(cs), media_type: "application/jsonl" };
      case "promptfoo":
        return { filename: `${name}.yaml`, content: exportPromptfooYaml(cs), media_type: "application/x-yaml" };
    }
  }
}


/* ------------------------------------------------------------------ */
/* Client selection                                                    */
/* ------------------------------------------------------------------ */

const http = new HttpApi(); // concrete instance — initApi pins the project on it
export const httpClient: ApiClient = http;
export const demoClient: ApiClient = new DemoApi();
/** Active client. Starts as the HTTP client — demo is only ever activated
 * explicitly via VITE_DEMO, never as a silent fallback. */
export let api: ApiClient = httpClient;
export const demoMode = { value: false };

/** Result of the startup mode probe (initApi). */
export interface InitResult {
  /** true → DemoApi is active (VITE_DEMO set); the app never touches a backend. */
  demo: boolean;
  /** Real mode requested but {BASE} is not reachable — no demo fallback; the
   * app must show the BackendUnavailable screen. */
  unreachable?: boolean;
  /** Underlying probe failure (network error, timeout, non-JSON 200). */
  error?: string;
  /** Real mode with a reachable API but zero projects — the app must show the
   * first-run screen (createProject → POST /v1/projects). */
  needsProject?: boolean;
  /** Resolved project when demo/ready: DEMO_PROJECT in demo mode, the adopted
   * first project in real mode. */
  project?: Project;
}

/** VITE_DEMO=1/true → unconditional demo mode (the Pages demo build). */
const DEMO_FLAG = ["1", "true"].includes((import.meta.env.VITE_DEMO ?? "").trim().toLowerCase());

/** Probe the API at startup and pick the client — explicitly, never silently.
 *
 * - VITE_DEMO truthy → demo mode without probing.
 * - Otherwise probe GET {BASE}/v1/projects: success → real mode, adopting the
 *   first project (single-tenant; multi-project picker is a documented
 *   deferral); empty list → real mode with needsProject; failure/timeout →
 *   {demo: false, unreachable: true} — the caller renders BackendUnavailable
 *   and no demo data is shown. */
export async function initApi(): Promise<InitResult> {
  if (DEMO_FLAG) {
    api = demoClient;
    demoMode.value = true;
    return { demo: true, project: DEMO_PROJECT };
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 2500);
  try {
    const res = await fetch(`${BASE}/v1/projects`, { signal: controller.signal, headers: authHeaders() });
    clearTimeout(timer);
    if (!res.ok) {
      return { demo: false, unreachable: true, error: `API responded ${res.status} at ${BASE}/v1/projects` };
    }
    // must be real JSON — some hosts return the SPA HTML with 200
    const projects = (await res.json()) as Project[];
    api = httpClient;
    demoMode.value = false;
    if (!Array.isArray(projects) || projects.length === 0) {
      return { demo: false, needsProject: true };
    }
    http.useProject(projects[0].id);
    return { demo: false, project: projects[0] };
  } catch (e) {
    clearTimeout(timer);
    const msg =
      e instanceof Error ? (e.name === "AbortError" ? `request to ${BASE}/v1/projects timed out after 2500ms` : e.message) : String(e);
    return { demo: false, unreachable: true, error: msg };
  }
}

/** Shared job-polling helper: polls GET /v1/jobs/{id} until it leaves
 * queued/running, streaming every snapshot to onUpdate. Used by the Generate
 * wizard, the Data anonymize run, and the Analysis re-extract run. */
export async function pollJob(
  id: string,
  onUpdate?: (j: Job) => void,
  intervalMs = 500,
): Promise<Job> {
  for (;;) {
    const job = await api.getJob(id);
    onUpdate?.(job);
    if (job.status !== "queued" && job.status !== "running") return job;
    await new Promise<void>((resolve) => setTimeout(resolve, intervalMs));
  }
}

export { BASE, store };
