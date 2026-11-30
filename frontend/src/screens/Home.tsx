import { useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, demoMode } from "../api";
import { setDemoHandoff } from "../demoHandoff";
import { Badge, Button, Card, Empty, EmptyAction } from "../ui";
import { usePipelineStatus } from "../pipeline";

/** Why each pipeline stage matters, in plain language — keyed by the step keys
 *  from ../pipeline.tsx so the hero can explain the "next up" stage to a
 *  first-time user instead of just restating where they are. */
const WHY: Record<string, string> = {
  upload: "Generation quality depends on realistic seed data — start with real conversations.",
  anonymize: "Private details must be masked before anything downstream runs.",
  vocabulary: "Extraction teaches the generator your product's terms and user intents.",
  spec: "Describe the responses you want so cases can judge against them.",
  generate: "Create a batch of realistic noisy cases.",
  review: "Approve or fix cases before they're exported.",
  export: "Download curated cases for your eval tooling.",
};

/** Project home — a control center, not a checklist dump. The pipeline strip
 *  (global) shows where you are; the hero card answers "what should I do
 *  next" from the same real query data (audit P1-5: nothing hardcoded). */
export default function Home() {
  const { pid = "" } = useParams();
  const base = `/p/${pid}`;
  const { steps, nextStep, caseCount, approved, pending, rejected, seedCount, loading } = useHomeCounts();

  const spec = useQuery({ queryKey: ["spec"], queryFn: () => api.getSpec(), retry: false });
  const rejectedCount = rejected;

  const pipelineDone = steps.every((s) => s.state === "done");
  // nextStep only covers "active" stages. A fully-reviewed project that hasn't
  // exported yet has no active step — fall back to the first unfinished one so
  // the hero still points at Export rather than saying "checking…".
  const next = nextStep ?? steps.find((s) => s.state === "todo") ?? null;

  return (
    <div>
      <h1>Home</h1>
      <p>
        Turn raw support conversations into eval-ready test cases: upload data, mask personal
        details, capture vocabulary and intents, describe what a good response looks like, then
        generate, review, and export. The strip under the top bar shows where you are.
        {demoMode.value && " You're running in demo mode, so the data below is a built-in mock, illustrative only."}
      </p>

      <div className="hero">
        <div className="hero-kicker">Next up</div>
        {loading ? (
          <p style={{ margin: 0 }}>Checking project status…</p>
        ) : pipelineDone ? (
          <>
            <h2>All stages complete — your testset is ready</h2>
            <p style={{ marginBottom: 0 }}>
              You've taken raw conversations all the way to approved test cases. Download the
              bundle in the format your eval tooling expects.
            </p>
            <div style={{ marginTop: 10 }}>
              <Link to={`${base}/export`} className="btn btn-primary" style={{ textDecoration: "none" }}>
                Go to Export →
              </Link>
            </div>
          </>
        ) : next ? (
          <>
            <h2>{next.label}</h2>
            <p style={{ marginBottom: 0 }}>{WHY[next.key] ?? `${next.detail}.`}</p>
            <p style={{ margin: "4px 0 0", color: "var(--muted)", fontSize: "0.86rem" }}>{next.detail}</p>
            <div style={{ marginTop: 10 }}>
              <Link to={`${base}/${next.to}`} className="btn btn-primary" style={{ textDecoration: "none" }}>
                Continue →
              </Link>
            </div>
          </>
        ) : (
          <p style={{ margin: 0 }}>Checking project status…</p>
        )}
      </div>

      <div className="grid-2">
        <Card title="Pipeline">
          <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
            {/* Only stages with a page of their own are listed — masking and
                vocabulary live inside the Your data page, not as steps here. */}
            {steps.filter((s) => s.hasPage).map((s, i) => (
              <Link
                key={s.key}
                to={`${base}/${s.to}`}
                className={s.state === "done" ? "stage-done" : s.state === "active" ? "stage-active" : undefined}
                title={`${s.label} — ${s.detail}`}
                aria-label={`${s.label}: ${s.detail}`}
                style={{ textDecoration: "none", color: "inherit", display: "flex", gap: 8, alignItems: "baseline" }}
              >
                <span
                  className="stage-num"
                  style={{ width: 20, height: 20, fontSize: "0.68rem" }}
                >
                  {s.state === "done" ? "✓" : i + 1}
                </span>
                <span style={{ fontWeight: 600, minWidth: 150 }}>{s.label}</span>
                <span style={{ color: "var(--muted)", fontSize: "0.84rem" }}>{s.detail}</span>
              </Link>
            ))}
          </div>
        </Card>

        <div style={{ display: "grid", gap: 16, alignContent: "start" }}>
          <Card title="Review queue">
            {caseCount === 0 ? (
              <>
                <EmptyAction to={`${base}/cases/generate`} label="Open the Generate wizard →">
                  No cases yet — the Generate wizard creates a batch of realistic test cases from
                  your data.
                </EmptyAction>
                {/* Only for a completely empty project (zero seeds AND zero cases):
                    once real data exists the demo entry would only distract. */}
                {seedCount === 0 && !loading && <ExploreDemoLink />}
              </>
            ) : (
              <>
                <div className="row-flex" style={{ marginBottom: 10 }}>
                  <Badge tone="warn">{pending} pending</Badge>
                  <Badge tone="ok">{approved} approved</Badge>
                  {rejectedCount > 0 && <Badge tone="bad">{rejectedCount} rejected</Badge>}
                </div>
                {pending > 0 ? (
                  <Link to={`${base}/cases/review`} className="btn btn-primary" style={{ textDecoration: "none" }}>
                    Review {pending} pending case{pending === 1 ? "" : "s"} →
                  </Link>
                ) : (
                  <Link to={`${base}/cases/review`} style={{ fontSize: "0.9rem" }}>
                    Open the review queue →
                  </Link>
                )}
              </>
            )}
          </Card>

          <Card title="Good responses">
            {spec.isLoading ? (
              <Badge tone="info">loading…</Badge>
            ) : spec.data ? (
              <>
                <div className="row-flex" style={{ marginBottom: 10 }}>
                  <Badge tone="info">v{spec.data.version}</Badge>
                  <Badge tone="ok">{spec.data.tone.preset}</Badge>
                  <span style={{ color: "var(--muted)", fontSize: "0.86rem" }}>
                    {spec.data.must_include.length} must-include fact{spec.data.must_include.length === 1 ? "" : "s"}
                  </span>
                </div>
                <Link to={`${base}/spec`} style={{ fontSize: "0.9rem" }}>
                  Edit the spec →
                </Link>
              </>
            ) : (
              <Empty>
                No spec yet — describe how the assistant should respond so generated cases match your bar.
              </Empty>
            )}
          </Card>
        </div>
      </div>
    </div>
  );
}

/** Wraps usePipelineStatus and adds the rejected count the old Dashboard
 *  computed directly from the cases query. */
function useHomeCounts() {
  const status = usePipelineStatus();
  const cases = useQuery({ queryKey: ["cases"], queryFn: () => api.listCases() });
  const rejected = cases.data?.filter((c) => c.status === "rejected").length ?? 0;
  return { ...status, rejected };
}

/** Secondary "try the demo" action for a completely empty project: one click
 *  seeds a demo project server-side (POST /v1/demo-project) and jumps into its
 *  running pipeline — the same entry the first-run screen offers. */
function ExploreDemoLink() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const explore = () => {
    if (busy) return;
    setBusy(true);
    setError(null);
    api
      .createDemoProject()
      .then((r) => {
        setDemoHandoff({
          pid: r.id,
          anonymizeJobId: r.jobs.anonymize ?? null,
          analyzeJobId: r.jobs.analyze ?? null,
        });
        // A different project id — refresh the pinned project-name cache
        // (staleTime: Infinity) before the layout re-renders under the new pid.
        void qc.invalidateQueries({ queryKey: ["project"] });
        navigate(`/p/${r.id}/data`);
      })
      .catch((e: unknown) => {
        setError(e instanceof Error ? e.message : String(e));
        setBusy(false);
      });
  };
  return (
    <div style={{ marginTop: 12, display: "grid", gap: 6, justifyItems: "center" }}>
      <Button variant="ghost" disabled={busy} onClick={explore}>
        {busy ? "Preparing demo…" : "or explore with demo data — no upload needed"}
      </Button>
      {error && <p className="err-hint">{error}</p>}
    </div>
  );
}
