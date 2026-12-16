import pytest

from app.main import app
from app.indexer import get_indexer
from app.retrieval import MAX_PER_FILE, get_retriever, limit_per_file, rrf_fuse
from app.scope import desk_requirements

from .conftest import test_connect as _connect
from .test_classify import make_docx
from .test_embeddings import FakeEmbeddings
from .test_reader import info, upload, use_reader

UNKNOWN = "00000000-0000-0000-0000-000000000000"
LONG = "اعتماد الميزانية السنوية للجمعية من مجلس الإدارة والجمعية العمومية"


# ---------------------------------------------------------------- fusion (no database)
def test_rrf_scores_and_order():
    out = rrf_fuse([1, 2], [2, 3], {}, 8)
    assert [x["page_id"] for x in out] == [2, 1, 3]
    assert out[0]["score"] == pytest.approx(1 / 62 + 1 / 61)
    assert out[1]["score"] == pytest.approx(1 / 61)
    assert out[2]["score"] == pytest.approx(1 / 62)


def test_rrf_found_by_and_ranks():
    out = {x["page_id"]: x for x in rrf_fuse([1, 2], [2, 3], {}, 8)}
    assert (out[1]["found_by"], out[1]["fts_rank"], out[1]["vec_rank"]) == ("fts", 1, None)
    assert (out[2]["found_by"], out[2]["fts_rank"], out[2]["vec_rank"]) == ("both", 2, 1)
    assert (out[3]["found_by"], out[3]["fts_rank"], out[3]["vec_rank"]) == ("vec", None, 2)


def test_rrf_boost_changes_order():
    assert [x["page_id"] for x in rrf_fuse([1, 2], [], {}, 8)] == [1, 2]
    out = rrf_fuse([1, 2], [], {2: 0.003}, 8)
    assert [x["page_id"] for x in out] == [2, 1]
    assert out[0]["score"] == pytest.approx(1 / 62 + 0.003)


def test_rrf_limits_ties_and_empty():
    assert len(rrf_fuse(list(range(20)), [], {}, 8)) == 8
    assert [x["page_id"] for x in rrf_fuse([5], [9], {}, 8)] == [5, 9]  # Ties: by first appearance
    assert rrf_fuse([], [], {}, 8) == []


def test_limit_per_file_keeps_order_and_makes_room():
    files = {1: "a", 2: "a", 3: "a", 4: "b", 5: "a", 6: "c"}
    assert MAX_PER_FILE == 2
    assert limit_per_file([1, 2, 3, 4, 5, 6], files, 4) == [1, 2, 4, 6]   # 3 and 5 (file a) give up their slot


def test_limit_per_file_fills_from_the_rest():
    files = {1: "a", 2: "a", 3: "a", 4: "b", 5: "a"}
    assert limit_per_file([1, 2, 3, 4, 5], files, 5) == [1, 2, 4, 3, 5]   # Not enough, so fill in the same order
    assert limit_per_file([1, 2, 3], {1: "a", 2: "a", 3: "a"}, 8) == [1, 2, 3]
    assert limit_per_file([], {}, 8) == []


def test_limit_per_file_never_exceeds_k_or_moves_first():
    files = {i: i % 3 for i in range(30)}
    out = limit_per_file(list(range(30)), files, 8)
    assert len(out) == 8 and out[0] == 0 and len(set(out)) == 8


def test_unknown_requirement_raises_before_db(make_retriever):
    with pytest.raises(KeyError):
        make_retriever().candidates("S9-XX")


# ---------------------------------------------------------------- indexing and search (need the test database)
def vec_for(text):
    """Fake vector: text containing "ميزاني" points one way, everything else another."""
    v = [0.0] * 1536
    v[0 if "ميزاني" in text else 1] = 1.0
    return v


@pytest.fixture
def add_file(client, storage, make_reader):
    """A read Word file, classified by hand."""

    def _add(name, text, category="governance", secondary=None):
        use_reader(make_reader())
        fid = upload(client, storage, name, make_docx(text))
        if category:
            r = client.patch(f"/api/files/{fid}/classification",
                             json={"primary_category": category, "secondary_category": secondary})
            assert r.status_code == 200
        return fid

    return _add


def row(fid):
    with _connect() as db:
        return db.execute(
            "select norm_text, embedding is not null as emb, embedding_model, indexed_at from pages where file_id = %s",
            (fid,),
        ).fetchone()


def test_reader_stores_norm_text(add_file):
    assert row(add_file("م.docx", "الميزانيّة ٢٠٢٥"))["norm_text"] == "ميزانيه 2025"


def test_indexer_fills_embeddings_once(vector, add_file, make_indexer):
    fid = add_file("م.docx", LONG)
    fake = FakeEmbeddings(vec_for)
    indexer = make_indexer(fake.client)
    assert indexer.process(fid) == {"pages": 1, "embedded": 1}
    r = row(fid)
    assert r["emb"] and r["embedding_model"] == "emb-model" and r["indexed_at"]
    assert indexer.process(fid) == {"pages": 1, "embedded": 0} and len(fake.seen) == 1


def test_indexer_skips_short_pages(vector, add_file, make_indexer):
    fake = FakeEmbeddings(vec_for)
    assert make_indexer(fake.client).process(add_file("ق.docx", "قصير")) == {"pages": 1, "embedded": 0}
    assert fake.seen == []


def test_indexer_failure_or_missing_key_keeps_text_search(vector, add_file, make_indexer):
    fid = add_file("م.docx", LONG)
    fake = FakeEmbeddings(vec_for)
    fake.status = 500
    assert make_indexer(fake.client).process(fid) == {"pages": 1, "embedded": 0}
    assert make_indexer(fake.client, openai_api_key="").process(fid) == {"pages": 1, "embedded": 0}
    assert not row(fid)["emb"] and row(fid)["norm_text"]


def test_indexer_computes_missing_norm_text(vector, add_file, make_indexer):
    fid = add_file("م.docx", LONG)
    with _connect() as db:
        db.execute("update pages set norm_text = null where file_id = %s", (fid,))
    make_indexer(FakeEmbeddings(vec_for).client).process(fid)
    assert "ميزانيه" in row(fid)["norm_text"]


def test_indexer_never_raises(make_indexer):
    indexer = make_indexer()
    indexer.connect = lambda: 1 / 0
    assert indexer.process(UNKNOWN) == {"pages": 0, "embedded": 0}


def test_rereading_clears_old_embedding(vector, client, add_file, make_indexer, make_reader):
    fid = add_file("م.docx", LONG)
    make_indexer(FakeEmbeddings(vec_for).client).process(fid)
    assert row(fid)["emb"]
    with _connect() as db:
        make_reader()._save_page(db, fid, 1, "نص جديد", None, "docx")
    r = row(fid)
    assert not r["emb"] and r["embedding_model"] is None and r["indexed_at"] is None and r["norm_text"] == "نص جديد"


def test_requirements_indexed_once(vector, client, make_retriever):
    fake = FakeEmbeddings(vec_for)
    retriever = make_retriever(fake.client)
    assert retriever.ensure_requirements_indexed() == 159
    assert [len(b["input"]) for _, b in fake.seen] == [64, 64, 31]
    assert retriever.ensure_requirements_indexed() == 0
    with _connect() as db:
        db.execute("update requirement_index set text_hash = 'x' where code = 'S3-M1.1'")
    assert retriever.ensure_requirements_indexed() == 1


def test_candidates_full_search(vector, client, add_file, make_indexer, make_retriever):
    code = desk_requirements("S1")[0]["code"]
    text = desk_requirements("S1")[0]["text"]
    good = add_file("مناسب.docx", text)
    other = add_file("أخرى.docx", text, "other")
    unclassified = add_file("بدون.docx", text, None)
    assert info(client, unclassified)["status"] == "read"
    fake = FakeEmbeddings(vec_for)
    for f in (good, other, unclassified):
        make_indexer(fake.client).process(f)
    retriever = make_retriever(fake.client)

    out = retriever.candidates(code)  # Requirement vector missing: full-text only
    assert [(str(c["file_id"]), c["found_by"]) for c in out] == [(good, "fts")]

    retriever.ensure_requirements_indexed()
    c = retriever.candidates(code)
    assert [(str(x["file_id"]), x["found_by"]) for x in c] == [(good, "both")]
    assert c[0]["page_number"] == 1 and c[0]["primary_category"] == "governance" and len(c[0]["text"]) <= 400
    assert c[0]["score"] == pytest.approx(2 / 61 + 0.003)

    app.dependency_overrides[get_retriever] = lambda: retriever
    r = client.get(f"/api/requirements/{code}/candidates?k=1")
    assert r.status_code == 200 and r.json()[0]["file_name"] == "مناسب.docx"


def test_index_endpoint_rules(client, add_file):
    assert client.post(f"/api/files/{UNKNOWN}/index").status_code == 404
    d = client.post("/api/files/upload-url", json={"filename": "a.pdf", "size": 10}).json()
    r = client.post(f"/api/files/{d['file']['id']}/index")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_read"
    r = client.post(f"/api/files/{add_file('م.docx', LONG)}/index")
    assert r.status_code == 200 and set(r.json()) == {"pages", "embedded"}


def test_chain_runs_indexer(client, storage, make_reader):
    calls = []

    class Spy:
        def process(self, file_id):
            calls.append(str(file_id))
            return {"pages": 1, "embedded": 0}

    use_reader(make_reader())
    app.dependency_overrides[get_indexer] = lambda: Spy()
    fid = upload(client, storage, "م.docx", make_docx(LONG))
    assert calls == [fid]
    client.post(f"/api/files/{fid}/read?force=true")
    assert calls == [fid, fid]
