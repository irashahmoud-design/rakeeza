import logging
import time

import psycopg
from psycopg.rows import dict_row

from .config import get_settings

log = logging.getLogger("rakeeza.db")

CONNECT_TRIES = 6


def connect_db(url: str, sleep=time.sleep):
    """اتصال Postgres جديد. لو انرفض لسبب عابر (حد اتصالات الـpooler أو انقطاع شبكة) نعيد المحاولة.

    prepare_threshold=None ضروري مع الـpooler حق سوبابيس (وضع transaction).
    autocommit: كل أمر يتحفظ مباشرة.
    """
    for n in range(1, CONNECT_TRIES + 1):
        try:
            return psycopg.connect(url, row_factory=dict_row, prepare_threshold=None, autocommit=True)
        except psycopg.OperationalError as e:
            if n == CONNECT_TRIES or "authentication" in str(e).lower():
                raise
            log.warning("db connect failed, retry %s", n)
            sleep(min(0.5 * 2 ** (n - 1), 4))


def get_db():
    """اتصال لكل طلب، ويتسكر لما ينتهي الطلب."""
    with connect_db(get_settings().database_url) as con:
        yield con
