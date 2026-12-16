"""Index the pages of a read file: normalized text for full-text search and a vector for semantic search.

indexer.process(file_id) never raises. If OpenAI fails or the key is missing, the embedding stays empty
and full-text search still works. Re-running fills in only what is missing.
"""
import logging
import re
from functools import lru_cache

from .budget import DailyLimitReached
from .config import get_settings
from .db import connect_db
from .embeddings import BATCH, MAX_CHARS, Embedder, to_pgvector
from .textnorm import MAX_NORM_CHARS, light, search_text

log = logging.getLogger("rakeeza.indexer")

MIN_PAGE_CHARS = 20   # Pages shorter than this are not embedded


class Indexer:
    def __init__(self, connect, settings, client=None):
        self.connect = connect          # Returns a new Postgres connection
        self.s = settings
        self.embedder = Embedder(settings, client)

    def process(self, file_id) -> dict:
        """Returns {"pages": page count, "embedded": pages embedded now}."""
        result = {"pages": 0, "embedded": 0}
        try:
            self._process(file_id, result)
        except Exception:
            log.exception("indexing failed unexpectedly: %s", file_id)
        return result

    def _process(self, file_id, result: dict) -> None:
        with self.connect() as db:
            f = db.execute("select status from files where id = %s", (file_id,)).fetchone()
            if not f or f["status"] not in ("read", "classified"):
                return
            # text_md5: if the page was re-read while waiting for OpenAI, do not store the old text's vector
            pages = db.execute(
                """select id, text, md5(text) as text_md5, norm_text is null as no_norm, embedding is null as no_embedding
                   from pages where file_id = %s order by page_number""",
                (file_id,),
            ).fetchall()
            result["pages"] = len(pages)

            norms = [
                (search_text(p["text"])[:MAX_NORM_CHARS], p["id"], p["text_md5"]) for p in pages if p["no_norm"]
            ]
            if norms:
                with db.cursor() as cur:
                    cur.executemany("update pages set norm_text = %s where id = %s and md5(text) = %s", norms)

            todo = [p for p in pages if p["no_embedding"] and len(re.findall(r"\w", p["text"])) >= MIN_PAGE_CHARS]
            if not todo:
                return
            if not self.s.openai_api_key:
                log.warning("missing openai key, embeddings skipped: %s", file_id)
                return

            for i in range(0, len(todo), BATCH):
                batch = todo[i : i + BATCH]
                try:
                    vectors = self.embedder.embed([light(p["text"])[:MAX_CHARS] for p in batch])
                except DailyLimitReached:
                    log.warning("daily limit, embeddings skipped: %s", file_id)
                    return
                except Exception:
                    log.warning("embedding failed: %s", file_id, exc_info=True)
                    continue
                rows = [
                    (to_pgvector(v), self.s.embedding_model, p["id"], p["text_md5"]) for p, v in zip(batch, vectors)
                ]
                with db.cursor() as cur:
                    cur.executemany(
                        """update pages set embedding = %s::vector, embedding_model = %s, indexed_at = now()
                           where id = %s and md5(text) = %s""",
                        rows,
                    )
                result["embedded"] += len(rows)


@lru_cache
def get_indexer() -> Indexer:
    s = get_settings()

    def connect():
        return connect_db(s.database_url)

    return Indexer(connect, s)
