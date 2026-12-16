"""Retrieval check: top 3 candidate pages for six requirements (no server needed).

First:  python -m scripts.build_index
Run from backend/:  python -m scripts.smoke_retrieve
"""
import sys

from app.guide.query_db import normalize
from app.retrieval import get_retriever
from app.scope import desk_requirements

chosen = []


def pick(standard: str, words: str) -> bool:
    """First desk requirement containing the phrase (not already chosen). If not in the requirement text, search its verification method and expected evidence."""
    for field in ("text", "query_text"):
        for r in desk_requirements(standard):
            if normalize(words) in normalize(r[field]) and r not in chosen:
                chosen.append(r)
                if field != "text":
                    print(f"({words}: مو في نص أي بند مكتبي في {standard}، أخذنا {r['code']} من طريقة التحقق أو الأدلة)")
                return True
    print(f"⚠️ ما فيه بند في {standard} فيه: {words}")
    return False


# The S3 guide uses موازنة instead of ميزانية for budget
pick("S3", "الميزانية") or pick("S3", "الموازنة")
pick("S1", "مجلس الإدارة")
pick("S1", "محضر")
pick("S1", "لائحة")
chosen += [r for r in desk_requirements("S3") if r["code"] in ("S3-M1.1", "S3-M1.2")]

retriever = get_retriever()
other = False
for r in chosen:
    print(f"\n{r['code']}: {r['text'][:100]}")
    found = retriever.candidates(r["code"])
    other = other or any(c["primary_category"] == "other" for c in found)
    if not found:
        print("   (ما فيه مرشحين)")
    for c in found[:3]:
        print(f"   {c['file_name']} | ص {c['page_number']} | {c['score']:.5f} | {c['found_by']} | {c['primary_category']}")

print("\nهل ظهر ملف تصنيفه other؟", "❌ نعم" if other else "✅ لا")
sys.exit(1 if other else 0)
