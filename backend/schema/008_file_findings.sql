-- الخطوة 16: نتيجة كل ملف، وكشف المكرر، وحارس التكلفة. إضافة أعمدة فقط، وآمن تعيدين تشغيله.
-- file_id بدون مفتاح خارجي عمداً، عشان حذف ملف ما يحذف تشغيلات التقييم.

alter table files add column if not exists content_hash text;                                  -- sha256 لمحتوى الملف
alter table files add column if not exists batch_id     uuid;                                  -- دفعة الرفع
alter table files add column if not exists cost_usd     double precision not null default 0;   -- قراءة + تصنيف

alter table evaluation_runs add column if not exists file_id        uuid;                      -- تشغيل خاص بملف
alter table evaluation_runs add column if not exists score_before   double precision;
alter table evaluation_runs add column if not exists score_after    double precision;
alter table evaluation_runs add column if not exists cost_usd       double precision not null default 0;
alter table evaluation_runs add column if not exists stopped_reason text;                      -- cost_limit

create index if not exists files_content_hash_idx on files (content_hash);
create index if not exists evaluation_runs_file_idx on evaluation_runs (file_id);
