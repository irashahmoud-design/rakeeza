"""Compute the content hash (sha256) of files uploaded before duplicate detection existed.

Run from backend/:  python -m scripts.backfill_hashes
Downloads each file from storage and writes content_hash only. No OpenAI calls, no deletes; idempotent.
"""
import hashlib

from app.evaluate import get_evaluator
from app.storage import get_storage

storage = get_storage()
done = failed = 0
with get_evaluator().connect() as db:
    rows = db.execute(
        """select id, name, storage_path from files
           where content_hash is null and status in ('uploaded', 'read', 'classified') order by created_at"""
    ).fetchall()
    for r in rows:
        try:
            digest = hashlib.sha256(storage.download(r["storage_path"])).hexdigest()
        except Exception as e:
            failed += 1
            print(f"❌ {r['name']}: {type(e).__name__}")
            continue
        db.execute("update files set content_hash = %s where id = %s and content_hash is null", (digest, r["id"]))
        done += 1
print(f"بصمات جديدة: {done} | فشل: {failed}")
