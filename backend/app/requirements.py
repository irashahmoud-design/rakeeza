"""نقاط البنود المطلوب إثباتها، والصفحات المرشحة لكل بند."""
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from .retrieval import get_retriever
from .scope import desk_requirements, field_requirements

router = APIRouter(prefix="/api/requirements", tags=["requirements"])


class RequirementOut(BaseModel):
    code: str
    requirement_type: str
    standard_code: str
    text: str
    assessment: str
    field_too: bool
    domain: str | None
    indicator_name: str | None


class CandidateOut(BaseModel):
    page_id: int
    file_id: UUID
    file_name: str
    page_number: int
    label: str | None
    primary_category: str | None
    score: float
    found_by: Literal["fts", "vec", "both"]
    fts_rank: int | None
    vec_rank: int | None
    text: str


@router.get("", response_model=list[RequirementOut])
def list_requirements(standard: Literal["S1", "S2", "S3"] | None = None, include_field: bool = False):
    """البنود المكتبية. مع include_field=true تنضاف البنود الميدانية فقط."""
    items = list(desk_requirements(standard))
    if include_field:
        items += field_requirements(standard)
    return items


@router.get("/{code}/candidates", response_model=list[CandidateOut])
def get_candidates(code: str, k: int = Query(8, ge=1, le=30), retriever=Depends(get_retriever)):
    try:
        return retriever.candidates(code, k)
    except KeyError:
        raise HTTPException(404, {"code": "requirement_not_found", "message": "البند غير موجود."})
