"""Write the dashboard data of an evaluation run to reports/dashboard_sample.json (no server needed).

From backend/:  python -m scripts.export_dashboard [--run RUN_ID | --current]
Without --run, uses the latest finished run. With --current: the live view (latest result per requirement).
"""
import argparse
import json
import pathlib
import sys
from uuid import UUID

from app.config import get_settings
from app.dashboard import build_current, build_dashboard, latest_done_run
from app.evaluate import get_evaluator

ap = argparse.ArgumentParser()
ap.add_argument("--run", type=UUID)
ap.add_argument("--current", action="store_true")
args = ap.parse_args()

OUT = pathlib.Path(__file__).parent.parent / "reports" / "dashboard_sample.json"

with get_evaluator().connect() as db:
    if args.current:
        run_id, data = "current", build_current(db, get_settings().association_name)
    else:
        run_id = args.run or latest_done_run(db)
        if not run_id or not db.execute("select 1 from evaluation_runs where id = %s", (run_id,)).fetchone():
            sys.exit("no evaluation run found")
        data = build_dashboard(db, run_id, get_settings().association_name)

OUT.parent.mkdir(exist_ok=True)
OUT.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

print("run:", run_id)
print("keys:", ", ".join(data))
print("score:", json.dumps(data["score"]))
print("counts:", json.dumps(data["counts"]))
print(f"practices: {len(data['practices'])} | conditions: {sum(p['total'] for p in data['practices'])} | "
      f"evidence: {sum(len(c['ev']) for p in data['practices'] for c in p['conds'])} | "
      f"documents: {len(data['documents'])} | log: {len(data['log'])}")
print("file:", OUT)
