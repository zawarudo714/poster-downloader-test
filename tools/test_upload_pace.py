"""
Behaviour test: UPLOADS SPREAD OVER THE RUN (owner, 2026-12-26, travel).

The owner: start "anytime between 1 to 3", "max is 6 hours from then", and
finish 5 to 6 hours after the start, with random waits between designs.

Plays whole nights on a pretend clock: the REAL node loop (`UploadStage.
run_batch`, only the browser is faked) talking to the REAL route functions
and a throw-away database. Never touches poster.db or a marketplace.

    python tools/test_upload_pace.py

WHAT IT SIMPLIFIES (rule 5d): an upload takes 35 to 60 pretend seconds, and
the node asks every 30 seconds instead of backing off to 180.
"""
import json
import os
import random
import sys
import tempfile
import warnings
from datetime import date, datetime as real_datetime, timedelta
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_pace_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, upload_pace as UP
from app.routes import pipeline_api as PAPI
from app import timeutil
from app.timeutil import to_local
from worker_service import uploader as U

warnings.filterwarnings("ignore", message="Identity map already had")
ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))


# ── The pretend clock ─────────────────────────────────────────────────────
class Clock(real_datetime):
    t = real_datetime(2027, 1, 4, 20, 0)

    @classmethod
    def utcnow(cls):
        return Clock.t


def tick(seconds):
    Clock.t += timedelta(seconds=seconds)


P.datetime = UP.datetime = PAPI.datetime = Clock
timeutil.local_now = lambda: timeutil.to_local(Clock.t)
timeutil.local_today = lambda: timeutil.to_local(Clock.t).date()


class Time:
    sleep = staticmethod(tick)
    time = staticmethod(lambda: Clock.t.timestamp())


U.time = Time

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for _ in P.sync_projects(db): pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()
acc = M.UploadAccount(name="one", email="a@x", password_enc="x", project_id=proj.id,
                      artist_name="artist-one", daily_limit=100)
db.add(acc); db.flush()
db.add(M.AccountProject(account_id=acc.id, project_id=proj.id)); db.commit()
for k, v in (("upload_run_at", "01:00"), ("upload_run_spread_min", 120),
             ("upload_run_window_hours", 6), ("upload_pace_enabled", True)):
    P.set_setting(db, k, v, project=proj, by="t")
db.commit()
n = [0]


def queue(count):
    out = []
    for _ in range(count):
        n[0] += 1
        t = M.MasterTitle(title=f"Place {n[0]}", external_id=n[0], status="complete", project_id=proj.id)
        db.add(t); db.flush()
        sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss",
                           project_folder="travel", original_save_date=date(2026, 10, 1),
                           title_folder_path="x", filename=f"{t.id}.jpg", source_url=f"u{t.id}",
                           pipeline_status="processed")
        db.add(sp); db.flush()
        pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="n.jpg",
                              filename="n.jpg", is_current=1, review_status="approved")
        db.add(pi); db.flush()
        tr = M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id, account_id=acc.id,
                              project_id=proj.id, status="pending", remote_title=t.title)
        db.add(tr); out.append(tr)
    db.commit()
    return out


def clear():
    db.query(M.UploadAttempt).delete()
    db.query(M.UploadTracking).delete()
    db.query(M.PipelineJob).delete()
    acc.run_opened_at = acc.upload_next_at = acc.paused_until = None
    db.commit(); db.expire_all()


# ── The real node loop, with a pretend browser ────────────────────────────
PAPI._has_capability = lambda node, cap: True
NODE = type("N", (), {"name": "n"})()
PAPI.P.account_payload = lambda *a, **k: {"id": acc.id, "name": "one", "target_site": "x",
                                          "timings": {"between_images": 0.5}}
answer = lambda r: json.loads(r.body)


class Client:
    def claim_upload_batch(self, **k):
        got = P.claim_upload_batch(db, node="n"); db.commit()
        return got

    def report_uploaded(self, tracking_id, **_):
        return answer(PAPI.upload_report({"tracking_id": tracking_id, "ok": True}, node=NODE, db=db))

    def report_upload_failure(self, **k):
        return answer(PAPI.upload_report({"ok": False, **k}, node=NODE, db=db))

    def upload_go(self, tracking_id):
        return answer(PAPI.upload_go({"tracking_id": tracking_id}, node=NODE, db=db))

    def job_log(self, *a, **k): pass


class Browser:
    signins, fail_rate, on_upload = 0, 0.0, None

    def __init__(self, **k): pass
    def start(self): tick(5)
    def login(self): Browser.signins += 1; tick(20)
    def open_work_tab(self): pass
    def stop(self): pass
    def capture_evidence(self, *a): return None
    def emit(self, *a, **k): pass

    def upload_one(self, item, path, before_submit=None):
        tick(random.uniform(35, 60))
        if Browser.on_upload: Browser.on_upload(item)
        if random.random() < Browser.fail_rate:
            raise U.UploadError("Element 'title_field' not found within 60s.")


U.MarketplaceUploader = Browser
U.UploadStage._resolve_image = lambda self, item, root: Path("n.jpg")
U.UploadStage._before_submit = lambda self, *a: None
stage = U.UploadStage(Client(), {"temp_dir": _TMP}, lambda *a, **k: None)
stage.receipts_file = Path(_TMP) / "unsent.json"


def night(day, *, wake=(0, 5), until=(11, 0)):
    """From `wake` to `until` on `day`, Nairobi. Returns the uploads' times."""
    at = lambda hm: real_datetime(day.year, day.month, day.day, *hm) - timedelta(hours=3)
    Clock.t = at(wake); Browser.signins = 0
    while Clock.t < at(until):
        q = answer(PAPI.upload_quota({"account_id": acc.id}, node=NODE, db=db))["accounts"][0]
        if not (q["available"] and q["remaining"] > 0 and stage.run_batch()["claimed"]):
            tick(30)
    db.expire_all()
    return [a.at for a in db.query(M.UploadAttempt).filter_by(ok=1).order_by(M.UploadAttempt.at)]


hm = lambda t: to_local(t).strftime("%H:%M")
clock = lambda t: to_local(t).hour + to_local(t).minute / 60
random.seed(7)

# ── EIGHT FULL NIGHTS (40 passed on 2026-12-26; each takes about 8 s) ─────────────────────────────────────────────────────
starts, lengths, waits, signins = [], [], [], []
for i in range(8):
    clear(); queue(100)
    Browser.fail_rate = 0.0
    up = night(date(2027, 1, 5) + timedelta(days=i))
    if len(up) != 100: ok(False, f"night {i}: 100 went up ({len(up)})")
    starts.append(clock(acc.run_opened_at))
    lengths.append((up[-1] - acc.run_opened_at).total_seconds() / 3600)
    waits += [a.wait_s for a in db.query(M.UploadAttempt) if a.wait_s is not None]
    signins.append(Browser.signins)
ok(1 <= min(starts) and max(starts) <= 3.02,
   f"every night starts between 01:00 and 03:00 ({min(starts):.2f} to {max(starts):.2f})")
offs = [UP.start_offset_min(1, date(2027, 1, 1) + timedelta(days=d), 120) for d in range(200)]
ok(min(offs) < 5 and max(offs) > 115 and len(set(offs)) > 80 and offs[0] == UP.start_offset_min(1, date(2027, 1, 1), 120),
   f"200 days use the whole 2 hours, and a day keeps its own start ({min(offs)} to {max(offs)} minutes)")
ok(5 <= min(lengths) and max(lengths) <= 6,
   f"every night of 100 ends 5 to 6 hours after its start ({min(lengths):.2f} to {max(lengths):.2f})")
s = sorted(waits)
ok(s[len(s) // 10] < 60 and s[len(s) * 9 // 10] > 240 and s[-1] <= 30 * 60 + 90,
   f"the waits are spread: 10% under {s[len(s)//10]:.0f}s, middle {s[len(s)//2]:.0f}s, 10% over {s[len(s)*9//10]:.0f}s")
ok(max(signins) <= 4, f"at most {max(signins)} sign-ins a night, not one per design")
ok(len(waits) == 8 * 99, "every design after the first has its real wait written down")

# ── FAILURES, A LATE MACHINE, A FEW DESIGNS ───────────────────────────────
clear(); queue(100); Browser.fail_rate = 0.05
up = night(date(2027, 3, 1)); Browser.fail_rate = 0.0
bad = db.query(M.UploadAttempt).filter_by(ok=0).all()
last = db.query(M.UploadAttempt).order_by(M.UploadAttempt.at.desc()).first().at
ok(bad and all("title_field" in b.error for b in bad), f"{len(bad)} failed tries kept, each with its error")
ok(any(db.get(M.UploadTracking, b.tracking_id).status == "uploaded" for b in bad),
   "also when the retry worked, where upload_tracking has forgotten the error")
ok((last - acc.run_opened_at).total_seconds() <= 6 * 3600 + 60, "with failures it still ends inside 6 hours")

clear(); queue(100)
up = night(date(2027, 3, 2), wake=(7, 0))
ok(len(up) == 100 and clock(up[-1]) <= 9.02, f"machine back at 07:00: 100 up, done {hm(up[-1])}")
clear(); queue(100)
up = night(date(2027, 3, 3), wake=(8, 20))
ok(0 < len(up) < 100 and clock(up[-1]) <= 9.02, f"back at 08:20: {len(up)} up, nothing after 09:00 ({hm(up[-1])})")
left = db.query(M.UploadTracking).filter(M.UploadTracking.status == "uploading").count()
P.release_node_leftovers(db, "n"); db.commit()
ok(db.query(M.UploadTracking).filter_by(status="pending").count() == 100 - len(up), "the rest are back in the queue")
clear(); queue(100)
ok(night(date(2027, 3, 4), wake=(9, 5)) == [], "back at 09:05: nothing until the next night")

clear(); queue(20); up = night(date(2027, 3, 5))
ok(len(up) == 20 and up[-1] - acc.run_opened_at <= timedelta(hours=6), f"20 designs: all up by {hm(up[-1])}")
clear(); queue(2); up = night(date(2027, 3, 6))
ok(len(up) == 2 and up[-1] - acc.run_opened_at < timedelta(minutes=35), "2 designs finish early, not held for hours")

# ── THE BATCH LETS GO WHEN IT MUST ────────────────────────────────────────
def on_fifth(action):
    seen = [0]
    def hook(item):
        seen[0] += 1
        if seen[0] == 5: action(item); db.commit()
    return hook

clear(); rows = queue(10)
def take_back(item):
    db.query(M.ProcessedImage).filter_by(id=rows[7].processed_image_id).update({"review_status": "pending"})
Browser.on_upload = on_fifth(take_back)
up = night(date(2027, 3, 7)); db.refresh(rows[7])
ok(len(up) == 9 and rows[7].status != "uploaded", "a picture taken back during the night is not listed; the other 9 are")

clear(); queue(10); jobs = []
Browser.on_upload = on_fifth(lambda i: (db.add(M.PipelineJob(kind="earnings_read", status="queued")), jobs.append(Clock.t)))
real_run = stage.run_batch
def run_and_do_jobs(**k):
    r = real_run(**k)
    for j in db.query(M.PipelineJob).filter_by(status="queued"):
        jobs.append(Clock.t); j.status = "done"
    db.commit(); return r
stage.run_batch = run_and_do_jobs
up = night(date(2027, 3, 8)); stage.run_batch = real_run
ok(jobs[1] - jobs[0] < timedelta(minutes=2), f"a job queued mid-run is done within 2 minutes ({jobs[1] - jobs[0]})")
after = [b - a for a, b in zip(up, up[1:])]
ok(len(up) == 10, "and the rest of the designs still go up after it")

clear(); queue(10)
Browser.on_upload = on_fifth(lambda i: P.set_setting(db, "run_mode", "pause", project=proj, by="t"))
up = night(date(2027, 3, 9)); P.set_setting(db, "run_mode", "run", project=proj, by="t"); db.commit()
ok(len(up) == 5, f"PAUSE NEW WORK stops the batch before its next design ({len(up)} up)")
Browser.on_upload = None

# ── SWITCHED OFF, AND THE OLD NODE ────────────────────────────────────────
P.set_setting(db, "upload_pace_enabled", False, project=proj, by="t"); db.commit()
clear(); queue(60); up = night(date(2027, 3, 10))
ok(len(up) == 60 and up[-1] - acc.run_opened_at < timedelta(hours=1.2), "switched off: one after another, as before")
ok(all(a.wait_s is None for a in db.query(M.UploadAttempt)), "and no wait is claimed for them")
P.set_setting(db, "upload_pace_enabled", True, project=proj, by="t"); db.commit()

class OldClient(Client):                       # node 1.41.0: never waits, never asks
    def claim_upload_batch(self, **k):
        got = super().claim_upload_batch(**k); got.pop("pace", None); return got
new, stage.client = stage.client, OldClient()
clear(); queue(100); up = night(date(2027, 3, 11)); stage.client = new
ok(len(up) == 100 and up[-1] - acc.run_opened_at < timedelta(hours=2.5), "an older node still uploads everything, without waits")

# ── SABOTAGE: each check can fail ─────────────────────────────────────────
real = UP.plan_wait
UP.plan_wait = lambda now, closes, left, rng=random: 82.5
clear(); queue(100); up = night(date(2027, 3, 12)); UP.plan_wait = real
ok((up[-1] - acc.run_opened_at).total_seconds() / 3600 < 5, "sabotage: fixed waits that ignore the time left end too early")
real = UP._stop_reason
UP._stop_reason = lambda *a: ""
clear(); queue(100); up = night(date(2027, 3, 13), wake=(8, 20)); UP._stop_reason = real
ok(clock(up[-1]) > 9.1, f"sabotage: without the stop rule the batch runs past 09:00 ({hm(up[-1])})")
real_go = UP.may_go
UP.may_go = lambda db_, t, node, now=None: {"go": True, "stop": ""}
clear(); rows = queue(10); Browser.on_upload = on_fifth(take_back)
up = night(date(2027, 3, 14)); UP.may_go = real_go; Browser.on_upload = None
ok(len(up) == 10, "sabotage: without the last look, the picture taken back IS listed")
print("\nALL UPLOAD PACE CHECKS PASSED")
