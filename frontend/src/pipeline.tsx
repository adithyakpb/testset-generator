import { Link, useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api";

/** Single source of truth for "where is this project in the pipeline".
 *  Extracted from the old Dashboard checklist (audit P1-5 fix) so the
 *  Home screen, the global pipeline strip, and the Generate readiness
 *  gate all agree — one set of queries, one set of rules. */

export type StepState = "done" | "active" | "todo";

export interface PipelineStep {
  key: string;
  /** Original stage number (1–7) in the conceptual pipeline. */
  n: number;
  label: string;
  to: string;
  /** True only when the stage has a page of its own to link to. Stages that
   *  live inside another page (masking / vocabulary ride along on "Your data")
   *  are not shown as standalone, navigable pipeline steps. */
  hasPage: boolean;
  state: StepState;
  detail: string;
}

export interface PipelineStatus {
  steps: PipelineStep[];
  /** First not-yet-done step — the "what should I do next" answer. */
  nextStep: PipelineStep | null;
  seedCount: number;
  allAnonymized: boolean;
  hasSpec: boolean;
  specVersion?: number;
  caseCount: number;
  approved: number;
  pending: number;
  testsetCount: number;
  loading: boolean;
}

export function usePipelineStatus(): PipelineStatus {
  const cases = useQuery({ queryKey: ["cases"], queryFn: () => api.listCases() });
  const seeds = useQuery({ queryKey: ["seeds"], queryFn: () => api.listSeeds() });
  const lexicon = useQuery({ queryKey: ["lexicon"], queryFn: () => api.listLexicon() });
  const intents = useQuery({ queryKey: ["intents"], queryFn: () => api.listIntents() });
  const spec = useQuery({ queryKey: ["spec"], queryFn: () => api.getSpec(), retry: false });
  const testsets = useQuery({ queryKey: ["testsets"], queryFn: () => api.listTestsets() });

  const seedCount = seeds.data?.length ?? 0;
  const anonymized = seeds.data?.filter((s) => s.pii_status === "anonymized").length ?? 0;
  const lexiconCount = lexicon.data?.length ?? 0;
  const intentCount = intents.data?.length ?? 0;
  const caseCount = cases.data?.length ?? 0;
  const approved = cases.data?.filter((c) => c.status === "approved").length ?? 0;
  const pending = cases.data?.filter((c) => c.status === "pending").length ?? 0;
  const testsetCount = testsets.data?.length ?? 0;
  const specVersion = spec.data?.version;
  const allAnonymized = seedCount > 0 && anonymized === seedCount;

  const steps: PipelineStep[] = [
    {
      key: "upload",
      n: 1,
      label: "Upload data",
      to: "data",
      hasPage: true,
      state: seedCount > 0 ? "done" : "active",
      detail: seedCount > 0 ? `${seedCount} source${seedCount === 1 ? "" : "s"}` : "add a CSV / JSONL / text file",
    },
    {
      key: "anonymize",
      n: 2,
      label: "Mask personal data",
      to: "data",
      // Lives inside the Your data page (stage 2) — no page of its own yet, so
      // it is not a standalone pipeline step.
      hasPage: false,
      state: seedCount === 0 ? "todo" : allAnonymized ? "done" : "active",
      detail:
        seedCount === 0
          ? "run after uploading"
          : allAnonymized
            ? "all sources masked"
            : `${anonymized}/${seedCount} sources masked`,
    },
    {
      key: "vocabulary",
      n: 3,
      label: "Vocabulary & intents",
      to: "data",
      // Lives inside the Your data page (stage 3) — no page of its own yet.
      hasPage: false,
      state: lexiconCount > 0 || intentCount > 0 ? "done" : seedCount === 0 ? "todo" : "active",
      detail:
        lexiconCount > 0 || intentCount > 0
          ? `${lexiconCount} terms · ${intentCount} intents`
          : seedCount === 0
            ? "needs uploaded data"
            : "run extraction",
    },
    {
      key: "spec",
      n: 4,
      label: "Good responses",
      to: "spec",
      hasPage: true,
      state: specVersion !== undefined ? "done" : "active",
      detail: specVersion !== undefined ? `v${specVersion} saved` : "describe how responses should look",
    },
    {
      key: "generate",
      n: 5,
      label: "Generate",
      to: "cases/generate",
      hasPage: true,
      state: caseCount > 0 ? "done" : "active",
      detail: caseCount > 0 ? `${caseCount} cases generated` : "run the wizard",
    },
    {
      key: "review",
      n: 6,
      label: "Review",
      to: "cases/review",
      hasPage: true,
      state: approved > 0 ? "done" : caseCount > 0 ? "active" : "todo",
      detail: caseCount > 0 ? `${approved} approved · ${pending} pending` : "no cases yet",
    },
    {
      key: "export",
      n: 7,
      label: "Export",
      to: "export",
      hasPage: true,
      state: testsetCount > 0 ? "done" : "todo",
      detail: testsetCount > 0 ? `${testsetCount} bundle${testsetCount === 1 ? "" : "s"} ready` : "download your cases",
    },
  ];

  // Prefer the first *active* stage; if nothing is in flight (e.g. review
  // done but no bundle created yet), fall back to the first not-done stage
  // so the "next up" guidance never goes blank before the pipeline ends.
  const nextStep = steps.find((s) => s.state === "active") ?? steps.find((s) => s.state === "todo") ?? null;
  return {
    steps,
    nextStep,
    seedCount,
    allAnonymized,
    hasSpec: specVersion !== undefined,
    specVersion,
    caseCount,
    approved,
    pending,
    testsetCount,
    loading: seeds.isLoading || cases.isLoading || spec.isLoading,
  };
}

/** Can a generation job run right now? Hard blockers come from the backend's
 *  own guards (analyze/generate require every seed masked); a missing spec is
 *  only a warning — template-only generation still works without one. */
export function useGenerateReadiness(): {
  loading: boolean;
  ready: boolean;
  blockers: string[];
  warnings: string[];
  hasSeeds: boolean;
  allAnonymized: boolean;
  hasSpec: boolean;
} {
  const seeds = useQuery({ queryKey: ["seeds"], queryFn: () => api.listSeeds() });
  const spec = useQuery({ queryKey: ["spec"], queryFn: () => api.getSpec(), retry: false });

  const seedCount = seeds.data?.length ?? 0;
  const anonymized = seeds.data?.filter((s) => s.pii_status === "anonymized").length ?? 0;
  const allAnonymized = seedCount > 0 && anonymized === seedCount;
  const hasSpec = spec.data !== undefined;

  const blockers: string[] = [];
  if (seedCount === 0) blockers.push("No data uploaded yet — add a file on the Your data page.");
  else if (!allAnonymized) blockers.push("Personal data isn't masked yet — run masking on the Your data page first.");

  const warnings: string[] = [];
  if (seedCount > 0 && allAnonymized && !hasSpec)
    warnings.push("No response spec saved yet — cases will use generic expectations. Describing good responses first is recommended.");

  return {
    loading: seeds.isLoading || spec.isLoading,
    ready: blockers.length === 0,
    blockers,
    warnings,
    hasSeeds: seedCount > 0,
    allAnonymized,
    hasSpec,
  };
}

/** Compact always-visible pipeline stepper rendered under the topbar.
 *  Answers "where am I / what's done / what's next" on every page. Only steps
 *  that have a page of their own are rendered — the mask / vocabulary stages
 *  live inside the Your data page, so they are not standalone links here. */
export function PipelineStrip() {
  const { pid = "" } = useParams();
  const { steps } = usePipelineStatus();
  const visible = steps.filter((s) => s.hasPage);
  return (
    <nav className="pipeline-strip" aria-label="Pipeline progress">
      {visible.map((s, i) => (
        <span key={s.key} style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
          {i > 0 && (
            <span className="strip-sep" aria-hidden>
              →
            </span>
          )}
          <Link to={`/p/${pid}/${s.to}`} className={`strip-step ${s.state}`} title={s.detail}>
            <span className="n">{s.state === "done" ? "✓" : i + 1}</span>
            {s.label}
          </Link>
        </span>
      ))}
    </nav>
  );
}
