"""
Behaviour test: two browser tabs in two projects stay apart, and the quote
posters' screens show quote facts, not travel's machinery (2026-12-08).

The owner's report: with Travel Locations in one Chrome tab and Quote
Posters in another, a click in one tab opened the project last chosen in the
OTHER, because the project lived only in a shared cookie. A "tab" here is a
request sequence carrying its own X-Project header or ?project= on the SAME
cookie, exactly what static/js/project_tab.js makes the browser send.

Checked:
  * header, then ?project=, then the cookie decide the project; a slug the
    user may not see is ignored (a worker cannot reach quotes by header);
  * a redirect keeps the page's project; a project switch does not;
  * every admin page says its project (<meta name="pd-project">);
  * quotes nav: no Stats / Usage / Peek, no FINDING PICTURES; those pages
    send a quotes tab Home; the Stats project filter never lists quotes;
  * quotes Home, Pipeline, Settings, Title List, Approve Artwork speak quote;
  * Settings says whose Storage Box is really used (inherited from travel);
  * travel's screens unchanged on every one of those points.

Throw-away SQLite database. Run from the repo root:

    python tools/test_project_tabs.py
"""
import json
from datetime import date
import os
import re
import sys
import tempfile
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_tabs_test_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
(_TMP / "quotes").mkdir(parents=True)
(_TMP / "quotes" / "runner_status.json").write_text(json.dumps(
    {"state": "rendering", "done": 200, "total": 9968, "ready": 3,
     "needs_look": 1, "failed": 0, "current": "q-0201"}), encoding="utf-8")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from app.db import init_db, SessionLocal
from app import models as M, pipeline as P
from app.auth import make_session_cookie
from app.config import SESSION_COOKIE_NAME
from app.main import app

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
P.sync_projects(db)
db.add_all([M.User(username="boss", password_hash="x", role="admin"),
            M.User(username="wk", password_hash="x", role="worker")])
db.commit()
travel = db.query(M.Project).filter_by(slug="travel").one()
quotes = db.query(M.Project).filter_by(slug="quotes").one()
boss = db.query(M.User).filter_by(username="boss").one()

# One quote on the site: imported, waiting for review (W and B).
t = M.MasterTitle(title="Be kind", external_id=7, project_id=quotes.id, status="complete")
db.add(t); db.flush()
for v in ("W", "B"):
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss",
                       filename=f"7-{v}.jpg", variant=v, title_folder_path="7. Be kind",
                       project_folder="Quote_Posters", original_save_date=date(2026, 12, 8),
                       source_url="quote:q-0007")
    db.add(sp); db.flush()
    db.add(M.ProcessedImage(saved_poster_id=sp.id, project_id=quotes.id,
                            storage_path=f"x/7-{v}.jpg", filename=f"7-{v}.jpg",
                            is_current=1, review_status="pending", attempt=2))
db.add(M.MasterTitle(title="Paris", external_id=1, project_id=travel.id, status="pending"))
db.commit()


def client(user="boss", cookie_project="travel"):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(SESSION_COOKIE_NAME, make_session_cookie(user))
    if cookie_project:
        c.cookies.set("pd_project", cookie_project)
    return c


def pulse_slug(c, **kw):
    r = c.get("/admin/api/pulse", **kw)
    return (r.json().get("project") or {}).get("slug")


def meta(html):
    m = re.search(r'<meta name="pd-project" content="([^"]*)">', html)
    return m.group(1) if m else None


# ── 1 · TWO TABS, ONE COOKIE ─────────────────────────────────────────────
c = client()   # the cookie says travel: travel was chosen last, in "tab A"
ok(pulse_slug(c) == "travel", "positive control: no header, the cookie decides (travel)")
ok(pulse_slug(c, headers={"X-Project": "quotes"}) == "quotes",
   "tab B's fetch carries X-Project: quotes and gets quotes on a travel cookie")
ok(pulse_slug(c) == "travel", "tab A, asked next, still gets travel (nothing leaked)")
ok(pulse_slug(c, params={"project": "quotes"}) == "quotes", "?project=quotes alone decides too")
ok(pulse_slug(c, headers={"X-Project": "travel"}, params={"project": "quotes"}) == "travel",
   "the header wins over the query parameter")
ok(pulse_slug(c, headers={"X-Project": "nope"}) == "travel", "an unknown slug falls back to the cookie")
r = c.get("/admin/pipeline/api/settings", headers={"X-Project": "quotes"})
ok(r.json()["project"]["slug"] == "quotes", "the pipeline API (pipeline_admin._project) follows the header")
cq = client(cookie_project="quotes")
ok(pulse_slug(cq, headers={"X-Project": "travel"}) == "travel",
   "and the other way round: a travel tab on a quotes cookie stays travel")

w = client("wk", cookie_project=None)
r = w.get("/api/state", headers={"X-Project": "quotes"})
ok(r.status_code in (200, 404) or r.status_code < 500, f"worker request answered ({r.status_code})")
from app.projects import active_project


class _Req:   # the smallest request active_project needs
    def __init__(self, h=None, q=None, ck=None):
        self.headers, self.query_params, self.cookies = h or {}, q or {}, ck or {}


wk = db.query(M.User).filter_by(username="wk").one()
ok(active_project(_Req(h={"x-project": "quotes"}), db, wk).slug == "travel",
   "a worker cannot reach a project he is not given by sending its header")
ok(active_project(_Req(h={"x-project": "quotes"}), db, boss).slug == "quotes",
   "positive control: the admin can")

# ── 2 · PAGES SAY THEIR PROJECT; REDIRECTS KEEP IT ───────────────────────
r = c.get("/admin/home", params={"project": "quotes"})
ok(r.status_code == 200 and meta(r.text) == "quotes", "quotes Home says pd-project=quotes on a travel cookie")
ok("Quote Posters</title>" in r.text, "the browser tab title names the project")
ok("project_tab.js" in r.text, "project_tab.js is loaded")
r2 = c.get("/admin/home")
ok(meta(r2.text) == "travel", "travel Home says pd-project=travel")
ok(meta(c.get("/admin").text) == "", "the master dashboard says no project")

r = c.get("/admin/pipeline/greenlight", params={"project": "quotes"})
ok(r.status_code == 303 and r.headers["location"] == "/admin/pipeline?project=quotes",
   f"a redirect keeps the page's project ({r.headers.get('location')})")
r = c.get("/admin/pipeline/greenlight", headers={"X-Project": "quotes"})
ok(r.headers.get("location") == "/admin/pipeline?project=quotes", "also when the project came by header")
r = client().get("/admin/project/quotes", params={"project": "travel"})   # its own cookie jar
ok(r.status_code == 303 and r.headers["location"] == "/admin/home",
   "entering a project is NOT tagged with the page it was clicked from")
ok(c.get("/admin/pipeline/greenlight").status_code == 200, "travel keeps its Greenlight")

# Top-bar project buttons (owner 2026-12-08): every admin screen, one per
# project, the one you are in marked; the link is the exempt project switch.
import re as _re
def topbar(html):
    return html.split('<nav class="topnav"', 1)[0]
for where, html, here in (("master", c.get("/admin").text, None),
                          ("travel", c.get("/admin/home").text, "travel"),
                          ("quotes", c.get("/admin/home", params={"project": "quotes"}).text, "quotes")):
    head = topbar(html)
    ok('href="/admin/project/travel"' in head and 'href="/admin/project/quotes"' in head,
       f"{where}: the top bar has a button for each project")
    marked = _re.findall(r'href="/admin/project/(\w+)" class="tp-proj is-here"', head)
    ok(marked == ([here] if here else []), f"{where}: marked as current: {marked}")

# ── 3 · NOTHING LEADS FROM QUOTES INTO TRAVEL'S MACHINERY ────────────────
hq = c.get("/admin/home", params={"project": "quotes"}).text
ht = c.get("/admin/home").text
for link in ("/admin/stats", "/admin/usage", "/admin/peek"):
    ok(link + '"' not in hq and link + '"' in ht, f"{link}: not in the quotes nav, still in travel's")
ok("FINDING PICTURES" not in hq and "THE QUOTE POSTERS" in hq, "quotes band is THE QUOTE POSTERS")
ok("FINDING PICTURES" in ht, "travel band unchanged")
for path in ("/admin/stats", "/admin/usage", "/admin/peek", "/admin/peek/wk"):
    r = c.get(path, params={"project": "quotes"})
    ok(r.status_code == 303 and r.headers["location"].startswith("/admin/home?project=quotes"),
       f"{path} in a quotes tab goes to the quotes Home")
from app.routes.admin import projects_with_workers
ok([p.slug for p in projects_with_workers(db)] == ["travel"],
   "the Stats project filter offers travel and never the quote posters")
r = c.get("/admin/stats")
ok(r.status_code == 200 and "Quote Posters" not in r.text.split("<main", 1)[-1],
   "travel's Stats opens, and its project filter never lists the quote posters")

# ── 4 · QUOTES HOME, PIPELINE, SETTINGS, TITLE LIST ──────────────────────
pq = c.get("/admin/api/pulse", headers={"X-Project": "quotes"}).json()
labels = [s["label"] for s in pq["strip"]]
ok(labels[0] == "quotes rendered" and pq["strip"][0]["n"] == "200 of 9,968",
   f"quotes Home starts with the renderer: {pq['strip'][0]}")
ok(not any("claimed" in l or "greenlight" in l or "processed" in l for l in labels),
   "no worker or painting stage on the quotes Home")
ok(set(pq["badges"]) <= {"review", "attention"} and pq["badges"]["review"] == 1,
   f"quotes badges: only review (1 quote) and attention ({pq['badges']})")
ok(pq["project"]["has_workers"] is False, "the pulse says quotes has no workers")
pt = c.get("/admin/api/pulse").json()
ok(pt["strip"][0]["label"] == "waiting to be claimed" and "browse" in pt["badges"],
   "travel's Home strip and badges unchanged")

r = c.get("/admin/pipeline/api/quotes", headers={"X-Project": "quotes"})
d = r.json()
ok(r.status_code == 200 and d["runner"]["state"] == "rendering" and d["stages"]["waiting_review"] == 1
   and d["stages"]["total"] == 9968 and d["release_min"] == 5,
   "the quotes Pipeline numbers: renderer, waiting for review, release guard")
ok(c.get("/admin/pipeline/api/quotes").status_code == 404, "travel has no quotes panel")
html = c.get("/admin/pipeline", params={"project": "quotes"}).text
ok("data-quotes-pipeline" in html and "admin_quotes_pipeline.js" in html
   and "RUN PROCESS NOW" not in html, "quotes Pipeline: the quote panel, no RUN PROCESS NOW")
html = c.get("/admin/pipeline").text
ok("data-quotes-pipeline" not in html and "RUN PROCESS NOW" in html, "travel Pipeline unchanged")

hs = c.get("/admin/pipeline/settings", params={"project": "quotes"}).text
ok('data-settings-group="review"' in hs and "REVIEW &amp; STORAGE" in hs
   and "TEST IMAGE GENERATION" not in hs, "quotes Settings: review batch size, no paid test generation")
ht = c.get("/admin/pipeline/settings").text
ok('data-settings-group="review"' not in ht and ">PROCESSING<" in ht, "travel Settings unchanged")
ha = c.get("/admin/pipeline/review", params={"project": "quotes"}).text
ok("data-review-batch-size" in ha, "Approve Artwork's quotes start screen has the batch-size box")

r = c.post("/admin/pipeline/api/settings", headers={"X-Project": "quotes"},
           json={"settings": {"review_batch_size": 7}, "scope": "project"})
ok(r.status_code == 200 and P.get_setting(db, "review_batch_size", project=quotes) == 7
   and P.get_setting(db, "review_batch_size", project=travel) == 20,
   "saving it in a quotes tab changes quotes only (7), travel keeps 20")

# Storage: quotes has no host of its own, travel has one.
P.set_setting(db, "storage_sftp_host", "u642720.example.de", project=travel)
P.set_setting(db, "storage_sftp_user", "u642720", project=travel)
db.commit()
s = c.get("/admin/pipeline/api/settings", headers={"X-Project": "quotes"}).json()["storage_sign_in"]
ok(s["source"] == "inherited" and s["host"] == "u642720.example.de" and s["from"] == travel.name,
   f"quotes Settings says it uses {travel.name}'s Storage Box ({s})")
s = c.get("/admin/pipeline/api/settings").json()["storage_sign_in"]
ok(s["source"] == "own", "travel's sign-in is its own")
P.set_setting(db, "storage_sftp_host", "other.example.de", project=quotes)
db.commit()
s = c.get("/admin/pipeline/api/settings", headers={"X-Project": "quotes"}).json()["storage_sign_in"]
ok(s["source"] == "own" and s["host"] == "other.example.de", "once quotes sets its own, that one is shown")

hm = c.get("/admin/master", params={"project": "quotes"}).text
ok("200 of 9,968 rendered" in hm and "data-quotes" in hm and "IMPORT FROM CSV" not in hm,
   "quotes Title List: '200 of 9,968 rendered', quote columns, no CSV import")
items = c.get("/admin/api/master", headers={"X-Project": "quotes"}).json()["items"]
ok(items and items[0]["quote"] == {"version": "v2", "review": "waiting for review", "upload": ""},
   f"a quote row says render version and review state ({items[0].get('quote')})")
tm = c.get("/admin/master").text
ok("IMPORT FROM CSV" in tm and "data-quotes" not in tm, "travel's Title List unchanged")
ti = c.get("/admin/api/master").json()["items"]
ok(ti and ti[0]["title"] == "Paris" and "quote" not in ti[0], "travel rows carry no quote facts")

# ── 5 · THE BROWSER HALF (static/js/project_tab.js), in Node ─────────────
import shutil, subprocess
root = Path(__file__).resolve().parent.parent
if shutil.which("node"):
    out = subprocess.run(["node", str(root / "tools" / "test_project_tab.js"),
                          str(root / "app" / "static" / "js" / "project_tab.js")],
                         capture_output=True, text=True)
    print(out.stdout.rstrip())
    ok(out.returncode == 0, "project_tab.js tags fetch, XHR, links and the address bar")
else:
    print("SKIP project_tab.js browser half: node is not installed")

print("ALL PASS")
