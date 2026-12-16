"""Read a file page by page and store each page's text in the pages table.

reader.process(file_id) holds all the logic and does not depend on how it is triggered
(currently within the request, since Vercel stops work after the response).

It resumes where it stopped: if 2 of 40 pages fail, a re-run reads only those 2.
"""
import concurrent.futures as cf
import hashlib
import logging
from functools import lru_cache

from .budget import DailyLimitReached
from .config import get_settings
from .costs import budget_left, usage_cost
from .db import connect_db
from .extract import (
    ExtractError,
    docx_text,
    normalize_image,
    open_pdf,
    render_pdf_page,
    xlsx_sheets,
)
from .storage import get_storage
from .textnorm import MAX_NORM_CHARS, search_text
from .transcribe import Transcriber

log = logging.getLogger("rakeeza.reader")


def _clean(text: str) -> str:
    return (text or "").replace("\x00", "")  # Postgres rejects this character


class Reader:
    def __init__(self, connect, storage, transcriber, settings):
        self.connect = connect          # Returns a new Postgres connection
        self.storage = storage
        self.transcriber = transcriber
        self.s = settings

    # ------------------------------------------------------------ entry point
    def process(self, file_id) -> None:
        try:
            self._process(file_id)
        except Exception:
            log.exception("reading failed unexpectedly: %s", file_id)
            self._fail(file_id, "internal_error")

    def _process(self, file_id) -> None:
        with self.connect() as db:
            # Claim the file: if someone else is reading it or it is already read, do nothing
            row = db.execute(
                """update files set status = 'reading', error = null
                   where id = %s and status in ('uploaded', 'failed')
                   returning id, kind, storage_path""",
                (file_id,),
            ).fetchone()
            if not row:
                return

            try:
                data = self.storage.download(row["storage_path"])
            except Exception:
                log.exception("download failed: %s", file_id)
                return self._set_failed(db, file_id, "download_failed")

            # Content hash for duplicate detection (from the actual file, not the browser's claim)
            db.execute("update files set content_hash = %s where id = %s", (hashlib.sha256(data).hexdigest(), file_id))

            try:
                kind = row["kind"]
                if kind == "pdf":
                    failed = self._read_pdf(db, file_id, data)
                elif kind == "image":
                    failed = self._read_image(db, file_id, data)
                elif kind == "docx":
                    failed = self._read_docx(db, file_id, data)
                elif kind == "xlsx":
                    failed = self._read_xlsx(db, file_id, data)
                else:
                    raise ExtractError("unsupported_kind")
            except ExtractError as e:
                return self._set_failed(db, file_id, e.code)

            if failed:
                return self._set_failed(db, file_id, "failed_pages:" + ",".join(map(str, failed)))
            db.execute("update files set status = 'read', error = null where id = %s", (file_id,))

    # ------------------------------------------------------------ file types
    def _read_pdf(self, db, file_id, data) -> list[int]:
        doc = open_pdf(data)
        try:
            n = len(doc)
            db.execute("update files set page_count = %s where id = %s", (n, file_id))
            if n == 0:
                raise ExtractError("empty_pdf")
            if n > self.s.max_pages:
                raise ExtractError("too_many_pages")
            todo = self._missing_pages(db, file_id, n)
            return self._transcribe(db, file_id, todo, lambda p: render_pdf_page(doc, p - 1, self.s.render_dpi))
        finally:
            doc.close()

    def _read_image(self, db, file_id, data) -> list[int]:
        jpeg = normalize_image(data)
        db.execute("update files set page_count = 1 where id = %s", (file_id,))
        todo = self._missing_pages(db, file_id, 1)
        return self._transcribe(db, file_id, todo, lambda p: jpeg)

    def _read_docx(self, db, file_id, data) -> list[int]:
        text = docx_text(data)
        db.execute("update files set page_count = 1 where id = %s", (file_id,))
        self._save_page(db, file_id, 1, text, None, "docx")  # Word has no fixed pages: stored as a single page
        return []

    def _read_xlsx(self, db, file_id, data) -> list[int]:
        sheets = xlsx_sheets(data)
        db.execute("update files set page_count = %s where id = %s", (len(sheets), file_id))
        for i, (title, text) in enumerate(sheets, start=1):
            self._save_page(db, file_id, i, text, title, "xlsx")  # Each sheet is a page
        return []

    # ------------------------------------------------------------ shared
    def _transcribe(self, db, file_id, todo: list[int], render) -> list[int]:
        """Read pages with OpenAI, several at a time. Returns the page numbers that failed."""
        if not todo:
            return []
        if not (self.s.openai_api_key and self.s.openai_model):
            raise ExtractError("missing_openai_config")

        failed: list[int] = []
        workers = max(1, self.s.read_concurrency)
        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            for i in range(0, len(todo), workers * 2):
                if budget_left(db, file_id, self.s.file_cost_limit, self.s.batch_cost_limit)[0] <= 0:
                    raise ExtractError("cost_limit")
                futures, cost, daily = {}, 0.0, False
                for p in todo[i : i + workers * 2]:
                    try:
                        image = render(p)  # Render on the main thread; the PDF library is not thread-safe
                    except Exception:
                        log.warning("render failed: page %s", p, exc_info=True)
                        failed.append(p)
                        continue
                    futures[pool.submit(self._transcribe_page, image, p)] = p
                for fut in cf.as_completed(futures):
                    p = futures[fut]
                    try:
                        text, page_cost = fut.result()
                    except DailyLimitReached:
                        daily = True   # Finished pages are saved; the rest continue tomorrow
                        continue
                    except Exception:
                        log.warning("transcribe failed: page %s", p, exc_info=True)
                        failed.append(p)
                        continue
                    cost += page_cost
                    self._save_page(db, file_id, p, text, None, "openai")
                if cost:
                    db.execute("update files set cost_usd = cost_usd + %s where id = %s", (cost, file_id))
                if daily:
                    raise ExtractError("daily_limit")
        return sorted(failed)

    def _transcribe_page(self, image, page_number) -> tuple[str, float]:
        """(Page text, its cost). The cost is read on the same thread that read the page."""
        text = self.transcriber.transcribe(image, page_number)
        usage = getattr(self.transcriber, "thread_usage", lambda: None)()
        return text, usage_cost(self.s.openai_model, usage)

    def _missing_pages(self, db, file_id, total: int) -> list[int]:
        done = {r["page_number"] for r in db.execute("select page_number from pages where file_id = %s", (file_id,))}
        return [p for p in range(1, total + 1) if p not in done]

    def _save_page(self, db, file_id, number, text, label, method) -> None:
        text = _clean(text)
        # If the page text changed, clear the old embedding so indexing recomputes it
        db.execute(
            """insert into pages (file_id, page_number, label, text, method, norm_text)
               values (%s, %s, %s, %s, %s, %s)
               on conflict (file_id, page_number)
               do update set text = excluded.text, label = excluded.label, method = excluded.method,
                             norm_text = excluded.norm_text, embedding = null, embedding_model = null,
                             indexed_at = null""",
            (file_id, number, label, text, method, search_text(text)[:MAX_NORM_CHARS]),
        )

    def _set_failed(self, db, file_id, code: str) -> None:
        db.execute("update files set status = 'failed', error = %s where id = %s", (code, file_id))

    def _fail(self, file_id, code: str) -> None:
        try:
            with self.connect() as db:
                self._set_failed(db, file_id, code)
        except Exception:
            log.exception("could not mark file as failed: %s", file_id)


@lru_cache
def get_reader() -> Reader:
    s = get_settings()

    def connect():
        return connect_db(s.database_url)

    return Reader(connect, get_storage(), Transcriber(s), s)
