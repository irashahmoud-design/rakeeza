"""Evaluation endpoints: start extraction runs, follow them and read their results."""
from datetime import datetime
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from .budget import get_budget
from .config import get_settings
from .dashboard import build_current, build_dashboard, latest_done_run
from .db import get_db
from .evaluate import get_evaluator

router = APIRouter(prefix="/api/evaluations", tags=["evaluations"])
dashboard_router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])

Standard = Literal["S1", "S2", "S3"]
Status = Literal["evidence_found", "partial", "no_evidence", "error"]


class EvaluationRequest(BaseModel):
    standards: list[Standard] | None = None
    limit: int | None = Field(default=None, ge=1)
    # Specific requirements (ignores standards and limit). An empty list is rejected so it never turns into a full run by mistake
    codes: list[str] | None = Field(default=None, min_length=1, max_length=148)


class EvaluationStarted(BaseModel):
    id: UUID


class RunOut(BaseModel):
    id: UUID
    status: str
    model: str | None
    standards: str | None
    items_total: int
    items_done: int
    items_error: int
    input_tokens: int
    output_tokens: int
    started_at: datetime
    finished_at: datetime | None
    error: str | None
    cost_usd: float
    stopped_reason: str | None
    counts: dict[str, int]      # Result count per status


class ResultOut(BaseModel):
    code: str
    standard_code: str | None
    assessment: str | None
    field_too: bool | None
    verdict: str | None
    status: str
    note: str | None
    evidence_count: int


class JudgePart(BaseModel):
    part: str
    covered: bool


class EvidenceOut(BaseModel):
    file_id: UUID | None
    file_name: str | None
    page_number: int | None
    quote: str | None
    kind: str | None
    why: str | None
    verified: str
    match_score: float | None
    page_corrected: bool
    judge_decision: str | None
    judge_reason: str | None
    judge_parts: list[JudgePart] | None
    final_kind: str | None


class ResultDetail(ResultOut):
    error: str | None
    evidence: list[EvidenceOut]


RUN_COLS = """id, status, model, standards, items_total, items_done, items_error, input_tokens, output_tokens,
              started_at, finished_at, error, cost_usd, stopped_reason"""

RESULT_COLS = """r.requirement_code as code, r.standard_code, r.assessment, r.field_too, r.verdict, r.status, r.note, r.error,
                 (select count(*)::int from evidence e
                  where e.run_id = r.run_id and e.requirement_code = r.requirement_code) as evidence_count"""


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _run(db, where: str, params: tuple):
    run = db.execute(f"select {RUN_COLS} from evaluation_runs {where}", params).fetchone()
    if not run:
        raise _err(404, "evaluation_not_found", "التقييم غير موجود.")
    rows = db.execute(
        "select status, count(*)::int as n from requirement_results where run_id = %s group by status", (run["id"],)
    ).fetchall()
    return {**run, "counts": {r["status"]: r["n"] for r in rows}}


@dashboard_router.get("/current")
def current_dashboard(db=Depends(get_db)):
    """Live dashboard data: latest result of each requirement across all runs."""
    return build_current(db, get_settings().association_name)


@router.post("", response_model=EvaluationStarted, status_code=202)
def start_evaluation(
    req: EvaluationRequest | None = None,
    evaluator=Depends(get_evaluator),
    budget=Depends(get_budget),
):
    """Runs the evaluation within the request and responds when it finishes."""
    budget.ensure()
    req = req or EvaluationRequest()
    try:
        run_id = evaluator.start(req.standards, req.limit, req.codes)
    except KeyError as e:
        raise _err(422, "unknown_codes", f"أكواد غير معروفة أو ميدانية: {e.args[0]}")
    evaluator.process(run_id)
    return {"id": run_id}


@router.get("/latest", response_model=RunOut)
def latest_evaluation(db=Depends(get_db)):
    return _run(db, "order by started_at desc limit 1", ())


@router.get("/latest/dashboard")
def latest_dashboard(db=Depends(get_db)):
    """Dashboard data for the latest finished run."""
    run_id = latest_done_run(db)
    if not run_id:
        raise _err(404, "no_completed_evaluation", "ما فيه تقييم مكتمل بعد.")
    return build_dashboard(db, run_id, get_settings().association_name)


@router.get("/{run_id}/dashboard")
def get_dashboard(run_id: UUID, db=Depends(get_db)):
    if not db.execute("select 1 from evaluation_runs where id = %s", (run_id,)).fetchone():
        raise _err(404, "evaluation_not_found", "التقييم غير موجود.")
    return build_dashboard(db, run_id, get_settings().association_name)


@router.get("/{run_id}", response_model=RunOut)
def get_evaluation(run_id: UUID, db=Depends(get_db)):
    return _run(db, "where id = %s", (run_id,))


@router.get("/{run_id}/results", response_model=list[ResultOut])
def list_results(run_id: UUID, standard: Standard | None = None, status: Status | None = None, db=Depends(get_db)):
    run = db.execute("select requirement_codes from evaluation_runs where id = %s", (run_id,)).fetchone()
    if not run:
        raise _err(404, "evaluation_not_found", "التقييم غير موجود.")
    where, params = "r.run_id = %s", [run_id]
    if standard:
        where, params = where + " and r.standard_code = %s", [*params, standard]
    if status:
        where, params = where + " and r.status = %s", [*params, status]
    rows = db.execute(f"select {RESULT_COLS} from requirement_results r where {where}", params).fetchall()
    order = {c: i for i, c in enumerate(run["requirement_codes"])}   # In guide order
    return sorted(rows, key=lambda r: order.get(r["code"], len(order)))


@router.get("/{run_id}/results/{code}", response_model=ResultDetail)
def get_result(run_id: UUID, code: str, db=Depends(get_db)):
    if not db.execute("select 1 from evaluation_runs where id = %s", (run_id,)).fetchone():
        raise _err(404, "evaluation_not_found", "التقييم غير موجود.")
    row = db.execute(
        f"select {RESULT_COLS} from requirement_results r where r.run_id = %s and r.requirement_code = %s",
        (run_id, code),
    ).fetchone()
    if not row:
        raise _err(404, "result_not_found", "ما فيه نتيجة لهذا البند في هذا التقييم.")
    evidence = db.execute(
        """select e.file_id, f.name as file_name, e.page_number, e.quote, e.kind, e.why, e.verified, e.match_score,
                  e.page_corrected, e.judge_decision, e.judge_reason, e.judge_parts, e.final_kind
           from evidence e left join files f on f.id = e.file_id
           where e.run_id = %s and e.requirement_code = %s order by e.id""",
        (run_id, code),
    ).fetchall()
    return {**row, "evidence": evidence}
