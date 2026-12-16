-- Uploaded files (single association, so no association column)
create table if not exists files (
  id           uuid primary key default gen_random_uuid(),
  name         text not null,                 -- Original file name as uploaded
  storage_path text not null unique,          -- Object path in Supabase storage
  kind         text not null check (kind in ('pdf', 'image', 'docx', 'xlsx')),
  mime_type    text not null,
  size_bytes   bigint,
  -- File lifecycle:
  -- pending_upload -> uploaded -> reading -> read -> classified -> analyzed (or failed)
  status       text not null default 'pending_upload'
               check (status in ('pending_upload', 'uploaded', 'reading', 'read',
                                 'classified', 'analyzed', 'failed')),
  error        text,
  uploaded_at  timestamptz,
  created_at   timestamptz not null default now()
);

create index if not exists files_created_idx on files (created_at desc);

-- Server-only table (direct Postgres connection).
-- RLS with no policies blocks access through the public browser key.
alter table files enable row level security;
