-- الخطوة 6د: أجزاء الشرط اللي فحصها القاضي [{part, covered}]. آمن تعيدين تشغيله.

alter table evidence add column if not exists judge_parts jsonb;
