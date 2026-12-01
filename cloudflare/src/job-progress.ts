// JobProgress durable object: latest progress snapshot per job.
// Workflow steps PUT snapshots (token-checked when WORKFLOW_AUTH_TOKEN is set);
// the frontend keeps its existing simple polling, so GET returns plain JSON —
// no SSE needed.
import { DurableObject } from "cloudflare:workers";
import type { Env } from "./env";

// Mirrors the `jobs` row subset the UI polls (status/progress/usage).
export interface JobSnapshot {
  job_id: string;
  status: string; // queued|running|succeeded|failed|partial
  progress_done: number;
  progress_total: number;
  error?: string | null;
  prompt_tokens: number;
  completion_tokens: number;
  llm_calls: number;
  stage?: string | null; // e.g. "generate:cluster_3/12"
  updated_at: string;
}

function snapshotOf(jobId: string, body: Record<string, unknown>): JobSnapshot {
  return {
    job_id: String(body.job_id ?? jobId),
    status: String(body.status ?? "running"),
    progress_done: Number(body.progress_done ?? 0),
    progress_total: Number(body.progress_total ?? 0),
    error: (body.error as string | null | undefined) ?? null,
    prompt_tokens: Number(body.prompt_tokens ?? 0),
    completion_tokens: Number(body.completion_tokens ?? 0),
    llm_calls: Number(body.llm_calls ?? 0),
    stage: (body.stage as string | null | undefined) ?? null,
    updated_at: new Date().toISOString(),
  };
}

export class JobProgress extends DurableObject<Env> {
  private authOk(request: Request): boolean {
    const token = this.env.WORKFLOW_AUTH_TOKEN;
    if (!token) return true; // unset → open (single-worker deployment)
    return request.headers.get("authorization") === `Bearer ${token}`;
  }

  override async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);

    // PUT /job/:job_id — upsert the snapshot (workflow steps).
    if (request.method === "PUT" && url.pathname.startsWith("/job/")) {
      if (!this.authOk(request)) {
        return Response.json({ detail: "unauthorized" }, { status: 401 });
      }
      const jobId = decodeURIComponent(url.pathname.slice("/job/".length));
      const body = (await request.json().catch(() => ({}))) as Record<string, unknown>;
      const snap = snapshotOf(jobId, { ...body, job_id: body.job_id ?? jobId });
      await this.ctx.storage.put(`job:${jobId}`, snap);
      return Response.json({ ok: true });
    }

    // GET /job/:job_id — latest snapshot (frontend polling; plain JSON).
    if (request.method === "GET" && url.pathname.startsWith("/job/")) {
      if (!this.authOk(request)) {
        return Response.json({ detail: "unauthorized" }, { status: 401 });
      }
      const jobId = decodeURIComponent(url.pathname.slice("/job/".length));
      const snap = await this.ctx.storage.get<JobSnapshot>(`job:${jobId}`);
      if (!snap) return Response.json({ detail: "not found" }, { status: 404 });
      return Response.json(snap);
    }

    // GET /jobs — every snapshot this DO instance holds (debug/admin).
    if (request.method === "GET" && url.pathname === "/jobs") {
      if (!this.authOk(request)) {
        return Response.json({ detail: "unauthorized" }, { status: 401 });
      }
      const all = await this.ctx.storage.list<JobSnapshot>({ prefix: "job:" });
      return Response.json([...all.values()]);
    }

    return Response.json({ detail: "not found" }, { status: 404 });
  }
}
