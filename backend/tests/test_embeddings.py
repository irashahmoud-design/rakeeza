import json

import httpx
import pytest

from app.config import get_settings
from app.embeddings import Embedder, EmbeddingError, to_pgvector


class FakeEmbeddings:
    """Real OpenAI client over MockTransport. vec(text) sets each text's vector; the response comes back in reverse order on purpose."""

    def __init__(self, vec=lambda text: [float(len(text)), 0.5], drop=0):
        from openai import OpenAI

        self.vec, self.drop = vec, drop
        self.status = 200
        self.seen = []
        self.client = OpenAI(
            api_key="k", base_url="http://mock/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(self._handle)),
        )

    def _handle(self, request):
        body = json.loads(request.content)
        self.seen.append((request.url.path, body))
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "boom"}})
        data = [{"object": "embedding", "index": i, "embedding": self.vec(t)} for i, t in enumerate(body["input"])]
        data = data[: len(data) - self.drop][::-1]
        return httpx.Response(200, json={"object": "list", "model": body["model"], "data": data,
                                         "usage": {"prompt_tokens": 1, "total_tokens": 1}})


def make(fake, **overrides):
    return Embedder(get_settings().model_copy(update={"embedding_model": "emb-model", **overrides}), client=fake.client)


def test_request_shape():
    fake = FakeEmbeddings()
    assert make(fake).embed(["نص عربي"]) == [[7.0, 0.5]]
    path, body = fake.seen[0]
    assert path == "/v1/embeddings"
    assert body["model"] == "emb-model" and body["input"] == ["نص عربي"]


def test_order_follows_index():
    fake = FakeEmbeddings()
    assert make(fake).embed(["أ", "بب", "ججج"]) == [[1.0, 0.5], [2.0, 0.5], [3.0, 0.5]]


def test_batches_of_64():
    fake = FakeEmbeddings(vec=lambda t: [float(t)])
    out = make(fake).embed([str(i) for i in range(130)])
    assert [len(b["input"]) for _, b in fake.seen] == [64, 64, 2]
    assert out == [[float(i)] for i in range(130)]


def test_empty_input_makes_no_request():
    fake = FakeEmbeddings()
    assert make(fake).embed([]) == [] and fake.seen == []


def test_missing_vector_raises():
    with pytest.raises(EmbeddingError):
        make(FakeEmbeddings(drop=1)).embed(["أ", "ب"])


def test_to_pgvector():
    assert to_pgvector([0.1, 2, -3.5]) == "[0.1,2.0,-3.5]"
    assert to_pgvector([]) == "[]"


def test_default_model():
    from app.config import Settings

    assert Settings.model_fields["embedding_model"].default == "text-embedding-3-small"
