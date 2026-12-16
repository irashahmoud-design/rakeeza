"""Daily OpenAI spend limit and file size limit (no real OpenAI, fake cost)."""
import concurrent.futures as cf
import io
import pathlib
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import budget as B
from app.budget import DAILY_MESSAGE, DailyBudget, DailyLimitReached, GuardedOpenAI
from app.config import Settings, get_settings
from app.costs import embedding_cost
from app.db import get_db
from app.evaluate import conditions, get_evaluator
from app.main import app
from app.storage import get_storage

from .conftest import test_connect as connect
from .test_classify import make_docx
from .test_evaluate import found, make_evaluator, page_ids, run_row  # noqa: F401
from .test_reader import info, upload, use_reader

ROOT = pathlib.Path(__file__).parent.parent
FID = "00000000-0000-0000-0000-00000000000f"


class FakeOpenAIClient:
    """Every call has a known fake cost (gpt-4.1: 1M input tokens = $2)."""

    def __init__(self, input_tokens=100_000, error=None):
        self.calls = 0
        self.error = error
        self.tokens = input_tokens
        self.responses = SimpleNamespace(create=self._create)
        self.embeddings = SimpleNamespace(create=self._create)

    def _create(self, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(usage=SimpleNamespace(input_tokens=self.tokens, output_tokens=0, total_tokens=self.tokens))


class FakeBudget(DailyBudget):
    """Same logic with an in-memory table."""

    def __init__(self, limit, usd=0.0):
        super().__init__(None, limit)
        self.usd = usd

    def spent(self):
        return self.usd

    def reserve(self, usd):
        if self.usd + usd > self.limit:
            raise DailyLimitReached
        self.usd += usd
        return "today"

    def settle(self, day, reserved, actual):
        self.usd += actual - reserved


# ---------------------------------------------------------------- accounting (no database)
def test_default_limit_is_two_dollars():
    assert Settings.model_fields["daily_budget_usd"].default == 2.0


def test_spend_stops_calls_at_the_limit():
    fake, b = FakeOpenAIClient(), FakeBudget(1.0)      # Each call costs 0.20
    client = GuardedOpenAI(fake, b)
    n = 0
    with pytest.raises(DailyLimitReached, match=DAILY_MESSAGE):
        while True:
            client.responses.create(model="gpt-4.1")
            n += 1
    assert n == fake.calls == 5 and b.usd == pytest.approx(1.0)
    with pytest.raises(DailyLimitReached):
        client.embeddings.create(model="text-embedding-3-small")
    assert fake.calls == 5                             # Never reached OpenAI


def test_embeddings_count_too():
    b = FakeBudget(1.0)
    GuardedOpenAI(FakeOpenAIClient(1_000_000), b).embeddings.create(model="text-embedding-3-small", input=["x"])
    assert b.usd == pytest.approx(0.02)
    assert embedding_cost("unknown", SimpleNamespace(total_tokens=1_000_000)) == pytest.approx(0.13)


def test_failed_calls():
    rejected = RuntimeError("429")
    rejected.status_code = 429
    b = FakeBudget(1.0)
    with pytest.raises(RuntimeError):
        GuardedOpenAI(FakeOpenAIClient(error=rejected), b).responses.create(model="gpt-4.1")
    assert b.usd == pytest.approx(0)                   # Rejected by the API: nothing billed
    with pytest.raises(TimeoutError):
        GuardedOpenAI(FakeOpenAIClient(error=TimeoutError()), b).responses.create(model="gpt-4.1")
    assert b.usd == pytest.approx(B.RESERVE_USD)       # May have been billed: the reservation stays


def test_database_down_means_no_openai_call():
    def down():
        raise OSError("db down")

    fake = FakeOpenAIClient()
    with pytest.raises(OSError):
        GuardedOpenAI(fake, DailyBudget(down, 2.0)).responses.create(model="gpt-4.1")
    assert fake.calls == 0


def test_every_openai_client_is_guarded():
    from app.classify import Classifier
    from app.embeddings import Embedder
    from app.evidence import Extractor
    from app.judge import Judge
    from app.transcribe import Transcriber

    s = get_settings()
    for c in (Classifier(None, s), Embedder(s), Extractor(s), Judge(s), Transcriber(s)):
        assert isinstance(c.client, GuardedOpenAI)
    sources = [p for p in (ROOT / "app").glob("*.py") if "OpenAI(api_key" in p.read_text(encoding="utf-8")
               or "OpenAI(\n" in p.read_text(encoding="utf-8")]
    assert [p.name for p in sources] == ["budget.py"]


# ---------------------------------------------------------------- endpoints (no database)
@pytest.fixture
def spent_api():
    app.dependency_overrides[B.get_budget] = lambda: FakeBudget(2.0, usd=2.0)
    app.dependency_overrides[get_db] = lambda: None
    app.dependency_overrides[get_storage] = lambda: None
    app.dependency_overrides[get_evaluator] = lambda: None
    yield TestClient(app)
    app.dependency_overrides.clear()


def test_endpoints_return_daily_message(spent_api, monkeypatch):
    monkeypatch.setattr("app.files.earlier_copy", lambda *a: None)
    for path, body in (("/api/evaluations", {"codes": [conditions()[0]["code"]]}),
                       ("/api/files/upload-url", {"filename": "a.pdf", "size": 10})):
        r = spent_api.post(path, json=body)
        assert r.status_code == 429
        assert r.json()["detail"] == {"code": "daily_limit", "message": DAILY_MESSAGE}


def test_file_over_4mb_is_rejected_even_if_env_allows_more(spent_api, monkeypatch):
    big = get_settings().model_copy(update={"max_upload_mb": 50})
    assert big.upload_limit_mb == 4
    monkeypatch.setattr("app.files.get_settings", lambda: big)
    r = spent_api.post("/api/files/upload-url", json={"filename": "كبير.pdf", "size": 4 * 1024 * 1024 + 1})
    assert r.status_code == 413 and r.json()["detail"]["code"] == "too_large"
    assert "أكبر من 4 ميجا" in r.json()["detail"]["message"]
    monkeypatch.setattr("app.files.earlier_copy", lambda *a: None)
    r = spent_api.post("/api/files/upload-url", json={"filename": "a.pdf", "size": 4 * 1024 * 1024})
    assert r.status_code == 429                        # Exactly 4 MB is accepted (then the daily limit stops it)


def test_ui_checks_size_before_upload_and_uses_relative_urls():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    assert "var RK_MB=4;" in html and html.count("rkSize(f);var u=await rkApi('POST','/api/files/upload-url'") == 2
    assert "localhost" not in html and "127.0.0.1" not in html
    assert DAILY_MESSAGE in html


# ---------------------------------------------------------------- with the test database
def spend_today(usd):
    with connect() as db:
        db.execute("delete from openai_daily_spend")
        db.execute(f"insert into openai_daily_spend (day, usd) values ({B.TODAY}, %s)", (usd,))


def test_budget_in_database(client):
    with connect() as db:
        db.execute("delete from openai_daily_spend")
    b = DailyBudget(connect, 1.0)
    assert b.spent() == 0
    b.ensure()
    fake = FakeOpenAIClient()                          # 0.20 per call
    guarded = GuardedOpenAI(fake, b)
    for _ in range(5):
        guarded.responses.create(model="gpt-4.1")
    assert b.spent() == pytest.approx(1.0)
    with pytest.raises(DailyLimitReached):
        guarded.responses.create(model="gpt-4.1")
    with pytest.raises(DailyLimitReached):
        b.ensure()
    assert fake.calls == 5
    with connect() as db:                              # New day: the limit starts from zero
        db.execute("update openai_daily_spend set day = day - 1")
    b.ensure()
    assert b.spent() == 0
    with pytest.raises(DailyLimitReached):
        DailyBudget(connect, 0).reserve(0.05)          # A zero limit blocks the first call of the day


def test_parallel_reservations_never_pass_the_limit(client):
    spend_today(0.0)
    b = DailyBudget(connect, 0.5)

    def one(_):
        try:
            b.reserve(0.05)
            return True
        except DailyLimitReached:
            return False

    with cf.ThreadPoolExecutor(8) as pool:
        ok = sum(pool.map(one, range(30)))
    assert ok in (9, 10) and b.spent() <= 0.5 + 1e-9


def test_reader_and_classifier_stop_with_daily_limit(client, storage, make_reader, make_classifier):
    class Spent:
        def transcribe(self, image, page_number=None):
            raise DailyLimitReached

    buf = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(buf, "PNG")
    reader = make_reader()
    reader.transcriber = Spent()
    use_reader(reader)
    fid = upload(client, storage, "a.png", buf.getvalue())
    assert (info(client, fid)["status"], info(client, fid)["error"]) == ("failed", "daily_limit")

    use_reader(make_reader())
    fid = upload(client, storage, "b.docx", make_docx())
    fake = FakeOpenAIClient()
    make_classifier(GuardedOpenAI(fake, FakeBudget(0))).process(fid)
    assert info(client, fid)["class_error"] == "daily_limit" and fake.calls == 0


def test_evaluation_stops_in_the_middle(make_evaluator):  # noqa: F811
    codes = [c["code"] for c in conditions()][:3]
    e = make_evaluator(lambda code: DailyLimitReached() if code != codes[0] else found())
    run_id = e.start(codes=codes)
    e.process(run_id, workers=1)
    r = run_row(run_id)
    assert (r["status"], r["error"], r["items_done"], r["items_error"]) == ("failed", DAILY_MESSAGE, 1, 0)
    run_id = e.start(codes=codes, file_id=FID)         # File-scoped run: returns what finished
    e.process(run_id, workers=1)
    r = run_row(run_id)
    assert (r["status"], r["stopped_reason"], r["items_done"]) == ("done", "daily_limit", 1)
