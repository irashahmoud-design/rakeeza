"""What must be proven from the guide, and where to look for each standard's evidence.

Results are cached (the guide is fixed), so do not mutate the returned lists and dicts.
"""
from functools import lru_cache

from .guide import query_db as GUIDE

DESK = ("مكتبي", "مكتبي+ميداني")
DESK_AND_FIELD = "مكتبي+ميداني"
FIELD_ONLY = "ميداني"
PRIMARY_BOOST = 0.003


def _item(r: dict) -> dict:
    parts = (r["text"], r["how_to_verify"], r["expected_evidence"], r["domain"])
    return {
        "code": r["code"],
        "requirement_type": r["requirement_type"],
        "standard_code": r["standard_code"],
        "text": r["text"],
        "assessment": r["assessment"],
        "field_too": r["assessment"] == DESK_AND_FIELD,
        "domain": r["domain"],
        "indicator_name": r["indicator_name"],
        "how_to_verify": r["how_to_verify"],
        "expected_evidence": r["expected_evidence"],
        "satisfied_when": r["satisfied_when"],
        "query_text": "\n".join(p for p in parts if p),
    }


@lru_cache
def desk_requirements(standard: str | None = None) -> list[dict]:
    """Requirements assessed from documents (evidence is searched in the files)."""
    return [_item(r) for r in GUIDE.list_requirements(standard) if r["assessment"] in DESK]


@lru_cache
def field_requirements(standard: str | None = None) -> list[dict]:
    """Field-only requirements (no evidence in the files)."""
    return [_item(r) for r in GUIDE.list_requirements(standard) if r["assessment"] == FIELD_ONLY]


def field_only_count(standard: str | None = None) -> int:
    return len(field_requirements(standard))


@lru_cache
def scope_roles(standard: str) -> dict[str, str]:
    """e.g. {"governance": "primary", "financial": "secondary"}"""
    s = GUIDE.scope_for(standard)
    return {**{c: "secondary" for c in s["secondary"]}, **{c: "primary" for c in s["primary"]}}


def eligible_categories(standard: str) -> list[str]:
    """A file is eligible for a standard if its primary or secondary class is in this list. other never is."""
    return [c for c in scope_roles(standard) if c != "other"]


def source_boost(standard: str, file_primary_category: str | None) -> float:
    """Small boost for the standard's primary source files."""
    return PRIMARY_BOOST if scope_roles(standard).get(file_primary_category) == "primary" else 0.0
