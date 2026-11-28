import { useEffect, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  clearStoredLLMAccess,
  demoMode,
  fetchFreeModels,
  getStoredLLMAccess,
  pollJob,
  REGISTERS,
  setStoredLLMAccess,
  VARIANT_MODES,
  type GenerationConfig,
  type Job,
} from "../api";
import { useGenerateReadiness } from "../pipeline";
import { Badge, Button, Card, Hint, Progress } from "../ui";

const MESSY: { key: GenerationConfig["messiness"]; label: string; desc: string }[] = [
  { key: "mild", label: "Mild", desc: "casing & punctuation slips only" },
  { key: "moderate", label: "Moderate", desc: "+ typos, fillers, informal phrasing" },
  { key: "heavy", label: "Heavy", desc: "+ run-ons, aggressive code-mix, missing words" },
];
// REGISTERS and VARIANT_MODES are shared api.ts exports — the same backend
// vocabulary Settings uses, so the wizard cannot drift again (audit R8).

const STEP_LABELS = ["Volume", "Realism", "Confirm"] as const;

/** One readiness-check row: a ✓/⚠/✕ mark badge carries the tone, the text stays plain. */
function CheckRow({ ok, text, bad }: { ok: boolean; text: string; bad?: boolean }) {
  return (
    <div className="row-flex">
      <Badge tone={bad ? "bad" : ok ? "ok" : "warn"}>{bad ? "✕" : ok ? "✓" : "⚠"}</Badge>
      <span style={{ fontSize: "0.92rem" }}>{text}</span>
    </div>
  );
}

export default function Generate() {
  const { pid } = useParams();
  const qc = useQueryClient();
  const intents = useQuery({ queryKey: ["intents"], queryFn: () => api.listIntents() });
  const settings = useQuery({
    queryKey: ["settings", pid],
    queryFn: () => api.getSettings(pid!),
    enabled: !!pid,
  });
  // Counts for the checklist labels — same cache keys useGenerateReadiness
  // queries, so React Query dedupes these; no extra requests go out.
  const seeds = useQuery({ queryKey: ["seeds"], queryFn: () => api.listSeeds() });
  const spec = useQuery({ queryKey: ["spec"], queryFn: () => api.getSpec(), retry: false });
  const readiness = useGenerateReadiness();
  const seedCount = seeds.data?.length ?? 0;
  const specVersion = spec.data?.version;

  // Wizard steps: 0 Volume · 1 Realism · 2 Confirm & run
  const [step, setStep] = useState(0);
  const [cfg, setCfg] = useState<GenerationConfig>({
    name: "support-batch",
    mode: "single_turn",
    count: 200,
    messiness: "moderate",
    cmd: 0.35,
    register: "whatsapp-casual",
  });
  const [job, setJob] = useState<Job | null>(null);
  const [defaultsSaved, setDefaultsSaved] = useState(false);

  // BYOK — the OpenRouter key lives only in this browser (localStorage); the
  // model picker lists OpenRouter's live free models. Demo mode skips the
  // network entirely (fully standalone) and falls back to the free-text input.
  const [llmKey, setLlmKey] = useState(() => getStoredLLMAccess()?.api_key ?? "");
  const [llmModel, setLlmModel] = useState(() => getStoredLLMAccess()?.model ?? "");
  const [customModel, setCustomModel] = useState(false);
  const freeModels = useQuery({ queryKey: ["free-models"], queryFn: fetchFreeModels, enabled: !demoMode.value });
  const models = freeModels.data ?? [];
  const modelIsKnown = models.some((m) => m.id === llmModel);
  const showCustomInput =
    customModel || (llmModel !== "" && !modelIsKnown) || (!freeModels.isLoading && models.length === 0);

  const storeKey = (v: string) => {
    setLlmKey(v);
    setStoredLLMAccess({ api_key: v });
  };
  const storeModel = (v: string) => {
    setLlmModel(v);
    setStoredLLMAccess({ model: v });
  };
  const clearLlm = () => {
    clearStoredLLMAccess();
    setLlmKey("");
    setLlmModel("");
    setCustomModel(false);
  };

  // Seed the form from project settings once — job-level values still win per run.
  const seeded = useRef(false);
  useEffect(() => {
    const g = settings.data?.resolved.generation;
    if (!g || seeded.current) return;
    seeded.current = true;
    setCfg((c) => ({
      ...c,
      count: g.count,
      messiness: g.messiness,
      cmd: g.cmd ?? c.cmd,
      register: g.register ?? c.register,
      use_llm: g.use_llm,
      variant_mode: g.variant_mode ?? c.variant_mode,
    }));
  }, [settings.data]);

  const submit = useMutation({
    mutationFn: (c: GenerationConfig) => api.createGenerationJob(c),
    onSuccess: (r) => {
      // shared polling helper — streams progress snapshots as they arrive
      void pollJob(r.id, setJob);
    },
  });

  // "Save these as project defaults": write the current knob values back to the
  // project's generation settings, so future runs (and the seeding effect
  // above) start from them. The seeded ref keeps this from overwriting what
  // the user just chose on screen.
  const saveDefaults = useMutation({
    mutationFn: () => {
      const g = settings.data!.resolved.generation;
      return api.updateSettings(pid!, {
        generation: {
          ...g,
          count: cfg.count,
          messiness: cfg.messiness,
          cmd: cfg.cmd,
          register: cfg.register,
          use_llm: cfg.use_llm ?? true,
          variant_mode: cfg.variant_mode ?? "paraphrase",
        },
      });
    },
    onSuccess: () => {
      setDefaultsSaved(true);
      void qc.invalidateQueries({ queryKey: ["settings"] }); // same key Settings.tsx invalidates
    },
  });

  const set = (patch: Partial<GenerationConfig>) => {
    setCfg({ ...cfg, ...patch });
    setDefaultsSaved(false); // the draft changed — a "saved" note no longer holds
  };

  // Start is gated on the readiness checklist (the backend 409s unless every
  // seed is masked), on no job already running, and on the submit not being
  // in flight. Matches the old behavior of locking Start once a job was launched.
  const canStart = readiness.ready && job === null && !submit.isPending;
  const startTitle = !readiness.ready
    ? readiness.blockers.join(" ")
    : job !== null
      ? "A job was already started below — reload the page to run another batch"
      : undefined;

  return (
    <div>
      <h1>Generate test cases</h1>
      <p>
        Create a batch of realistic, messy test cases from your masked data. Defaults come from Advanced
        settings — anything you set here wins for this run.
      </p>

      {/* The two halves of the "Test cases" nav item */}
      <div className="segmented" style={{ marginBottom: 16 }}>
        <Link to={`/p/${pid}/cases/generate`} className="on">
          Generate
        </Link>
        <Link to={`/p/${pid}/cases/review`}>Review queue</Link>
      </div>

      {/* Readiness gate — mirrors the backend's own guards (generate refuses to
          run unless every seed is masked); a missing spec is only a warning. */}
      <Card title="Ready to generate?">
        {readiness.loading ? (
          <p style={{ color: "var(--muted)" }}>Checking readiness…</p>
        ) : (
          <div style={{ display: "grid", gap: 8 }}>
            <CheckRow
              ok={readiness.hasSeeds}
              text={`Data uploaded (${seedCount} source${seedCount === 1 ? "" : "s"})`}
            />
            <CheckRow ok={readiness.allAnonymized} text="Personal data masked" />
            <CheckRow
              ok={readiness.hasSpec}
              text={
                specVersion !== undefined
                  ? `Response spec saved (v${specVersion} — recommended)`
                  : readiness.hasSpec
                    ? "Response spec saved (recommended)"
                    : "Response spec not saved yet (recommended)"
              }
            />
            {readiness.blockers.map((b) => (
              <CheckRow key={b} ok={false} bad text={b} />
            ))}
            {readiness.warnings.map((w) => (
              <CheckRow key={w} ok={false} text={w} />
            ))}
          </div>
        )}
      </Card>

      {/* Step indicator — the current step is the highlighted chip */}
      <div className="row-flex" style={{ margin: "16px 0 12px" }}>
        {STEP_LABELS.map((label, i) => (
          <Badge key={label} tone={i === step ? "info" : undefined}>
            {i + 1} · {label}
          </Badge>
        ))}
      </div>

      {step === 0 && (
        <Card title="Step 1 · Volume">
          <div className="field">
            <label className="fld">Conversation mode</label>
            <div className="segmented">
              <button className="on">Single-turn</button>
            </div>
            <div style={{ fontSize: "0.8rem", color: "var(--muted)", marginTop: 4 }}>
              Multi-turn rollout is on the roadmap — the mode stays locked until the backend ships it.
            </div>
          </div>
          <div className="grid-2">
            <div className="field">
              <label className="fld">Job name</label>
              <input type="text" value={cfg.name} onChange={(e) => set({ name: e.target.value })} />
            </div>
            <div className="field">
              <label className="fld">
                Number of cases <span className="slider-value">{cfg.count}</span>
              </label>
              <input
                type="range"
                min={5}
                max={1000}
                step={5}
                className="slider"
                value={cfg.count}
                onChange={(e) => set({ count: Number(e.target.value) })}
              />
            </div>
          </div>
        </Card>
      )}

      {step === 1 && (
        <>
          <Card title="Step 2 · Realism">
            <label className="fld">Messiness preset</label>
            <div className="steps" style={{ gridTemplateColumns: "repeat(3, 1fr)", marginBottom: 16 }}>
              {MESSY.map((m) => (
                <div
                  key={m.key}
                  className={`step ${cfg.messiness === m.key ? "active" : ""}`}
                  style={{ cursor: "pointer" }}
                  onClick={() => set({ messiness: m.key })}
                >
                  <div className="num">{cfg.messiness === m.key ? "●" : "○"}</div>
                  <div style={{ fontWeight: 600 }}>{m.label}</div>
                  <div className="st">{m.desc}</div>
                </div>
              ))}
            </div>
            <div className="field">
              <label className="fld">
                Code-mixing degree (CMD){" "}
                <Hint text="Code-mixing degree: how much Hinglish/English blending appears in user turns. 0 = plain English, 1 = heavily blended." />{" "}
                <span className="slider-value">{cfg.cmd.toFixed(2)}</span>
              </label>
              <input
                type="range"
                min={0}
                max={1}
                step={0.05}
                className="slider"
                value={cfg.cmd}
                onChange={(e) => set({ cmd: Number(e.target.value) })}
              />
              <div className="slider-label">
                <span>0 — monolingual English</span>
                <span>1 — heavily blended Hinglish</span>
              </div>
            </div>
            <div className="grid-2">
              <div className="field">
                <label className="fld">
                  Register <Hint text="The channel/style the fake users write in, e.g. WhatsApp casual." />
                </label>
                <select value={cfg.register} onChange={(e) => set({ register: e.target.value })}>
                  {REGISTERS.map((r) => (
                    <option key={r} value={r}>
                      {r}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field">
                <label className="fld">
                  Variant mode{" "}
                  <Hint text="How variations of the same intent are produced: paraphrase, edge cases, or negatives." />
                </label>
                <select
                  value={cfg.variant_mode ?? "paraphrase"}
                  onChange={(e) => set({ variant_mode: e.target.value })}
                >
                  {VARIANT_MODES.map((m) => (
                    <option key={m}>{m}</option>
                  ))}
                </select>
              </div>
            </div>
            <div className="field" style={{ maxWidth: 280 }}>
              <label className="fld">
                LLM-assisted generation{" "}
                <Hint text="On: an LLM writes the drafts (needs LLM_API_KEY configured). Off: fast template-only cases." />
              </label>
              <div className="segmented">
                <button className={(cfg.use_llm ?? true) ? "on" : ""} onClick={() => set({ use_llm: true })}>
                  On
                </button>
                <button className={(cfg.use_llm ?? true) ? "" : "on"} onClick={() => set({ use_llm: false })}>
                  Off
                </button>
              </div>
            </div>
          </Card>

          <Card title="LLM access (optional)">
            <div className="field">
              <label className="fld">Provider</label>
              <div>
                OpenRouter <span style={{ color: "var(--muted)", fontSize: "0.85rem" }}>(free models available)</span>
              </div>
            </div>
            <div className="grid-2">
              <div className="field">
                <label className="fld">OpenRouter API key</label>
                <div className="row-flex">
                  <input
                    type="password"
                    autoComplete="off"
                    placeholder="sk-or-… (leave empty for the server's key)"
                    value={llmKey}
                    onChange={(e) => storeKey(e.target.value)}
                  />
                  <Button variant="ghost" disabled={!llmKey && !llmModel} onClick={clearLlm}>
                    Clear
                  </Button>
                </div>
              </div>
              <div className="field">
                <label className="fld">Model</label>
                <select
                  value={customModel || (llmModel !== "" && !modelIsKnown) ? "__custom__" : llmModel}
                  onChange={(e) => {
                    if (e.target.value === "__custom__") {
                      setCustomModel(true);
                    } else {
                      setCustomModel(false);
                      storeModel(e.target.value);
                    }
                  }}
                >
                  <option value="">server default (free model)</option>
                  {models.map((m) => (
                    <option key={m.id} value={m.id}>
                      {m.id} · {m.context_length.toLocaleString()} ctx
                    </option>
                  ))}
                  <option value="__custom__">custom…</option>
                </select>
                {showCustomInput && (
                  <input
                    type="text"
                    placeholder="provider/model-id"
                    value={llmModel}
                    onChange={(e) => storeModel(e.target.value)}
                    style={{ marginTop: 6 }}
                  />
                )}
              </div>
            </div>
            <div style={{ fontSize: "0.8rem", color: "var(--muted)" }}>
              Your key is stored only in this browser and sent encrypted-at-rest with each generation — never logged. Leave
              empty to use the server's key (free model), or nothing at all for deterministic drafts.
            </div>
            {demoMode.value && (
              <div style={{ fontSize: "0.8rem", color: "var(--muted)", marginTop: 4 }}>
                Demo mode: no real LLM is contacted — jobs always report the server path.
              </div>
            )}
          </Card>
        </>
      )}

      {step === 2 && (
        <Card title="Step 3 · Confirm & run">
          <div className="row-flex">
            <Badge tone="info">{cfg.mode.replace("_", "-")}</Badge>
            <Badge tone="info">{cfg.count} cases</Badge>
            <Badge tone="info">{cfg.messiness}</Badge>
            <Badge tone="info">CMD {cfg.cmd.toFixed(2)}</Badge>
            <Badge tone="info">{cfg.register}</Badge>
            {cfg.variant_mode && <Badge tone="info">{cfg.variant_mode}</Badge>}
            {cfg.use_llm !== undefined && <Badge tone="info">{cfg.use_llm ? "llm-assisted" : "template-only"}</Badge>}
          </div>
          <p style={{ fontSize: "0.85rem" }}>
            Seed filter: all {intents.data?.length ?? 0} intents. Deterministic given seed — same config reproduces the
            same cases. Runs as an async job — progress polls below.
          </p>
          {!readiness.ready && (
            <p style={{ color: "var(--bad)", fontSize: "0.85rem" }}>
              Can't start yet — fix the blockers in the readiness checklist above.
            </p>
          )}
          {submit.isError && (
            <p style={{ color: "var(--bad)" }}>
              {submit.error instanceof Error ? submit.error.message : String(submit.error)}
            </p>
          )}
          {saveDefaults.isError && (
            <p style={{ color: "var(--bad)" }}>
              Couldn't save defaults:{" "}
              {saveDefaults.error instanceof Error ? saveDefaults.error.message : String(saveDefaults.error)}
            </p>
          )}
          {defaultsSaved && saveDefaults.isSuccess && (
            <p style={{ color: "var(--ok)", fontSize: "0.85rem" }}>Saved — future runs start from these values.</p>
          )}
        </Card>
      )}

      {/* Step navigation — Back never goes below step 1, Start lives only on step 3 */}
      <div className="row-flex" style={{ justifyContent: "space-between", marginTop: 12 }}>
        {step > 0 ? (
          <Button variant="ghost" onClick={() => setStep(step - 1)}>
            ← Back
          </Button>
        ) : (
          <span />
        )}
        {step < 2 && (
          <Button variant="primary" onClick={() => setStep(step + 1)}>
            Next →
          </Button>
        )}
        {step === 2 && (
          <div className="row-flex">
            {pid && settings.data && (
              <Button variant="ghost" disabled={saveDefaults.isPending} onClick={() => saveDefaults.mutate()}>
                {saveDefaults.isPending ? "Saving…" : "Save these as project defaults"}
              </Button>
            )}
            <Button
              variant="primary"
              disabled={!canStart}
              title={startTitle}
              onClick={() =>
                submit.mutate(llmKey.trim() ? { ...cfg, llm: { api_key: llmKey.trim(), model: llmModel.trim() } } : cfg)
              }
            >
              {submit.isPending ? "Starting…" : "Start generation job"}
            </Button>
          </div>
        )}
      </div>

      {job && (
        <Card title={`Job ${job.id}`}>
          {job.status === "succeeded" ? (
            <>
              <div className="row-flex">
                <Badge tone="ok">succeeded</Badge>
                {job.usage && (
                  <>
                    <Badge tone="info">{job.usage.llm_calls} LLM calls</Badge>
                    <Badge tone="info">{job.usage.prompt_tokens.toLocaleString()} prompt tok</Badge>
                    <Badge tone="info">{job.usage.completion_tokens.toLocaleString()} completion tok</Badge>
                  </>
                )}
                {job.llm_mode === "byok" && <Badge tone="info">BYOK</Badge>}
                {job.llm_mode === "server" && <Badge tone="info">server free model</Badge>}
                <span style={{ color: "var(--muted)", fontSize: "0.88rem" }}>
                  {job.progress.total} cases generated → check the <Link to={`/p/${pid}/cases/review`}>Review queue</Link>.
                </span>
              </div>
              {job.llm_mode === "off" && (
                <p style={{ color: "var(--muted)", fontSize: "0.88rem", margin: "8px 0 0" }}>
                  No LLM key — deterministic drafts used. Add an OpenRouter key above for LLM-written drafts.
                </p>
              )}
            </>
          ) : job.status === "failed" ? (
            <Badge tone="bad">failed: {job.error}</Badge>
          ) : (
            <Progress done={job.progress.done} total={job.progress.total} />
          )}
        </Card>
      )}
    </div>
  );
}
