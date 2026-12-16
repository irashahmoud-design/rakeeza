"""Run evidence extraction on every desk requirement and store the results.

evaluator.process(run_id) never raises and resumes where it stopped: requirements with a result
are skipped and error results are retried. Missing evidence does not mean non-compliance.
"""
import concurrent.futures as cf
import logging
import re
import threading
from functools import lru_cache

from psycopg.types.json import Jsonb

from .budget import DAILY_MESSAGE, DailyLimitReached
from .config import get_settings
from .costs import usage_cost
from .db import connect_db
from .evidence import Extractor
from .judge import get_judge
from .retrieval import get_retriever
from .scope import desk_requirements
from .verify import canon, derive_status, verify_quote

log = logging.getLogger("rakeeza.evaluate")

CANDIDATES = 8
MAX_EVIDENCE = 3
MAX_QUOTE_CHARS = 600

_SECRETS = [
    (re.compile(r"sk-[\w*.-]+"), "***"),
    (re.compile(r"://[^@\s]+@"), "://***@"),
    (re.compile(r"[\w.-]+\.(?:supabase|pooler)[\w.-]*"), "***"),
    (re.compile(r"postgres\.\w+"), "postgres.***"),
]


def _safe_error(e: Exception) -> str:
    """Error text without keys or database URLs (it is stored and returned by the API)."""
    text = f"{type(e).__name__}: {e}"
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    return text[:400]


def conditions(standards: list[str] | None = None) -> list[dict]:
    """Desk requirements (financial indicators have their own step)."""
    return [
        r for r in desk_requirements()
        if r["requirement_type"] == "condition" and (not standards or r["standard_code"] in standards)
    ]


def dedupe_pages(pages: list[dict], prefer_file=None) -> tuple[list[dict], list[dict]]:
    """(Unique pages, dropped). Duplicate copies of a page keep the first in order.
    prefer_file: when evaluating one file, its page replaces the identical copy so evidence is recorded under it.
    """
    at: dict[str, int] = {}
    kept, removed = [], []
    for p in pages:
        key = canon(p["text"])
        if key not in at:
            at[key] = len(kept)
            kept.append(p)
        elif prefer_file and str(p["file_id"]) == str(prefer_file) != str(kept[at[key]]["file_id"]):
            removed.append(kept[at[key]])
            kept[at[key]] = p
        else:
            removed.append(p)
    return kept, removed


def check_evidence(items: list[dict], pages: list[dict]) -> list[dict]:
    """Attach each evidence item to its page and verify the quote. If it is not on its page but found verbatim on another, fix the page."""
    out = []
    for e in items[:MAX_EVIDENCE]:
        m = re.fullmatch(r"[Pp]?(\d+)", e["page_ref"].strip())
        n = int(m[1]) - 1 if m else -1
        page = pages[n] if 0 <= n < len(pages) else None
        quote = e["quote"][:MAX_QUOTE_CHARS]
        level, score, corrected = "none", 0.0, False
        if page:
            level, score = verify_quote(quote, page["text"])
            if level == "none":
                for other in pages:
                    if other is not page and verify_quote(quote, other["text"])[0] == "exact":
                        page, level, score, corrected = other, "exact", 100.0, True
                        break
        out.append({
            "page": page,
            "file_id": page["file_id"] if page else None,
            "page_number": page["page_number"] if page else None,
            "quote": quote,
            "kind": e["kind"],
            "why": e["why"],
            "verified": level,
            "match_score": score,
            "page_corrected": corrected,
        })
    return out


class Evaluator:
    def __init__(self, connect, settings, retriever, extractor, judge):
        self.connect = connect          # Returns a new Postgres connection
        self.s = settings
        self.retriever = retriever
        self.extractor = extractor
        self.judge = judge

    # ------------------------------------------------------------ create a run
    def start(self, standards: list[str] | None = None, limit: int | None = None, codes: list[str] | None = None,
              file_id=None, score_before: float | None = None):
        """codes (if given) runs only these requirements and ignores standards and limit. Raises KeyError for an unknown code."""
        if codes:
            standards = None
            unknown = set(codes) - {r["code"] for r in conditions()}
            if unknown:
                raise KeyError(", ".join(sorted(unknown)))
            codes = list(dict.fromkeys(codes))
        else:
            codes = [r["code"] for r in conditions(standards)][:limit]
        with self.connect() as db:
            return db.execute(
                """insert into evaluation_runs (model, standards, requirement_codes, items_total, file_id, score_before)
                   values (%s, %s, %s, %s, %s, %s) returning id""",
                (self.extractor.model, ",".join(standards) if standards else None, Jsonb(codes), len(codes), file_id,
                 score_before),
            ).fetchone()["id"]

    # ------------------------------------------------------------ run
    def process(self, run_id, workers: int | None = None, on_progress=None, guard=None) -> None:
        """guard (CostGuard): once the cost limit is reached, no new requirements start and finished ones are returned."""
        try:
            self._process(run_id, workers or self.s.eval_workers, on_progress, guard)
        except Exception as e:
            log.exception("evaluation failed: %s", run_id)
            self._finish_failed(run_id, _safe_error(e))

    def _process(self, run_id, workers: int, on_progress, guard=None) -> None:
        with self.connect() as db:
            run = db.execute("select requirement_codes, file_id from evaluation_runs where id = %s", (run_id,)).fetchone()
            if not run:
                return
            db.execute("delete from requirement_results where run_id = %s and status = 'error'", (run_id,))
            done = {
                r["requirement_code"]
                for r in db.execute("select requirement_code from requirement_results where run_id = %s", (run_id,))
            }
            db.execute(
                """update evaluation_runs set status = 'running', error = null, finished_at = null, stopped_reason = null,
                          items_done = %s, items_error = 0 where id = %s""",
                (len(done), run_id),
            )
        if not (self.s.openai_api_key and self.extractor.model):
            return self._finish_failed(run_id, "missing_openai_config")

        by_code = {r["code"]: r for r in conditions()}
        prefer = {"prefer_file": run["file_id"]} if run.get("file_id") else {}   # Run scoped to one file
        todo = [c for c in run["requirement_codes"] if c not in done]
        local = threading.local()      # One connection per worker
        opened = []
        daily = threading.Event()      # Daily limit reached: remaining requirements stay without a result

        def worker_db():
            con = getattr(local, "con", None)
            if con is None or con.closed or con.broken:
                con = local.con = self.connect()
                opened.append(con)
            return con

        def work(code):
            if daily.is_set():
                return
            if guard and not guard.start_item():
                return   # Cost limit: the requirement stays without a result
            costs = []
            try:
                self.evaluate_one(worker_db(), run_id, by_code[code], costs, guard, **prefer)
            except DailyLimitReached:
                daily.set()
                if costs:   # Spent on the requirement before it stopped
                    worker_db().execute(
                        "update evaluation_runs set cost_usd = cost_usd + %s where id = %s", (sum(costs), run_id)
                    )
            except Exception as e:
                log.warning("evaluation item failed: %s", code, exc_info=True)
                self._store_error(worker_db(), run_id, code, by_code.get(code), _safe_error(e), sum(costs))
            finally:
                if guard:
                    guard.end_item(sum(costs))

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
        if daily.is_set() and not run.get("file_id"):
            return self._finish_failed(run_id, DAILY_MESSAGE)   # Incomplete run, not shown as complete
        stopped = "daily_limit" if daily.is_set() else "cost_limit" if guard and guard.stopped else None
        with self.connect() as db:
            db.execute(
                "update evaluation_runs set status = 'done', finished_at = now(), stopped_reason = %s where id = %s",
                (stopped, run_id),
            )

    # ------------------------------------------------------------ one requirement
    def evaluate_one(self, db, run_id, req: dict, costs: list | None = None, guard=None,
                     prefer_file=None) -> None:
        """costs: list that receives the cost of each call as soon as it finishes (even if the rest fails)."""
        costs = [] if costs is None else costs

        def spend(model, usage):
            costs.append(usage_cost(model, usage))
            if guard:
                guard.add(costs[-1])

        found = self.retriever.candidates(req["code"], k=CANDIDATES)
        listed = {
            c["page_id"]: {"file_id": str(c["file_id"]), "page_number": c["page_number"], "score": round(c["score"], 6)}
            for c in found
        }
        if not found:
            return self._store(db, run_id, req, "not_found", "no_evidence", "no_candidates", [], [], [])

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
        if not pages:   # Pages were deleted between search and read (file re-read)
            return self._store(db, run_id, req, "not_found", "no_evidence", "no_candidates", list(listed.values()), [], [])

        pages, removed = dedupe_pages(pages, prefer_file)
        for p in removed:
            listed[p["page_id"]]["duplicate"] = True   # Dropped before extraction as a duplicate copy

        parsed, usage = self.extractor.extract(req, pages)
        spend(self.extractor.model, usage)
        evidence = check_evidence(parsed["evidence"], pages)
        usages = [usage]
        for e in evidence:
            usages.append(self._judge_one(req, e))
            spend(getattr(self.judge, "model", ""), usages[-1])
        status, note = derive_status(parsed["verdict"], evidence)
        self._store(db, run_id, req, parsed["verdict"], status, note, list(listed.values()), evidence, usages, sum(costs))

    def _judge_one(self, req: dict, e: dict):
        """Send verified 'proves' evidence to the judge and set final_kind. Returns usage (or None)."""
        e.update(judge_decision=None, judge_reason=None, judge_parts=None, final_kind="mentions")
        if e["kind"] != "proves" or e["verified"] not in ("exact", "approx"):
            return None
        page = e["page"]
        try:
            d, usage = self.judge.judge(req, page["file_name"], page["doc_type"], page["text"], e["quote"])
        except DailyLimitReached:
            raise
        except Exception:
            log.warning("judge failed: %s", req["code"], exc_info=True)
            e["judge_decision"] = "error"   # Without a judge, do not count it as proof
            return None
        e.update(judge_decision=d["decision"], judge_reason=d["reason"], judge_parts=d["parts"])
        if d["decision"] == "satisfies":
            e["final_kind"] = "proves"
        return usage

    # ------------------------------------------------------------ storage
    def _store(self, db, run_id, req, verdict, status, note, candidates, evidence, usages, cost=0.0) -> None:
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
                                             verified, match_score, page_corrected, judge_decision, judge_reason,
                                             judge_parts, final_kind)
                       values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (run_id, req["code"], e["file_id"], e["page_number"], e["quote"], e["kind"], e["why"],
                     e["verified"], e["match_score"], e["page_corrected"], e["judge_decision"], e["judge_reason"],
                     Jsonb(e["judge_parts"]) if e["judge_parts"] is not None else None, e["final_kind"]),
                )
            db.execute(
                """update evaluation_runs set items_done = items_done + 1,
                          input_tokens = input_tokens + %s, output_tokens = output_tokens + %s,
                          cost_usd = cost_usd + %s where id = %s""",
                (sum(getattr(u, "input_tokens", 0) or 0 for u in usages),
                 sum(getattr(u, "output_tokens", 0) or 0 for u in usages), cost, run_id),
            )

    def _store_error(self, db, run_id, code, req, error: str, cost: float = 0.0) -> None:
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
                db.execute(
                    "update evaluation_runs set items_error = items_error + 1, cost_usd = cost_usd + %s where id = %s",
                    (cost, run_id),
                )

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
        return connect_db(s.database_url)

    return Evaluator(connect, s, get_retriever(), Extractor(s), get_judge())
