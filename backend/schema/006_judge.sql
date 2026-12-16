-- Judge decision for each evidence item. Idempotent.

alter table evidence add column if not exists judge_decision text;   -- Empty = not sent to the judge
alter table evidence add column if not exists judge_reason   text;
alter table evidence add column if not exists final_kind     text;   -- Kind after the judge

alter table evidence drop constraint if exists evidence_judge_decision_check;
alter table evidence add constraint evidence_judge_decision_check
  check (judge_decision in ('satisfies', 'partial', 'does_not_satisfy', 'error'));

alter table evidence drop constraint if exists evidence_final_kind_check;
alter table evidence add constraint evidence_final_kind_check
  check (final_kind in ('proves', 'mentions'));
