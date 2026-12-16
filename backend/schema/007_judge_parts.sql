-- Requirement parts checked by the judge [{part, covered}]. Idempotent.

alter table evidence add column if not exists judge_parts jsonb;
