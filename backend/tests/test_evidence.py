import json

import httpx
import pytest

from app.config import get_settings
from app.evidence import PROMPT, ExtractionError, Extractor, build_input
from app.evaluate import conditions

from .test_reader import _openai_response

REQ = conditions()[0]


def page(n, text="نص الصفحة", name="محضر.pdf", doc_type="محضر اجتماع"):
    return {"file_name": name, "doc_type": doc_type, "primary_category": "governance", "page_number": n, "text": text}


def reply(verdict="found", evidence=None):
    return json.dumps({"verdict": verdict, "evidence": evidence or []}, ensure_ascii=False)


def evidence(ref="P1", quote="اقتباس حرفي من الصفحة", kind="proves", why="سبب"):
    return {"page_ref": ref, "quote": quote, "kind": kind, "why": why}


def make(text, status="completed", seen=None, **overrides):
    from openai import OpenAI

    def handler(request):
        if seen is not None:
            seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json=_openai_response(text, status=status))

    client = OpenAI(api_key="k", base_url="http://mock/v1", max_retries=0,
                    http_client=httpx.Client(transport=httpx.MockTransport(handler)))
    base = {"eval_strictness": "strict", "openai_reasoning_effort": "", "openai_model": "main-model", "eval_model": "", "eval_temperature": 0.0}
    return Extractor(get_settings().model_copy(update={**base, **overrides}), client=client)


def test_conditions_exclude_metrics():
    assert len(conditions()) == 148
    assert {r["standard_code"] for r in conditions(["S2"])} == {"S2"}


def test_request_shape():
    seen = []
    make(reply(), seen=seen).extract(REQ, [page(1), page(2)])
    path, body = seen[0]
    assert path == "/v1/responses"
    assert body["model"] == "main-model" and body["store"] is False and body["max_output_tokens"] == 1500
    fmt = body["text"]["format"]
    assert fmt["type"] == "json_schema" and fmt["strict"] is True
    item = fmt["schema"]["properties"]["evidence"]["items"]
    for schema in (fmt["schema"], item):
        assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    content = body["input"][0]["content"]
    assert content[0]["text"] == PROMPT and "=== P1 | file: محضر.pdf" in content[1]["text"]
    assert all(c["type"] == "input_text" for c in content)
    assert "reasoning" not in body and body["temperature"] == 0.0


def test_eval_model_and_reasoning():
    seen = []
    make(reply(), seen=seen, eval_model="eval-model", openai_reasoning_effort="low").extract(REQ, [page(1)])
    assert seen[0][1]["model"] == "eval-model" and seen[0][1]["reasoning"] == {"effort": "low"}


def test_input_lists_requirement_and_pages():
    text = build_input(REQ, [page(i, name=f"ملف{i}.pdf") for i in range(1, 9)])
    for field in ("code", "text", "how_to_verify", "expected_evidence", "satisfied_when", "domain"):
        assert REQ[field] in text
    for i in range(1, 9):
        assert f"=== P{i} | file: ملف{i}.pdf | type: محضر اجتماع | category: governance | page: {i} ===" in text
    assert "P9" not in text


def test_input_has_today():
    from datetime import date

    assert f"today (Gregorian): {date.today().isoformat()}" in build_input(REQ, [page(1)])


def test_input_truncates_pages_and_marks_assessment():
    text = build_input(REQ, [page(1, "ن" * 4000, doc_type=None)])
    assert "ن" * 3500 in text and "ن" * 3501 not in text and "type: -" in text
    assert "assessment: desk\n" in build_input({**REQ, "field_too": False}, [page(1)])
    assert "assessment: desk+field\n" in build_input({**REQ, "field_too": True}, [page(1)])


def test_parsing():
    parsed, usage = make(reply("partial", [evidence(" P2 ", "  اقتباس  ", "mentions")])).extract(REQ, [page(1)])
    assert parsed == {"verdict": "partial",
                      "evidence": [{"page_ref": "P2", "quote": "اقتباس", "kind": "mentions", "why": "سبب"}]}
    assert usage.input_tokens == 10 and usage.output_tokens == 5


def test_bad_answers_raise():
    for text, status in [(reply(), "incomplete"), ("مو JSON", "completed"), ("[]", "completed"),
                         ('{"verdict": "found"}', "completed"), (reply("غريب"), "completed"),
                         (reply("found", [evidence(kind="x")]), "completed"), ("", "completed")]:
        with pytest.raises(ExtractionError):
            make(text, status).extract(REQ, [page(1)])
