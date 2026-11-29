"""الخطوة 7: التحقق أن الاقتباس موجود فعلاً في الصفحة. دوال نقية بدون قاعدة ولا OpenAI."""
import re
from functools import lru_cache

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
    if score < APPROX_SCORE:
        return "none", score
    # المطابقة التقريبية ما تتجاوز فرق رقم: كل أرقام الاقتباس لازم تكون في الصفحة
    page_numbers = set(re.findall(r"\d+", light(page_text)))
    if any(n not in page_numbers for n in re.findall(r"\d+", light(quote))):
        return "none", score
    return "approx", score


@lru_cache(maxsize=4096)
def _canon_char(ch: str) -> str:
    """حرف واحد بعد التطبيع: '' لو ينحذف (تشكيل)، ' ' لو فاصل أو ترقيم."""
    return normalize("x" + light(ch) + "x")[1:-1]


def canon_map(text: str) -> tuple[str, list[int]]:
    """(canon النص، ومكان كل حرف منه في النص الأصلي)."""
    chars, index = [], []
    for i, ch in enumerate(text or ""):
        for c in _canon_char(ch):
            chars.append(c)
            index.append(i)
    joined = "".join(chars).replace("لا", "ال")   # نفس طول النص، فالأماكن ما تتغير
    keep = [k for k, c in enumerate(joined) if not c.isspace()]
    return "".join(joined[k] for k in keep), [index[k] for k in keep]


def locate_quote(quote: str, page_text: str, mapped: tuple[str, list[int]] | None = None) -> str | None:
    """المقطع الحرفي من الصفحة اللي يقابل الاقتباس (عشان الشاشة تظلّله)، أو None لو ما لقيناه."""
    if quote and quote in page_text:
        return quote
    q = canon(quote)
    page, index = mapped or canon_map(page_text)
    if len(q) < MIN_QUOTE_CHARS or not page:
        return None
    at, end = page.find(q), 0
    if at >= 0:
        end = at + len(q)
    else:
        a = fuzz.partial_ratio_alignment(q, page, score_cutoff=APPROX_SCORE)
        if a is None or len(page) < len(q):
            return None
        at, end = a.dest_start, a.dest_end
    if end <= at:
        return None
    start, stop = index[at], index[end - 1] + 1
    while stop < len(page_text) and _canon_char(page_text[stop]) == "":   # التشكيل اللي بعد آخر حرف
        stop += 1
    if stop < len(page_text) and page_text[stop] in ".،؛:؟!)" and quote.rstrip().endswith(page_text[stop]):
        stop += 1
    return page_text[start:stop]


def derive_status(verdict: str, evidence: list[dict]) -> tuple[str, str | None]:
    """(status، note). نثق فقط بالأدلة اللي تحقق منها بايثون، ونوعها بعد القاضي (final_kind) إن وُجد."""
    verified = [e for e in evidence if e["verified"] in ("exact", "approx")]
    note = "quotes_unverified" if evidence and not verified else None
    if verdict == "not_found" or not verified:
        return "no_evidence", note
    if verdict == "found":
        if any((e.get("final_kind") or e["kind"]) == "proves" for e in verified):
            return "evidence_found", note
        if any(e["kind"] == "proves" for e in verified):   # كان يثبت ونزّله القاضي
            note = "downgraded_by_judge"
    elif verdict == "partial" and any(e.get("final_kind") == "proves" for e in verified):
        # القاضي قبل دليلاً متحققاً منه (final_kind=proves ما يصير إلا بـsatisfies)، فحكمه أدق من الحكم العام للمستخرج
        return "evidence_found", "extractor_partial_overridden_by_judge"
    return "partial", note
