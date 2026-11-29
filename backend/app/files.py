"""الخطوات 1 و2 و3 و5: رفع الملفات وتخزينها، ثم قراءتها صفحة صفحة، ثم تصنيفها وفهرستها للبحث.

المسار:
  1) الشاشة تطلب رابط رفع         -> POST /api/files/upload-url
  2) المتصفح يرفع الملف مباشرة لسوبابيس (مو عن طريق السيرفر)
  3) الشاشة تبلّغنا إن الرفع خلص   -> POST /api/files/{id}/complete
     ومن هنا تبدأ قراءة الملف بالخلفية (status: reading ثم read)
  4) تعرض الشاشة التقدم من GET /api/files (pages_read من page_count)
  5) بعد القراءة يتصنّف الملف (status: classified)، وتقدر الشاشة تعدّله يدوياً
"""
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator

from .classify import get_classifier
from .config import get_settings
from .db import get_db
from .indexer import get_indexer
from .reader import get_reader
from .storage import get_storage

router = APIRouter(prefix="/api/files", tags=["files"])

# الامتداد -> (نوع الملف عندنا، نوع المحتوى)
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
    upload: UploadInfo


COLS = """files.id, files.name, files.kind, files.mime_type, files.size_bytes, files.status,
          files.error, files.page_count, files.uploaded_at, files.created_at,
          files.primary_category, files.secondary_category, files.doc_type, files.class_confidence,
          files.class_reason, files.class_source, files.needs_review, files.class_error, files.classified_at,
          (select count(*)::int from pages p where p.file_id = files.id) as pages_read"""


def _err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message})


def _clean_name(filename: str) -> str:
    # نشيل أي مسار ("../../x.pdf" يصير "x.pdf") ونبقي الاسم العربي كما هو
    return filename.replace("\\", "/").split("/")[-1].strip()


def _get(db, file_id: UUID):
    return db.execute(f"select {COLS} from files where files.id = %s", (file_id,)).fetchone()


def _process_file(reader, classifier, indexer, file_id: UUID, force: bool = False) -> None:
    """مهمة الخلفية: قراءة ثم تصنيف ثم فهرسة. لو فشلت القراءة الباقي ما يسوي شي."""
    reader.process(file_id)
    classifier.process(file_id, force=force)
    indexer.process(file_id)


@router.post("/upload-url", response_model=UploadResponse)
def create_upload_url(req: UploadRequest, db=Depends(get_db), storage=Depends(get_storage)):
    name = _clean_name(req.filename)
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED:
        raise _err(400, "unsupported_type", "نوع الملف غير مدعوم. المدعوم: PDF وصور وWord وExcel.")

    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    if req.size > max_bytes:
        raise _err(413, "too_large", f"حجم الملف أكبر من {get_settings().max_upload_mb} ميجا.")

    kind, mime = ALLOWED[ext]
    file_id = uuid4()
    # مسار التخزين إنجليزي بالكامل، لأن سوبابيس ممكن يرفض أسماء الملفات العربية.
    # الاسم العربي الأصلي ينحفظ في الجدول ويظهر للمستخدم.
    path = f"{file_id}.{ext}"

    db.execute(
        """insert into files (id, name, storage_path, kind, mime_type, size_bytes)
           values (%s, %s, %s, %s, %s, %s)""",
        (file_id, name, path, kind, mime, req.size),
    )
    up = storage.signed_upload(path)
    return {"file": _get(db, file_id), "upload": {"path": path, **up}}


@router.post("/{file_id}/complete", response_model=FileOut)
def complete_upload(
    file_id: UUID,
    background: BackgroundTasks,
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

    if size > get_settings().max_upload_mb * 1024 * 1024:
        storage.remove(row["storage_path"])
        db.execute(
            "update files set status = 'failed', error = 'too_large' where id = %s", (file_id,)
        )
        raise _err(413, "too_large", f"حجم الملف أكبر من {get_settings().max_upload_mb} ميجا.")

    db.execute(
        """update files set status = 'uploaded', size_bytes = %s, uploaded_at = now()
           where id = %s""",
        (size, file_id),
    )

    # نبدأ القراءة ثم التصنيف ثم الفهرسة بالخلفية، والرد يرجع للشاشة فوراً
    background.add_task(_process_file, reader, classifier, indexer, file_id)
    return _get(db, file_id)


@router.post("/{file_id}/read", response_model=FileOut, status_code=202)
def read_again(
    file_id: UUID,
    background: BackgroundTasks,
    force: bool = False,
    db=Depends(get_db),
    reader=Depends(get_reader),
    classifier=Depends(get_classifier),
    indexer=Depends(get_indexer),
):
    """يعيد قراءة الملف. بدون force: يكمّل الصفحات اللي فشلت فقط.
    مع force=true: يمسح الصفحات ويقرأ الملف من الصفر (ويفيد إذا علّقت القراءة)،
    ويعيد تصنيفه حتى لو كان يدوياً."""
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] == "pending_upload":
        raise _err(409, "not_uploaded", "الملف ما انرفع بعد.")

    if force:
        db.execute("delete from pages where file_id = %s", (file_id,))
        db.execute("update files set status = 'failed', error = null where id = %s", (file_id,))
    elif row["status"] == "reading":
        raise _err(409, "already_reading", "الملف يتقرأ الحين.")
    elif row["status"] not in ("uploaded", "failed"):
        raise _err(409, "already_read", "الملف انقرأ من قبل. استخدمي force=true لإعادة القراءة من الصفر.")

    background.add_task(_process_file, reader, classifier, indexer, file_id, force)
    return _get(db, file_id)


@router.post("/{file_id}/classify", response_model=FileOut)
def classify_file(
    file_id: UUID,
    force: bool = False,
    db=Depends(get_db),
    classifier=Depends(get_classifier),
):
    """يصنّف الملف مباشرة. لو فشل التصنيف الرد 200 والسبب في class_error.
    مع force=true: يعيد التصنيف حتى لو كان يدوياً."""
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] not in ("read", "classified"):
        raise _err(409, "not_read", "الملف ما انقرأ بعد.")
    if row["status"] == "classified" and not force:
        raise _err(409, "already_classified", "الملف مصنّف من قبل. استخدمي force=true لإعادة التصنيف.")

    classifier.process(file_id, force=force)
    return _get(db, file_id)


@router.post("/{file_id}/index", response_model=IndexOut)
def index_file(file_id: UUID, db=Depends(get_db), indexer=Depends(get_indexer)):
    """يفهرس صفحات الملف للبحث (يكمّل الناقص بس)."""
    row = _get(db, file_id)
    if not row:
        raise _err(404, "not_found", "الملف غير موجود.")
    if row["status"] not in ("read", "classified"):
        raise _err(409, "not_read", "الملف ما انقرأ بعد.")
    return indexer.process(file_id)


@router.patch("/{file_id}/classification", response_model=FileOut)
def set_classification(file_id: UUID, req: ClassificationUpdate, db=Depends(get_db)):
    """تصنيف يدوي. بعده التصنيف التلقائي ما يكتب فوقه إلا بـforce."""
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
