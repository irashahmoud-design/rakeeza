"""Judge benchmark cases: page text, a verbatim quote from it and the correct answer. Built from scripts/make_test_docs.py.

expected: satisfies | not_satisfies | either (excluded from accuracy)
"""
from app.scope import desk_requirements

from .make_test_docs import page_text

BYLAW = "TEST_لائحة_أساسية.docx"
ASSEMBLY = "TEST_محضر_جمعية_عمومية.docx"
WEAK = "TEST_محضر_ضعيف.docx"
ASSEMBLY_2026 = "TEST_محضر_جمعية_2026.docx"
BOARD_2026 = "TEST_محضر_مجلس_2026.docx"

DOC_TYPES = {BYLAW: "اللائحة الأساسية للجمعية", ASSEMBLY: "محضر اجتماع جمعية عمومية", WEAK: "محضر اجتماع مجلس الإدارة",
             ASSEMBLY_2026: "محضر اجتماع جمعية عمومية", BOARD_2026: "محضر اجتماع مجلس الإدارة"}


def _section(file: str, start: str, end: str) -> str:
    """From start up to end (a contiguous quote from the page text)."""
    t = page_text(file)
    i = t.index(start)
    return t[i : t.index(end, i)].strip()


def _line(file: str, start: str) -> str:
    return next(x for x in page_text(file).splitlines() if x.startswith(start))


# (id, requirement, file, quote, correct answer)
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
    # Valid evidence worded differently from the requirement
    ("i", "S1-P08-C1", ASSEMBLY_2026, _line(ASSEMBLY_2026, "التأمت"), "satisfies"),          # Synonyms for 'convened', and a date within 2026
    ("j", "S1-P08-C3", ASSEMBLY_2026, _line(ASSEMBLY_2026, "أقرّت"), "satisfies"),           # Budget synonyms (موازنة / ميزانية)
    ("k", "S1-P08-C2", ASSEMBLY_2026, _line(ASSEMBLY_2026, "تدارست"), "satisfies"),          # Auditor and reviewed synonyms
    ("l", "S1-P08-C4", ASSEMBLY_2026, _line(ASSEMBLY_2026, "استعرضت"), "satisfies"),        # The core of the requirement without repeating its words
    ("m", "S1-P11-C1", BOARD_2026, _line(BOARD_2026, "صادق مجلس"), "satisfies"),            # Approved and conflict-of-interest synonyms
    ("n", "S1-P11-C2", BOARD_2026, _line(BOARD_2026, "أقرّ مجلس"), "satisfies"),             # Whistleblowing synonyms
]


def get_cases() -> list[dict]:
    reqs = {r["code"]: r for r in desk_requirements()}
    return [
        {"id": i, "code": code, "requirement": reqs[code], "file": file, "doc_type": DOC_TYPES[file],
         "page_text": page_text(file), "quote": quote, "expected": expected}
        for i, code, file, quote, expected in _CASES
    ]
