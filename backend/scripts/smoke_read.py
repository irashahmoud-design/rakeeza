"""تجربة حقيقية: ترفع ملف من جهازك بنفس طريقة الشاشة وتتابع قراءته وتصنيفه لين يخلص.

1) شغّلي السيرفر:   uvicorn app.main:app --port 8000
2) من مجلد backend:  python -m scripts.smoke_read "C:\\path\\to\\file.pdf"
   (يدعم pdf وpng وjpg وdocx وxlsx. جرّبي أولاً ملف صغير، صفحة أو صفحتين.)
"""
import mimetypes
import pathlib
import sys
import time

import httpx
from supabase import create_client

from app.config import get_settings

BASE = "http://localhost:8000"
s = get_settings()

if len(sys.argv) != 2:
    sys.exit("الاستخدام: python -m scripts.smoke_read <مسار الملف>")
path = pathlib.Path(sys.argv[1])
data = path.read_bytes()

r = httpx.post(f"{BASE}/api/files/upload-url", json={"filename": path.name, "size": len(data)}, timeout=30)
r.raise_for_status()
d = r.json()
fid = d["file"]["id"]
print("1) رابط الرفع:", fid)

bucket = create_client(s.supabase_url, s.supabase_service_key).storage.from_(s.storage_bucket)
mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
bucket.upload_to_signed_url(d["upload"]["path"], d["upload"]["token"], data, {"content-type": mime})
print("2) رفعت الملف لسوبابيس")

r = httpx.post(f"{BASE}/api/files/{fid}/complete", timeout=30)
r.raise_for_status()
print("3) بدأت القراءة، الحالة:", r.json()["status"])

last = None
for _ in range(300):  # لين 10 دقايق
    f = httpx.get(f"{BASE}/api/files/{fid}", timeout=30).json()
    now = (f["status"], f["pages_read"], f["page_count"])
    if now != last:
        print(f"   الحالة: {f['status']} | الصفحات: {f['pages_read']} من {f['page_count']}")
        last = now
    if f["status"] in ("read", "classified", "failed"):
        break
    time.sleep(2)

if f["status"] == "failed":
    print("❌ فشلت القراءة:", f["error"], "(تقدرين تعيدين: POST /api/files/{id}/read)")
elif f["status"] not in ("read", "classified"):
    print("⏳ ما خلصت بعد، الحالة:", f["status"])

for p in httpx.get(f"{BASE}/api/files/{fid}/pages", timeout=30).json()[:3]:
    label = f" ({p['label']})" if p["label"] else ""
    print(f"\n--- صفحة {p['page_number']}{label} ---")
    print(p["text"][:500])

if f["status"] in ("read", "classified"):
    for _ in range(90):  # لين 3 دقايق
        if f["status"] != "read" or f["class_error"]:
            break
        time.sleep(2)
        f = httpx.get(f"{BASE}/api/files/{fid}", timeout=30).json()

    print("\n--- التصنيف ---")
    if f["class_error"]:
        print("❌ فشل التصنيف:", f["class_error"])
    elif f["status"] != "classified":
        print("⏳ ما خلص التصنيف بعد، الحالة:", f["status"])
    else:
        print(f"الأساسي: {f['primary_category']} | الثانوي: {f['secondary_category']} | النوع: {f['doc_type']}")
        print(f"الثقة: {f['class_confidence']} | يحتاج مراجعة: {f['needs_review']} | السبب: {f['class_reason']}")
