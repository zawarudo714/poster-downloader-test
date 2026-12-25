"""
Behaviour test: scrap every quote poster that never went to the shop, then draw it again (app/quotes_restart.py;
owner 2026-12-24, quote_engine/review-2026-12-24/RESTART-PLAN.md).

  * one quote per upload state: only the ones no upload was ever tried for may go; uploaded, uploading, failed,
    removed, relist, a pending row that was once claimed or tried, and a status nobody has heard of all stay whole;
    a quote set aside as unusable stays set aside;
  * more quotes than the owner agreed to: refused, nothing changed; a second run for one day: refused;
  * a copy of the database and of the renderer's lists is there before anything goes;
  * the renderer's lists, looks (rejected ones too), requests and previews go for scrapped quotes only;
  * version 1 of a scrapped quote comes in again as a new pending poster with today's listing title;
  * a quote on the shop whose text fix gave it a new poster id is not drawn again (render/quotes_runner.py).

Run: python tools/test_quotes_restart.py
"""
import csv
import json
import os
import sqlite3
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="pd_restart_test_"))
os.environ["WORKSPACE_DIR"] = str(TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(TMP / "quotes")
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "render")]

from PIL import Image  # noqa: E402

from app import models as M, pipeline as P, quotes as Q, quotes_restart as X  # noqa: E402
from app.db import SessionLocal, init_db  # noqa: E402

FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


init_db()
from app.schema_migrations import migrate_schema  # noqa: E402
migrate_schema()
db = SessionLocal()
P.sync_projects(db)
proj = db.query(M.Project).filter_by(slug="quotes").one()
travel = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
acct = M.UploadAccount(project_id=proj.id, name="A", email="a@example.com", password_enc="", is_enabled=1)
db.add_all([boss, acct])
db.commit()
P.set_setting(db, "storage_local_root", str(TMP / "box"), project=proj, by="t")
db.commit()

B = TMP / "quotes"
for d in ("ready", "out/_work", "requests/bulk-done", "requests/bulk", "engine/quotes"):
    (B / d).mkdir(parents=True)

T = datetime(2026, 12, 20)
# number: (White's upload rows' fields, Black's, White's review, must it stay)
CASES = {
    1: ({"status": "uploaded", "uploaded_at": T, "attempts": 1}, {"status": "uploaded", "uploaded_at": T}, "approved", True),
    2: ({"status": "uploaded", "uploaded_at": T}, {"status": "pending"}, "approved", True),
    3: ({"status": "pending"}, {"status": "uploading", "claimed_at": T}, "approved", True),
    4: ({"status": "failed", "attempts": 2}, {"status": "pending"}, "approved", True),
    5: ({"status": "removed", "uploaded_at": T}, {"status": "removed", "uploaded_at": T}, "approved", True),
    6: ({"status": "relist"}, {"status": "pending"}, "approved", True),
    7: ({"status": "pending", "claimed_at": T}, {"status": "pending"}, "approved", True),
    8: ({"status": "pending", "attempts": 1}, {"status": "pending"}, "approved", True),
    9: ({"status": "a-new-word"}, None, "approved", True),
    10: ({"status": "pending", "remote_id": "123"}, None, "approved", True),
    11: ({"status": "pending"}, {"status": "pending"}, "approved", False),
    12: (None, None, "pending", False),
    13: (None, None, "rerun", False),
    14: ({"status": "skipped"}, None, "unusable", True),
}
pid_of = lambda n: f"quote-{n}-abc"
posters = {}
for n, (w, b, review, _stay) in CASES.items():
    t = M.MasterTitle(title=f"T{n}", external_id=n, marketplace_title=f"old {n}", project_id=proj.id, status="complete",
                      original_save_date=date(2026, 12, 10), title_folder_path=f"{n}. T{n}", pipeline_status="processed")
    db.add(t)
    db.flush()
    for v, up in (("W", w), ("B", b)):
        sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", original_save_date=date(2026, 12, 10),
                           title_folder_path=t.title_folder_path, filename=f"{n}-{v}.jpg", source_url=f"quote:{pid_of(n)}",
                           variant=v, pipeline_status="processed")
        db.add(sp)
        db.flush()
        posters[n, v] = sp.id
        pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path=f"{n}{v}", filename=f"{n}{v}.jpg",
                              is_current=0 if review == "rerun" else 1, review_status=review, attempt=3)
        db.add(pi)
        db.flush()
        if up:
            db.add(M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id, account_id=acct.id,
                                    project_id=proj.id, **up))
tt = M.MasterTitle(title="Paris", external_id=11, project_id=travel.id, original_save_date=date(2026, 12, 1),
                   title_folder_path="Paris")
db.add(tt)
db.flush()
tp = M.SavedPoster(master_title_id=tt.id, user_id=boss.id, username="boss", original_save_date=date(2026, 12, 1),
                   title_folder_path="Paris", filename="p.jpg", source_url="http://x")
db.add(tp)
db.commit()
travel_id = tp.id

STAY = {n for n, c in CASES.items() if c[3]}


def write(name, fields, rows):
    with open(B / name, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)


def ids_in(name):
    with open(B / name, encoding="utf-8", newline="") as f:
        return {r["id"] for r in csv.DictReader(f)}


lines = [{"id": pid_of(n), "number": n, "quote_id": 100 + n, "version": 3, "finished": "x",
          "folder": f"{pid_of(n)}.v3"} for n in CASES]
write("ready.csv", list(lines[0]), lines)
for name in X.OUT_LISTS:
    write(f"out/{name}", ["id", "number", "quote_id", "version", "finished"],
          [{k: x[k] for k in ("id", "number", "quote_id", "version", "finished")} for x in lines])
for n in CASES:
    (B / "ready" / f"{pid_of(n)}.v3").mkdir()
    (B / "requests/bulk-done" / f"{pid_of(n)}.newlook").write_text("x")
(B / "requests/bulk" / f"{pid_of(12)}.newlook").write_text("x")
hist = [{"id": pid_of(n) + tail, "look": n} for n in CASES for tail in ("", "#rej1", "#rej12")]
(B / "out/_work/_history.json").write_text(json.dumps(hist))
(B / "out/_work/_history.add.jsonl").write_text(
    json.dumps({"id": pid_of(1)}) + "\n" + json.dumps({"id": pid_of(12)}) + "\n" + '{"id": "cut o')
(B / "avoid.json").write_text(json.dumps({pid_of(n): {"tokens": ["ink:red"], "previous": []} for n in CASES}))
(B / "runner_state.json").write_text(json.dumps({"seen": [f"{pid_of(n)}|3" for n in CASES], "package": "old",
                                                 "runs": {pid_of(1): 1, pid_of(12): 2}, "applied": ["9|take down|"]}))
write("engine/quotes/handoff-changes.csv", ["quote_id", "action", "after", "why"],
      [{"quote_id": 101, "action": "re-render (both colourways)", "after": "new", "why": "quote text fixed"},
       {"quote_id": 102, "action": "take down", "after": "", "why": "x"}])

# ── what would go ────────────────────────────────────────────────────────
num = dict(db.query(M.MasterTitle.id, M.MasterTitle.external_id))
p = X.plan(db, proj)
for n, c in CASES.items():
    went = n in {num[t] for t in p["scrap"]}
    ok(went != c[3], f"quote {n}: {'stays' if c[3] else 'goes'} ({(c[0] or {}).get('status')}, {(c[1] or {}).get('status')}, {c[2]})")
ok(sum(p["groups"].values()) == len(CASES), f"every quote is counted once ({p['groups']})")

# ── refusals ─────────────────────────────────────────────────────────────
snap = lambda: (sorted(db.query(M.SavedPoster.id, M.SavedPoster.deleted_at)), (B / "ready.csv").read_bytes())
was = snap()
try:
    X.run(db, proj, expect=len(p["scrap"]) - 1, day="d1")
    ok(False, "one more than agreed: refused")
except RuntimeError as e:
    ok("nothing changed" in str(e) and snap() == was and not (B / "scrapped-d1").exists(), f"one more than agreed: refused, nothing changed ({e})")

# ── the run ──────────────────────────────────────────────────────────────
got = X.run(db, proj, expect=len(p["scrap"]), day="d1")
db.expire_all()
gone = {pid_of(n) for n in CASES if n not in STAY}
stay = {pid_of(n) for n in STAY}
for (n, v), i in posters.items():
    sp = db.get(M.SavedPoster, i)
    if (sp.deleted_at is None) != (n in STAY):
        ok(False, f"poster {n}{v} deleted={sp.deleted_at}")
ok(got["scrapped on the site"] == len(gone), f"{len(gone)} quotes scrapped on the site")
ok(db.get(M.SavedPoster, travel_id).deleted_at is None, "the travel title with the same number is untouched")
ups = {(t.saved_poster_id): t.status for t in db.query(M.UploadTracking)}
ok(ups[posters[11, "W"]] == "skipped" and ups[posters[2, "B"]] == "pending",
   "a scrapped poster can no longer be uploaded; a live quote's second colour still can")
ok(db.query(M.ProcessedImage).join(M.SavedPoster).filter(M.SavedPoster.deleted_at.isnot(None),
   M.ProcessedImage.is_current == 1).count() == 0, "no scrapped picture is current")
ok(all(ids_in(x) == stay for x in ["ready.csv"] + [f"out/{n}" for n in X.OUT_LISTS]), "every list holds only what stays")
h = [e["id"] for e in json.loads((B / "out/_work/_history.json").read_text())]
ok(len(h) == 3 * len(STAY) and {x.split("#")[0] for x in h} == stay, "looks forgotten, rejected ones too, only for what goes")
ok([json.loads(x)["id"] for x in (B / "out/_work/_history.add.jsonl").read_text().splitlines()] == [pid_of(1)],
   "the running look list too, and its cut-off line")
ok(set(json.loads((B / "avoid.json").read_text())) == stay, "old avoid ticks gone with their posters")
st = json.loads((B / "runner_state.json").read_text())
ok({x.split("|")[0] for x in st["seen"]} == stay and st["runs"] == {pid_of(1): 1} and st["package"] == "old",
   "the renderer's memory of them is gone")
ok("101|re-render (both colourways)|new" in st["applied"] and "102|take down|" not in st["applied"],
   "a package's re-render row never redraws a poster on the shop; a take-down still counts")
ok({f.name for f in (B / "ready").iterdir()} == {f"{x}.v3" for x in stay}
   and {f.name for f in (B / "scrapped-d1/ready").iterdir()} == {f"{x}.v3" for x in gone}, "previews moved aside, not erased")
ok({f.stem for f in (B / "requests").rglob("*.newlook")} == stay, "old requests and their done records moved aside")
old = sqlite3.connect(B / "scrapped-d1/poster.db")
ok(old.execute("select count(*) from saved_posters where deleted_at is null").fetchone()[0] == len(posters) + 1
   and len(json.loads((B / "scrapped-d1/before/out/_work/_history.json").read_text())) == len(hist), "copies from before are whole")
old.close()
try:
    X.run(db, proj, expect=99, day="d1")
    ok(False, "a second run: refused")
except RuntimeError as e:
    ok("already finished" in str(e), f"a second run: refused ({e})")

from app import diagnostics as DG  # noqa: E402
empty = DG.check_complete_without_posters(db, DG.Scope(db, None))
ok(empty.count == 0, f"Diagnostics does not call scrapped quotes finished work that was lost ({empty.count})")
worst = db.get(M.SavedPoster, posters[11, "W"]), db.get(M.SavedPoster, posters[11, "B"])
note = worst[0].delete_note
for x in worst:
    x.delete_note = None
db.flush()
ok(DG.check_complete_without_posters(db, DG.Scope(db, None)).count == 1, "but a title emptied any other way still shows")
for x in worst:
    x.delete_note = note
db.commit()

# ── version 1 again ──────────────────────────────────────────────────────
f = B / "ready" / f"{pid_of(12)}.v1"
f.mkdir()
for c in ("white", "black"):
    Image.new("RGB", (80, 120)).save(f / f"{pid_of(12)}-{c}.jpg")
    Image.new("RGBA", (80, 120)).save(f / f"{pid_of(12)}-{c}-text.png")
    Image.new("RGB", (40, 60)).save(f / f"preview-{c}.jpg")
(f / "meta.json").write_text(json.dumps({"ledger": {"title": "T12"}, "row": {"faa_title": "new 12"}, "manifest": {},
                                         "descriptions": {}}))
with open(B / "ready.csv", "a", encoding="utf-8", newline="") as fh:
    csv.writer(fh).writerow([pid_of(12), 12, 112, 1, "y", f"{pid_of(12)}.v1"])
r = Q.import_ready(db, base=B)
t12 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=12).one()
new = db.query(M.SavedPoster).filter_by(master_title_id=t12.id, deleted_at=None).all()
ok(r["imported"] == 1 and len(new) == 2 and not {x.id for x in new} & set(posters.values()),
   f"version 1 comes in again, on new rows ({r})")
ok(t12.marketplace_title == "new 12", "with the title of today's catalogue")
ok(Q.import_ready(db, base=B)["imported"] == 0, "and only once")

# ── a fixed text gives a live quote a new id: not drawn again ────────────
import quotes_runner as R  # noqa: E402
ok(R.drawn_quotes() == {str(100 + n) for n in STAY}, "the renderer knows which quotes are drawn, by quote")
src = (ROOT / "render" / "quotes_runner.py").read_text(encoding="utf-8")
ok('rows[i].get("quote_id") not in drawn' in src, "and leaves them out of its next batch")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
