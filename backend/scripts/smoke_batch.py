"""Multi-file upload check in the UI (Playwright, development only).

From backend/:
  python -m scripts.smoke_batch                        no cost: upload and evaluation requests are mocked in the browser
  python -m scripts.smoke_batch --live file1 file2     one real upload (costs OpenAI usage)
"""
import argparse
import json
import pathlib
import subprocess
import sys

from .smoke_ui import BASE, REPORTS, launch, start_server

LOG = "#log .a"


def finding(i: int, name: str, kind: str) -> dict:
    ok = {"code": f"S1-P0{i}-C1", "text": f"شرط وهمي {i}", "standard_code": "S1", "status": "evidence_found", "status_label": "مثبت",
          "page": i, "quote": "اقتباس " + "طويل " * 60, "reason": "", "proved_by_other": False}
    part = {**ok, "code": f"S1-P0{i}-C2", "status": "partial", "status_label": "مذكور فقط", "quote": "نص", "reason": "ينقصه تاريخ الاعتماد"}
    conds = [] if kind == "no_match" else [ok, part]
    return {"file_id": f"f{i}", "name": name, "type": "governance", "type_label": "حوكمة", "page_count": 3, "duplicate": kind == "dup",
            "state": "done", "stopped": kind == "stop", "message": "وقفت لحماية رصيدك" if kind == "stop" else None, "errors": 0,
            "counts": {"evidence_found": len(conds) // 2, "partial": len(conds) // 2, "no_evidence": 7},
            "conditions": conds, "score": {"before": 7.5, "after": 7.9}, "cost_usd": 0.0}


class Mock:
    """Answers upload and evaluation requests instead of the server. kinds: each file's case in order (ok/dup/no_match/stop/limit)."""

    def __init__(self, page, kinds=()):
        self.kinds, self.calls, self.files, self.active, self.max_active = list(kinds), [], {}, 0, 0
        page.unroute_all()
        page.route("**/api/files/**", self.handle)
        page.route("**/api/evaluations/**", self.handle)
        page.route("**/__put__/**", lambda r: r.fulfill(status=200, body="{}"))

    def handle(self, route):
        path = route.request.url.split("?")[0].split("/api/")[1]
        self.calls.append((route.request.method, path))
        reply = lambda data, status=200: route.fulfill(status=status, content_type="application/json", body=json.dumps(data))  # noqa: E731
        if path == "files/upload-url":
            body = route.request.post_data_json
            assert len(body["sha256"]) == 64 and body["batch_id"]
            i = len(self.files) + 1
            kind = self.kinds[i - 1] if i <= len(self.kinds) else "ok"
            self.files[f"f{i}"] = (i, body["filename"], kind)
            if kind == "limit":
                return reply({"detail": {"code": "cost_limit", "message": "وقفت لحماية رصيدك"}}, 409)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            return reply({"file": {"id": f"f{i}"}, "duplicate": kind == "dup",
                          "upload": None if kind == "dup" else {"url": f"{BASE}/__put__/{i}", "path": "p", "token": "t"}})
        if path.startswith("evaluations/"):
            return reply({"status": "done", "items_error": 0})
        fid, _, action = path.split("/")[1], None, (path.split("/") + [""])[2]
        i, name, kind = self.files[fid]
        if action == "evaluate":
            status = {"no_match": "no_match"}.get(kind, "started")
            return reply({"status": status, "run_id": "r1", "codes": [] if status == "no_match" else ["A", "B", "C"],
                          "scope": "batch" if kind == "stop" else "file"}, 202)
        if action == "findings":
            self.active -= 1
            return reply(finding(i, name, kind))
        reply({"id": fid, "status": "classified", "error": None, "class_error": None, "primary_category": "governance"})


def enter(page):
    page.goto(BASE + "/", wait_until="load", timeout=90_000)
    page.click("text=يلا نبدأ")
    page.wait_for_selector("#wl", state="detached")
    page.evaluate("vw('chat')")


def choose(page, paths, code="-1"):
    with page.expect_file_chooser() as c:
        page.evaluate(f"pick({code})")
    c.value.set_files([str(p) for p in paths] if len(paths) > 1 else str(paths[0]))
    return c.value


def wait_done(page, ms=120_000):
    page.wait_for_function("!busy&&!window.rkLock", timeout=ms, polling=500)


def mocked(page, tmp, check):
    paths = []
    for i in range(1, 8):
        paths.append(tmp / f"TEST_ملف_{i}.docx")
        paths[-1].write_bytes(f"محتوى {i}".encode())
    enter(page)
    check("RK_LIVE", page.evaluate("window.RK_LIVE") is True)
    page.evaluate("window.wait=function(){return Promise.resolve()}")

    # Two files at once
    mock = Mock(page)
    chooser = choose(page, paths[:2])
    check("الاختيار يقبل عدة ملفات", chooser.is_multiple())
    wait_done(page)
    cards = page.locator("#log .rkf")
    check("رسالتين لملفين", cards.count() == 2, cards.count())
    check("كل رسالة فيها أثبت الملف", all("أثبت الملف" in cards.nth(i).inner_text() for i in range(cards.count())))
    first = cards.first.inner_text()
    check("محتوى الرسالة", all(x in first for x in ("TEST_ملف_1.docx", "حوكمة", "S1-P01-C1", "ص1", "جزئي", "ينقصه تاريخ الاعتماد",
                                                     "فحصت وما لقيت دليل: 7", "الدرجة: 7.5 ← 7.9")), first[:120])
    check("اقتباس حتى 120 حرف", page.evaluate("(function(){var t=document.querySelector('.rkf').innerText.match(/«([^»]*)»/);return t[1].length<=120})()"))
    check("ملخص الدفعة", "خلصت الدفعة: 2 ملف، وثبت 2 شرط" in page.locator(LOG).last.inner_text(), page.locator(LOG).last.inner_text()[-120:])
    check("واحد ورا واحد", mock.max_active == 1, mock.max_active)
    check("لا undefined", "undefined" not in page.locator("#log").inner_text())

    # Limit of 5
    before = cards.count()
    mock = Mock(page)
    choose(page, paths)
    page.wait_for_function("window.rkLock===1", timeout=10_000)
    page.evaluate("$('f').dataset.clicked='';$('f').addEventListener('click',function(){this.dataset.clicked='1'},{once:true});pick(-1)")
    check("ما فيه رفع جديد أثناء المعالجة", page.evaluate("$('f').dataset.clicked") == "")
    wait_done(page)
    check("الحد 5 ملفات", cards.count() - before == 5 and len(mock.files) == 5, f"{cards.count() - before}")
    check("رسالة الحد", "الحد 5 ملفات" in page.locator("#log").inner_text())

    # Duplicate, no match, and cost limit
    mock = Mock(page, ["dup", "no_match", "stop", "ok"])
    choose(page, paths[:4])
    wait_done(page)
    text = page.locator("#log").inner_text()
    check("المكرر", "هذا الملف مرفوع من قبل" in text and ("POST", "files/f1/complete") not in mock.calls
          and ("POST", "files/f1/evaluate") not in mock.calls)
    check("ما ارتبط بأي شرط", "ما ارتبط هذا الملف بأي شرط" in text)
    check("حد الدفعة يوقف الباقي", "وقفت لحماية رصيدك" in text and len(mock.files) == 3, len(mock.files))
    mock = Mock(page, ["ok", "limit", "ok"])
    choose(page, paths[:3])
    wait_done(page)
    check("حد الدفعة قبل الرفع", len(mock.files) == 2 and ("POST", "files/f2/complete") not in mock.calls)

    # Upload for a specific requirement: one file, same path as before
    code = page.evaluate("dgaps().filter(function(x){return x.c.m==='d'})[0].c.code")
    with page.expect_file_chooser() as c:
        page.evaluate(f"pick('{code}')")
    check("الرفع لشرط معين ملف واحد", not c.value.is_multiple())
    page.evaluate("window.__old=0;rkRun=function(){window.__old=1;return Promise.resolve()};")
    c.value.set_files(str(paths[0]))
    page.wait_for_function("window.__old===1", timeout=10_000)
    check("الرفع لشرط معين بالمسار القديم", page.evaluate("window.__old") == 1)
    page.unroute_all()


def live(page, paths, check):
    enter(page)
    s0 = page.evaluate("SCORE.earned")
    ids: list[str] = []
    runs: list[str] = []

    def seen(r):
        if r.request.method == "POST" and r.url.endswith("/evaluate"):
            data = r.json()
            ids.append(r.url.split("/")[-2])
            runs.append(f"{data['status']} شروط={len(data['codes'])}")
        if r.request.method == "POST" and r.url.endswith("/upload-url"):
            print("upload-url:", r.status, "duplicate" if r.ok and r.json().get("duplicate") else "")

    page.on("response", seen)
    choose(page, paths)
    page.wait_for_function("busy", timeout=10_000)
    wait_done(page, 900_000)
    cards = page.locator("#log .rkf")
    for i in range(cards.count()):
        print(f"\n--- رسالة {i + 1} ---\n{cards.nth(i).inner_text()}")
    print("\n--- الملخص ---\n" + page.locator(LOG).last.inner_text())
    print("evaluate:", list(zip(ids, runs)), "| الدرجة:", s0, "->", page.evaluate("SCORE.earned"))
    total = 0.0
    for i in ids:
        f = page.evaluate("(i)=>fetch('/api/files/'+i+'/findings').then(r=>r.json())", i)
        total += f["cost_usd"]
        print("findings:", f["name"], f["counts"], "score", f["score"], "cost", f["cost_usd"], "stopped", f["stopped"], "errors", f["errors"])
    print(f"التكلفة الفعلية (قراءة + تصنيف + تقييم): ${total:.4f}")
    check("رسالة لكل ملف", cards.count() == len(paths), cards.count())
    check("كل رسالة فيها أثبت الملف", all("أثبت الملف" in cards.nth(i).inner_text() for i in range(cards.count())))
    page.screenshot(path=REPORTS / "ui_batch.png")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--live", nargs="+", type=pathlib.Path)
    args = ap.parse_args()
    from tempfile import TemporaryDirectory

    from playwright.sync_api import sync_playwright

    REPORTS.mkdir(exist_ok=True)
    results = []
    errors: list[str] = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), str(detail)))

    server = start_server()
    try:
        with sync_playwright() as pw, TemporaryDirectory() as tmp:
            browser, name = launch(pw)
            print("المتصفح:", name)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            page.on("pageerror", lambda e: errors.append(str(e)))
            if args.live:
                live(page, args.live, check)
            else:
                mocked(page, pathlib.Path(tmp), check)
            browser.close()
    finally:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"], capture_output=True)
        else:
            server.terminate()
    check("لا أخطاء في الصفحة", not errors, errors[:3])
    for n, ok, detail in results:
        print("✅" if ok else "❌", n, f"({detail})" if detail else "")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
