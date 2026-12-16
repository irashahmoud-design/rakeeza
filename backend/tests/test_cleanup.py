import pytest

from scripts import cleanup_test_data as c
from scripts.cleanup_test_data import CleanupError, check_also, classify, confirmed, execute, parse_also

from .conftest import test_connect as _connect
from .test_evaluate import TEXT_A, found, make_evaluator, page_ids  # noqa: F401
from .test_classify import make_docx
from .test_reader import upload

OTHER = "12345678-0000-0000-0000-000000000000"


def plan(*files):
    return {"files": [{"id": i, "name": n, "label": classify(i, n), "storage_path": f"{i}.pdf"} for i, n in files],
            "runs": [], "fks": [], "before": {}}


# ---------------------------------------------------------------- classification
def test_classify_by_name():
    for name in ("TEST_لائحة.docx", "test_x.pdf", "Test_ملف.pdf"):
        assert classify(OTHER, name) == "TEST"
    for name in ("لائحة TEST_.docx", "testing.pdf", "اختبار.pdf", " TEST_x.pdf", "minutes.pdf"):
        assert classify(OTHER, name) == "KEEP"


def test_classify_by_id():
    for prefix in ("ac768a91", "6f5a2c83", "80fe7860", "AC768A91"):
        assert classify(prefix + OTHER[8:], "ملف.pdf") == "TEST"
    assert classify("1ac768a9" + OTHER[8:], "ملف.pdf") == "KEEP"   # Prefix only


def test_classify_by_also():
    assert classify(OTHER, "ملف.pdf", ["12345678"]) == "TEST"
    assert classify(OTHER, "ملف.pdf", [OTHER]) == "TEST"
    assert classify(OTHER, "ملف.pdf", ["99999999"]) == "KEEP"


# ---------------------------------------------------------------- --also
def test_parse_also():
    assert parse_also(None) == [] and parse_also("") == [] and parse_also(" , ") == []
    assert parse_also("5853C867, 056c1fcb,5853c867") == ["5853c867", "056c1fcb"]
    assert parse_also(OTHER) == [OTHER]


@pytest.mark.parametrize("bad", ["1", "1234567", "مرحبا12345", "12345678;drop", "12345678%"])
def test_parse_also_rejects(bad):
    with pytest.raises(CleanupError):
        parse_also(bad)


def test_also_must_match_exactly_one_file():
    ids = ["12345678-a", "12345678-b", "abcdef12-c"]
    check_also(["abcdef12"], ids)
    for p in ("12345678", "99999999"):
        with pytest.raises(CleanupError):
            check_also([p], ids)


# ---------------------------------------------------------------- confirmation
def test_confirmation_needs_exact_word():
    assert confirmed(lambda _: "DELETE") and confirmed(lambda _: " DELETE ")
    for answer in ("", "delete", "yes", "نعم", "DELETE ALL"):
        assert not confirmed(lambda _, a=answer: a)

    def eof(_):
        raise EOFError

    assert not confirmed(eof)


def test_no_deletion_without_confirmation():
    calls = []
    assert execute(plan(), lambda _: "no", lambda p: calls.append("backup"), lambda p: calls.append("delete")) is False
    assert calls == []
    assert execute(plan(), lambda _: "DELETE", lambda p: calls.append("backup"), lambda p: calls.append("delete")) is True
    assert calls == ["backup", "delete"]   # Backup before deleting


def test_failed_backup_stops_deletion():
    def backup(_):
        raise OSError("disk full")

    calls = []
    with pytest.raises(OSError):
        execute(plan(), lambda _: "DELETE", backup, lambda p: calls.append("delete"))
    assert calls == []


def test_main_without_execute_never_asks_or_deletes(monkeypatch, capsys):
    class Con:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    modes = []
    monkeypatch.setattr(c, "_connect", lambda read_only: modes.append(read_only) or Con())
    monkeypatch.setattr(c, "make_plan", lambda con, also: plan((OTHER, "TEST_x.pdf")))
    monkeypatch.setattr("app.storage.get_storage", lambda: type("S", (), {"size_of": lambda self, p: 5})())
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("ما لازم يسأل"))
    monkeypatch.setattr(c, "delete_rows", lambda *a: pytest.fail("ما لازم يحذف"))
    monkeypatch.setattr(c, "render", lambda p, size: "تقرير")
    monkeypatch.setattr("sys.argv", ["cleanup_test_data"])
    assert c.main() == 0 and modes == [True]   # Read-only connection
    monkeypatch.setattr("sys.argv", ["cleanup_test_data", "--execute"])
    monkeypatch.setattr("builtins.input", lambda _: "لا")
    assert c.main() == 1 and modes == [True, True]


# ---------------------------------------------------------------- storage
def test_storage_only_removes_test_files_and_continues_after_failure():
    class Fake:
        def __init__(self):
            self.removed = []

        def remove(self, path):
            if path.startswith("ac768a91"):
                raise RuntimeError("boom")
            self.removed.append(path)

        def size_of(self, path):
            return None

    s = Fake()
    p = plan(("ac768a91-1", "a.pdf"), ("80fe7860-1", "b.pdf"), (OTHER, "حقيقي.pdf"))
    assert c.delete_storage(s, p) == ["ac768a91-1.pdf"]
    assert s.removed == ["80fe7860-1.pdf"]


# ---------------------------------------------------------------- full delete (needs the test database)
def test_delete_rows_keeps_real_files(client, storage, make_evaluator):  # noqa: F811
    test_id = upload(client, storage, "TEST_x.docx", make_docx(TEXT_A))
    e = make_evaluator(lambda code: found())
    e.process(e.start(limit=2))
    with _connect() as db:
        p = c.make_plan(db, [])
        assert [f["name"] for f in c.test_files(p)] == ["TEST_x.docx"] and len(p["runs"]) == 1
        c.delete_rows(db, p)
        after = c.counts(db)
        names = {r["name"] for r in db.execute("select name from files")}
        pages = db.execute("select count(*) as n from pages where file_id = %s", (test_id,)).fetchone()["n"]
    assert names == {"أ.docx", "ب.docx"} and pages == 0
    assert after["evaluation_runs"] == after["requirement_results"] == after["evidence"] == 0 and after["pages"] == 2
