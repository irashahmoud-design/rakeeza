from app.evaluate import MAX_QUOTE_CHARS
from app.verify import verify_quote
from scripts.judge_bench import (
    MAX_COST,
    PRICES,
    by_expected,
    estimate_cost,
    is_correct,
    model_cost,
    recommend,
    summarize,
    total_cost,
)
from scripts.judge_cases import get_cases


def row(expected, decisions, **over):
    return {"expected": expected, "decisions": decisions, "seconds": [1.0] * len(decisions), "input_tokens": 10,
            "output_tokens": 2, **over}


# ---------------------------------------------------------------- cases
def test_case_quotes_are_in_their_pages():
    cases = get_cases()
    assert len(cases) == 15 and len({c["id"] for c in cases}) == 15
    for c in cases:
        assert c["quote"] in c["page_text"], c["id"]
        assert verify_quote(c["quote"], c["page_text"]) == ("exact", 100)
        assert 20 <= len(c["quote"]) <= MAX_QUOTE_CHARS
        assert c["requirement"]["code"] == c["code"]
        assert c["page_text"].startswith("وثيقة تجريبية لاختبار النظام، ليست حقيقية")


def test_case_quotes_fit_their_scenario():
    cases = {c["id"]: c for c in get_cases()}
    assert "6. تنفيذ قرارات الجمعية العمومية" in cases["a"]["quote"]       # All specialties
    for word in ("رئيساً ونائباً للرئيس ومشرفاً مالياً", "يختص نائب الرئيس", "يختص المشرف المالي"):
        assert word in cases["b1"]["quote"]
    assert "1445/03/15هـ" in cases["c"]["quote"] and "إقرار الميزانية" in cases["d"]["quote"]
    assert "العادية" in cases["f"]["quote"] and "غير العادية" not in cases["f"]["quote"]
    assert "وكُلّف الأمين العام بإعدادها" in cases["g"]["quote"] and cases["h"]["quote"] == "حضر الاجتماع المشرف المالي"
    assert [c["expected"] for c in cases.values()] == ["satisfies"] * 3 + ["either"] + ["not_satisfies"] * 5 + ["satisfies"] * 6


def test_new_cases_use_different_wording():
    cases = {c["id"]: c for c in get_cases()}
    for i, quote_word, condition_word in (("i", "التأمت", "اجتمعت"), ("j", "الموازنة", "الميزانية"), ("k", "مدقق", "مراجع"),
                                          ("l", "استعرضت", "ناقشت"), ("m", "تضارب", "لتعارض"), ("n", "التبليغ", "للإبلاغ")):
        c = cases[i]
        assert quote_word in c["quote"] and condition_word in c["requirement"]["text"] and condition_word not in c["quote"]
    assert "2026/03/15" in cases["i"]["quote"]


# ---------------------------------------------------------------- accounting
def test_by_expected_and_leaks():
    rows = [row("satisfies", ["satisfies", "partial"], case="a"), row("not_satisfies", ["partial", "satisfies"], case="d"),
            row("not_satisfies", ["error", "partial"], case="e"), row("either", ["satisfies"], case="c")]
    out = by_expected(rows)
    assert out["satisfies"] == [1, 2] and out["not_satisfies"] == [2, 4]
    assert [r["case"] for r in out["leaked"]] == ["d"] and [r["case"] for r in out["failed"]] == ["a", "e"]


def test_recommend_rule():
    good = [row("satisfies", ["satisfies"] * 3), row("not_satisfies", ["partial"] * 3)]
    weak = [row("satisfies", ["satisfies", "partial", "partial"]), row("not_satisfies", ["partial"] * 3)]
    leak = [row("satisfies", ["satisfies"] * 3), row("not_satisfies", ["partial", "partial", "satisfies"])]
    error = [row("satisfies", ["satisfies"] * 3), row("not_satisfies", ["partial", "partial", "error"])]
    assert recommend(weak, good) and recommend(good, good)
    assert not recommend(good, weak) and not recommend(weak, leak) and not recommend(weak, error)


def test_is_correct():
    assert is_correct("satisfies", "satisfies") and not is_correct("partial", "satisfies")
    assert is_correct("partial", "not_satisfies") and is_correct("does_not_satisfy", "not_satisfies")
    assert not is_correct("satisfies", "not_satisfies")
    assert not is_correct("error", "satisfies") and not is_correct("error", "not_satisfies")


def test_accuracy_ignores_either():
    s = summarize([row("satisfies", ["satisfies", "partial"]), row("not_satisfies", ["partial", "partial"]),
                   row("either", ["satisfies", "partial"])])
    assert (s["correct"], s["scored"], s["accuracy"]) == (3, 4, 0.75)
    assert s["seconds"] == 1.0 and s["input_tokens"] == 30 and s["output_tokens"] == 6


def test_instability_and_flips():
    s = summarize([row("satisfies", ["satisfies"] * 5), row("not_satisfies", ["partial", "does_not_satisfy"]),
                   row("either", ["satisfies", "partial"]), row("not_satisfies", ["error", "partial"])])
    assert s["unstable"] == 3 and s["flips"] == 1 and s["errors"] == 1


def test_cost_estimate():
    assert PRICES == {"gpt-5.4": (2.5, 15.0), "gpt-5.4-mini": (0.75, 4.5), "gpt-4.1": (2.0, 8.0), "gpt-4.1-mini": (0.4, 1.6)}
    assert MAX_COST == 1.5
    assert estimate_cost("gpt-4.1", 1_000_000, 500_000) == 6.0
    assert estimate_cost("gpt-5.5", 10, 10) is None          # No known price, so it does not run
    data = {"a": {"model": "gpt-4.1-mini", "rows": [row("either", [], input_tokens=1_000_000, output_tokens=0)]},
            "b": {"model": "gpt-5.5", "rows": [row("either", [])]}}
    assert model_cost(data["a"]) == 0.4 and model_cost(data["b"]) is None and total_cost(data) == 0.4


def test_empty():
    assert summarize([])["accuracy"] == 0.0
