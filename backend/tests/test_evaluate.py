"""Full evaluation tests (need the test database, skipped without it). OpenAI and search are faked."""
import pytest

from app.config import get_settings
from app.evaluate import Evaluator, conditions, get_evaluator
from app.main import app

from .conftest import test_connect as _connect
from .test_classify import make_docx
from .test_reader import upload, use_reader

UNKNOWN = "00000000-0000-0000-0000-000000000000"
TEXT_A = "اعتمد مجلس الإدارة اللائحة الأساسية للجمعية في اجتماعه الأول"
TEXT_B = "قرر المجلس الموافقة على سياسة تعارض المصالح بالإجماع"


class FakeUsage:
    input_tokens, output_tokens = 100, 20


class FakeExtractor:
    model = "fake-model"

    def __init__(self, answer=None):
        self.answer = answer or (lambda code: {"verdict": "not_found", "evidence": []})
        self.calls = []

    def extract(self, requirement, pages):
        self.calls.append(requirement["code"])
        out = self.answer(requirement["code"])
        if isinstance(out, Exception):
            raise out
        return out, FakeUsage()


class FakeJudge:
    """Returns the given decision, or fails."""

    def __init__(self, decision="satisfies"):
        self.decision, self.calls = decision, []

    def judge(self, requirement, file_name, doc_type, page_text, quote):
        self.calls.append((requirement["code"], file_name, quote))
        if isinstance(self.decision, Exception):
            raise self.decision
        return {"decision": self.decision, "reason": "سبب القاضي", "parts": [{"part": "جزء", "covered": True}]}, FakeUsage()


class FakeRetriever:
    def __init__(self, page_ids):
        self.page_ids = page_ids

    def candidates(self, code, k):
        with _connect() as db:
            rows = db.execute("select id as page_id, file_id, page_number from pages where id = any(%s)",
                              (self.page_ids,)).fetchall()
        rows.sort(key=lambda r: self.page_ids.index(r["page_id"]))
        return [{**r, "score": 0.03} for r in rows]


def found(ref="P1", quote=TEXT_A, kind="proves", verdict="found"):
    return {"verdict": verdict, "evidence": [{"page_ref": ref, "quote": quote, "kind": kind, "why": "سبب"}]}


@pytest.fixture
def page_ids(client, storage, make_reader):
    use_reader(make_reader())
    for name, text in (("أ.docx", TEXT_A), ("ب.docx", TEXT_B)):
        upload(client, storage, name, make_docx(text))
    with _connect() as db:
        return [r["id"] for r in db.execute(
            "select p.id from pages p join files f on f.id = p.file_id order by f.name")]


@pytest.fixture
def make_evaluator(page_ids):
    def _make(answer=None, pages=None, decision="satisfies"):
        settings = get_settings().model_copy(update={"eval_workers": 2})
        return Evaluator(_connect, settings, FakeRetriever(page_ids if pages is None else pages), FakeExtractor(answer),
                         FakeJudge(decision))

    return _make


def run_row(run_id):
    with _connect() as db:
        return db.execute("select * from evaluation_runs where id = %s", (run_id,)).fetchone()


def rows(table, run_id):
    with _connect() as db:
        return db.execute(f"select * from {table} where run_id = %s order by requirement_code", (run_id,)).fetchall()


def test_start_selects_conditions(make_evaluator):
    e = make_evaluator()
    assert run_row(e.start())["items_total"] == 148
    r = run_row(e.start(["S2"], 3))
    assert r["items_total"] == 3 and r["requirement_codes"] == [c["code"] for c in conditions(["S2"])][:3]
    codes = [conditions()[5]["code"], conditions()[2]["code"]]
    r2 = run_row(e.start(["S2"], 1, codes))   # codes ignore the standard and the limit
    assert r2["requirement_codes"] == codes and r2["standards"] is None
    with pytest.raises(KeyError):
        e.start(codes=["NOPE"])
    assert r["standards"] == "S2" and r["model"] == "fake-model" and r["status"] == "running"


def test_full_run(make_evaluator):
    e = make_evaluator(lambda code: found())
    run_id = e.start(limit=3)
    e.process(run_id)
    r = run_row(run_id)
    assert (r["status"], r["items_done"], r["items_error"]) == ("done", 3, 0) and r["finished_at"]
    assert (r["input_tokens"], r["output_tokens"]) == (600, 120)  # Extraction + judge
    assert {x["status"] for x in rows("requirement_results", run_id)} == {"evidence_found"}
    ev = rows("evidence", run_id)
    assert len(ev) == 3 and all(x["verified"] == "exact" and not x["page_corrected"] for x in ev)


def test_page_is_corrected(make_evaluator):
    e = make_evaluator(lambda code: found("P1", TEXT_B))
    run_id = e.start(limit=1)
    e.process(run_id)
    ev = rows("evidence", run_id)[0]
    assert ev["page_corrected"] is True and ev["verified"] == "exact"
    assert rows("requirement_results", run_id)[0]["status"] == "evidence_found"


def test_unverified_quote_is_stored_but_not_trusted(make_evaluator):
    e = make_evaluator(lambda code: found("P1", "نص اخترعه النموذج وليس في أي صفحة"))
    run_id = e.start(limit=1)
    e.process(run_id)
    r = rows("requirement_results", run_id)[0]
    assert (r["status"], r["note"], r["verdict"]) == ("no_evidence", "quotes_unverified", "found")
    assert rows("evidence", run_id)[0]["verified"] == "none"


def test_judge_downgrades(make_evaluator):
    for decision in ("partial", "does_not_satisfy"):
        e = make_evaluator(lambda code: found(), decision=decision)
        run_id = e.start(limit=1)
        e.process(run_id)
        r, x = rows("requirement_results", run_id)[0], rows("evidence", run_id)[0]
        assert (r["status"], r["note"], r["verdict"]) == ("partial", "downgraded_by_judge", "found")
        assert (x["kind"], x["final_kind"], x["judge_decision"]) == ("proves", "mentions", decision)
        assert x["judge_reason"] == "سبب القاضي"


def test_judge_failure_is_conservative(make_evaluator):
    e = make_evaluator(lambda code: found(), decision=RuntimeError("boom"))
    run_id = e.start(limit=1)
    e.process(run_id)
    x = rows("evidence", run_id)[0]
    assert (x["judge_decision"], x["final_kind"], x["judge_reason"]) == ("error", "mentions", None)
    assert rows("requirement_results", run_id)[0]["status"] == "partial"
    assert (run_row(run_id)["status"], run_row(run_id)["items_error"]) == ("done", 0)


def test_judge_is_called_only_for_verified_proves(make_evaluator):
    for answer in (found(kind="mentions", verdict="partial"), found(quote="نص اخترعه النموذج وليس في أي صفحة")):
        e = make_evaluator(lambda code: answer)
        run_id = e.start(limit=1)
        e.process(run_id)
        assert e.judge.calls == []
        x = rows("evidence", run_id)[0]
        assert x["judge_decision"] is None and x["final_kind"] == "mentions"


def test_duplicate_pages_are_removed_before_extraction(client, storage, page_ids, make_evaluator):
    upload(client, storage, "نسخة.docx", make_docx(TEXT_A))
    with _connect() as db:
        copy = db.execute("select p.id from pages p join files f on f.id = p.file_id where f.name = 'نسخة.docx'").fetchone()
    e = make_evaluator(lambda code: found("P3"), pages=[*page_ids, copy["id"]])
    run_id = e.start(limit=1)
    e.process(run_id)
    r = rows("requirement_results", run_id)[0]
    assert [bool(c.get("duplicate")) for c in r["candidates"]] == [False, False, True]
    assert rows("evidence", run_id)[0]["verified"] == "none"  # P3 no longer exists


def test_no_candidates_makes_no_call(make_evaluator):
    e = make_evaluator(lambda code: found(), pages=[])
    run_id = e.start(limit=2)
    e.process(run_id)
    assert e.extractor.calls == []
    assert {(x["status"], x["note"]) for x in rows("requirement_results", run_id)} == {("no_evidence", "no_candidates")}


def test_error_is_stored_then_resumed(make_evaluator):
    bad = conditions()[1]["code"]
    e = make_evaluator(lambda code: RuntimeError("boom") if code == bad else found())
    run_id = e.start(limit=3)
    e.process(run_id)
    r = run_row(run_id)
    assert (r["status"], r["items_done"], r["items_error"]) == ("done", 2, 1)
    assert {x["requirement_code"]: x["error"] for x in rows("requirement_results", run_id)}[bad] == "RuntimeError: boom"

    e.extractor.answer = lambda code: found()
    e.extractor.calls.clear()
    e.process(run_id)
    assert e.extractor.calls == [bad]  # The rest was not re-run
    r = run_row(run_id)
    assert (r["status"], r["items_done"], r["items_error"]) == ("done", 3, 0)
    assert len(rows("evidence", run_id)) == 3


def test_missing_config_fails_the_run(make_evaluator):
    e = make_evaluator()
    e.s = e.s.model_copy(update={"openai_api_key": ""})
    run_id = e.start(limit=1)
    e.process(run_id)
    assert (run_row(run_id)["status"], run_row(run_id)["error"]) == ("failed", "missing_openai_config")


def test_process_never_raises(make_evaluator):
    make_evaluator().process(UNKNOWN)


def test_endpoints(client, make_evaluator):
    assert client.get("/api/evaluations/latest").status_code == 404
    e = make_evaluator(lambda code: found())
    app.dependency_overrides[get_evaluator] = lambda: e

    r = client.post("/api/evaluations", json={"standards": ["S1"], "limit": 2})
    assert r.status_code == 202
    run_id = r.json()["id"]
    run = client.get(f"/api/evaluations/{run_id}").json()
    assert run["status"] == "done" and run["counts"] == {"evidence_found": 2}
    assert client.get("/api/evaluations/latest").json()["id"] == run_id

    codes = [c["code"] for c in conditions(["S1"])][:2]
    results = client.get(f"/api/evaluations/{run_id}/results").json()
    assert [x["code"] for x in results] == codes and results[0]["evidence_count"] == 1
    assert client.get(f"/api/evaluations/{run_id}/results?status=error").json() == []
    assert client.get(f"/api/evaluations/{run_id}/results?standard=S3").json() == []

    d = client.get(f"/api/evaluations/{run_id}/results/{codes[0]}").json()
    assert d["evidence"][0]["file_name"] == "أ.docx" and d["evidence"][0]["quote"] == TEXT_A
    assert d["evidence"][0]["judge_decision"] == "satisfies" and d["evidence"][0]["final_kind"] == "proves"
    assert d["evidence"][0]["judge_reason"] == "سبب القاضي"
    assert d["evidence"][0]["judge_parts"] == [{"part": "جزء", "covered": True}]

    r = client.get(f"/api/evaluations/{run_id}/results/NOPE")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "result_not_found"
    for path in ("", "/results", "/results/X"):
        r = client.get(f"/api/evaluations/{UNKNOWN}{path}")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "evaluation_not_found"
    assert client.post("/api/evaluations", json={"standards": ["S9"]}).status_code == 422
    assert client.post("/api/evaluations", json={"limit": 0}).status_code == 422
