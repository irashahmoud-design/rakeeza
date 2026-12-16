"""Run evidence extraction on the desk requirements and write a report (no server needed).

From backend/:
  python -m scripts.run_evaluation [--standard S1|S2|S3] [--limit N] [--resume RUN_ID] [--workers 4]
  python -m scripts.run_evaluation --codes S1-P01-C1,S1-P02-C1      specific requirements (ignores --standard and --limit)

Report: reports/evaluation_report.md, or reports/codes_report.md with --codes (reports/ is not tracked)
"""
import argparse
import pathlib
import sys
import time
from uuid import UUID

from app.evaluate import get_evaluator

ap = argparse.ArgumentParser()
ap.add_argument("--standard", choices=["S1", "S2", "S3"])
ap.add_argument("--limit", type=int)
ap.add_argument("--resume", type=UUID)
ap.add_argument("--workers", type=int)
ap.add_argument("--codes", help="أكواد بنود مفصولة بفواصل")
args = ap.parse_args()

REPORT = pathlib.Path(__file__).parent.parent / "reports" / ("codes_report.md" if args.codes else "evaluation_report.md")
PREVIOUS_RUN = "e4c6f381-2fda-4464-9f56-e91655320c6f"   # Run before the judge, for comparison
DECISIONS = ("satisfies", "partial", "does_not_satisfy", "error")
STATUSES = ("evidence_found", "partial", "no_evidence", "error")

evaluator = get_evaluator()
codes = [c.strip() for c in (args.codes or "").split(",") if c.strip()]
try:
    run_id = args.resume or evaluator.start([args.standard] if args.standard else None, args.limit, codes or None)
except KeyError as e:
    sys.exit(f"unknown codes: {e.args[0]}")
print("run:", run_id, flush=True)


def progress(n, total):
    if n % 10 == 0 or n == total:
        print(f"  {n}/{total}", flush=True)


t0 = time.time()
evaluator.process(run_id, workers=args.workers, on_progress=progress)
seconds = time.time() - t0

with evaluator.connect() as db:
    run = db.execute("select * from evaluation_runs where id = %s", (run_id,)).fetchone()
    if not run:
        sys.exit("run not found")
    results = db.execute("select * from requirement_results where run_id = %s", (run_id,)).fetchall()
    evidence = db.execute(
        """select e.*, f.name as file_name from evidence e left join files f on f.id = e.file_id
           where e.run_id = %s order by e.id""",
        (run_id,),
    ).fetchall()
    # Compare the same requirements only (if the run is limited)
    previous = db.execute(
        "select requirement_code, status from requirement_results where run_id = %s and requirement_code = any(%s)",
        (PREVIOUS_RUN, [r["requirement_code"] for r in results]),
    ).fetchall()

order = {c: i for i, c in enumerate(run["requirement_codes"])}
results.sort(key=lambda r: order.get(r["requirement_code"], len(order)))


def cell(x, limit=None) -> str:
    x = "-" if x is None else str(x)
    return (x[:limit] if limit else x).replace("|", "\\|").replace("\n", " ").replace("\r", " ")


# ------------------------------------------------------------ summary
summary = ["| standard | " + " | ".join(STATUSES) + " | total |", "|---|" + "---|" * (len(STATUSES) + 1)]
for std in sorted({r["standard_code"] or "-" for r in results}) + ["all"]:
    rows = [r for r in results if std == "all" or (r["standard_code"] or "-") == std]
    counts = [sum(r["status"] == s for r in rows) for s in STATUSES]
    summary.append(f"| {std} | " + " | ".join(map(str, counts)) + f" | {len(rows)} |")

levels = {v: sum(e["verified"] == v for e in evidence) for v in ("exact", "approx", "none")}
summary += [
    "",
    f"- run status: {run['status']}" + (f" ({run['error']})" if run["error"] else ""),
    f"- items: {run['items_done']} done, {run['items_error']} error, {run['items_total']} total",
    f"- quotes: {len(evidence)} total, {levels['exact']} exact, {levels['approx']} approx, {levels['none']} none, "
    f"{sum(e['page_corrected'] for e in evidence)} page_corrected",
    f"- tokens: {run['input_tokens']} input, {run['output_tokens']} output",
    f"- duration: {seconds:.0f} s",
]

judged = [e for e in evidence if e["judge_decision"]]
downgraded = [e for e in judged if e["final_kind"] != "proves"]
duplicates = sum(bool(c.get("duplicate")) for r in results for c in (r["candidates"] or []))
summary += [
    f"- judge: {len(judged)} proves quotes judged, "
    + ", ".join(f"{sum(e['judge_decision'] == d for e in judged)} {d}" for d in DECISIONS),
    f"- downgraded by judge: {len(downgraded)}",
    f"- duplicate candidate pages removed: {duplicates}",
    "",
    f"Comparison with run {PREVIOUS_RUN[:8]} ({len(previous)} of the same items):",
    "",
    "| status | previous | now |",
    "|---|---|---|",
]
for s in STATUSES[:3]:
    summary.append(f"| {s} | {sum(p['status'] == s for p in previous)} | {sum(r['status'] == s for r in results)} |")

# ------------------------------------------------------------ report
lines = ["# Evaluation report", "", f"- run id: {run_id}", f"- model: {run['model']}", "", "## Summary", "", *summary, "",
         "## Requirements with evidence", "", "| code | status | kind | final_kind | verified | file | page | quote |",
         "|---|---|---|---|---|---|---|---|"]
for r in results:
    if r["status"] in ("no_evidence", "error"):
        continue
    for e in (e for e in evidence if e["requirement_code"] == r["requirement_code"]):
        lines.append(f"| {r['requirement_code']} | {r['status']} | {e['kind']} | {cell(e['final_kind'])} | {e['verified']} | {cell(e['file_name'])} | "
                     f"{cell(e['page_number'])} | {cell(e['quote'], 100)} |")

lines += ["", "## Downgraded by judge", "", "| code | decision | quote | judge_reason |", "|---|---|---|---|"]
downgraded.sort(key=lambda e: order.get(e["requirement_code"], len(order)))
lines += [f"| {e['requirement_code']} | {e['judge_decision']} | {cell(e['quote'], 100)} | {cell(e['judge_reason'])} |"
          for e in downgraded]

lines += ["", "## Unverified quotes (top 10 by score)", "", "| code | score | file | page | quote |", "|---|---|---|---|---|"]
unverified = sorted((e for e in evidence if e["verified"] == "none"), key=lambda e: -(e["match_score"] or 0))
for e in unverified[:10]:
    lines.append(f"| {e['requirement_code']} | {e['match_score'] or 0:.1f} | {cell(e['file_name'])} | {cell(e['page_number'])} | "
                 f"{cell(e['quote'], 300)} |")

lines += ["", "## Errors", ""]
errors = [r for r in results if r["status"] == "error"]
lines += [f"- {r['requirement_code']}: {cell(r['error'])}" for r in errors] or ["none"]

REPORT.parent.mkdir(exist_ok=True)
REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")

print("\n".join(summary))
print("report:", REPORT)
sys.exit(0 if run["status"] == "done" and not errors else 1)
