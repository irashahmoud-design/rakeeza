"""Check the OpenAI key and model before reading real files.

Run from backend/:  python -m scripts.check_openai

- If OPENAI_MODEL is empty: list the models available to the account.
- If set: transcribe an image with text and a number, and print the tokens used.
"""
import io
import re
import sys

from PIL import Image, ImageDraw, ImageFont

from app.config import get_settings
from app.transcribe import Transcriber

s = get_settings()
if not s.openai_api_key:
    sys.exit("OPENAI_API_KEY فاضي في .env")

from openai import OpenAI  # noqa: E402

client = OpenAI(api_key=s.openai_api_key)
try:
    ids = sorted(m.id for m in client.models.list())
except Exception as e:
    sys.exit(f"المفتاح ما اشتغل: {e}")
print("المفتاح شغال.")

if not s.openai_model:
    print("اكتبي اسم نموذج في .env بالشكل OPENAI_MODEL=... ، وهذي النماذج المتاحة لحسابك:")
    for i in ids:
        if i.startswith(("gpt", "o1", "o3", "o4")):
            print("  ", i)
    print("اختاري نموذجاً يقبل الصور وسعره قليل (راجعي صفحة الأسعار)، وشغّلي هذا السكربت مرة ثانية.")
    sys.exit(1)

if s.openai_model not in ids:
    sys.exit(f"النموذج {s.openai_model} مو في قائمة حسابك. شغّلي السكربت وOPENAI_MODEL فاضي عشان تشوفين القائمة.")

# Image with text and a number to check the model reads it
img = Image.new("RGB", (1000, 300), "white")
draw = ImageDraw.Draw(img)
try:
    font = ImageFont.load_default(size=56)
except TypeError:
    font = ImageFont.load_default()
draw.text((30, 40), "RAKEEZA TEST", fill="black", font=font)
draw.text((30, 160), "Total: 1,250,000 SAR", fill="black", font=font)
buf = io.BytesIO()
img.save(buf, "JPEG")

t = Transcriber(s)
try:
    text = t.transcribe(buf.getvalue(), 1)
except Exception as e:
    sys.exit(f"النموذج {s.openai_model} ما قدر يقرأ الصورة: {e}")

print("رد النموذج:", repr(text))
ok = "RAKEEZA" in text.upper() and "1250000" in re.sub(r"[ ,]", "", text)
u = t.last_usage
if u:
    print(f"التوكنات: إدخال {u.input_tokens}، إخراج {u.output_tokens} (لصورة صغيرة، والصفحة الكاملة أكثر)")
print("النتيجة:", "✅ النموذج يقرأ الصور" if ok else "⚠️ قرأ شي لكن مو مطابق، جرّبي نموذج ثاني")
sys.exit(0 if ok else 1)
