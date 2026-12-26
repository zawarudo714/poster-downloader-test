"""
Behaviour test: CLAIMS OF A NODE THAT IS STILL WORKING (MEASURED 2026-12-08).

Two faults, one cause: claim age was read as "abandoned".

1. A batch of 40 quotes takes ~2h20m, longer than the 45-minute claim
   timeout, so every screen marked the node's own batch STALE while it was
   listing a quote every ~3½ minutes. The owner released 26 working rows.
   Every screen must use the reaper's rule (pipeline.claim_is_stale): past
   the timeout AND its node has gone quiet.
2. A run that stops early (3 failures in a row) leaves the rest of its
   batch "uploading". The node stays alive, so the reaper never frees them.
   The node's next claim returns them (pipeline.release_node_leftovers).

Throw-away SQLite database; never touches poster.db or a marketplace.
    python tools/test_upload_leftovers.py
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_leftovers_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import json
from datetime import date, datetime, timedelta
from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, diagnostics as D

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
P.set_setting(db, "upload_run_enabled", False, by="t"); db.commit()

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
n = [0]
now = datetime.utcnow()


def row(status="pending", node=None, claimed_min=None, uploaded_min=None):
    n[0] += 1
    t = M.MasterTitle(title=f"Place {n[0]}", external_id=n[0], status="complete",
                      project_id=proj.id)
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss",
                       project_folder="travel", original_save_date=date(2026, 10, 1),
                       title_folder_path="x", filename=f"{t.id}.jpg", source_url=f"u{t.id}",
                       pipeline_status="uploading" if status == "uploading" else "processed")
    db.add(sp); db.flush()
    pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="n.jpg",
                          filename="n.jpg", is_current=1, review_status="approved")
    db.add(pi); db.flush()
    tr = M.UploadTracking(
        saved_poster_id=sp.id, processed_image_id=pi.id, account_id=acc.id,
        project_id=proj.id, status=status, remote_title=t.title, claimed_by=node,
        claimed_at=now - timedelta(minutes=claimed_min) if claimed_min is not None else None,
        uploaded_at=now - timedelta(minutes=uploaded_min) if uploaded_min is not None else None,
        attempts=1)
    db.add(tr); db.flush()
    return tr


# ── 1 · a long batch on a live node is not stale ─────────────────────────
# Node "busy" claimed 100 minutes ago and listed one 4 minutes ago.
# Through the REAL report, never a hand-set column: the first version of
# this test wrote claimed_by on the uploaded row itself and passed, while
# report_uploaded cleared it in production (MEASURED 2026-12-08, v321).
done = row("uploading", node="busy", claimed_min=100)
working = [row("uploading", node="busy", claimed_min=100) for _ in range(3)]
# Node "dead" claimed 100 minutes ago and has said nothing since.
dead = row("uploading", node="dead", claimed_min=100)
# Node "failing" has only failed lately (3 in a row): still alive.
failing = row("uploading", node="failing", claimed_min=100)
db.commit()
P.report_uploaded(db, tracking_id=done.id, node="busy")
P.report_upload_failure(db, tracking_id=failing.id, node="failing", error="x",
                        pause_immediate=False)
db.commit()
db.refresh(done)
ok(done.claimed_by == "busy" and done.claimed_at is None,
   "a reported upload keeps the node's name (the liveness evidence), not the claim time")

cutoff = now - timedelta(minutes=int(P.get_setting(db, "claim_timeout_min")))
live = P.live_claim_nodes(db, cutoff)
ok("busy" in live and "dead" not in live, f"liveness: the node that just listed one is live ({live})")
ok("failing" in live, "a node whose last reports were failures is alive too")
ok(not P.claim_is_stale(working[0].claimed_at, "busy", cutoff, live),
   "a live node's 100-minute-old claim is not stale")
ok(P.claim_is_stale(dead.claimed_at, "dead", cutoff, live), "a silent node's is")

stalled = P.attention_count(db, proj)
ok(stalled == 2, f"the Needs Attention number: the silent node's row + the one failed upload ({stalled})")

diag = D.check_stale_claims(db, D.Scope(db, proj.id))
# check_stale_claims reads the poster's claim (2 h); age both posters past it.
for tr in working + [dead]:
    sp = db.query(M.SavedPoster).get(tr.saved_poster_id)
    sp.claimed_at, sp.claimed_by = now - timedelta(hours=3), tr.claimed_by
db.commit()
diag = D.check_stale_claims(db, D.Scope(db, proj.id))
ok(diag.count == 1, f"Diagnostics flags only the silent node's picture ({diag.count})")
for tr in working + [dead]:
    sp = db.query(M.SavedPoster).get(tr.saved_poster_id)
    sp.claimed_at = sp.claimed_by = None
db.commit()

from app.routes import pipeline_admin as PA
att = json.loads(PA.api_attention(None, project_id=proj.id, limit=50, admin=boss, db=db).body)
st = [f for f in att["findings"] if f["key"] == "stalled"]
ok(st and [i["tracking_id"] for i in st[0]["items"]] == [dead.id],
   f"'Claimed but not finished' lists only the silent node's row ({st and st[0]['items']})")
ov = json.loads(PA.api_overview(None, project_id=proj.id, admin=boss, db=db).body)
flags = {i["tracking_id"]: i["stale"] for i in ov["in_flight"] if i["stage"] == "uploading"}
ok(flags.get(dead.id) is True and not any(flags[t.id] for t in working),
   f"the in-flight list marks STALE only the silent node's row ({flags})")
res =json.loads(PA.api_release_inflight(payload={"all_stale": True}, admin=boss, db=db).body)
ok(res["released_uploads"] == 1, f"RELEASE ALL STALE frees only the silent node's row ({res})")
for tr in working:
    db.refresh(tr)
ok(all(t.status == "uploading" and t.claimed_by == "busy" for t in working),
   "the live node's rows stay with it, so they cannot be handed out twice")
db.refresh(dead)
ok(dead.status == "pending" and dead.claimed_by is None, "the silent node's row is back in the queue")

# ── 2 · leftovers of a run that stopped early go back at the next claim ──
other = row("uploading", node="elsewhere", claimed_min=10, uploaded_min=None)
db.commit()
before = {t.id: t.attempts for t in working}
got = P.claim_upload_batch(db, node="busy"); db.commit()
for t in working + [other]:
    db.refresh(t)
ids = {i["tracking_id"] for i in got.get("items") or []}
ok(all(t.id in ids for t in working),
   f"the node's next claim hands its leftovers out again ({sorted(ids)})")
ok(all(t.attempts == before[t.id] for t in working), "attempts are untouched by the return")
ok(other.status == "uploading" and other.claimed_by == "elsewhere",
   "another node's rows are never touched")
log = (db.query(M.ActivityLog).filter_by(action="upload_leftovers_returned")
         .order_by(M.ActivityLog.id.desc()).first())
ok(log is not None and json.loads(log.details)["uploads"] == 3,
   "the return is written to the activity log")

# Nothing left over: a second claim returns nothing and logs nothing.
for tid in ids:
    P.report_uploaded(db, tracking_id=tid, node="busy")
db.commit()
count_before = db.query(M.ActivityLog).filter_by(action="upload_leftovers_returned").count()
ok(P.release_node_leftovers(db, "busy") == 0, "a node whose batch all finished has no leftovers")
ok(db.query(M.ActivityLog).filter_by(action="upload_leftovers_returned").count() == count_before,
   "and nothing is logged")

# ── 3 · the reaper still frees a silent node's claims ────────────────────
gone = row("uploading", node="gone", claimed_min=100); db.commit()
P.reap_stale_claims(db); db.commit(); db.refresh(gone)
ok(gone.status == "pending", "the reaper still returns a silent node's row")

print("\nALL LEFTOVER CHECKS PASSED")
