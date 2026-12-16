"""Arabic text normalization for search. Pure functions, no database.

A simple approximation for search only, not for quote verification (see app/verify.py).
"""
import re
import unicodedata

from .guide.query_db import normalize

# Postgres tsvector is limited to 1 MB, so a huge Excel sheet could fail to save. Search text is truncated at this size.
MAX_NORM_CHARS = 200_000

# Direction marks and invisible characters
_INVISIBLE = re.compile("[​-‏‪-‮⁦-⁩؜﻿]")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")
_PREFIXES = ("وال", "بال", "كال", "فال", "لل", "ال")


def light(text: str) -> str:
    """Light normalization (for embeddings): unifies letter and digit forms and removes direction marks."""
    t = unicodedata.normalize("NFKC", text or "")
    return _INVISIBLE.sub("", t).translate(_DIGITS)


def _strip_prefix(word: str) -> str:
    for p in _PREFIXES:
        if word.startswith(p) and len(word) - len(p) >= 3:
            return word[len(p):]
    return word


def search_text(text: str) -> str:
    """Search text: no diacritics, unified hamza and taa marbuta forms, and no definite article or attached prefixes."""
    return " ".join(_strip_prefix(w) for w in normalize(light(text)).split())


_STOP_WORDS = """
هل في من على الى عن التي الذي الذين هذا هذه ذلك تلك او أن إن ان كان كانت قد لا ما مع تم يتم كل بين حتى وفق وفقا حسب
و ثم أي اذا عند بعد قبل لدى ضمن خلال هو هي وهو وهي يكون تكون به بها فيه فيها له لها منها منه عليه عليها يوجد توجد
"""
STOP_WORDS = frozenset(search_text(w) for w in _STOP_WORDS.split())


# Synonyms for full-text search only: if a word of the requirement is in a group, the rest of the group is searched too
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
MAX_TOKENS = 30   # Original words plus synonyms


def query_tokens(text: str, limit: int = 25) -> list[str]:
    """Search terms in order of first appearance, without duplicates, stop words or words under two letters.
    limit applies to the original words, then synonyms are added, up to 30 in total.
    """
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
