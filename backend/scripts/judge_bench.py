"""قياس القاضي: دقته وثبات قراره لكل نموذج (بدون استخراج وبدون كتابة في القاعدة). له تكلفة.

من مجلد backend:
  python -m scripts.judge_bench --models gpt-4.1-mini,gpt-4.1 --repeats 3
  JUDGE_REASONING_EFFORT=low python -m scripts.judge_bench --models gpt-5.4 --repeats 3 --append

--append يضيف على نتائج سابقة (reports/judge_bench.json) وما يعيد نموذج خلص. التقرير: reports/judge_bench.md
--strictness strict,balanced: يقارن مستويات الصرامة (نتائجه في reports/judge_strictness.json و.md).
حارس التكلفة: بعد كل نموذج نحسب تكلفته، ونوقف لو تجاوز المجموع MAX_COST. والنموذج اللي ما له سعر هنا ما يشتغل.
"""
import argparse
import concurrent.futures as cf
import json
import pathlib
import sys
import time

REPORTS = pathlib.Path(__file__).parent.parent / "reports"
MAX_CALLS = 400
MAX_COST = 1.5   # دولار
# دولار لكل مليون توكن (إدخال، إخراج)
PRICES = {"gpt-5.4": (2.5, 15.0), "gpt-5.4-mini": (0.75, 4.5), "gpt-4.1": (2.0, 8.0), "gpt-4.1-mini": (0.4, 1.6)}
ERROR = "error"


# ---------------------------------------------------------------- حسابات نقية
def is_correct(decision: str, expected: str) -> bool:
    """خطأ الاستدعاء غلط دائماً (ما نحسبه رفضاً صحيحاً)."""
    if decision == ERROR:
        return False
    return (decision == "satisfies") == (expected == "satisfies")


def by_expected(rows: list[dict]) -> dict:
    """نجاح حالات satisfies، ورفض حالات not_satisfies، والحالات اللي غلطت مع قراراتها وأسبابها."""
    out = {"satisfies": [0, 0], "not_satisfies": [0, 0], "leaked": [], "failed": []}
    for r in rows:
        if r["expected"] == "either":
            continue
        ok = [is_correct(d, r["expected"]) for d in r["decisions"]]
        out[r["expected"]][0] += sum(ok)
        out[r["expected"]][1] += len(ok)
        if not all(ok):
            # خطأ الاستدعاء في حالة رفض مو تسرّب (ما انقبل شي)، بس ما نحسبه رفض صحيح
            leak = r["expected"] == "not_satisfies" and "satisfies" in r["decisions"]
            out["leaked" if leak else "failed"].append(r)
    return out


def recommend(strict: list[dict], balanced: list[dict]) -> bool:
    """balanced فقط لو ولا حالة رفض انقلبت في أي تكرار، ونجاح satisfies مساوٍ لـstrict أو أعلى."""
    s, b = by_expected(strict), by_expected(balanced)
    full_rejection = b["not_satisfies"][0] == b["not_satisfies"][1] > 0

    def rate(x):
        return x["satisfies"][0] / x["satisfies"][1] if x["satisfies"][1] else 0.0

    return full_rejection and not b["leaked"] and rate(b) >= rate(s)


def estimate_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """التكلفة التقديرية بالدولار، أو None لو ما نعرف سعر النموذج."""
    if model not in PRICES:
        return None
    i, o = PRICES[model]
    return (input_tokens * i + output_tokens * o) / 1_000_000


def model_cost(m: dict) -> float | None:
    return estimate_cost(m["model"], sum(r["input_tokens"] for r in m["rows"]), sum(r["output_tokens"] for r in m["rows"]))


def total_cost(data: dict) -> float:
    """مجموع النماذج المعروف سعرها."""
    return sum(model_cost(m) or 0.0 for m in data.values())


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
def run_model(model: str, effort: str, cases: list[dict], repeats: int, workers: int, strictness: str | None = None) -> list[dict]:
    from app.config import get_settings
    from app.judge import Judge

    update = {"judge_model": model, "judge_reasoning_effort": effort}
    if strictness:
        update["eval_strictness"] = strictness
    judge = Judge(get_settings().model_copy(update=update))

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
    lines = ["| model | effort | accuracy | unstable cases | accept flips | errors | avg seconds | input tokens | output tokens | cost $ |",
             "|---|---|---|---|---|---|---|---|---|---|"]
    for m in data.values():
        s, cost = summarize(m["rows"]), model_cost(m)
        lines.append(f"| {m['model']} | {m['effort'] or '-'} | {s['accuracy']:.0%} ({s['correct']}/{s['scored']}) | {s['unstable']} | "
                     f"{s['flips']} | {s['errors']} | {s['seconds']:.1f} | {s['input_tokens']} | {s['output_tokens']} | {'unknown' if cost is None else f'{cost:.3f}'} |")
    return lines


def render_strictness(data: dict) -> list[str]:
    lines = ["| level | satisfies passed | not_satisfies rejected | unstable cases | accept flips | errors | calls | cost $ |",
             "|---|---|---|---|---|---|---|---|"]
    for m in data.values():
        s, b, cost = summarize(m["rows"]), by_expected(m["rows"]), model_cost(m)
        calls = sum(len(r["decisions"]) for r in m["rows"])
        lines.append(f"| {m['label']} | {b['satisfies'][0]}/{b['satisfies'][1]} | {b['not_satisfies'][0]}/{b['not_satisfies'][1]} | "
                     f"{s['unstable']} | {s['flips']} | {s['errors']} | {calls} | {cost:.3f} |")
    return lines


def problems(data: dict) -> list[str]:
    """كل حالة تسرّبت أو فشلت، بقرار القاضي وسببه بنصه."""
    out = []
    for m in data.values():
        b = by_expected(m["rows"])
        for kind in ("leaked", "failed"):
            for r in b[kind]:
                i = next(k for k, d in enumerate(r["decisions"]) if not is_correct(d, r["expected"]))
                out.append(f"- [{m['label']}] {kind.upper()} {r['case']} {r['code']} (expected {r['expected']}): {', '.join(r['decisions'])}. "
                           f"reason: {r['reasons'][i]} | parts: {json.dumps(r['parts'][i], ensure_ascii=False)}")
    return out or ["- none"]


def main_strictness(args, levels: list[str]) -> None:
    from app.config import get_settings

    from .judge_cases import get_cases

    cases, s = [c for c in get_cases() if not (args.skip_either and c["expected"] == "either")], get_settings()
    model, effort = s.judge_model or "gpt-4.1", s.judge_reasoning_effort
    if model not in PRICES:
        sys.exit(f"no price for: {model}")
    path = REPORTS / "judge_strictness.json"
    data = json.loads(path.read_text(encoding="utf-8")) if args.append and path.exists() else {}
    REPORTS.mkdir(exist_ok=True)
    for level in levels:
        label = level + (f" ({args.label})" if args.label else "")
        if label in data:
            continue
        before = sum(len(r["decisions"]) for m in data.values() for r in m["rows"])
        if before + len(cases) * args.repeats > args.max_calls:
            sys.exit(f"too many calls: {before} + {len(cases) * args.repeats} > {args.max_calls}")
        if total_cost(data) > args.max_cost:
            print(f"cost guard: total ${total_cost(data):.3f} > ${args.max_cost}, stopping before {label}")
            break
        rows = run_model(model, effort, cases, args.repeats, args.workers, level)
        data[label] = {"model": model, "effort": effort, "label": label, "rows": rows}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{label} done: ${model_cost(data[label]):.3f} (total ${total_cost(data):.3f})", flush=True)

    table, bad = render_strictness(data), problems(data)
    md = ["# Judge strictness bench", "", f"- model: {model}", f"- cases: {len(cases)}", "", *table, "", "## Leaked or failed", "", *bad]
    for m in data.values():
        md += ["", f"## {m['label']}", "", "| case | code | expected | decisions | first reason |", "|---|---|---|---|---|"]
        md += [f"| {r['case']} | {r['code']} | {r['expected']} | {', '.join(r['decisions'])} | {r['reasons'][0].replace('|', ' ')} |" for r in m["rows"]]
    (REPORTS / "judge_strictness.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join([*table, "", *bad]))
    if "strict" in data:
        for label, m in data.items():
            if label.startswith("balanced"):
                print(f"recommend {label}:", recommend(data["strict"]["rows"], m["rows"]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", help="أسماء نماذج مفصولة بفواصل")
    ap.add_argument("--strictness", help="مستويات مفصولة بفواصل: strict,balanced (النموذج من JUDGE_MODEL)")
    ap.add_argument("--label", help="وسم للقياس (مثلاً v2 بعد تعديل النص)")
    ap.add_argument("--skip-either", action="store_true", help="بدون حالات either (ما تدخل في الدقة)")
    ap.add_argument("--max-calls", type=int, default=MAX_CALLS)
    ap.add_argument("--max-cost", type=float, default=MAX_COST)
    ap.add_argument("--repeats", type=int, default=3)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--append", action="store_true")
    args = ap.parse_args()
    if args.strictness:
        levels = [x.strip() for x in args.strictness.split(",") if x.strip()]
        if not set(levels) <= {"strict", "balanced"}:
            sys.exit("--strictness: strict أو balanced")
        return main_strictness(args, levels)
    if not args.models:
        sys.exit("لازم --models أو --strictness")

    from app.config import get_settings

    from .judge_cases import get_cases

    cases = get_cases()
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    effort = get_settings().judge_reasoning_effort
    path = REPORTS / "judge_bench.json"
    data = json.loads(path.read_text(encoding="utf-8")) if args.append and path.exists() else {}

    models = [m for m in models if f"{m}|{effort}" not in data]   # ما نعيد نموذج خلص
    unknown = [m for m in models if m not in PRICES]
    if unknown:
        sys.exit(f"no price for: {', '.join(unknown)} (add it to PRICES first)")

    before = sum(len(r["decisions"]) for m in data.values() for r in m["rows"])
    planned = len(models) * len(cases) * args.repeats
    if before + planned > args.max_calls:
        sys.exit(f"too many calls: {before} + {planned} > {args.max_calls}")

    REPORTS.mkdir(exist_ok=True)
    for model in models:
        if total_cost(data) > args.max_cost:
            print(f"cost guard: total ${total_cost(data):.3f} > ${args.max_cost}, stopping before {model}")
            break
        rows = run_model(model, effort, cases, args.repeats, args.workers)
        data[f"{model}|{effort}"] = {"model": model, "effort": effort, "rows": rows}
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{model} done: ${model_cost(data[f'{model}|{effort}']):.3f} (total ${total_cost(data):.3f})", flush=True)

    table = render(data)
    md = ["# Judge bench", "", f"- cases: {len(cases)}", f"- estimated total cost (known prices): ${total_cost(data):.3f}", "", *table]
    for m in data.values():
        md += ["", f"## {m['model']} (effort: {m['effort'] or '-'})", "", "| case | code | expected | decisions | one reason |", "|---|---|---|---|---|"]
        for r in m["rows"]:
            # نعرض سبب قرار غلط إن وُجد
            wrong = [i for i, d in enumerate(r["decisions"]) if r["expected"] != "either" and not is_correct(d, r["expected"])]
            reason = r["reasons"][wrong[0] if wrong else 0].replace("|", "\\|").replace("\n", " ")
            md.append(f"| {r['case']} | {r['code']} | {r['expected']} | {', '.join(r['decisions'])} | {'WRONG: ' if wrong else ''}{reason} |")
    (REPORTS / "judge_bench.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("\n".join(table))
    print(f"total cost (known prices): ${total_cost(data):.3f}")
    print("report:", REPORTS / "judge_bench.md")


if __name__ == "__main__":
    main()
