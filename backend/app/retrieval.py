"""Best candidate pages per requirement (full-text + semantic search, fused).

This does not decide whether a requirement is met; that happens in evaluation.
"""
import hashlib
import logging
from functools import lru_cache

import psycopg

from .config import get_settings
from .db import connect_db
from .embeddings import BATCH, MAX_CHARS, Embedder, to_pgvector
from .scope import desk_requirements, eligible_categories, source_boost
from .textnorm import light, query_tokens

log = logging.getLogger("rakeeza.retrieval")

TOP_EACH = 30     # Pages taken from each search
RRF_K = 60
MAX_PER_FILE = 2   # Keeps one large file from taking most candidates and pushing out another file's evidence page
SNIPPET_CHARS = 400

# Shared columns and the standard's eligible files
_COLS = f"""p.id as page_id, p.file_id, f.name as file_name, p.page_number, p.label, f.primary_category,
            left(p.text, {SNIPPET_CHARS}) as text"""
_ELIGIBLE = "f.status = 'classified' and (f.primary_category = any(%(cats)s) or f.secondary_category = any(%(cats)s))"


def rrf_fuse(fts_ids: list, vec_ids: list, boosts: dict, k: int) -> list[dict]:
    """Reciprocal Rank Fusion: each search contributes 1/(60+rank), plus the file boost. Returns the top k."""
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
    out.sort(key=lambda x: -x["score"])   # Stable order: ties keep their first appearance
    return out[:k]


def limit_per_file(ids: list, file_of: dict, k: int, per_file: int = MAX_PER_FILE) -> list:
    """Top k with a per-file page cap. If that is not enough, fill from the rest in the same order."""
    seen: dict = {}
    first, rest = [], []
    for i in ids:
        seen[file_of[i]] = seen.get(file_of[i], 0) + 1
        (first if seen[file_of[i]] <= per_file else rest).append(i)
    return (first + rest)[:k]


def match_file(fts: list[dict], vec: list[dict], file_id, standard: str, k: int = 8) -> dict:
    """Match between a file and one requirement from the two ranked lists. vec may include the file's pages beyond the top 30 (similarity only)."""
    in_vec = [x for x in vec if x["rank"] <= TOP_EACH]
    rows = {x["page_id"]: x for x in [*fts, *in_vec]}
    boosts = {i: source_boost(standard, x["primary_category"]) for i, x in rows.items()}
    fused = rrf_fuse([x["page_id"] for x in fts], [x["page_id"] for x in in_vec], boosts, len(rows))
    top = limit_per_file([x["page_id"] for x in fused], {i: x["file_id"] for i, x in rows.items()}, k)
    mine = str(file_id)
    return {
        "in_top": any(str(rows[i]["file_id"]) == mine for i in top),
        "fts_rank": min((x["rank"] for x in fts if str(x["file_id"]) == mine), default=None),
        "vec_rank": min((x["rank"] for x in in_vec if str(x["file_id"]) == mine), default=None),
        "similarity": max((x["similarity"] for x in vec if str(x["file_id"]) == mine), default=None),
    }


class Retriever:
    def __init__(self, connect, settings, client=None):
        self.connect = connect          # Returns a new Postgres connection
        self.s = settings
        self.embedder = Embedder(settings, client)

    # ------------------------------------------------------------ requirement indexing
    def ensure_requirements_indexed(self) -> int:
        """Embed every requirement that is missing or whose text changed. Returns the number updated."""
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

    # ------------------------------------------------------------ search
    def candidates(self, code: str, k: int = 8) -> list[dict]:
        """Best k pages for a requirement. Raises KeyError if the code is not a desk requirement."""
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

    # ------------------------------------------------------------ one file against every requirement
    def file_matches(self, db, file_id, reqs: list[dict], k: int = 8) -> dict[str, dict]:
        """Match between a file and every requirement, with the same candidate rules but two queries per standard instead of two per requirement.
        Per code: {in_top, fts_rank, vec_rank, similarity}. Never calls OpenAI.
        """
        out: dict[str, dict] = {}
        for standard in sorted({r["standard_code"] for r in reqs}):
            group = [r for r in reqs if r["standard_code"] == standard]
            args = {"cats": eligible_categories(standard), "codes": [r["code"] for r in group], "file": file_id,
                    "queries": [" | ".join(query_tokens(r["query_text"])) for r in group]}
            fts = db.execute(
                f"""select * from (
                      select q.code, p.id as page_id, p.file_id, f.primary_category, null::float8 as similarity,
                             row_number() over (partition by q.code
                               order by ts_rank_cd(p.tsv, to_tsquery('simple', q.query)) desc, p.id) as rank
                      from unnest(%(codes)s::text[], %(queries)s::text[]) as q(code, query),
                           pages p join files f on f.id = p.file_id
                      where q.query <> '' and p.tsv @@ to_tsquery('simple', q.query) and {_ELIGIBLE}) x
                    where rank <= {TOP_EACH} order by code, rank""", args).fetchall()
            vec = db.execute(
                f"""select * from (
                      select r.code, p.id as page_id, p.file_id, f.primary_category,
                             1 - (p.embedding <=> r.embedding) as similarity,
                             row_number() over (partition by r.code order by p.embedding <=> r.embedding, p.id) as rank
                      from requirement_index r, pages p join files f on f.id = p.file_id
                      where r.code = any(%(codes)s) and r.embedding is not null and p.embedding is not null
                        and {_ELIGIBLE}) x
                    where rank <= {TOP_EACH} or file_id = %(file)s order by code, rank""", args).fetchall()
            for r in group:
                out[r["code"]] = match_file(
                    [x for x in fts if x["code"] == r["code"]], [x for x in vec if x["code"] == r["code"]],
                    file_id, standard, k)
        return out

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
        return connect_db(s.database_url)

    return Retriever(connect, s)
