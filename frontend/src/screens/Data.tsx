import { useEffect, useRef, useState } from "react";
import { Link, useLocation, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, pollJob, type Intent, type Job, type Seed } from "../api";
import { useDemoHandoff } from "../demoHandoff";
import { Badge, Button, Card, Empty, EmptyAction, Hint, Modal, Progress, StageSection } from "../ui";

const KIND_TONE: Record<Seed["pii_status"], "ok" | "warn" | "bad"> = {
  anonymized: "ok",
  scanned: "warn",
  pending: "bad",
};

/** Tooltip copy for the PII status badge — plain-language, for first-time users. */
const PII_HINT = "PII = personally identifiable information: names, phones, emails, addresses…";

/** Built-in sample conversations for the "Load sample data" button — fabricated
 *  Hinglish e-commerce support lines (no real PII), uploaded through the exact
 *  same addSeed path as a picked file so the whole pipeline works unchanged. */
const SAMPLE_FILE_NAME = "sample-support-conversations.jsonl";
const SAMPLE_TEXTS = [
  "my order 12345 has not arrived yet, it has been 10 days. please help",
  "kya main 40 din baad return kar sakta hoon? order was a kurta",
  "Hi, I received a wrong item in order 98765. I ordered shoes but got sandals",
  "refund kab tak aayega? I returned the phone cover last week",
  "the delivery guy did not call me, package showing out for delivery since 3 days",
  "I want to cancel order 55555 and get a refund to my card",
  "payment deduct ho gaya but order confirm nahi hua, bahut dikkat ho rahi hai",
  "do you have this t-shirt in XL size? want to exchange",
  "courier ne bola parcel street pe rakh diya but mujhe kuch nahi mila",
  "product quality is very bad, fabric tore after one wash, want refund",
  "app se coupon apply nahi ho raha hai, discount code INVALID dikha raha hai",
  "mera refund 15 din se pending hai, bank me credit nahi hua abhi tak",
];

export default function Data() {
  const qc = useQueryClient();
  const { pid } = useParams();
  const location = useLocation();
  const seeds = useQuery({ queryKey: ["seeds"], queryFn: () => api.listSeeds() });
  const rejects = useQuery({ queryKey: ["rejects"], queryFn: () => api.listRejects() });
  const settings = useQuery({
    queryKey: ["settings", pid],
    queryFn: () => api.getSettings(pid!),
    enabled: !!pid,
  });
  const lexicon = useQuery({ queryKey: ["lexicon"], queryFn: () => api.listLexicon() });
  const intents = useQuery({ queryKey: ["intents"], queryFn: () => api.listIntents() });

  const anon = settings.data?.resolved.anonymize;
  const [over, setOver] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  // Upload-issues collapse: null = follow the data (open when rejects exist,
  // collapsed when clean); a click pins the user's explicit choice.
  const [showRejects, setShowRejects] = useState<boolean | null>(null);
  const [tab, setTab] = useState<"lexicon" | "intents">("lexicon");
  const [anonJob, setAnonJob] = useState<Job | null>(null);
  const [extractJob, setExtractJob] = useState<Job | null>(null);
  // "Explore with demo data" hand-off: POST /v1/demo-project enqueues jobs
  // server-side before navigating here — merge those job snapshots with the
  // locally started ones (local wins) so the seeded pipeline shows running
  // progress the moment the user lands.
  const handoff = useDemoHandoff(pid ?? "");
  const shownAnonJob = anonJob ?? handoff.anonJob;
  const shownExtractJob = extractJob ?? handoff.extractJob;
  const [err, setErr] = useState<string | null>(null);
  // Rename-intent dialog state — replaces the old window.prompt flow.
  const [renaming, setRenaming] = useState<Intent | null>(null);
  const [renameLabel, setRenameLabel] = useState("");
  const inputRef = useRef<HTMLInputElement>(null);

  const seedCount = seeds.data?.length ?? 0;
  const anonymizedCount = seeds.data?.filter((s) => s.pii_status === "anonymized").length ?? 0;
  const allAnonymized = seedCount > 0 && anonymizedCount === seedCount;
  const rejectCount = rejects.data?.length ?? 0;
  const rejectsOpen = showRejects ?? rejectCount > 0;
  const lexiconCount = lexicon.data?.length ?? 0;
  const intentCount = intents.data?.length ?? 0;
  const anonJobRunning = shownAnonJob?.status === "queued" || shownAnonJob?.status === "running";
  const extractJobRunning = shownExtractJob?.status === "queued" || shownExtractJob?.status === "running";

  // The guided flow cross-references stages with in-page links (#stage-upload);
  // SPA navigation doesn't scroll natively, so do it here.
  useEffect(() => {
    if (location.hash) {
      document.getElementById(location.hash.slice(1))?.scrollIntoView({ behavior: "smooth", block: "start" });
    }
  }, [location]);

  const add = useMutation({
    mutationFn: (f: File) => api.addSeed(f),
    onSuccess: (s) => {
      setMsg(`Uploaded ${s.name} (${s.count} rows) — run anonymization below to mask PII before analyzing or generating.`);
      qc.invalidateQueries({ queryKey: ["seeds"] });
      qc.invalidateQueries({ queryKey: ["rejects"] });
    },
  });

  // "Load sample data": no file handy — upload a small built-in set of example
  // support conversations through the same addSeed path a picked file uses.
  const loadSample = useMutation({
    mutationFn: async () => {
      const content = SAMPLE_TEXTS.map((t) => JSON.stringify({ text: t })).join("\n");
      const file = new File([content], SAMPLE_FILE_NAME, { type: "application/jsonl" });
      return api.addSeed(file);
    },
    onSuccess: (s) => {
      setMsg(`Loaded sample data (${s.count} rows) — run anonymization below to mask PII before analyzing or generating.`);
      qc.invalidateQueries({ queryKey: ["seeds"] });
      qc.invalidateQueries({ queryKey: ["rejects"] });
    },
  });

  // §7.4: async anonymize job with progress polling — nothing is automatic.
  const runAnonymize = useMutation({
    mutationFn: async () => {
      const stub = await api.anonymizeSeeds(pid!);
      return pollJob(stub.id, setAnonJob);
    },
    onSuccess: (j) => {
      setAnonJob(j);
      qc.invalidateQueries({ queryKey: ["seeds"] });
    },
  });

  // §7.2 screen 3: the lexicon "extract" button — starts the analyze job
  // (POST /projects/{pid}/lexicon) and polls it for progress. Absorbed from the
  // old Analysis screen when data preparation moved onto this one screen.
  const extract = useMutation({
    mutationFn: async () => {
      const stub = await api.extractLexicon(pid!);
      return pollJob(stub.id, setExtractJob);
    },
    onSuccess: (j) => {
      setExtractJob(j);
      setErr(null);
      qc.invalidateQueries({ queryKey: ["lexicon"] });
      qc.invalidateQueries({ queryKey: ["intents"] });
    },
    onError: (e) => setErr(e instanceof Error ? e.message : String(e)),
  });

  // §4.3 / §5.3: intent clusters are editable — rename persists via
  // PATCH /projects/{pid}/intents/{iid}. Optimistic update with rollback.
  const rename = useMutation({
    mutationFn: ({ iid, label }: { iid: string; label: string }) => api.renameIntent(pid!, iid, label),
    onMutate: async ({ iid, label }) => {
      await qc.cancelQueries({ queryKey: ["intents"] });
      const prev = qc.getQueryData<Intent[]>(["intents"]);
      qc.setQueryData<Intent[]>(
        ["intents"],
        (old) => old?.map((i) => (i.id === iid ? { ...i, name: label } : i)),
      );
      return { prev };
    },
    onError: (e, _vars, ctx) => {
      if (ctx?.prev) qc.setQueryData(["intents"], ctx.prev);
      setErr(e instanceof Error ? e.message : String(e));
    },
    onSettled: () => {
      qc.invalidateQueries({ queryKey: ["intents"] });
    },
  });

  function openRename(i: Intent) {
    setErr(null);
    setRenaming(i);
    setRenameLabel(i.name);
  }

  // Same guard as the old prompt() flow: skip no-op renames (empty or unchanged).
  function submitRename() {
    if (!renaming) return;
    const label = renameLabel.trim();
    if (label === "" || label === renaming.name) return;
    setErr(null);
    rename.mutate({ iid: renaming.id, label });
    setRenaming(null);
  }

  function handleFiles(files: FileList | null) {
    if (!files) return;
    for (const f of Array.from(files)) {
      add.mutate(f);
    }
  }

  return (
    <div>
      <h1>Your data</h1>
      <p>Everything downstream starts here — upload real conversations, mask private details, then let the tool learn your product's vocabulary and intents.</p>

      <div id="stage-upload">
        <StageSection
          n={1}
          title="Upload your data"
          subtitle="Drop in CSV / JSONL / text exports of real support conversations — the raw material everything else learns from."
          status={seedCount > 0 ? "done" : "active"}
        >
          <div
            className={`dropzone${over ? " over" : ""}`}
            onClick={() => inputRef.current?.click()}
            onDragOver={(e) => {
              e.preventDefault();
              setOver(true);
            }}
            onDragLeave={() => setOver(false)}
            onDrop={(e) => {
              e.preventDefault();
              setOver(false);
              handleFiles(e.dataTransfer.files);
            }}
          >
            Drag & drop <strong>CSV / JSONL / text</strong> files here, or click to browse.
            <div style={{ fontSize: "0.8rem", marginTop: 6 }}>Uploads are ingested as-is — PII is only masked when you run anonymization below.</div>
          </div>
          <input
            ref={inputRef}
            type="file"
            multiple
            accept=".csv,.jsonl,.txt,.json"
            style={{ display: "none" }}
            onChange={(e) => {
              handleFiles(e.target.files);
              e.target.value = "";
            }}
          />
          <div className="row-flex" style={{ marginTop: 12 }}>
            <Button variant="ghost" disabled={loadSample.isPending} onClick={() => loadSample.mutate()}>
              {loadSample.isPending ? "Loading sample…" : "Load sample data"}
            </Button>
            <span style={{ color: "var(--muted)", fontSize: "0.82rem" }}>
              No file handy? Load a few example support conversations to try the pipeline.
            </span>
          </div>
          {loadSample.isError && (
            <p style={{ color: "var(--bad)" }}>
              {loadSample.error instanceof Error ? loadSample.error.message : String(loadSample.error)}
            </p>
          )}
          {msg && <p style={{ color: "var(--ok)" }}>{msg}</p>}
          {add.isError && <p style={{ color: "var(--bad)" }}>{add.error instanceof Error ? add.error.message : String(add.error)}</p>}

          {/* Upload issues — folded in from the old "Rejected rows" card so the
              whole upload story lives in one stage. Rejects are kept and
              surfaced here instead of being silently dropped. */}
          <div style={{ marginTop: 16, borderTop: "1px solid var(--border)", paddingTop: 12 }}>
            <div className="row-flex" style={{ justifyContent: "space-between" }}>
              <div className="row-flex">
                <strong>Upload issues ({rejectCount})</strong>
                <Badge tone={rejectCount > 0 ? "warn" : "ok"}>{rejectCount} rejected</Badge>
              </div>
              <Button variant="ghost" onClick={() => setShowRejects(!rejectsOpen)}>
                {rejectsOpen ? "Hide" : "Show"}
              </Button>
            </div>
            <p style={{ margin: "4px 0 10px", fontSize: "0.85rem" }}>
              Malformed and duplicate upload rows are kept here instead of being silently dropped.
            </p>
            {rejectsOpen &&
              (rejects.isLoading ? (
                <Empty>Loading…</Empty>
              ) : !rejects.data?.length ? (
                <Empty>No rejected rows — every uploaded row was ingested cleanly.</Empty>
              ) : (
                <table className="tbl">
                  <thead>
                    <tr>
                      <th>Source</th>
                      <th>Row</th>
                      <th>Reason</th>
                      <th>Excerpt</th>
                      <th>Received</th>
                    </tr>
                  </thead>
                  <tbody>
                    {rejects.data.map((r) => (
                      <tr key={r.id}>
                        <td>{r.source}</td>
                        <td>{r.row_index}</td>
                        <td style={{ color: "var(--bad)" }}>{r.reason}</td>
                        <td style={{ fontFamily: "monospace", fontSize: "0.8rem" }}>
                          {r.raw_excerpt.length > 90 ? r.raw_excerpt.slice(0, 90) + "…" : r.raw_excerpt}
                        </td>
                        <td style={{ color: "var(--muted)" }}>{new Date(r.created_at).toLocaleDateString()}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              ))}
          </div>
        </StageSection>
      </div>

      <StageSection
        n={2}
        title="Mask personal data"
        subtitle="Downstream analysis and generation refuse to run until every source is masked — this is what keeps customer PII out of generated cases and LLM prompts."
        status={seedCount === 0 ? "todo" : allAnonymized ? "done" : "active"}
      >
        {!seeds.isLoading && seedCount === 0 ? (
          <EmptyAction to="#stage-upload" label="Go to step 1 — upload data">
            No sources yet — anonymization runs on what you upload, so start with step 1.
          </EmptyAction>
        ) : (
          <>
            <div className="row-flex">
              <Badge tone={allAnonymized ? "ok" : anonymizedCount > 0 ? "warn" : "bad"}>
                {anonymizedCount}/{seedCount} sources anonymized
              </Badge>
              <Button
                variant="primary"
                disabled={seedCount === 0 || runAnonymize.isPending}
                onClick={() => runAnonymize.mutate()}
              >
                {runAnonymize.isPending ? "Anonymizing…" : "Run anonymization"}
              </Button>
            </div>
            {allAnonymized && !anonJobRunning && (
              <p style={{ color: "var(--ok)", fontSize: "0.85rem", margin: "8px 0 0" }}>
                ✓ All sources anonymized — raw text has been masked (per the retention policy in Settings).
              </p>
            )}
            {anonJobRunning && shownAnonJob && (
              <div style={{ marginTop: 12 }}>
                <Progress done={shownAnonJob.progress.done} total={shownAnonJob.progress.total} />
              </div>
            )}
            {shownAnonJob?.status === "succeeded" && !allAnonymized && (
              <p style={{ color: "var(--warn)", fontSize: "0.85rem" }}>
                Anonymize job finished — some sources still report pending anonymization; re-run if new seeds were uploaded.
              </p>
            )}
            {shownAnonJob?.status === "failed" && (
              <p style={{ color: "var(--bad)" }}>Anonymization failed: {shownAnonJob.error}</p>
            )}
            {runAnonymize.isError && (
              <p style={{ color: "var(--bad)" }}>{runAnonymize.error instanceof Error ? runAnonymize.error.message : String(runAnonymize.error)}</p>
            )}
            {seeds.isLoading ? (
              <Empty>Loading…</Empty>
            ) : !seeds.data?.length ? (
              <Empty>No seeds yet — upload a file to start.</Empty>
            ) : (
              <table className="tbl" style={{ marginTop: 12 }}>
                <thead>
                  <tr>
                    <th>Source</th>
                    <th>Type</th>
                    <th>Rows</th>
                    <th>
                      PII status <Hint text={PII_HINT} />
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {seeds.data.map((s) => (
                    <tr key={s.id}>
                      <td>{s.name}</td>
                      <td>{s.kind}</td>
                      <td>{s.count.toLocaleString()}</td>
                      <td>
                        <Badge tone={KIND_TONE[s.pii_status]}>{s.pii_status}</Badge>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </>
        )}
        {anon && (
          <div className="row-flex" style={{ marginTop: 12 }}>
            <Badge tone="info">{anon.entity_types.length} entity types</Badge>
            <Badge tone="info">{anon.allow_list.length} allow-listed terms</Badge>
            <Badge tone={anon.use_presidio ? "ok" : "warn"}>presidio {anon.use_presidio ? "on" : "off"}</Badge>
            <Link to={`/p/${pid}/advanced`} style={{ fontSize: "0.85rem" }}>
              Configure in Advanced →
            </Link>
          </div>
        )}
      </StageSection>

      <StageSection
        n={3}
        title="Vocabulary & intents"
        subtitle="Extraction reads your masked data and pulls out domain terms and user intents — generation uses these to write cases that sound like your product."
        status={seedCount === 0 ? "todo" : lexiconCount > 0 || intentCount > 0 ? "done" : "active"}
        actions={
          seedCount > 0 ? (
            <Button
              variant={lexiconCount > 0 || intentCount > 0 ? "ghost" : "primary"}
              disabled={extract.isPending}
              onClick={() => extract.mutate()}
            >
              {extract.isPending ? "Extracting…" : lexiconCount > 0 || intentCount > 0 ? "Re-extract" : "Run extraction"}
            </Button>
          ) : undefined
        }
      >
        <div className="segmented" style={{ marginBottom: 16 }}>
          <button className={tab === "lexicon" ? "on" : ""} onClick={() => setTab("lexicon")}>
            Lexicon{lexicon.data ? ` (${lexiconCount})` : ""}
          </button>
          <button className={tab === "intents" ? "on" : ""} onClick={() => setTab("intents")}>
            Intents{intents.data ? ` (${intentCount})` : ""}
          </button>
        </div>

        {extractJobRunning && shownExtractJob && (
          <Card title="Extraction job">
            <Progress done={shownExtractJob.progress.done} total={shownExtractJob.progress.total} />
          </Card>
        )}
        {shownExtractJob?.status === "failed" && <p style={{ color: "var(--bad)" }}>Extraction failed: {shownExtractJob.error}</p>}
        {err && <p style={{ color: "var(--bad)" }}>{err}</p>}

        {tab === "lexicon" &&
          (lexicon.isLoading ? (
            <Empty>Loading…</Empty>
          ) : !lexicon.data?.length ? (
            <Empty>No lexicon terms yet — run extraction against the seed data.</Empty>
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Term</th>
                  <th>Variants (incl. Hinglish / misspellings)</th>
                  <th>Count</th>
                </tr>
              </thead>
              <tbody>
                {lexicon.data.map((t) => (
                  <tr key={t.term}>
                    <td style={{ fontWeight: 600 }}>{t.term}</td>
                    <td>
                      {t.variants.map((v) => (
                        <code key={v} style={{ marginRight: 6 }}>
                          {v}
                        </code>
                      ))}
                    </td>
                    <td>{t.count}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          ))}

        {tab === "intents" &&
          (intents.isLoading ? (
            <Empty>Loading…</Empty>
          ) : !intents.data?.length ? (
            <Empty>No intent clusters yet — run extraction against the seed data.</Empty>
          ) : (
            <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
              {intents.data.map((i) => (
                <div key={i.id} className="ex-card">
                  <div className="row-flex" style={{ justifyContent: "space-between" }}>
                    <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
                      <strong>{i.name}</strong>
                      <Badge tone="info">{i.count} utterances</Badge>
                      {rename.isPending && rename.variables?.iid === i.id && (
                        <Badge tone="warn">renaming…</Badge>
                      )}
                    </div>
                    <Button variant="ghost" disabled={rename.isPending} onClick={() => openRename(i)}>
                      Rename
                    </Button>
                  </div>
                  <ul style={{ margin: "8px 0 0", paddingLeft: 18, color: "var(--muted)", fontSize: "0.86rem" }}>
                    {i.sample_utterances.map((u) => (
                      <li key={u}>“{u}”</li>
                    ))}
                  </ul>
                </div>
              ))}
            </div>
          ))}
      </StageSection>

      {renaming && (
        <Modal
          title="Rename intent"
          onClose={() => setRenaming(null)}
          footer={
            <>
              <Button variant="ghost" onClick={() => setRenaming(null)}>
                Cancel
              </Button>
              <Button
                variant="primary"
                disabled={!renameLabel.trim() || renameLabel.trim() === renaming.name}
                onClick={submitRename}
              >
                Save
              </Button>
            </>
          }
        >
          <div className="field">
            <label className="fld" htmlFor="rename-intent-label">
              Intent name
            </label>
            <input
              id="rename-intent-label"
              type="text"
              value={renameLabel}
              autoFocus
              onChange={(e) => setRenameLabel(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter") submitRename();
              }}
            />
          </div>
        </Modal>
      )}
    </div>
  );
}
