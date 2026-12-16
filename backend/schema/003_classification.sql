-- File classification (governance / financial / other). Idempotent.
-- status = 'classified' is already allowed by the check in 001_files.sql.

alter table files add column if not exists primary_category   text;
alter table files add column if not exists secondary_category text;
alter table files add column if not exists doc_type           text;
alter table files add column if not exists class_confidence   text;   -- high | medium | low
alter table files add column if not exists class_reason       text;
alter table files add column if not exists class_source       text;   -- ai | manual
alter table files add column if not exists needs_review       boolean not null default false;
alter table files add column if not exists class_error        text;
alter table files add column if not exists classified_at      timestamptz;

alter table files drop constraint if exists files_primary_category_check;
alter table files add constraint files_primary_category_check
  check (primary_category in ('governance', 'financial', 'other'));

-- Secondary: empty, or governance/financial different from the primary; empty when the primary is other.
alter table files drop constraint if exists files_secondary_category_check;
alter table files add constraint files_secondary_category_check
  check (secondary_category is null
         or (secondary_category in ('governance', 'financial')
             and secondary_category is distinct from primary_category
             and primary_category is distinct from 'other'));
