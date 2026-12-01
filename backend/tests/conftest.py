"""الاختبارات تحتاج Postgres محلي (أي واحد، بترميز UTF8). حددي رابطه في TEST_DATABASE_URL.
مثال:  TEST_DATABASE_URL=postgresql://postgres@localhost:5432/rakeeza_test pytest
"""
import os
import pathlib
import threading

import psycopg
import pytest
from fastapi.testclient import TestClient
from psycopg.rows import dict_row

TEST_DB = os.environ.get("TEST_DATABASE_URL")

# إعدادات وهمية قبل ما نستورد التطبيق (سوبابيس وOpenAI الحقيقيين ما يُستخدمون بالاختبارات)
os.environ["DATABASE_URL"] = TEST_DB or "postgresql://unused"
os.environ.setdefault("SUPABASE_URL", "http://unused.local")
os.environ.setdefault("SUPABASE_SERVICE_KEY", "unused")
os.environ["MAX_UPLOAD_MB"] = "1"
os.environ["OPENAI_API_KEY"] = "test-key"
os.environ["OPENAI_MODEL"] = "test-model"

from app.budget import get_budget  # noqa: E402
from app.classify import Classifier, get_classifier  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db import get_db  # noqa: E402
from app.indexer import Indexer, get_indexer  # noqa: E402
from app.main import app  # noqa: E402
from app.reader import Reader, get_reader  # noqa: E402
from app.retrieval import Retriever  # noqa: E402
from app.storage import get_storage  # noqa: E402

SCHEMA = pathlib.Path(__file__).parent.parent / "schema"


class FakeStorage:
    """بديل عن سوبابيس: يحفظ الملفات بالذاكرة."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def signed_upload(self, path):
        return {"url": f"http://fake/upload/{path}", "token": "tok-" + path}

    def size_of(self, path):
        data = self.objects.get(path)
        return None if data is None else len(data)

    def download(self, path):
        return self.objects[path]

    def remove(self, path):
        self.objects.pop(path, None)

    def put(self, path, data):
        """تمثّل رفع المتصفح. رقم = ملف وهمي بهذا الحجم، وbytes = محتوى حقيقي."""
        self.objects[path] = b"x" * data if isinstance(data, int) else data


class FakeTranscriber:
    """بديل عن OpenAI: يرجّع نص ثابت لكل صفحة، ويقدر يفشّل صفحات معيّنة."""

    def __init__(self):
        self.calls = []  # (رقم الصفحة، حجم الصورة، أول 3 بايت)
        self.fail_pages = set()
        self._lock = threading.Lock()

    def transcribe(self, image, page_number=None):
        with self._lock:
            self.calls.append((page_number, len(image), image[:3]))
        if page_number in self.fail_pages:
            raise RuntimeError("boom")
        return f"نص الصفحة {page_number}"


class NullReader:
    """في اختبارات الخطوة 1 ما نبي القراءة تشتغل."""

    def process(self, file_id):
        pass


class NullClassifier:
    """في اختبارات الخطوتين 1 و2 ما نبي التصنيف يشتغل (الحالة تبقى read)."""

    def process(self, file_id, force=False):
        pass


class NullIndexer:
    """في الاختبارات القديمة ما نبي الفهرسة تشتغل."""

    def process(self, file_id):
        return {"pages": 0, "embedded": 0}


class NullBudget:
    """الحد اليومي مختبر لحاله في test_budget."""

    def ensure(self):
        pass


@pytest.fixture(autouse=True)
def _no_daily_limit():
    app.dependency_overrides[get_budget] = lambda: NullBudget()
    yield
    app.dependency_overrides.pop(get_budget, None)


def test_connect():
    return psycopg.connect(TEST_DB, row_factory=dict_row, autocommit=True)


@pytest.fixture
def storage():
    return FakeStorage()


@pytest.fixture
def transcriber():
    return FakeTranscriber()


@pytest.fixture
def make_reader(storage, transcriber):
    """مصنع قارئ حقيقي (بقاعدة الاختبار) مع OpenAI وهمي. تقدرين تعدّلين الإعدادات: make_reader(max_pages=2)."""

    def _make(**settings_overrides):
        settings = get_settings().model_copy(update=settings_overrides)
        return Reader(test_connect, storage, transcriber, settings)

    return _make


@pytest.fixture
def make_classifier():
    """مصنع مصنِّف حقيقي (بقاعدة الاختبار) مع عميل OpenAI وهمي."""

    def _make(openai_client=None, **settings_overrides):
        settings = get_settings().model_copy(update={"openai_reasoning_effort": "", **settings_overrides})
        return Classifier(test_connect, settings, client=openai_client)

    return _make


@pytest.fixture
def make_indexer():
    def _make(openai_client=None, **settings_overrides):
        settings = get_settings().model_copy(update={"embedding_model": "emb-model", **settings_overrides})
        return Indexer(test_connect, settings, client=openai_client)

    return _make


@pytest.fixture
def make_retriever():
    def _make(openai_client=None, **settings_overrides):
        settings = get_settings().model_copy(update={"embedding_model": "emb-model", **settings_overrides})
        return Retriever(test_connect, settings, client=openai_client)

    return _make


def _has_vector(con) -> bool:
    try:
        con.execute("create extension if not exists vector")
        return True
    except psycopg.Error:
        return False


@pytest.fixture
def vector(client):
    """للاختبارات اللي تحتاج pgvector: تنتخطّى لو مو متوفر."""
    with test_connect() as con:
        if not _has_vector(con):
            pytest.skip("pgvector مو متوفر في قاعدة الاختبار")


@pytest.fixture
def client(storage):
    if not TEST_DB:
        pytest.skip("حددي TEST_DATABASE_URL لتشغيل الاختبارات")

    with psycopg.connect(TEST_DB, autocommit=True) as con:
        for table in ("evidence", "requirement_results", "evaluation_runs"):
            con.execute(f"drop table if exists {table}")
        con.execute("drop table if exists pages")
        con.execute("drop table if exists files")
        con.execute("drop table if exists requirement_index")
        con.execute("drop table if exists openai_daily_spend")
        has_vector = _has_vector(con)
        for sql in sorted(SCHEMA.glob("*.sql")):
            text = sql.read_text(encoding="utf-8")
            if not has_vector:  # بدون pgvector: الأعمدة نص عادي، عشان باقي الاختبارات تشتغل
                text = text.replace("create extension if not exists vector;", "").replace("vector(1536)", "text")
            con.execute(text)

    def _db():
        with test_connect() as con:
            yield con

    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_reader] = lambda: NullReader()
    app.dependency_overrides[get_classifier] = lambda: NullClassifier()
    app.dependency_overrides[get_indexer] = lambda: NullIndexer()
    yield TestClient(app)
    app.dependency_overrides.clear()
