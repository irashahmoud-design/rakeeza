"""الخطوة 7: التحقق أن الاقتباس موجود فعلاً في الصفحة. دوال نقية بدون قاعدة ولا OpenAI."""
import re

from rapidfuzz import fuzz

from .guide.query_db import normalize
from .textnorm import light

MIN_QUOTE_CHARS = 8
APPROX_SCORE = 88


def canon(text: str) -> str:
    """صيغة موحدة للمقارنة فقط: بدون تشكيل ولا ترقيم ولا مسافات، والأرقام غربية."""
    t = normalize(light(text))          # light: NFKC + حذف رموز الاتجاه + أرقام غربية
    t = t.replace("لا", "ال")           # نصوص PDF أحياناً تعكس لام-ألف
    return re.sub(r"\s+", "", t)


def verify_quote(quote: str, page_text: str) -> tuple[str, float]:
    """(exact | approx | none، الدرجة من 100)"""
    q, page = canon(quote), canon(page_text)
    if len(q) < MIN_QUOTE_CHARS:
        return "none", 0.0
    if q in page:
        return "exact", 100.0
    # partial_ratio يدوّر الأقصر داخل الأطول. لو الصفحة أقصر من الاقتباس نقارن النصين كاملين،
    # وإلا صفحة فيها كلمتين تطلع مطابقة 100 لاقتباس طويل.
    score = float(fuzz.partial_ratio(q, page) if len(page) >= len(q) else fuzz.ratio(q, page))
    return ("approx" if score >= APPROX_SCORE else "none"), score


def derive_status(verdict: str, evidence: list[dict]) -> tuple[str, str | None]:
    """(status، note). نثق فقط بالأدلة اللي تحقق منها بايثون."""
    verified = [e for e in evidence if e["verified"] in ("exact", "approx")]
    note = "quotes_unverified" if evidence and not verified else None
    if verdict == "not_found" or not verified:
        return "no_evidence", note
    if verdict == "found" and any(e["kind"] == "proves" for e in verified):
        return "evidence_found", note
    return "partial", note
