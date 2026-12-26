import { type ReactNode, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useParams } from "react-router-dom";
import {
  api,
  DEFAULT_SETTINGS,
  REGISTERS,
  VARIANT_MODES,
  type AnalyzeSettings,
  type AnonymizeSettings,
  type GenerationSettings,
  type IngestSettings,
  type PrivacySettings,
  type SettingsDoc,
  type SettingsPartial,
  type TransformOps,
  type TransformSettings,
} from "../api";
import { Badge, Button, Card, Empty, Hint } from "../ui";

const ENTITY_TYPES = DEFAULT_SETTINGS.anonymize.entity_types;
const LANGUAGE_PAIRS = ["hi-en", "en"];
const EMBEDDING_BACKENDS = ["auto", "model2vec", "tfidf"];
const FORMATS = ["jsonl", "csv"];

/** Ops values a named preset stands for (mirrors the backend schema defaults,
 * which mirror transforms.PRESETS) — switch to "custom" to edit freely. */
const PRESET_OPS: Record<"mild" | "moderate" | "heavy", TransformOps> = {
  mild: {
    typos: { probability: 1.0, intensity: 0.05 },
    grammar: { probability: 0.2, intensity: 0.2 },
    code_mix: { probability: 1.0, intensity: 0.5 },
    register: { probability: 1.0, intensity: 0.5 },
    mangle: { probability: 0.3, intensity: 0.5 },
  },
  moderate: {
    typos: { probability: 1.0, intensity: 0.15 },
    grammar: { probability: 0.5, intensity: 0.5 },
    code_mix: { probability: 1.0, intensity: 1.0 },
    register: { probability: 1.0, intensity: 0.5 },
    mangle: { probability: 0.6, intensity: 0.5 },
  },
  heavy: {
    typos: { probability: 1.0, intensity: 0.3 },
    grammar: { probability: 0.8, intensity: 0.8 },
    code_mix: { probability: 1.0, intensity: 1.3 },
    register: { probability: 1.0, intensity: 0.5 },
    mangle: { probability: 1.0, intensity: 0.5 },
  },
};

const OP_ROWS: { key: keyof TransformOps; label: string; intensity: boolean }[] = [
  { key: "typos", label: "Typos", intensity: true },
  { key: "grammar", label: "Grammar", intensity: true },
  { key: "code_mix", label: "Code-mix", intensity: true },
  { key: "register", label: "Register shift", intensity: true },
  { key: "mangle", label: "Mangle", intensity: true },
];

const GROUPS: (keyof SettingsDoc)[] = ["ingest", "anonymize", "analyze", "generation", "transform", "export", "privacy"];

/** One-line plain-language summary shown on each collapsible section header. */
const GROUP_SUMMARIES: Record<keyof SettingsDoc, string> = {
  ingest: "Size limits for uploaded records.",
  anonymize: "Which personal-data types get masked, and how aggressively.",
  analyze: "How vocabulary and intent extraction work — expert tuning.",
  generation: "Pre-fills the Generate screen; per-run choices there override this.",
  transform: "How much realistic noise (typos, grammar, code-mix) gets applied.",
  export: "Default download format.",
  privacy: "How long raw upload text is kept before deletion.",
};

const RETAIN_RAW: PrivacySettings["retain_raw"][] = ["never", "until_curated", "forever"];

/** One-line plain-language description for each raw-text retention choice. */
const RETAIN_RAW_DESC: Record<PrivacySettings["retain_raw"], string> = {
  never: "Never keep it — raw upload text is dropped as soon as PII scanning finishes.",
  until_curated: "Keep it (encrypted) until the project is curated, then purge it.",
  forever: "Keep it forever — raw text stays available for re-runs and audits.",
};

/** Deep equality that ignores object key order. */
function same(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((x, i) => same(x, b[i]));
  if (a && b && typeof a === "object" && typeof b === "object") {
    const ka = Object.keys(a as object);
    const kb = Object.keys(b as object);
    return ka.length === kb.length && ka.every((k) => same((a as Record<string, unknown>)[k], (b as Record<string, unknown>)[k]));
  }
  return false;
}

function fmtDefault(v: unknown): string {
  if (Array.isArray(v)) return v.length ? v.join(", ") : "none";
  if (typeof v === "boolean") return v ? "on" : "off";
  if (v === null) return "not set";
  return String(v);
}

/** Field label with a hint of the default, shown while the value still equals it. */
function Fld({
  label,
  def,
  cur,
  children,
  hint,
  tip,
}: {
  label: string;
  def?: unknown;
  cur?: unknown;
  children: ReactNode;
  hint?: string;
  tip?: string;
}) {
  return (
    <div className="field">
      <label className="fld">
        {label}
        {tip && <Hint text={tip} />}
        {def !== undefined && cur !== undefined && same(cur, def) && (
          <span className="def-hint"> · default {fmtDefault(def)}</span>
        )}
      </label>
      {children}
      {hint && <div className="def-hint" style={{ marginTop: 4 }}>{hint}</div>}
    </div>
  );
}

function NumField({
  label,
  value,
  def,
  onChange,
  min,
  max,
  step,
  hint,
  tip,
}: {
  label: string;
  value: number;
  def: number;
  onChange: (n: number) => void;
  min?: number;
  max?: number;
  step?: number;
  hint?: string;
  tip?: string;
}) {
  return (
    <Fld label={label} def={def} cur={value} hint={hint} tip={tip}>
      <input type="number" min={min} max={max} step={step} value={value} onChange={(e) => onChange(Number(e.target.value))} />
    </Fld>
  );
}

function Toggle({ label, value, def, onChange }: { label: string; value: boolean; def: boolean; onChange: (b: boolean) => void }) {
  return (
    <Fld label={label} def={def} cur={value}>
      <div className="segmented">
        <button className={value ? "on" : ""} onClick={() => onChange(true)}>
          On
        </button>
        <button className={!value ? "on" : ""} onClick={() => onChange(false)}>
          Off
        </button>
      </div>
    </Fld>
  );
}

function SelectField({
  label,
  value,
  def,
  cur,
  options,
  onChange,
  hint,
  tip,
}: {
  label: string;
  value: string;
  def?: unknown;
  cur?: unknown;
  options: string[];
  onChange: (v: string) => void;
  hint?: string;
  tip?: string;
}) {
  return (
    <Fld label={label} def={def} cur={cur} hint={hint} tip={tip}>
      <select value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map((o) => (
          <option key={o}>{o}</option>
        ))}
      </select>
    </Fld>
  );
}

/** Clickable collapsible header for a settings group: chevron, title,
 *  one-line summary, and a badge while the group has unsaved changes. */
function SectionHead({
  label,
  summary,
  open,
  changedNow,
  onToggle,
}: {
  label: string;
  summary: string;
  open: boolean;
  changedNow: boolean;
  onToggle: () => void;
}) {
  return (
    <span
      className="row-flex"
      style={{ cursor: "pointer", userSelect: "none", alignItems: "flex-start" }}
      onClick={onToggle}
    >
      <span style={{ width: 14, flex: "none" }}>{open ? "▾" : "▸"}</span>
      <span>
        {label}
        <span style={{ display: "block", fontWeight: 400, fontSize: "0.82rem", color: "var(--muted)", marginTop: 2 }}>
          {summary}
        </span>
      </span>
      {changedNow && <Badge tone="info">changed</Badge>}
    </span>
  );
}

export default function Settings() {
  const { pid } = useParams();
  const qc = useQueryClient();
  const settings = useQuery({
    queryKey: ["settings", pid],
    queryFn: () => api.getSettings(pid!),
    enabled: !!pid,
  });
  const [draft, setDraft] = useState<SettingsDoc | null>(null);
  const [baseline, setBaseline] = useState<SettingsDoc | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  // Collapsible sections: explicit open/closed toggles live here; groups with
  // unsaved changes are forced open so the edits stay visible.
  const [openGroups, setOpenGroups] = useState<Record<string, boolean>>({});

  useEffect(() => {
    if (settings.data && !draft) {
      // Deliberate query→state sync: seed the editable draft from the server
      // copy exactly once, when it first arrives (draft is null until then).
      // eslint-disable-next-line react-hooks/set-state-in-effect
      setDraft(structuredClone(settings.data.resolved));
      setBaseline(structuredClone(settings.data.resolved));
    }
  }, [settings.data, draft]);

  const changed = useMemo(() => {
    if (!draft || !baseline) return [] as (keyof SettingsDoc)[];
    return GROUPS.filter((g) => !same(draft[g], baseline[g]));
  }, [draft, baseline]);

  const toggleGroup = (g: keyof SettingsDoc) => setOpenGroups((o) => ({ ...o, [g]: !o[g] }));
  // A group the user modified stays open so the changes remain visible.
  const isOpen = (g: keyof SettingsDoc) => changed.includes(g) || !!openGroups[g];

  const save = useMutation({
    mutationFn: (partial: SettingsPartial) => api.updateSettings(pid!, partial),
    onSuccess: (res, vars) => {
      setDraft(structuredClone(res.resolved));
      setBaseline(structuredClone(res.resolved));
      const groups = Object.keys(vars).map((g) => g.charAt(0).toUpperCase() + g.slice(1));
      setMsg(`Saved ${groups.join(", ")} — now the project default.`);
      setErr(null);
      qc.invalidateQueries({ queryKey: ["settings"] });
    },
    onError: (e) => {
      setErr(e instanceof Error ? e.message : String(e));
      setMsg(null);
    },
  });

  if (settings.isError) {
    return (
      <div>
        <h1>Advanced settings</h1>
        <p>Could not load settings: {settings.error instanceof Error ? settings.error.message : String(settings.error)}</p>
      </div>
    );
  }
  if (!draft) {
    return (
      <div>
        <h1>Advanced settings</h1>
        <p>Defaults for every pipeline stage. The guided screens start from these defaults — anything you choose during a run wins.</p>
        <Empty>{settings.isLoading ? "Loading…" : "No settings available."}</Empty>
      </div>
    );
  }

  const d = draft;
  const setIngest = (patch: Partial<IngestSettings>) => setDraft({ ...d, ingest: { ...d.ingest, ...patch } });
  const setAnon = (patch: Partial<AnonymizeSettings>) => setDraft({ ...d, anonymize: { ...d.anonymize, ...patch } });
  const setAna = (patch: Partial<AnalyzeSettings>) => setDraft({ ...d, analyze: { ...d.analyze, ...patch } });
  const setGen = (patch: Partial<GenerationSettings>) => setDraft({ ...d, generation: { ...d.generation, ...patch } });
  const setTf = (patch: Partial<TransformSettings>) => setDraft({ ...d, transform: { ...d.transform, ...patch } });
  const setOps = (patch: Partial<TransformOps>) => setTf({ ops: { ...d.transform.ops, ...patch } });
  const setPriv = (patch: Partial<PrivacySettings>) => setDraft({ ...d, privacy: { ...d.privacy, ...patch } });

  const setOpValue = (key: keyof TransformOps, patch: Record<string, number>) => {
    const cur = d.transform.ops[key] as Record<string, number>;
    setOps({ [key]: { ...cur, ...patch } } as Partial<TransformOps>);
  };

  const choosePreset = (p: TransformSettings["preset"]) => {
    if (p === "custom") setTf({ preset: "custom" });
    else setTf({ preset: p, ops: structuredClone(PRESET_OPS[p]) });
  };

  const toggleEntity = (t: string) =>
    setAnon({
      entity_types: d.anonymize.entity_types.includes(t)
        ? d.anonymize.entity_types.filter((x) => x !== t)
        : [...d.anonymize.entity_types, t],
    });
  const entityChoices = [...new Set([...ENTITY_TYPES, ...d.anonymize.entity_types])];

  const doSave = () => {
    if (!changed.length) return;
    const partial: SettingsPartial = {};
    for (const g of changed) (partial as Record<string, unknown>)[g] = d[g];
    save.mutate(partial);
  };

  const revert = () => {
    if (!baseline) return;
    setDraft(structuredClone(baseline));
    setMsg(null);
    setErr(null);
  };

  const opsLocked = d.transform.preset !== "custom";

  return (
    <div>
      <div className="row-flex" style={{ justifyContent: "space-between", marginBottom: 8 }}>
        <div>
          <h1 style={{ marginBottom: 2 }}>Advanced settings</h1>
          <p style={{ marginBottom: 0 }}>
            Defaults for every pipeline stage. The guided screens start from these defaults — anything you choose
            during a run wins.
          </p>
        </div>
        <div className="row-flex">
          {changed.length > 0 && (
            <Badge tone="info">
              {changed.length} group{changed.length > 1 ? "s" : ""} changed
            </Badge>
          )}
          <Button variant="ghost" disabled={!changed.length || save.isPending} onClick={revert}>
            Revert
          </Button>
          <Button variant="primary" disabled={!changed.length || save.isPending} onClick={doSave}>
            {save.isPending ? "Saving…" : "Save changes"}
          </Button>
        </div>
      </div>
      {msg && <p style={{ color: "var(--ok)" }}>{msg}</p>}
      {err && <p style={{ color: "var(--bad)" }}>{err}</p>}

      <Card
        title={
          <SectionHead
            label="Ingest"
            summary={GROUP_SUMMARIES.ingest}
            open={isOpen("ingest")}
            changedNow={changed.includes("ingest")}
            onToggle={() => toggleGroup("ingest")}
          />
        }
      >
        {isOpen("ingest") && (
          <div style={{ maxWidth: 280 }}>
            <NumField
              label="Max record chars"
              value={d.ingest.max_record_chars}
              def={DEFAULT_SETTINGS.ingest.max_record_chars}
              onChange={(n) => setIngest({ max_record_chars: n })}
              min={100}
              step={100}
              tip="Records longer than this are truncated before anonymization."
            />
          </div>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Anonymization"
            summary={GROUP_SUMMARIES.anonymize}
            open={isOpen("anonymize")}
            changedNow={changed.includes("anonymize")}
            onToggle={() => toggleGroup("anonymize")}
          />
        }
      >
        {isOpen("anonymize") && (
          <>
            <Fld
              label="Entity types replaced"
              def={DEFAULT_SETTINGS.anonymize.entity_types}
              cur={d.anonymize.entity_types}
              hint="Click to include / exclude."
            >
              <div className="row-flex">
                {entityChoices.map((t) => (
                  <span
                    key={t}
                    className={`chip${d.anonymize.entity_types.includes(t) ? " active" : ""}`}
                    onClick={() => toggleEntity(t)}
                  >
                    {t}
                  </span>
                ))}
              </div>
            </Fld>
            <div className="grid-2">
              <Fld
                label="Allow-list (never masked)"
                def={DEFAULT_SETTINGS.anonymize.allow_list}
                cur={d.anonymize.allow_list}
                hint="Comma-separated terms left as-is in the output."
              >
                <input
                  type="text"
                  value={d.anonymize.allow_list.join(", ")}
                  placeholder="e.g. COD, UPI, order-id"
                  onChange={(e) =>
                    setAnon({ allow_list: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })
                  }
                />
              </Fld>
              <NumField
                label="Confidence threshold"
                value={d.anonymize.confidence_threshold}
                def={DEFAULT_SETTINGS.anonymize.confidence_threshold}
                onChange={(n) => setAnon({ confidence_threshold: n })}
                min={0}
                max={1}
                step={0.05}
                tip="Minimum detector score before a span is masked."
              />
            </div>
            <Toggle label="Use Presidio" value={d.anonymize.use_presidio} def={DEFAULT_SETTINGS.anonymize.use_presidio} onChange={(b) => setAnon({ use_presidio: b })} />
          </>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Vocabulary & intents (extraction)"
            summary={GROUP_SUMMARIES.analyze}
            open={isOpen("analyze")}
            changedNow={changed.includes("analyze")}
            onToggle={() => toggleGroup("analyze")}
          />
        }
      >
        {isOpen("analyze") && (
          <>
            <div className="grid-2">
              <NumField label="Min term frequency" value={d.analyze.min_term_freq} def={DEFAULT_SETTINGS.analyze.min_term_freq} onChange={(n) => setAna({ min_term_freq: n })} min={1} />
              <NumField label="Top K terms" value={d.analyze.top_k} def={DEFAULT_SETTINGS.analyze.top_k} onChange={(n) => setAna({ top_k: n })} min={5} />
              <NumField label="Min cluster size" value={d.analyze.min_cluster_size} def={DEFAULT_SETTINGS.analyze.min_cluster_size} onChange={(n) => setAna({ min_cluster_size: n })} min={1} />
              <NumField label="Max clusters" value={d.analyze.max_clusters} def={DEFAULT_SETTINGS.analyze.max_clusters} onChange={(n) => setAna({ max_clusters: n })} min={1} />
            </div>
            <div className="grid-2">
              <Fld
                label="N-gram range"
                def={DEFAULT_SETTINGS.analyze.ngram_range}
                cur={d.analyze.ngram_range}
                tip="How many consecutive words count as one term — 1 to 2 means single words and word pairs."
              >
                <div className="row-flex">
                  <input
                    type="number"
                    min={1}
                    max={4}
                    style={{ width: 80 }}
                    value={d.analyze.ngram_range[0]}
                    onChange={(e) => setAna({ ngram_range: [Number(e.target.value) || 1, d.analyze.ngram_range[1]] })}
                  />
                  <span style={{ color: "var(--muted)" }}>to</span>
                  <input
                    type="number"
                    min={1}
                    max={4}
                    style={{ width: 80 }}
                    value={d.analyze.ngram_range[1]}
                    onChange={(e) => setAna({ ngram_range: [d.analyze.ngram_range[0], Number(e.target.value) || 1] })}
                  />
                </div>
              </Fld>
              <SelectField
                label="Embedding backend"
                value={d.analyze.embedding_backend}
                def={DEFAULT_SETTINGS.analyze.embedding_backend}
                cur={d.analyze.embedding_backend}
                options={EMBEDDING_BACKENDS}
                onChange={(v) => setAna({ embedding_backend: v })}
                tip="“auto” picks a local model if available, else the API."
              />
            </div>
          </>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Generation defaults"
            summary={GROUP_SUMMARIES.generation}
            open={isOpen("generation")}
            changedNow={changed.includes("generation")}
            onToggle={() => toggleGroup("generation")}
          />
        }
      >
        {isOpen("generation") && (
          <>
            <div className="grid-2">
              <NumField
                label="Default case count"
                value={d.generation.count}
                def={DEFAULT_SETTINGS.generation.count}
                onChange={(n) => setGen({ count: n })}
                min={1}
                hint="Pre-filled on the Generate screen; overridable per run."
              />
              <SelectField
                label="Messiness preset"
                value={d.generation.messiness}
                def={DEFAULT_SETTINGS.generation.messiness}
                cur={d.generation.messiness}
                options={["mild", "moderate", "heavy"]}
                onChange={(v) => setGen({ messiness: v as GenerationSettings["messiness"] })}
              />
            </div>
            <div className="grid-2">
              <Fld label="Code-mixing degree (CMD)" def={DEFAULT_SETTINGS.generation.cmd} cur={d.generation.cmd}>
                <input
                  type="number"
                  min={0}
                  max={1}
                  step={0.05}
                  placeholder="not set"
                  value={d.generation.cmd ?? ""}
                  onChange={(e) => setGen({ cmd: e.target.value === "" ? null : Number(e.target.value) })}
                />
              </Fld>
              <Fld label="Register" def={DEFAULT_SETTINGS.generation.register} cur={d.generation.register}>
                <select value={d.generation.register ?? ""} onChange={(e) => setGen({ register: e.target.value || null })}>
                  <option value="">— not set —</option>
                  {REGISTERS.map((r) => (
                    <option key={r}>{r}</option>
                  ))}
                </select>
              </Fld>
            </div>
            <div className="grid-2">
              <Toggle label="LLM-assisted generation" value={d.generation.use_llm} def={DEFAULT_SETTINGS.generation.use_llm} onChange={(b) => setGen({ use_llm: b })} />
              <SelectField
                label="Variant mode"
                value={d.generation.variant_mode}
                def={DEFAULT_SETTINGS.generation.variant_mode}
                cur={d.generation.variant_mode}
                options={VARIANT_MODES}
                onChange={(v) => setGen({ variant_mode: v })}
              />
            </div>
          </>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Transforms"
            summary={GROUP_SUMMARIES.transform}
            open={isOpen("transform")}
            changedNow={changed.includes("transform")}
            onToggle={() => toggleGroup("transform")}
          />
        }
      >
        {isOpen("transform") && (
          <>
            <div className="grid-2">
              <SelectField
                label="Messiness preset"
                value={d.transform.preset}
                def={DEFAULT_SETTINGS.transform.preset}
                cur={d.transform.preset}
                options={["mild", "moderate", "heavy", "custom"]}
                onChange={(v) => choosePreset(v as TransformSettings["preset"])}
                hint="“custom” unlocks the sliders below."
              />
              <SelectField
                label="Language pair"
                value={d.transform.language_pair}
                def={DEFAULT_SETTINGS.transform.language_pair}
                cur={d.transform.language_pair}
                options={LANGUAGE_PAIRS}
                onChange={(v) => setTf({ language_pair: v })}
              />
            </div>
            <div className="grid-2">
              <Toggle label="LLM-assisted transforms" value={d.transform.use_llm} def={DEFAULT_SETTINGS.transform.use_llm} onChange={(b) => setTf({ use_llm: b })} />
              <NumField
                label="CMD tolerance"
                value={d.transform.cmd_tolerance}
                def={DEFAULT_SETTINGS.transform.cmd_tolerance}
                onChange={(n) => setTf({ cmd_tolerance: n })}
                min={0}
                max={1}
                step={0.05}
                tip="How far generated CMD may drift from the target."
              />
            </div>
            <label className="fld" style={{ marginTop: 4 }}>
              Per-op corruption
              <Hint text="Probability is how often an op fires at all; intensity is how strongly it rewrites the text when it does." />
              {opsLocked && <span className="def-hint"> · preset values, read-only</span>}
            </label>
            {OP_ROWS.map((o) => {
              const op = d.transform.ops[o.key] as { probability: number; intensity?: number };
              return (
                <div className="field" key={o.key} style={{ marginBottom: 12 }}>
                  <div className="row-flex" style={{ justifyContent: "space-between" }}>
                    <label className="fld" style={{ margin: 0 }}>
                      {o.label}
                    </label>
                    <span className="slider-value">
                      p {op.probability.toFixed(2)}
                      {o.intensity ? ` · i ${(op.intensity ?? 0).toFixed(2)}` : ""}
                    </span>
                  </div>
                  <input
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    className="slider"
                    disabled={opsLocked}
                    value={op.probability}
                    onChange={(e) => setOpValue(o.key, { probability: Number(e.target.value) })}
                  />
                  {o.intensity && (
                    <input
                      type="range"
                      min={0}
                      max={1}
                      step={0.05}
                      className="slider"
                      style={{ marginTop: 6 }}
                      disabled={opsLocked}
                      value={op.intensity ?? 0}
                      onChange={(e) => setOpValue(o.key, { intensity: Number(e.target.value) })}
                    />
                  )}
                </div>
              );
            })}
          </>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Export"
            summary={GROUP_SUMMARIES.export}
            open={isOpen("export")}
            changedNow={changed.includes("export")}
            onToggle={() => toggleGroup("export")}
          />
        }
      >
        {isOpen("export") && (
          <div style={{ maxWidth: 280 }}>
            <SelectField
              label="Default format"
              value={d.export.default_format}
              def={DEFAULT_SETTINGS.export.default_format}
              cur={d.export.default_format}
              options={FORMATS}
              onChange={(v) => setDraft({ ...d, export: { ...d.export, default_format: v } })}
              hint="Default pick for new exports."
            />
          </div>
        )}
      </Card>

      <Card
        title={
          <SectionHead
            label="Privacy"
            summary={GROUP_SUMMARIES.privacy}
            open={isOpen("privacy")}
            changedNow={changed.includes("privacy")}
            onToggle={() => toggleGroup("privacy")}
          />
        }
      >
        {isOpen("privacy") && (
          <div style={{ maxWidth: 480 }}>
            <Fld
              label="Raw upload text retention"
              def={DEFAULT_SETTINGS.privacy.retain_raw}
              cur={d.privacy.retain_raw}
              tip="The original uploaded conversation text, before PII masking."
              hint={RETAIN_RAW_DESC[d.privacy.retain_raw]}
            >
              <select
                value={d.privacy.retain_raw}
                onChange={(e) => setPriv({ retain_raw: e.target.value as PrivacySettings["retain_raw"] })}
              >
                {RETAIN_RAW.map((o) => (
                  <option key={o} value={o}>
                    {o}
                  </option>
                ))}
              </select>
            </Fld>
          </div>
        )}
      </Card>
    </div>
  );
}
