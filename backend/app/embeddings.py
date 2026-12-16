"""Text embeddings with OpenAI."""
from .budget import openai_client

BATCH = 64
MAX_CHARS = 6000   # Truncate before sending


class EmbeddingError(Exception):
    pass


class Embedder:
    def __init__(self, settings, client=None):
        self.s = settings
        self._client = client

    @property
    def client(self):
        if self._client is None:
            self._client = openai_client(self.s)
        return self._client

    def embed(self, texts: list[str]) -> list[list[float]]:
        """One vector per text, in order. Sent in batches of up to 64."""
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
    """pgvector text format "[0.1,0.2]" for use with %s::vector without an extra library."""
    return "[" + ",".join(repr(float(x)) for x in vec) + "]"
