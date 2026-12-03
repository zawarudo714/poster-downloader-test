"""
Behaviour test: RE-EDIT A LIVE POSTER (v306, app/reedit.py).

A live poster is taken back from the title search, redone, approved WITHOUT
queuing an upload, downloaded, and only when the owner ticks REPLACED ON FAA
does the listing record move and the old file leave the Storage Box.

    python tools/test_reedit.py

Builds a throw-away SQLite database and a throw-away storage folder; never
touches poster.db, the Storage Box or OpenAI. Every line prints PASS or FAIL;
the first FAIL stops it with exit code 1.

WHAT THE FAKES SIMPLIFY (rule 5d):
  · The painter's work is written by the test (a new step-2 picture row and
    its master file); the real painter is only asked what it WOULD paint.
  · Storage is the local fallback folder, not the Storage Box over SFTP.
  · The painter's cycle runs with its painting and batch-sending replaced by
    recorders: it proves the ORDER (re-edit first, live), not a real paint.
"""
import io
import json
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_reedit_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi import HTTPException
from PIL import Image

from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, reedit as RE
from app import gpt_worker as GW, ai_batches as AB
from app import diagnostics as D
from app.routes import pipeline_admin as PA
from app.storage_remote import write_bytes, read_bytes, StorageError

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))


def png(color=(40, 90, 160)) -> bytes:
    out = io.BytesIO(); Image.new("RGB", (1024, 1536), color).save(out, "PNG")
    return out.getvalue()


def exists(rel) -> bool:
    try:
        read_bytes(db, rel, project=proj); return True
    except (StorageError, FileNotFoundError, OSError):
        return False


init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for _c in P.sync_projects(db):
    pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
P.set_setting(db, "storage_local_root", os.path.join(_TMP, "box"), project=proj, by="t")
db.commit()
ok(P.step2_active(db, proj), "travel: step 2 is on (the live setting)")

w = M.User(username="humphrey", password_hash="x", role="worker")
a = M.User(username="admin", password_hash="x", role="admin")
db.add_all([w, a]); db.flush()
acct = M.UploadAccount(name="Illusination", target_site="fineartamerica", email="e",
                       password_enc=P.encrypt_secret("pw"), is_enabled=1, daily_limit=100)
db.add(acct); db.flush()
# A second shop account with no listing of these posters: without the
# re-edit guard, approving would queue an upload to it.
acct2 = M.UploadAccount(name="Second", target_site="fineartamerica", email="e2",
                        password_enc=P.encrypt_secret("pw"), is_enabled=1, daily_limit=100)
db.add(acct2); db.flush()
db.add_all([M.AccountProject(account_id=acct.id, project_id=proj.id),
            M.AccountProject(account_id=acct2.id, project_id=proj.id)]); db.flush()

_real_project = PA._project
PA._project = lambda request, admin, db, explicit=None: proj

n = [0]
def poster(status="uploaded", *, live=True):
    """A title with one approved step-2 picture; live = an 'uploaded' row."""
    n[0] += 1
    t = M.MasterTitle(title=f"Place {n[0]}", external_id=n[0], status="complete",
                      project_id=proj.id)
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=w.id, username=w.username,
                       project_folder="travel", original_save_date=date(2026, 10, 20),
                       title_folder_path=f"{n[0]}. Place {n[0]}", filename=f"{n[0]}.jpg",
                       source_url="u", pipeline_status=status)
    db.add(sp); db.flush()
    base = f"travel/place{n[0]}/Place_{n[0]}"
    pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id,
                          storage_path=base + ".jpg", preview_path=base + "_preview.jpg",
                          master_path=base + "_master.png", filename=f"Place_{n[0]}.jpg",
                          is_current=1, review_status="approved", attempt=1, stage=2)
    db.add(pi); db.flush()
    for rel in (pi.storage_path, pi.preview_path, pi.master_path):
        write_bytes(db, rel, b"OLD-" + rel.encode(), project=proj)
    if live:
        db.add(M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id,
                                account_id=acct.id, project_id=proj.id,
                                target_site="fineartamerica", status="uploaded",
                                remote_title=f"Place {n[0]} Travel Poster"))
    db.commit()
    return t, sp, pi


def call(fn, **kw):
    """An endpoint's JSON, or ('refused', status, detail)."""
    try:
        r = fn(None, admin=a, db=db, **kw)
    except HTTPException as e:
        db.rollback()
        return ("refused", e.status_code, e.detail)
    return json.loads(r.body) if hasattr(r, "body") and r.media_type == "application/json" else r


def decide(pid, action, **extra):
    return json.loads(PA.api_review_decide(None, {"decisions": [
        dict(processed_id=pid, action=action, **extra)]}, admin=a, db=db).body)


def dates():
    return json.loads(PA.api_review_dates(None, admin=a, db=db).body)


def queue(status):
    r = json.loads(PA.api_review_queue(None, start="", end="", status=status, sort="saved",
                                       batch="", admin=a, db=db).body)
    return {t["title_id"] for t in r["titles"]}


def check():
    return D.check_reedit_old_files_untouched(db, D.Scope(db, proj.id))


# ── START: what may and may not be re-edited ──────────────────────────────
_t0, not_live, _ = poster("processed", live=False)
r = call(PA.api_reedit_start, payload={"poster_id": not_live.id})
ok(r[0] == "refused" and r[1] == 409 and "not live" in r[2],
   f"a poster that is not live is refused ({r})")
_t1, busy, _ = poster("greenlit")
r = call(PA.api_reedit_start, payload={"poster_id": busy.id})
ok(r[0] == "refused" and "being painted or uploaded" in r[2], f"a poster being painted is refused ({r})")

t, sp, old = poster()
old_paths = (old.storage_path, old.preview_path, old.master_path)
r = call(PA.api_reedit_start, payload={"poster_id": sp.id})       # positive control
db.refresh(sp)
ok(r.get("ok") and r["stage"] == "to_redo" and sp.reedit_old_pid == old.id,
   f"a live poster is taken back: stage to_redo, old picture remembered ({r})")
r = call(PA.api_reedit_start, payload={"poster_id": sp.id})
ok(r[0] == "refused" and "already" in r[2], "starting it twice is refused")

# ── THE RE-EDITS DOOR, AND NOWHERE ELSE ───────────────────────────────────
d = dates()
ok(d["reedits"] == 1, f"Approve Artwork's RE-EDITS door counts it ({d['reedits']})")
ok(t.id in queue("reedit"), "the RE-EDITS door shows the title")
ok(t.id not in queue("pending"), "the normal pending door does not")

# ── CANCEL before anything is redone ──────────────────────────────────────
r = call(PA.api_reedit_cancel, payload={"poster_id": sp.id}); db.refresh(sp)
ok(r.get("ok") and sp.reedit_at is None and sp.reedit_old_pid is None,
   "CANCEL RE-EDIT ends it at to_redo")
ok(dates()["reedits"] == 0, "the door is empty again")
call(PA.api_reedit_start, payload={"poster_id": sp.id}); db.refresh(sp)

# ── REPAINT: the old picture is sent back, painted LIVE ───────────────────
reruns_before = dates()["reruns"]
decide(old.id, "rerun"); db.refresh(sp); db.refresh(old)
ok(RE.stage(db, sp) == "painting", f"after REPAINT the stage is painting ({RE.stage(db, sp)})")
ok(all(exists(p) for p in old_paths), "REPAINT deleted none of the old live files")
q_re = {s.id for s, _t in GW.paint_queue(db, proj, reedit=True).all()}
q_batch = {s.id for s, _t in GW.paint_queue(db, proj, reedit=False).all()}
q_all = {s.id for s, _t in GW.paint_queue(db, proj).all()}
ok(sp.id in q_re and sp.id not in q_batch and sp.id in q_all,
   "the repaint is in the live re-edit queue, kept out of the batch queue")
r = call(PA.api_reedit_cancel, payload={"poster_id": sp.id})
ok(r[0] == "refused", "CANCEL is refused once something was redone")

# The painter's cycle paints a re-edit before (and instead of) a batch send.
calls = []
_real_one, _real_send, _real_poll = GW._paint_one, AB.send_due, AB.poll
GW._paint_one = lambda db_, project, *, reedit: calls.append(("paint", reedit)) or reedit is True
AB.send_due = lambda db_, project: calls.append(("send",)) or False
AB.poll = lambda db_, project: False
P.set_setting(db, "openai_batch_enabled", True, project=proj, by="t"); db.commit()
try:
    GW._cycle()
finally:
    GW._paint_one, AB.send_due, AB.poll = _real_one, _real_send, _real_poll
ok(P.batch_enabled(db, proj) and calls and calls[0] == ("paint", True) and ("send",) not in calls,
   f"with batches on, the cycle paints the re-edit live first ({calls})")

# The step-2 queue splits the same way.
paint = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="",
                         master_path=old_paths[0].rsplit("/", 1)[0] + "/Place_v2_master.png",
                         filename="p.jpg", is_current=1, review_status="step2", attempt=2, stage=1)
sp.pipeline_status = "processed"; db.add(paint); db.commit()
ok(sp.id in {s.id for _p, s, _t in GW.step2_queue(db, proj, reedit=True).all()}
   and sp.id not in {s.id for _p, s, _t in GW.step2_queue(db, proj, reedit=False).all()},
   "a re-edit waiting for step 2 is in the live queue, not the batch one")
ok(RE.stage(db, sp) == "painting", "waiting for step 2 still reads as painting")

# ── THE NEW PICTURE: its print file would land on the old one's name ──────
paint.is_current = 0; paint.review_status = "superseded"
new_master = old.storage_path.rsplit(".", 1)[0] + ".png"     # → print file = old's path
new = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="",
                       master_path=new_master, filename="n.jpg", is_current=1,
                       review_status="pending", attempt=3, stage=2, step2_from=paint.id)
db.add(new); db.commit()
write_bytes(db, new_master, png((200, 60, 60)), project=proj)
ok(RE.stage(db, sp) == "to_review" and dates()["reedits"] == 1 and t.id in queue("reedit"),
   "the new picture waits behind the RE-EDITS door")
ok(dates()["reruns"] == reruns_before, "the reruns door never counted the re-edit")

moved = RE.safe_print_path(db, new, old.storage_path)
ok(moved != old.storage_path and moved.endswith("_re2.jpg"),
   f"a print file on the old live name is moved off it ({moved})")
ok(RE.safe_print_path(db, new, "travel/other.jpg") == "travel/other.jpg",
   "any other name is left alone")

# Approve it with the real print-file builder.
pending_before = db.query(M.UploadTracking).filter(M.UploadTracking.status != "uploaded").count()
r = decide(new.id, "approve")
for x in (sp, new, old):
    db.refresh(x)
ok(r["approved"] == 1 and new.review_status == "approved", f"KEEP approves the new picture ({r})")
ok(new.storage_path and new.storage_path != old.storage_path and new.storage_path.endswith("_re2.jpg"),
   f"its print file has its own name ({new.storage_path})")
ok(all(exists(p) for p in (old.storage_path, old.preview_path))
   and read_bytes(db, old.storage_path, project=proj) == b"OLD-" + old.storage_path.encode(),
   "the old live print file is still there, unchanged")
ok(old.review_status != "discarded", f"the old picture is not marked deleted ({old.review_status})")
ok(db.query(M.UploadTracking).filter(M.UploadTracking.status != "uploaded").count() == pending_before,
   "approving queued NO upload")
ok(sp.pipeline_status == "uploaded", f"the poster still reads as live ({sp.pipeline_status})")
ok(RE.stage(db, sp) == "ready" and dates()["reedits"] == 0, "stage ready; the door is empty")
ok(check().severity == "ok", "Diagnostics: the re-edit keeps its old file")

# Diagnostics sabotage: a second picture on the old file, then the old one deleted.
stray = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path=old.storage_path,
                         master_path="x.png", filename="s.jpg", is_current=0,
                         review_status="superseded", attempt=9, stage=2)
db.add(stray); db.commit()
ok(check().severity == "error", "Diagnostics goes red when another picture names the old file")
db.delete(stray); db.commit()
was = old.review_status; old.review_status = "discarded"; db.commit()
ok(check().severity == "error", "Diagnostics goes red when the old picture was deleted")
old.review_status = was; db.commit()
ok(check().severity == "ok", "and green again once restored")

# ── DOWNLOAD ─────────────────────────────────────────────────────────────
r = PA.api_reedit_download(sp.id, None, admin=a, db=db)
ok(r.body == read_bytes(db, new.storage_path, project=proj)
   and 'filename="Place 3 Travel Poster.jpg"' in r.headers["content-disposition"],
   f"DOWNLOAD gives the new print file, named after the listing ({r.headers['content-disposition']})")

# ── REPLACED ON FAA ──────────────────────────────────────────────────────
r = call(PA.api_reedit_replaced, payload={"poster_id": sp.id})
for x in (sp, new, old):
    db.refresh(x)
row = db.query(M.UploadTracking).filter_by(saved_poster_id=sp.id, status="uploaded").one()
ok(r.get("ok") and row.processed_image_id == new.id, "the listing record moves to the new picture")
ok(old.review_status == "discarded" and old.is_current == 0, "the old picture is marked deleted")
ok(not exists(old_paths[0]) and not exists(old_paths[1]),
   f"the old print file and preview left the storage ({r.get('files_removed')} removed)")
ok(exists(new.storage_path), "the new print file stays")
ok(sp.reedit_at is None and RE.stage(db, sp) is None, "the re-edit is over")
r = call(PA.api_reedit_replaced, payload={"poster_id": sp.id})
ok(r[0] == "refused", "ticking it twice is refused")

# REPLACED refused before the new picture is approved.
_t2, sp2, old2 = poster()
call(PA.api_reedit_start, payload={"poster_id": sp2.id})
r = call(PA.api_reedit_replaced, payload={"poster_id": sp2.id})
ok(r[0] == "refused" and "not approved" in r[2], "REPLACED ON FAA is refused before approval")
ok(all(exists(p) for p in (old2.storage_path, old2.preview_path)), "and deletes nothing")

# ── USE MY OWN PICTURE carries the re-edit to the new poster ──────────────
fresh = M.SavedPoster(master_title_id=_t2.id, user_id=a.id, username="admin",
                      project_folder="travel", original_save_date=date(2026, 12, 3),
                      title_folder_path="x", filename="own.jpg", source_url="u")
db.add(fresh); db.flush(); db.refresh(sp2)
RE.carry_to(fresh, [sp2])
ok(fresh.reedit_old_pid == old2.id and fresh.reedit_at is not None and sp2.reedit_at is None,
   "USE MY OWN PICTURE moves the re-edit onto the new poster")
db.rollback()

PA._project = _real_project
print("ALL PASS")
