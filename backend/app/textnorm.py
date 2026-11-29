"""تطبيع النص العربي للبحث. دوال نقية بدون قاعدة.

هذا تقريب بسيط للبحث فقط، مو للتحقق من الاقتباسات (هذاك في الخطوة 7).
"""
import re
import unicodedata

from .guide.query_db import normalize

# tsvector في Postgres حده 1 ميجا، فورقة Excel ضخمة ممكن تفشّل الحفظ. نقص نص البحث عند هذا الحد.
MAX_NORM_CHARS = 200_000

# رموز الاتجاه والعلامات غير المرئية
_INVISIBLE = re.compile("[​-‏‪-‮⁦-⁩؜﻿]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")


def light(text: str) -> str:
    """تطبيع خفيف (للـembeddings): يوحّد أشكال الحروف والأرقام ويحذف رموز الاتجاه."""
    t = unicodedata.normalize("NFKC", text or "")
    return _INVISIBLE.sub("", t).translate(_DIGITS)


def _strip_prefix(word: str) -> str:
    for p in _PREFIXES:
        if word.startswith(p) and len(word) - len(p) >= 3:
            return word[len(p):]
    return word


def search_text(text: str) -> str:
    """نص البحث: بدون تشكيل، وهمزات وتاء مربوطة موحدة، وبدون (ال) وأخواتها."""
    return " ".join(_strip_prefix(w) for w in normalize(light(text)).split())


_STOP_WORDS = """
هل في من على الى عن التي الذي الذين هذا هذه ذلك تلك او أن إن ان كان كانت قد لا ما مع تم يتم كل بين حتى وفق وفقا حسب
و ثم أي اذا عند بعد قبل لدى ضمن خلال هو هي وهو وهي يكون تكون به بها فيه فيها له لها منها منه عليه عليها يوجد توجد
"""
STOP_WORDS = frozenset(search_text(w) for w in _STOP_WORDS.split())


# مرادفات للبحث النصي فقط: لو كلمة من البند في مجموعة نبحث عن باقي كلماتها معها
SYNONYM_GROUPS = [
    [search_text(w) for w in group]
    for group in (
        ("ميزانية", "موازنة"),
        ("مدقق", "مراجع", "محاسب"),
        ("قوائم", "بيانات"),
        ("لائحة", "نظام"),
        ("عمومية", "جمعية"),
    )
]
MAX_TOKENS = 30   # الكلمات الأصلية مع المرادفات


def query_tokens(text: str, limit: int = 25) -> list[str]:
    """كلمات البحث بترتيب أول ظهور، بدون تكرار ولا كلمات شائعة ولا كلمات أقل من حرفين.
    limit للكلمات الأصلية، وبعدها المرادفات، والمجموع حتى 30."""
    out: dict[str, None] = {}
    for w in search_text(text).split():
        if len(w) >= 2 and w not in STOP_WORDS:
            out.setdefault(w)
            if len(out) >= limit:
                break
    for w in list(out):
        for group in SYNONYM_GROUPS:
            if w in group:
                for other in group:
                    out.setdefault(other)
    return list(out)[:MAX_TOKENS]
