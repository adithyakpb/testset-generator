// PipelineContainer: Cloudflare Container running the existing Python
// pipeline (backend/app/core/*) behind a tiny HTTP runner (container/job_runner.py,
// port 8000). The container is stateless: it receives every input it needs in
// the request payload and returns results + usage rollups as JSON — containers
// cannot reach D1, so the Workflow steps own all DB reads/writes.
import { Container } from "@cloudflare/containers";
import type { Env } from "./env";

// One stage request from a Workflow step to the container runner.
// stage: anonymize | analyze | generate_batch (contract in job_runner.py /run).
export interface StageRequest {
  job_id: string;
  project_id: string;
  stage: "anonymize" | "analyze" | "generate_batch";
  config?: Record<string, unknown>;
  payload?: Record<string, unknown>;
}

// Uniform step result carried back to the Workflow (rollups for the jobs row).
export interface StageUsage {
  prompt_tokens: number;
  completion_tokens: number;
  llm_calls: number;
  // Per-call rows (stage/model/tokens/latency) for the llm_calls table.
  llm_rows?: Array<{
    id: string;
    stage: string;
    model: string;
    prompt_hash?: string | null;
    prompt_tokens: number;
    completion_tokens: number;
    latency_ms: number;
  }>;
}

const CALL_TIMEOUT_MS = 10 * 60 * 1000; // 10-minute hard timeout per container call

export class PipelineContainer extends Container<Env> {
  defaultPort = 8000;

  // Sleep the container after 5 idle minutes (per-instance startup is the
  // expensive part; generation bursts keep it warm via subsequent calls).
  sleepAfter = "5 minutes";

  constructor(ctx: DurableObjectState<Record<string, never>>, env: Env) {
    super(ctx, env);
    // Secrets the Python runner needs (BYOK decrypt via SECRET_KEY, LLM
    // gateway creds) are passed as container env vars.
    const envVars: Record<string, string> = {
      LLM_DEFAULT_MODEL: env.LLM_DEFAULT_MODEL,
      ...(env.SECRET_KEY ? { SECRET_KEY: env.SECRET_KEY } : {}),
      ...(env.LLM_API_KEY ? { LLM_API_KEY: env.LLM_API_KEY } : {}),
    };
    this.envVars = envVars;
  }

  // Run one pipeline stage in the container. Throws on transport/HTTP error so
  // the calling Workflow step retries natively with backoff.
  async runStage(req: StageRequest): Promise<StageUsage & Record<string, unknown>> {
    const headers: Record<string, string> = { "content-type": "application/json" };
    if (this.env.WORKFLOW_AUTH_TOKEN) {
      headers.authorization = `Bearer ${this.env.WORKFLOW_AUTH_TOKEN}`;
    }

    const res = await this.containerFetch("http://container:8000/run", {
      method: "POST",
      headers,
      body: JSON.stringify(req),
      signal: AbortSignal.timeout(CALL_TIMEOUT_MS),
    });
    if (!res.ok) {
      const detail = await res.text().catch(() => "");
      throw new Error(`container stage ${req.stage} failed (HTTP ${res.status}): ${detail.slice(0, 500)}`);
    }
    const out = (await res.json()) as StageUsage & Record<string, unknown>;
    // Normalize the usage rollup so workflow callers never see undefined.
    return {
      ...out,
      prompt_tokens: Number(out.prompt_tokens ?? 0),
      completion_tokens: Number(out.completion_tokens ?? 0),
      llm_calls: Number(out.llm_calls ?? 0),
    };
  }

  // DO entrypoint: workflow steps POST /run; anything else falls through to
  // the Container lifecycle routing (health probes etc.).
  override async fetch(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (url.pathname === "/run" && request.method === "POST") {
      if (this.env.WORKFLOW_AUTH_TOKEN) {
        const got = request.headers.get("authorization") ?? "";
        if (got !== `Bearer ${this.env.WORKFLOW_AUTH_TOKEN}`) {
          return Response.json({ detail: "unauthorized" }, { status: 401 });
        }
      }
      const body = (await request.json()) as StageRequest;
      try {
        return Response.json(await this.runStage(body));
      } catch (e) {
        console.error(`PipelineContainer stage ${body.stage} failed:`, e);
        return Response.json({ detail: e instanceof Error ? e.message : "container error" }, { status: 502 });
      }
    }
    return await super.fetch(request);
  }

  // Lifecycle hooks: log loudly; @cloudflare/containers restarts on error by
  // default, and the Workflow step's own retry config covers transient loss.
  override onError(container: unknown): void | Promise<void> {
    console.error("PipelineContainer error, will restart:", container);
  }
  override onStop(): void | Promise<void> {
    console.log("PipelineContainer stopped (idle sleep)");
  }
}
