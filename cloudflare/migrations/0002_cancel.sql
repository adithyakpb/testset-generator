-- Port of the job-cancel support (see backend/app/jobs.py run_job loop: the
-- Cloudflare version checks this flag between steps/cluster batches).
-- 0001_schema.sql is owned elsewhere; this migration only adds the column.
ALTER TABLE jobs ADD COLUMN cancel_requested INTEGER NOT NULL DEFAULT 0;
