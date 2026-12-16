"""Requirements linked to one file, their evaluation, and the file result (what it proves).

Link rule: the requirement is unmet (not evidence_found), the file is among its 8 candidates, has a page in the
top 3 of full-text or vector search, and a similarity of at least 0.42. Ordered by match strength
(RRF without the source boost), capped at 30 requirements.
"""
import logging
from functools import lru_cache

from .budget import DAILY_MESSAGE
from .config import get_settings
from .costs import STOP_MESSAGE, CostGuard, budget_left
from .dashboard import latest_results
from .evaluate import conditions, get_evaluator
from .retrieval import RRF_K, get_retriever
from .scoring import MET, compute_scores
from .verify import locate_quote, verify_quote

log = logging.getLogger("rakeeza.file_eval")

MAX_CONDITIONS = 30
TOP_RANK = 3
MIN_SIMILARITY = 0.42
TYPE_LABEL = {"governance": "حوكمة", "financial": "مالي"}
TWIN_NOTE = "(النسخة المطابقة مرفوعة قبل)"
MIN_TWIN_CHARS = 30   # Below this, text is not compared (near-empty files look alike)
STATUS_LABEL = {"evidence_found": "مثبت", "partial": "مذكور فقط", "no_evidence": "لا يوجد دليل"}


# ---------------------------------------------------------------- requirement selection (pure functions)
def match_strength(m: dict) -> float | None:
    """Match strength between a file and a requirement, or None if unlinked.
    m: {in_top, fts_rank and vec_rank: best rank of its pages (or None), similarity: highest similarity (or None)}
    """
    if not m["in_top"]:
        return None
    ranks = [r for r in (m["fts_rank"], m["vec_rank"]) if r is not None]
    if not any(r <= TOP_RANK for r in ranks):
        return None
    if m["similarity"] is not None and m["similarity"] < MIN_SIMILARITY:
        return None
    return sum(1 / (RRF_K + r) for r in ranks)


def select_conditions(matches: dict[str, dict], statuses: dict[str, str], limit: int = MAX_CONDITIONS) -> list[str]:
    """Codes of linked unmet requirements, strongest first."""
    found = []
    for code, m in matches.items():
        if statuses.get(code) == MET:
            continue
        strength = match_strength(m)
        if strength is not None:
            found.append((-strength, -(m["similarity"] or 0.0), code))
    return [code for _, _, code in sorted(found)[:limit]]


# ---------------------------------------------------------------- requirement result from one file's side (pure functions)
def literal_evidence(e: dict, pages: dict[int, str]) -> str | None:
    """Exact passage on the file's page matching the verified quote, or None (not shown)."""
    text = pages.get(e["page_number"], "")
    if e["verified"] not in ("exact", "approx") or verify_quote(e["quote"], text)[0] == "none":
        return None
    return locate_quote(e["quote"], text)


def file_condition(status: str, items: list[dict], pages: dict[int, str]) -> dict:
    """Requirement status from this file's side. status: requirement status in the run; items: this file's evidence only."""
    best = None
    for e in items:
        quote = literal_evidence(e, pages)
        if quote is None:
            continue
        proves = (e["final_kind"] or e["kind"]) == "proves"
        if best is None or (proves and not best["proves"]):
            best = {"proves": proves, "page": e["page_number"], "quote": quote, "reason": e["judge_reason"] or ""}
    if best is None:
        return {"status": "no_evidence", "page": None, "quote": None, "reason": "", "proved_by_other": status == MET}
    ok = best["proves"] and status == MET
    return {"status": MET if ok else "partial", "page": best["page"], "quote": best["quote"], "reason": best["reason"],
            "proved_by_other": not ok and status == MET}


# ---------------------------------------------------------------- database
def current_statuses(db) -> dict[str, str]:
    rows = db.execute(
        """select x.requirement_code, x.status, x.run_id, r.started_at
           from requirement_results x join evaluation_runs r on r.id = x.run_id"""
    ).fetchall()
    return {c: r["status"] for c, r in latest_results(rows).items()}


def current_score(db) -> float:
    return compute_scores(current_statuses(db))["score"]["earned"]


def find_twins(db, file_id) -> list[dict]:
    """Read files with the same content as this one: same hash, or same normalized text on every page.
    Each: {id, content_hash, earlier: uploaded before this file}.
    """
    return db.execute(
        """with fp as (
             select file_id, md5(string_agg(norm_text, chr(10) order by page_number)) as fingerprint,
                    sum(length(norm_text)) as chars
             from pages group by file_id having bool_and(norm_text is not null))
           select f.id, f.content_hash, f.created_at < me.created_at as earlier
           from files me join files f on f.id <> me.id
           left join fp on fp.file_id = f.id left join fp mine on mine.file_id = me.id
           where me.id = %(id)s and f.status in ('read', 'classified')
             and (f.content_hash = me.content_hash
                  or (mine.chars >= %(min)s and fp.fingerprint = mine.fingerprint))
           order by f.created_at""",
        {"id": file_id, "min": MIN_TWIN_CHARS},
    ).fetchall()


def earlier_copy(db, content_hash: str | None, file_id=None):
    """Oldest read file with the same content (other than this one, and older), or None.
    Older files without a hash are compared by their read text (needs file_id, so only after reading).
    """
    found = _same_hash(db, content_hash, file_id) if content_hash else None
    if found or file_id is None:
        return found
    return next((t["id"] for t in find_twins(db, file_id) if t["earlier"] and t["content_hash"] is None), None)


def _same_hash(db, content_hash: str, file_id=None):
    r = db.execute(
        """select id from files
           where content_hash = %(h)s and status in ('read', 'classified')
             and (%(id)s::uuid is null or (id <> %(id)s::uuid
                  and created_at < (select created_at from files where id = %(id)s::uuid)))
           order by created_at limit 1""",
        {"h": content_hash, "id": file_id},
    ).fetchone()
    return r["id"] if r else None


class FileEvaluator:
    def __init__(self, settings, retriever, evaluator):
        self.s = settings
        self.retriever = retriever
        self.evaluator = evaluator

    def plan(self, db, file: dict) -> dict:
        """What to evaluate for this file. Never calls OpenAI."""
        if file["primary_category"] == "other":
            return {"status": "unclassified", "codes": []}
        original = earlier_copy(db, file["content_hash"], file["id"])
        if original:
            return {"status": "duplicate", "codes": [], "duplicate_of": original}
        left, scope = budget_left(db, file["id"], self.s.file_cost_limit, self.s.batch_cost_limit)
        if left <= 0:
            return {"status": "cost_stopped", "codes": [], "scope": scope}
        matches = self.retriever.file_matches(db, file["id"], conditions())
        codes = select_conditions(matches, current_statuses(db))
        return {"status": "started" if codes else "no_match", "codes": codes, "left": left, "scope": scope}

    def start(self, db, file_id, codes: list[str]):
        return self.evaluator.start(codes=codes, file_id=file_id, score_before=current_score(db))

    def run(self, run_id, limit: float) -> None:
        """Run the evaluation under a cost limit, then record the score. Never raises."""
        self.evaluator.process(run_id, guard=CostGuard(limit))
        try:
            with self.evaluator.connect() as db:
                db.execute("update evaluation_runs set score_after = %s where id = %s", (current_score(db), run_id))
        except Exception:
            log.exception("could not store score_after: %s", run_id)


@lru_cache
def get_file_evaluator() -> FileEvaluator:
    return FileEvaluator(get_settings(), get_retriever(), get_evaluator())


def build_findings(db, file: dict) -> dict:
    """Result for one file: requirements of its latest file run, plus any requirement it has verified evidence for in the latest results."""
    texts = {c["code"]: c for c in conditions()}
    twins = find_twins(db, file["id"])
    run = db.execute(
        """select id, status, score_before, score_after, cost_usd, stopped_reason, items_total, items_done, items_error
           from evaluation_runs where file_id = %s order by started_at desc limit 1""",
        (file["id"],),
    ).fetchone()
    latest = latest_results(db.execute(
        """select x.requirement_code, x.status, x.run_id, r.started_at
           from requirement_results x join evaluation_runs r on r.id = x.run_id"""
    ).fetchall())
    own = {}
    if run:
        own = {r["requirement_code"]: (r["status"], run["id"]) for r in db.execute(
            "select requirement_code, status from requirement_results where run_id = %s and status <> 'error'", (run["id"],)
        )}
    evidence = db.execute(
        """select run_id, requirement_code, page_number, quote, kind, final_kind, verified, judge_reason
           from evidence where file_id = any(%s) and verified in ('exact', 'approx') order by id""",
        ([file["id"], *(t["id"] for t in twins)],),   # The identical copy's evidence counts as this file's (the quote is checked on its own page)
    ).fetchall()
    pages = {
        p["page_number"]: p["text"]
        for p in db.execute("select page_number, text from pages where file_id = %s", (file["id"],))
    }
    by_key: dict = {}
    for e in evidence:
        by_key.setdefault((e["requirement_code"], e["run_id"]), []).append(e)

    results = dict(own)   # code -> (status, run)
    for code, r in latest.items():
        if code not in results and (code, r["run_id"]) in by_key:
            results[code] = (r["status"], r["run_id"])
    items = []
    for code, (status, run_id) in results.items():
        if code not in texts:
            continue
        c = file_condition(status, by_key.get((code, run_id), []), pages)
        if code not in own and c["status"] == "no_evidence":
            continue   # No valid quote left, and not from this file's run
        items.append({"code": code, "text": texts[code]["text"], "standard_code": texts[code]["standard_code"],
                      "status_label": STATUS_LABEL[c["status"]], **c})
    order = {"evidence_found": 0, "partial": 1, "no_evidence": 2}
    items.sort(key=lambda x: (order[x["status"]], x["code"]))

    score = compute_scores({c: r["status"] for c, r in latest.items()})["score"]["earned"]
    before = run["score_before"] if run and run["score_before"] is not None else score
    after = run["score_after"] if run and run["score_after"] is not None else score
    stopped = bool(run and run["stopped_reason"] == "cost_limit") or file["error"] == "cost_limit"
    daily = bool(run and run["stopped_reason"] == "daily_limit") or file["error"] == "daily_limit"
    state = run["status"] if run else ("evaluated" if items else "not_evaluated")
    return {
        "file_id": file["id"],
        "name": file["name"],
        "type": file["primary_category"],
        "type_label": TYPE_LABEL.get(file["primary_category"], "غير مصنف"),
        "page_count": file["page_count"] or len(pages),
        "duplicate": earlier_copy(db, file["content_hash"], file["id"]) is not None,
        "note": TWIN_NOTE if any(t["earlier"] for t in twins) else None,
        "state": state,
        "stopped": stopped or daily,
        "message": DAILY_MESSAGE if daily else STOP_MESSAGE if stopped else None,
        "errors": run["items_error"] if run else 0,
        "counts": {s: sum(i["status"] == s for i in items) for s in order},
        "conditions": items,
        "score": {"before": before, "after": after},
        "cost_usd": round((file["cost_usd"] or 0) + (run["cost_usd"] if run else 0), 4),
    }
