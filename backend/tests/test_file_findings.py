"""File requirement selection, duplicates, cost guard and file result. No OpenAI and no real database."""
import threading
from types import SimpleNamespace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.costs import PRICES, STOP_MESSAGE, CostGuard, usage_cost
from app.db import get_db
from app.evaluate import Evaluator, conditions
from app.file_eval import (
    MAX_CONDITIONS,
    FileEvaluator,
    build_findings,
    file_condition,
    get_file_evaluator,
    match_strength,
    select_conditions,
)
from app.main import app
from app.reader import Reader
from app.retrieval import match_file

FID = "11111111-1111-1111-1111-111111111111"
OLD = "22222222-2222-2222-2222-222222222222"
RUN = "33333333-3333-3333-3333-333333333333"
PAGE = "قرر مجلس الإدارة اعتماد سياسة تعارض المصالح بالإجماع في اجتماعه الأول."
QUOTE = "قرر مجلس الإدارة اعتماد سياسة تعارض المصالح"


def m(in_top=True, fts=1, vec=1, sim=0.6):
    return {"in_top": in_top, "fts_rank": fts, "vec_rank": vec, "similarity": sim}


# ---------------------------------------------------------------- link rule
def test_match_needs_top8_rank_and_similarity():
    assert match_strength(m()) is not None
    assert match_strength(m(in_top=False)) is None
    assert match_strength(m(fts=4, vec=9)) is None                  # No page in the top 3
    assert match_strength(m(fts=3, vec=30)) and match_strength(m(fts=None, vec=2))
    assert match_strength(m(sim=0.41)) is None and match_strength(m(sim=0.42))
    assert match_strength(m(fts=2, vec=None, sim=None))             # No embedding: full-text search only
    assert match_strength(m(fts=None, vec=None)) is None


def test_select_excludes_proved_and_sorts_by_strength():
    matches = {"A": m(3, 3, 3), "B": m(fts=1, vec=1), "C": m(fts=1, vec=2), "D": m(fts=9, vec=9), "E": m()}
    statuses = {"E": "evidence_found", "B": "partial", "C": "no_evidence"}
    assert select_conditions(matches, statuses) == ["B", "C", "A"]


def test_select_limit_30():
    matches = {f"C{i:03}": m() for i in range(100)}
    out = select_conditions(matches, {})
    assert len(out) == MAX_CONDITIONS == 30 and len(set(out)) == 30


def test_select_nothing_related():
    assert select_conditions({"A": m(fts=8, vec=8), "B": m(in_top=False)}, {}) == []
    assert select_conditions({"A": m()}, {"A": "evidence_found"}) == []


def hit(page, file, rank, sim=None):
    return {"page_id": page, "file_id": file, "primary_category": "governance", "rank": rank, "similarity": sim}


def test_match_file_uses_evaluator_candidates_rules():
    # File f has many pages; the two-page cap leaves a slot for another file
    fts = [hit(i, "f", i) for i in range(1, 9)] + [hit(9, "g", 9)]
    vec = [hit(9, "g", 1, 0.7), hit(1, "f", 2, 0.6), hit(50, "h", 31, 0.2)]
    g, f, h = (match_file(fts, vec, x, "S1") for x in "gfh")
    assert g == {"in_top": True, "fts_rank": 9, "vec_rank": 1, "similarity": 0.7}
    assert f["fts_rank"] == 1 and f["vec_rank"] == 2
    assert h == {"in_top": False, "fts_rank": None, "vec_rank": None, "similarity": 0.2}   # Beyond the top 30: similarity only


# ---------------------------------------------------------------- cost guard
def test_usage_cost_known_dated_and_unknown_models():
    u = SimpleNamespace(input_tokens=1_000_000, output_tokens=0)
    assert usage_cost("gpt-4.1-mini", u) == 0.4 and usage_cost("gpt-4.1-2025-04-14", u) == 2.0
    assert usage_cost("نموذج غريب", u) == max(p[0] for p in PRICES.values())   # Conservative
    assert usage_cost("gpt-4.1", None) == 0.0


def test_guard_never_exceeds_limit_with_threads():
    guard, done = CostGuard(0.40), []

    def worker():
        while guard.start_item():
            guard.add(0.015)
            guard.end_item(0.015)
            done.append(1)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert guard.stopped and 0.30 < guard.spent <= 0.40 and done


def test_guard_reserve_grows_with_expensive_items():
    guard = CostGuard(0.40)
    assert guard.start_item()
    guard.add(0.15)
    guard.end_item(0.15)
    assert guard.start_item()           # 0.15 + 0.15
    guard.add(0.15)
    guard.end_item(0.15)
    assert not guard.start_item()       # 0.30 + 0.15 exceeds the limit
    assert CostGuard(0.0).start_item() is False


# ---------------------------------------------------------------- fake database
class Result(list):
    def fetchone(self):
        return self[0] if self else None

    def fetchall(self):
        return list(self)


class FakeDB:
    """Returns canned rows by a fragment of the query text and records every statement."""

    closed = broken = False

    def __init__(self, **rows):
        self.rows, self.log = rows, []

    def execute(self, sql, params=None):
        self.log.append((sql, params))
        for key, value in HANDLERS:
            if key in sql:
                return Result(self.rows.get(value, []))
        return Result()

    def transaction(self):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def close(self):
        pass


HANDLERS = [
    ("with fp as", "twins"), ("with spent as", "budget"), ("as usd", "batch"), ("content_hash = %(h)s", "copies"),
    ("status = 'running' and started_at", "running"), ("insert into evaluation_runs", "inserted"),
    ("from evaluation_runs where file_id", "file_run"), ("select requirement_codes, file_id from evaluation_runs", "run_codes"),
    ("from requirement_results x join", "latest"), ("from requirement_results where run_id", "own"),
    ("from evidence where file_id", "evidence"), ("select page_number, text from pages", "pages"),
    ("select * from files", "file"), ("select files.id", "file_out"),
]


def file_row(**over):
    return {"id": FID, "name": "محضر.docx", "status": "classified", "error": None, "primary_category": "governance",
            "secondary_category": None, "page_count": 1, "content_hash": "h" * 64, "cost_usd": 0.01, "batch_id": None,
            **over}


def budget(file_usd=0.0, batch_usd=0.0):
    return [{"file_usd": file_usd, "batch_usd": batch_usd}]


class Boom:
    """Any OpenAI call in these tests is an error."""

    model = "gpt-4.1"

    def __getattr__(self, name):
        raise AssertionError("ما لازم ينستدعى OpenAI")


class FakeRetriever:
    def __init__(self, matches):
        self.matches = matches

    def file_matches(self, db, file_id, reqs):
        return self.matches


class FakeEvaluator:
    def __init__(self):
        self.started, self.processed = [], []

    def start(self, codes=None, file_id=None, score_before=None):
        self.started.append((codes, file_id, score_before))
        return RUN

    def process(self, run_id, guard=None):
        self.processed.append((run_id, guard.limit))

    def connect(self):
        return FakeDB()


def make(matches, evaluator=None):
    s = get_settings().model_copy(update={"file_cost_limit": 0.40, "batch_cost_limit": 1.00})
    return FileEvaluator(s, FakeRetriever(matches), evaluator or FakeEvaluator())


CODES = [c["code"] for c in conditions()]


# ---------------------------------------------------------------- plan (no OpenAI)
def test_plan_started_skips_proved():
    db = FakeDB(budget=budget(0.1, 0.1), latest=[
        {"requirement_code": CODES[0], "status": "evidence_found", "run_id": RUN, "started_at": 1}])
    plan = make({CODES[0]: m(), CODES[1]: m()}).plan(db, file_row())
    assert plan["status"] == "started" and plan["codes"] == [CODES[1]]
    assert plan["left"] == pytest.approx(0.30) and plan["scope"] == "file"


def test_plan_no_match_and_unclassified_and_duplicate():
    assert make({CODES[0]: m(in_top=False)}).plan(FakeDB(budget=budget()), file_row())["status"] == "no_match"
    assert make({CODES[0]: m()}).plan(FakeDB(budget=budget()), file_row(primary_category="other"))["status"] == "unclassified"
    plan = make({CODES[0]: m()}).plan(FakeDB(budget=budget(), copies=[{"id": OLD}]), file_row())
    assert plan == {"status": "duplicate", "codes": [], "duplicate_of": OLD}


def test_plan_stops_at_file_and_batch_limits():
    e = make({CODES[0]: m()})
    assert e.plan(FakeDB(budget=budget(0.40, 0.40)), file_row()) == {"status": "cost_stopped", "codes": [], "scope": "file"}
    assert e.plan(FakeDB(budget=budget(0.05, 1.00)), file_row()) == {"status": "cost_stopped", "codes": [], "scope": "batch"}
    plan = e.plan(FakeDB(budget=budget(0.0, 0.9)), file_row())
    assert plan["left"] == pytest.approx(0.1) and plan["scope"] == "batch"


# ---------------------------------------------------------------- endpoints
@pytest.fixture
def api():
    def _make(db, evaluator=None):
        app.dependency_overrides[get_db] = lambda: db
        app.dependency_overrides[get_file_evaluator] = lambda: evaluator
        return TestClient(app)

    yield _make
    app.dependency_overrides.clear()


def test_evaluate_endpoint_starts_only_selected_codes(api):
    ev = FakeEvaluator()
    db = FakeDB(file=[file_row()], budget=budget(0.1, 0.1))
    r = api(db, make({CODES[3]: m()}, ev)).post(f"/api/files/{FID}/evaluate")
    assert r.status_code == 202 and r.json()["status"] == "started" and r.json()["codes"] == [CODES[3]]
    assert ev.started == [([CODES[3]], UUID(FID), 0.0)]
    assert ev.processed == [(RUN, pytest.approx(0.30))]


def test_evaluate_endpoint_no_match_costs_nothing(api):
    ev = FakeEvaluator()
    r = api(FakeDB(file=[file_row()], budget=budget()), make({}, ev)).post(f"/api/files/{FID}/evaluate")
    assert r.json()["status"] == "no_match" and r.json()["message"] == "ما ارتبط هذا الملف بأي شرط"
    assert r.json()["run_id"] is None and ev.started == ev.processed == []


def test_evaluate_endpoint_does_not_run_twice(api):
    ev = FakeEvaluator()
    db = FakeDB(file=[file_row()], running=[{"id": RUN, "requirement_codes": ["X"]}])
    assert api(db, make({CODES[0]: m()}, ev)).post(f"/api/files/{FID}/evaluate").json()["run_id"] == RUN
    assert ev.started == []


def test_evaluate_endpoint_errors(api):
    assert api(FakeDB(), make({})).post(f"/api/files/{FID}/evaluate").status_code == 404
    r = api(FakeDB(file=[file_row(status="reading")]), make({})).post(f"/api/files/{FID}/evaluate")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_read"


FILE_OUT = {"id": OLD, "name": "قديم.docx", "kind": "docx", "mime_type": "x", "size_bytes": 1, "status": "classified",
            "error": None, "page_count": 1, "pages_read": 1, "primary_category": "governance", "secondary_category": None,
            "doc_type": None, "class_confidence": None, "class_reason": None, "class_source": None, "needs_review": False,
            "class_error": None, "classified_at": None, "uploaded_at": None, "created_at": "2026-11-29T00:00:00Z"}


def test_upload_url_detects_duplicate_before_upload(api):
    db = FakeDB(copies=[{"id": OLD}], file_out=[FILE_OUT])
    r = api(db).post("/api/files/upload-url", json={"filename": "نسخة.docx", "size": 10, "sha256": "a" * 64})
    assert r.status_code == 200 and r.json()["duplicate"] is True and r.json()["upload"] is None
    assert r.json()["file"]["id"] == OLD
    assert not any("insert into files" in sql for sql, _ in db.log)
    assert api(db).post("/api/files/upload-url", json={"filename": "a.docx", "size": 1, "sha256": "xyz"}).status_code == 422


def test_upload_url_stops_when_batch_budget_is_spent(api):
    db = FakeDB(batch=[{"usd": 1.0}])
    r = api(db).post("/api/files/upload-url", json={"filename": "a.docx", "size": 10, "batch_id": RUN})
    assert r.status_code == 409 and r.json()["detail"] == {"code": "cost_limit", "message": STOP_MESSAGE}
    assert not any("insert into files" in sql for sql, _ in db.log)


# ---------------------------------------------------------------- file result
def ev(code, quote=QUOTE, kind="proves", verified="exact", reason="سبب القاضي", run=RUN, page=1):
    return {"run_id": run, "requirement_code": code, "page_number": page, "quote": quote, "kind": kind,
            "final_kind": kind, "verified": verified, "judge_reason": reason}


def test_file_condition_statuses():
    pages = {1: PAGE}
    ok = file_condition("evidence_found", [ev("A", kind="mentions"), ev("A")], pages)
    assert ok == {"status": "evidence_found", "page": 1, "quote": QUOTE, "reason": "سبب القاضي", "proved_by_other": False}
    assert file_condition("partial", [ev("A", kind="mentions")], pages)["status"] == "partial"
    other = file_condition("evidence_found", [ev("A", kind="mentions")], pages)
    assert other["status"] == "partial" and other["proved_by_other"] is True
    assert file_condition("no_evidence", [], pages)["status"] == "no_evidence"


def test_only_literal_verified_quotes_are_shown():
    pages = {1: PAGE}
    assert file_condition("evidence_found", [ev("A", quote="نص اخترعه النموذج وليس في الصفحة أبداً")], pages)["quote"] is None
    assert file_condition("evidence_found", [ev("A", verified="none")], pages)["quote"] is None
    assert file_condition("evidence_found", [ev("A", page=9)], pages)["quote"] is None
    approx = file_condition("evidence_found", [ev("A", quote="قرّر مجلس الاداره إعتماد سياسه تعارض المصالح", verified="approx")], pages)
    assert approx["quote"] and approx["quote"] in PAGE   # The exact passage from the page, not the model's wording


def findings_db(**over):
    a, b, c, d = CODES[:4]
    rows = dict(
        file=[file_row()], pages=[{"page_number": 1, "text": PAGE}],
        file_run=[{"id": RUN, "status": "done", "score_before": 7.5, "score_after": 7.9, "cost_usd": 0.05,
                   "stopped_reason": None, "items_total": 3, "items_done": 3, "items_error": 0}],
        own=[{"requirement_code": a, "status": "evidence_found"}, {"requirement_code": b, "status": "partial"},
             {"requirement_code": c, "status": "no_evidence"}],
        latest=[{"requirement_code": x, "status": s, "run_id": r, "started_at": 1} for x, s, r in (
            (a, "evidence_found", RUN), (b, "partial", RUN), (c, "no_evidence", RUN), (d, "evidence_found", OLD))],
        evidence=[ev(a), ev(b, kind="mentions", reason="ينقصه الاعتماد"), ev(d, run=OLD)],
    )
    return FakeDB(**{**rows, **over})


KEYS = {"file_id", "name", "type", "type_label", "page_count", "duplicate", "note", "state", "stopped", "message", "errors", "counts",
        "conditions", "score", "cost_usd"}


def test_findings_endpoint_shape(api):
    r = api(findings_db()).get(f"/api/files/{FID}/findings")
    f = r.json()
    assert r.status_code == 200 and set(f) == KEYS
    assert (f["name"], f["type_label"], f["page_count"], f["duplicate"], f["stopped"]) == ("محضر.docx", "حوكمة", 1, False, False)
    assert f["counts"] == {"evidence_found": 2, "partial": 1, "no_evidence": 1}
    assert f["score"] == {"before": 7.5, "after": 7.9} and f["cost_usd"] == 0.06
    assert set(f["conditions"][0]) == {"code", "text", "standard_code", "status", "status_label", "page", "quote", "reason",
                                       "proved_by_other"}
    by = {c["code"]: c for c in f["conditions"]}
    assert by[CODES[0]]["status_label"] == "مثبت" and by[CODES[0]]["quote"] in PAGE and by[CODES[0]]["page"] == 1
    assert by[CODES[1]]["status_label"] == "مذكور فقط" and by[CODES[1]]["reason"] == "ينقصه الاعتماد"
    assert by[CODES[2]]["quote"] is None and by[CODES[3]]["status"] == "evidence_found"


def test_findings_duplicate_flag_and_previous_results(api):
    f = api(findings_db()).get(f"/api/files/{FID}/findings?duplicate=true").json()
    assert f["duplicate"] is True and f["counts"]["evidence_found"] == 2
    assert api(findings_db(copies=[{"id": OLD}])).get(f"/api/files/{FID}/findings").json()["duplicate"] is True


def test_findings_of_old_file_without_own_run(api):
    f = api(findings_db(file_run=[], own=[])).get(f"/api/files/{FID}/findings").json()
    assert f["state"] == "evaluated" and f["counts"] == {"evidence_found": 2, "partial": 1, "no_evidence": 0}
    assert f["score"]["before"] == f["score"]["after"]


def test_findings_of_unevaluated_unclassified_and_stopped_files():
    f = build_findings(FakeDB(), file_row(primary_category="other", cost_usd=0))
    assert f["state"] == "not_evaluated" and f["type_label"] == "غير مصنف" and f["conditions"] == []
    stopped = findings_db().rows["file_run"][0] | {"stopped_reason": "cost_limit"}
    f = build_findings(findings_db(file_run=[stopped]), file_row())
    assert f["stopped"] is True and f["message"] == "وقفت لحماية رصيدك" and f["conditions"]   # With what finished
    assert build_findings(FakeDB(), file_row(error="cost_limit", status="failed"))["stopped"] is True


def test_findings_unknown_file(api):
    assert api(FakeDB()).get(f"/api/files/{FID}/findings").status_code == 404


# ---------------------------------------------------------------- identical copy
def twin(hash_=None, earlier=True, id_=OLD):
    return {"id": id_, "content_hash": hash_, "earlier": earlier}


def test_findings_count_evidence_of_identical_copy(api):
    db = findings_db(twins=[twin()])
    f = api(db).get(f"/api/files/{FID}/findings").json()
    assert f["note"] == "(النسخة المطابقة مرفوعة قبل)" and f["duplicate"] is True
    assert f["counts"] == {"evidence_found": 2, "partial": 1, "no_evidence": 1}
    ids = next(p[0] for sql, p in db.log if "from evidence where file_id" in sql)
    assert [str(i) for i in ids] == [FID, OLD]


def test_findings_of_twin_still_need_literal_quote_in_this_file(api):
    db = findings_db(twins=[twin()], pages=[{"page_number": 1, "text": "صفحة ثانية ما فيها الاقتباس أبداً"}])
    f = api(db).get(f"/api/files/{FID}/findings").json()
    assert f["counts"]["evidence_found"] == 0 and all(c["quote"] is None for c in f["conditions"])


def test_no_note_without_earlier_copy(api):
    assert api(findings_db()).get(f"/api/files/{FID}/findings").json()["note"] is None
    f = api(findings_db(twins=[twin(earlier=False)])).get(f"/api/files/{FID}/findings").json()
    assert f["note"] is None and f["duplicate"] is False   # The first copy is not a duplicate


def test_plan_detects_old_copy_without_hash_by_text():
    e = make({CODES[0]: m()})
    plan = e.plan(FakeDB(budget=budget(), twins=[twin()]), file_row())
    assert plan == {"status": "duplicate", "codes": [], "duplicate_of": OLD}
    assert e.plan(FakeDB(budget=budget(), twins=[twin()]), file_row(content_hash=None))["status"] == "duplicate"


def test_text_match_only_counts_old_files_without_hash():
    e = make({CODES[0]: m()})
    assert e.plan(FakeDB(budget=budget(), twins=[twin("x" * 64)]), file_row())["status"] == "started"       # Different hash
    assert e.plan(FakeDB(budget=budget(), twins=[twin(earlier=False)]), file_row())["status"] == "started"  # Newer


def test_hash_match_wins_over_text():
    plan = make({}).plan(FakeDB(budget=budget(), copies=[{"id": RUN}], twins=[twin()]), file_row())
    assert plan["duplicate_of"] == RUN


def test_twin_query_is_read_only_and_ignores_tiny_files():
    from app.file_eval import MIN_TWIN_CHARS, find_twins

    db = FakeDB()
    assert find_twins(db, FID) == []
    sql, params = db.log[0]
    assert sql.lstrip().startswith("with fp as") and params == {"id": FID, "min": MIN_TWIN_CHARS}


def copy_page(i, file, text=PAGE):
    return {"page_id": i, "file_id": file, "text": text}


def test_dedupe_prefers_page_of_evaluated_file():
    from app.evaluate import dedupe_pages

    a, other, b = copy_page(1, OLD), copy_page(2, RUN, "نص ثاني مختلف عن الأول"), copy_page(3, FID, "  " + PAGE)
    assert dedupe_pages([a, other, b]) == ([a, other], [b])                          # No preferred file: unchanged
    assert dedupe_pages([a, other, b], UUID(FID)) == ([b, other], [a])               # Same position in the order
    assert dedupe_pages([b, other, a], FID) == ([b, other], [a])                     # Already first
    assert dedupe_pages([a, other, copy_page(4, RUN)], FID) == ([a, other], [copy_page(4, RUN)])
    assert dedupe_pages([b, copy_page(5, FID)], FID) == ([b], [copy_page(5, FID)])   # Two pages from the same file: the first


def test_file_run_passes_preferred_file_to_evaluation():
    seen = []

    class E(Evaluator):
        def evaluate_one(self, db, run_id, req, costs=None, guard=None, prefer_file=None):
            seen.append(prefer_file)

    s = get_settings().model_copy(update={"openai_api_key": "k"})
    for file_id in (FID, None):
        db = FakeDB(run_codes=[{"requirement_codes": CODES[:1], "file_id": file_id}])
        E(lambda db=db: db, s, None, Boom(), Boom()).process(RUN)
    assert seen == [FID, None]


# ---------------------------------------------------------------- database connection
def test_connect_retries_transient_errors(monkeypatch):
    import psycopg

    from app import db

    tries, slept = [], []

    def fake(url, **kw):
        tries.append(url)
        if len(tries) < 3:
            raise psycopg.OperationalError("EMAXCONNSESSION max clients reached")
        return "con"

    monkeypatch.setattr(db.psycopg, "connect", fake)
    assert db.connect_db("x", sleep=slept.append) == "con" and len(tries) == 3 and slept == [0.5, 1.0]

    def denied(url, **kw):
        tries.append(url)
        raise psycopg.OperationalError("password authentication failed")

    monkeypatch.setattr(db.psycopg, "connect", denied)
    n = len(tries)
    with pytest.raises(psycopg.OperationalError):
        db.connect_db("x", sleep=slept.append)
    assert len(tries) == n + 1   # A wrong password is not retried


def test_findings_survives_full_connection_pool(monkeypatch):
    """The 500 seen in testing: the pooler briefly refused the connection. It now retries and returns 200."""
    import psycopg

    from app import db

    tries = []

    def connect(url, **kw):
        tries.append(1)
        if len(tries) < 3:
            raise psycopg.OperationalError("EMAXCONNSESSION max clients reached in session mode")
        return findings_db()

    monkeypatch.setattr(db.psycopg, "connect", connect)
    monkeypatch.setattr(db.time, "sleep", lambda s: None)
    monkeypatch.setattr(db.connect_db, "__defaults__", (lambda s: None,))
    r = TestClient(app).get(f"/api/files/{FID}/findings")
    assert r.status_code == 200 and len(tries) == 3 and r.json()["counts"]["evidence_found"] == 2


# ---------------------------------------------------------------- guard inside evaluation and reading
def test_evaluator_stops_at_limit_and_keeps_finished_items():
    done = []

    class E(Evaluator):
        def evaluate_one(self, db, run_id, req, costs=None, guard=None):
            costs.append(0.05)
            guard.add(0.05)
            done.append(req["code"])

    db = FakeDB(run_codes=[{"requirement_codes": CODES[:30]}])
    s = get_settings().model_copy(update={"openai_api_key": "k"})
    e = E(lambda: db, s, None, Boom(), Boom())
    guard = CostGuard(0.40)
    e.process(RUN, workers=3, guard=guard)
    assert guard.stopped and 0 < len(done) <= 8 and guard.spent <= 0.40
    finish = [p for sql, p in db.log if "stopped_reason = %s where id" in sql]
    assert finish == [("cost_limit", RUN)]
    assert not any("'error'" in sql and "insert" in sql for sql, _ in db.log)   # The rest stays without a result, not an error


def test_evaluator_without_guard_is_unchanged():
    done = []

    class E(Evaluator):
        def evaluate_one(self, db, run_id, req, costs=None, guard=None):
            done.append(req["code"])

    db = FakeDB(run_codes=[{"requirement_codes": CODES[:5]}])
    E(lambda: db, get_settings().model_copy(update={"openai_api_key": "k"}), None, Boom(), Boom()).process(RUN, workers=2)
    assert sorted(done) == sorted(CODES[:5])
    assert [p for sql, p in db.log if "stopped_reason = %s where id" in sql] == [(None, RUN)]


def test_reader_stops_before_openai_when_budget_is_spent():
    from app.extract import ExtractError

    s = get_settings().model_copy(update={"openai_api_key": "k", "openai_model": "gpt-4.1-mini"})
    reader = Reader(None, None, Boom(), s)
    with pytest.raises(ExtractError) as e:
        reader._transcribe(FakeDB(budget=budget(0.5, 0.5)), FID, [1, 2], lambda p: b"jpeg")
    assert e.value.code == "cost_limit"


def test_reader_records_page_costs():
    class T:
        def transcribe(self, image, page):
            return f"نص {page}"

        def thread_usage(self):
            return SimpleNamespace(input_tokens=1_000_000, output_tokens=0)

    s = get_settings().model_copy(update={"openai_api_key": "k", "openai_model": "gpt-4.1-mini"})
    db = FakeDB(budget=budget())
    assert Reader(None, None, T(), s)._transcribe(db, FID, [1, 2], lambda p: b"jpeg") == []
    spent = [p[0] for sql, p in db.log if "cost_usd = cost_usd" in sql]
    assert sum(spent) == pytest.approx(0.8)
