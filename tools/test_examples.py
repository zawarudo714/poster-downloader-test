"""
Behaviour test: THE TEACHING ROUND AND THE EXAMPLES PAGE (v346).

The owner checks 300 worker pictures by hand; the worker is shown the
instructive ones for a week (owner, 2026-12-23). Checked here, through the
real web routes:

  * nothing is recorded until START;
  * KEEP counts but is not shown; FINE + KEEP is shown with its note;
    a replaced picture is shown with both pictures and the reason;
  * the list is in the order the pictures were checked;
  * undoing KEEP, flagging, deleting and retiring take the row away;
  * replacing a picture already kept turns its row into "changed", in place;
  * a replacement made outside Worker Images starts no row;
  * recording stops at the target;
  * the worker sees nothing (page, list, pictures, menu link) until SHOW,
    never a plain KEEP's picture, and nothing again after 7 days or HIDE;
  * Brave's pictures are saved once per place, a failure is tried 3 times
    and then counted, and the free key's one-second window is waited for;
  * sabotage: with the undo rule or the hidden-page rule removed, the same
    checks see it.

Run from the repo root:  python tools/test_examples.py
"""
import io
import json
import os
import sys
import tempfile
import time
from datetime import date, datetime, timedelta
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_examples_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
for k in ("REJECTED_DIR", "EXAMPLES_DIR"):
    os.environ.pop(k, None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from PIL import Image

from app import brave_search as BS, config, imagefetch, models as M, pipeline as P, teaching as T
from app.auth import make_session_cookie
from app.config import SESSION_COOKIE_NAME
from app.db import SessionLocal, init_db
from app.main import app
from app.schema_migrations import migrate_schema
from app.utils import saved_poster_path

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db(); migrate_schema()
db = SessionLocal()
P.sync_projects(db); db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
admin = M.User(username="boss", password_hash="x", role="admin")
w = M.User(username="humphrey", password_hash="x", role="worker")
db.add_all([admin, w]); db.commit()
db.add(M.UserProject(user_id=w.id, project_id=proj.id)); db.commit()


def jpg(colour, size=(1200, 800)):
    b = io.BytesIO()
    Image.new("RGB", size, colour).save(b, "JPEG")
    return b.getvalue()


n = [0]


def picture():
    n[0] += 1
    t = M.MasterTitle(title=f"Place {n[0]}, Testland", external_id=n[0], status="complete",
                      project_id=proj.id, description="city")
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=w.id, username=w.username,
                       project_folder="travel", original_save_date=date(2026, 12, 1),
                       title_folder_path=f"{n[0]}. Place {n[0]}", filename=f"Place {n[0]} 1.jpg",
                       source_url="https://example.test/a.jpg", image_width=1200, image_height=800)
    t.original_save_date, t.title_folder_path = sp.original_save_date, sp.title_folder_path
    db.add(sp); db.commit()
    p = saved_poster_path(sp)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(jpg((n[0] % 255, 10, 10)))
    return t, sp


# ── A pretend Brave ─────────────────────────────────────────────────────────
calls = []
brave_down = [False]


def fake_search(db_, words, **kw):
    calls.append(words)
    if brave_down[0]:
        raise BS.BraveError("down")
    return BS.SearchOutcome(
        results=[BS.ImageResult(url=f"https://x.test/{i}.jpg", thumb=f"https://t.test/{i}",
                                width=900, height=600, source="https://x.test", title=f"{words} {i}")
                 for i in range(40)],
        queries=[words], key_used="free", filtered_small=0, filtered_junk=0, on_topic=40, off_place=0)


BS.search = fake_search
imagefetch.download_bytes = lambda url: jpg((9, 9, 9), (60, 40))


def settle():
    for _ in range(200):
        time.sleep(0.02)
        if not T._busy.locked():
            return
    sys.exit("the saver never finished")


def client(name):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(SESSION_COOKIE_NAME, make_session_cookie(name))
    c.cookies.set("pd_project", "travel")
    return c


A, W = client("boss"), client("humphrey")


def keep(sp, **data):
    r = A.post(f"/admin/poster/{sp.id}/reviewed", data=data)
    assert r.status_code == 200, r.text
    settle()
    return r.json()


def replace(t, reason="generic", teaching=1, colour=None):
    n[0] += 1
    r = A.post(f"/admin/title/{t.id}/admin_pick",
               data={"reason": reason, "teaching_round": teaching, "confirm_same_picture": 1,
                     "confirm_flagged": 1},
               files={"file": ("mine.jpg", jpg((10, 200, n[0] % 255)), "image/jpeg")})
    assert r.status_code == 200, r.text
    settle()
    return r.json()


def rows():
    return [(e["title"].split(",")[0], e["verdict"], e["note"]) for e in A.get("/admin/api/examples").json()["entries"]]


def bar():
    return A.get("/admin/api/examples").json()["round"]


# ── 1. Off until START ──────────────────────────────────────────────────────
t0, p0 = picture()
r = keep(p0, fine=1, note="early")
ok(r["reviewed"] and r["example"] is None and rows() == [] and bar()["count"] == 0,
   "before START a KEEP works as always and nothing is recorded")
A.post("/admin/api/examples/recording", data={"on": 1})
ok(bar()["recording"], "START turns recording on")

# ── 2. The three decisions, in order ────────────────────────────────────────
t1, p1 = picture(); t2, p2 = picture(); t3, p3 = picture(); t4, p4 = picture()
replace(t1, "camera angle")
keep(p2, fine=1, note="Fine only because nothing better exists")
keep(p3)
keep(p4, fine=1)
ok(rows() == [(t1.title.split(",")[0], "changed", "camera angle"),
              (t2.title.split(",")[0], "fine", "Fine only because nothing better exists"),
              (t4.title.split(",")[0], "fine", "")],
   "changed and fine rows show in the order they were checked, with the reason and the note")
b = bar()
ok((b["count"], b["changed"], b["fine"], b["kept"]) == (4, 1, 2, 1), "a plain KEEP is counted and not listed")
ok(keep(p0)["reviewed"] is False and keep(p0, note="typed but FINE not pressed")["example"] == "kept",
   "a KEEP without FINE is a plain one, whatever is in the text box")
ok(not db.query(M.ExampleEntry).filter_by(worker_poster_id=p0.id).one().note, "and its text is not saved as a note")

# ── 3. Both pictures can be fetched ─────────────────────────────────────────
e = A.get("/admin/api/examples").json()["entries"][0]
theirs = A.get(f"/admin/api/examples/image/{e['id']}/theirs")
own = A.get(f"/admin/api/examples/image/{e['id']}/own")
ok(theirs.status_code == own.status_code == 200 and theirs.content != own.content,
   "a changed row serves the worker's old picture and the new one")

# ── 4. Taking a decision back ───────────────────────────────────────────────
keep(p4)
ok(len(rows()) == 2 and A.get("/admin/api/examples/round").json()["marks"].get(str(p4.id)) is None,
   "undoing the KEEP removes the row")
keep(p4, fine=1)
A.post(f"/admin/poster/{p4.id}/flag", data={"comment": "angle"})
ok(len(rows()) == 2, "flagging a kept picture removes its row")
t5, p5 = picture(); t6, p6 = picture()
keep(p5, fine=1); keep(p6, fine=1)
A.post(f"/admin/poster/{p5.id}/delete", data={})
r = A.post(f"/admin/title/{t6.id}/retire", data={"reason": "none exist", "confirm": "Confirm"})
ok(r.status_code == 200 and len(rows()) == 2, f"deleting and retiring remove their rows ({r.status_code})")

ta, pa = picture(); tb, pb = picture()
pb.master_title_id = ta.id; db.commit()       # two pictures of one place
keep(pa, fine=1); keep(pb, fine=1)
had = len(rows())
r = A.post("/admin/posters/mark_similar", data={"poster_ids": f"{pa.id},{pb.id}", "comment": "same view"})
ok(r.status_code == 200 and had == 4 and len(rows()) == 2, f"marking two kept pictures as similar removes both rows ({r.status_code})")

# ── 5. A kept picture replaced later keeps its place ────────────────────────
replace(t2, "generic")
ok([x[1:] for x in rows()] == [("changed", "camera angle"), ("changed", "generic")] and bar()["count"] == 4,
   "a FINE picture replaced later becomes changed, once, in the same place")
before = A.get("/admin/api/examples").json()["entries"][0]["own"]["id"]
replace(t1, "")
after = A.get("/admin/api/examples").json()["entries"][0]
ok(after["own"]["id"] != before and after["note"] == "camera angle" and bar()["count"] == 4,
   "replacing your own picture again updates the row and keeps the reason")
t7, p7 = picture()
replace(t7, "from Changes Requested", teaching=0)
ok(bar()["count"] == 4, "a replacement made on another screen starts no row")

# ── 6. The target ───────────────────────────────────────────────────────────
db.query(M.ExampleRound).update({"target": 5}); db.commit()
t8, p8 = picture(); t9, p9 = picture()
r8, r9 = keep(p8, fine=1), keep(p9, fine=1)
ok(r8["example"] == "fine" and r9["example"] is None and r9["reviewed"] and bar()["count"] == 5,
   "recording stops at the target; the KEEP itself still works")
db.query(M.ExampleRound).update({"target": 300}); db.commit()

# ── 7. What the worker can reach ────────────────────────────────────────────
kept_id = db.query(M.ExampleEntry).filter_by(worker_poster_id=p3.id).one().id
shown_id = e["id"]


def worker_sees():
    page = W.get("/examples")
    return (page.status_code == 200, W.get("/api/examples").status_code == 200,
            W.get(f"/api/examples/image/{shown_id}/own").status_code == 200,
            'href="/examples"' in W.get("/").text)


ok(worker_sees() == (False,) * 4, "hidden by default: no page, no list, no pictures, no menu link")
A.post("/admin/api/examples/show", data={"on": 1})
ok(worker_sees() == (True,) * 4, "SHOW opens the page, the list, the pictures and the menu link")
mine = [{k: v for k, v in x.items()} for x in W.get("/api/examples").json()["entries"]]
ok(mine == A.get("/admin/api/examples").json()["entries"], "the worker's list is the owner's list")
ok(W.get(f"/api/examples/image/{kept_id}/theirs").status_code == 404, "a plain KEEP's picture is not served to the worker")
ok(W.get("/admin/api/examples").status_code in (302, 303, 401, 403)
   and W.post("/admin/api/examples/show", data={"on": 1}).status_code in (302, 303, 401, 403),
   "the worker cannot reach the owner's side")
db.rollback()
days = (db.query(M.ExampleRound).one().shown_until - datetime.utcnow()).total_seconds() / 86400
ok(6.9 < days <= 7, f"it stays open for 7 days ({days:.2f})")
db.query(M.ExampleRound).update({"shown_until": datetime.utcnow() - timedelta(seconds=1)}); db.commit()
ok(worker_sees() == (False,) * 4, "and closes by itself")
A.post("/admin/api/examples/show", data={"on": 1}); A.post("/admin/api/examples/show", data={"on": 0})
ok(worker_sees() == (False,) * 4, "HIDE closes it at once")
ok(A.get("/admin/examples").status_code == 200 and W.get("/admin/examples").status_code != 200, "the owner's page always opens")

# ── 8. Brave's pictures ─────────────────────────────────────────────────────
d = config.EXAMPLES_DIR / str(t1.id)
saved = json.loads((d / "results.json").read_text(encoding="utf-8"))
ok(len(saved["results"]) == 24 and len(list(d.glob("*.jpg"))) == 24 and saved["results"][0]["title"],
   "24 Brave pictures of the place are saved with their titles")
had = len(calls)
keep(p3); keep(p3)
ok(len(calls) == had, "an undone and redone KEEP does not search again")
ok(config.EXAMPLES_DIR.parent == config.WORKSPACE_DIR.parent, "the folder sits beside the workspace, not in it")
brave_down[0] = True
t10, p10 = picture()
had = len(calls)
keep(p10)
for _ in range(5):
    A.get("/admin/api/examples"); settle()
db.expire_all()
ok(len(calls) - had == 3 and bar()["search_failed"] == 1, "a search that fails is tried 3 times, then counted")
brave_down[0] = False
BS._last_free_call = time.time()
t11, p11 = picture()
t_start = time.time(); keep(p11)
ok(time.time() - t_start >= 1.0, "the free key's one-second window is waited for, not spilled to the paid key")

# ── 9. Sabotage ─────────────────────────────────────────────────────────────
real = T.forget
T.forget = lambda *a: None
t12, p12 = picture()
keep(p12, fine=1); had = len(rows()); keep(p12)
ok(len(rows()) == had, "sabotage seen: with the undo rule removed the row stays")
T.forget = real
keep(p12); keep(p12)
real = T.is_shown
T.is_shown = lambda r: True
ok(worker_sees() == (True,) * 4, "sabotage seen: with the hidden rule removed the worker gets in")
T.is_shown = real
print("ALL PASS")
