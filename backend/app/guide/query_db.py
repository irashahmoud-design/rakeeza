"""Helpers for the governance-guide database (SQLite + FTS5).

The database holds the three standards side by side. Every row carries its standard:
    S1 = معيار الامتثال والالتزام      (slug: compliance)
    S2 = معيار الشفافية والإفصاح       (slug: transparency)
    S3 = معيار السلامة المالية          (slug: financial)
Codes are prefixed with the standard:  S3-P07 (practice), S3-P07-C4 (condition), S3-M1.2 (financial metric).

Typical agent flow
    scope = scope_for("S3")                       # which standard + which file categories to search
    for req in list_requirements("S3"):           # what must be proven
        ...search the association's files in scope["primary"] first, then scope["secondary"]...
    quote_exists(quote, pdf_page, "S3")           # check a quote against the guide itself
"""
import json as _json
import os
import re
import sqlite3
import sys
from pathlib import Path

DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "governance_guide.db")

_DIAC = re.compile(r"[ً-ْـٰ]")


def normalize(text: str) -> str:
    """Arabic normalization used for search (same one used when indexing)."""
    t = _DIAC.sub("", text or "")
    t = re.sub("[أإآٱ]", "ا", t)
    t = t.replace("ى", "ي").replace("ة", "ه")
    t = re.sub(r"[^\w\s]", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def _con(db=None):
    """Read-only connection. Raises FileNotFoundError if the database file is missing."""
    path = Path(db or DB).absolute()
    if not path.is_file():
        raise FileNotFoundError(f"governance guide database not found: {path}")
    con = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)  # as_uri() escapes spaces and Arabic letters
    con.row_factory = sqlite3.Row
    return con


def _std(con, standard):
    """Accepts 'S3', 3 or 'financial'. Returns the standards row (or None)."""
    if standard is None:
        return None
    key = str(standard).strip()
    row = con.execute("SELECT * FROM standards WHERE code=? OR slug=? OR number=?", (key.upper(), key.lower(), key if key.isdigit() else -1)).fetchone()
    if row is None:
        raise ValueError(f"unknown standard: {standard!r} (use S1/S2/S3 or compliance/transparency/financial)")
    return row


def _fts_query(q: str) -> str:
    return " ".join(f'"{w}"' for w in normalize(q).split())


# ------------------------------------------------------------------ standards & scope
def list_standards(db=None):
    """The three standards with their counts (indicators, practices, conditions, metrics, pages)."""
    con = _con(db)
    rows = [dict(r) for r in con.execute("SELECT * FROM v_standard_tree ORDER BY standard_code")]
    con.close()
    return rows


def scope_for(standard, db=None) -> dict:
    """Where to search for a standard: {'standard': {...}, 'primary': ['financial'], 'secondary': ['governance']}.
    The category codes are the same ones used to classify files in the association database."""
    con = _con(db)
    st = _std(con, standard)
    cats = con.execute(
        """SELECT c.code, c.name, c.store_dir, s.role, s.note FROM standard_sources s
           JOIN file_categories c ON c.id = s.category_id WHERE s.standard_id = ?""", (st["id"],)).fetchall()
    out = {
        "standard": {k: st[k] for k in ("code", "name", "slug", "score_weight", "assessor")},
        "primary": [c["code"] for c in cats if c["role"] == "primary"],
        "secondary": [c["code"] for c in cats if c["role"] == "secondary"],
        "details": [dict(c) for c in cats],
    }
    con.close()
    return out


# ------------------------------------------------------------------ guide pages (text search / quote check)
def search(query: str, standard=None, limit: int = 5, db: str = None):
    """Best-matching guide pages -> list of dicts. Pass standard='S3' to stay inside one standard."""
    con = _con(db)
    st = _std(con, standard)
    sql = """SELECT s.code AS standard, p.pdf_page, p.printed_page, snippet(pages_fts, 0, '[', ']', ' … ', 24) AS snippet, p.text
             FROM pages_fts JOIN pages p ON p.id = pages_fts.rowid JOIN standards s ON s.id = p.standard_id
             WHERE pages_fts MATCH ? {flt} ORDER BY rank LIMIT ?"""
    args = [_fts_query(query)]
    flt = ""
    if st is not None:
        flt = "AND p.standard_id = ?"
        args.append(st["id"])
    args.append(limit)
    rows = [dict(r) for r in con.execute(sql.format(flt=flt), args)]
    con.close()
    return rows


def get_page(pdf_page: int, standard, db: str = None) -> str:
    """Full text of a guide page. The standard is required because page numbers repeat across the three guides."""
    con = _con(db)
    st = _std(con, standard)
    r = con.execute("SELECT text FROM pages WHERE standard_id=? AND pdf_page=?", (st["id"], pdf_page)).fetchone()
    con.close()
    return r["text"] if r else ""


def quote_exists(quote: str, pdf_page: int, standard, db: str = None) -> bool:
    """Programmatic check: is this quote really on this page of this guide? (normalized match, OCR or text layer)"""
    con = _con(db)
    st = _std(con, standard)
    r = con.execute("SELECT text, text_layer FROM pages WHERE standard_id=? AND pdf_page=?", (st["id"], pdf_page)).fetchone()
    con.close()
    if not r:
        return False
    nq = normalize(quote)
    return bool(nq) and any(nq in normalize(t or "") for t in (r["text"], r["text_layer"]))


# ------------------------------------------------------------------ requirements
def get_practice(code: str, db: str = None) -> dict:
    """e.g. get_practice('S3-P07') -> practice fields + its conditions (شروط), each with its parsed states."""
    con = _con(db)
    p = con.execute(
        """SELECT p.*, st.code AS standard_code, st.name AS standard_name, i.number AS indicator_number,
                  i.name AS indicator_name, i.domain AS indicator_domain
           FROM practices p JOIN indicators i ON i.id = p.indicator_id JOIN standards st ON st.id = p.standard_id
           WHERE p.code = ?""", (code,)).fetchone()
    if not p:
        con.close()
        return {}
    out = dict(p)
    out["conditions"] = [dict(r) | {"states": _json.loads(r["states_json"])}
                         for r in con.execute("SELECT * FROM conditions WHERE practice_id = ? ORDER BY seq", (p["id"],))]
    con.close()
    return out


def list_conditions(standard=None, db: str = None):
    """All yes/no conditions (the 'شروط'), optionally for one standard."""
    con = _con(db)
    st = _std(con, standard)
    sql = "SELECT * FROM v_conditions" + (" WHERE standard_code = ?" if st else "") + " ORDER BY standard_code, practice_number, seq"
    rows = [dict(r) for r in con.execute(sql, (st["code"],) if st else ())]
    con.close()
    return rows


def list_requirements(standard=None, db: str = None):
    """Everything to find evidence for: conditions + (for S3) the financial metrics. Field 'requirement_type' tells them apart."""
    con = _con(db)
    st = _std(con, standard)
    sql = "SELECT * FROM v_requirements" + (" WHERE standard_code = ?" if st else "") + " ORDER BY standard_code, requirement_type, code"
    rows = [dict(r) for r in con.execute(sql, (st["code"],) if st else ())]
    con.close()
    return rows


def search_conditions(query: str, standard=None, limit: int = 5, db: str = None):
    con = _con(db)
    st = _std(con, standard)
    sql = """SELECT v.* FROM conditions_fts f JOIN v_conditions v ON v.condition_id = f.rowid
             WHERE conditions_fts MATCH ? {flt} ORDER BY rank LIMIT ?"""
    args = [_fts_query(query)]
    flt = ""
    if st is not None:
        flt = "AND v.standard_code = ?"
        args.append(st["code"])
    args.append(limit)
    rows = [dict(r) for r in con.execute(sql.format(flt=flt), args)]
    con.close()
    return rows


def get_metric(code: str, db: str = None) -> dict:
    """Financial performance metric (S3 only), e.g. get_metric('S3-M1.1')."""
    con = _con(db)
    r = con.execute("SELECT * FROM financial_metrics WHERE code = ?", (code,)).fetchone()
    con.close()
    return dict(r) if r else {}


if __name__ == "__main__":
    args = sys.argv[1:]
    std = None
    if args and re.fullmatch(r"S[123]", args[0], re.I):
        std, args = args[0], args[1:]
    for r in search(" ".join(args) or "مجلس الإدارة", standard=std):
        print(f"[{r['standard']} ص {r['pdf_page']}] {r['snippet']}\n")
