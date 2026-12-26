import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api, type TestCase } from "../api";
import { Badge, Button, Card, Empty, EmptyAction, Modal, NoisyText } from "../ui";

function CaseCard({
  c,
  editing,
  busy,
  selected,
  onApprove,
  onReject,
  onToggleEdit,
  onEditDone,
}: {
  c: TestCase;
  /** controlled by the parent so the `e` key can toggle it too */
  editing: boolean;
  /** a single-case approve/reject mutation is in flight */
  busy: boolean;
  /** keyboard-curation highlight (j/k selection) */
  selected: boolean;
  onApprove: () => void;
  onReject: () => void;
  onToggleEdit: () => void;
  onEditDone: () => void;
}) {
  const qc = useQueryClient();
  const [userText, setUserText] = useState(c.turns[0]?.text ?? "");
  const [resp, setResp] = useState(c.expected.response);
  const [inspect, setInspect] = useState(false);

  const editSave = useMutation({
    mutationFn: () => api.reviewCase(c.id, "edit", { userText, expectedResponse: resp }),
    onSuccess: () => {
      onEditDone();
      qc.invalidateQueries({ queryKey: ["cases"] });
    },
  });

  const statusTone = c.status === "approved" ? "ok" : c.status === "rejected" ? "bad" : "warn";

  return (
    <Card
      className={selected ? "selected" : ""}
      title={
        <span className="row-flex">
          <code>{c.id}</code>
          <Badge tone="info">{c.intent}</Badge>
          <Badge>
            {c.persona.name} · {c.persona.register}
          </Badge>
          <Badge>CMD {c.cmd.toFixed(2)}</Badge>
          <Badge tone={statusTone}>{c.status}</Badge>
        </span>
      }
      actions={
        <div className="card-actions">
          <Button variant="primary" onClick={onApprove} disabled={busy}>
            Approve
          </Button>
          <Button variant="danger" onClick={onReject} disabled={busy}>
            Reject
          </Button>
          <Button onClick={onToggleEdit}>{editing ? "Cancel" : "Edit"}</Button>
        </div>
      }
    >
      <div className="casewalk">
        {c.turns.map((t, i) => (
          <div key={i} className={`bubble ${t.role}`}>
            <div style={{ fontSize: "0.68rem", color: "var(--muted)", marginBottom: 2 }}>
              {t.role === "user" ? `${c.persona.name} (user)` : "assistant"}
            </div>
            {t.role === "user" ? (
              editing && i === 0 ? (
                <textarea value={userText} onChange={(e) => setUserText(e.target.value)} />
              ) : (
                <div>
                  <NoisyText text={t.text} />
                  {t.clean && (
                    <>
                      {" "}
                      <button className="btn btn-ghost" style={{ padding: "0 6px", fontSize: "0.75rem" }} onClick={() => setInspect(!inspect)}>
                        {inspect ? "hide" : "before/after"}
                      </button>
                    </>
                  )}
                  {inspect && t.clean && (
                    <div style={{ marginTop: 8, fontSize: "0.82rem" }}>
                      <div className="diff-del">clean seed: {t.clean}</div>
                      <div className="diff-add">generated: {t.text}</div>
                      <div style={{ color: "var(--muted)", marginTop: 4 }}>ops: {(t.ops ?? []).join(", ")}</div>
                    </div>
                  )}
                </div>
              )
            ) : (
              t.text
            )}
          </div>
        ))}
      </div>

      {editing ? (
        <div className="field">
          <label className="fld">Expected response</label>
          <textarea value={resp} onChange={(e) => setResp(e.target.value)} style={{ minHeight: 90 }} />
          <div className="row-flex" style={{ marginTop: 8 }}>
            <Button variant="primary" onClick={() => editSave.mutate()} disabled={editSave.isPending}>
              Save edit (approves)
            </Button>
          </div>
        </div>
      ) : (
        <div>
          <label className="fld">Expected response (spec v{c.expected.spec_version})</label>
          <div className="ex-card" style={{ marginBottom: 8 }}>
            {c.expected.response}
          </div>
          <label className="fld">Assertions</label>
          <div className="assertions">
            {c.expected.assertions.map((a, i) => (
              <div key={i} className="assertion">
                <span className="scorer">{a.scorer}</span>
                {a.pattern && <code>{a.negate ? "NOT " : ""}/{a.pattern}/</code>}
                {a.criterion && <span>{a.criterion}</span>}
                {a.source && <span style={{ color: "var(--muted)" }}>← {a.source}</span>}
              </div>
            ))}
          </div>
        </div>
      )}
    </Card>
  );
}

export default function Review() {
  const { pid = "" } = useParams();
  const qc = useQueryClient();
  const cases = useQuery({ queryKey: ["cases"], queryFn: () => api.listCases() });
  const [fIntent, setFIntent] = useState("all");
  const [fStatus, setFStatus] = useState("pending");
  const [fPersona, setFPersona] = useState("all");
  const [fCmd, setFCmd] = useState("all");

  /* keyboard-first curation state */
  const [selIdx, setSelIdx] = useState(0);
  /** ids currently in edit mode — a Set keeps the old per-card behavior where
   *  several cards could be edited at once */
  const [editingIds, setEditingIds] = useState<ReadonlySet<string>>(new Set());
  /** id shown in the reject modal, null = closed */
  const [rejectingId, setRejectingId] = useState<string | null>(null);
  const [rejectReason, setRejectReason] = useState("");
  const [bulkOpen, setBulkOpen] = useState(false);
  const [bulkRunning, setBulkRunning] = useState(false);
  const [bulkDone, setBulkDone] = useState(0);
  const [bulkErr, setBulkErr] = useState<string | null>(null);

  /** wrapper element per rendered card — used to highlight + scroll the selection */
  const cardRefs = useRef(new Map<string, HTMLDivElement>());

  const intents = useMemo(() => Array.from(new Set(cases.data?.map((c) => c.intent) ?? [])), [cases.data]);
  const personas = useMemo(() => Array.from(new Set(cases.data?.map((c) => c.persona.register) ?? [])), [cases.data]);
  // CMD banding: low / medium / high thirds of the 0–1 scale.
  const cmdBand = (cmd: number) => (cmd <= 0.34 ? "low" : cmd <= 0.67 ? "medium" : "high");
  const filtered = useMemo(
    () =>
      cases.data?.filter(
        (c) =>
          (fIntent === "all" || c.intent === fIntent) &&
          (fStatus === "all" || c.status === fStatus) &&
          (fPersona === "all" || c.persona.register === fPersona) &&
          (fCmd === "all" || cmdBand(c.cmd) === fCmd),
      ) ?? [],
    [cases.data, fIntent, fStatus, fPersona, fCmd],
  );
  const pendingShown = useMemo(() => filtered.filter((c) => c.status === "pending"), [filtered]);

  // Selection is an index into the FILTERED list; clamping it on read keeps it
  // valid whenever the list shrinks (after an approve under the pending filter,
  // a filter switch, …) so curation can continue in place.
  const selIdxEff = Math.min(selIdx, Math.max(filtered.length - 1, 0));
  const selectedId = filtered[selIdxEff]?.id;

  // Keep the keyboard-selected card in view; the .selected highlight itself is
  // declarative (Card className prop).
  useEffect(() => {
    if (selectedId) cardRefs.current.get(selectedId)?.scrollIntoView({ block: "nearest" });
  }, [selectedId]);

  // Single-case approve — card buttons and the `a` key both land here.
  const approveMut = useMutation({
    mutationFn: (id: string) => api.reviewCase(id, "approve"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["cases"] }),
  });

  // Single-case reject — always carries a reason string.
  const rejectMut = useMutation({
    mutationFn: (args: { id: string; reason: string }) => api.reviewCase(args.id, "reject", undefined, args.reason),
    onSuccess: () => {
      setRejectingId(null);
      setRejectReason("");
      qc.invalidateQueries({ queryKey: ["cases"] });
    },
  });

  const openReject = useCallback((id: string) => {
    rejectMut.reset();
    setRejectReason("");
    setRejectingId(id);
  }, [rejectMut]);

  const confirmReject = () => {
    if (rejectingId === null) return;
    // §7.2: the reason is sent to the backend as `reason` and kept with the
    // case (provenance.review_reason) — that's why the modal requires one.
    rejectMut.mutate({ id: rejectingId, reason: rejectReason.trim() });
  };

  const toggleEdit = (id: string) =>
    setEditingIds((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const closeEdit = (id: string) =>
    setEditingIds((prev) => {
      const next = new Set(prev);
      next.delete(id);
      return next;
    });

  // Keyboard-first curation: j/k move through the filtered list, a approves,
  // r opens the reject modal, e toggles edit. Ignored while the user is typing
  // in a field or while a modal / bulk run is up.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      const t = e.target;
      if (
        t instanceof HTMLElement &&
        (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)
      )
        return;
      if (rejectingId !== null || bulkOpen || bulkRunning) return;
      if (!filtered.length) return;
      const k = e.key.toLowerCase();
      if (k === "j" || k === "k") {
        e.preventDefault();
        setSelIdx((i) => (k === "j" ? Math.min(i + 1, filtered.length - 1) : Math.max(i - 1, 0)));
      } else if (k === "a") {
        const c = filtered[selIdxEff];
        if (c) approveMut.mutate(c.id);
      } else if (k === "r") {
        const c = filtered[selIdxEff];
        if (c) openReject(c.id);
      } else if (k === "e") {
        const c = filtered[selIdxEff];
        if (c) toggleEdit(c.id);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // exhaustive-deps correctness: approveMut/openReject are captured by the
    // handler; re-subscribing one window listener is cheap.
  }, [filtered, selIdxEff, rejectingId, bulkOpen, bulkRunning, approveMut, openReject]);

  // Bulk approve: one api call per pending case in the filtered list, then a
  // single ["cases"] invalidation for the whole batch.
  const bulkApprove = async () => {
    setBulkRunning(true);
    setBulkDone(0);
    setBulkErr(null);
    let ok = 0;
    try {
      for (const c of pendingShown) {
        await api.reviewCase(c.id, "approve");
        ok += 1;
        setBulkDone(ok);
      }
      setBulkOpen(false);
    } catch (err) {
      setBulkErr(err instanceof Error ? err.message : String(err));
    } finally {
      setBulkRunning(false);
      qc.invalidateQueries({ queryKey: ["cases"] });
    }
  };

  const rejecting = cases.data?.find((c) => c.id === rejectingId);
  const hasAnyCase = (cases.data?.length ?? 0) > 0;

  return (
    <div>
      <h1>Review queue</h1>
      <p>Approve, reject, or edit generated cases. Approved cases are what exports include — rejection reasons are kept with each case.</p>

      <div className="segmented" style={{ marginBottom: 16 }}>
        <Link to={`/p/${pid}/cases/generate`}>Generate</Link>
        <Link to={`/p/${pid}/cases/review`} className="on">
          Review queue
        </Link>
      </div>

      <div className="filters">
        <select value={fIntent} onChange={(e) => setFIntent(e.target.value)}>
          <option value="all">All intents</option>
          {intents.map((i) => (
            <option key={i}>{i}</option>
          ))}
        </select>
        <select value={fPersona} onChange={(e) => setFPersona(e.target.value)} title="Persona register">
          <option value="all">All personas</option>
          {personas.map((p) => (
            <option key={p}>{p}</option>
          ))}
        </select>
        <select value={fCmd} onChange={(e) => setFCmd(e.target.value)} title="CMD band">
          {["all", "low", "medium", "high"].map((b) => (
            <option key={b} value={b}>
              {b === "all" ? "Any CMD" : `CMD ${b}`}
            </option>
          ))}
        </select>
        <select value={fStatus} onChange={(e) => setFStatus(e.target.value)}>
          {["pending", "approved", "rejected", "all"].map((s) => (
            <option key={s}>{s}</option>
          ))}
        </select>
        <span style={{ color: "var(--muted)", fontSize: "0.85rem", alignSelf: "center" }}>
          {filtered.length} case{filtered.length === 1 ? "" : "s"}
        </span>
      </div>

      {filtered.length > 0 && (
        <div className="row-flex" style={{ justifyContent: "space-between", marginBottom: 10 }}>
          <span style={{ color: "var(--muted)", fontSize: "0.8rem" }}>
            <span className="kbd">j</span>/<span className="kbd">k</span> navigate · <span className="kbd">a</span> approve ·{" "}
            <span className="kbd">r</span> reject · <span className="kbd">e</span> edit
          </span>
          {pendingShown.length > 0 && (
            <Button onClick={() => setBulkOpen(true)} disabled={bulkRunning}>
              Approve all pending shown ({pendingShown.length})
            </Button>
          )}
        </div>
      )}

      {cases.isLoading ? (
        <Empty>Loading…</Empty>
      ) : !hasAnyCase ? (
        <EmptyAction to={`/p/${pid}/cases/generate`} label="Generate a batch">
          Nothing to review yet — generate a batch first.
        </EmptyAction>
      ) : !filtered.length ? (
        <Empty>No cases match these filters.</Empty>
      ) : (
        filtered.map((c) => (
          <div
            key={c.id}
            ref={(el) => {
              if (el) cardRefs.current.set(c.id, el);
              else cardRefs.current.delete(c.id);
            }}
          >
            <CaseCard
              c={c}
              editing={editingIds.has(c.id)}
              busy={approveMut.isPending || rejectMut.isPending}
              selected={c.id === selectedId}
              onApprove={() => approveMut.mutate(c.id)}
              onReject={() => openReject(c.id)}
              onToggleEdit={() => toggleEdit(c.id)}
              onEditDone={() => closeEdit(c.id)}
            />
          </div>
        ))
      )}

      {rejectingId !== null && (
        <Modal
          title="Reject this case"
          onClose={() => setRejectingId(null)}
          footer={
            <>
              <Button onClick={() => setRejectingId(null)}>Cancel</Button>
              <Button variant="danger" onClick={confirmReject} disabled={!rejectReason.trim() || rejectMut.isPending}>
                Reject case
              </Button>
            </>
          }
        >
          <p style={{ margin: "0 0 10px", color: "var(--muted)", fontSize: "0.85rem" }}>
            Case <code>{rejectingId}</code>
            {rejecting ? ` · ${rejecting.intent}` : ""} will be marked <strong>rejected</strong>.
          </p>
          <div className="field">
            <label className="fld">Reason</label>
            <textarea
              autoFocus
              value={rejectReason}
              onChange={(e) => setRejectReason(e.target.value)}
              placeholder="What's wrong with it? The reason is stored with the case's provenance."
              style={{ minHeight: 90 }}
            />
            {rejectMut.isError && <div className="err-hint">Reject failed: {rejectMut.error.message}</div>}
          </div>
        </Modal>
      )}

      {bulkOpen && (
        <Modal
          title="Approve all pending shown"
          onClose={() => setBulkOpen(false)}
          footer={
            <>
              <Button onClick={() => setBulkOpen(false)} disabled={bulkRunning}>
                Cancel
              </Button>
              <Button variant="primary" onClick={bulkApprove} disabled={bulkRunning}>
                Approve {pendingShown.length} case{pendingShown.length === 1 ? "" : "s"}
              </Button>
            </>
          }
        >
          <p style={{ marginTop: 0 }}>
            This will approve {pendingShown.length} cases as they are. You can still edit them later from the All view.
          </p>
          {bulkRunning && (
            <div style={{ color: "var(--muted)", fontSize: "0.85rem" }}>
              Approving… {bulkDone}/{pendingShown.length}
            </div>
          )}
          {bulkErr && <div className="err-hint">{bulkErr}</div>}
        </Modal>
      )}
    </div>
  );
}
