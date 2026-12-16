import io

import httpx
from docx import Document
from openpyxl import Workbook
from PIL import Image
from reportlab.lib.pdfencrypt import StandardEncryption
from reportlab.pdfgen import canvas

from app.reader import _clean, get_reader
from app.transcribe import PROMPT, Transcriber
from app.main import app
from app.config import get_settings


# ---------------------------------------------------------------- helpers
def make_pdf(pages=3, password=None):
    buf = io.BytesIO()
    enc = StandardEncryption(password, ownerPassword=password + "-owner") if password else None
    c = canvas.Canvas(buf, encrypt=enc)
    for i in range(pages):
        c.drawString(72, 720, f"Page {i + 1} hello")
        c.showPage()
    c.save()
    return buf.getvalue()


def make_png():
    buf = io.BytesIO()
    Image.new("RGB", (800, 600), "white").save(buf, "PNG")
    return buf.getvalue()


def make_docx():
    d = Document()
    d.add_paragraph("عنوان المحضر")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "البند", "القرار"
    t.cell(1, 0).text, t.cell(1, 1).text = "اعتماد السياسة", "تمت الموافقة"
    d.add_paragraph("نهاية المحضر")
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def make_xlsx():
    wb = Workbook()
    ws = wb.active
    ws.title = "الميزانية"
    ws.append(["البند", "المبلغ"])
    ws.append(["الإيرادات", 1250000.0])
    ws.append([])
    ws.append(["المصروفات", 800000.5])
    wb.create_sheet("Notes").append(["ملاحظة", "تجربة"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def upload(client, storage, name, data):
    """Simulates the full flow: request a URL, browser upload, complete. Reading (if a reader is set) runs at the end."""
    d = client.post("/api/files/upload-url", json={"filename": name, "size": max(len(data), 1)}).json()
    storage.put(d["upload"]["path"], data)
    r = client.post(f"/api/files/{d['file']['id']}/complete")
    assert r.status_code == 200
    return d["file"]["id"]


def use_reader(reader):
    app.dependency_overrides[get_reader] = lambda: reader


def info(client, fid):
    return client.get(f"/api/files/{fid}").json()


def pages(client, fid):
    return client.get(f"/api/files/{fid}/pages").json()


# ---------------------------------------------------------------- PDF
def test_pdf_pages_read_in_order(client, storage, transcriber, make_reader):
    use_reader(make_reader())
    fid = upload(client, storage, "محضر.pdf", make_pdf(3))

    f = info(client, fid)
    assert f["status"] == "read" and f["page_count"] == 3 and f["pages_read"] == 3 and f["error"] is None
    assert [(p["page_number"], p["text"], p["method"]) for p in pages(client, fid)] == [
        (1, "نص الصفحة 1", "openai"),
        (2, "نص الصفحة 2", "openai"),
        (3, "نص الصفحة 3", "openai"),
    ]
    # Images sent to OpenAI are real JPEGs of a reasonable size
    assert len(transcriber.calls) == 3
    assert all(c[2] == b"\xff\xd8\xff" and c[1] > 1000 for c in transcriber.calls)


def test_failed_page_is_retried_alone(client, storage, transcriber, make_reader):
    use_reader(make_reader())
    transcriber.fail_pages = {2}
    fid = upload(client, storage, "تقرير.pdf", make_pdf(3))

    f = info(client, fid)
    assert f["status"] == "failed" and f["error"] == "failed_pages:2"
    assert f["pages_read"] == 2  # Pages 1 and 3 were saved

    transcriber.fail_pages = set()
    transcriber.calls.clear()
    assert client.post(f"/api/files/{fid}/read").status_code == 202

    assert [c[0] for c in transcriber.calls] == [2]  # Only page 2 was read
    f = info(client, fid)
    assert f["status"] == "read" and f["pages_read"] == 3 and f["error"] is None


def test_too_many_pages(client, storage, make_reader):
    use_reader(make_reader(max_pages=2))
    fid = upload(client, storage, "كبير.pdf", make_pdf(3))
    f = info(client, fid)
    assert f["status"] == "failed" and f["error"] == "too_many_pages" and f["page_count"] == 3
    assert f["pages_read"] == 0


def test_invalid_and_encrypted_pdf(client, storage, make_reader):
    use_reader(make_reader())
    assert info(client, upload(client, storage, "خربان.pdf", b"not a pdf at all"))["error"] == "invalid_pdf"

    enc = make_pdf(1, password="secret")
    assert info(client, upload(client, storage, "مشفر.pdf", enc))["error"] == "encrypted_pdf"


def test_missing_openai_config_fails_pdf_but_not_docx(client, storage, make_reader):
    use_reader(make_reader(openai_api_key=""))
    assert info(client, upload(client, storage, "أ.pdf", make_pdf(1)))["error"] == "missing_openai_config"
    assert info(client, upload(client, storage, "ب.docx", make_docx()))["status"] == "read"


# ---------------------------------------------------------------- other file types
def test_image(client, storage, transcriber, make_reader):
    use_reader(make_reader())
    fid = upload(client, storage, "ممسوح.png", make_png())
    f = info(client, fid)
    assert f["status"] == "read" and f["page_count"] == 1
    assert pages(client, fid)[0]["text"] == "نص الصفحة 1"
    assert transcriber.calls[0][2] == b"\xff\xd8\xff"  # Converted to JPEG


def test_corrupt_image(client, storage, make_reader):
    use_reader(make_reader())
    assert info(client, upload(client, storage, "خربانة.jpg", b"garbage"))["error"] == "invalid_image"


def test_docx_text_in_order_without_openai(client, storage, transcriber, make_reader):
    use_reader(make_reader())
    fid = upload(client, storage, "محضر.docx", make_docx())
    assert info(client, fid)["status"] == "read"
    p = pages(client, fid)
    assert len(p) == 1 and p[0]["method"] == "docx"
    assert p[0]["text"] == "عنوان المحضر\nالبند | القرار\nاعتماد السياسة | تمت الموافقة\nنهاية المحضر"
    assert transcriber.calls == []  # OpenAI was not used


def test_xlsx_sheets_become_pages(client, storage, make_reader):
    use_reader(make_reader())
    fid = upload(client, storage, "ميزانية.xlsx", make_xlsx())
    f = info(client, fid)
    assert f["status"] == "read" and f["page_count"] == 2
    p = pages(client, fid)
    assert [(x["page_number"], x["label"], x["method"]) for x in p] == [(1, "الميزانية", "xlsx"), (2, "Notes", "xlsx")]
    # The empty row is skipped and the amount has no trailing ".0"
    assert p[0]["text"] == "البند | المبلغ\nالإيرادات | 1250000\nالمصروفات | 800000.5"


def test_corrupt_office_files(client, storage, make_reader):
    use_reader(make_reader())
    assert info(client, upload(client, storage, "x.docx", b"nope"))["error"] == "invalid_docx"
    assert info(client, upload(client, storage, "x.xlsx", b"nope"))["error"] == "invalid_xlsx"


# ---------------------------------------------------------------- re-reading and claiming
def test_read_again_rules(client, storage, transcriber, make_reader):
    reader = make_reader()
    use_reader(reader)
    fid = upload(client, storage, "أ.pdf", make_pdf(2))
    assert len(transcriber.calls) == 2

    r = client.post(f"/api/files/{fid}/read")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_read"

    assert client.post(f"/api/files/{fid}/read?force=true").status_code == 202  # From scratch
    assert len(transcriber.calls) == 4 and info(client, fid)["status"] == "read"

    reader.process(fid)  # Already read, so nothing happens
    assert len(transcriber.calls) == 4


def test_read_again_unknown_and_pending(client):
    assert client.post("/api/files/00000000-0000-0000-0000-000000000000/read").status_code == 404
    d = client.post("/api/files/upload-url", json={"filename": "a.pdf", "size": 10}).json()
    r = client.post(f"/api/files/{d['file']['id']}/read")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_uploaded"


def test_files_list_shows_progress_fields(client, storage, make_reader):
    use_reader(make_reader())
    upload(client, storage, "أ.pdf", make_pdf(2))
    f = client.get("/api/files").json()[0]
    assert f["pages_read"] == 2 and f["page_count"] == 2 and f["status"] == "read"


def test_pages_of_unknown_file(client):
    assert client.get("/api/files/00000000-0000-0000-0000-000000000000/pages").status_code == 404


def test_clean_removes_nul():
    assert _clean("a\x00b") == "ab" and _clean(None) == ""


# ---------------------------------------------------------------- OpenAI wrapper (no real connection)
def _openai_response(text, status="completed"):
    return {
        "id": "resp_1", "object": "response", "created_at": 0, "status": status, "model": "m",
        "output": [{"type": "message", "id": "msg_1", "status": "completed", "role": "assistant",
                    "content": [{"type": "output_text", "text": text, "annotations": []}]}],
        "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
        "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                  "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}},
    }


def _transcriber(handler, **overrides):
    from openai import OpenAI

    client = OpenAI(api_key="k", base_url="http://mock/v1",
                    http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    return Transcriber(get_settings().model_copy(update=overrides), client=client)


def test_openai_request_shape_and_parsing():
    import json

    seen = []

    def handler(request):
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=_openai_response("  النص المقروء  "))

    t = _transcriber(handler, openai_model="my-model", openai_detail="high")
    assert t.transcribe(b"\xff\xd8\xffJPEGDATA", 3) == "النص المقروء"

    path, body = seen[0]
    assert path == "/v1/responses"
    assert body["model"] == "my-model" and body["store"] is False and body["max_output_tokens"] == 8000
    content = body["input"][0]["content"]
    assert content[0] == {"type": "input_text", "text": PROMPT}
    assert content[1]["type"] == "input_image" and content[1]["detail"] == "high"
    assert content[1]["image_url"].startswith("data:image/jpeg;base64,")
    assert "reasoning" not in body and "text" not in body  # Optional; only sent when set
    assert t.last_usage.input_tokens == 10


def test_openai_optional_settings_and_incomplete():
    import json

    seen = []

    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, json=_openai_response("نص ناقص", status="incomplete"))

    t = _transcriber(handler, openai_reasoning_effort="low", openai_verbosity="high")
    out = t.transcribe(b"\xff\xd8\xff", 1)
    assert out == "نص ناقص\n[تم قطع النص لطوله]"
    assert seen[0]["reasoning"] == {"effort": "low"} and seen[0]["text"] == {"verbosity": "high"}
