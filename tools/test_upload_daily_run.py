"""
Behaviour test: ONE DAILY UPLOAD RUN (v308, DECIDED 2026-12-04).

The owner: "I would have preferred it just uploads 100 in one go", at 03:00
Nairobi, the run starting late when the upload machine was off, and a failed
upload retried an hour later. `pipeline.upload_run_state` decides; the claim
(`claim_upload_batch`) obeys it; the 24-hour cap still sits underneath.

Builds a throw-away SQLite database in a temp folder, so it never touches
poster.db. Never talks to a marketplace. Run from the repo root:

    python tools/test_upload_daily_run.py

WHAT IT SIMPLIFIES (rule 5d): the claim reads the real clock, so the claim
checks move the daily start time to "2 hours ago" instead of moving the
clock. The pure rule is checked at fixed times.
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_dailyrun_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import date, datetime, timedelta
from app.db import init_db, SessionLocal
from app import models as M, pipeline as P
from app.timeutil import local_now

init_db()
# The evening earnings pause (22:00 to midnight) reads the real clock, so this
# test failed when run then (found 2026-12-26). It is not what is tested here.
P.quiet_window_state = lambda db: {"blocking": False, "reason": ""}
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for c in P.sync_projects(db): pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()
acc = M.UploadAccount(name="one", email="a@x", password_enc="x", project_id=proj.id,
                      artist_name="artist-one", daily_limit=100)
db.add(acc); db.flush()
db.add(M.AccountProject(account_id=acc.id, project_id=proj.id)); db.commit()

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
n = [0]


def poster(track_status="pending", uploaded_at=None):
    n[0] += 1
    t = M.MasterTitle(title=f"Place {n[0]}", external_id=n[0], status="complete",
                      project_id=proj.id)
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss",
                       project_folder="travel", original_save_date=date(2026, 10, 1),
                       title_folder_path="x", filename=f"{t.id}.jpg", source_url=f"u{t.id}",
                       pipeline_status="uploaded" if track_status == "uploaded" else "processed")
    db.add(sp); db.flush()
    pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="n.jpg",
                          filename="n.jpg", is_current=1, review_status="approved")
    db.add(pi); db.flush()
    tr = M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id,
                          account_id=acc.id, project_id=proj.id, status=track_status,
                          remote_title=t.title, uploaded_at=uploaded_at)
    db.add(tr); db.flush()
    return tr


def setting(key, value):
    P.set_setting(db, key, value, by="t"); db.commit()


def claim(report=True):
    got = P.claim_upload_batch(db, node="n"); db.commit()
    items = got.get("items") or []
    # Like the real node: it lists the batch and reports each one before it
    # asks again. Since v321 a row it still holds as "uploading" at its next
    # ask is a leftover and goes back in the queue.
    for i in (items if report else []):
        P.report_uploaded(db, tracking_id=i["tracking_id"], node="n")
    db.commit()
    return len(items)


# ── THE RULE AT FIXED TIMES (Nairobi = UTC+3) ─────────────────────────────
ok(P.get_setting(db, "upload_run_at") == "03:00", "the daily run starts at 03:00 by default")
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 5, 0, 30))          # 03:30
ok(s["on"] and s["open"] and s["opens_now"],
   f"03:30 with no run yet today: the next ask opens it ({s})")
acc.run_opened_at = datetime(2026, 12, 5, 0, 0); db.commit()               # opened 03:00
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 5, 5, 0))           # 08:00
ok(s["open"] and not s["opens_now"] and s["closes_at"] == datetime(2026, 12, 5, 6, 0),
   f"08:00: still open, closing at 09:00 ({s['closes_at']})")
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 5, 6, 30))          # 09:30
ok(not s["open"] and not s["opens_now"], "09:30: closed, nothing new until tomorrow")
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 5, 23, 59))         # 02:59 next day
ok(not s["open"], "02:59 the next morning: still closed")
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 6, 0, 0))           # 03:00
ok(s["open"] and s["opens_now"], "03:00 the next morning: a new run")
acc.run_opened_at = datetime(2026, 12, 5, 12, 0); db.commit()              # catch-up 15:00
s = P.upload_run_state(db, acc, now=datetime(2026, 12, 5, 14, 0))          # 17:00
ok(s["open"] and s["closes_at"] == datetime(2026, 12, 5, 18, 0),
   "machine back at 15:00: the run opens then and stays open 6 hours")
setting("upload_run_enabled", False)
ok(P.upload_run_state(db, acc)["open"] and not P.upload_run_state(db, acc)["on"],
   "switched off: uploads go whenever there is room")
setting("upload_run_enabled", True); setting("upload_run_window_hours", 0)
ok(not P.upload_run_state(db, acc)["on"], "a window of 0 hours means off, never 'never upload'")
setting("upload_run_window_hours", 6)

# ── THE CLAIM OBEYS IT (the start moved to 2 hours ago) ───────────────────
start = (local_now() - timedelta(hours=2)).strftime("%H:%M")
setting("upload_run_at", start)
acc.run_opened_at = None; db.commit()
for _ in range(3): poster()
db.commit()
ok(claim() == 3, "no run yet today: the node's ask opens it and gets the queue")
db.refresh(acc)
ok(acc.run_opened_at is not None, "the window's opening time is recorded")

for _ in range(3): poster()
acc.run_opened_at = datetime.utcnow() - timedelta(hours=1, minutes=30); db.commit()
setting("upload_run_window_hours", 1)
ok(claim() == 0, "after the window closes, new uploads wait for tomorrow")
setting("upload_run_window_hours", 6)
ok(claim() == 3, "positive control: the same queue goes while the window is open")

for _ in range(2): poster()
acc.run_opened_at = datetime.utcnow() - timedelta(days=1); db.commit()
ok(claim() == 2, "yesterday's window does not count: today's opens on the next ask")

# ── A FAILURE WAITS AN HOUR BEFORE ITS RETRY ──────────────────────────────
f = poster("pending"); db.commit()
ok(claim(report=False) == 1, "a new upload goes out")
P.report_upload_failure(db, tracking_id=f.id, node="n", error="form timed out"); db.commit()
db.refresh(f)
ok(f.status == "failed" and f.failed_at is not None, "the failure time is recorded")
ok(claim() == 0, "ten seconds later it is NOT retried")
f.failed_at = datetime.utcnow() - timedelta(minutes=61); db.commit()
ok(claim(report=False) == 1, "61 minutes later it is retried")
P.report_upload_failure(db, tracking_id=f.id, node="n", error="again"); db.commit()
setting("upload_run_enabled", False)
ok(claim() == 1, "with the daily run off, a failure is retried straight away, as before")
setting("upload_run_enabled", True)

# ── THE WINDOW OPENS EVEN WITH NO ROOM (no drift after a catch-up) ────────
# Earlier TODAY (Nairobi): the cap counts from midnight Nairobi since v331,
# so "an hour ago" would be yesterday when this runs at 00:30.
from app.timeutil import local_today, utc_start_of_local_day
_day0 = utc_start_of_local_day(local_today())
full = [poster("uploaded", _day0 + (datetime.utcnow() - _day0) / 2) for _ in range(100)]
poster(); acc.run_opened_at = None; db.commit()
ok(claim() == 0, "100 in the last 24 hours: nothing goes")
db.refresh(acc)
ok(acc.run_opened_at is not None,
   "but the run still opens on the node's ask, so a late day cannot move every later day")

# ── THE NODE'S OWN ORDER OF ASKS (v311) ───────────────────────────────────
# The node asks /upload/quota first and asks /upload/claim only when
# `remaining` is above 0. The checks above call the claim directly, which is
# why v308 passed while a morning with no room never opened its window
# (found live 2026-12-05). These go through the quota answer the node reads.
import json as _json
from app.routes import pipeline_api as PAPI
PAPI._has_capability = lambda node, cap: True
def node_quota():
    r = PAPI.upload_quota({"account_id": acc.id}, node=None, db=db)
    return _json.loads(r.body)["accounts"][0]
acc.run_opened_at = None; db.commit()
q = node_quota(); db.refresh(acc)
ok(q["remaining"] == 0 and acc.run_opened_at is not None,
   "no room at the start time: the node's room question still opens the day's window")
for t in full: t.uploaded_at = datetime.utcnow() - timedelta(hours=25)
db.commit()
ok(node_quota()["remaining"] > 0, "room comes back inside the window: the node is told it may go")
acc.run_opened_at = datetime.utcnow() - timedelta(hours=1, minutes=30); db.commit()
setting("upload_run_window_hours", 1)
q = node_quota()
ok(q["remaining"] == 0, f"room but the window closed: the node is told 0 and keeps Chrome shut ({q['remaining']})")
setting("upload_run_window_hours", 6)
ok(node_quota()["remaining"] > 0, "positive control: the same room inside a 6-hour window is room")
setting("upload_run_enabled", False)
ok(node_quota()["remaining"] > 0, "daily run switched off: room is room, as before")
setting("upload_run_enabled", True)

# ── EACH PROJECT ITS OWN RUN (owner, 2026-12-08) ──────────────────────────
# Travel 03:00 for 6 hours with the late-start catch-up; quotes 10:00-22:00
# FIXED: anything approved inside goes at once, nothing after 22:00.
qproj = db.query(M.Project).filter_by(slug="quotes").first()
if qproj is None:
    qproj = M.Project(slug="quotes", name="Quote Posters", target_site="fineartamerica")
    db.add(qproj); db.flush()
qacc = M.UploadAccount(name="q", email="q@x", password_enc="x", project_id=qproj.id,
                       artist_name="artist-q", daily_limit=100)
db.add(qacc); db.flush()
db.add(M.AccountProject(account_id=qacc.id, project_id=qproj.id)); db.commit()
setting("upload_run_at", "03:00")
for k, v in (("upload_run_at", "10:00"), ("upload_run_window_hours", 12), ("upload_run_fixed", True)):
    P.set_setting(db, k, v, project=qproj, by="t")
db.commit()
ok(P.get_setting(db, "upload_run_at", project=proj) == "03:00"
   and P.get_setting(db, "upload_run_at", project=qproj) == "10:00",
   "the start time is per project: travel 03:00, quotes 10:00")
acc.run_opened_at = datetime(2026, 12, 9, 0, 0); qacc.run_opened_at = None; db.commit()   # travel opened 03:00
t_, q_ = P.upload_run_state(db, acc, now=datetime(2026, 12, 9, 5, 0)), P.upload_run_state(db, qacc, now=datetime(2026, 12, 9, 5, 0))
ok(t_["open"] and not q_["open"], f"08:00: travel's run is open, quotes' is not ({q_})")
q_ = P.upload_run_state(db, qacc, now=datetime(2026, 12, 9, 11, 0))                      # 14:00, first ask
ok(q_["open"] and q_["closes_at"] == datetime(2026, 12, 9, 19, 0),
   f"14:00, quotes' first ask of the day: open at once, still closing at 22:00, not 02:00 ({q_['closes_at']})")
qacc.run_opened_at = datetime(2026, 12, 9, 11, 0); db.commit()
ok(P.upload_run_state(db, qacc, now=datetime(2026, 12, 9, 18, 59))["open"], "21:59: still open")
ok(not P.upload_run_state(db, qacc, now=datetime(2026, 12, 9, 19, 0))["open"], "22:00: closed")
ok(not P.upload_run_state(db, qacc, now=datetime(2026, 12, 10, 6, 59))["open"], "09:59 next day: closed")
ok(P.upload_run_state(db, qacc, now=datetime(2026, 12, 10, 7, 0))["open"], "10:00 next day: open")
ok(not P.upload_run_state(db, acc, now=datetime(2026, 12, 9, 11, 0))["open"],
   "travel at 14:00 (opened 03:00): closed, its catch-up rule unchanged")

# ── THE SCREEN ────────────────────────────────────────────────────────────
from app.routes import pipeline_admin as PA
# A fixed moment inside travel's 03:00 run: with the real clock this check
# failed outside 03:00-09:00 Nairobi (found 2026-12-09 at 12:00).
acc.run_opened_at = datetime(2026, 12, 9, 0, 0); db.commit()     # 03:00 Nairobi
shown = PA._run_for_screen(P.upload_run_state(db, acc, now=datetime(2026, 12, 9, 1, 0)))
ok(shown["on"] and shown["open"] and len(shown["closes_at"]) == 5,
   f"the account row gets the run in local time ({shown})")

print("\nALL DAILY RUN CHECKS PASSED")
