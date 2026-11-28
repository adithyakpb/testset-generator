import { useEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api, pollJob, type Job } from "./api";

/* Hand-off from the "Explore with demo data" entry point (POST
 * /v1/demo-project) into the visible pipeline.
 *
 * The backend seeds the project and enqueues its jobs BEFORE the SPA navigates
 * into it, so the job ids must survive the FirstRun → ProjectLayout
 * transition. This module stashes them; the Data screen consumes them on
 * mount (useDemoHandoff) so the user lands on a pipeline that is visibly
 * RUNNING instead of a dead dashboard — and, when the backend used the chained
 * flow (no analyze job upfront), extraction is triggered here once anonymize
 * succeeds, reusing the same pollJob the pipeline screens use. */

export interface DemoHandoff {
  pid: string;
  /** Anonymize job id from the create response — defensively optional (the
   * contract says it is normally present; absent → nothing to poll). */
  anonymizeJobId?: string | null;
  /** Analyze job id when the backend enqueued analysis upfront. Absent →
   * chained flow: extractLexicon(pid) fires after anonymize succeeds. */
  analyzeJobId?: string | null;
}

let pending: DemoHandoff | null = null;

/** Stash the hand-off right after POST /v1/demo-project resolves — called by
 *  the entry-point screens before they navigate into the new project. */
export function setDemoHandoff(h: DemoHandoff | null): void {
  pending = h;
}

/** Take the pending hand-off if it targets this project; consuming clears it
 *  so a later navigation never replays stale jobs. */
function takeHandoff(pid: string): DemoHandoff | null {
  if (!pending || pending.pid !== pid) return null;
  const h = pending;
  pending = null;
  return h;
}

/** Consume the pending demo hand-off inside the project. Returns job snapshots
 *  for the Data screen to render (progress bars) while the seeded pipeline
 *  runs; cache invalidation keeps every screen in sync with what the backend
 *  already did server-side. */
export function useDemoHandoff(pid: string): { anonJob: Job | null; extractJob: Job | null } {
  const qc = useQueryClient();
  const [anonJob, setAnonJob] = useState<Job | null>(null);
  const [extractJob, setExtractJob] = useState<Job | null>(null);
  const consumed = useRef(false);

  useEffect(() => {
    if (consumed.current) return;
    const h = takeHandoff(pid);
    if (!h) return;
    consumed.current = true;

    // The backend inserted seeds and enqueued jobs server-side — refresh the
    // caches the navigation would otherwise show stale (empty) data for.
    void qc.invalidateQueries({ queryKey: ["project"] });
    void qc.invalidateQueries({ queryKey: ["seeds"] });
    void qc.invalidateQueries({ queryKey: ["rejects"] });

    const finishExtract = () => {
      void qc.invalidateQueries({ queryKey: ["lexicon"] });
      void qc.invalidateQueries({ queryKey: ["intents"] });
    };

    // Chained flow (no analyze job upfront): POST lexicon, then poll it —
    // the same call and poller the Data screen's own extract button uses.
    const runExtract = async () => {
      try {
        const stub = await api.extractLexicon(pid);
        await pollJob(stub.id, setExtractJob);
        finishExtract();
      } catch {
        // Extraction stays available as a manual button on this screen — a
        // failure here must not block the user from re-running it.
      }
    };

    // Upfront-analysis flow: the backend already enqueued analyze — just poll
    // it for progress.
    if (h.analyzeJobId) {
      pollJob(h.analyzeJobId, setExtractJob)
        .then(finishExtract)
        .catch(() => {});
    }

    if (h.anonymizeJobId) {
      pollJob(h.anonymizeJobId, setAnonJob)
        .then((j) => {
          void qc.invalidateQueries({ queryKey: ["seeds"] });
          if (j.status === "succeeded" && !h.analyzeJobId) void runExtract();
        })
        .catch(() => {});
    } else if (!h.analyzeJobId) {
      // Defensive: no jobs to wait for at all — kick extraction straight away
      // rather than leaving the pipeline idle.
      void runExtract();
    }
  }, [pid, qc]);

  return { anonJob, extractJob };
}
