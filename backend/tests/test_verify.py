from app.evaluate import _safe_error, check_evidence
from app.verify import canon, derive_status, verify_quote

PAGE = "قرر المجلس الموافقة على الميزانية التقديرية لعام ٢٠٢٥ بمبلغ ١٬٢٥٠٬٠٠٠ ريال وتكليف الإدارة التنفيذية بالمتابعة."


def ev(kind="proves", verified="exact", **extra):
    return {"kind": kind, "verified": verified, **extra}


# ---------------------------------------------------------------- canon
def test_canon_reversed_lam_alef():
    assert canon("الأعضاء لا يقل") == canon("األعضاء ال يقل")
    assert canon("صلاحيات") == canon("صالحيات")


def test_canon_digits_and_thousands_separator():
    assert canon("١٬٢٥٠٬٠٠٠") == canon("1,250,000") == canon("۱٬۲۵۰٬۰۰۰") == canon("1250000")


def test_canon_tashkeel_direction_marks_and_spaces():
    assert canon("عُقِدَ  الاجتماعُ") == canon("عقد\nالاجتماع")
    assert canon("‏مجلس‫ ⁦الإدارة⁩﻿؜") == canon("مجلس الادارة")
    assert " " not in canon("أ ب ج") and canon("") == "" and canon(None) == ""


# ---------------------------------------------------------------- verify_quote
def test_exact():
    assert verify_quote("الموافقة على الميزانية التقديرية", PAGE) == ("exact", 100)


def test_exact_with_different_digits_tashkeel_and_marks():
    assert verify_quote("لعام 2025 بمبلغ 1,250,000 ريال", PAGE) == ("exact", 100)
    assert verify_quote("‏المُوافَقة على الميزانيّة", PAGE)[0] == "exact"


def test_exact_with_reversed_lam_alef_in_page():
    assert verify_quote("لا يقل عدد الأعضاء عن خمسة", "ويجب أن ال يقل عدد األعضاء عن خمسة أعضاء")[0] == "exact"


def test_approx():
    level, score = verify_quote("الموافقه على الميزانيه التقديريه لعام 2025 بمبلع 1,250,000 ريال", PAGE)
    assert level == "approx" and 88 <= score < 100


def test_approx_needs_all_numbers():
    quote = "الموافقه على الميزانيه التقديريه لعام 2025 بمبلع {} ريال"
    level, score = verify_quote(quote.format("1,350,000"), PAGE)
    assert level == "none" and score >= 88                       # Similar but a different number
    assert verify_quote(quote.format("١٬٢٥٠٬٠٠٠"), PAGE)[0] == "approx"   # Same numbers in Arabic-Indic digits


def test_none():
    level, score = verify_quote("تم تعيين مراجع حسابات خارجي مستقل للجمعية", PAGE)
    assert level == "none" and score < 88


def test_short_quote_is_never_accepted():
    assert verify_quote("ريال", PAGE) == ("none", 0)
    assert verify_quote("...", PAGE) == ("none", 0)


def test_short_or_empty_page_does_not_match_long_quote():
    assert verify_quote("الموافقة على الميزانية التقديرية لعام 2025", "الميزانية")[0] == "none"
    assert verify_quote("الموافقة على الميزانية", "")[0] == "none"


# ---------------------------------------------------------------- derive_status
def test_found_with_verified_proves():
    assert derive_status("found", [ev()]) == ("evidence_found", None)
    assert derive_status("found", [ev("mentions"), ev("proves", "approx")]) == ("evidence_found", None)


def test_found_without_verified_proves_is_partial():
    assert derive_status("found", [ev("mentions")]) == ("partial", None)
    assert derive_status("found", [ev("proves", "none"), ev("mentions", "exact")]) == ("partial", None)


def test_final_kind_wins_over_kind():
    assert derive_status("found", [ev(final_kind="proves")]) == ("evidence_found", None)
    assert derive_status("found", [ev(final_kind="mentions")]) == ("partial", "downgraded_by_judge")
    assert derive_status("found", [ev(final_kind="mentions"), ev(final_kind="proves")]) == ("evidence_found", None)


def test_downgrade_note_only_when_judge_is_the_reason():
    assert derive_status("found", [ev("mentions", final_kind="mentions")]) == ("partial", None)
    assert derive_status("partial", [ev(final_kind="mentions")]) == ("partial", None)
    assert derive_status("not_found", [ev(final_kind="proves")]) == ("no_evidence", None)
    # Unverified 'proves' evidence, so the reason is not the judge
    out = derive_status("found", [ev(verified="none", final_kind="mentions"), ev("mentions", final_kind="mentions")])
    assert out == ("partial", None)
    assert derive_status("found", [ev(verified="none", final_kind="mentions")]) == ("no_evidence", "quotes_unverified")


def test_judge_overrides_extractor_partial():
    note = "extractor_partial_overridden_by_judge"
    assert derive_status("partial", [ev(final_kind="proves")]) == ("evidence_found", note)
    assert derive_status("partial", [ev("mentions", final_kind="mentions"), ev(verified="approx", final_kind="proves")]) == \
        ("evidence_found", note)


def test_override_needs_verified_evidence_accepted_by_judge():
    assert derive_status("partial", [ev(final_kind="mentions")]) == ("partial", None)          # Downgraded by the judge
    assert derive_status("partial", [ev("mentions", final_kind="mentions")]) == ("partial", None)
    assert derive_status("partial", [ev()]) == ("partial", None)                                # Not sent to the judge
    assert derive_status("partial", [ev(verified="none", final_kind="proves")]) == ("no_evidence", "quotes_unverified")
    assert derive_status("not_found", [ev(final_kind="proves")]) == ("no_evidence", None)
    assert derive_status("found", [ev(final_kind="proves")]) == ("evidence_found", None)        # No flag


def test_partial_verdict():
    assert derive_status("partial", [ev("proves")]) == ("partial", None)
    assert derive_status("partial", [ev("mentions", "approx")]) == ("partial", None)


def test_unverified_quotes():
    assert derive_status("found", [ev("proves", "none")]) == ("no_evidence", "quotes_unverified")
    assert derive_status("partial", [ev("mentions", "none")]) == ("no_evidence", "quotes_unverified")


def test_no_evidence_and_not_found():
    assert derive_status("found", []) == ("no_evidence", None)
    assert derive_status("not_found", []) == ("no_evidence", None)
    assert derive_status("not_found", [ev()]) == ("no_evidence", None)
    assert derive_status("not_found", [ev(verified="none")]) == ("no_evidence", "quotes_unverified")


# ---------------------------------------------------------------- linking evidence to its page
def item(ref, quote):
    return {"page_ref": ref, "quote": quote, "kind": "proves", "why": "سبب"}


PAGES = [{"file_id": "f1", "page_number": 1, "text": "نص مختلف تماماً عن الموضوع المطلوب"},
         {"file_id": "f2", "page_number": 7, "text": PAGE}]
QUOTE = "الموافقة على الميزانية التقديرية"


def test_check_evidence_right_page():
    e = check_evidence([item("P2", QUOTE)], PAGES)[0]
    assert (e["file_id"], e["page_number"], e["verified"], e["page_corrected"]) == ("f2", 7, "exact", False)


def test_check_evidence_corrects_page():
    e = check_evidence([item("P1", QUOTE)], PAGES)[0]
    assert (e["file_id"], e["page_number"], e["verified"], e["page_corrected"]) == ("f2", 7, "exact", True)


def test_check_evidence_unknown_reference():
    for ref in ("P9", "P0", "صفحة", ""):
        e = check_evidence([item(ref, QUOTE)], PAGES)[0]
        assert e["verified"] == "none" and e["file_id"] is None and e["page_corrected"] is False


def test_check_evidence_cuts_long_quotes():
    text = " ".join(f"كلمة{i}" for i in range(200))
    e = check_evidence([item("P1", text)], [{"file_id": "f", "page_number": 1, "text": text[:620]}])[0]
    assert e["quote"] == text[:600] and e["verified"] == "exact"


def test_check_evidence_keeps_unverified_and_first_three():
    out = check_evidence([item("P1", "اقتباس غير موجود في أي صفحة أبداً")] * 5, PAGES)
    assert len(out) == 3 and all(e["verified"] == "none" and e["file_id"] == "f1" for e in out)


def test_safe_error_hides_secrets():
    text = _safe_error(RuntimeError("key sk-abc123 at postgresql://u:p@db.x.supabase.co user postgres.abcdef"))
    assert "abc123" not in text and "u:p" not in text and "supabase" not in text and "abcdef" not in text
