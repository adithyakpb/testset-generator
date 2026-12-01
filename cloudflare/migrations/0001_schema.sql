-- D1 schema for testset-generator (SQLite dialect).
-- Ported 1:1 from backend/app/db.py models; pgvector/`embedding` vector columns
-- are dropped (analysis never called the vector paths; JSON fallback was the
-- shape that actually ran). JSON columns become TEXT holding JSON.
-- Apply with: wrangler d1 execute testset-generator --file=./migrations/0001_schema.sql

CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  settings TEXT NOT NULL DEFAULT '{}',
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS seed_records (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  text TEXT,                -- legacy plaintext copies only; NULL on ingest
  anon_text TEXT,
  pii_spans TEXT NOT NULL DEFAULT '[]',
  role TEXT,
  turn_index INTEGER,
  session_id TEXT,
  meta TEXT NOT NULL DEFAULT '{}',
  content_hash TEXT NOT NULL,
  raw_text_enc TEXT,        -- encrypted raw; NULL = purged / never kept
  embedding TEXT            -- JSON; kept for schema parity (unused by pipeline)
);
CREATE INDEX IF NOT EXISTS ix_seed_records_content_hash ON seed_records(content_hash);
CREATE INDEX IF NOT EXISTS ix_seed_records_project ON seed_records(project_id);

CREATE TABLE IF NOT EXISTS surrogate_maps (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  mapping TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS lexicon_terms (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  term TEXT NOT NULL,
  freq INTEGER NOT NULL DEFAULT 0,
  variants TEXT NOT NULL DEFAULT '[]',
  typo_forms TEXT NOT NULL DEFAULT '[]',
  embedding TEXT
);
CREATE INDEX IF NOT EXISTS ix_lexicon_terms_project ON lexicon_terms(project_id);

CREATE TABLE IF NOT EXISTS intent_clusters (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  label TEXT NOT NULL,
  size INTEGER NOT NULL DEFAULT 0,
  top_terms TEXT NOT NULL DEFAULT '[]',
  exemplar_ids TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS ix_intent_clusters_project ON intent_clusters(project_id);

CREATE TABLE IF NOT EXISTS register_profile (
  project_id TEXT PRIMARY KEY REFERENCES projects(id),
  stats TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS response_specs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  name TEXT NOT NULL,
  version INTEGER NOT NULL DEFAULT 1,
  doc TEXT NOT NULL DEFAULT '{}',
  is_active INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  type TEXT NOT NULL,             -- anonymize | analyze | generate
  config TEXT NOT NULL DEFAULT '{}',
  seed INTEGER,
  status TEXT NOT NULL DEFAULT 'queued', -- queued|running|succeeded|failed|partial
  progress_done INTEGER NOT NULL DEFAULT 0,
  progress_total INTEGER NOT NULL DEFAULT 0,
  error TEXT,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  llm_calls INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS ix_jobs_project ON jobs(project_id);

CREATE TABLE IF NOT EXISTS test_cases (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  job_id TEXT REFERENCES jobs(id),
  kind TEXT NOT NULL DEFAULT 'single_turn',
  intent_cluster_id TEXT,
  persona TEXT NOT NULL DEFAULT '{}',
  cmd REAL NOT NULL DEFAULT 0.0,
  turns TEXT NOT NULL DEFAULT '[]',        -- [{role, text}]
  expected TEXT NOT NULL DEFAULT '{}',     -- {response, assertions, spec_version}
  transform_trace TEXT NOT NULL DEFAULT '[]',
  review_state TEXT NOT NULL DEFAULT 'draft', -- draft|approved|rejected|human_revised
  provenance TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS ix_test_cases_project ON test_cases(project_id);

CREATE TABLE IF NOT EXISTS testsets (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  name TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  case_ids TEXT NOT NULL DEFAULT '[]'
);

CREATE TABLE IF NOT EXISTS llm_calls (
  id TEXT PRIMARY KEY,
  job_id TEXT REFERENCES jobs(id),
  project_id TEXT,
  stage TEXT NOT NULL,            -- draft_query | expected | grammar | code_mix
  model TEXT NOT NULL,
  prompt_hash TEXT,
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS upload_rejects (
  id TEXT PRIMARY KEY,
  project_id TEXT NOT NULL REFERENCES projects(id),
  source TEXT NOT NULL DEFAULT '',
  row_index INTEGER NOT NULL,
  reason TEXT NOT NULL,
  raw_excerpt TEXT NOT NULL DEFAULT '',  -- encrypted at rest; decrypted on read
  created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
