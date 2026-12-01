// testset-generator Worker: same-origin SPA + API + job orchestration.
// Route modules are mounted here; see env.ts for bindings, wrangler.jsonc for
// the platform wiring (D1, Workflows, Containers, DOs).
import { Hono } from "hono";
import type { Env } from "./env";

const app = new Hono<{ Bindings: Env }>();

// --- Cloudflare Access verification (applied to /api/* when configured) ---
app.use("/api/*", async (c, next) => {
  const { verifyAccess, unauthorized } = await import("./auth");
  const err = await verifyAccess(c);
  if (err) return unauthorized(c, err);
  await next();
});

app.onError((err, c) => {
  // Never leak internals (the old /health returned raw exception detail).
  console.error("unhandled error", err);
  return c.json({ detail: "internal error" }, 500);
});

// Health: sanitized — no DB exception detail.
app.get("/api/health", async (c) => {
  try {
    await c.env.DB.prepare("SELECT 1").first();
    return c.json({ ok: true, db: "up" });
  } catch {
    return c.json({ ok: false, db: "down" }, 503);
  }
});

// Route modules are implemented in ./routes/* and mounted here:
import { projects } from "./routes/projects";
import { seeds } from "./routes/seeds";
import { analysis } from "./routes/analysis";
import { specs } from "./routes/specs";
import { generation } from "./routes/generation";
import { cases } from "./routes/cases";
import { testsets } from "./routes/testsets";

const apiV1 = new Hono<{ Bindings: Env }>();
apiV1.route("/", projects);
apiV1.route("/", seeds);
apiV1.route("/", analysis);
apiV1.route("/", specs);
apiV1.route("/", generation);
apiV1.route("/", cases);
apiV1.route("/", testsets);
app.route("/api/v1", apiV1);

// SPA fallback for non-/api paths is handled by the assets binding
// (not_found_handling: single-page-application).
export default {
  fetch: (req, env, ctx) => app.fetch(req, env, ctx),
} satisfies ExportedHandler<Env>;

// Background/exec classes:
export { TestsetWorkflow } from "./workflow";
export { JobProgress } from "./job-progress";
export { PipelineContainer } from "./container";
