"""الخطوة 5: أفضل الصفحات المرشحة لكل بند (بحث نصي + بحث بالمعنى، ثم دمج).

هنا ما نحكم هل البند متحقق، هذا في الخطوة 6.
"""
import hashlib
import logging
from functools import lru_cache

import psycopg
from psycopg.rows import dict_row

from .config import get_settings
from .embeddings import BATCH, MAX_CHARS, Embedder, to_pgvector
from .scope import desk_requirements, eligible_categories, source_boost
from .textnorm import light, query_tokens

log = logging.getLogger("rakeeza.retrieval")

TOP_EACH = 30     # كم صفحة نأخذ من كل بحث
RRF_K = 60
MAX_PER_FILE = 2   # ملف كبير ما ياخذ أغلب المرشحين ويطرد صفحة الدليل من ملف ثاني
SNIPPET_CHARS = 400

# أعمدة مشتركة، وشرط الملفات المؤهلة للمعيار
_COLS = f"""p.id as page_id, p.file_id, f.name as file_name, p.page_number, p.label, f.primary_category,
            left(p.text, {SNIPPET_CHARS}) as text"""
_ELIGIBLE = "f.status = 'classified' and (f.primary_category = any(%(cats)s) or f.secondary_category = any(%(cats)s))"


def rrf_fuse(fts_ids: list, vec_ids: list, boosts: dict, k: int) -> list[dict]:
    """دمج ترتيبين (RRF): كل بحث يعطي 1/(60+الترتيب)، ويُضاف تعزيز الملف. يرجّع أعلى k."""
    fts = {i: n for n, i in enumerate(fts_ids, start=1)}
    vec = {i: n for n, i in enumerate(vec_ids, start=1)}
    out = []
    for i in dict.fromkeys([*fts_ids, *vec_ids]):
        ranks = [r for r in (fts.get(i), vec.get(i)) if r is not None]
        out.append({
            "page_id": i,
            "score": sum(1 / (RRF_K + r) for r in ranks) + boosts.get(i, 0.0),
            "found_by": "both" if len(ranks) == 2 else ("fts" if i in fts else "vec"),
            "fts_rank": fts.get(i),
            "vec_rank": vec.get(i),
        })
    out.sort(key=lambda x: -x["score"])   # الترتيب ثابت: المتساوين يبقون حسب أول ظهور
    return out[:k]


def limit_per_file(ids: list, file_of: dict, k: int, per_file: int = MAX_PER_FILE) -> list:
    """أعلى k مع حد صفحات لكل ملف. لو ما كفت نكمّل من الباقي بنفس الترتيب."""
    seen: dict = {}
    first, rest = [], []
    for i in ids:
        seen[file_of[i]] = seen.get(file_of[i], 0) + 1
        (first if seen[file_of[i]] <= per_file else rest).append(i)
    return (first + rest)[:k]


class Retriever:
    def __init__(self, connect, settings, client=None):
        self.connect = connect          # دالة ترجع اتصال Postgres جديد
        self.s = settings
        self.embedder = Embedder(settings, client)

    # ------------------------------------------------------------ فهرسة البنود
    def ensure_requirements_indexed(self) -> int:
        """يحسب متجه كل بند ناقص أو تغيّر نصه. يرجّع عدد اللي تحدّثوا."""
        reqs = desk_requirements()
        hashes = {r["code"]: hashlib.sha256(r["query_text"].encode()).hexdigest() for r in reqs}
        with self.connect() as db:
            done = {
                r["code"]: r["text_hash"]
                for r in db.execute("select code, text_hash from requirement_index where embedding is not null")
            }
            todo = [r for r in reqs if done.get(r["code"]) != hashes[r["code"]]]
            if todo and not self.s.openai_api_key:
                log.warning("missing openai key, requirements not indexed")
                return 0

            for i in range(0, len(todo), BATCH):
                batch = todo[i : i + BATCH]
                vectors = self.embedder.embed([light(r["query_text"])[:MAX_CHARS] for r in batch])
                with db.cursor() as cur:
                    cur.executemany(
                        """insert into requirement_index
                             (code, standard_code, requirement_type, query_text, text_hash, embedding)
                           values (%s, %s, %s, %s, %s, %s::vector)
                           on conflict (code) do update set
                             standard_code = excluded.standard_code, requirement_type = excluded.requirement_type,
                             query_text = excluded.query_text, text_hash = excluded.text_hash,
                             embedding = excluded.embedding, updated_at = now()""",
                        [
                            (r["code"], r["standard_code"], r["requirement_type"], r["query_text"],
                             hashes[r["code"]], to_pgvector(v))
                            for r, v in zip(batch, vectors)
                        ],
                    )
        return len(todo)

    # ------------------------------------------------------------ البحث
    def candidates(self, code: str, k: int = 8) -> list[dict]:
        """أفضل k صفحات للبند. يرفع KeyError لو الكود مو من البنود المكتبية."""
        req = next((r for r in desk_requirements() if r["code"] == code), None)
        if req is None:
            raise KeyError(code)

        standard = req["standard_code"]
        with self.connect() as db:
            fts = self._fts(db, req, eligible_categories(standard))
            vec = self._vec(db, code, eligible_categories(standard))

        rows = {r["page_id"]: r for r in [*fts, *vec]}
        boosts = {i: source_boost(standard, r["primary_category"]) for i, r in rows.items()}
        fused = {
            x["page_id"]: x
            for x in rrf_fuse([r["page_id"] for r in fts], [r["page_id"] for r in vec], boosts, len(rows))
        }
        chosen = limit_per_file(list(fused), {i: r["file_id"] for i, r in rows.items()}, k)
        return [{**rows[i], **fused[i]} for i in chosen]

    def _fts(self, db, req: dict, cats: list[str]) -> list[dict]:
        tokens = query_tokens(req["query_text"])
        if not tokens:
            return []
        return db.execute(
            f"""select {_COLS}
                from to_tsquery('simple', %(q)s) q, pages p join files f on f.id = p.file_id
                where p.tsv @@ q and {_ELIGIBLE}
                order by ts_rank_cd(p.tsv, q) desc, p.id limit {TOP_EACH}""",
            {"q": " | ".join(tokens), "cats": cats},
        ).fetchall()

    def _vec(self, db, code: str, cats: list[str]) -> list[dict]:
        try:
            v = db.execute(
                "select embedding::text as v from requirement_index where code = %s and embedding is not null", (code,)
            ).fetchone()
            if not v:
                return []
            return db.execute(
                f"""select {_COLS}
                    from pages p join files f on f.id = p.file_id
                    where p.embedding is not null and {_ELIGIBLE}
                    order by p.embedding <=> %(v)s::vector, p.id limit {TOP_EACH}""",
                {"v": v["v"], "cats": cats},
            ).fetchall()
        except psycopg.Error:
            log.warning("vector search failed, text only: %s", code, exc_info=True)
            return []


@lru_cache
def get_retriever() -> Retriever:
    s = get_settings()

    def connect():
        return psycopg.connect(s.database_url, row_factory=dict_row, prepare_threshold=None, autocommit=True)

    return Retriever(connect, s)
