from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


MAX_FILE_MB = 4   # Fixed Vercel limit, even if MAX_UPLOAD_MB is higher
ENV_FILE = Path(__file__).parent.parent / ".env"


class Settings(BaseSettings):
    """All settings come from environment variables (or a local .env file)."""

    model_config = SettingsConfigDict(env_file=ENV_FILE, extra="ignore")

    database_url: str            # Supabase Postgres URL
    supabase_url: str            # https://<project>.supabase.co
    supabase_service_key: str    # Secret key, server side only
    storage_bucket: str = "association-files"
    max_upload_mb: int = MAX_FILE_MB
    cors_origins: str = "http://localhost:3000"   # Comma-separated

    # --- reading (OpenAI) ---
    openai_api_key: str = ""
    openai_model: str = ""             # Required. Check with: python -m scripts.check_openai
    openai_detail: str = "high"        # Image detail (low / high / auto / original where supported)
    openai_reasoning_effort: str = ""  # Only for reasoning models (e.g. low)
    openai_verbosity: str = ""         # Only for models that support it
    openai_max_output_tokens: int = 8000
    openai_timeout_seconds: int = 120
    max_pages: int = 150               # Larger files are rejected to cap cost
    read_concurrency: int = 4          # Pages read in parallel
    render_dpi: int = 150              # PDF page render resolution

    # --- search ---
    embedding_model: str = "text-embedding-3-small"   # 1536 dimensions

    # --- evidence extraction ---
    eval_model: str = ""               # Empty = openai_model
    eval_workers: int = 4              # Requirements evaluated in parallel
    judge_model: str = ""              # Judge model. Empty = eval_model, then openai_model
    # Extraction and judge strictness: strict or balanced (balanced tolerates rewording)
    eval_strictness: Literal["strict", "balanced"] = "strict"
    judge_reasoning_effort: str = ""   # Judge only (e.g. low for reasoning models)
    eval_temperature: float = 0.0      # Extraction and classification (not sent to reasoning models)
    judge_temperature: float = 0.0

    # --- dashboard ---
    association_name: str = "الجمعية"

    # --- cost guard (USD) ---
    file_cost_limit: float = 0.40      # Reading, classifying and evaluating one file
    batch_cost_limit: float = 1.00     # Whole upload batch
    daily_budget_usd: float = 2.0      # All OpenAI calls per day (Riyadh time)

    @property
    def upload_limit_mb(self) -> int:
        return min(self.max_upload_mb, MAX_FILE_MB)


@lru_cache
def get_settings() -> Settings:
    return Settings()
