"""Data contract: does the backend data match the shape of the UI sample (KD_SAMPLE in static/index.html)?

From backend/:  python -m scripts.check_ui_contract [--file data.json]
Without --file, compares live data from the database, or reports/dashboard_sample.json if there is no connection.
"""
import argparse
import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).parent.parent
INDEX = ROOT / "static" / "index.html"
FALLBACK = ROOT / "reports" / "dashboard_sample.json"

# Extra backend keys the UI does not use
ALLOWED_EXTRA = {"$.run_id", "$.generated_at", "$.score.metrics"}
MAPS = {"$.documents"}     # Keyed by ids, so compare values only
ALLOWED = {
    "m": {"d", "f", "b"}, "st": {"ok", "men", "none", None}, "g": {0, 1, 2},
    "strength": {"يثبت", "يذكر فقط"}, "verification": {"ok", "page_corrected"},
}


def read_sample(html: str) -> dict:
    """KD_SAMPLE from the UI page."""
    m = re.search(r"var KD_SAMPLE=(\{.*\});$", html, re.M)
    if not m:
        raise ValueError("KD_SAMPLE مو موجود في الصفحة")
    return json.loads(m[1])


def _union(items: list) -> dict:
    """One item holding every key of the list's items (some have empty inner lists)."""
    out: dict = {}
    for x in items:
        for k, v in x.items():
            if isinstance(v, list) and isinstance(out.get(k), list):
                out[k] = out[k] + v
            elif k not in out or out[k] is None:
                out[k] = v
    return out


def compare_keys(sample, real, path="$") -> list[str]:
    """Missing or extra keys, or different types, at every level."""
    problems = []
    if isinstance(sample, dict) and isinstance(real, dict):
        if path in MAPS:
            return compare_keys(list(sample.values()), list(real.values()), path + ".*")
        problems += [f"{path}.{k}: ناقص" for k in sample if k not in real]
        problems += [f"{path}.{k}: زيادة" for k in real if k not in sample and f"{path}.{k}" not in ALLOWED_EXTRA]
        for k in sample:
            if k in real:
                problems += compare_keys(sample[k], real[k], f"{path}.{k}")
    elif isinstance(sample, list) and isinstance(real, list):
        if sample and isinstance(sample[0], dict):
            shape = _union(sample)
            for x in real:
                problems += compare_keys(shape, x, path + "[]")
    elif isinstance(sample, (dict, list)) or isinstance(real, (dict, list)):
        if real is not None or sample is not None:
            problems.append(f"{path}: نوع مختلف")
    return list(dict.fromkeys(problems))


def check_values(real: dict, page_counts: dict | None = None) -> list[str]:
    """Allowed values, and evidence linked to its pages. page_counts: actual page count of each file (if available)."""
    problems = []

    def allowed(field, value, where):
        if value not in ALLOWED[field]:
            problems.append(f"{where}.{field}: قيمة غير مسموحة {value!r}")

    docs = real["documents"]
    for i, d in docs.items():
        if not isinstance(d["pages"], list) or not all(isinstance(t, str) for t in d["pages"]):
            problems.append(f"documents[{i}].pages: لازم قائمة نصوص")
        elif page_counts is not None and len(d["pages"]) != page_counts.get(i):
            problems.append(f"documents[{i}].pages: الطول {len(d['pages'])} وصفحات الملف {page_counts.get(i)}")
    for p in real["practices"]:
        allowed("g", p["g"], p["code"])
        for c in p["conds"]:
            allowed("m", c["m"], c["code"])
            allowed("st", c["st"], c["code"])
            for e in c["ev"]:
                allowed("strength", e["strength"], c["code"])
                allowed("verification", e["verification"], c["code"])
                doc = docs.get(e["doc_id"])
                if doc is None:
                    problems.append(f"{c['code']}: الملف {e['doc_id']} مو في documents")
                elif not 1 <= e["page"] <= len(doc["pages"]):
                    problems.append(f"{c['code']}: الصفحة {e['page']} خارج صفحات الملف")
                elif e["quote"] not in doc["pages"][e["page"] - 1]:
                    problems.append(f"{c['code']}: الاقتباس مو موجود حرفياً في الصفحة")
    return problems


def live_data():
    """(Live data, page count of each file) from the database."""
    import psycopg
    from psycopg.rows import dict_row

    from app.config import get_settings
    from app.dashboard import build_current

    s = get_settings()
    with psycopg.connect(s.database_url, row_factory=dict_row, prepare_threshold=None, connect_timeout=15) as db:
        db.read_only = True
        data = build_current(db, s.association_name)
        counts = {
            str(r["id"]): r["n"] for r in db.execute(
                """select f.id, greatest(coalesce(f.page_count, 0), coalesce(max(p.page_number), 0))::int as n
                   from files f left join pages p on p.file_id = f.id group by f.id"""
            )
        }
    return data, counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", type=pathlib.Path)
    args = ap.parse_args()
    sample = read_sample(INDEX.read_text(encoding="utf-8"))
    counts = None
    if args.file:
        real, source = json.loads(args.file.read_text(encoding="utf-8")), str(args.file)
    else:
        try:
            real, counts = live_data()
            source = "القاعدة (build_current)"
        except Exception as e:
            if not FALLBACK.exists():
                print(f"ما فيه اتصال بالقاعدة ({type(e).__name__}) ولا ملف {FALLBACK.name}، انتخطّى الفحص.")
                return 0
            real, source = json.loads(FALLBACK.read_text(encoding="utf-8")), f"{FALLBACK.name} (القاعدة: {type(e).__name__})"

    problems = compare_keys(sample, real) + check_values(real, counts)
    conds = [c for p in real["practices"] for c in p["conds"]]
    print("المصدر:", source)
    print(f"ممارسات {len(real['practices'])} | شروط {len(conds)} | أدلة {sum(len(c['ev']) for c in conds)} | "
          f"ملفات {len(real['documents'])} | حجم JSON {len(json.dumps(real, ensure_ascii=False).encode()) // 1024} كيلوبايت")
    for x in problems[:30]:
        print("❌", x)
    print("✅ العقد مطابق" if not problems else f"❌ مخالفات: {len(problems)}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
