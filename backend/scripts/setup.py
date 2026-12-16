"""One-time Supabase setup: creates the tables and the storage bucket.

Run from backend/:  python -m scripts.setup
Idempotent.
"""
import pathlib
import sys
import traceback

import psycopg
from supabase import create_client

from app.config import get_settings

s = get_settings()

with psycopg.connect(s.database_url, autocommit=True, prepare_threshold=None) as con:
    for f in sorted((pathlib.Path(__file__).parent.parent / "schema").glob("*.sql")):
        con.execute(f.read_text(encoding="utf-8"))
        print("طبّقت", f.name)

client = create_client(s.supabase_url, s.supabase_service_key)
try:
    client.storage.create_bucket(s.storage_bucket, options={"public": False})
    print("أنشأت مخزن الملفات:", s.storage_bucket)
except Exception as create_error:
    # The bucket may already exist, so check instead of assuming
    try:
        client.storage.get_bucket(s.storage_bucket)
    except Exception as get_error:
        print("فشل إنشاء المخزن:", repr(create_error), file=sys.stderr)
        traceback.print_exception(create_error)
        print("والتحقق من وجوده فشل أيضاً:", repr(get_error), file=sys.stderr)
        sys.exit(1)
    print("المخزن موجود")
