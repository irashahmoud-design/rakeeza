-- الخطوة 1: جدول الملفات المرفوعة (جمعية واحدة، فما فيه عمود جمعية)
create table if not exists files (
  id           uuid primary key default gen_random_uuid(),
  name         text not null,                 -- اسم الملف الأصلي كما رفعته الجمعية (عربي)
  storage_path text not null unique,          -- المسار داخل مخزن سوبابيس (إنجليزي)
  kind         text not null check (kind in ('pdf', 'image', 'docx', 'xlsx')),
  mime_type    text not null,
  size_bytes   bigint,
  -- مراحل الملف. الخطوات القادمة تحرّكه بينها:
  -- pending_upload -> uploaded -> reading -> read -> classified -> analyzed  (أو failed)
  status       text not null default 'pending_upload'
               check (status in ('pending_upload', 'uploaded', 'reading', 'read',
                                 'classified', 'analyzed', 'failed')),
  error        text,
  uploaded_at  timestamptz,
  created_at   timestamptz not null default now()
);

create index if not exists files_created_idx on files (created_at desc);

-- الجدول يتفتح فقط من السيرفر (رابط Postgres المباشر).
-- تفعيل RLS بدون سياسات يمنع أي وصول عن طريق مفتاح المتصفح العام.
alter table files enable row level security;
