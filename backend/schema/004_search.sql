-- Search index for pages (full-text + vector). Idempotent.

create extension if not exists vector;

alter table pages add column if not exists norm_text       text;          -- Normalized text for search (app/textnorm.py)
alter table pages add column if not exists embedding       vector(1536);
alter table pages add column if not exists embedding_model text;
alter table pages add column if not exists indexed_at      timestamptz;
alter table pages add column if not exists tsv tsvector
  generated always as (to_tsvector('simple', coalesce(norm_text, ''))) stored;

create index if not exists pages_tsv_idx on pages using gin (tsv);

-- Requirement embeddings (requirements live in app/guide)
create table if not exists requirement_index (
  code             text primary key,
  standard_code    text,
  requirement_type text,
  query_text       text,
  text_hash        text,
  embedding        vector(1536),
  updated_at       timestamptz default now()
);

alter table requirement_index enable row level security;
