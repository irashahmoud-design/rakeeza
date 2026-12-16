from functools import lru_cache

from .config import get_settings


class Storage:
    """Thin wrapper over Supabase Storage; the rest of the code knows nothing about Supabase."""

    def __init__(self, url: str, key: str, bucket: str):
        from supabase import create_client

        self._bucket = create_client(url, key).storage.from_(bucket)

    def signed_upload(self, path: str) -> dict:
        """Temporary upload URL: the browser uploads straight to Supabase without going through the server."""
        r = self._bucket.create_signed_upload_url(path)
        return {"url": r["signed_url"], "token": r["token"]}

    def size_of(self, path: str) -> int | None:
        """Uploaded file size in bytes, or None if the file does not exist."""
        if not self._bucket.exists(path):
            return None
        info = self._bucket.info(path)
        size = info.get("size")
        if size is None:
            size = (info.get("metadata") or {}).get("size")
        return int(size or 0)

    def download(self, path: str) -> bytes:
        return self._bucket.download(path)

    def remove(self, path: str) -> None:
        self._bucket.remove([path])


@lru_cache
def get_storage() -> Storage:
    s = get_settings()
    return Storage(s.supabase_url, s.supabase_service_key, s.storage_bucket)
