import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type ExportFormat, type Testset } from "../api";
import { Badge, Button, Card, Empty, EmptyAction, Hint } from "../ui";

function download(name: string, text: string, type: string) {
  const blob = new Blob([text], { type });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

const EXPORT_FORMATS: { value: ExportFormat; label: string; action: string }[] = [
  { value: "jsonl", label: "jsonl", action: "JSONL" },
  { value: "csv", label: "csv", action: "CSV" },
  { value: "deepeval", label: "deepeval (→ .jsonl)", action: "DeepEval" },
  { value: "promptfoo", label: "promptfoo (→ .yaml)", action: "YAML" },
];

const ACTION_OF = new Map(EXPORT_FORMATS.map((f) => [f.value, f.action]));

/** Tooltip copy for the format picker — one short line per format (the CSS
 *  tooltip wraps plain text, so formats are separated with " · "). */
const FORMAT_HINT =
  "jsonl: One JSON object per line — works with almost any eval harness. · " +
  "csv: Spreadsheet-friendly review of the cases. · " +
  "deepeval: DeepEval-compatible dataset (.jsonl). · " +
  "promptfoo: promptfoo-compatible YAML config.";

interface ExportRun {
  filename: string;
  format: ExportFormat;
  testset: string;
  at: string;
}

/** Recent exports persist per project so the history survives reloads. */
function loadRuns(pid: string | undefined): ExportRun[] {
  try {
    const raw = localStorage.getItem(`export-history:${pid}`);
    if (!raw) return [];
    const parsed: unknown = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as ExportRun[]) : [];
  } catch {
    return []; // corrupted or unreadable history — start fresh
  }
}

/** Export screen — download-first. Card 1 gets the user their file (with a
 *  guided "Bundle first" row when no bundle exists yet); card 2 lists the
 *  bundles with a compact create row. A bundle ("testset") pins a snapshot of
 *  the approved cases at creation, and exports require a bundle id. */
export default function Export() {
  const qc = useQueryClient();
  const { pid } = useParams();
  const base = `/p/${pid}`;
  const testsets = useQuery({ queryKey: ["testsets"], queryFn: () => api.listTestsets() });
  const cases = useQuery({ queryKey: ["cases"], queryFn: () => api.listCases() });
  const [format, setFormat] = useState<ExportFormat>("jsonl");
  const [tid, setTid] = useState<string>("");
  const [runs, setRuns] = useState<ExportRun[]>(() => loadRuns(pid)); // lazy init from localStorage
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newDesc, setNewDesc] = useState("");

  const approved = cases.data?.filter((c) => c.status === "approved") ?? [];
  const testsetList = testsets.data ?? [];
  const target = testsetList.find((t) => t.id === tid) ?? testsetList[0];
  const hasTestsets = testsetList.length > 0;

  // Write the Recent exports history back to localStorage whenever it changes
  // (runs only changes after a successful export, so this is the write-back).
  useEffect(() => {
    try {
      localStorage.setItem(`export-history:${pid}`, JSON.stringify(runs.slice(0, 8)));
    } catch {
      // private mode / quota exceeded — history is best-effort, ignore
    }
  }, [runs, pid]);

  // §7.2 screen 7: create a testset pinning the approved cases — this is what
  // unblocks exports in HTTP mode (exports require a testset id).
  const create = useMutation({
    mutationFn: () =>
      api.createTestset(pid!, {
        name: newName.trim(),
        description: newDesc.trim(),
        caseIds: approved.map((c) => c.id),
      }),
    onSuccess: (t) => {
      setMsg(`Created testset "${t.name}" with ${t.caseCount} case${t.caseCount === 1 ? "" : "s"} — ready to download.`);
      setErr(null);
      setNewName("");
      setNewDesc("");
      setTid(t.id); // select the new testset for immediate export
      qc.invalidateQueries({ queryKey: ["testsets"] });
    },
    onError: (e) => {
      setErr(e instanceof Error ? e.message : String(e));
      setMsg(null);
    },
  });

  async function doExport(ts: Testset) {
    setMsg(null);
    setErr(null);
    try {
      const out = await api.exportTestset(ts.id, format);
      download(out.filename, out.content, out.media_type);
      setRuns((r) =>
        [{ filename: out.filename, format, testset: ts.name, at: new Date().toLocaleTimeString() }, ...r].slice(0, 8),
      );
      setMsg(`Downloaded ${out.filename} — spec assertions included with every case.`);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <div>
      <h1>Export</h1>
      <p>
        Download your approved test cases in the format your eval tooling expects. Assertions from
        your Good responses spec travel with every case.
      </p>

      {/* Shared status line under the header so feedback from both the download
          card and the bundles card below lands in one visible spot. */}
      {msg && <p style={{ color: "var(--ok)" }}>{msg}</p>}
      {err && <p style={{ color: "var(--bad)" }}>{err}</p>}

      <Card title="Download">
        {cases.isLoading || testsets.isLoading ? (
          <Empty>Loading…</Empty>
        ) : approved.length === 0 ? (
          /* Nothing to export yet: point the user at the review queue. The
             card stays put so the screen shape doesn't jump around. */
          <EmptyAction to={`${base}/cases/review`} label="Review & approve cases">
            Exports only include approved cases — review and approve some first.
          </EmptyAction>
        ) : !hasTestsets ? (
          /* Approved cases but no bundle yet: exports need a bundle id, so
             offer the guided "Bundle first" row right here. Creating one
             auto-selects it and the download controls below take over. */
          <>
            <p style={{ margin: "0 0 10px" }}>
              <strong>Bundle first</strong> — a download needs a bundle. Name one and your approved
              cases get pinned into it as a snapshot:
            </p>
            <div className="grid-2">
              <div className="field">
                <label className="fld">Bundle name</label>
                <input
                  type="text"
                  value={newName}
                  placeholder="e.g. support-regression-v1"
                  onChange={(e) => setNewName(e.target.value)}
                />
              </div>
              <div className="field">
                <label className="fld">Description (optional)</label>
                <input
                  type="text"
                  value={newDesc}
                  placeholder="what this set is for"
                  onChange={(e) => setNewDesc(e.target.value)}
                />
              </div>
            </div>
            <div className="row-flex" style={{ marginTop: 10 }}>
              <Badge tone="info">
                {approved.length} approved case{approved.length === 1 ? "" : "s"} will be pinned
              </Badge>
              <Button variant="primary" disabled={!newName.trim() || create.isPending} onClick={() => create.mutate()}>
                {create.isPending ? "Creating…" : "Create bundle"}
              </Button>
            </div>
          </>
        ) : (
          <>
            <div className="row-flex">
              <label className="fld" style={{ margin: 0 }}>
                Format <Hint text={FORMAT_HINT} />
              </label>
              <select value={format} onChange={(e) => setFormat(e.target.value as ExportFormat)} title="Export format">
                {EXPORT_FORMATS.map((f) => (
                  <option key={f.value} value={f.value}>
                    {f.label}
                  </option>
                ))}
              </select>
              <label className="fld" style={{ margin: 0 }}>
                Bundle
              </label>
              <select value={target?.id ?? ""} onChange={(e) => setTid(e.target.value)} title="Bundle to export">
                {testsetList.map((t) => (
                  <option key={t.id} value={t.id}>
                    {t.name}
                  </option>
                ))}
              </select>
              {target && (
                <Button variant="primary" onClick={() => doExport(target)}>
                  ⬇ Download
                </Button>
              )}
            </div>
            {target && (
              <span style={{ color: "var(--muted)", fontSize: "0.85rem" }}>
                {target.name} · {target.case_ids.length} case{target.case_ids.length === 1 ? "" : "s"} included
                (pinned at creation).
              </span>
            )}
          </>
        )}
        {runs.length > 0 && (
          <div style={{ marginTop: 14 }}>
            <label className="fld">Recent exports</label>
            <table className="tbl">
              <thead>
                <tr>
                  <th>File</th>
                  <th>Format</th>
                  <th>Testset</th>
                  <th>Time</th>
                </tr>
              </thead>
              <tbody>
                {runs.map((r, i) => (
                  <tr key={i}>
                    <td style={{ fontFamily: "monospace", fontSize: "0.82rem" }}>{r.filename}</td>
                    <td>
                      <Badge tone="info">{r.format}</Badge>
                    </td>
                    <td>{r.testset}</td>
                    <td style={{ color: "var(--muted)" }}>{r.at}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>

      <Card title="Your bundles (testsets)">
        <p style={{ color: "var(--muted)", fontSize: "0.85rem", marginTop: 0 }}>
          A bundle pins a snapshot of the approved cases at creation — later approvals don't change
          it. Create a new bundle whenever you want a fresh snapshot.
        </p>
        {testsets.isLoading ? (
          <Empty>Loading…</Empty>
        ) : testsetList.length === 0 ? (
          <Empty>
            No bundles yet —{" "}
            {approved.length > 0
              ? "create your first one in the Download card above."
              : "approve cases in the review queue, then bundle them to export."}
          </Empty>
        ) : (
          <>
            {/* Compact create row (folded in from the old standalone card) so
                bundles can be created right where they are listed. Only shown
                once bundles exist — the zero-bundle case is handled by the
                guided "Bundle first" row in the Download card. */}
            {approved.length > 0 && (
              <div className="row-flex" style={{ marginBottom: 14 }}>
                <label className="fld" style={{ margin: 0 }}>
                  New bundle from approved cases:
                </label>
                <input
                  type="text"
                  style={{ width: 190 }}
                  placeholder="name (e.g. support-regression-v2)"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                />
                <input
                  type="text"
                  style={{ width: 220 }}
                  placeholder="description (optional)"
                  value={newDesc}
                  onChange={(e) => setNewDesc(e.target.value)}
                />
                <Badge tone="info">
                  {approved.length} approved case{approved.length === 1 ? "" : "s"} will be pinned
                </Badge>
                <Button variant="primary" disabled={!newName.trim() || create.isPending} onClick={() => create.mutate()}>
                  {create.isPending ? "Creating…" : "Create bundle"}
                </Button>
              </div>
            )}
            <table className="tbl">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Description</th>
                  <th>Cases</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>
                {testsetList.map((t) => (
                  <tr key={t.id}>
                    <td style={{ fontWeight: 600 }}>{t.name}</td>
                    <td style={{ color: "var(--muted)" }}>{t.description || "—"}</td>
                    <td>{t.case_ids.length}</td>
                    <td>
                      <div className="card-actions">
                        <Button variant="ghost" onClick={() => doExport(t)}>
                          ⬇ {ACTION_OF.get(format)}
                        </Button>
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Card>
    </div>
  );
}
