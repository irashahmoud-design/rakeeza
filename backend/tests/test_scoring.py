import pytest

from app.scoring import compute_scores, group_earned, guide_structure, score_groups

ALL = [c for p in guide_structure()["practices"] for c in p["conditions"]]


def cond(code, seq, assessment="مكتبي", shared=0):
    return {"code": code, "seq": seq, "assessment": assessment, "score_shared": shared, "effective_score": 1.0}


def test_groups_split_on_shared():
    g = score_groups([cond("c", 3), cond("a", 1), cond("b", 2, shared=1)])
    assert [[c["code"] for c in x] for x in g] == [["a", "b"], ["c"]]


def test_guide_groups_have_equal_points():
    for p in guide_structure()["practices"]:
        for g in score_groups(p["conditions"]):
            assert g[0]["score_shared"] == 0 and len({c["effective_score"] for c in g}) == 1


def test_factors_come_from_the_guide():
    factors = {}
    for p in guide_structure()["practices"]:
        factors.setdefault(p["standard_code"], set()).add(round(p["factor"], 6))
    assert factors == {"S1": {0.4}, "S2": {0.2}, "S3": {0.2}}
    assert guide_structure()["metrics"] == {"S3": 20.0}


# ---------------------------------------------------------------- acceptance test
def test_acceptance_without_evidence():
    out = compute_scores({})
    s = out["score"]
    assert s["std"] == [
        {"w": 40.0, "earned": 0.0, "desk": 24.0, "both": 5.5, "field": 10.5},
        {"w": 20.0, "earned": 0.0, "desk": 16.2, "both": 0.6, "field": 3.2},
        {"w": 40.0, "earned": 0.0, "desk": 24.2, "both": 0.4, "field": 15.4},
    ]
    assert s["parts"] == {"desk": 64.4, "both": 6.5, "field": 29.1}
    assert round(sum(s["parts"].values()), 1) == 100.0
    assert s["earned"] == 0 and s["metrics"] == {"status": "pending", "max": 20.0}
    assert out["counts"] == {"deskMet": 0, "deskTotal": 148, "field": 141,
                             "std": [{"met": 0, "total": 99}, {"met": 0, "total": 26}, {"met": 0, "total": 23}]}


def test_earned_never_exceeds_desk():
    out = compute_scores({c["code"]: "evidence_found" for c in ALL if c["assessment"] != "ميداني"})
    s = out["score"]
    for x in s["std"]:
        assert 0 < x["earned"] <= x["desk"]
    assert s["earned"] <= s["parts"]["desk"] - 20.0 + 0.05   # Financial indicators are not scored yet
    assert out["counts"]["deskMet"] == 148


def test_partial_and_no_evidence_earn_nothing():
    for status in ("partial", "no_evidence", "error"):
        out = compute_scores({c["code"]: status for c in ALL})
        assert out["score"]["earned"] == 0 and out["counts"]["deskMet"] == 0


def test_s1_p07_shared_group_earns_once():
    # C1 is desk, C2 and C3 are field, and they share a 2.0 cell: earns 2.0 × 0.4 once
    out = compute_scores({"S1-P07-C1": "evidence_found"})
    assert out["score"]["earned"] == 0.8 and out["score"]["std"][0]["earned"] == 0.8
    assert out["counts"]["deskMet"] == 1 and out["counts"]["std"][0] == {"met": 1, "total": 99}
    field = compute_scores({"S1-P07-C1": "evidence_found", "S1-P07-C2": "evidence_found", "S1-P07-C3": "evidence_found"})
    assert field["score"]["earned"] == 0.8


def test_group_needs_all_desk_rows():
    g = [cond("a", 1), cond("b", 2, shared=1), cond("c", 3, "ميداني", 1), cond("d", 4, "مكتبي+ميداني", 1)]
    assert not group_earned(g, {"a": "evidence_found"})
    assert not group_earned(g, {"a": "evidence_found", "b": "partial"})
    assert group_earned(g, {"a": "evidence_found", "b": "evidence_found"})


@pytest.mark.parametrize("first", ["ميداني", "مكتبي+ميداني"])
def test_group_led_by_field_or_both_waits(first):
    assert not group_earned([cond("a", 1, first), cond("b", 2, shared=1)], {"a": "evidence_found", "b": "evidence_found"})
