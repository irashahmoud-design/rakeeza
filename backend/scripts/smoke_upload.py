"""Live Supabase check: upload a small PDF the same way the browser does and confirm it was stored.

1) Start the server:   uvicorn app.main:app --port 8000
2) From backend/:      python -m scripts.smoke_upload
"""
import httpx
from supabase import create_client

from app.config import get_settings

BASE = "http://localhost:8000"
s = get_settings()

pdf = b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n2 0 obj<</Type/Pages/Kids[]/Count 0>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF\n"

r = httpx.post(f"{BASE}/api/files/upload-url", json={"filename": "محضر_تجربة.pdf", "size": len(pdf)}, timeout=30)
r.raise_for_status()
d = r.json()
print("1) رابط الرفع:", d["file"]["id"], d["upload"]["path"])

bucket = create_client(s.supabase_url, s.supabase_service_key).storage.from_(s.storage_bucket)
bucket.upload_to_signed_url(d["upload"]["path"], d["upload"]["token"], pdf, {"content-type": "application/pdf"})
print("2) رفعت الملف لسوبابيس")

r = httpx.post(f"{BASE}/api/files/{d['file']['id']}/complete", timeout=30)
r.raise_for_status()
print("3) الحالة:", r.json()["status"], "| الحجم:", r.json()["size_bytes"])

print("4) القائمة:", [f["name"] for f in httpx.get(f"{BASE}/api/files", timeout=30).json()])
