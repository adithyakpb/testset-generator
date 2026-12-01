// Shared types for Cloudflare bindings. Kept minimal so both the API routes
// and the workflow/container modules agree on them.
export interface Env {
  DB: D1Database;
  ASSETS: Fetcher;
  WORKFLOW: Workflow;
  JOB_PROGRESS: DurableObjectNamespace;
  PIPELINE_CONTAINER: DurableObjectNamespace;

  // vars
  LLM_DEFAULT_MODEL: string;
  MAX_UPLOAD_BYTES: string;

  // secrets
  LLM_API_KEY?: string;
  SECRET_KEY: string; // 32+ bytes; used to derive AES-GCM keys for at-rest encryption
  WORKFLOW_AUTH_TOKEN?: string; // required by container -> worker callbacks if set

  // Cloudflare Access (recommended in front of the whole app while there is
  // no app-level auth). Set the team domain to enable JWT verification.
  CF_ACCESS_TEAM?: string; // e.g. "example.cloudflareaccess.com"
  CF_ACCESS_AUD?: string; // Access application AUD tag
}
