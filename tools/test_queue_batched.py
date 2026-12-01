"""
Behaviour test: THE WORKER QUEUE IS BUILT WITH A FIXED NUMBER OF QUERIES.

Peek worker sat loading (owner, 2026-12-01). The cause: every title in the
worker's queue ran about 4 queries of its own, and humphrey's queue held
4,415 titles, so each 8-second refresh took 3.5 s (MEASURED 2026-12-01).
`_serialize_masters` does each lookup once for the whole queue.

Checked here:
  * the batch gives exactly what the one-title version gives, for a title
    with no picture, one with a live picture, one with a deleted picture,
    and one with an open flag;
  * the queries do not grow with the queue: 5 titles and 60 titles cost
    the same number;
  * sabotage: building the queue one title at a time goes red.

Builds a throw-away SQLite database in a temp folder. Run from the repo root:

    python tools/test_queue_batched.py
"""
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_queue_batched_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from sqlalchemy import event

from app.db import init_db, SessionLocal, engine
from app import models as M, pipeline as P
from app.routes import worker as W

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for _c in P.sync_projects(db):
    pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
w = M.User(username="humphrey", password_hash="x", role="worker")
db.add(w); db.flush()

n = [0]
def title():
    n[0] += 1
    t = M.MasterTitle(title=f"Place {n[0]}", external_id=n[0], status="pending", project_id=proj.id)
    db.add(t); db.flush(); return t
def pic(t, deleted=False):
    sp = M.SavedPoster(master_title_id=t.id, user_id=w.id, username=w.username,
                       project_folder="travel", original_save_date=date(2026, 12, 1),
                       title_folder_path="x", filename=f"{t.id}-{n[0]}.jpg", source_url="u",
                       deleted_at=datetime(2026, 12, 1) if deleted else None)
    db.add(sp); db.flush(); return sp

empty, live, gone, flagged = title(), title(), title(), title()
pic(live); pic(live); pic(gone, deleted=True)
db.add(M.Revision(saved_poster_id=pic(flagged).id, flagged_by="admin", status="open"))
db.commit()

mixed = [empty, live, gone, flagged]
batch = W._serialize_masters(mixed, db)
ok(batch == [W._serialize_master(t, db) for t in mixed], "the batch matches the one-title version")
got = [(d["saved_count"], d["needs_revision"]) for d in batch]
ok(got == [(0, False), (2, False), (0, False), (1, True)],
   f"counts and flags are right ({got})")

def queries(build, titles):
    seen = []
    listen = lambda *a: seen.append(1)
    event.listen(engine, "before_cursor_execute", listen)
    try:
        build(titles, db)
    finally:
        event.remove(engine, "before_cursor_execute", listen)
    return len(seen)

many = mixed + [title() for _ in range(56)]
db.commit()
for t in many[::7]:
    pic(t)
db.commit()
# Loaded fresh, as `_my_queue` hands them over: after a commit every title
# would otherwise reload itself, one query each, and hide what is measured.
many = db.query(M.MasterTitle).order_by(M.MasterTitle.id).all()
small, large = queries(W._serialize_masters, many[:5]), queries(W._serialize_masters, many)
ok(small == large, f"5 titles and 60 titles cost the same queries ({small} and {large})")

one_by_one = lambda titles, db: [W._serialize_master(t, db) for t in titles]
s2, l2 = queries(one_by_one, many[:5]), queries(one_by_one, many)
ok(l2 > s2, f"sabotage: one title at a time grows with the queue ({s2} then {l2}), so the check above can go red")

src = (ROOT / "app" / "routes" / "worker.py").read_text(encoding="utf-8")
ok("queue_dicts = _serialize_masters(queue, db)" in src, "the worker state builds its queue in one batch")

# Review read the 8 signature settings again for every picture: 18,754
# lookups, 2.65 s for 1,249 pictures (MEASURED 2026-12-01). Now once per request.
from app import signature as SIG
calls = []
real = SIG.settings_for
SIG.settings_for = lambda db_, p: calls.append(1) or real(db_, p)
class Pic: signature_json = None
base = real(db, proj)
for _ in range(5):
    SIG.placement(db, proj, Pic(), base=base)
ok(calls == [], f"a placement given the settings does not read them again ({len(calls)} reads)")
SIG.placement(db, proj, Pic())
ok(len(calls) == 1, "a placement without them still reads them itself")
SIG.settings_for = real
pa = (ROOT / "app" / "routes" / "pipeline_admin.py").read_text(encoding="utf-8")
ok("place = SIG.placement(db_, project_, row, base=sig_base)" in pa,
   "the review queue reads the signature settings once per request")
print("ALL PASS")
