"""
Guard: no travel-only mechanism is shown or callable inside the quote posters
(owner, 2026-12-08: "we still have TP mechanism like use my own picture,
please find ALL mechanisms that arent supposed to be there and remove them").

Seeds a quotes project with every source of a Needs Attention card (a quote
the engine package took down, a quote waiting for review, a failed upload, a
stalled upload) and travel with the same, then, through the test client:

  1. renders every quotes page (each Pipeline door only with the sections it
     can open) and every quotes API the screens draw from, and fails on any
     travel-only word or control (TRAVEL_WORDS below);
  2. checks travel still shows its own (positive control: the scan can see);
  3. posts to EVERY route guarded by quotes_view.travel_only from a quotes
     tab and expects a refusal (409), found mechanically from the router so a
     newly guarded route is covered without editing this file;
  4. the worker-only pages send a quotes tab Home;
  5. the All Projects card for quotes shows quote stages, and its AWAITING YOU
     equals the Approve Artwork badge; "Working on" is readable.

JavaScript-drawn text is covered through the APIs it draws from; text that
exists only inside a .js file is NOT scanned here (see the report).

    python tools/test_quotes_screens.py
"""
import json
import os
import re
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_qscreens_test_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
(_TMP / "quotes").mkdir(parents=True)
(_TMP / "quotes" / "runner_status.json").write_text(json.dumps(
    {"state": "rendering", "done": 200, "total": 9968, "ready": 3, "needs_look": 0,
     "failed": 0, "current": ["q-be-kind-1a2b3", "q-new-one-9f9f9"]}), encoding="utf-8")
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
db.add(M.User(username="boss", password_hash="x", role="admin"))
db.commit()
travel = db.query(M.Project).filter_by(slug="travel").one()
quotes = db.query(M.Project).filter_by(slug="quotes").one()
boss = db.query(M.User).filter_by(username="boss").one()
now = datetime.utcnow()


def title(proj, n, name, status="complete"):
    t = M.MasterTitle(title=name, external_id=n, project_id=proj.id, status=status)
    db.add(t); db.flush()
    return t


def poster(t, proj, variant, review, src, unusable_by=None):
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss",
                       filename=f"{t.external_id}-{variant}.jpg", variant=variant,
                       title_folder_path=f"{t.external_id}. {t.title}", project_folder="x",
                       original_save_date=date(2026, 12, 8), source_url=src)
    if unusable_by:
        sp.pipeline_status, sp.unusable_reason = "unusable", "left the catalogue in package 3"
        sp.unusable_by, sp.unusable_at = unusable_by, now
    db.add(sp); db.flush()
    pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="x",
                          filename=sp.filename, is_current=1, review_status=review, attempt=1)
    db.add(pi); db.flush()
    return sp


acct_q = M.UploadAccount(project_id=quotes.id, name="quotes-faa", email="q@x", password_enc="x")
acct_t = M.UploadAccount(project_id=travel.id, name="travel-faa", email="t@x", password_enc="x")
db.add_all([acct_q, acct_t]); db.flush()

for proj, acct, pre in ((quotes, acct_q, "quote:"), (travel, acct_t, "http://x/")):
    # Taken down (quotes: by the engine package; travel: retired by the owner).
    gone = title(proj, 73, "Not All Those Who Wander", status="unusable")
    for v in ("W", "B"):
        poster(gone, proj, v, "unusable", pre + "q-tolkien-73",
               unusable_by="engine package" if proj is quotes else "boss")
    # Waiting for review (W and B), and one known to the renderer's chunk.
    wait = title(proj, 7, "Be kind")
    ws = [poster(wait, proj, v, "pending", pre + "q-be-kind-1a2b3") for v in ("W", "B")]
    # An approved quote whose upload failed, and one whose upload stalled.
    up = title(proj, 9, "Stay curious")
    for v in ("W", "B"):
        sp = poster(up, proj, v, "approved", pre + f"q-curious-{v}")
        db.add(M.UploadTracking(saved_poster_id=sp.id, account_id=acct.id, project_id=proj.id,
                                status="failed" if v == "W" else "uploading", attempts=3,
                                last_error="timeout", remote_title=f"Stay curious #{v}",
                                claimed_at=now - timedelta(hours=5), claimed_by="node1"))
    if proj is travel:     # travel's own painting failures, for the positive control
        poster(wait, proj, "C", "pending", pre + "x").pipeline_status = "failed_processing"
db.commit()

# Words and controls that belong to travel's workers and painting. Matched as
# whole phrases, case-insensitively, in what a person reads.
TRAVEL_WORDS = [
    "use my own picture", "return to pipeline", "worker was still paid", "worker paid",
    "send back to painting", "retry step 2", "step 2", "step 1", "painting", "repaint",
    "paint test", "photoshop", "photopea", "greenlight", "worker images",
    "changes requested", "mark unusable", "run process now", "openai", "image generation",
    "artwork retired", "titles retired", "skipped", "being worked on",
    "waiting to be claimed", "signature", "eyedropper", "brave",
]
WORD_RE = re.compile(r"\b(" + "|".join(re.escape(w) for w in TRAVEL_WORDS) + r")\b", re.I)


def readable(html: str) -> str:
    """What a person can read: no scripts, styles, comments or tag names,
    but attribute text (title=, placeholder=) kept, since tooltips are read."""
    html = re.sub(r"<script\b.*?</script>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<style\b.*?</style>", " ", html, flags=re.S | re.I)
    html = re.sub(r"<!--.*?-->", " ", html, flags=re.S)
    attrs = " ".join(re.findall(r'\b(?:title|placeholder|aria-label)="([^"]*)"', html))
    return re.sub(r"<[^>]+>", " ", html) + " " + attrs


def reachable_sections(html: str) -> str:
    """A Pipeline door renders every section's markup (admin_pipeline.html);
    only the sections this door has a tab for can be opened here. The rest
    are cut out, and each is scanned on the door that does open it."""
    tabs = set(re.findall(r'class="pipe-tab[^"]*"\s+data-section="([a-z_]+)"', html))
    starts = [(m.start(), m.group(1)) for m in
              re.finditer(r'<div class="pipe-section" data-section-panel="([a-z_]+)"', html)]
    if not starts:
        return html
    end_all = html.find('data-console-panel')
    out, last = [], 0
    for k, (pos, name) in enumerate(starts):
        nxt = starts[k + 1][0] if k + 1 < len(starts) else (end_all if end_all > pos else len(html))
        out.append(html[last:pos])
        if name in tabs:
            out.append(html[pos:nxt])
        last = nxt
    out.append(html[last:])
    return "".join(out)


def strings(obj):
    """Every string VALUE in a JSON answer (keys are code, not words)."""
    if isinstance(obj, dict):
        for v in obj.values():
            yield from strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings(v)
    elif isinstance(obj, str):
        yield obj


def client(cookie_project="travel"):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(SESSION_COOKIE_NAME, make_session_cookie("boss"))
    c.cookies.set("pd_project", cookie_project)
    return c


c = client()
Q = {"X-Project": "quotes"}

PAGES = ["/admin/home", "/admin/master", "/admin/pipeline", "/admin/pipeline/settings",
         "/admin/pipeline/review"]
APIS = ["/admin/api/pulse", "/admin/pipeline/api/attention", "/admin/pipeline/api/overview",
        "/admin/pipeline/api/quotes", "/admin/api/master", "/admin/pipeline/api/review/dates",
        "/admin/pipeline/api/review/queue"]


def scan(path, text):
    hits = sorted({m.group(1).lower() for m in WORD_RE.finditer(text)})
    return hits


def scan_page(path, headers):
    r = c.get(path, headers=headers)
    assert r.status_code == 200, (path, r.status_code)
    # The nav and the page; the master-level parts of base.html are the same
    # for both projects and are not about either.
    return scan(path, readable(reachable_sections(r.text)))


def scan_api(path, headers):
    r = c.get(path, headers=headers)
    assert r.status_code == 200, (path, r.status_code, r.text[:200])
    return scan(path, " ".join(strings(r.json())))


# ── 1 · every quotes page and API, free of travel's mechanisms ───────────
bad = {}
for path in PAGES:
    h = scan_page(path, Q)
    if h:
        bad[path] = h
for path in APIS:
    h = scan_api(path, Q)
    if h:
        bad[path] = h
ok(not bad, "no travel-only word or control on any quotes page or API"
   + ("" if not bad else ": " + json.dumps(bad)))

att = c.get("/admin/pipeline/api/attention", headers=Q).json()["findings"]
keys = [f["key"] for f in att]
ok("quotes_taken_out" in keys and "unusable" not in keys and "retired_titles" not in keys,
   f"the taken-down quote is an FYI list, not travel's retired cards ({keys})")
gone = next(f for f in att if f["key"] == "quotes_taken_out")
ok(gone["count"] == 1 and gone["items"][0]["by"] == "engine package"
   and "poster_id" not in gone["items"][0] and "master_id" not in gone["items"][0],
   "one row per quote, 'engine package', no id a button could act on")
ok("upload_failed" in keys and "stalled" in keys, "upload failures and stalled claims are kept (they apply)")

# ── 2 · positive control: the same scan sees travel's mechanisms ─────────
t_att = " ".join(strings(c.get("/admin/pipeline/api/attention").json()))
ok(WORD_RE.search(t_att) and "use my own picture" in t_att.lower(),
   "positive control: travel's Needs Attention still offers USE MY OWN PICTURE")
ok(scan_page("/admin/pipeline/settings", {}) and scan_page("/admin/home", {}),
   "positive control: the scan finds travel words on travel's pages")
t_keys = [f["key"] for f in c.get("/admin/pipeline/api/attention").json()["findings"]]
ok("unusable" in t_keys and "retired_titles" in t_keys and "quotes_taken_out" not in t_keys,
   "travel's Needs Attention cards are unchanged")

# ── 3 · every travel-only action refuses in a quotes tab ─────────────────
from app.quotes_view import travel_only
qt = db.query(M.MasterTitle).filter_by(project_id=quotes.id, external_id=73).one()
qp = db.query(M.SavedPoster).filter_by(master_title_id=qt.id).first()
fill = {"master_id": qt.id, "title_id": qt.id, "poster_id": qp.id,
        "revision_id": 1, "batch_id": 1}
guarded = []
for route in app.routes:
    deps = getattr(getattr(route, "dependant", None), "dependencies", []) or []
    if any(getattr(d, "call", None) is travel_only for d in deps):
        guarded.append(route)
# Pinned 2026-12-08: a guard taken off any of these goes red here. A new
# travel-only route only needs adding to the list (it is then also tested).
MUST_BE_GUARDED = {
    "/admin/deletions/{revision_id}/acknowledge", "/admin/deletions/{revision_id}/escalate",
    "/admin/master/bulk_status", "/admin/master/clear", "/admin/master/upload",
    "/admin/master/{title_id}/status", "/admin/pipeline/api/ai/batch/{batch_id}/cancel",
    "/admin/pipeline/api/ai/catchup", "/admin/pipeline/api/ai/step2/retry",
    "/admin/pipeline/api/attention/retry_group", "/admin/pipeline/api/gpt/prompt",
    "/admin/pipeline/api/gpt/signature", "/admin/pipeline/api/gpt/style",
    "/admin/pipeline/api/greenlight", "/admin/pipeline/api/images/return_to_pipeline",
    "/admin/pipeline/api/images/unusable", "/admin/pipeline/api/recall",
    "/admin/pipeline/api/recall/preview", "/admin/pipeline/api/reedit/cancel",
    "/admin/pipeline/api/reedit/replaced", "/admin/pipeline/api/reedit/start",
    "/admin/pipeline/api/review/edited", "/admin/pipeline/api/review/variant/delete",
    "/admin/pipeline/api/search_cache/clear", "/admin/pipeline/api/test/gpt_process",
    "/admin/pipeline/api/ungreenlight", "/admin/poster/{poster_id}/delete",
    "/admin/poster/{poster_id}/flag", "/admin/poster/{poster_id}/reviewed",
    "/admin/poster/{poster_id}/unflag", "/admin/posters/mark_similar",
    "/admin/revisions/{revision_id}/approve", "/admin/revisions/{revision_id}/reject",
    "/admin/skipped/{master_id}/ack", "/admin/title/{master_id}/admin_pick",
    "/admin/title/{master_id}/approve_complete", "/admin/title/{master_id}/reject_complete",
    "/admin/title/{master_id}/retire", "/admin/title/{master_id}/skip_revise",
}
lost = MUST_BE_GUARDED - {r.path for r in guarded}
ok(not lost, f"{len(guarded)} routes carry the travel-only guard"
   + ("" if not lost else f"; guard missing on {sorted(lost)}"))
wrong = []
for route in guarded:
    path = route.path
    for k, v in fill.items():
        path = path.replace("{" + k + "}", str(v))
    method = sorted(route.methods)[0]
    r = c.request(method, path, headers=Q, json={"poster_ids": [qp.id]}, data=None)
    if r.status_code != 409:
        wrong.append(f"{method} {route.path} -> {r.status_code}")
ok(not wrong, "every guarded route refuses in a quotes tab" + ("" if not wrong else f": {wrong}"))
r = c.post(f"/admin/title/{qt.id}/admin_pick")
ok(r.status_code == 409, "USE MY OWN PICTURE on a quote refuses even from a travel tab")
r = c.post("/admin/pipeline/api/images/return_to_pipeline", json={"poster_ids": [qp.id]})
ok(r.status_code == 409, "RETURN TO PIPELINE on a quote poster refuses even from a travel tab")
r = c.post("/admin/pipeline/api/recall/preview", json={})
ok(r.status_code != 409, f"positive control: travel's own call is not refused ({r.status_code})")
for body, path in (({"kind": "process"}, "/admin/pipeline/api/run"),
                   ({}, "/admin/pipeline/api/test/process"),
                   ({"kind": "processing", "poster_ids": [qp.id]}, "/admin/pipeline/api/failures/retry")):
    r = c.post(path, headers=Q, json=body)
    ok(r.status_code == 409, f"{path} {body.get('kind', '')}: refused for quotes ({r.status_code})")
r = c.post("/admin/pipeline/api/run", headers=Q, json={"kind": "upload"})
ok(r.status_code == 200, "RUN UPLOAD NOW still works for quotes (uploads apply)")

# ── 4 · worker-only pages send a quotes tab Home ─────────────────────────
for path in ("/admin/browse", "/admin/revisions", "/admin/skipped", "/admin/stats",
             "/admin/usage", "/admin/peek", "/admin/pipeline/greenlight"):
    r = c.get(path, headers=Q)
    ok(r.status_code == 303, f"{path} in a quotes tab redirects ({r.headers.get('location')})")
ok(c.get("/admin/skipped").status_code == 200, "travel keeps Skipped")

# ── 5 · All Projects card and "Working on" ───────────────────────────────
dash = c.get("/admin").text.split("<main", 1)[-1]     # the card, not the top-bar button
card = dash[dash.index('href="/admin/project/quotes"'):]
card = card[:card.index("</a>")]
badge = c.get("/admin/api/pulse", headers=Q).json()["badges"]["review"]
m = re.search(r'pc-num mono[^"]*">([\d,]+)</span><span class="pc-lbl">AWAITING YOU', card)
ok(m and int(m.group(1).replace(",", "")) == badge == 1,
   f"the quotes card's AWAITING YOU equals the Approve Artwork badge ({m and m.group(1)} / {badge})")
ok("RENDERED" in card and "200 / 9,968" in card and "PENDING" not in card and "SKIPPED" not in card,
   "the quotes card shows quote stages, not worker ones")
tcard = dash[dash.index('href="/admin/project/travel"'):]
ok("PENDING" in tcard[:tcard.index("</a>")], "travel's card unchanged")
wo = c.get("/admin/pipeline/api/quotes", headers=Q).json()["working_on"]
ok(wo == {"count": 2, "titles": ["7. Be kind"]},
   f"Working on: a count and the known title, never raw ids ({wo})")

print("ALL PASS")
