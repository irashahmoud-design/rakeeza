# الباك اند: الخطوات 1 إلى 5 (الرفع، ثم القراءة، ثم التصنيف، ثم البنود والبحث عن الصفحات المرشحة)

مجلد `app/guide/` حقك ما لمسته.

## الخطوة 1: الرفع والتخزين
1. الشاشة تطلب رابط رفع: `POST /api/files/upload-url` (ترسل اسم الملف وحجمه).
2. المتصفح يرفع الملف **مباشرة** لمخزن سوبابيس (عشان حد 4.5 ميجا في فيرسل).
3. الشاشة تبلّغ إن الرفع خلص: `POST /api/files/{id}/complete`.
4. `GET /api/files` القائمة، و`GET /api/files/{id}` ملف واحد.

الملفات المدعومة: PDF، PNG، JPG، Word (docx)، Excel (xlsx). الحد الأقصى 50 ميجا (`MAX_UPLOAD_MB`).
اسم الملف العربي ينحفظ في الجدول كما هو، لكن مسار التخزين رقم إنجليزي.

## الخطوة 2: قراءة الملفات صفحة صفحة
أول ما يخلص الرفع (`complete`) تبدأ القراءة **بالخلفية**، والرد يرجع للشاشة فوراً.

| نوع الملف | كيف يتقرأ | وش يصير "صفحة" |
|---|---|---|
| PDF | كل صفحة تتحول لصورة، وOpenAI يقرأ نصها | رقم الصفحة الحقيقي |
| صورة | OpenAI يقرأها | صفحة 1 |
| Excel | مكتبة بايثون (بدون OpenAI) | كل ورقة (sheet)، واسمها في `label` |
| Word | مكتبة بايثون (بدون OpenAI) | صفحة 1 (Word ما فيه صفحات ثابتة) |

النص ينحفظ في جدول `pages` (ملف، رقم صفحة، نص). حالة الملف تتغير: `uploaded` ثم `reading` ثم `read`، وإذا فشل: `failed` مع السبب في `error`.
الشاشة تعرض التقدم من `pages_read` و`page_count` في `GET /api/files`.

نقاط جديدة:
- `GET /api/files/{id}/pages`: نص كل صفحة.
- `POST /api/files/{id}/read`: يعيد قراءة الصفحات اللي فشلت فقط.
- `POST /api/files/{id}/read?force=true`: يمسح الصفحات ويقرأ الملف من الصفر (ويفيد إذا علّقت القراءة).

أكواد الأخطاء في `error`:
`failed_pages:3,5` (صفحات فشلت، أعيدي القراءة) | `too_many_pages` (أكثر من `MAX_PAGES`) | `invalid_pdf` | `encrypted_pdf` |
`invalid_image` | `invalid_docx` | `invalid_xlsx` | `missing_openai_config` | `download_failed` | `internal_error`

### الإعدادات الجديدة في `.env`
```
OPENAI_API_KEY=مفتاحك
OPENAI_MODEL=اسم النموذج
```
اسم النموذج تختارينه بعد ما تشغّلين `python -m scripts.check_openai` (يعرض النماذج المتاحة لحسابك).
باقي الإعدادات اختيارية، وقيمها الافتراضية في `app/config.py`: `MAX_PAGES` (150) و`READ_CONCURRENCY` (4) و`RENDER_DPI` (150)
و`OPENAI_DETAIL` (high) و`OPENAI_REASONING_EFFORT` و`OPENAI_VERBOSITY`.

## الخطوة 3: تصنيف الملفات
بعد ما يصير الملف `read` يتصنّف تلقائياً **بالخلفية**: نرسل لـOpenAI عينة من نصه (نص فقط بدون صور، حتى 12000 حرف)،
ويرجع تصنيف واحد ينحفظ في جدول `files` وتصير الحالة `classified`.

| الكود | المعنى |
|---|---|
| `governance` | حوكمة |
| `financial` | مالية |
| `other` | أخرى / تحتاج مراجعة |

`primary_category` الأساسي، و`secondary_category` الثانوي (حوكمة أو مالية، أو فاضي). ومعهم `doc_type` و`class_confidence`
(high / medium / low) و`class_reason` و`class_source` (ai / manual).
`needs_review` تصير true إذا التصنيف `other` أو الثقة `low`.
الملف اللي نصه أقل من 30 حرف ما ينرسل لـOpenAI: يتصنّف `other` والسبب `no_text`.

نقاط جديدة:
- `POST /api/files/{id}/classify`: يصنّف الملف مباشرة. ومع `?force=true` يعيد التصنيف.
- `PATCH /api/files/{id}/classification`: تصنيف يدوي، ترسلين `{"primary_category": "governance", "secondary_category": null}`.
- `GET /api/files?needs_review=true`: الملفات اللي تحتاج مراجعة.

**التصنيف اليدوي** ما ينكتب فوقه تلقائياً، إلا بـ`force=true` (في `classify` أو `read`).

أكواد `class_error` (الحالة والتصنيف القديم يبقون كما هم):
`missing_openai_config` (المفتاح أو النموذج ناقص) | `classify_failed` (فشل الاستدعاء، أعيدي `POST /classify`، ولو الملف `classified` أضيفي `?force=true`)

## الخطوة 4 و5: البنود المطلوب إثباتها والبحث عن الصفحات المرشحة
**الخطوة 4:** قائمة البنود من الدليل (`app/guide`): البنود اللي تقييمها مكتبي أو مكتبي+ميداني (159 بند: 148 شرط و11 مؤشر).
البنود الميدانية فقط (116) ما لها دليل في الملفات.

**الخطوة 5:** لكل بند نرجّع أفضل 8 صفحات مرشحة، بدمج بحثين (RRF):
- بحث نصي في Postgres على `norm_text` (نص بدون تشكيل وهمزات و"ال").
- بحث بالمعنى: embeddings من OpenAI (`text-embedding-3-small`) مخزنة في pgvector.

ما نحكم هنا هل البند متحقق، هذا في الخطوة 6. ندوّر فقط في الملفات `classified` المؤهلة للمعيار، وملفات `other` ما تدخل أبداً.
ملفات المصدر الأساسي للمعيار تاخذ تعزيز بسيط.

الصفحات تنفهرس تلقائياً بعد التصنيف. لو فشل OpenAI يبقى `embedding` فاضي والبحث النصي شغّال.

| الجدول | الجديد |
|---|---|
| `pages` | `norm_text` و`tsv` (بحث نصي)، و`embedding` و`embedding_model` و`indexed_at` |
| `requirement_index` | جدول جديد: متجه كل بند من الدليل، وينحسب من جديد لو تغيّر نص البند |

نقاط جديدة:
- `GET /api/requirements?standard=S1|S2|S3&include_field=false`: قائمة البنود.
- `GET /api/requirements/{code}/candidates?k=8`: الصفحات المرشحة للبند.
- `POST /api/files/{id}/index`: يفهرس صفحات ملف (يكمّل الناقص بس).

scripts (ما تحتاج سيرفر):
- `python -m scripts.build_index`: يفهرس البنود وصفحات الملفات. **الصفحات المقروءة قبل هالخطوة تنفهرس به.**
- `python -m scripts.smoke_retrieve`: تجربة البحث على 6 بنود.

## التشغيل
1. `pip install -r requirements.txt`
2. `python -m scripts.setup` (ينشئ الجداول الجديدة، ويمكن إعادته)
3. `python -m scripts.check_openai` (يفحص المفتاح والنموذج)
4. `uvicorn app.main:app --reload --port 8000`
5. تجربة حقيقية: `python -m scripts.smoke_read "مسار ملف PDF صغير"` والسيرفر شغّال
6. تصنيف الملفات المقروءة: `python -m scripts.smoke_classify` والسيرفر شغّال
7. الفهرسة ثم تجربة البحث: `python -m scripts.build_index` ثم `python -m scripts.smoke_retrieve`

## ملاحظات مهمة
- **تكلفة:** كل صفحة PDF تُرسل لـOpenAI كصورة. جرّبي بملفات صغيرة أول.
- **الخصوصية:** نرسل صور الصفحات لـOpenAI مع `store=false` (ما يحتفظون بنسخة في حسابنا). قبل ما نشغّل المنتج لجمعيات حقيقية نقرر موضوع الموافقة والاحتفاظ بالبيانات.
- **التشغيل بالخلفية:** الحين يشتغل داخل السيرفر نفسه (BackgroundTasks)، وهذا يكفي للتجربة المحلية. قبل النشر على فيرسل نبدّله بطابور مهام (القارئ `app/reader.py` ما يتغير، يتغير بس اللي يشغّله).
- إذا السيرفر وقف أثناء القراءة، الملف يبقى `reading`. استخدمي `POST /api/files/{id}/read?force=true`.
- ما فيه تسجيل دخول للـAPI بعد.

## الاختبارات
تحتاج Postgres محلي (قاعدة بترميز UTF8):

```
pip install -r requirements-dev.txt
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/rakeeza_test pytest
```

96 اختبار (44 منها تشتغل بدون قاعدة، والباقي ينتخطّى لو ما فيه `TEST_DATABASE_URL`، واللي يحتاج pgvector ينتخطّى لو مو متوفر): الرفع، وقراءة PDF وصور وWord وExcel، وفشل الصفحات وإكمالها، وحالات الخطأ، وشكل طلب OpenAI، والتصنيف التلقائي واليدوي، وتطبيع النص، والبنود، والفهرسة والبحث.
OpenAI نفسه في الاختبارات وهمي، فالقراءة الحقيقية تنختبر بـ`scripts.smoke_read`، والتصنيف بـ`scripts.smoke_classify`.
