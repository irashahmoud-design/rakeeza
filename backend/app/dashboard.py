"""Dashboard data for one evaluation run."""
import re
from datetime import datetime, timedelta, timezone

from .guide.query_db import normalize
from .scoring import KIND, compute_scores, guide_structure
from .verify import canon_map, locate_quote

RIYADH = timezone(timedelta(hours=3))
SCREEN_STATUS = {"evidence_found": "ok", "partial": "men", "no_evidence": "none"}
MODE = {"desk": "d", "field": "f", "both": "b"}
CATEGORY = {"governance": "حوكمة", "financial": "مالي", "other": "أخرى"}

# Line numbering in the guide: "1- ", "1 – " or "1. "
_NUMBERING = re.compile(r"(?:^|(?<=\s))\d{1,2}\s*[-–—.](?!\d)\s*")


# ---------------------------------------------------------------- pure functions
def screen_status(status: str | None, assessment: str) -> str | None:
    """Requirement status for the dashboard. Field-only, or no result (or an error result): null."""
    return None if KIND[assessment] == "field" else SCREEN_STATUS.get(status)


def split_verification(text: str | None) -> list[str]:
    """Lines of 'what the assessor checks', split on their numbering."""
    lines = [re.sub(r"\s+", " ", x).strip() for x in _NUMBERING.split(text or "")]
    # Trailing 'and field' left over from the assessment-type column in some guide rows
    return [x for x in lines if x and x != "وميداني"]


def field_items(lines: list[str], assessment: str) -> list[dict]:
    """What is uploaded after the field visit, for field requirements only. f=1 if the line starts with (content)."""
    if KIND[assessment] == "desk":
        return []
    return [{"t": x, "f": int(normalize(x).startswith(normalize("محتوى"))), "up": None} for x in lines]


def evidence_item(e: dict) -> dict:
    return {
        "doc_id": str(e["file_id"]),
        "doc_name": e["file_name"],
        "page": e["page_number"],
        "quote": e["quote"],
        "strength": "يثبت" if (e["final_kind"] or e["kind"]) == "proves" else "يذكر فقط",
        "why": e["why"],
        "verification": "page_corrected" if e["page_corrected"] else "ok",
    }


def build_practices(statuses: dict, evidence: list[dict]) -> list[dict]:
    """All practices of the three standards with their requirements. evidence: all evidence of the run."""
    s = guide_structure()
    g = {st["code"]: i for i, st in enumerate(s["standards"])}
    by_code: dict[str, list[dict]] = {}
    for e in evidence:
        if e["verified"] in ("exact", "approx"):
            by_code.setdefault(e["requirement_code"], []).append(evidence_item(e))

    out = []
    for p in s["practices"]:
        conds = []
        for c in p["conditions"]:
            lines = split_verification(c["verification"])
            conds.append({
                "code": c["code"],
                "t": c["question"],
                "m": MODE[KIND[c["assessment"]]],
                "pts": c["effective_score"],
                "st": screen_status(statuses.get(c["code"]), c["assessment"]),
                "ev": by_code.get(c["code"], []),
                "v": lines,
                "fi": field_items(lines, c["assessment"]),
                "nf": len(lines),
            })
        out.append({"code": p["code"], "name": p["domain"], "g": g[p["standard_code"]], "total": len(conds),
                    "dropped": 0, "conds": conds})
    return out


def _time(t: datetime) -> str:
    return t.astimezone(RIYADH).strftime("%Y-%m-%d %H:%M")


def build_log(files: list[dict], runs: list[dict]) -> list[dict]:
    """Event log in ascending order (Riyadh time)."""
    events = []
    for f in files:
        detail = f"{f['name']} ({f['page_count'] or 0} صفحات)"
        if f["primary_category"]:
            detail += f" صُنّف: {CATEGORY[f['primary_category']]}"
            if f["secondary_category"]:
                detail += f" + {CATEGORY[f['secondary_category']]}"
        if f["needs_review"]:
            detail += "، يحتاج مراجعة بشرية"
        events.append((f["uploaded_at"], "رفع ملف", detail))
    for r in runs:
        events.append((r["finished_at"], "تقييم",
                       f"{r['total']} شرط: مثبت {r['found']}، مذكور فقط {r['partial']}، بلا دليل {r['none']}، خطأ {r['errors']}"))
    return [{"time": _time(t), "event": e, "detail": d} for t, e, d in sorted(events, key=lambda x: x[0])]


# ---------------------------------------------------------------- database
RUNS_SQL = """select r.finished_at, count(x.requirement_code)::int as total,
                     count(*) filter (where x.status = 'evidence_found')::int as found,
                     count(*) filter (where x.status = 'partial')::int as partial,
                     count(*) filter (where x.status = 'no_evidence')::int as none,
                     count(*) filter (where x.status = 'error')::int as errors
              from evaluation_runs r left join requirement_results x on x.run_id = r.id
              where r.status = 'done' and r.finished_at is not null group by r.id, r.finished_at"""


def build_dashboard(db, run_id, association: str) -> dict:
    statuses = {
        r["requirement_code"]: r["status"]
        for r in db.execute("select requirement_code, status from requirement_results where run_id = %s", (run_id,))
    }
    evidence = db.execute(
        """select e.requirement_code, e.file_id, f.name as file_name, e.page_number, e.quote, e.kind, e.final_kind,
                  e.why, e.verified, e.page_corrected
           from evidence e left join files f on f.id = e.file_id where e.run_id = %s order by e.id""",
        (run_id,),
    ).fetchall()
    files = db.execute(
        """select id, name, status, page_count, primary_category, secondary_category, class_reason, needs_review, uploaded_at
           from files where uploaded_at is not null order by uploaded_at"""
    ).fetchall()
    runs = db.execute(RUNS_SQL).fetchall()

    # Page text only for files that have evidence in this run
    with_evidence = list({e["file_id"] for e in evidence if e["file_id"]})
    pages: dict = {}
    for p in db.execute(
        "select file_id, text from pages where file_id = any(%s) order by file_id, page_number", (with_evidence,)
    ):
        pages.setdefault(p["file_id"], []).append(p["text"])

    return {
        "association": association,
        "run_id": str(run_id),
        "generated_at": datetime.now(RIYADH).isoformat(timespec="seconds"),
        **compute_scores(statuses),
        "documents": {
            str(f["id"]): {
                "id": str(f["id"]), "name": f["name"], "pages": pages.get(f["id"], []),
                "primary": f["primary_category"], "secondary": f["secondary_category"],
                "reason": f["class_reason"], "needs_review": f["needs_review"],
            }
            for f in files if f["status"] == "classified"
        },
        "practices": build_practices(statuses, evidence),
        "log": build_log(files, runs),
    }


# ---------------------------------------------------------------- live view (latest result per requirement)
def latest_results(rows: list[dict]) -> dict[str, dict]:
    """rows: results of all runs {requirement_code, status, run_id, started_at}. Latest result per code by run start.
    An error result is not a verdict, so it does not replace the previous one.
    """
    out: dict[str, dict] = {}
    for r in rows:
        if r["status"] == "error":
            continue
        old = out.get(r["requirement_code"])
        if old is None or r["started_at"] > old["started_at"]:
            out[r["requirement_code"]] = r
    return out


def current_evidence(evidence: list[dict], latest: dict[str, dict]) -> list[dict]:
    """Evidence only from the run that gave each code its result."""
    return [e for e in evidence
            if e["requirement_code"] in latest and latest[e["requirement_code"]]["run_id"] == e["run_id"]]


def page_texts(page_count: int, pages: dict[int, str], used: set[int]) -> list[str]:
    """List as long as the file's pages: text of pages that evidence points to, empty strings elsewhere (keeps the JSON small)."""
    n = max([page_count or 0, *pages])
    return [pages.get(i, "") if i in used else "" for i in range(1, n + 1)]


def field_counts(practices: list[dict]) -> dict:
    """Field requirements: how many need a file and how many are visit-only. Field uploads are not stored yet (fieldUp=0)."""
    field = [c for p in practices for c in p["conds"] if c["m"] != "d"]
    with_file = sum(any(i["f"] for i in c["fi"]) for c in field)
    return {"fieldFile": with_file, "fieldNote": len(field) - with_file, "fieldUp": 0}


def build_current(db, association: str) -> dict:
    """Dashboard data from the latest result of each requirement across all runs."""
    latest = latest_results(db.execute(
        """select x.requirement_code, x.status, x.run_id, r.started_at
           from requirement_results x join evaluation_runs r on r.id = x.run_id"""
    ).fetchall())
    files = db.execute(
        """select f.id, f.name, f.status, f.primary_category, f.secondary_category, f.class_reason, f.needs_review,
                  f.uploaded_at, greatest(coalesce(f.page_count, 0),
                  coalesce((select max(p.page_number) from pages p where p.file_id = f.id), 0))::int as page_count
           from files f where f.uploaded_at is not null order by f.uploaded_at"""
    ).fetchall()
    classified = {f["id"] for f in files if f["status"] == "classified"}
    evidence = [
        e for e in current_evidence(db.execute(
            """select e.run_id, e.requirement_code, e.file_id, f.name as file_name, e.page_number, e.quote, e.kind,
                      e.final_kind, e.why, e.verified, e.page_corrected
               from evidence e left join files f on f.id = e.file_id
               where e.run_id = any(%s) order by e.id""",
            (list({r["run_id"] for r in latest.values()}),),
        ).fetchall(), latest)
        if e["verified"] in ("exact", "approx") and e["file_id"] in classified
    ]
    runs = db.execute(RUNS_SQL).fetchall()

    used: dict = {}
    for e in evidence:
        used.setdefault(e["file_id"], set()).add(e["page_number"])
    pages: dict = {}
    for p in db.execute(
        "select file_id, page_number, text from pages where file_id = any(%s)", (list(used),)
    ):
        if p["page_number"] in used[p["file_id"]]:
            pages.setdefault(p["file_id"], {})[p["page_number"]] = p["text"]

    # The dashboard searches for the quote verbatim on the page, so pass the exact passage
    maps: dict = {}
    for e in evidence:
        text = pages.get(e["file_id"], {}).get(e["page_number"], "")
        key = (e["file_id"], e["page_number"])
        if e["quote"] not in text and key not in maps:
            maps[key] = canon_map(text)
        e["quote"] = locate_quote(e["quote"], text, maps.get(key)) or e["quote"]

    statuses = {c: r["status"] for c, r in latest.items()}
    practices = build_practices(statuses, evidence)
    for p in practices:
        for c in p["conds"]:
            if c["m"] != "f" and c["st"] is None:
                c["st"] = "none"   # Desk requirement not evaluated yet: no dashboard status and no stored evidence
    data = compute_scores(statuses)
    data["counts"].update(field_counts(practices))

    return {
        "association": association,
        "run_id": "current",
        "generated_at": datetime.now(RIYADH).isoformat(timespec="seconds"),
        **data,
        "documents": {
            str(f["id"]): {
                "id": str(f["id"]), "name": f["name"],
                "pages": page_texts(f["page_count"], pages.get(f["id"], {}), used.get(f["id"], set())),
                "primary": f["primary_category"], "secondary": f["secondary_category"],
                "reason": f["class_reason"] or "", "needs_review": f["needs_review"],
            }
            for f in files if f["status"] == "classified"
        },
        "practices": practices,
        "log": build_log(files, runs),
    }


def latest_done_run(db):
    """ID of the latest finished run (or None)."""
    r = db.execute("select id from evaluation_runs where status = 'done' order by started_at desc limit 1").fetchone()
    return r["id"] if r else None
