"""Remove test files from Supabase. Without options it only inspects (read-only).

From backend/:
  python -m scripts.cleanup_test_data                    inspect only
  python -m scripts.cleanup_test_data --also id1,id2     also treat these files as TEST (first 8 chars of the id are enough)
  python -m scripts.cleanup_test_data --execute          show the table, ask to type DELETE, then delete

Deletes TEST files (with their pages, evidence and stored objects) and all evaluation runs, since they are built on test files.
KEEP files and the requirement_index table are not touched.
"""
import argparse
import json
import pathlib
import re
import sys
from datetime import datetime, timedelta, timezone

import psycopg
from psycopg.rows import dict_row

REPORTS = pathlib.Path(__file__).parent.parent / "reports"
RIYADH = timezone(timedelta(hours=3))
TEST_ID_PREFIXES = ("ac768a91", "6f5a2c83", "80fe7860")
MIN_PREFIX = 8
TABLES = ("files", "pages", "evaluation_runs", "requirement_results", "evidence", "requirement_index")


class CleanupError(Exception):
    pass


# ---------------------------------------------------------------- pure functions
def parse_also(text: str | None) -> list[str]:
    """"id1, id2" -> id prefixes. Rejects anything that is not an id prefix or is shorter than 8 characters."""
    out = []
    for x in (text or "").split(","):
        x = x.strip().lower()
        if not x:
            continue
        if not re.fullmatch(r"[0-9a-f-]+", x) or len(x) < MIN_PREFIX:
            raise CleanupError(f"--also غير صالح: {x} (اكتبي أول {MIN_PREFIX} من الـid على الأقل)")
        out.append(x)
    return list(dict.fromkeys(out))


def check_also(also: list[str], ids: list[str]) -> None:
    """Each prefix must match exactly one file."""
    for p in also:
        n = sum(i.lower().startswith(p) for i in ids)
        if n != 1:
            raise CleanupError(f"--also {p} يطابق {n} ملف (لازم واحد بالضبط)")


def classify(file_id: str, name: str, also: list[str] = ()) -> str:
    """TEST or KEEP."""
    fid = file_id.lower()
    is_test = name.lower().startswith("test_") or fid.startswith((*TEST_ID_PREFIXES, *also))
    return "TEST" if is_test else "KEEP"


def confirmed(ask=input) -> bool:
    """Requires typing DELETE exactly; anything else (or no input) means no."""
    try:
        return ask("اكتبي DELETE للتأكيد (أي شي ثاني يوقف بدون حذف): ").strip() == "DELETE"
    except EOFError:
        return False


def execute(plan: dict, ask, backup, delete) -> bool:
    """Confirm, back up, then delete. Returns False without touching anything if not confirmed."""
    if not confirmed(ask):
        print("توقفت بدون حذف.")
        return False
    backup(plan)
    delete(plan)
    return True


# ---------------------------------------------------------------- read
def _connect(read_only: bool):
    from app.config import get_settings

    con = psycopg.connect(get_settings().database_url, row_factory=dict_row, prepare_threshold=None)
    con.read_only = read_only
    return con


def check_cascades(con) -> list[dict]:
    """Every foreign key on files or evaluation_runs must be ON DELETE CASCADE, otherwise stop."""
    fks = con.execute(
        """select con.conrelid::regclass::text as child, con.confrelid::regclass::text as parent,
                  con.confdeltype::text as on_delete
           from pg_constraint con
           where con.contype = 'f'
             and con.confrelid in (to_regclass('files'), to_regclass('evaluation_runs'))
           order by 2, 1"""
    ).fetchall()
    bad = [f"{f['child']} -> {f['parent']}" for f in fks if f["on_delete"] != "c"]
    if bad:
        raise CleanupError("مفاتيح بدون ON DELETE CASCADE: " + ", ".join(bad))
    return fks


def counts(con) -> dict:
    return {t: con.execute(f"select count(*) as n from {t}").fetchone()["n"] for t in TABLES}


def make_plan(con, also: list[str]) -> dict:
    files = con.execute(
        """select f.id::text as id, f.name, f.status, f.kind, f.size_bytes, f.storage_path, f.page_count,
                  f.primary_category, f.secondary_category, f.uploaded_at, f.created_at,
                  (select count(*) from pages p where p.file_id = f.id) as pages,
                  (select count(*) from evidence e where e.file_id = f.id) as evidence
           from files f order by f.created_at"""
    ).fetchall()
    check_also(also, [f["id"] for f in files])
    for f in files:
        f["label"] = classify(f["id"], f["name"], also)
    runs = con.execute(
        """select r.id::text as id, r.status, r.standards, r.items_total, r.items_done, r.items_error,
                  r.input_tokens, r.output_tokens, r.started_at, r.finished_at,
                  (select count(*) from requirement_results x where x.run_id = r.id) as results,
                  (select count(*) from evidence e where e.run_id = r.id) as evidence
           from evaluation_runs r order by r.started_at"""
    ).fetchall()
    return {"files": files, "runs": runs, "fks": check_cascades(con), "before": counts(con)}


def test_files(plan: dict) -> list[dict]:
    return [f for f in plan["files"] if f["label"] == "TEST"]


def _time(t) -> str:
    return t.astimezone(RIYADH).strftime("%Y-%m-%d %H:%M") if t else "-"


def render(plan: dict, stored_size=None) -> str:
    """Inspection report (Markdown). stored_size(path): stored object size, or None if missing."""
    tests = test_files(plan)
    L = ["## الملفات", "", "| التصنيف | id | الاسم | الحالة | الصفحات | تاريخ الرفع | الأدلة |", "|---|---|---|---|---|---|---|"]
    for f in plan["files"]:
        L.append(f"| {f['label']} | {f['id'][:8]} | {f['name']} | {f['status']} | {f['pages']} | {_time(f['uploaded_at'])} | {f['evidence']} |")
    L += ["", f"TEST: {len(tests)} | KEEP: {len(plan['files']) - len(tests)}"]

    runs = plan["runs"]
    L += ["", "## تشغيلات التقييم (كلها بتنحذف)", "", f"- العدد: {len(runs)}"]
    if runs:
        L += [f"- الأول: {_time(runs[0]['started_at'])} | الأخير: {_time(runs[-1]['started_at'])} (بتوقيت الرياض)"]
    L += [f"- النتائج: {sum(r['results'] for r in runs)} | الأدلة: {sum(r['evidence'] for r in runs)}",
          "- المؤشرات المالية: ما لها جدول في القاعدة، فما فيه شي ينحذف"]
    running = [r["id"][:8] for r in runs if r["status"] == "running"]
    if running:
        L += [f"- ⚠️ تشغيلات حالتها running: {', '.join(running)}"]

    L += ["", "## ملفات المخزن (Storage) اللي بتنحذف", "", "| id | المسار | الحجم في المخزن |", "|---|---|---|"]
    for f in tests:
        size = "-"
        if stored_size:
            try:
                n = stored_size(f["storage_path"])
                size = "غير موجود" if n is None else f"{n} بايت"
            except Exception as e:
                size = f"تعذّر الفحص ({type(e).__name__})"
        L.append(f"| {f['id'][:8]} | {f['storage_path']} | {size} |")

    L += ["", "## المفاتيح الخارجية", ""] + [f"- {k['child']} -> {k['parent']}: ON DELETE CASCADE" for k in plan["fks"]]
    L += ["", "## عدد الصفوف الحين", ""] + [f"- {t}: {n}" for t, n in plan["before"].items()]
    return "\n".join(L)


# ---------------------------------------------------------------- write (--execute only)
def write_backup(con, plan: dict) -> pathlib.Path:
    """Metadata only: no page text, quotes or vectors."""
    ids = [f["id"] for f in test_files(plan)]
    data = {
        "created_at": datetime.now(RIYADH).isoformat(timespec="seconds"),
        "counts": plan["before"],
        "files": test_files(plan),
        "pages": con.execute(
            "select id, file_id, page_number, label, method, created_at from pages where file_id = any(%s::uuid[])", (ids,)
        ).fetchall(),
        "evaluation_runs": plan["runs"],
        "requirement_results": con.execute(
            "select run_id, requirement_code, standard_code, verdict, status, note, created_at from requirement_results"
        ).fetchall(),
        "evidence": con.execute(
            """select id, run_id, requirement_code, file_id, page_number, kind, final_kind, verified, match_score,
                      judge_decision, created_at from evidence"""
        ).fetchall(),
    }
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"cleanup_backup_{datetime.now(RIYADH):%Y%m%d_%H%M%S}.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print("نسخة البيانات الوصفية:", path)
    return path


def delete_rows(con, plan: dict) -> None:
    """Delete from the database in one transaction. If any KEEP file is affected, roll back."""
    ids = [f["id"] for f in test_files(plan)]
    keep = sorted(f["id"] for f in plan["files"] if f["label"] == "KEEP")
    run_ids = [r["id"] for r in plan["runs"]]
    with con.transaction():
        check_cascades(con)
        pages_of_keep = "select count(*) as n from pages where file_id = any(%s::uuid[])"
        guide_rows = "select count(*) as n from requirement_index"
        before = (con.execute(pages_of_keep, (keep,)).fetchone()["n"], con.execute(guide_rows).fetchone()["n"])
        con.execute("delete from evaluation_runs where id = any(%s::uuid[])", (run_ids,))   # Includes results and evidence
        con.execute("delete from files where id = any(%s::uuid[])", (ids,))                 # Includes pages and evidence
        after = (con.execute(pages_of_keep, (keep,)).fetchone()["n"], con.execute(guide_rows).fetchone()["n"])
        left = {r["id"] for r in con.execute("select id::text as id from files")}
        if before != after or not set(keep) <= left or left & set(ids):
            raise CleanupError("تأثرت بيانات KEEP أو الدليل، فتراجعنا عن الحذف")


def delete_storage(storage, plan: dict) -> list[str]:
    """Delete stored objects one by one; failures are logged and skipped. Returns the paths that failed."""
    failed = []
    for f in test_files(plan):
        try:
            storage.remove(f["storage_path"])
            if storage.size_of(f["storage_path"]) is not None:
                raise CleanupError("ما زال موجود بعد الحذف")
        except Exception as e:
            failed.append(f["storage_path"])
            print(f"❌ ما انحذف من المخزن: {f['storage_path']} ({type(e).__name__})")
    return failed


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--also", help="ids ملفات نعاملها كـTEST، مفصولة بفواصل")
    ap.add_argument("--execute", action="store_true")
    args = ap.parse_args()

    from app.storage import get_storage

    try:
        also = parse_also(args.also)
        with _connect(read_only=True) as con:
            plan = make_plan(con, also)
    except CleanupError as e:
        print("❌", e)
        return 1
    print("# فحص التنظيف" + ("" if args.execute else " (فحص فقط، ما انحذف شي)") + "\n")
    print(render(plan, get_storage().size_of))
    if not args.execute:
        return 0

    failed: list[str] = []

    def backup(p):
        with _connect(read_only=True) as con:
            write_backup(con, p)

    def delete(p):
        with _connect(read_only=False) as con:
            con.autocommit = True   # The only transaction is inside delete_rows
            delete_rows(con, p)
            after = counts(con)
        print("\nقبل -> بعد:")
        for t in TABLES:
            print(f"  {t}: {p['before'][t]} -> {after[t]}")
        failed.extend(delete_storage(get_storage(), p))
        print(f"المخزن: انحذف {len(test_files(p)) - len(failed)} من {len(test_files(p))}")

    try:
        done = execute(plan, input, backup, delete)
    except CleanupError as e:
        print("❌", e)
        return 1
    return 0 if done and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
