"""قياس القاضي: دقته وثبات قراره لكل نموذج (بدون استخراج وبدون كتابة في القاعدة). له تكلفة.

من مجلد backend:
  python -m scripts.judge_bench --models gpt-4.1-mini,gpt-4.1 --repeats 5
  JUDGE_REASONING_EFFORT=low python -m scripts.judge_bench --models gpt-5.4 --repeats 5 --append

--append يضيف على نتائج سابقة (reports/judge_bench.json) بدل ما يبدأ من جديد. التقرير: reports/judge_bench.md
"""
import argparse
import concurrent.futures as cf
import json
import pathlib
import sys
import time

REPORTS = pathlib.Path(__file__).parent.parent / "reports"
MAX_CALLS = 400
ERROR = "error"


# ---------------------------------------------------------------- حسابات نقية
def is_correct(decision: str, expected: str) -> bool:
    """خطأ الاستدعاء غلط دائماً (ما نحسبه رفضاً صحيحاً)."""
    if decision == ERROR:
        return False
    return (decision == "satisfies") == (expected == "satisfies")


def summarize(rows: list[dict]) -> dict:
    """rows: [{case, expected, decisions: [...], seconds: [...], input_tokens, output_tokens}] لنموذج واحد."""
    scored = [r for r in rows if r["expected"] != "either"]
    answers = [is_correct(d, r["expected"]) for r in scored for d in r["decisions"]]
    seconds = [s for r in rows for s in r["seconds"]]
    return {
        "correct": sum(answers),
        "scored": len(answers),
        "accuracy": sum(answers) / len(answers) if answers else 0.0,
        "unstable": sum(len(set(r["decisions"])) > 1 for r in rows),
        # تذبذب القبول نفسه: satisfies مرة وغيره مرة (partial مقابل does_not_satisfy ما يغيّر النتيجة)
        "flips": sum(len({d == "satisfies" for d in r["decisions"]}) > 1 for r in rows),
        "errors": sum(d == ERROR for r in rows for d in r["decisions"]),
        "seconds": sum(seconds) / len(seconds) if seconds else 0.0,
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
    }


# ---------------------------------------------------------------- التشغيل
def run_model(model: str, effort: str, cases: list[dict], repeats: int, workers: int) -> list[dict]:
    from app.config import get_settings
    from app.judge import Judge

    judge = Judge(get_settings().model_copy(update={"judge_model": model, "judge_reasoning_effort": effort}))

    def one(case):
        t0 = time.time()
        try:
            d, u = judge.judge(case["requirement"], case["file"], case["doc_type"], case["page_text"], case["quote"])
            return d["decision"], d["reason"], d["parts"], time.time() - t0, u.input_tokens, u.output_tokens
        except Exception as e:
            return ERROR, f"{type(e).__name__}: {str(e)[:120]}", [], time.time() - t0, 0, 0

    rows = []
    with cf.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [[pool.submit(one, c) for _ in range(repeats)] for c in cases]
        for c, fs in zip(cases, futures):
            out = [f.result() for f in fs]
            rows.append({
                "case": c["id"], "code": c["code"], "expected": c["expected"],
                "decisions": [o[0] for o in out], "reasons": [o[1] for o in out], "parts": [o[2] for o in out],
                "seconds": [o[3] for o in out], "input_tokens": sum(o[4] for o in out),
                "output_tokens": sum(o[5] for o in out),
            })
    return rows


def render(data: dict) -> list[str]:
    lines = ["| model | effort | accuracy | unstable cases | accept flips | errors | avg seconds | input tokens | output tokens |",
             "|---|---|---|---|---|---|---|---|---|"]
    for m in data.values():
        s = summarize(m["rows"])
        lines.append(f"| {m['model']} | {m['effort'] or '-'} | {s['accuracy']:.0%} ({s['correct']}/{s['scored']}) | {s['unstable']} | "
                     f"{s['flips']} | {s['errors']} | {s['seconds']:.1f} | {s['input_tokens']} | {s['output_tokens']} |")
    return lines


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True, help="أسماء نماذج مفصولة بفواصل")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--append", action="store_true")
    args = ap.parse_args()

    from app.config import get_settings

    from .judge_cases import get_cases

    cases = get_cases()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    effort = get_settings().judge_reasoning_effort
    path = REPORTS / "judge_bench.json"
    data = json.loads(path.read_text(encoding="utf-8")) if args.append and path.exists() else {}

    before = sum(len(r["decisions"]) for m in data.values() for r in m["rows"])
    planned = len(models) * len(cases) * args.repeats
    if before + planned > MAX_CALLS:
        sys.exit(f"too many calls: {before} + {planned} > {MAX_CALLS}")

    REPORTS.mkdir(exist_ok=True)
    for model in models:
        rows = run_model(model, effort, cases, args.repeats, args.workers)
        data[f"{model}|{effort}"] = {"model": model, "effort": effort, "rows": rows}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(model, "done", flush=True)

    table = render(data)
    md = ["# Judge bench", "", f"- cases: {len(cases)}", "", *table]
    for m in data.values():
        md += ["", f"## {m['model']} (effort: {m['effort'] or '-'})", "", "| case | code | expected | decisions | one reason |", "|---|---|---|---|---|"]
        for r in m["rows"]:
            # نعرض سبب قرار غلط إن وُجد
            wrong = [i for i, d in enumerate(r["decisions"]) if r["expected"] != "either" and not is_correct(d, r["expected"])]
            reason = r["reasons"][wrong[0] if wrong else 0].replace("|", "\\|").replace("\n", " ")
            md.append(f"| {r['case']} | {r['code']} | {r['expected']} | {', '.join(r['decisions'])} | {'WRONG: ' if wrong else ''}{reason} |")
    (REPORTS / "judge_bench.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(table))
    print("report:", REPORTS / "judge_bench.md")


if __name__ == "__main__":
    main()
