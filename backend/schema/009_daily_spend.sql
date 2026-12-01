-- الحد اليومي لصرف OpenAI (بتوقيت الرياض). إضافة جدول فقط، وآمن تعيدين تشغيله.

create table if not exists openai_daily_spend (
  day        date primary key,
  usd        double precision not null default 0,   -- المصروف + المحجوز للاستدعاءات الشغالة
  calls      int not null default 0,
  updated_at timestamptz not null default now()
);

alter table openai_daily_spend enable row level security;
