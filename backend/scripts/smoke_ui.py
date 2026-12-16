"""UI check in a real browser (Playwright, development only: pip install playwright, then playwright install chromium).

From backend/:
  python -m scripts.smoke_ui                                 rendering only (no OpenAI calls)
  python -m scripts.smoke_ui --upload file.docx --code S1-...  one real upload and one requirement evaluation (costs OpenAI usage)
"""
import argparse
import json
import pathlib
import subprocess
import sys
import time
import urllib.request

ROOT = pathlib.Path(__file__).parent.parent
REPORTS = ROOT / "reports"
PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"


def start_server():
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)],
        cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    for _ in range(60):
        try:
            urllib.request.urlopen(f"{BASE}/api/health", timeout=2)
            return p
        except OSError:
            if p.poll() is not None:
                break
            time.sleep(0.5)
    p.kill()
    sys.exit("السيرفر ما اشتغل")


def launch(pw):
    """Playwright's Chromium, or the installed Edge if it is missing."""
    try:
        return pw.chromium.launch(), "chromium"
    except Exception:
        return pw.chromium.launch(channel="msedge"), "msedge"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--upload", type=pathlib.Path)
    ap.add_argument("--code")
    args = ap.parse_args()
    if bool(args.upload) != bool(args.code):
        sys.exit("--upload و--code مع بعض")

    from playwright.sync_api import sync_playwright

    REPORTS.mkdir(exist_ok=True)
    results: list[tuple[str, bool, str]] = []

    def check(name, ok, detail=""):
        results.append((name, bool(ok), str(detail)))

    server = start_server()
    try:
        with sync_playwright() as pw:
            browser, name = launch(pw)
            print("المتصفح:", name)
            page = browser.new_page(viewport={"width": 1280, "height": 900})
            errors: list[str] = []
            page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(BASE + "/", wait_until="load", timeout=90_000)

            check("RK_LIVE", page.evaluate("window.RK_LIVE") is True)
            data = page.evaluate("JSON.parse(JSON.stringify(KD))")
            page.click("text=يلا نبدأ")
            page.wait_for_selector("#wl", state="detached")

            check("لوحة التحكم", page.locator("#dash .pcard").count() == 2 and page.locator("#dash .srow").count() == 3)
            check("الدرجة المعروضة", f"{data['score']['earned']:g}" in page.locator("#dash .tot").inner_text(),
                  page.locator("#dash .tot").inner_text()[:80])
            check("لا undefined في اللوحة", "undefined" not in page.locator("#dash").inner_text())
            page.screenshot(path=REPORTS / "ui_dash.png")

            page.click(".vn button[data-v=file]")
            check("ملف الجمعية", page.locator("#fv").is_visible() and page.locator("#kf .kfile").count() > 0,
                  f"{page.locator('#kf .kfile').count()} صف")
            page.click(".kt button[data-t=kp]")
            shown = page.locator("#kp .kc .kr .kname .pt").count()
            check("عدد الممارسات", shown == len(data["practices"]), f"{shown} من {len(data['practices'])}")
            check("لا undefined في الملف", "undefined" not in page.locator("#fv").inner_text())
            page.screenshot(path=REPORTS / "ui_file.png")

            # Every 'show evidence' button must highlight its quote
            total = page.locator("#kp .klink").count()
            marked = 0
            for i in range(total):
                page.click(".kt button[data-t=kp]")
                page.locator("#kp .klink").nth(i).click()
                marked += page.locator("#ke mark").count() == 1 and page.locator("#ke .kpage").is_visible()
            expected = sum(len(c["ev"]) for p in data["practices"] for c in p["conds"] if c["m"] != "f")
            check("عرض الدليل مع التظليل", total == expected and marked == total > 0, f"{marked} من {total} (JSON: {expected})")

            # The scripted chat keeps working
            page.evaluate("vw('chat')")
            page.evaluate("window.wait=function(){return Promise.resolve()}")
            page.evaluate("ask('وش المواعيد القريبة؟')")
            page.wait_for_function("!busy", timeout=20_000)
            check("المحادثة المبرمجة", "أقرب موعد" in page.locator("#log").inner_text())

            if args.upload:
                find = "(code)=>allc().filter(function(y){return y.c.code===code})[0].c.st"
                before = page.evaluate(find, args.code)
                score0 = page.evaluate("SCORE.earned")
                with page.expect_file_chooser() as chooser:
                    page.evaluate("(code)=>pick(code)", args.code)
                chooser.value.set_files(str(args.upload))
                page.wait_for_function("busy", timeout=10_000)
                page.wait_for_function("!busy", timeout=600_000)
                reply = page.locator("#log .a").last.inner_text()
                print("\n--- الرد ---\n" + reply + "\n")
                after = page.evaluate(find, args.code)
                print(f"{args.code}: {before} -> {after} | الدرجة: {score0} -> {page.evaluate('SCORE.earned')}")
                page.screenshot(path=REPORTS / "ui_upload.png")
                check("الرفع الحقيقي", "✕" not in reply and after != before, f"{before} -> {after}")

            check("لا أخطاء console", not errors, errors[:3])
            browser.close()

            # Without the backend (local file): falls back to the sample
            browser, _ = launch(pw)
            page = browser.new_page()
            page.goto((ROOT / "static" / "index.html").as_uri(), wait_until="domcontentloaded")
            check("بدون الباك ترجع للعينة", page.evaluate("window.RK_LIVE === false && KD === KD_SAMPLE"))
            browser.close()
    finally:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/PID", str(server.pid), "/T", "/F"], capture_output=True)
        else:
            server.terminate()

    for n, ok, detail in results:
        print("✅" if ok else "❌", n, f"({detail})" if detail else "")
    (REPORTS / "smoke_ui.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0 if all(ok for _, ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
