import json

import httpx
import pytest

from app import llm
from app.llm import create_response, sampling_kwargs

from .test_reader import _openai_response


@pytest.fixture(autouse=True)
def clean_memory():
    llm._unsupported.clear()
    yield
    llm._unsupported.clear()


def client(handler):
    from openai import OpenAI

    return OpenAI(api_key="k", base_url="http://mock/v1", max_retries=0,
                  http_client=httpx.Client(transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize("model", ["gpt-4.1", "gpt-4.1-mini", "gpt-4o", "gpt-4o-mini"])
def test_models_with_temperature(model):
    assert sampling_kwargs(model, 0.0, "") == {"temperature": 0.0}


@pytest.mark.parametrize("model", ["gpt-5", "gpt-5-mini", "gpt-5.4", "gpt-5.5", "gpt-6-sol", "gpt-6.2-astra", "o1", "o3", "o4-mini"])
def test_models_without_temperature(model):
    assert sampling_kwargs(model, 0.0, "") == {}
    assert sampling_kwargs(model, 0.0, "low") == {"reasoning": {"effort": "low"}}


def make_api(reject, message="Unsupported parameter: '{}' is not supported with this model."):
    """Fake API that rejects chosen parameters with a 400."""
    seen = []

    def handler(request):
        body = json.loads(request.content)
        seen.append(body)
        for p in reject:
            if p in body:
                return httpx.Response(400, json={"error": {"message": message.format(p), "param": p,
                                                           "type": "invalid_request_error"}})
        return httpx.Response(200, json=_openai_response("تم"))

    return client(handler), seen


def call(c, model="gpt-4.1", effort=""):
    return create_response(c, model=model, temperature=0.0, reasoning_effort=effort, input="x")


def test_retries_once_without_rejected_param_and_remembers():
    c, seen = make_api(["temperature"])
    assert call(c).output_text == "تم"
    assert "temperature" in seen[0] and "temperature" not in seen[1] and len(seen) == 2
    call(c)
    assert len(seen) == 3 and "temperature" not in seen[2]      # Remembered
    assert sampling_kwargs("gpt-4.1-mini", 0.0, "") == {"temperature": 0.0}  # Another model is unaffected


def test_rejected_reasoning_is_dropped():
    c, seen = make_api(["reasoning"])
    assert call(c, effort="low").output_text == "تم"
    assert "reasoning" in seen[0] and "reasoning" not in seen[1] and seen[1]["temperature"] == 0.0


def test_other_400_errors_are_raised_without_retry():
    from openai import BadRequestError

    c, seen = make_api(["temperature"], message="Invalid schema for response_format")
    with pytest.raises(BadRequestError):
        call(c)
    assert len(seen) == 1 and llm._unsupported == {}


def test_only_one_retry():
    from openai import BadRequestError

    c, seen = make_api(["temperature", "reasoning"])
    with pytest.raises(BadRequestError):
        call(c, effort="low")
    assert len(seen) == 2
