"""حالات قياس القاضي: نص صفحة واقتباس حرفي منها والجواب الصحيح. من نصوص scripts/make_test_docs.py.

expected: satisfies | not_satisfies | either (ما تدخل في الدقة)
"""
from app.scope import desk_requirements

from .make_test_docs import page_text

BYLAW = "TEST_لائحة_أساسية.docx"
ASSEMBLY = "TEST_محضر_جمعية_عمومية.docx"
WEAK = "TEST_محضر_ضعيف.docx"

DOC_TYPES = {BYLAW: "اللائحة الأساسية للجمعية", ASSEMBLY: "محضر اجتماع جمعية عمومية", WEAK: "محضر اجتماع مجلس الإدارة"}


def _section(file: str, start: str, end: str) -> str:
    """من أول start لين قبل end (اقتباس متصل من نص الصفحة)."""
    t = page_text(file)
    i = t.index(start)
    return t[i : t.index(end, i)].strip()


def _line(file: str, start: str) -> str:
    return next(x for x in page_text(file).splitlines() if x.startswith(start))


# (المعرّف، البند، الملف، الاقتباس، الجواب الصحيح)
_CASES = [
    ("a", "S1-P02-C1", BYLAW, _section(BYLAW, "المادة الثالثة", "المادة الرابعة"), "satisfies"),
    ("b1", "S1-P02-C2", BYLAW, _section(BYLAW, "المادة الرابعة", "المادة الخامسة"), "satisfies"),
    ("b2", "S1-P02-C3", BYLAW, _line(BYLAW, "4. يختص المشرف المالي"), "satisfies"),
    ("c", "S1-P01-C1", BYLAW, _line(BYLAW, "اعتُمدت هذه اللائحة"), "either"),
    ("d", "S1-P08-C3", ASSEMBLY, _line(ASSEMBLY, "قررت الجمعية العمومية"), "not_satisfies"),
    ("e", "S1-P08-C1", ASSEMBLY, _line(ASSEMBLY, "عُقد اجتماع الجمعية"), "not_satisfies"),
    ("f", "S1-P07-C1", ASSEMBLY, _line(ASSEMBLY, "عُقد اجتماع الجمعية"), "not_satisfies"),
    ("g", "S3-P07-C1", WEAK, _line(WEAK, "نوقش موضوع"), "not_satisfies"),
    ("h", "S1-P16-C7", WEAK, _line(WEAK, "حضر الاجتماع"), "not_satisfies"),
]


def get_cases() -> list[dict]:
    reqs = {r["code"]: r for r in desk_requirements()}
    return [
        {"id": i, "code": code, "requirement": reqs[code], "file": file, "doc_type": DOC_TYPES[file],
         "page_text": page_text(file), "quote": quote, "expected": expected}
        for i, code, file, quote, expected in _CASES
    ]
