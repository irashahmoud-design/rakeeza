import io
import json

import httpx
import pytest
from docx import Document

from app.classify import MAX_SAMPLE_CHARS, PROMPT, ClassifyError, build_sample, get_classifier
from app.main import app

from .test_reader import _openai_response, info, upload, use_reader

UNKNOWN = "00000000-0000-0000-0000-000000000000"
TEXT = "محضر اجتماع مجلس الإدارة الثالث وفيه اعتماد الميزانية السنوية للجمعية"


# ---------------------------------------------------------------- helpers
def make_docx(text=TEXT):
    d = Document()
    d.add_paragraph(text)
    buf = io.BytesIO()
    d.save(buf)
    return buf.getvalue()


def answer(primary="governance", secondary="none", confidence="high", doc_type="محضر اجتماع", reason="ذكر محضر الاجتماع"):
    return json.dumps(
        {"primary_category": primary, "secondary_category": secondary, "doc_type": doc_type,
         "confidence": confidence, "reason": reason},
        ensure_ascii=False,
    )


class FakeOpenAI:
    """Real OpenAI client over MockTransport. self.reply can change between requests."""

    def __init__(self, reply=None, on_call=None):
        from openai import OpenAI

        self.reply = reply or httpx.Response(200, json=_openai_response(answer()))
        self.on_call = on_call
        self.seen = []
        self.client = OpenAI(
            api_key="k", base_url="http://mock/v1", max_retries=0,
            http_client=httpx.Client(transport=httpx.MockTransport(self._handle)),
        )

    def _handle(self, request):
        self.seen.append((request.url.path, json.loads(request.content)))
        if self.on_call:
            self.on_call()
        return httpx.Response(self.reply.status_code, content=self.reply.content, headers=self.reply.headers)

    def say(self, text, status="completed"):
        self.reply = httpx.Response(200, json=_openai_response(text, status=status))
        return self

    def fail(self):
        self.reply = httpx.Response(500, json={"error": {"message": "boom"}})
        return self


def use_classifier(classifier):
    app.dependency_overrides[get_classifier] = lambda: classifier


@pytest.fixture
def read_file(client, storage, make_reader):
    """A read Word file (status=read), not classified yet."""

    def _make(name="محضر.docx", text=TEXT):
        use_reader(make_reader())
        fid = upload(client, storage, name, make_docx(text))
        assert info(client, fid)["status"] == "read"
        return fid

    return _make


def classify(client, fid, force=False):
    return client.post(f"/api/files/{fid}/classify", params={"force": force})


def patch(client, fid, primary, secondary=None):
    return client.patch(
        f"/api/files/{fid}/classification",
        json={"primary_category": primary, "secondary_category": secondary},
    )


def page(n, text="", label=None):
    return {"page_number": n, "label": label, "text": text}


# ---------------------------------------------------------------- sample
def test_sample_truncates_first_three_pages_only():
    s = build_sample("ملف.pdf", "pdf", 6, [page(i, ch * 3000) for i, ch in enumerate("ABCDEF", start=1)])
    assert "ملف.pdf" in s and "File type: pdf" in s and "Page count: 6" in s
    assert "A" * 2500 in s and "A" * 2501 not in s
    assert "C" * 2500 in s
    assert "DD" not in s and "EE" not in s and "FF" not in s  # 6 pages is not a long file


def test_sample_adds_middle_and_last_for_long_files():
    s = build_sample("x.pdf", "pdf", 7, [page(i, ch * 2000) for i, ch in enumerate("ABCDEFG", start=1)])
    assert "D" * 1500 in s and "D" * 1501 not in s  # Page 4 is the middle of 7
    assert "G" * 1500 in s and "G" * 1501 not in s
    assert "EE" not in s and "FF" not in s


def test_sample_lists_all_sheet_names():
    s = build_sample("م.xlsx", "xlsx", 5, [page(i, "نص", f"ورقة{i}") for i in range(1, 6)])
    assert "Sheet names: ورقة1 | ورقة2 | ورقة3 | ورقة4 | ورقة5" in s


def test_sample_has_max_length():
    s = build_sample("x.xlsx", "xlsx", 200, [page(i, "ن" * 5000, "ورقة طويلة الاسم " + str(i)) for i in range(1, 201)])
    assert len(s) == MAX_SAMPLE_CHARS


# ---------------------------------------------------------------- OpenAI request
def test_openai_request_shape(make_classifier):
    fake = FakeOpenAI()
    c = make_classifier(fake.client, openai_model="my-model", eval_temperature=0.0)
    out = c.classify(build_sample("تقرير سنوي.pdf", "pdf", 1, [page(1, TEXT)]))
    assert out["primary"] == "governance" and out["secondary"] is None and out["needs_review"] is False

    path, body = fake.seen[0]
    assert path == "/v1/responses"
    assert body["model"] == "my-model" and body["store"] is False and body["max_output_tokens"] == 600
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["name"] == "file_classification" and fmt["strict"] is True
    assert fmt["schema"]["additionalProperties"] is False
    assert set(fmt["schema"]["required"]) == set(fmt["schema"]["properties"])
    content = body["input"][0]["content"]
    assert content[0]["text"] == PROMPT and "تقرير سنوي.pdf" in content[1]["text"]
    assert all(x["type"] == "input_text" for x in content)  # No images
    assert "reasoning" not in body and body["temperature"] == 0.0

    c = make_classifier(fake.client, openai_reasoning_effort="low")
    c.classify("نص")
    assert fake.seen[1][1]["reasoning"] == {"effort": "low"}


def test_bad_openai_answers_raise(make_classifier):
    fake = FakeOpenAI()
    c = make_classifier(fake.client)
    for text, status in [(answer(), "incomplete"), ("مو JSON", "completed"), ("[]", "completed"),
                         (answer(primary="غريب"), "completed"), ("", "completed")]:
        fake.say(text, status)
        with pytest.raises(ClassifyError):
            c.classify("نص")

    refusal = _openai_response("")
    refusal["output"][0]["content"] = [{"type": "refusal", "refusal": "no"}]
    fake.reply = httpx.Response(200, json=refusal)
    with pytest.raises(ClassifyError):
        c.classify("نص")


# ---------------------------------------------------------------- storage
def test_financial_with_governance_secondary(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI().say(answer("financial", "governance", doc_type="ميزانية", reason="فيه أرقام"))
    use_classifier(make_classifier(fake.client))
    r = classify(client, fid)
    f = r.json()
    assert r.status_code == 200 and f["status"] == "classified"
    assert (f["primary_category"], f["secondary_category"]) == ("financial", "governance")
    assert f["doc_type"] == "ميزانية" and f["class_reason"] == "فيه أرقام" and f["class_confidence"] == "high"
    assert f["class_source"] == "ai" and f["needs_review"] is False and f["class_error"] is None and f["classified_at"]


def test_low_confidence_needs_review(client, read_file, make_classifier):
    fid = read_file()
    use_classifier(make_classifier(FakeOpenAI().say(answer("governance", confidence="low")).client))
    f = classify(client, fid).json()
    assert f["primary_category"] == "governance" and f["needs_review"] is True


def test_other_needs_review_and_has_no_secondary(client, read_file, make_classifier):
    fid = read_file()
    use_classifier(make_classifier(FakeOpenAI().say(answer("other", "financial")).client))
    f = classify(client, fid).json()
    assert f["primary_category"] == "other" and f["secondary_category"] is None and f["needs_review"] is True


def test_secondary_equal_to_primary_is_stored_null(client, read_file, make_classifier):
    fid = read_file()
    use_classifier(make_classifier(FakeOpenAI().say(answer("financial", "financial")).client))
    f = classify(client, fid).json()
    assert f["primary_category"] == "financial" and f["secondary_category"] is None


def test_no_text_does_not_call_openai(client, read_file, make_classifier):
    fid = read_file(text="قصير")
    fake = FakeOpenAI()
    use_classifier(make_classifier(fake.client))
    f = classify(client, fid).json()
    assert fake.seen == []
    assert f["status"] == "classified" and f["primary_category"] == "other" and f["class_confidence"] == "low"
    assert f["class_reason"] == "no_text" and f["needs_review"] is True and f["class_source"] == "ai"


def test_openai_failure_keeps_read_then_succeeds(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI().fail()
    use_classifier(make_classifier(fake.client))
    r = classify(client, fid)
    assert r.status_code == 200 and r.json()["class_error"] == "classify_failed"
    assert r.json()["status"] == "read" and r.json()["primary_category"] is None

    fake.say(answer())
    f = classify(client, fid).json()
    assert f["status"] == "classified" and f["class_error"] is None


def test_openai_failure_keeps_old_classification(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI().say(answer("financial"))
    use_classifier(make_classifier(fake.client))
    classify(client, fid)
    fake.fail()
    f = classify(client, fid, force=True).json()
    assert f["status"] == "classified" and f["primary_category"] == "financial" and f["class_error"] == "classify_failed"


def test_missing_openai_config(client, read_file, make_classifier):
    fid = read_file()
    for overrides in ({"openai_api_key": ""}, {"openai_model": ""}):
        use_classifier(make_classifier(FakeOpenAI().client, **overrides))
        f = classify(client, fid).json()
        assert f["class_error"] == "missing_openai_config" and f["status"] == "read"


# ---------------------------------------------------------------- manual classification
def test_manual_is_kept_until_force(client, read_file, make_classifier):
    fid = read_file()
    r = patch(client, fid, "financial", "governance")
    f = r.json()
    assert r.status_code == 200 and f["status"] == "classified" and f["class_source"] == "manual"
    assert (f["primary_category"], f["secondary_category"]) == ("financial", "governance")
    assert f["needs_review"] is False and f["classified_at"]

    fake = FakeOpenAI()
    classifier = make_classifier(fake.client)
    use_classifier(classifier)
    classifier.process(fid)  # Automatic: does not overwrite it
    f = info(client, fid)
    assert fake.seen == [] and f["class_source"] == "manual" and f["primary_category"] == "financial"

    f = classify(client, fid, force=True).json()
    assert len(fake.seen) == 1 and f["class_source"] == "ai" and f["primary_category"] == "governance"


def test_manual_clears_review_and_error(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI().say(answer("other"))
    use_classifier(make_classifier(fake.client))
    assert classify(client, fid).json()["needs_review"] is True
    fake.fail()
    assert classify(client, fid, force=True).json()["class_error"] == "classify_failed"
    f = patch(client, fid, "governance").json()
    assert f["needs_review"] is False and f["class_error"] is None and f["secondary_category"] is None


def test_manual_during_ai_call_is_not_overwritten(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI(on_call=lambda: patch(client, fid, "financial"))
    make_classifier(fake.client).process(fid)
    f = info(client, fid)
    assert len(fake.seen) == 1 and f["class_source"] == "manual" and f["primary_category"] == "financial"


def test_invalid_manual_combinations(client, read_file):
    fid = read_file()
    for primary, secondary in [("governance", "governance"), ("financial", "financial"), ("other", "governance"),
                               ("governance", "other"), ("governance", "none"), ("غريب", None), (None, None)]:
        assert patch(client, fid, primary, secondary).status_code == 422
    assert info(client, fid)["status"] == "read"


# ---------------------------------------------------------------- endpoint rules
def test_conflicts_and_unknown(client, read_file, make_classifier):
    # The file is read before the classifier is enabled, since upload now reads and classifies in the same request
    fid = read_file()
    use_classifier(make_classifier(FakeOpenAI().client))
    assert classify(client, UNKNOWN).status_code == 404
    assert patch(client, UNKNOWN, "governance").status_code == 404

    d = client.post("/api/files/upload-url", json={"filename": "a.pdf", "size": 10}).json()
    for r in (classify(client, d["file"]["id"]), classify(client, d["file"]["id"], force=True),
              patch(client, d["file"]["id"], "governance")):
        assert r.status_code == 409 and r.json()["detail"]["code"] == "not_read"

    assert classify(client, fid).status_code == 200
    r = classify(client, fid)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_classified"
    assert classify(client, fid, force=True).status_code == 200


def test_read_endpoint_treats_classified_as_read(client, read_file, make_classifier):
    fid = read_file()
    fake = FakeOpenAI()
    use_classifier(make_classifier(fake.client))
    patch(client, fid, "financial")

    r = client.post(f"/api/files/{fid}/read")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_read"

    # force re-reads and passes force to the classifier, so it overwrites the manual class
    assert client.post(f"/api/files/{fid}/read?force=true").status_code == 202
    f = info(client, fid)
    assert f["status"] == "classified" and f["class_source"] == "ai" and f["primary_category"] == "governance"


def test_needs_review_filter(client, read_file, make_classifier):
    a, b = read_file("أ.docx"), read_file("ب.docx")
    fake = FakeOpenAI().say(answer("other"))
    use_classifier(make_classifier(fake.client))
    classify(client, a)
    fake.say(answer("governance"))
    classify(client, b)
    ids = lambda q: [f["id"] for f in client.get(f"/api/files{q}").json()]  # noqa: E731
    assert ids("?needs_review=true") == [a]
    assert ids("?needs_review=false") == [b]
    assert set(ids("")) == {a, b}


def test_full_chain_ends_classified(client, storage, make_reader, make_classifier):
    use_reader(make_reader())
    fake = FakeOpenAI()
    use_classifier(make_classifier(fake.client))
    fid = upload(client, storage, "محضر المجلس.docx", make_docx())
    f = info(client, fid)
    assert f["status"] == "classified" and f["primary_category"] == "governance" and f["pages_read"] == 1
    assert len(fake.seen) == 1 and "محضر المجلس.docx" in fake.seen[0][1]["input"][0]["content"][1]["text"]


def test_failed_reading_is_not_classified(client, storage, make_reader, make_classifier):
    use_reader(make_reader())
    fake = FakeOpenAI()
    use_classifier(make_classifier(fake.client))
    f = info(client, upload(client, storage, "خربان.docx", b"nope"))
    assert f["status"] == "failed" and f["primary_category"] is None and fake.seen == []
