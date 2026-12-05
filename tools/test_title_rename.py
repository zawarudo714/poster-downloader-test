"""
Behaviour test: renaming a title from the zoom (v309, app/title_rename.py).

    python tools/test_title_rename.py

Builds a throw-away SQLite database; never touches poster.db. Every line
prints PASS or FAIL; the first FAIL stops it with exit code 1.

What it proves: the name changes where the site reads it live (title, the
FineArtAmerica name, a queued upload's name), the files and the search words
do not, and a live title, a clash, an empty or unchanged name are refused.
"""
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_rename_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException

from app.db import init_db, SessionLocal
from app import models as M, pipeline as P
from app import title_rename as TR
from app import diagnostics as D
from app.routes import admin as RA

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for _c in P.sync_projects(db):
    pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
w = M.User(username="humphrey", password_hash="x", role="worker")
a = M.User(username="admin", password_hash="x", role="admin")
db.add_all([w, a]); db.flush()
acct = M.UploadAccount(name="Illusination", target_site="fineartamerica", email="e",
                       password_enc=P.encrypt_secret("pw"), is_enabled=1, daily_limit=100)
db.add(acct); db.flush()

n = [0]
def title(name, *, listing="same", query=None, upload=None):
    """A title with one saved picture; `upload` = the status of its upload row."""
    n[0] += 1
    t = M.MasterTitle(title=name, external_id=n[0], status="complete", project_id=proj.id,
                      marketplace_title=(name if listing == "same" else listing),
                      search_query=(query if query is not None else name + " USA"),
                      title_folder_path=f"{n[0]}. {name}")
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=w.id, username=w.username,
                       project_folder="travel", original_save_date=date(2026, 12, 1),
                       title_folder_path=f"{n[0]}. {name}", filename=f"{name} 1.jpg",
                       source_url="u", pipeline_status="processed")
    db.add(sp); db.flush()
    if upload:
        db.add(M.UploadTracking(saved_poster_id=sp.id, account_id=acct.id,
                                project_id=proj.id, target_site="fineartamerica",
                                status=upload, letter_index=0,
                                remote_title=name + " Poster"))
    db.commit()
    return t, sp


def call(t, name):
    """The real route, as the zoom calls it."""
    try:
        r = RA.admin_rename_title(t.id, {"title": name}, admin=a, db=db)
        return 200, json.loads(r.body)
    except HTTPException as e:
        db.rollback()
        return e.status_code, {"detail": e.detail}


# 1. The plain rename: every live reader follows, files and search do not.
t1, sp1 = title("New River Gorge National Park and Preserve", upload="pending")
code, d = call(t1, "  New River Gorge   National Park ")
db.refresh(t1); db.refresh(sp1)
ok(code == 200, f"rename answers 200 (got {code} {d})")
ok(t1.title == "New River Gorge National Park", f"title is the new name, spaces tidied (got {t1.title!r})")
ok(t1.marketplace_title == "New River Gorge National Park",
   f"the FineArtAmerica name follows (got {t1.marketplace_title!r})")
ok(P.listing_name(t1) == "New River Gorge National Park", "listing_name() reads the new name")
ok(t1.search_query == "New River Gorge National Park and Preserve USA",
   "the worker's search words are left as they were")
ok(sp1.title_folder_path == "1. New River Gorge National Park and Preserve"
   and t1.title_folder_path == "1. New River Gorge National Park and Preserve",
   "the folders keep their old names (files are never moved)")
remote = P.render_remote_title(db, t1, sp1, 0, project=proj)
ok("New River Gorge National Park" in remote and "Preserve" not in remote,
   f"a queued upload is sent with the new name (got {remote!r})")
ok(d.get("master", {}).get("title") == "New River Gorge National Park",
   "the answer carries the zoom's title data with the new name")
log = db.query(M.ActivityLog).filter_by(action="title_rename").order_by(M.ActivityLog.id.desc()).first()
ok(log is not None and "and Preserve" in (log.details or ""), "the rename is in the activity log with the old name")

# 2. A listing name that carries the title is rewritten; one written differently is not.
t2, _ = title("Katmai National Park and Preserve",
              listing="Katmai National Park and Preserve Alaska")
call(t2, "Katmai National Park"); db.refresh(t2)
ok(t2.marketplace_title == "Katmai National Park Alaska",
   f"a listing name holding the title has that part replaced (got {t2.marketplace_title!r})")
t3, _ = title("Lake Clark National Park and Preserve", listing="Lake Clark Alaska")
call(t3, "Lake Clark National Park"); db.refresh(t3)
ok(t3.marketplace_title == "Lake Clark Alaska",
   f"a listing name written differently is left alone (got {t3.marketplace_title!r})")
ok(TR.new_listing_name("A", None, "B") is None, "no listing name stays none (falls back to the title)")

# 3. Refusals: a live title, a clash, empty, unchanged.
for status in ("uploaded", "uploading"):
    t4, _ = title(f"Denali National Park and Preserve {status}", upload=status)
    code, d = call(t4, f"Denali {status}"); db.refresh(t4)
    ok(code == 400 and "already on FineArtAmerica" in d["detail"]
       and t4.title.endswith(status) and "Preserve" in t4.title,
       f"a title {status} on FineArtAmerica is refused and unchanged ({code})")
t5, _ = title("Glacier Bay National Park and Preserve")
code, d = call(t5, "katmai national park")
db.refresh(t5)
ok(code == 400 and "already called" in d["detail"] and "Preserve" in t5.title,
   f"a name another title has (any case) is refused ({code} {d})")
code, d = call(t5, "Katmai National Park Alaska")
ok(code == 400 and "already called" in d["detail"],
   "a name another title lists under on FineArtAmerica is refused too")
code, d = call(t5, "   ")
ok(code == 400 and "Type a name" in d["detail"], "an empty name is refused")
code, d = call(t5, "Glacier Bay National Park and Preserve")
ok(code == 400 and "already the name" in d["detail"], "the same name is refused")
code, d = call(t5, "x" * 101)
ok(code == 400, f"a name over 100 characters is refused ({d.get('detail')!r})")
code, d = call(t5, "Glacier Bay National Park")
db.refresh(t5)
ok(code == 200 and t5.title == "Glacier Bay National Park", "after the refusals a good name still goes through")

# 4. A different project's title of the same name is no clash.
other = M.Project(slug="quotes_t", name="Quotes", item_noun="poster", item_noun_plural="posters")
db.add(other); db.flush()
db.add(M.MasterTitle(title="Oregon Caves", external_id=999, status="pending", project_id=other.id))
db.commit()
t6, _ = title("Oregon Caves National Monument and Preserve")
code, d = call(t6, "Oregon Caves")
ok(code == 200, f"the same name in another project is no clash ({code} {d})")

# 5. The catalogue checks stay green after the renames.
r = D.check_titles_collide_after_folding(db, D.Scope(db, proj.id))
ok(r.count == 0 and not r.error, f"Diagnostics: no two titles share a marketplace name ({r.title})")

print("ALL PASS")
