"""Live classification check (the server must be running).

From backend/:
  python -m scripts.smoke_classify              classify every file with status read
  python -m scripts.smoke_classify <id> <id>    classify only these files
"""
import sys

import httpx

BASE = "http://localhost:8000"
COLS = ("name", "primary_category", "secondary_category", "doc_type", "class_confidence", "needs_review", "class_reason")

ids = sys.argv[1:]
if not ids:
    r = httpx.get(f"{BASE}/api/files", timeout=30)
    r.raise_for_status()
    ids = [f["id"] for f in r.json() if f["status"] == "read"]
if not ids:
    print("ما فيه ملفات حالتها read.")
    sys.exit(0)

print("اسم الملف | primary | secondary | doc_type | confidence | needs_review | reason")
failed = 0
for fid in ids:
    try:
        r = httpx.post(f"{BASE}/api/files/{fid}/classify", params={"force": "true"}, timeout=60)
    except httpx.HTTPError as e:
        print(f"{fid} | ❌ {type(e).__name__}")
        failed += 1
        continue
    if r.status_code != 200:
        print(f"{fid} | ❌ {r.status_code} {r.text[:200]}")
        failed += 1
        continue
    f = r.json()
    if f["class_error"]:
        print(f"{f['name']} | ❌ {f['class_error']}")
        failed += 1
        continue
    print(" | ".join("-" if f[c] is None else str(f[c]) for c in COLS))

sys.exit(1 if failed else 0)
