-- Per-file results, duplicate detection and cost guard. Adds columns only; idempotent.
-- No foreign key on file_id on purpose: deleting a file keeps its evaluation runs.

alter table files add column if not exists content_hash text;                                  -- sha256 of the file content
alter table files add column if not exists batch_id     uuid;                                  -- Upload batch
alter table files add column if not exists cost_usd     double precision not null default 0;   -- Reading + classification

alter table evaluation_runs add column if not exists file_id        uuid;                      -- Run scoped to one file
alter table evaluation_runs add column if not exists score_before   double precision;
alter table evaluation_runs add column if not exists score_after    double precision;
alter table evaluation_runs add column if not exists cost_usd       double precision not null default 0;
alter table evaluation_runs add column if not exists stopped_reason text;                      -- cost_limit

create index if not exists files_content_hash_idx on files (content_hash);
create index if not exists evaluation_runs_file_idx on evaluation_runs (file_id);
