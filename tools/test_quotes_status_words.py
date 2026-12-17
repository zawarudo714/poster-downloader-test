"""
Behaviour test: what the screens say about the quote renderer and quote data
(v337, owner 2026-12-12: "things need to update visually no? inspect issues
like this and clean them").

  * Live status panel (_pulse_projects): the renderer's line carries the
    quote's TITLE, never the engine's raw id; it says which re-render it is
    (`why`: yours / plain); the quote project says how many quotes are being
    re-rendered (the same count as the approve page);
  * the renderer's status file: `why` is written while re-rendering and
    dropped once it does anything else;
  * Diagnostics external_ids_are_sound: a number shared by two PROJECTS is
    fine (travel's 1 and quote 1); two titles of one project sharing one is
    still an error (positive control);
  * Diagnostics generations_share_a_file: a quote re-render replacing its
    file is by design; two travel generations on one file is still found.

Run: python tools/test_quotes_status_words.py
"""
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_status_words_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "render"))

from app.db import init_db, SessionLocal  # noqa: E402
from app import models as M, pipeline as P, quotes as Q, diagnostics as D  # noqa: E402
from app.routes import admin as A  # noqa: E402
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
quotes = db.query(M.Project).filter_by(slug="quotes").one()
travel = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()


def title(proj, n, name):
    t = M.MasterTitle(title=name, external_id=n, status="complete", project_id=proj.id)
    db.add(t); db.flush()
    return t


def poster(t, variant, src):
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", variant=variant,
                       project_folder="q", original_save_date=date(2026, 12, 1), title_folder_path="x",
                       filename=f"{t.id}{variant}.jpg", source_url=src)
    db.add(sp); db.flush()
    return sp


def picture(sp, proj, path, status, current):
    db.add(M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path=path, filename="x",
                            is_current=current, review_status=status, attempt=1))
    db.flush()


# A quote being re-rendered (v1 sent back, no v2 yet), a quote waiting, and travel's title 1.
q1 = title(quotes, 1, "Nicholas Sparks – The Scariest Thing")
for v in "WB":
    picture(poster(q1, v, "quote:nicholas-sparks-the-scariest-thing-about-713e7"), quotes, f"q/1-{v}.jpg", "rerun", 0)
q2 = title(quotes, 2, "Einstein – Two Things")
for v in "WB":
    picture(poster(q2, v, "quote:einstein-two-things-a6c6d"), quotes, f"q/2-{v}.jpg", "pending", 1)
t1 = title(travel, 1, "Isla Holbox, Mexico")
db.commit()

# ── Live status panel ────────────────────────────────────────────────────
(Q.QUOTES_DIR).mkdir(parents=True, exist_ok=True)
(Q.QUOTES_DIR / "runner_status.json").write_text(json.dumps({
    "state": "re-rendering", "why": "plain", "current": "nicholas-sparks-the-scariest-thing-about-713e7",
    "done": 2173, "total": 9752}), encoding="utf-8")
pulse = A._pulse_projects(db, quotes, [])
r = pulse["renderer"]
ok(r["titles"] == ["1. Nicholas Sparks – The Scariest Thing"], f"the renderer line names the quote ({r['titles']})")
ok("current" not in r and "713e7" not in json.dumps(r), "the engine's raw id is not sent to the panel")
ok(r["why"] == "plain", "it says which re-render (plain = without the highlighted key word)")
qp = next(p for p in pulse["projects"] if p["slug"] == "quotes")
tp = next(p for p in pulse["projects"] if p["slug"] == "travel")
ok(qp["rerendering"] == 1 and qp["rerendering"] == Q.page_counts(db, quotes)["rerendering"],
   f"the quote project says 1 being re-rendered, the approve page's count ({qp['rerendering']})")
ok(tp["rerendering"] == 0, "travel has no such line")
ok(qp["to_approve"] == 1, "to approve still counts quotes (positive control)")

# ── the renderer's status file ───────────────────────────────────────────
for d_ in (R.OUT,):
    d_.mkdir(parents=True, exist_ok=True)
R.batches = lambda: []
R.status("re-rendering", current="x", why="yours")
ok(R.load(R.STATUS, {}).get("why") == "yours", "while re-rendering: why is written")
R.status("rendering", batch="part-01", current=["a"])
ok("why" not in R.load(R.STATUS, {}), "rendering new quotes: why is dropped (never a stale 'yours')")

# ── Diagnostics: numbers per project ─────────────────────────────────────
scope = D.Scope(db)
ok(D.check_external_ids_are_sound(db, scope).count == 0,
   "travel's title 1 and quote 1 are not a shared number (unique per project)")
title(quotes, 2, "A second quote numbered 2")
db.commit()
res = D.check_external_ids_are_sound(db, scope)
ok(res.count == 1 and res.findings[0].what == "title number 2",
   f"two quotes numbered 2 inside one project: still an error ({res.count})")
db.query(M.MasterTitle).filter_by(title="A second quote numbered 2").delete()
db.commit()

# ── Diagnostics: generations on one file ─────────────────────────────────
sp = db.query(M.SavedPoster).filter_by(master_title_id=q2.id, variant="W").one()
picture(sp, quotes, "q/2-W.jpg", "superseded", 0)                  # a quote re-render replaced its file
db.commit()
ok(D.check_generations_share_a_file(db, scope).count == 0, "a quote re-render replacing its file is by design")
tsp = poster(t1, None, "https://example.com/holbox")
picture(tsp, travel, "t/holbox.jpg", "rerun", 0)
picture(tsp, travel, "t/holbox.jpg", "pending", 1)
db.commit()
ok(D.check_generations_share_a_file(db, scope).count == 1, "two travel generations on one file: still found")

# ── Approve page start screen (v338): the renderer's line in his words ────
import shutil, subprocess  # noqa: E401,E402
src = (ROOT / "app/static/js/admin_review_images.js").read_text(encoding="utf-8")
start = src.index("  function showQuotesRunner(q) {")
fn = src[start:src.index("\n  }\n", start) + 4]
if shutil.which("node"):
    def approve_line(runner):
        js = ("const box = {innerHTML: ''}; const $ = () => box; const PD = {noun: 'poster'};\n"
              "const esc = (s) => String(s);\n" + fn +
              f"\nshowQuotesRunner({json.dumps({'runner': runner, 'rerendering': 1944, 'waiting_import': 0})});"
              "\nprocess.stdout.write(box.innerHTML);")
        return subprocess.run(["node", "-e", js], capture_output=True, text=True, encoding="utf-8").stdout
    line = approve_line({"state": "re-rendering", "why": "plain", "done": 2173, "total": 9752})
    ok("2,173 of 9,752 quotes rendered so far" in line, f"approve page: rendered says 'of the list' ({line[:120]})")
    ok("re-rendering, no highlight" in line, "approve page: says which re-render (plain)")
    ok("re-rendering, no plum or green" in approve_line({"state": "re-rendering", "why": "colour"}),
       "approve page: says which re-render (colour)")
    ok("re-rendering, no light red" in approve_line({"state": "re-rendering", "why": "red"}),
       "approve page: says which re-render (light red)")
    ok("re-rendering, new signature" in approve_line({"state": "re-rendering", "why": "signature"}),
       "approve page: says which re-render (signature)")
    ok("re-rendering, first line in the same font" in approve_line({"state": "re-rendering", "why": "firstline"}),
       "approve page: says which re-render (first line)")
    for f_ in ("pulse.js", "admin_quotes_pipeline.js"):
        ok("r.why === 'signature'" in (ROOT / "app/static/js" / f_).read_text(encoding="utf-8"), f"{f_} names the signature")
        ok("r.why === 'firstline'" in (ROOT / "app/static/js" / f_).read_text(encoding="utf-8"), f"{f_} names the first line")
        ok("light red" in (ROOT / "app/static/js" / f_).read_text(encoding="utf-8"), f"{f_} names the light red")
        ok("plum or green" in (ROOT / "app/static/js" / f_).read_text(encoding="utf-8"), f"{f_} names it too")
    ok("re-rendering one you sent back" in approve_line({"state": "re-rendering", "why": "yours"}),
       "approve page: says which re-render (yours)")
    ok("waiting for the engine" in approve_line({"state": "waiting-for-engine"}),
       "approve page: other states in his words, not the code's")
    ok("1,944 quote(s) being re-rendered" in line, "approve page: the re-render count")
else:
    ok(False, "node is needed for the approve page check")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
