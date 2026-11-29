"""الخطوة 6: تشغيل استخراج الأدلة على كل الشروط المكتبية وتخزين النتائج.

evaluator.process(run_id) ما يرفع أخطاء أبداً، ويكمّل من حيث وقف: البنود اللي لها نتيجة يتخطاها،
واللي نتيجتها error يعيدها. غياب الدليل لا يعني عدم الالتزام.
"""
import concurrent.futures as cf
import logging
import re
import threading
from functools import lru_cache

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from .config import get_settings
from .evidence import Extractor
from .retrieval import get_retriever
from .scope import desk_requirements
from .verify import derive_status, verify_quote

log = logging.getLogger("rakeeza.evaluate")

CANDIDATES = 8
MAX_EVIDENCE = 3

_SECRETS = [
    (re.compile(r"sk-[\w*.-]+"), "***"),
    (re.compile(r"://[^@\s]+@"), "://***@"),
    (re.compile(r"[\w.-]+\.(?:supabase|pooler)[\w.-]*"), "***"),
    (re.compile(r"postgres\.\w+"), "postgres.***"),
]


def _safe_error(e: Exception) -> str:
    """نص الخطأ بدون أي مفتاح أو رابط قاعدة (ينحفظ ويظهر في الـAPI)."""
    text = f"{type(e).__name__}: {e}"
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text[:400]


def conditions(standards: list[str] | None = None) -> list[dict]:
    """الشروط المكتبية (بدون المؤشرات المالية، لها خطوة خاصة)."""
    return [
        r for r in desk_requirements()
        if r["requirement_type"] == "condition" and (not standards or r["standard_code"] in standards)
    ]


def check_evidence(items: list[dict], pages: list[dict]) -> list[dict]:
    """يربط كل دليل بصفحته ويتحقق من اقتباسه. لو مو في صفحته ولقيناه حرفياً في غيرها نصحّح الصفحة."""
    out = []
    for e in items[:MAX_EVIDENCE]:
        m = re.fullmatch(r"[Pp]?(\d+)", e["page_ref"].strip())
        n = int(m[1]) - 1 if m else -1
        page = pages[n] if 0 <= n < len(pages) else None
        level, score, corrected = "none", 0.0, False
        if page:
            level, score = verify_quote(e["quote"], page["text"])
            if level == "none":
                for other in pages:
                    if other is not page and verify_quote(e["quote"], other["text"])[0] == "exact":
                        page, level, score, corrected = other, "exact", 100.0, True
                        break
        out.append({
            "file_id": page["file_id"] if page else None,
            "page_number": page["page_number"] if page else None,
            "quote": e["quote"],
            "kind": e["kind"],
            "why": e["why"],
            "verified": level,
            "match_score": score,
            "page_corrected": corrected,
        })
    return out


class Evaluator:
    def __init__(self, connect, settings, retriever, extractor):
        self.connect = connect          # دالة ترجع اتصال Postgres جديد
        self.s = settings
        self.retriever = retriever
        self.extractor = extractor

    # ------------------------------------------------------------ إنشاء تشغيل
    def start(self, standards: list[str] | None = None, limit: int | None = None):
        codes = [r["code"] for r in conditions(standards)][:limit]
        with self.connect() as db:
            return db.execute(
                """insert into evaluation_runs (model, standards, requirement_codes, items_total)
                   values (%s, %s, %s, %s) returning id""",
                (self.extractor.model, ",".join(standards) if standards else None, Jsonb(codes), len(codes)),
            ).fetchone()["id"]

    # ------------------------------------------------------------ التشغيل
    def process(self, run_id, workers: int | None = None, on_progress=None) -> None:
        try:
            self._process(run_id, workers or self.s.eval_workers, on_progress)
        except Exception as e:
            log.exception("evaluation failed: %s", run_id)
            self._finish_failed(run_id, _safe_error(e))

    def _process(self, run_id, workers: int, on_progress) -> None:
        with self.connect() as db:
            run = db.execute("select requirement_codes from evaluation_runs where id = %s", (run_id,)).fetchone()
            if not run:
                return
            db.execute("delete from requirement_results where run_id = %s and status = 'error'", (run_id,))
            done = {
                r["requirement_code"]
                for r in db.execute("select requirement_code from requirement_results where run_id = %s", (run_id,))
            }
            db.execute(
                """update evaluation_runs set status = 'running', error = null, finished_at = null,
                          items_done = %s, items_error = 0 where id = %s""",
                (len(done), run_id),
            )
        if not (self.s.openai_api_key and self.extractor.model):
            return self._finish_failed(run_id, "missing_openai_config")

        by_code = {r["code"]: r for r in conditions()}
        todo = [c for c in run["requirement_codes"] if c not in done]
        local = threading.local()      # كل عامل له اتصال خاص
        opened = []

        def worker_db():
            con = getattr(local, "con", None)
            if con is None or con.closed or con.broken:
                con = local.con = self.connect()
                opened.append(con)
            return con

        def work(code):
            try:
                self.evaluate_one(worker_db(), run_id, by_code[code])
            except Exception as e:
                log.warning("evaluation item failed: %s", code, exc_info=True)
                self._store_error(worker_db(), run_id, code, by_code.get(code), _safe_error(e))

        failed_to_store = 0
        try:
            with cf.ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
                futures = [pool.submit(work, c) for c in todo]
                for n, fut in enumerate(cf.as_completed(futures), start=1):
                    try:
                        fut.result()
                    except Exception:
                        failed_to_store += 1
                        log.exception("could not store item result: %s", run_id)
                    if on_progress:
                        on_progress(len(done) + n, len(done) + len(todo))
        finally:
            for con in opened:
                con.close()

        if failed_to_store:
            return self._finish_failed(run_id, f"{failed_to_store} items without result (resume the run)")
        with self.connect() as db:
            db.execute("update evaluation_runs set status = 'done', finished_at = now() where id = %s", (run_id,))

    # ------------------------------------------------------------ بند واحد
    def evaluate_one(self, db, run_id, req: dict) -> None:
        found = self.retriever.candidates(req["code"], k=CANDIDATES)
        listed = [
            {"file_id": str(c["file_id"]), "page_number": c["page_number"], "score": round(c["score"], 6)} for c in found
        ]
        if not found:
            return self._store(db, run_id, req, "not_found", "no_evidence", "no_candidates", listed, [], None)

        rows = {
            p["page_id"]: p
            for p in db.execute(
                """select p.id as page_id, p.page_number, p.text, f.id as file_id, f.name as file_name,
                          f.doc_type, f.primary_category
                   from pages p join files f on f.id = p.file_id where p.id = any(%s)""",
                ([c["page_id"] for c in found],),
            )
        }
        pages = [rows[c["page_id"]] for c in found if c["page_id"] in rows]
        if not pages:   # انمسحت الصفحات بين البحث والقراءة (إعادة قراءة الملف)
            return self._store(db, run_id, req, "not_found", "no_evidence", "no_candidates", listed, [], None)

        parsed, usage = self.extractor.extract(req, pages)
        evidence = check_evidence(parsed["evidence"], pages)
        status, note = derive_status(parsed["verdict"], evidence)
        self._store(db, run_id, req, parsed["verdict"], status, note, listed, evidence, usage)

    # ------------------------------------------------------------ التخزين
    def _store(self, db, run_id, req, verdict, status, note, candidates, evidence, usage) -> None:
        with db.transaction():
            db.execute(
                """insert into requirement_results
                     (run_id, requirement_code, standard_code, assessment, field_too, verdict, status, note, candidates)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (run_id, req["code"], req["standard_code"], req["assessment"], req["field_too"], verdict, status,
                 note, Jsonb(candidates)),
            )
            for e in evidence:
                db.execute(
                    """insert into evidence (run_id, requirement_code, file_id, page_number, quote, kind, why,
                                             verified, match_score, page_corrected)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (run_id, req["code"], e["file_id"], e["page_number"], e["quote"], e["kind"], e["why"],
                     e["verified"], e["match_score"], e["page_corrected"]),
                )
            db.execute(
                """update evaluation_runs set items_done = items_done + 1,
                          input_tokens = input_tokens + %s, output_tokens = output_tokens + %s where id = %s""",
                (getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0, run_id),
            )

    def _store_error(self, db, run_id, code, req, error: str) -> None:
        req = req or {}
        with db.transaction():
            inserted = db.execute(
                """insert into requirement_results
                     (run_id, requirement_code, standard_code, assessment, field_too, status, error)
                   values (%s, %s, %s, %s, %s, 'error', %s)
                   on conflict (run_id, requirement_code) do nothing returning requirement_code""",
                (run_id, code, req.get("standard_code"), req.get("assessment"), req.get("field_too"), error),
            ).fetchone()
            if inserted:
                db.execute("update evaluation_runs set items_error = items_error + 1 where id = %s", (run_id,))

    def _finish_failed(self, run_id, error: str) -> None:
        try:
            with self.connect() as db:
                db.execute(
                    "update evaluation_runs set status = 'failed', error = %s, finished_at = now() where id = %s",
                    (error, run_id),
                )
        except Exception:
            log.exception("could not mark run as failed: %s", run_id)


@lru_cache
def get_evaluator() -> Evaluator:
    s = get_settings()

    def connect():
        return psycopg.connect(s.database_url, row_factory=dict_row, prepare_threshold=None, autocommit=True)

    return Evaluator(connect, s, get_retriever(), Extractor(s))
