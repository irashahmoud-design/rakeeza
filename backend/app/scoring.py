"""Score calculation from requirement statuses and the guide's scoring structure.

Rows sharing one score cell (score_shared=1) form a group scored once.
Financial indicators (S3-PERF) are not scored yet: their cap counts as desk and their earned points are zero.
"""
from functools import lru_cache

from .guide import query_db as GUIDE

KIND = {"مكتبي": "desk", "مكتبي+ميداني": "both", "ميداني": "field"}
MET = "evidence_found"


@lru_cache
def guide_structure() -> dict:
    """Scoring structure from the guide (read only): standards, indicator caps, and practices with their requirements and weights."""
    con = GUIDE._con()
    try:
        def rows(sql):
            return [dict(r) for r in con.execute(sql)]

        standards = rows("select code, name, score_weight from standards order by number")
        metrics = rows(
            """select st.code, sum(st.score_weight * se.weight / 100.0) as max
               from sections se join standards st on st.id = se.standard_id where se.kind = 'metrics' group by st.code"""
        )
        # Weight = standard weight × section weight (the practice's section comes from its indicator)
        practices = rows(
            """select p.id, p.code, p.number, p.domain, st.code as standard_code,
                      (st.score_weight / 100.0) * (se.weight / 100.0) as factor
               from practices p join indicators i on i.id = p.indicator_id
               join sections se on se.id = i.section_id join standards st on st.id = p.standard_id
               order by st.number, p.number"""
        )
        conditions = rows(
            """select practice_id, code, seq, question, assessment, score_shared, effective_score, verification
               from conditions order by practice_id, seq"""
        )
    finally:
        con.close()
    for p in practices:
        p["conditions"] = [c for c in conditions if c["practice_id"] == p["id"]]
    return {"standards": standards, "metrics": {m["code"]: m["max"] for m in metrics}, "practices": practices}


def score_groups(conditions: list[dict]) -> list[list[dict]]:
    """Requirement groups (ordered by seq): score_shared=0 starts a group, 1 joins the previous one."""
    out: list[list[dict]] = []
    for c in sorted(conditions, key=lambda c: c["seq"]):
        if c["score_shared"] and out:
            out[-1].append(c)
        else:
            out.append([c])
    return out


def group_earned(group: list[dict], statuses: dict) -> bool:
    """A group earns its points if its first row is desk and all its desk-only rows are proven. The rest waits for the field visit and does not block."""
    if group[0]["assessment"] != "مكتبي":
        return False
    return all(statuses.get(c["code"]) == MET for c in group if c["assessment"] == "مكتبي")


def _r(x: float) -> float:
    return round(x + 1e-9, 1)


def compute_scores(statuses: dict[str, str]) -> dict:
    """statuses: requirement code -> status. Returns {"score": ..., "counts": ...}, out of 100."""
    s = guide_structure()
    std = {st["code"]: {"w": st["score_weight"], "earned": 0.0, "desk": 0.0, "both": 0.0, "field": 0.0}
           for st in s["standards"]}
    counts = {st["code"]: {"met": 0, "total": 0} for st in s["standards"]}
    field = 0

    for code, maximum in s["metrics"].items():
        std[code]["desk"] += maximum
    for p in s["practices"]:
        totals = std[p["standard_code"]]
        for group in score_groups(p["conditions"]):
            points = group[0]["effective_score"] * p["factor"]
            totals[KIND[group[0]["assessment"]]] += points
            if group_earned(group, statuses):
                totals["earned"] += points
        for c in p["conditions"]:
            kind = KIND[c["assessment"]]
            if kind != "field":
                counts[p["standard_code"]]["total"] += 1
                counts[p["standard_code"]]["met"] += statuses.get(c["code"]) == MET
            if kind != "desk":
                field += 1

    return {
        "score": {
            "earned": _r(sum(t["earned"] for t in std.values())),
            "parts": {k: _r(sum(t[k] for t in std.values())) for k in ("desk", "both", "field")},
            "std": [{k: _r(v) for k, v in t.items()} for t in std.values()],
            "metrics": {"status": "pending", "max": _r(sum(s["metrics"].values()))},
        },
        "counts": {
            "deskMet": sum(c["met"] for c in counts.values()),
            "deskTotal": sum(c["total"] for c in counts.values()),
            "std": list(counts.values()),
            "field": field,
        },
    }
