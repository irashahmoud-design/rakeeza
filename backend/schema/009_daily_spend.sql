-- Daily OpenAI spend limit (Riyadh time). Adds a table only; idempotent.

create table if not exists openai_daily_spend (
  day        date primary key,
  usd        double precision not null default 0,   -- Spent + reserved for in-flight calls
  calls      int not null default 0,
  updated_at timestamptz not null default now()
);

alter table openai_daily_spend enable row level security;
