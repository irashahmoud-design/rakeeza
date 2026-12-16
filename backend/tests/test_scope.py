import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.retrieval import get_retriever
from app.scope import (
    desk_requirements,
    eligible_categories,
    field_only_count,
    field_requirements,
    scope_roles,
    source_boost,
)


def test_counts():
    reqs = desk_requirements()
    assert len(reqs) == 159
    assert sum(r["requirement_type"] == "condition" for r in reqs) == 148
    assert sum(r["requirement_type"] == "metric" for r in reqs) == 11
    assert field_only_count() == 116
    assert len({r["code"] for r in reqs}) == 159


def test_counts_per_standard_add_up():
    assert sum(len(desk_requirements(s)) for s in ("S1", "S2", "S3")) == 159
    assert sum(field_only_count(s) for s in ("S1", "S2", "S3")) == 116
    assert all(r["standard_code"] == "S3" for r in desk_requirements("S3"))


def test_field_too():
    reqs = desk_requirements()
    assert {r["assessment"] for r in reqs} == {"مكتبي", "مكتبي+ميداني"}
    assert all(r["field_too"] == (r["assessment"] == "مكتبي+ميداني") for r in reqs)
    assert sum(r["field_too"] for r in reqs) == 25
    assert not any(r["field_too"] for r in field_requirements())


def test_query_text_order():
    r = next(r for r in desk_requirements() if all((r["how_to_verify"], r["expected_evidence"], r["domain"])))
    assert r["query_text"] == "\n".join([r["text"], r["how_to_verify"], r["expected_evidence"], r["domain"]])
    assert all(r["query_text"].startswith(r["text"]) for r in desk_requirements())


def test_scope_roles():
    for s in ("S1", "S2"):
        assert scope_roles(s) == {"governance": "primary", "financial": "secondary"}
    assert scope_roles("S3") == {"financial": "primary", "governance": "secondary"}


def test_eligible_categories_never_include_other():
    for s in ("S1", "S2", "S3"):
        assert set(eligible_categories(s)) == {"governance", "financial"}


def test_source_boost():
    assert source_boost("S1", "governance") == 0.003 and source_boost("S1", "financial") == 0
    assert source_boost("S3", "financial") == 0.003 and source_boost("S3", "governance") == 0
    assert source_boost("S1", "other") == 0 and source_boost("S1", None) == 0


def test_unknown_standard():
    with pytest.raises(ValueError):
        desk_requirements("S9")


# ---------------------------------------------------------------- requirement endpoints (no database)
def test_requirements_endpoint():
    api = TestClient(app)
    assert len(api.get("/api/requirements").json()) == 159
    s3 = api.get("/api/requirements?standard=S3").json()
    assert len(s3) == len(desk_requirements("S3"))
    assert set(s3[0]) == {"code", "requirement_type", "standard_code", "text", "assessment", "field_too", "domain",
                          "indicator_name"}
    assert len(api.get("/api/requirements?include_field=true").json()) == 159 + 116
    assert len(api.get("/api/requirements").json()) == 159  # The cached list is unchanged
    assert api.get("/api/requirements?standard=S9").status_code == 422


def test_candidates_endpoint_unknown_code_and_k_limits():
    class Fake:
        def candidates(self, code, k):
            raise KeyError(code)

    app.dependency_overrides[get_retriever] = lambda: Fake()
    try:
        api = TestClient(app)
        r = api.get("/api/requirements/S9-XX/candidates")
        assert r.status_code == 404 and r.json()["detail"]["code"] == "requirement_not_found"
        assert api.get("/api/requirements/S1-P01-C1/candidates?k=0").status_code == 422
    finally:
        app.dependency_overrides.clear()
