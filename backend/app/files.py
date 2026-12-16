"""Upload and storage, then page-by-page reading, classification and search indexing.

Flow:
  1) the page requests an upload URL     -> POST /api/files/upload-url
  2) the browser uploads straight to Supabase (not through the server)
  3) the page reports the upload is done -> POST /api/files/{id}/complete
     and the file is read, classified and indexed in the same request (status: reading, read, classified)
  4) the page shows progress from GET /api/files (pages_read of page_count)
  5) the classification can be changed by hand
"""
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from .budget import get_budget
from .classify import get_classifier
from .config import get_settings
from .costs import STOP_MESSAGE, batch_spent
from .db import get_db
from .file_eval import build_findings, earlier_copy, get_file_evaluator
from .indexer import get_indexer
from .reader import get_reader
from .storage import get_storage

router = APIRouter(prefix="/api/files", tags=["files"])

# extension -> (file type, content type)
ALLOWED = {
    "pdf": ("pdf", "application/pdf"),
    "png": ("image", "image/png"),
    "jpg": ("image", "image/jpeg"),
    "jpeg": ("image", "image/jpeg"),
    "docx": ("docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
    "xlsx": ("xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
}


class UploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0)
    # Sent by the public upload: content hash (duplicate check before upload) and upload batch (cost limit)
    sha256: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    batch_id: UUID | None = None


class FileOut(BaseModel):
    id: UUID
    name: str
    kind: str
    mime_type: str
    size_bytes: int | None
    status: str
    error: str | None
    page_count: int | None
    pages_read: int
    primary_category: str | None
    secondary_category: str | None
    doc_type: str | None
    class_confidence: str | None
    class_reason: str | None
    class_source: str | None
    needs_review: bool
    class_error: str | None
    classified_at: datetime | None
    uploaded_at: datetime | None
    created_at: datetime


class PageOut(BaseModel):
    page_number: int
    label: str | None
    text: str
    method: str


class ClassificationUpdate(BaseModel):
    primary_category: Literal["governance", "financial", "other"]
    secondary_category: Literal["governance", "financial"] | None = None

    @model_validator(mode="after")
    def _check(self):
        if self.secondary_category is not None:
            if self.primary_category == "other":
                raise ValueError("إذا الأساسي other فالثانوي لازم يكون فاضي.")
            if self.secondary_category == self.primary_category:
                raise ValueError("الثانوي لازم يكون مختلف عن الأساسي.")
        return self


class IndexOut(BaseModel):
    pages: int
    embedded: int


class UploadInfo(BaseModel):
    path: str
    token: str
    url: str


class UploadResponse(BaseModel):
    file: FileOut
    upload: UploadInfo | None   # Empty for a duplicate (no upload needed)
    duplicate: bool = False


class EvaluateOut(BaseModel):
    status: Literal["started", "no_match", "duplicate", "unclassified", "cost_stopped"]
    message: str | None = None
    run_id: UUID | None = None
    codes: list[str] = []
    duplicate_of: UUID | None = None
    scope: Literal["file", "batch"] | None = None   # Which cost limit was reached


class FindingCondition(BaseModel):
    code: str
    text: str
    standard_code: str
    status: Literal["evidence_found", "partial", "no_evidence"]
    status_label: str
    page: int | None
    quote: str | None
    reason: str
    proved_by_other: bool


class FindingsOut(BaseModel):
    file_id: UUID
    name: str
    type: str | None
    type_label: str
    page_count: int
    duplicate: bool
    note: str | None
    state: str
    stopped: bool
    message: str | None
    errors: int
    counts: dict[str, int]
    conditions: list[FindingCondition]
    score: dict[str, float]
    cost_usd: float


COLS = """files.id, files.name, files.kind, files.mime_type, files.size_bytes, files.status,
          files.error, files.page_count, files.uploaded_at, files.created_at,
          files.primary_category, files.secondary_category, files.doc_type, files.class_confidence,
          files.class_reason, files.class_source, files.needs_review, files.class_error, files.classified_at,
          (select count(*)::int from pages p where p.file_id = files.id) as pages_read"""


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _clean_name(filename: str) -> str:
    # Strip any path ("../../x.pdf" becomes "x.pdf") and keep the Arabic name as is
    return filename.replace("\\", "/").split("/")[-1].strip()


def _get(db, file_id: UUID):
    return db.execute(f"select {COLS} from files where files.id = %s", (file_id,)).fetchone()


def _process_file(reader, classifier, indexer, file_id: UUID, force: bool = False) -> None:
    """Read, then classify, then index. If reading fails, the rest is skipped."""
    reader.process(file_id)
    classifier.process(file_id, force=force)
    indexer.process(file_id)


@router.post("/upload-url", response_model=UploadResponse)
def create_upload_url(
    req: UploadRequest, db=Depends(get_db), storage=Depends(get_storage), budget=Depends(get_budget)
):
    name = _clean_name(req.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED:
        raise _err(400, "unsupported_type", "نوع الملف غير مدعوم. المدعوم: PDF وصور وWord وExcel.")

    max_bytes = get_settings().upload_limit_mb * 1024 * 1024
    if req.size > max_bytes:
        raise _err(413, "too_large", f"حجم الملف أكبر من {get_settings().upload_limit_mb} ميجا. صغّروه أو قسّموه وجربوا مرة ثانية.")

    original = earlier_copy(db, req.sha256)
    if original:   # Same content already uploaded: no upload and no spend
        return {"file": _get(db, original), "upload": None, "duplicate": True}
    budget.ensure()   # Daily limit: stop before uploading
    if req.batch_id and batch_spent(db, req.batch_id) >= get_settings().batch_cost_limit:
        raise _err(409, "cost_limit", STOP_MESSAGE)

    kind, mime = ALLOWED[ext]
    file_id = uuid4()
    # Storage paths are ASCII only, since Supabase may reject Arabic file names.
    # The original Arabic name is stored in the table and shown to the user.
    path = f"{file_id}.{ext}"

    db.execute(
        """insert into files (id, name, storage_path, kind, mime_type, size_bytes, batch_id)
           values (%s, %s, %s, %s, %s, %s, %s)""",
        (file_id, name, path, kind, mime, req.size, req.batch_id),
    )
    up = storage.signed_upload(path)
    return {"file": _get(db, file_id), "upload": {"path": path, **up}}


@router.post("/{file_id}/complete", response_model=FileOut)
def complete_upload(
    file_id: UUID,
    db=Depends(get_db),
    storage=Depends(get_storage),
    reader=Depends(get_reader),
    classifier=Depends(get_classifier),
    indexer=Depends(get_indexer),
):
    row = db.execute("select * from files where id = %s", (file_id,)).fetchone()
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] != "pending_upload":
        return _get(db, file_id)

    size = storage.size_of(row["storage_path"])
    if size is None:
        raise _err(409, "not_uploaded", "ما وصلنا الملف. أعيدي الرفع.")

    if size > get_settings().upload_limit_mb * 1024 * 1024:
        storage.remove(row["storage_path"])
        db.execute(
            "update files set status = 'failed', error = 'too_large' where id = %s", (file_id,)
        )
        raise _err(413, "too_large", f"حجم الملف أكبر من {get_settings().upload_limit_mb} ميجا. صغّروه أو قسّموه وجربوا مرة ثانية.")

    db.execute(
        """update files set status = 'uploaded', size_bytes = %s, uploaded_at = now()
           where id = %s""",
        (size, file_id),
    )

    # Read, classify and index within the request (Vercel stops work after the response)
    _process_file(reader, classifier, indexer, file_id)
    return _get(db, file_id)


@router.post("/{file_id}/read", response_model=FileOut, status_code=202)
def read_again(
    file_id: UUID,
    force: bool = False,
    db=Depends(get_db),
    reader=Depends(get_reader),
    classifier=Depends(get_classifier),
    indexer=Depends(get_indexer),
    budget=Depends(get_budget),
):
    """Re-read the file. Without force: only the failed pages.
    With force=true: delete the pages and read from scratch (useful if reading got stuck),
    and reclassify even a manual classification.
    """
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] == "pending_upload":
        raise _err(409, "not_uploaded", "الملف ما انرفع بعد.")

    budget.ensure()   # Before deleting: if the limit is reached, keep the pages already read
    if force:
        db.execute("delete from pages where file_id = %s", (file_id,))
        db.execute("update files set status = 'failed', error = null where id = %s", (file_id,))
    elif row["status"] == "reading":
        raise _err(409, "already_reading", "الملف يتقرأ الحين.")
    elif row["status"] not in ("uploaded", "failed"):
        raise _err(409, "already_read", "الملف انقرأ من قبل. استخدمي force=true لإعادة القراءة من الصفر.")

    _process_file(reader, classifier, indexer, file_id, force)
    return _get(db, file_id)


@router.post("/{file_id}/classify", response_model=FileOut)
def classify_file(
    file_id: UUID,
    force: bool = False,
    db=Depends(get_db),
    classifier=Depends(get_classifier),
    budget=Depends(get_budget),
):
    """Classify the file now. On failure the response is 200 with the reason in class_error.
    With force=true: reclassify even a manual classification.
    """
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] not in ("read", "classified"):
        raise _err(409, "not_read", "الملف ما انقرأ بعد.")
    if row["status"] == "classified" and not force:
        raise _err(409, "already_classified", "الملف مصنّف من قبل. استخدمي force=true لإعادة التصنيف.")

    budget.ensure()
    classifier.process(file_id, force=force)
    return _get(db, file_id)


@router.post("/{file_id}/evaluate", response_model=EvaluateOut, status_code=202)
def evaluate_file(
    file_id: UUID,
    db=Depends(get_db),
    evaluator=Depends(get_file_evaluator),
    budget=Depends(get_budget),
):
    """Evaluate only the unmet requirements linked to this file and respond when done. No linked requirements, no OpenAI call."""
    row = db.execute("select * from files where id = %s", (file_id,)).fetchone()
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] != "classified":
        raise _err(409, "not_read", "الملف ما تصنّف بعد.")
    running = db.execute(
        """select id, requirement_codes from evaluation_runs
           where file_id = %s and status = 'running' and started_at > now() - interval '15 minutes'
           order by started_at desc limit 1""",
        (file_id,),
    ).fetchone()
    if running:   # Never process the same file twice at once
        return {"status": "started", "run_id": running["id"], "codes": running["requirement_codes"]}

    plan = evaluator.plan(db, row)
    if plan["status"] == "started":
        budget.ensure()
        run_id = evaluator.start(db, file_id, plan["codes"])
        evaluator.run(run_id, plan["left"])
        return {"status": "started", "run_id": run_id, "codes": plan["codes"], "scope": plan["scope"]}
    messages = {"no_match": "ما ارتبط هذا الملف بأي شرط", "duplicate": "هذا الملف مرفوع من قبل",
                "unclassified": "الملف غير مصنف، فما نقيس عليه أي شرط لين يُراجع تصنيفه", "cost_stopped": STOP_MESSAGE}
    return {"status": plan["status"], "message": messages[plan["status"]], "duplicate_of": plan.get("duplicate_of"),
            "scope": plan.get("scope")}


@router.get("/{file_id}/findings", response_model=FindingsOut)
def file_findings(file_id: UUID, duplicate: bool = False, db=Depends(get_db)):
    """What this file proves. duplicate=true: from a duplicate upload, so the earlier result is returned and flagged."""
    row = db.execute("select * from files where id = %s", (file_id,)).fetchone()
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    out = build_findings(db, row)
    return {**out, "duplicate": out["duplicate"] or duplicate}


@router.post("/{file_id}/index", response_model=IndexOut)
def index_file(file_id: UUID, db=Depends(get_db), indexer=Depends(get_indexer)):
    """Index the file's pages for search (only what is missing)."""
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] not in ("read", "classified"):
        raise _err(409, "not_read", "الملف ما انقرأ بعد.")
    return indexer.process(file_id)


@router.patch("/{file_id}/classification", response_model=FileOut)
def set_classification(file_id: UUID, req: ClassificationUpdate, db=Depends(get_db)):
    """Manual classification. Automatic classification will not overwrite it without force."""
    if not _get(db, file_id):
        raise _err(404, "not_found", "الملف غير موجود.")
    updated = db.execute(
        """update files set primary_category = %s, secondary_category = %s, class_source = 'manual',
                  needs_review = false, class_error = null, classified_at = now(), status = 'classified'
           where id = %s and status in ('read', 'classified') returning id""",
        (req.primary_category, req.secondary_category, file_id),
    ).fetchone()
    if not updated:
        raise _err(409, "not_read", "الملف ما انقرأ بعد.")
    return _get(db, file_id)


@router.get("", response_model=list[FileOut])
def list_files(needs_review: bool | None = None, db=Depends(get_db)):
    where, params = "files.status <> 'pending_upload'", ()
    if needs_review is not None:
        where, params = where + " and files.needs_review = %s", (needs_review,)
    return db.execute(
        f"select {COLS} from files where {where} order by files.created_at desc", params
    ).fetchall()


@router.get("/{file_id}", response_model=FileOut)
def get_file(file_id: UUID, db=Depends(get_db)):
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    return row


@router.get("/{file_id}/pages", response_model=list[PageOut])
def get_pages(file_id: UUID, db=Depends(get_db)):
    if not _get(db, file_id):
        raise _err(404, "not_found", "الملف غير موجود.")
    return db.execute(
        "select page_number, label, text, method from pages where file_id = %s order by page_number",
        (file_id,),
    ).fetchall()
