"""تحويل النصوص إلى متجهات (embeddings) بـOpenAI."""

BATCH = 64
MAX_CHARS = 6000   # نقص النص قبل الإرسال


class EmbeddingError(Exception):
    pass


class Embedder:
    def __init__(self, settings, client=None):
        self.s = settings
        self._client = client

    @property
    def client(self):
        if self._client is None:
            from openai import OpenAI

            self._client = OpenAI(
                api_key=self.s.openai_api_key,
                timeout=self.s.openai_timeout_seconds,
                max_retries=3,
            )
        return self._client

    def embed(self, texts: list[str]) -> list[list[float]]:
        """متجه لكل نص، بنفس الترتيب. يرسل دفعات حتى 64 نص."""
        out: list[list[float]] = []
        for i in range(0, len(texts), BATCH):
            batch = texts[i : i + BATCH]
            r = self.client.embeddings.create(
                model=self.s.embedding_model, input=batch, encoding_format="float"
            )
            data = sorted(r.data, key=lambda d: d.index)
            if [d.index for d in data] != list(range(len(batch))):
                raise EmbeddingError("embedding_count_mismatch")
            out += [d.embedding for d in data]
        return out


def to_pgvector(vec) -> str:
    """صيغة pgvector النصية "[0.1,0.2]" عشان نستخدمها مع %s::vector بدون مكتبة إضافية."""
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"
