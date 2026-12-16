-- Evidence extraction and quote verification. Idempotent.

create table if not exists evaluation_runs (
  id                uuid primary key default gen_random_uuid(),
  status            text not null default 'running' check (status in ('running', 'done', 'failed')),
  model             text,
  standards         text,                      -- "S1,S3", or empty for all standards
  requirement_codes jsonb not null,            -- Requested requirements, in order
  items_total       int not null,
  items_done        int not null default 0,
  items_error       int not null default 0,
  input_tokens      bigint not null default 0,
  output_tokens     bigint not null default 0,
  started_at        timestamptz not null default now(),
  finished_at       timestamptz,
  error             text
);

create table if not exists requirement_results (
  run_id           uuid not null references evaluation_runs(id) on delete cascade,
  requirement_code text not null,
  standard_code    text,
  assessment       text,
  field_too        boolean,
  verdict          text check (verdict in ('found', 'partial', 'not_found')),   -- Model's verdict
  status           text not null check (status in ('evidence_found', 'partial', 'no_evidence', 'error')),
  note             text,
  error            text,
  candidates       jsonb,                      -- [{file_id, page_number, score}]
  created_at       timestamptz not null default now(),
  primary key (run_id, requirement_code)
);

create table if not exists evidence (
  id               bigserial primary key,
  run_id           uuid not null references evaluation_runs(id) on delete cascade,
  requirement_code text not null,
  file_id          uuid references files(id) on delete cascade,   -- Empty when the model cited an unknown page
  page_number      int,
  quote            text,
  kind             text check (kind in ('proves', 'mentions')),
  why              text,
  verified         text not null check (verified in ('exact', 'approx', 'none')),
  match_score      real,
  page_corrected   boolean not null default false,
  created_at       timestamptz not null default now()
);

create index if not exists evidence_run_code_idx on evidence (run_id, requirement_code);

alter table evaluation_runs enable row level security;
alter table requirement_results enable row level security;
alter table evidence enable row level security;
