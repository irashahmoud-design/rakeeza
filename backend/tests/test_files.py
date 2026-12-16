MB = 1024 * 1024


def start(client, name="محضر_اجتماع_المجلس.pdf", size=1000):
    r = client.post("/api/files/upload-url", json={"filename": name, "size": size})
    return r


def test_upload_url_keeps_arabic_name_but_ascii_path(client):
    r = start(client)
    assert r.status_code == 200
    d = r.json()
    assert d["file"]["name"] == "محضر_اجتماع_المجلس.pdf"
    assert d["file"]["status"] == "pending_upload"
    assert d["file"]["kind"] == "pdf"
    assert d["upload"]["path"].isascii() and d["upload"]["path"].endswith(".pdf")
    assert d["upload"]["token"] and d["upload"]["url"]


def test_unsupported_type_rejected(client):
    r = start(client, "virus.exe")
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "unsupported_type"
    r = start(client, "بدون_امتداد")
    assert r.status_code == 400


def test_too_large_rejected_before_upload(client):
    r = start(client, size=2 * MB)  # The limit in tests is 1 MB
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "too_large"


def test_path_parts_removed_from_name(client):
    d = start(client, "../../etc/تقرير.pdf").json()
    assert d["file"]["name"] == "تقرير.pdf"


def test_extension_case_insensitive_and_kinds(client):
    assert start(client, "A.PDF").json()["file"]["kind"] == "pdf"
    assert start(client, "scan.JPG").json()["file"]["kind"] == "image"
    assert start(client, "ميزانية.xlsx").json()["file"]["kind"] == "xlsx"
    assert start(client, "لائحة.docx").json()["file"]["kind"] == "docx"


def test_complete_before_upload_fails(client):
    d = start(client).json()
    r = client.post(f"/api/files/{d['file']['id']}/complete")
    assert r.status_code == 409
    assert r.json()["detail"]["code"] == "not_uploaded"


def test_complete_after_upload(client, storage):
    d = start(client, size=1000).json()
    storage.put(d["upload"]["path"], 4321)
    r = client.post(f"/api/files/{d['file']['id']}/complete")
    assert r.status_code == 200
    assert r.json()["status"] == "uploaded"
    assert r.json()["size_bytes"] == 4321      # Actual size from storage, not the size the browser declared
    assert r.json()["uploaded_at"]
    # A second call changes nothing and returns no error
    r2 = client.post(f"/api/files/{d['file']['id']}/complete")
    assert r2.status_code == 200 and r2.json()["status"] == "uploaded"


def test_complete_rejects_file_bigger_than_declared_limit(client, storage):
    d = start(client, size=1000).json()      # Declared 1000 bytes...
    storage.put(d["upload"]["path"], 5 * MB)  # ...but uploaded 5 MB
    r = client.post(f"/api/files/{d['file']['id']}/complete")
    assert r.status_code == 413
    assert d["upload"]["path"] not in storage.objects          # Removed from storage
    got = client.get(f"/api/files/{d['file']['id']}").json()
    assert got["status"] == "failed" and got["error"] == "too_large"


def test_list_hides_pending_and_orders_newest_first(client, storage):
    a = start(client, "أول.pdf").json()
    b = start(client, "ثاني.pdf").json()
    start(client, "ما_انرفع.pdf")  # Stays pending
    for x in (a, b):
        storage.put(x["upload"]["path"], 10)
        client.post(f"/api/files/{x['file']['id']}/complete")
    names = [f["name"] for f in client.get("/api/files").json()]
    assert names == ["ثاني.pdf", "أول.pdf"]


def test_get_unknown_and_invalid_id(client):
    assert client.get("/api/files/00000000-0000-0000-0000-000000000000").status_code == 404
    assert client.post("/api/files/00000000-0000-0000-0000-000000000000/complete").status_code == 404
    assert client.get("/api/files/not-a-uuid").status_code == 422


def test_health(client):
    assert client.get("/api/health").json() == {"ok": True}
