"""Cost tracking and budget guard (estimated from actual token usage)."""
import re
import threading

# USD per million tokens (input, output)
PRICES = {"gpt-5.4": (2.5, 15.0), "gpt-5.4-mini": (0.75, 4.5), "gpt-4.1": (2.0, 8.0), "gpt-4.1-mini": (0.4, 1.6)}

EMBED_PRICES = {"text-embedding-3-small": 0.02, "text-embedding-3-large": 0.13}   # USD per million tokens

STOP_MESSAGE = "وقفت لحماية رصيدك"
ITEM_RESERVE = 0.02   # Reserve per requirement before starting it, so parallel workers cannot exceed the limit


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Estimated cost in USD, or None if the model price is unknown."""
    if model not in PRICES:
        return None
    i, o = PRICES[model]
    return (input_tokens * i + output_tokens * o) / 1_000_000


def usage_cost(model: str, usage) -> float:
    """Cost of one call. Unknown models are priced at the highest known rate."""
    if usage is None:
        return 0.0
    tokens = (getattr(usage, "input_tokens", 0) or 0, getattr(usage, "output_tokens", 0) or 0)
    known = re.sub(r"-\d{4}-\d{2}-\d{2}$", "", model or "")   # gpt-4.1-2025-04-14 is priced as gpt-4.1
    if known not in PRICES:
        known = max(PRICES, key=lambda m: PRICES[m])
    return estimate_cost(known, *tokens) or 0.0


def embedding_cost(model: str, usage) -> float:
    """Cost of an embeddings call. Unknown models are priced at the highest known rate."""
    tokens = getattr(usage, "total_tokens", 0) or getattr(usage, "prompt_tokens", 0) or 0
    return tokens * EMBED_PRICES.get(model, max(EMBED_PRICES.values())) / 1_000_000


class CostGuard:
    """Stops new requirements from starting when they could exceed the limit. Safe across workers."""

    def __init__(self, limit: float):
        self.limit = limit
        self.spent = 0.0
        self.stopped = False
        self._active = 0
        self._reserve = ITEM_RESERVE
        self._lock = threading.Lock()

    def start_item(self) -> bool:
        with self._lock:
            if self.stopped or self.spent + (self._active + 1) * self._reserve > self.limit:
                self.stopped = True
                return False
            self._active += 1
            return True

    def add(self, cost: float) -> None:
        with self._lock:
            self.spent += cost

    def end_item(self, cost: float) -> None:
        with self._lock:
            self._active -= 1
            self._reserve = max(self._reserve, cost)


def budget_left(db, file_id, file_limit: float, batch_limit: float) -> tuple[float, str]:
    """(Remaining USD, 'file' or 'batch'): the lower of the file and batch limits."""
    r = db.execute(
        """with spent as (
             select f.id, f.batch_id, f.cost_usd + coalesce((select sum(r.cost_usd) from evaluation_runs r
                                                             where r.file_id = f.id), 0) as usd
             from files f
             where f.id = %(id)s or f.batch_id = (select batch_id from files where id = %(id)s))
           select coalesce(sum(usd) filter (where id = %(id)s), 0) as file_usd, coalesce(sum(usd), 0) as batch_usd
           from spent""",
        {"id": file_id},
    ).fetchone()
    by_file, by_batch = file_limit - r["file_usd"], batch_limit - r["batch_usd"]
    return (by_batch, "batch") if by_batch < by_file else (by_file, "file")


def batch_spent(db, batch_id) -> float:
    return db.execute(
        """select coalesce(sum(f.cost_usd + coalesce((select sum(r.cost_usd) from evaluation_runs r
                                                      where r.file_id = f.id), 0)), 0) as usd
           from files f where f.batch_id = %s""",
        (batch_id,),
    ).fetchone()["usd"]
