from datetime import datetime, timezone

from app.dashboard import build_log, build_practices, evidence_item, field_items, screen_status, split_verification
from app.evaluate import conditions, get_evaluator
from app.main import app

from .test_evaluate import TEXT_A, UNKNOWN, found, make_evaluator, page_ids  # noqa: F401


def ev(**over):
    base = {"requirement_code": "S1-P01-C1", "file_id": "f1", "file_name": "أ.docx", "page_number": 2, "quote": "نص",
            "kind": "proves", "final_kind": "proves", "why": "سبب", "verified": "exact", "page_corrected": False}
    return {**base, **over}


# ---------------------------------------------------------------- pure functions
def test_screen_status():
    assert screen_status("evidence_found", "مكتبي") == "ok"
    assert screen_status("partial", "مكتبي+ميداني") == "men"
    assert screen_status("no_evidence", "مكتبي") == "none"
    assert screen_status(None, "مكتبي") is None and screen_status("error", "مكتبي") is None
    assert screen_status("evidence_found", "ميداني") is None


def test_split_verification_numbering_styles():
    assert split_verification("1- محتوى المحاضر. 2- محتوى السجل.") == ["محتوى المحاضر.", "محتوى السجل."]
    assert split_verification("1 – شهادة التسجيل. 2 – محتوى التقرير.") == ["شهادة التسجيل.", "محتوى التقرير."]
    assert split_verification("1. موقع الجمعية") == ["موقع الجمعية"]
    assert split_verification("1-محتوى\nالمحاضر") == ["محتوى المحاضر"]
    assert split_verification("محتوى المحاضر. 2- شهادات") == ["محتوى المحاضر.", "شهادات"]
    assert split_verification("قائمة تصنيف الجمعيات") == ["قائمة تصنيف الجمعيات"]
    assert split_verification("وميداني 1- تقارير المخالفات") == ["تقارير المخالفات"]
    assert split_verification("") == [] and split_verification(None) == []


def test_split_verification_keeps_numbers_inside_text():
    assert split_verification("1- محضر عام 2025 ونسبة 3.5 بالمئة") == ["محضر عام 2025 ونسبة 3.5 بالمئة"]


def test_field_items():
    lines = ["محتوى المحاضر", "وجود سجل", "محتوي اللائحة"]
    assert field_items(lines, "مكتبي") == []
    for a in ("ميداني", "مكتبي+ميداني"):
        assert field_items(lines, a) == [{"t": "محتوى المحاضر", "f": 1, "up": None}, {"t": "وجود سجل", "f": 0, "up": None},
                                         {"t": "محتوي اللائحة", "f": 1, "up": None}]


def test_evidence_item():
    assert evidence_item(ev()) == {"doc_id": "f1", "doc_name": "أ.docx", "page": 2, "quote": "نص", "strength": "يثبت",
                                   "why": "سبب", "verification": "ok"}
    assert evidence_item(ev(final_kind="mentions", page_corrected=True))["strength"] == "يذكر فقط"
    assert evidence_item(ev(page_corrected=True))["verification"] == "page_corrected"
    assert evidence_item(ev(final_kind=None))["strength"] == "يثبت"  # Run before the judge


def test_build_practices():
    out = build_practices({"S1-P01-C1": "evidence_found"}, [ev(), ev(verified="none"), ev(verified="approx")])
    assert len(out) == 63 and [sum(p["g"] == g for p in out) for g in (0, 1, 2)] == [35, 15, 13]
    assert [p["code"] for p in out[:2]] == ["S1-P01", "S1-P02"]
    conds = [c for p in out for c in p["conds"]]
    assert len(conds) == 264 and all(p["total"] == len(p["conds"]) and p["dropped"] == 0 for p in out)
    c = conds[0]
    assert set(c) == {"code", "t", "m", "pts", "st", "ev", "v", "fi", "nf"}
    assert c["code"] == "S1-P01-C1" and c["st"] == "ok" and c["m"] == "d" and c["fi"] == []
    assert len(c["ev"]) == 2                                  # Unverified evidence is hidden
    assert sum(x["m"] == "f" for x in conds) == 116 and sum(x["m"] == "b" for x in conds) == 25
    assert all(x["nf"] == len(x["v"]) > 0 for x in conds)
    assert all(len(x["fi"]) == (0 if x["m"] == "d" else x["nf"]) for x in conds)


def test_log_is_sorted_and_described():
    t = lambda h: datetime(2026, 11, 29, h, 5, tzinfo=timezone.utc)  # noqa: E731
    f = {"name": "أ.pdf", "page_count": 2, "primary_category": "governance", "secondary_category": "financial",
         "needs_review": False, "uploaded_at": t(3)}
    g = {**f, "name": "ب.pdf", "primary_category": "other", "secondary_category": None, "needs_review": True,
         "uploaded_at": t(1)}
    run = {"finished_at": t(2), "total": 148, "found": 5, "partial": 20, "none": 123, "errors": 0}
    out = build_log([f, g], [run])
    assert [x["time"] for x in out] == ["2026-11-29 04:05", "2026-11-29 05:05", "2026-11-29 06:05"]  # Riyadh time
    assert out[0]["detail"] == "ب.pdf (2 صفحات) صُنّف: أخرى، يحتاج مراجعة بشرية"
    assert out[1]["event"] == "تقييم" and out[1]["detail"].startswith("148 شرط: مثبت 5")
    assert out[2] == {"time": "2026-11-29 06:05", "event": "رفع ملف", "detail": "أ.pdf (2 صفحات) صُنّف: حوكمة + مالي"}


# ---------------------------------------------------------------- endpoints (need the test database)
def test_dashboard_endpoints(client, make_evaluator):  # noqa: F811
    r = client.get("/api/evaluations/latest/dashboard")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "no_completed_evaluation"
    r = client.get(f"/api/evaluations/{UNKNOWN}/dashboard")
    assert r.status_code == 404 and r.json()["detail"]["code"] == "evaluation_not_found"

    e = make_evaluator(lambda code: found())
    app.dependency_overrides[get_evaluator] = lambda: e
    for f in client.get("/api/files").json():
        client.patch(f"/api/files/{f['id']}/classification", json={"primary_category": "governance"})
    codes = [c["code"] for c in conditions()][:1]
    run_id = e.start(codes=codes)
    assert client.get("/api/evaluations/latest/dashboard").status_code == 404   # Not finished yet
    e.process(run_id)

    d = client.get("/api/evaluations/latest/dashboard").json()
    assert set(d) == {"association", "run_id", "generated_at", "score", "counts", "documents", "practices", "log"}
    assert d["run_id"] == str(run_id) and len(d["practices"]) == 63 and d["counts"]["deskMet"] == 1
    c = d["practices"][0]["conds"][0]
    assert c["st"] == "ok" and c["ev"][0]["strength"] == "يثبت" and c["ev"][0]["quote"] == TEXT_A
    docs = {x["name"]: x for x in d["documents"].values()}
    assert docs["أ.docx"]["pages"] == [TEXT_A] and docs["ب.docx"]["pages"] == []
    assert [x["event"] for x in d["log"]] == ["رفع ملف", "رفع ملف", "تقييم"]
    other = client.get(f"/api/evaluations/{run_id}/dashboard").json()
    assert other["practices"] == d["practices"]
