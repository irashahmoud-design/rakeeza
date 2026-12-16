-- Text of every page of the read files

alter table files add column if not exists page_count int;

create table if not exists pages (
  id          bigint generated always as identity primary key,
  file_id     uuid not null references files(id) on delete cascade,
  page_number int  not null,            -- PDF and images: page number. Excel: sheet index. Word: 1
  label       text,                     -- Excel sheet name
  text        text not null default '',
  method      text not null,            -- openai / docx / xlsx
  created_at  timestamptz not null default now(),
  unique (file_id, page_number)
);

alter table pages enable row level security;
