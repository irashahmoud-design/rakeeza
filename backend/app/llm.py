"""معاملات العشوائية لطلبات OpenAI (مشتركة بين الاستخراج والتصنيف والقاضي).

نماذج التفكير (gpt-5 وgpt-6 وo1 وo3 وo4) ما تقبل temperature. ولو نموذج رفض معامل بخطأ 400
نعيد الطلب مرة بدونه، ونتذكر ذلك للنموذج (في الذاكرة فقط).
"""
import logging

log = logging.getLogger("rakeeza.llm")

REASONING_PREFIXES = ("gpt-5", "gpt-6", "o1", "o3", "o4")

_unsupported: dict[str, set[str]] = {}   # النموذج -> المعاملات اللي رفضها


def is_reasoning_model(model: str) -> bool:
    return model.startswith(REASONING_PREFIXES)


def sampling_kwargs(model: str, temperature: float, reasoning_effort: str) -> dict:
    out: dict = {}
    if not is_reasoning_model(model):
        out["temperature"] = temperature
    if reasoning_effort:
        out["reasoning"] = {"effort": reasoning_effort}
    return {k: v for k, v in out.items() if k not in _unsupported.get(model, ())}


def _rejected_param(error, sent: dict) -> str | None:
    """اسم المعامل (temperature أو reasoning) اللي رفضه الـAPI، أو None لو الخطأ لسبب ثاني."""
    text = f"{getattr(error, 'param', None) or ''} {error}".lower()
    if not any(w in text for w in ("unsupported", "not supported", "does not support", "unknown parameter")):
        return None
    return next((p for p in sent if p in text), None)


def create_response(client, *, model: str, temperature: float, reasoning_effort: str, **kwargs):
    """client.responses.create مع معاملات العشوائية، وإعادة واحدة لو المعامل غير مدعوم."""
    from openai import BadRequestError

    extra = sampling_kwargs(model, temperature, reasoning_effort)
    try:
        return client.responses.create(model=model, **kwargs, **extra)
    except BadRequestError as e:
        param = _rejected_param(e, extra)
        if not param:
            raise
        log.warning("model rejected parameter, retrying without it: %s", param)
        _unsupported.setdefault(model, set()).add(param)
        extra.pop(param)
        return client.responses.create(model=model, **kwargs, **extra)
