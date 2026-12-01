"""حد الصرف اليومي على OpenAI (DAILY_BUDGET_USD)، لأن رابط الموقع عام.

كل عميل OpenAI في التطبيق يطلع من openai_client، فما فيه استدعاء يفلت من الحد.
قبل كل استدعاء نحجز مبلغ في قاعدة البيانات (أمر واحد ذرّي، فيشتغل مع عدة نسخ من السيرفر)، وبعده نبدّل
الحجز بالتكلفة الفعلية. لو قاعدة البيانات ما ردّت ما نستدعي OpenAI.
"""
import logging
from functools import lru_cache

from .config import get_settings
from .costs import embedding_cost, usage_cost
from .db import connect_db

log = logging.getLogger("rakeeza.budget")

DAILY_MESSAGE = "وصلنا للحد اليومي للتجربة، جرّب بكرة"
RESERVE_USD = 0.05             # حجز استدعاء نصي أو صورة لين نعرف تكلفته
EMBED_RESERVE_USD = 0.005
TODAY = "(now() at time zone interval '3 hours')::date"   # الرياض +3 دائماً


class DailyLimitReached(Exception):
    def __init__(self):
        super().__init__(DAILY_MESSAGE)


class DailyBudget:
    def __init__(self, connect, limit: float):
        self.connect = connect          # دالة ترجع اتصال Postgres جديد
        self.limit = limit

    def spent(self) -> float:
        with self.connect() as db:
            r = db.execute(f"select usd from openai_daily_spend where day = {TODAY}").fetchone()
        return r["usd"] if r else 0.0

    def ensure(self) -> None:
        """يرفع DailyLimitReached لو ما بقي يكفي لاستدعاء واحد."""
        if self.spent() + RESERVE_USD > self.limit:
            raise DailyLimitReached

    def reserve(self, usd: float):
        """يحجز المبلغ ويرجّع اليوم اللي انحجز فيه، أو يرفع DailyLimitReached."""
        with self.connect() as db:
            r = db.execute(
                f"""insert into openai_daily_spend as d (day, usd, calls)
                    select {TODAY}, %(usd)s::float8, 1 where %(usd)s::float8 <= %(limit)s::float8
                    on conflict (day) do update
                      set usd = d.usd + excluded.usd, calls = d.calls + 1, updated_at = now()
                      where d.usd + excluded.usd <= %(limit)s::float8
                    returning day""",
                {"usd": usd, "limit": self.limit},
            ).fetchone()
        if not r:
            raise DailyLimitReached
        return r["day"]

    def settle(self, day, reserved: float, actual: float) -> None:
        """يبدّل الحجز بالتكلفة الفعلية. لو فشل يبقى الحجز محسوب (تحفّظ)."""
        try:
            with self.connect() as db:
                db.execute(
                    "update openai_daily_spend set usd = greatest(usd + %s, 0), updated_at = now() where day = %s",
                    (actual - reserved, day),
                )
        except Exception:
            log.warning("could not settle openai cost", exc_info=True)

    def call(self, fn, kwargs: dict, reserve: float, cost):
        day = self.reserve(reserve)
        try:
            r = fn(**kwargs)
        except Exception as e:
            # رد خطأ من الـAPI (400/429/500) ما ينحسب. أما انقطاع المهلة فممكن انحسب، فيبقى الحجز
            if getattr(e, "status_code", None):
                self.settle(day, reserve, 0.0)
            raise
        usage = getattr(r, "usage", None)
        if usage is not None:
            self.settle(day, reserve, cost(kwargs.get("model", ""), usage))
        return r


class _Guarded:
    def __init__(self, fn, budget: DailyBudget, reserve: float, cost):
        self._args = (fn, budget, reserve, cost)

    def create(self, **kwargs):
        fn, budget, reserve, cost = self._args
        return budget.call(fn, kwargs, reserve, cost)


class GuardedOpenAI:
    """نفس شكل عميل OpenAI للي نستخدمه فقط: responses.create وembeddings.create."""

    def __init__(self, client, budget: DailyBudget):
        self.responses = _Guarded(client.responses.create, budget, RESERVE_USD, usage_cost)
        self.embeddings = _Guarded(client.embeddings.create, budget, EMBED_RESERVE_USD, embedding_cost)


def openai_client(settings):
    from openai import OpenAI

    client = OpenAI(api_key=settings.openai_api_key, timeout=settings.openai_timeout_seconds, max_retries=3)
    return GuardedOpenAI(client, get_budget())


@lru_cache
def get_budget() -> DailyBudget:
    s = get_settings()
    return DailyBudget(lambda: connect_db(s.database_url), s.daily_budget_usd)
