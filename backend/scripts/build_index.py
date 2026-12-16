"""Index the guide requirements and the pages of read files (no server needed).

Run from backend/:  python -m scripts.build_index
Idempotent; fills in only what is missing.
"""
import sys

from app.config import get_settings
from app.indexer import get_indexer
from app.retrieval import get_retriever
from app.scope import desk_requirements

if not get_settings().openai_api_key:
    print("⚠️ OPENAI_API_KEY فاضي في .env: بنجهّز البحث النصي فقط، بدون embeddings.")

ok = True
try:
    updated = get_retriever().ensure_requirements_indexed()
    print(f"البنود: {len(desk_requirements())} | تحدّث منها الحين: {updated}")
except Exception as e:
    ok = False
    print(f"❌ فهرسة البنود فشلت: {type(e).__name__}")

indexer = get_indexer()
with indexer.connect() as db:
    files = db.execute(
        "select id, name from files where status in ('read', 'classified') order by created_at"
    ).fetchall()

pages = embedded = 0
for f in files:
    r = indexer.process(f["id"])
    pages += r["pages"]
    embedded += r["embedded"]
    print(f"  {f['name']}: صفحات {r['pages']} | embedding جديد {r['embedded']}")

with indexer.connect() as db:
    t = db.execute(
        """select count(*) as n, count(p.norm_text) as norm, count(p.embedding) as emb
           from pages p join files f on f.id = p.file_id where f.status in ('read', 'classified')"""
    ).fetchone()
    reqs = db.execute("select count(embedding) as n from requirement_index").fetchone()["n"]

print(f"الملفات: {len(files)} | الصفحات: {pages} | embedding جديد: {embedded}")
print(f"المفهرس الكلي: بنود {reqs} | صفحات بنص بحث {t['norm']} من {t['n']} | صفحات لها embedding {t['emb']} من {t['n']}")
sys.exit(0 if ok else 1)
