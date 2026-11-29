import psycopg
from psycopg.rows import dict_row

from .config import get_settings


def get_db():
    """اتصال Postgres لكل طلب، ويتسكر لما ينتهي الطلب.

    prepare_threshold=None ضروري مع الـpooler حق سوبابيس (وضع transaction).
    autocommit: كل أمر يتحفظ مباشرة.
    """
    with psycopg.connect(
        get_settings().database_url,
        row_factory=dict_row,
        prepare_threshold=None,
        autocommit=True,
    ) as con:
        yield con
