# الباك اند والواجهة: الخطوات 1 إلى 12 (الرفع، القراءة، التصنيف، البنود والبحث، الأدلة والتحقق، الدرجات، وبيانات الشاشة)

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

## الخطوة 6 و7: استخراج الأدلة والتحقق من الاقتباسات
**الخطوة 6:** لكل شرط مكتبي (148، بدون المؤشرات المالية) نرسل لـOpenAI نص البند والصفحات المرشحة (نص فقط)، فيرجّع الأدلة:
صفحة واقتباس حرفي ونوعه (`proves` يثبت، `mentions` يذكر فقط). النموذج يلقى الأدلة بس، وما يحكم بالامتثال.

**الخطوة 7:** بايثون يتأكد أن الاقتباس موجود فعلاً في الصفحة (`app/verify.py`): `exact` حرفي، `approx` تشابه 88 أو أكثر، `none` غير موجود.
لو الاقتباس حرفياً في صفحة مرشحة ثانية نصحّح الصفحة (`page_corrected`).
انتبهي: `approx` تتحمل فرق حرف، لكن كل أرقام الاقتباس لازم تكون في الصفحة. راجعيها قبل الاعتماد عليها.

| status | المعنى |
|---|---|
| `evidence_found` | فيه دليل متحقق منه يثبت الشرط، ورضي عنه القاضي |
| `partial` | فيه دليل متحقق منه لكنه جزئي أو يذكر الموضوع فقط |
| `no_evidence` | ما لقينا دليل متحقق منه. **غياب الدليل لا يعني عدم الالتزام** |
| `error` | فشل البند، ويعاد بـ `--resume` |

`note`: `no_candidates` (ما فيه صفحات مرشحة) | `quotes_unverified` (النموذج رجّع اقتباسات وما تحقق منها شي) | `downgraded_by_judge` (كان يثبت ونزّله القاضي)

الجداول الجديدة: `evaluation_runs` (كل تشغيل) و`requirement_results` (نتيجة كل بند) و`evidence` (الأدلة، حتى غير المتحققة).

نقاط جديدة:
- `POST /api/evaluations`: يبدأ تقييم بالخلفية. اختياري: `{"standards": ["S1"], "limit": 5}`. **له تكلفة، وما فيه تسجيل دخول بعد.**
- `GET /api/evaluations/latest` و`GET /api/evaluations/{id}`: الحالة والتقدم والعدادات.
- `GET /api/evaluations/{id}/results?standard=&status=`: قائمة النتائج.
- `GET /api/evaluations/{id}/results/{code}`: نتيجة البند وأدلته.

scripts (ما يحتاج سيرفر):
`python -m scripts.run_evaluation [--standard S1|S2|S3] [--limit N] [--resume RUN_ID] [--workers 4]`
أو بنود محددة فقط: `--codes S1-P01-C1,S1-P02-C1` (يتجاهل `--standard` و`--limit`، وتقريره `reports/codes_report.md`).
ويكتب التقرير في `reports/evaluation_report.md` (مو داخل git).

إعدادات اختيارية: `EVAL_MODEL` (فاضي = نفس `OPENAI_MODEL`) و`EVAL_WORKERS` (4).
البحث النصي صار يوسّع الكلمات بمرادفات (مثل ميزانية وموازنة) من `SYNONYM_GROUPS` في `app/textnorm.py`.

### الخطوة 6ب: القاضي
التحقق يثبت أن الاقتباس موجود، مو أنه يثبت الشرط. فكل دليل `proves` متحقق منه ينعرض لحاله على قاضٍ ثانٍ (`app/judge.py`)
يفحص: نفس الجهة؟ نفس الفعل تم؟ نفس المستند والفترة؟ كل الأجزاء مغطاة؟ وأي قرار غير `satisfies` ينزّل الدليل إلى `mentions`.
لو فشل استدعاء القاضي ينزل الدليل احتياطاً (`judge_decision = error`).

أعمدة جديدة في `evidence`: `judge_decision` (satisfies / partial / does_not_satisfy / error، وفاضي = ما انعرض عليه)
و`judge_reason` و`final_kind` (النوع بعد القاضي). وتظهر في `GET /api/evaluations/{id}/results/{code}`.

الصفحات المكررة (نسخ نفس الملف) تنحذف قبل الاستخراج، وتتعلّم في `candidates` بـ `"duplicate": true`.

لاختبار القاضي على أدلة صحيحة وضعيفة: `python -m scripts.make_test_docs <مجلد>` ينشئ 5 ملفات `TEST_` تجريبية للرفع.

إعداد اختياري: `JUDGE_MODEL` (فاضي = `EVAL_MODEL` ثم `OPENAI_MODEL`). القاضي له تكلفة إضافية لكل دليل `proves`.

### الخطوة 6د: تشديد القاضي
- تاريخ اليوم ينرسل للاستخراج وللقاضي، وقاعدة جديدة في الاستخراج: لو الشرط يذكر فترة أو آخر تحديث والصفحة ما فيها تاريخ داخلها فالدليل `mentions`.
- القاضي يعدّد أجزاء الشرط في `judge_parts` (`[{part, covered}]`)، وأي جزء غير مغطى يحوّل `satisfies` إلى `partial`.
- الاقتباس ينقص عند 600 حرف قبل التحقق (300 كانت تقطع أدلة صحيحة).
- **حدود معروفة:** القاضي ما زال يخطئ أحياناً في الفترة والأجزاء، فالنتائج تحتاج مراجعة بشرية قبل الاعتماد.

### الخطوة 6هـ: ثبات القاضي ونموذجه
- `app/llm.py` يثبّت العشوائية: `temperature=0` للاستخراج والتصنيف والقاضي. نماذج التفكير (gpt-5 وgpt-6 وo1 وo3 وo4) ما تقبلها فما تنرسل لها.
  ولو نموذج رفض معامل نعيد الطلب مرة بدونه.
- السنة المالية الحالية = السنة الميلادية لتاريخ اليوم، إلا إذا الشرط قال غير ذلك.
- `python -m scripts.judge_bench --models a,b --repeats 3 [--append]` يقيس دقة القاضي وثباته على حالات `scripts/judge_cases.py` (له تكلفة: حده 400 استدعاء و1.5 دولار، وما يعيد نموذج خلص، ولازم سعر النموذج في `PRICES`).
- نتيجة القياس: `gpt-4.1` للقاضي هو الأفضل (40/40 وبدون تذبذب، على 9 حالات وهمية فقط).

إعدادات اختيارية: `JUDGE_MODEL` و`JUDGE_REASONING_EFFORT` (للقاضي فقط) و`EVAL_TEMPERATURE` و`JUDGE_TEMPERATURE` (0).

### الخطوة 13: مستوى الصرامة
`EVAL_STRICTNESS` يتحكم في نص الاستخراج والقاضي معاً: `strict` (الافتراضي) أو `balanced` (اختلاف الصياغة والمرادفات ما يرفض دليل صحيح).
**`balanced` غير موصى به الحين:** في القياس سرّب حالات فترة وأجزاء (مثل اعتبار 2025 السنة الحالية)، وstrict نجح أصلاً في 26 من 27 حالة صياغة مختلفة.
القياس: `python -m scripts.judge_bench --strictness strict,balanced --repeats 3` (النموذج من `JUDGE_MODEL`، وله تكلفة). التوصية بـ balanced فقط لو ما انقلبت أي حالة رفض.

## الخطوة 8: الدرجات (مبدئية)
`app/scoring.py` يحسب من بنية الدليل (قراءة فقط) على 100: سقف المكتبي 64.4، والمكتبي+الميداني 6.5، والميداني 29.1.
- الشروط اللي تتشارك خلية درجة وحدة مجموعة وحدة، ونقاطها تنحسب مرة وحدة. النقاط = درجة المجموعة × وزن المعيار × وزن القسم.
- المجموعة تكسب لو صفها الأول مكتبي وكل صفوفها المكتبية `evidence_found`. الميداني و"مكتبي+ميداني" داخلها ينتظر الزيارة وما يمنع.
- `partial` و`no_evidence` ما يكسبون شي، والمجموعات اللي أولها ميداني أو مكتبي+ميداني تكسب صفر الحين.
- المؤشرات المالية (20 نقطة) ما تُحسب بعد: `metrics = {"status": "pending", "max": 20.0}`.
- الحساب يفترض أن إثبات الشرط = كسب درجته. بعض شروط الدليل جوابها "نعم" سلبي أو مجرد انتقال لسؤال ثاني، وهذي ما تتعالج بعد.

## الخطوة 9: بيانات الشاشة
- `GET /api/evaluations/latest/dashboard` (آخر تشغيل `done`، و404 `no_completed_evaluation`) و`GET /api/evaluations/{id}/dashboard`.
  انتبهي: latest ياخذ آخر تشغيل انتهى حتى لو كان محدود بـ `--codes` أو `--limit`.
- الأدلة اللي تظهر هي المتحقق منها فقط، ونص الصفحات يرجع فقط للملفات اللي لها أدلة. أوقات السجل بتوقيت الرياض.
- `python -m scripts.export_dashboard [--run RUN_ID]` يكتب `reports/dashboard_sample.json`.
- إعداد اختياري: `ASSOCIATION_NAME` (الافتراضي "الجمعية").

## الخطوة 12: الواجهة
من مجلد backend: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --port 8000` ثم افتحي **http://localhost:8000/**

- `static/index.html` النسخة العاملة (كل تعديل فيها معلّم `RK-API`)، و`static/_original/` النسخة المعتمدة بدون أي تعديل.
- الصفحة تجيب بياناتها من `GET /api/dashboard/current` (الملف الحي: آخر نتيجة لكل شرط عبر كل التشغيلات)، ولو ما وصلت للباك تعرض العينة `KD_SAMPLE`.
- الرفع من الواجهة حقيقي: رابط رفع موقّع، ثم رفع مباشر للمخزن، ثم قراءة وتصنيف وفهرسة، ثم تقييم. **له تكلفة OpenAI**: رفع لمتطلب محدد يقيّم شرط واحد، والرفع العام يقيّم حتى 30 شرط.
- `POST /api/evaluations` صار يقبل `{"codes": ["S1-P01-C1"]}`.
- `python -m scripts.check_ui_contract`: هل بيانات الباك بنفس شكل عينة الواجهة.
- `python -m scripts.smoke_ui`: فحص الصفحة في متصفح (للتطوير: `pip install playwright` ثم `playwright install chromium`، أو يستخدم Edge الموجود).

## التشغيل
1. `pip install -r requirements.txt`
2. `python -m scripts.setup` (ينشئ الجداول الجديدة، ويمكن إعادته)
3. `python -m scripts.check_openai` (يفحص المفتاح والنموذج)
4. `uvicorn app.main:app --reload --port 8000`
5. تجربة حقيقية: `python -m scripts.smoke_read "مسار ملف PDF صغير"` والسيرفر شغّال
6. تصنيف الملفات المقروءة: `python -m scripts.smoke_classify` والسيرفر شغّال
7. الفهرسة ثم تجربة البحث: `python -m scripts.build_index` ثم `python -m scripts.smoke_retrieve`
8. استخراج الأدلة: `python -m scripts.run_evaluation --standard S1 --limit 5` للتجربة، وبدون معاملات للكل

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

239 اختبار (171 منها تشتغل بدون قاعدة، والباقي ينتخطّى لو ما فيه `TEST_DATABASE_URL`، واللي يحتاج pgvector ينتخطّى لو مو متوفر): الرفع، وقراءة PDF وصور وWord وExcel، وفشل الصفحات وإكمالها، وحالات الخطأ، وشكل طلب OpenAI، والتصنيف التلقائي واليدوي، وتطبيع النص، والبنود، والفهرسة والبحث، واستخراج الأدلة والتحقق من الاقتباسات، والقاضي، والدرجات، وبيانات الشاشة، وقياس القاضي، والتنظيف، والواجهة.
OpenAI نفسه في الاختبارات وهمي، فالقراءة الحقيقية تنختبر بـ`scripts.smoke_read`، والتصنيف بـ`scripts.smoke_classify`.
