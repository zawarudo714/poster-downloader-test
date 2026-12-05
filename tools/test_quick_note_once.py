"""
Behaviour test: a QUICK NOTE button (GENERIC, WRONG PLACE...) in the zoom
types its note once only (v310, owner 2026-12-05: a mistaken double click
typed it twice). Runs the shipped poster_lightbox.js in headless Chrome.

    python tools/test_quick_note_once.py
"""
import os, sys
from pathlib import Path
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
try:
    from playwright.sync_api import sync_playwright
except ImportError:
    print("SKIP playwright is not installed"); sys.exit(0)
if not os.path.exists(CHROME):
    print("SKIP Chrome is not installed"); sys.exit(0)
ROOT = Path(__file__).resolve().parent.parent
os.chdir(ROOT)
js = open("app/static/js/poster_lightbox.js", encoding="utf-8").read()
html = """<div id="ib-lightbox"><span id="ib-lb-quick"></span><input id="ib-lb-comment"></div>"""
ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
with sync_playwright() as p:
    b = p.chromium.launch(executable_path=CHROME, headless=True)
    pg = b.new_page()
    pg.set_content(html)
    pg.evaluate("""() => { window.PDKeys = {matches: () => false};
      window.fetch = async () => ({ok: true, json: async () => ({notes: ['GENERIC', 'CAMERA ANGLE', 'WRONG PLACE']})}); }""")
    pg.add_script_tag(content=js)
    pg.evaluate("() => PosterLightbox.init({})"); pg.wait_for_timeout(200)
    btn = pg.locator(".lb-quick-note", has_text="GENERIC")
    btn.dblclick()
    a = pg.input_value("#ib-lb-comment")
    pg.locator(".lb-quick-note", has_text="WRONG PLACE").click()
    pg.locator(".lb-quick-note", has_text="WRONG PLACE").click()
    btn.click()
    b2 = pg.input_value("#ib-lb-comment")
    pg.fill("#ib-lb-comment", "looks generic")
    btn.click()
    c = pg.input_value("#ib-lb-comment")
    b.close()
ok(a == "GENERIC", f"a double click types the note once (got {a!r})")
ok(b2 == "GENERIC, WRONG PLACE", f"pressing notes again adds nothing already there (got {b2!r})")
ok(c == "looks generic, GENERIC", f"a word inside your own comment is not the note (got {c!r})")
print("ALL PASS")
