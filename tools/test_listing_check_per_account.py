"""
Behaviour test: a listing check for ONE account (owner, 2026-12-08: "i want
per account if i need to confirm something in one account or the other").

Two FineArtAmerica accounts with listings. A sweep started for account B
must hand out only B's addresses, count only B, alarm only on B, and say
B's name in its note; a sweep with no account covers both, as before.
Goes through the real route (`api_start`) and the real chunker.

Throw-away SQLite database; never touches poster.db or a marketplace.
    python tools/test_listing_check_per_account.py
"""
import json
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_listing_acc_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import date
from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, listing_check as LC

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for _ in P.sync_projects(db): pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))


def account(name, artist):
    a = M.UploadAccount(name=name, email=f"{name}@x", password_enc="x", project_id=proj.id,
                        artist_name=artist, daily_limit=100, target_site="fineartamerica")
    db.add(a); db.flush()
    return a


A = account("Travel Shop", "Travel Shop")
B = account("Inner Eye Press", "Inner Eye Press")
n = [0]


def listing(acc, k):
    for _ in range(k):
        n[0] += 1
        t = M.MasterTitle(title=f"T{n[0]}", external_id=n[0], status="complete", project_id=proj.id)
        db.add(t); db.flush()
        sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", project_folder="travel",
                           original_save_date=date(2026, 10, 1), title_folder_path="x",
                           filename=f"{t.id}.jpg", source_url=f"u{t.id}", pipeline_status="uploaded")
        db.add(sp); db.flush()
        db.add(M.UploadTracking(saved_poster_id=sp.id, account_id=acc.id, project_id=proj.id,
                                status="uploaded", target_site="fineartamerica",
                                remote_title=f"Poster {n[0]} A"))
    db.commit()


listing(A, 4)
listing(B, 3)

from app.routes import listing_admin as LA
LA.dispatch_chunk = lambda db_, sweep, by: len(LC.next_chunk(db_, sweep, 200))   # no node: just hand out


def start(account_id):
    r = LA.api_start({"account_id": account_id}, admin=boss, db=db)
    return json.loads(r.body)


# ── ONE ACCOUNT ───────────────────────────────────────────────────────────
got = start(B.id)
sweep = LC.active(db)
ok(sweep is not None and LC.sweep_scope(sweep) == B.id, "a sweep for B records B")
urls = [x["url"] for x in LC.next_chunk(db, sweep, 200)]
ok(len(urls) == 3 and all("inner-eye-press" in u for u in urls),
   f"it hands out only B's 3 addresses ({len(urls)})")
c = LC.counts(db, sweep)
ok(c["in_scope"] == 3 and c["run_total"] == 3, f"its counts cover B only ({c['in_scope']}, {c['run_total']})")
ok(sweep.note.startswith("Inner Eye Press: "), f"its note names the account ({sweep.note!r})")
ok(got.get("total") == 3, f"the start answer says 3 to check ({got})")

# B's rows all read as "no page" -> the artist-name alarm may fire for B, never for A
from datetime import datetime
for r in db.query(M.UploadTracking).filter_by(account_id=B.id):
    r.listing_status, r.listing_http, r.listing_checked_at = "no_page", 404, datetime.utcnow()
for r in db.query(M.UploadTracking).filter_by(account_id=A.id):
    r.listing_status, r.listing_http, r.listing_checked_at = "no_page", 404, datetime.utcnow()
db.commit()
P.set_setting(db, "listing_check_min_sample", 1, by="t"); db.commit()
names = {s["account_id"] for s in LC.artist_name_suspect(db, sweep)}
ok(A.id not in names, f"the alarm of a B-only sweep never names A ({names})")
LC.finish(db, sweep, status="done", note="x"); db.commit()

# ── EVERY ACCOUNT (unchanged) ─────────────────────────────────────────────
start(None)
sweep = LC.active(db)
ok(LC.sweep_scope(sweep) is None, "no account given: the sweep covers every account")
ok(LC.counts(db, sweep)["in_scope"] == 7, "and counts both accounts' 7 listings")
LC.finish(db, sweep, status="done", note="x"); db.commit()

# ── REFUSALS ──────────────────────────────────────────────────────────────
B.artist_name = ""; db.commit()
try:
    start(B.id); refused = False
except Exception as e:                                    # HTTPException 409
    refused = getattr(e, "status_code", None) == 409
ok(refused, "an account with no artist name cannot be checked on its own")

print("\nALL PER-ACCOUNT LISTING CHECKS PASSED")
