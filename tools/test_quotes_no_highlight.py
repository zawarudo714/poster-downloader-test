"""
Behaviour test: no key word set apart on any quote poster (owner 2026-12-12,
quote_engine/DECISIONS.md). Two halves:

Site (app/quotes.retire_highlighted, run by every import tick):
  * a quote whose poster sets a key word apart and waits for approval: both
    colours off the approve page ('rerun', not current) and a bulk request;
  * one approved and waiting for upload: off the upload queue too;
  * a plain one, and one with nothing to read, stay where they are;
  * a quote with a colour on the shop or uploading stays (the shop keeps it);
  * a second tick does nothing; a quote re-rendered this way that came back
    highlighted is never queued again (no loop) and Diagnostics names it;
  * the time budget leaves the rest for the next tick;
  * Diagnostics quotes_no_highlight: red while any wait, green after.

Renderer (render/quotes_runner.py):
  * every quote's engine CSV avoids group:highlight;
  * the owner's own requests go first; bulk ones follow in the batches' order
    (popularity), not by name; held back with new rendering (disk, unpushed);
    a done bulk request goes to requests/bulk-done/.

Run: python tools/test_quotes_no_highlight.py
"""
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_nohl_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "render"))

from app.db import init_db, SessionLocal  # noqa: E402
from app import models as M, pipeline as P, quotes as Q, diagnostics as D  # noqa: E402
import quotes_runner as R  # noqa: E402

FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


init_db()
from app.schema_migrations import migrate_schema; migrate_schema()  # noqa: E402,E702
db = SessionLocal()
P.sync_projects(db)
db.commit()
proj = db.query(M.Project).filter_by(slug="quotes").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()
acc = M.UploadAccount(name="one", email="a@x", password_enc="x", daily_limit=100, is_enabled=1)
db.add(acc); db.flush()
db.add(M.AccountProject(account_id=acc.id, project_id=proj.id))
db.commit()
QD = _TMP / "quotes"
HL = [{"token": "treatment:hero", "part": "Text style", "name": "h"},
      {"token": "group:highlight", "part": "Key word", "name": "k"}]
PLAIN = [{"token": "keyword:plain", "part": "Key word", "name": "p"}]


def quote(n, parts, status="pending", upload=None):
    """Quote n with W and B, current picture `status`, meta.json look parts `parts` (None = no meta.json)."""
    pid = f"q-{n}"
    t = M.MasterTitle(title=f"Quote {n}", external_id=n, status="complete", project_id=proj.id)
    db.add(t); db.flush()
    folder = QD / "ready" / f"{pid}.v1"
    folder.mkdir(parents=True, exist_ok=True)
    if parts is not None:
        (folder / "meta.json").write_text(json.dumps({"manifest": {
            c: {"colourway": c, "look_parts": json.dumps(parts)} for c in ("white", "black")}}), encoding="utf-8")
    for v in "WB":
        sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", variant=v,
                           project_folder="q", original_save_date=date(2026, 12, 1), title_folder_path="x",
                           filename=f"{n}{v}.jpg", source_url=f"quote:{pid}", upload_seq=n * 2 + (v == "B"))
        db.add(sp); db.flush()
        pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="x", filename="x",
                              is_current=1, review_status=status, attempt=1, script_version="engine v1")
        db.add(pi); db.flush()
        if upload:
            db.add(M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id, account_id=acc.id,
                                    project_id=proj.id, status=upload if v == "W" else "pending",
                                    remote_title="x"))
    db.commit()
    return pid


def pics(pid):
    db.expire_all()
    return (db.query(M.ProcessedImage).join(M.SavedPoster, M.SavedPoster.id == M.ProcessedImage.saved_poster_id)
              .filter(M.SavedPoster.source_url == f"quote:{pid}").all())


bulk = QD / "requests" / "bulk"
a = quote(1, HL)                                     # waits for approval, highlighted
b = quote(2, PLAIN)                                  # plain
c = quote(3, HL, "approved", upload="uploaded")      # one colour on the shop
d = quote(4, HL, "approved", upload="pending")       # approved, both waiting for upload
e = quote(5, None)                                   # nothing to read
f = quote(6, HL, "approved", upload="uploading")     # being uploaded now
ok(Q.is_highlighted(a, 1, "white", QD) is True and Q.is_highlighted(b, 1, "black", QD) is False
   and Q.is_highlighted(e, 1, "white", QD) is None, "highlighted / plain / unknown read from the look parts")
ok([q[0] for q in P.quotes_queue(db, acc.id, proj)] != [], "positive control: quote 4 is in the upload queue")
diag = D.check_quotes_no_highlight(db, D.Scope(db))
ok(diag.count == 2, f"Diagnostics red before: 2 quotes wait highlighted ({diag.count}: {diag.title})")

got = Q.retire_highlighted(db, proj, QD)
ok(got["queued"] == 2 and got["kept_on_shop"] == 2 and got["again"] == [], f"2 taken off, 2 kept for the shop ({got})")
for pid in (a, d):
    ok(all(p.review_status == "rerun" and not p.is_current for p in pics(pid)),
       f"{pid}: both colours off ('rerun', not current)")
    ok((bulk / f"{pid}.newlook").read_text(encoding="utf-8") == pid, f"{pid}: a bulk re-render request")
for pid in (b, e, c, f):
    ok(all(p.is_current and p.review_status in ("pending", "approved") for p in pics(pid)),
       f"{pid}: left where it is")
    ok(not (bulk / f"{pid}.newlook").exists(), f"{pid}: no request")
ok(all(q[0] != db.query(M.MasterTitle).filter_by(external_id=4).one().id for q in P.quotes_queue(db, acc.id, proj)),
   "quote 4 is off the upload queue")
ok(Q.retire_highlighted(db, proj, QD)["queued"] == 0, "a second tick does nothing")
diag = D.check_quotes_no_highlight(db, D.Scope(db))
ok(diag.count == 0, f"Diagnostics green after ({diag.title})")

# re-rendered through a bulk request and STILL highlighted: named, never queued again
g = quote(7, HL)
(QD / "requests" / "bulk-done").mkdir(parents=True, exist_ok=True)
(QD / "requests" / "bulk-done" / f"{g}.newlook").write_text(g, encoding="utf-8")
got = Q.retire_highlighted(db, proj, QD)
ok(got["queued"] == 0 and got["again"] == [g] and not (bulk / f"{g}.newlook").exists()
   and all(p.is_current for p in pics(g)), f"came back highlighted: not queued again ({got})")
ok(D.check_quotes_no_highlight(db, D.Scope(db)).count == 1, "and Diagnostics names it")
ok(D.check_quotes_no_highlight in D.CHECKS, "that check is on the Diagnostics list")

# the time budget: nothing started past it, the rest next tick
h = quote(8, HL)
got = Q.retire_highlighted(db, proj, QD, budget_s=-1)
ok(got["queued"] == 0 and got.get("later") == 1 and all(p.is_current for p in pics(h)), f"over budget: left ({got})")
ok(Q.retire_highlighted(db, proj, QD)["queued"] == 1, "taken off on the next tick")

# the importer's tick (every 60 s on the server) does it
k = quote(9, HL)
(QD / "ready.csv").write_text("id,number,quote_id,version,finished,folder\nnone-0,999,1,1,x,none-0.v1\n",
                              encoding="utf-8")
got = Q.import_ready(db, base=QD)
ok((got.get("no_highlight") or {}).get("queued") == 1 and all(not p.is_current for p in pics(k)),
   f"the import tick takes them off ({got.get('no_highlight')})")

# ── the renderer ─────────────────────────────────────────────────────────
rows, hdr = R.with_avoid(["x"], {"x": {"id": "x", "quote": "q"}}, ["id", "quote"])
ok(rows[0]["avoid"] == "group:highlight" and "avoid" in hdr, "every engine CSV avoids group:highlight")
R.batches = lambda: [Path("part-01"), Path("part-02")]
R.batch_rows = lambda path: ({k: {"id": k} for k in {"part-01": ["z-pop", "m-mid"], "part-02": ["a-low"]}[path.name]}, ["id"])
for d_ in (R.REQ, R.BULK):
    d_.mkdir(parents=True, exist_ok=True)
for name in ("a-low", "m-mid", "z-pop"):
    (R.BULK / f"{name}.newlook").write_text(name, encoding="utf-8")
(R.REQ / "own-1.newlook").write_text("own-1", encoding="utf-8")
held = [False]
R.held_back = lambda: held[0]
req, dest = R.next_request()
ok(req.name == "own-1.newlook" and dest == R.REQ / "done", "the owner's own request first")
(R.REQ / "own-1.newlook").unlink()
req, dest = R.next_request()
ok(req.stem == "z-pop" and dest == R.BULK_DONE, f"then the most popular bulk one, not by name ({req.stem})")
(R.BULK / "z-pop.newlook").unlink()
ok(R.next_request()[0].stem == "m-mid", "then the next most popular")
held[0] = True
ok(R.next_request() == (None, None), "bulk waits while new rendering is held (disk, unpushed files)")
(R.REQ / "own-2.newlook").write_text("own-2", encoding="utf-8")
ok(R.next_request()[0].stem == "own-2", "the owner's own request still goes while held")
(R.REQ / "own-2.newlook").unlink()
held[0] = False
R.OUT.mkdir(parents=True, exist_ok=True)
R.engine = lambda *a_, **k: 0
R.harvest = lambda *a_, **k: None
R.do_requests({})
ok(len(list(R.BULK_DONE.glob("m-mid.*.newlook"))) == 1 and not (R.BULK / "m-mid.newlook").exists(),
   "a done bulk request goes to requests/bulk-done/")
ok(R.load(R.STATUS, {}).get("why") == "plain", "the status says it is a re-render without the highlight")
(R.REQ / "own-3.newlook").write_text("z-pop", encoding="utf-8")
R.do_requests({})
ok(R.load(R.STATUS, {}).get("why") == "yours", "and for the owner's own: one he sent back")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
