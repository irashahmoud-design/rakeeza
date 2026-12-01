from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


MAX_FILE_MB = 4   # حد ثابت لاستضافة Vercel، حتى لو MAX_UPLOAD_MB أكبر
ENV_FILE = Path(__file__).parent.parent / ".env"   # يشتغل من أي مجلد


class Settings(BaseSettings):
    """كل الإعدادات تجي من متغيرات البيئة (أو ملف .env محلياً)."""

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    database_url: str            # رابط Postgres من سوبابيس
    supabase_url: str            # https://<project>.supabase.co
    supabase_service_key: str    # المفتاح السري، للسيرفر فقط ولا يروح للمتصفح
    storage_bucket: str = "association-files"
    max_upload_mb: int = MAX_FILE_MB
    cors_origins: str = "http://localhost:3000"   # أكثر من واحد؟ افصلي بينهم بفاصلة

    # --- الخطوة 2: قراءة الملفات بـOpenAI ---
    openai_api_key: str = ""
    openai_model: str = ""             # لازم تحددينه. فحصه: python -m scripts.check_openai
    openai_detail: str = "high"        # دقة قراءة الصورة (low / high / auto / original إذا النموذج يدعمها)
    openai_reasoning_effort: str = ""  # اتركيه فاضي إلا إذا النموذج يدعم التفكير (مثلاً low)
    openai_verbosity: str = ""         # اتركيه فاضي (يُستخدم فقط مع بعض النماذج الحديثة)
    openai_max_output_tokens: int = 8000
    openai_timeout_seconds: int = 120
    max_pages: int = 150               # أكثر من كذا نرفض الملف عشان ما تغلى الفاتورة
    read_concurrency: int = 4          # كم صفحة تنقرأ بنفس الوقت
    render_dpi: int = 150              # دقة تحويل صفحة الـPDF لصورة

    # --- الخطوة 5: البحث ---
    embedding_model: str = "text-embedding-3-small"   # طول المتجه 1536

    # --- الخطوة 6: استخراج الأدلة ---
    eval_model: str = ""               # فاضي = نفس openai_model
    eval_workers: int = 4              # كم بند يتقيّم بنفس الوقت
    judge_model: str = ""              # القاضي. فاضي = eval_model ثم openai_model
    # صرامة الاستخراج والقاضي: strict أو balanced (اختلاف الصياغة ما يرفض دليل صحيح)
    eval_strictness: Literal["strict", "balanced"] = "strict"
    judge_reasoning_effort: str = ""   # للقاضي فقط (مثلاً low مع نماذج التفكير)
    eval_temperature: float = 0.0      # الاستخراج والتصنيف (ما ينرسل لنماذج التفكير)
    judge_temperature: float = 0.0

    # --- الخطوة 9: الشاشة ---
    association_name: str = "الجمعية"

    # --- الخطوة 16: حارس التكلفة (دولار) ---
    file_cost_limit: float = 0.40      # قراءة الملف وتصنيفه وتقييمه
    batch_cost_limit: float = 1.00     # دفعة الرفع كلها
    daily_budget_usd: float = 2.0      # كل استدعاءات OpenAI في اليوم (توقيت الرياض)

    @property
    def upload_limit_mb(self) -> int:
        return min(self.max_upload_mb, MAX_FILE_MB)


@lru_cache
def get_settings() -> Settings:
    return Settings()
