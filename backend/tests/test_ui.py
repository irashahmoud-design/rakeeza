"""Dashboard and live view: serving the page, latest result per code, data contract, and the exact quote."""
import hashlib
import json
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

from app.dashboard import build_practices, current_evidence, field_counts, latest_results, page_texts
from app.evaluate import conditions, get_evaluator
from app.main import app
from app.scoring import compute_scores
from app.verify import canon, canon_map, locate_quote
from scripts.check_ui_contract import FALLBACK, INDEX, check_values, compare_keys, read_sample

from .test_evaluate import TEXT_A, found, make_evaluator, page_ids  # noqa: F401

HTML = INDEX.read_text(encoding="utf-8")
ORIGINAL = INDEX.parent / "_original" / "rakeezah-dashboard-v11-preview.html"


# ---------------------------------------------------------------- serving the page
def test_index_is_served_without_hiding_api():
    api = TestClient(app)
    r = api.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "ركيزة" in r.text and "var KD_SAMPLE=" in r.text
    assert api.get("/api/health").json() == {"ok": True}
    assert api.get("/docs").status_code == 200 and "/" not in api.get("/openapi.json").json()["paths"]
    assert api.get("/api/nope").status_code == 404
    assert api.get("/favicon.ico").status_code == 204


def test_original_is_untouched_and_sample_is_identical():
    raw = ORIGINAL.read_bytes()
    assert hashlib.sha1(raw).hexdigest() == "dd02ab5d315ad87b57152a27d33548b489052a38"
    line = next(x for x in raw.decode("utf-8").splitlines() if x.startswith("var KD={"))
    assert "var KD_SAMPLE=" + line[len("var KD="):] in HTML
    assert "var KD=rkFetchKD();" in HTML and "/api/dashboard/current" in HTML


# ---------------------------------------------------------------- latest result per code
def t(h):
    return datetime(2026, 11, 29, h, tzinfo=timezone.utc)


def res(code, status, run, h):
    return {"requirement_code": code, "status": status, "run_id": run, "started_at": t(h)}


def test_latest_result_per_code():
    rows = [res("A", "evidence_found", "r1", 1), res("B", "partial", "r1", 1),
            res("A", "no_evidence", "r3", 3), res("A", "partial", "r2", 2)]
    for order in (rows, rows[::-1]):   # Order does not matter
        out = latest_results(order)
        assert {c: (r["status"], r["run_id"]) for c, r in out.items()} == {"A": ("no_evidence", "r3"), "B": ("partial", "r1")}
    assert latest_results([]) == {}


def test_error_does_not_replace_last_judgement():
    out = latest_results([res("A", "evidence_found", "r1", 1), res("A", "error", "r2", 2), res("B", "error", "r2", 2)])
    assert out["A"]["run_id"] == "r1" and "B" not in out


def test_evidence_comes_from_the_same_run_as_the_result():
    latest = latest_results([res("A", "partial", "r1", 1), res("A", "evidence_found", "r2", 2), res("B", "partial", "r1", 1)])
    ev = [{"requirement_code": c, "run_id": r} for c, r in (("A", "r1"), ("A", "r2"), ("B", "r1"), ("B", "r2"), ("C", "r1"))]
    assert current_evidence(ev, latest) == [ev[1], ev[2]]


def test_partial_run_keeps_older_statuses_in_score():
    latest = latest_results([res("S1-P01-C1", "evidence_found", "full", 1), res("S1-P02-C1", "partial", "full", 1),
                             res("S1-P02-C1", "evidence_found", "small", 2)])
    out = compute_scores({c: r["status"] for c, r in latest.items()})
    assert out["counts"]["deskMet"] == 2 and out["score"]["parts"] == {"desk": 64.4, "both": 6.5, "field": 29.1}


def test_page_texts():
    assert page_texts(4, {2: "ب", 3: "ج"}, {2}) == ["", "ب", "", ""]
    assert page_texts(0, {}, set()) == [] and page_texts(1, {3: "ج"}, {3}) == ["", "", "ج"]


def test_field_counts_cover_all_field_conditions():
    c = field_counts(build_practices({}, []))
    assert c["fieldFile"] + c["fieldNote"] == 141 and c["fieldUp"] == 0


# ---------------------------------------------------------------- exact quote
def test_canon_map_matches_canon():
    for text in ("عُقِدَ اجتماعُ المجلس، بتاريخ ١٥/٠٣/٢٠٢٥.", "‏لا يقلُّ  الأعضاء\nعن خمسة", "ﻻ بأس ل ا", "الإلالا لالا", ""):
        assert canon_map(text)[0] == canon(text)


def test_locate_quote_returns_literal_text():
    page = "قرر المجلسُ الموافقةَ على الميزانيّة ٢٠٢٥، بمبلغ ١٬٢٥٠٬٠٠٠ ريال. انتهى"
    for quote in ("المجلس الموافقة على الميزانية 2025", "الميزانية 2025 بمبلغ 1,250,000 ريال.", "الموافقه على الميزانيه 2025 بمبلخ 1,250,000"):
        out = locate_quote(quote, page)
        assert out and out in page
    assert locate_quote("قرر المجلس الموافقة", page) == "قرر المجلسُ الموافقةَ"   # With a diacritic on the last letter
    assert locate_quote("ريال. انتهى", page) == "ريال. انتهى"
    assert locate_quote("بمبلغ 1,250,000 ريال.", page).endswith("ريال.")


def test_locate_quote_not_found():
    assert locate_quote("نص ما له علاقة بالصفحة أبداً وطويل", "قرر المجلس الموافقة على الميزانية") is None
    assert locate_quote("قصير", "نص") is None and locate_quote("", "نص") is None


# ---------------------------------------------------------------- data contract
def test_sample_matches_itself():
    sample = read_sample(HTML)
    assert compare_keys(sample, sample) == [] and check_values(sample) == []


def test_contract_finds_problems():
    sample = read_sample(HTML)
    bad = json.loads(json.dumps(sample))
    del bad["counts"]["fieldUp"]
    bad["extra"] = 1
    cond = next(c for p in bad["practices"] for c in p["conds"] if c["ev"])
    cond["st"], cond["ev"][0]["quote"] = "maybe", "نص مو في الصفحة"
    del cond["nf"]
    keys = compare_keys(sample, bad)
    assert "$.counts.fieldUp: ناقص" in keys and "$.extra: زيادة" in keys and "$.practices[].conds[].nf: ناقص" in keys
    values = check_values(bad)
    assert any("قيمة غير مسموحة" in x for x in values) and any("مو موجود حرفياً" in x for x in values)
    first = next(iter(bad["documents"]))
    assert any("صفحات الملف" in x for x in check_values(sample, {first: 99}))


def test_exported_dashboard_matches_contract():
    if not FALLBACK.exists():
        pytest.skip("ما فيه reports/dashboard_sample.json")
    real = json.loads(FALLBACK.read_text(encoding="utf-8"))
    if real["run_id"] != "current":
        pytest.skip("الملف المصدّر لتشغيل واحد، مو الملف الحي")
    assert compare_keys(read_sample(HTML), real) == [] and check_values(real) == []


# ---------------------------------------------------------------- codes in POST /api/evaluations
def test_codes_are_passed_and_validated():
    class Fake:
        calls = []

        def start(self, standards, limit, codes):
            self.calls.append(codes)
            if codes and "NOPE" in codes:
                raise KeyError("NOPE")
            return "00000000-0000-0000-0000-000000000001"

        def process(self, run_id):
            pass

    app.dependency_overrides[get_evaluator] = lambda: Fake()
    try:
        api = TestClient(app)
        assert api.post("/api/evaluations", json={"codes": ["S1-P01-C1"]}).status_code == 202
        assert Fake.calls == [["S1-P01-C1"]]
        r = api.post("/api/evaluations", json={"codes": ["NOPE"]})
        assert r.status_code == 422 and r.json()["detail"]["code"] == "unknown_codes"
        n = len(Fake.calls)
        assert api.post("/api/evaluations", json={"codes": []}).status_code == 422   # Never turns into a full run
        assert len(Fake.calls) == n
    finally:
        app.dependency_overrides.clear()


# ---------------------------------------------------------------- live view (needs the test database)
def test_current_dashboard_endpoint(client, make_evaluator):  # noqa: F811
    for f in client.get("/api/files").json():
        client.patch(f"/api/files/{f['id']}/classification", json={"primary_category": "governance"})
    a, b = [c["code"] for c in conditions()][:2]
    e = make_evaluator(lambda code: found())
    e.process(e.start(codes=[a, b]))
    e.extractor.answer = lambda code: {"verdict": "not_found", "evidence": []}
    e.process(e.start(codes=[b]))          # Newer partial run

    d = client.get("/api/dashboard/current").json()
    conds = {c["code"]: c for p in d["practices"] for c in p["conds"]}
    assert conds[a]["st"] == "ok" and conds[a]["ev"][0]["quote"] == TEXT_A
    assert conds[b]["st"] == "none" and conds[b]["ev"] == []
    assert all(c["st"] is not None for c in conds.values() if c["m"] != "f")
    docs = {x["name"]: x["pages"] for x in d["documents"].values()}
    assert docs == {"أ.docx": [TEXT_A], "ب.docx": [""]}
    assert [x["event"] for x in d["log"]].count("تقييم") == 2
    assert compare_keys(read_sample(HTML), d) == [] and check_values(d) == []
