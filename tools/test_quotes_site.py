"""
Behaviour test: the quote posters' site side (quote_engine/BUILD_PLAN.md Part 2,
2026-12-07), end to end against a hand-made renderer folder.

A temp data/quotes folder is built by hand the way render/quotes_runner.py
leaves it (ready.csv, ready/<id>.v<ver>/ with small JPG/PNG files and
meta.json). The Storage Box is the local fallback of storage_remote (no SFTP
host set), in a temp folder. Checked here:

  * the project is registered: processor 'prerendered', review gate on, no
    worker screens (has_sourcing False), travel untouched;
  * import: one title + W and B posters per quote, files at export.py's
    layout, previews in previews/, full-size files deleted from ready/,
    previews kept; a half-written last line waits; a quote with a missing
    file fails alone and imports on the next tick; a second tick is a no-op;
  * upload_seq for 3 quotes (Q1W Q2B Q3W ... Q2W Q3B ... Q1B);
  * approve page: queue in 'quotes' layout; approving the colour on screen
    approves BOTH and queues both; RE-RENDER writes requests/<id>.newlook
    and takes both out; the version 2 import replaces the files in the same
    folder and puts both back to pending; a 4th version re-render parks;
  * upload: title "<faa_title> #W", folded description, the claim order by
    upload_seq, the pair rule, the release guard (5 = held, 1 = off), and
    /upload/image/{id}?part=text;
  * Diagnostics: quote_pairs_are_whole green, then red on a sabotage;
  * safe() is export.py's safe() (when the engine folder is beside the repo).

Never talks to a marketplace or the server. Run from the repo root:

    python tools/test_quotes_site.py
"""
import csv
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_quotes_test_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PIL import Image

from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, quotes as Q, diagnostics as D
from app.routes import pipeline_admin as PA, pipeline_api as API

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
P.sync_projects(db)
db.commit()
proj = db.query(M.Project).filter_by(slug="quotes").one()
travel = db.query(M.Project).filter_by(slug="travel").one()
ok(proj.processor == "prerendered" and proj.has_review_gate == 1 and proj.images_per_title == 2,
   "quotes project registered: prerendered, review gate, 2 per title")
ok(proj.processor not in P.NODE_PROCESSORS and proj.processor != "gpt",
   "neither the node nor the GPT worker claims 'prerendered'")
ok(not P.project_has_sourcing(proj) and P.project_has_sourcing(travel),
   "worker screens hidden for quotes only")
ok(P.get_setting(db, "title_template", project=travel) == "{title}"
   and P.get_setting(db, "description_source", project=travel) == "template",
   "travel's own settings unchanged")


def diagnostics_reds():
    """Every check red (or raising) across all projects, by key."""
    out = {}
    for check in D.CHECKS:
        try:
            r_ = check(db, D.Scope(db, None))
        except Exception as e:                      # noqa: BLE001
            out[check.__name__] = f"raised {e}"
            continue
        if r_.severity == "error" and r_.count:
            out[r_.key] = r_.title
    return out


# What a fresh database already shows red (travel's style picture, for
# example), so only what the quote data ADDS is counted below.
BASELINE = diagnostics_reds()
boss = M.User(username="admin", password_hash="x", role="admin")
db.add(boss); db.flush()
acct = M.UploadAccount(name="Quotes shop", target_site="fineartamerica", email="e",
                       password_enc=P.encrypt_secret("pw"), is_enabled=1, daily_limit=100)
db.add(acct); db.flush()
db.add(M.AccountProject(account_id=acct.id, project_id=proj.id))
BOX = _TMP / "box"
P.set_setting(db, "storage_local_root", str(BOX), project=proj, by="t")
# The nightly earnings quiet window would close intake at night; off here.
P.set_setting(db, "earnings_quiet_from", "off", by="t")   # "" falls back to 22:00
db.commit()

QD = _TMP / "quotes"
(QD / "ready").mkdir(parents=True)
TITLES = {1: ("frank-zappa-so-many-books-c3064", "Frank Zappa – So Many Books"),
          2: ("albert-einstein-two-things-a6c6d", "Einstein – Two Things Are Infinite"),
          3: ("oscar-wilde-be-yourself-5ca3d", "Oscar Wilde: Be Yourself?"),
          4: ("mark-twain-the-secret-1b2c3", "Mark Twain – The Secret")}


def make_version(n, version, shade):
    """One ready folder as quotes_runner.harvest leaves it."""
    pid, title = TITLES[n]
    folder = QD / "ready" / f"{pid}.v{version}"
    folder.mkdir()
    for c in ("white", "black"):
        Image.new("RGB", (80, 120), (shade, shade, shade)).save(folder / f"{pid}-{c}.jpg")
        Image.new("RGBA", (80, 120), (0, 0, 0, 0)).save(folder / f"{pid}-{c}-text.png")
        Image.new("RGB", (40, 60), (shade, 0, 0)).save(folder / f"preview-{c}.jpg")
    meta = {"done": {"id": pid, "version": str(version)},
            "ledger": {"number": str(n), "id": pid, "quote_id": str(100 + n), "title": title},
            "row": {"id": pid, "faa_title": f"{title} Quote Poster", "quote": "q", "author": "a"},
            "manifest": {},
            "descriptions": {c: {"file": "", "id": pid, "colourway": c, "title": title,
                                 "description": f"“{title}” — {c} poster…"}
                             for c in ("white", "black")}}
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return folder


def write_ready(lines, partial=None):
    with open(QD / "ready.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["id", "number", "quote_id", "version", "finished", "folder"])
        for n, v in lines:
            w.writerow([TITLES[n][0], n, 100 + n, v, "2026-12-07T10:00:00", f"{TITLES[n][0]}.v{v}"])
        if partial:
            f.write(partial)                 # no newline: being written


# ── IMPORT ──────────────────────────────────────────────────────────────
for n in (1, 2, 3, 4):
    make_version(n, 1, 200)
broken = QD / "ready" / f"{TITLES[3][0]}.v1" / f"{TITLES[3][0]}-black-text.png"
held = broken.read_bytes(); broken.unlink()          # one push will fail
write_ready([(1, 1), (2, 1), (3, 1), (4, 1)], partial=f"{TITLES[1][0]},1,101,2,x,{TITLES[1][0]}.v2")
# No Storage Box for the quotes project (travel's sign-in is travel's own):
# nothing is pushed to a server folder the node cannot see.
P.set_setting(db, "storage_local_root", P.DEFAULTS["storage_local_root"], project=proj, by="t"); db.commit()
got = Q.import_ready(db, base=QD)
ok(got["imported"] == 0 and "Storage Box" in got.get("blocked", ""),
   "no Storage Box set for quotes: import refuses and says why")
# One Storage Box: quotes uses travel's sign-in when it has no host of its own; its own host wins.
import app.storage_remote as SR  # noqa: E402
_travel = db.query(M.Project).filter_by(slug=P.DEFAULT_PROJECT_SLUG).one()
P.set_setting(db, "storage_sftp_host", "box.example", project=_travel, by="t"); db.commit()
ok(SR._settings(db, proj)["host"] == "box.example" and Q.storage_problem(db, proj) == "",
   "quotes inherits travel's Storage Box sign-in (no password typed twice)")
P.set_setting(db, "storage_sftp_host", "own.example", project=proj, by="t"); db.commit()
ok(SR._settings(db, proj)["host"] == "own.example", "a project's own Storage Box host wins")
ok(SR._settings(db, _travel)["host"] == "box.example", "travel's own sign-in unchanged")
for _p in (_travel, proj):
    P.set_setting(db, "storage_sftp_host", "", project=_p, by="t")
db.commit()
P.set_setting(db, "storage_local_root", str(BOX), project=proj, by="t"); db.commit()
# TEST WRITE proves the project's OWN folder, not the box root every project shares (owner, 2026-12-08).
_folder = SR.project_folder(db, proj)
ok(_folder.endswith("/Quotes/processed/"), f"quotes' own folder from storage_layout ({_folder!r})")
_seen = []
_real_write = SR.write_bytes
SR.write_bytes = lambda db_, rel, data, *, project: (_seen.append(rel), _real_write(db_, rel, data, project=project))[1]
_okw, _msg = SR.check(db, proj)
SR.write_bytes = _real_write
ok(_okw and _seen == [_folder + ".pipeline_write_test"] and _folder in _msg
   and not (BOX / _seen[0]).exists(), f"TEST WRITE writes into that folder and removes the probe ({_seen}, {_msg})")
ok(Q.waiting_import(db, proj, QD) == 4, f"4 finished, none on the site: 4 wait ({Q.waiting_import(db, proj, QD)})")
got = Q.import_ready(db, base=QD)
ok(Q.waiting_import(db, proj, QD) == 1, "the one that failed to import still waits")
ok(got["imported"] == 3 and got["failed"] == 1, f"first tick: 3 imported, the broken one failed alone ({got})")
ok(db.query(M.ProcessedImage).filter(M.ProcessedImage.attempt == 2).count() == 0,
   "a half-written last ready.csv line is left for the next tick")
broken.write_bytes(held)
got = Q.import_ready(db, base=QD)
ok(got["imported"] == 1 and got["failed"] == 0, "the failed quote imports on the next tick")
got = Q.import_ready(db, base=QD)
ok(got["imported"] == 0, "a third tick changes nothing (idempotent)")
ok(Q.waiting_import(db, proj, QD) == 0, "everything imported: 0 wait, however many were ever finished (2026-12-10)")

t1 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=1).one()
ok(t1.title_folder_path == Q.safe("1. Frank Zappa – So Many Books"), "folder = safe('<N>. <title>')")
posters = {p.variant: p for p in db.query(M.SavedPoster).filter_by(master_title_id=t1.id)}
ok(sorted(posters) == ["B", "W"], "one White and one Black poster per quote")
pic_w = db.query(M.ProcessedImage).filter_by(saved_poster_id=posters["W"].id, is_current=1).one()
day = t1.original_save_date.isoformat()
want = f"fineartamerica/Quotes/processed/{day}/{t1.title_folder_path}/1-white.jpg"
ok(pic_w.storage_path == want, f"storage_path is export.py's layout: {pic_w.storage_path}")
ok(pic_w.master_path is None and pic_w.review_status == "pending" and pic_w.attempt == 1,
   "picture waits on Approve Artwork, no master (approval never rebuilds)")
for name in ("1-white.jpg", "1-black.jpg", "1-white-text.png", "1-black-text.png",
             "previews/1-white.jpg", "previews/1-black.jpg"):
    ok((BOX / Path(want).parent / name).is_file(), f"on the Storage Box: {name}")
f1 = QD / "ready" / f"{TITLES[1][0]}.v1"
ok(sorted(p.name for p in f1.iterdir()) == ["meta.json", "preview-black.jpg", "preview-white.jpg"],
   "full-size files deleted from ready/, previews kept")

seq = {(t.external_id, p.variant): p.upload_seq
       for p, t in db.query(M.SavedPoster, M.MasterTitle)
                     .join(M.MasterTitle).filter(M.MasterTitle.project_id == proj.id)}
ok(seq[(1, "W")] == 1 and seq[(2, "B")] == 2 and seq[(3, "W")] == 3
   and seq[(2, "W")] == 51 and seq[(3, "B")] == 52 and seq[(1, "B")] == 100,
   f"upload_seq: Q1W=1 Q2B=2 Q3W=3, Q2W=51 Q3B=52, Q1B=100")
ok(Q.upload_seq_for(50, "B") == 50 and Q.upload_seq_for(50, "W") == 99
   and Q.upload_seq_for(51, "W") == 101, "run edges: Q50B=50, Q50W=99, next run starts Q51W=101")
colours = [Q.upload_seq_for(n, v) for n in range(1, 101) for v in "WB"]
order = sorted(((Q.upload_seq_for(n, v), v) for n in range(1, 101) for v in "WB"))
ok(len(set(colours)) == 200 and all(a[1] != b[1] for a, b in zip(order, order[1:])),
   "two whole runs: every place used once and no two of one colour touch")

# ── APPROVE PAGE ────────────────────────────────────────────────────────
PA._project = lambda request, admin, db, explicit=None: proj
res = json.loads(PA.api_review_queue(None, start="", end="", status="pending", sort="saved",
                                     batch="", admin=boss, db=db).body)
ok(res["layout"] == "quotes" and [t["external_id"] for t in res["titles"]] == [1, 2, 3, 4],
   "queue: quotes layout, by number")
ok([i["variant"] for i in res["titles"][0]["images"]] == ["W", "B"], "each quote carries W then B")
dates = json.loads(PA.api_review_dates(None, admin=boss, db=db).body)
ok("quotes" in dates and "runner" in dates["quotes"], "start screen carries the renderer status")


def shown(n, v):
    t = next(t for t in res["titles"] if t["external_id"] == n)
    return next(i for i in t["images"] if i["variant"] == v)["processed_id"]


def decide(*items):
    return json.loads(PA.api_review_decide(None, {"decisions": list(items)}, admin=boss, db=db).body)


out = decide({"processed_id": shown(1, "W"), "action": "approve"},
             {"processed_id": shown(3, "W"), "action": "approve"})
ok(out["approved"] == 4, f"approving the colour on screen approves both ({out['approved']} posters)")
rows = db.query(M.UploadTracking).filter_by(project_id=proj.id).all()
ok(len(rows) == 4, "both colours of both quotes queued")
out = decide({"processed_id": shown(2, "B"), "action": "rerun"})
req = QD / "requests" / f"{TITLES[2][0]}.newlook"
ok(out["rerun"] == 1 and req.is_file() and req.read_text() == TITLES[2][0],
   "RE-RENDER writes requests/<poster id>.newlook (content = poster id)")
t2 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=2).one()
t2_pics = (db.query(M.ProcessedImage).join(M.SavedPoster)
             .filter(M.SavedPoster.master_title_id == t2.id).all())
ok(all(p.review_status == "rerun" and not p.is_current for p in t2_pics),
   "both colours out of the queue while re-rendering")

# version 2 arrives
old_bytes = (BOX / Path(want).parent.parent / t2.title_folder_path / "2-white.jpg").read_bytes()
make_version(2, 2, 40)
write_ready([(1, 1), (2, 1), (3, 1), (4, 1), (2, 2)])
ok(Q.waiting_import(db, proj, QD) == 1, "a finished re-render waits as 1")
got = Q.import_ready(db, base=QD)
ok(got["imported"] == 1, "version 2 imported")
new_bytes = (BOX / Path(want).parent.parent / t2.title_folder_path / "2-white.jpg").read_bytes()
ok(new_bytes != old_bytes, "version 2 REPLACED the file in the quote's own folder")
cur = (db.query(M.ProcessedImage).join(M.SavedPoster)
         .filter(M.SavedPoster.master_title_id == t2.id, M.ProcessedImage.is_current == 1).all())
ok(len(cur) == 2 and all(p.review_status == "pending" and p.attempt == 2 for p in cur),
   "both posters back to pending as version 2")

# ── DISLIKES: avoid per quote (owner 2026-12-08, v326) ─────────────────
pid2 = TITLES[2][0]
_eng = ROOT.parent / "quote_engine" / "FAA-engine" / "engine" / "avoid.py"
ok(_eng.is_file(), "the engine package with avoid.py is beside the repo (the fallback below uses it)")
(QD / "engine" / "engine").mkdir(parents=True, exist_ok=True)
for _f in ("avoid.py", "sigfonts.py"):
    shutil.copyfile(_eng.with_name(_f), QD / "engine" / "engine" / _f)
_path_before = list(sys.path)
_meta_p = QD / "ready" / f"{pid2}.v2" / "meta.json"
_meta = json.loads(_meta_p.read_text(encoding="utf-8"))
_meta["manifest"] = {   # white: recorded by the new engine; black: an older poster, raw look only
    "white": {"colourway": "white", "look_parts": json.dumps([
        {"token": "treatment:hero", "part": "Text style", "name": "Key word very large, the rest small"},
        {"token": "group:highlight", "part": "Key word", "name": "Highlighted or enlarged key word"}])},
    "black": {"colourway": "black", "look": json.dumps(
        {"layout": "center", "treatment": "roman", "tint": "key", "ink": "black", "frame": "none", "body": "caslon"})}}
_meta_p.write_text(json.dumps(_meta), encoding="utf-8")
v2_ids = [p.id for p in cur]
look = Q.look_parts(db, v2_ids, base=QD)
ok(Q._engine_avoid and sys.path == _path_before, "reading the engine's parts leaves the site's import path as it was")
toks = [x["token"] for x in look["parts"]]
ok(toks[:2] == ["treatment:hero", "group:highlight"], f"the poster's recorded parts come first ({toks})")
ok({"layout:center", "treatment:roman", "body:caslon"} <= set(toks) and "tint:key" not in toks,
   "an older poster's parts come from the engine's avoid.parts() (one ink: no colour-use part)")
ok(len(toks) == len(set(toks)) and look["avoided"] == [], "each part once; nothing avoided yet")
ok(look["keywords"] == [], "a quote with no labelled key word names none")
_meta["row"].update(quote="You've gotta dance like there's nobody watching,\nLove like you'll never be hurt",
                    emph="watching")
_meta_p.write_text(json.dumps(_meta), encoding="utf-8")
ok(Q.look_parts(db, v2_ids, base=QD)["keywords"] == ["watching"],
   "the key word the engine sets apart is named (v330: the owner could not find the row)")
ok(Q.key_words({"quote": "Love like you'll never be hurt", "emph": "hurt, Love"}) == ["hurt", "Love"]
   and Q.key_words({"quote": "a b c", "emph": "zebra"}) == []
   and Q.key_words({"quote": "nobody watching,", "emph": "watching."}) == ["watching"],
   "two words both named; a word not in the quote never (the engine picks its own then); punctuation ignored")
(QD / "avoid_menu.json").write_text(json.dumps([{"token": "group:highlight", "part": "Group", "name": "H"}]),
                                    encoding="utf-8")
api = PA.api_quotes_look(None, ids=",".join(map(str, v2_ids)), admin=boss, db=db)
ok(api["menu"][0]["token"] == "group:highlight" and api["parts"] == look["parts"],
   "the look API gives the parts, the list and the engine's menu")

# both colours sent (as the page does): the list is set once, "previous" stays the list before it
out = decide({"processed_id": v2_ids[0], "action": "rerun", "avoid": ["group:highlight", "Treatment:Hero", "bad token!"]},
             {"processed_id": v2_ids[1], "action": "rerun", "avoid": ["group:highlight", "Treatment:Hero", "bad token!"]})
store = json.loads((QD / "avoid.json").read_text(encoding="utf-8"))
ok(store[pid2] == {"tokens": ["group:highlight", "treatment:hero"], "previous": []},
   f"the list is kept, cleaned, with what it was before ({store.get(pid2)})")
ok((QD / "requests" / f"{pid2}.newlook").is_file(), "and the re-render was asked for")
Q.set_avoid("other-quote", ["tint:key"], QD)
Q.set_avoid("other-quote", None, QD)
ok(Q.avoid_of("other-quote", QD) == ["tint:key"], "a re-render with no list sent keeps the quote's list")
ok(Q.avoid_of(pid2, QD) == ["group:highlight", "treatment:hero"], "another quote's list is untouched")

# the engine found no look left: the old poster comes back, the list goes back.
# Its look is made plain first: a highlighted one would rightly be taken off again (no highlights, 2026-12-12;
# tools/test_quotes_no_highlight.py).
_meta["manifest"]["black"]["look"] = json.dumps(dict(json.loads(_meta["manifest"]["black"]["look"]), nohl=True))
_meta["manifest"]["white"]["look_parts"] = json.dumps(
    [{"token": "keyword:plain", "part": "Key word", "name": "No highlighted key word"}])
_meta_p.write_text(json.dumps(_meta), encoding="utf-8")
Q._look_seen.clear()
with open(QD / "rerender_failed.csv", "w", encoding="utf-8", newline="") as f:
    f.write("id,at,why\n" + f"{pid2},{datetime.now().isoformat(timespec='seconds')},failed: no look left\n")
got = Q.import_ready(db, base=QD)
db.expire_all()
back = db.query(M.ProcessedImage).filter(M.ProcessedImage.id.in_(v2_ids)).all()
ok(got.get("no_look_left") == 2 and all(p.is_current == 1 and p.review_status == "pending" for p in back),
   f"no look left: both colours of version 2 are back on the approve page ({got.get('no_look_left')})")
ok(Q.avoid_of(pid2, QD) == [], "and the ticks of that re-render are taken off")
ok(Q.apply_rerender_failures(db, proj, QD) == 0, "a failure line is applied once")
ok([r["number"] for r in Q.page_counts(db, proj)["no_look_left"]] == [2],
   "the approve page is told which quote had no look left")

# no re-render limit (owner 2026-12-08): quote 4 already at version 4 still
# asks the renderer for a new look, and nothing parks
t4 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=4).one()
for p in (db.query(M.ProcessedImage).join(M.SavedPoster)
            .filter(M.SavedPoster.master_title_id == t4.id)):
    p.attempt = 4
db.commit()
out = decide({"processed_id": shown(4, "W"), "action": "rerun"})
ok(out["parked"] == 0 and out["rerun"] == 1
   and (QD / "requests" / f"{TITLES[4][0]}.newlook").exists(),
   "a quote re-rendered 3 times still gets a new look (no limit)")

# ── UPLOAD ──────────────────────────────────────────────────────────────
# With three quotes the real spacing (20 posters between a quote's two colours) lets only three posters go; the
# order is tested with a spacing of 1 here and with the real one in test_quote_pairs_apart.py.
Q.PAIR_GAP = 1
v2 = {p.saved_poster_id: p.id for p in cur}
w2 = next(pid for spid, pid in v2.items()
          if db.query(M.SavedPoster).get(spid).variant == "W")
# PAIR RULE: only one colour approved (as between two saved decisions).
db.query(M.ProcessedImage).filter_by(id=w2).update({"review_status": "approved"})
P.ensure_upload_rows(db, poster=db.query(M.SavedPoster).get(
    db.query(M.ProcessedImage).get(w2).saved_poster_id), title=t2, project=proj)
db.commit()
ok(P.quotes_waiting_to_release(db, acct.id, proj) == 2, "a half-approved quote does not count as waiting")
P.set_setting(db, "quotes_min_release", 1, project=proj, by="t"); db.commit()
got = P.claim_upload_batch(db, node="n"); db.rollback()
ok(len(got["items"]) == 2 and all("2-white" not in i["storage_path"] for i in got["items"]),
   "pair rule: the lone approved colour is not claimed")
db.query(M.ProcessedImage).filter_by(id=w2).update({"review_status": "pending"}); db.commit()
decide({"processed_id": w2, "action": "approve"})
ok(P.quotes_waiting_to_release(db, acct.id, proj) == 3, "3 whole quotes waiting")
ok(P.quotes_waiting_by_colours(db, acct.id, proj) == {"both": 3, "one": 0}, "all 3 with both colours waiting")
_up = (db.query(M.UploadTracking).filter_by(account_id=acct.id, project_id=proj.id, status="pending")
         .join(M.ProcessedImage, M.UploadTracking.processed_image_id == M.ProcessedImage.id)
         .filter(M.ProcessedImage.is_current == 1, M.ProcessedImage.review_status == "approved").first())
_up.status = "uploading"; db.flush()
ok(P.quotes_waiting_by_colours(db, acct.id, proj) == {"both": 2, "one": 1}
   and P.quotes_waiting_to_release(db, acct.id, proj) == 3,
   f"one colour uploading: 2 whole + 1 half, the release guard's number unchanged "
   f"({P.quotes_waiting_by_colours(db, acct.id, proj)})")
_up.status = "pending"; db.flush()

P.set_setting(db, "quotes_min_release", 5, project=proj, by="t"); db.commit()
got = P.claim_upload_batch(db, node="n"); db.rollback()
ok(not got["items"], "release guard: 3 quotes < 5, nothing is released")
P.set_setting(db, "quotes_min_release", 3, project=proj, by="t"); db.commit()
got = P.claim_upload_batch(db, node="n"); db.commit()
names = [Path(i["storage_path"]).name for i in got["items"]]
# Quote 4 is not approved, so upload_seq alone would put 3-white then 2-white side by side (the gap the owner
# was told about, 2026-12-08); the claim re-picks so colours always take turns. And never one quote's two
# colours side by side (owner, 2026-12-08): 3-white, 3-black was this test's own expected order until v324.
ok(names == ["1-white.jpg", "2-black.jpg", "3-white.jpg", "1-black.jpg", "2-white.jpg", "3-black.jpg"],
   f"claim order: upload_seq, colours taking turns, no quote's colours touching: {names}")
ok(all(a.split("-")[1] != b.split("-")[1] for a, b in zip(names, names[1:])), "no two of one colour touch")
from types import SimpleNamespace as _NS  # noqa: E402
_fake = [(None, _NS(master_title_id=-1 - k, variant=v), None, None)
         for k, v in enumerate(("W", "W", "W", "B", "B"))]
_got = [r[1].variant for r in Q.alternate_colours(db, _fake, acct.id, proj)]
ok(_got[:4] == ["W", "B", "W", "B"] or _got[:4] == ["B", "W", "B", "W"],
   f"with a run of one colour waiting, the other colour is picked between them: {_got}")
ok(got["pair_gap"] == 1 and isinstance(got["recent"], list), "the spacing is sent to the node with its batch")
item = got["items"][0]
ok(item["remote_title"] == "Frank Zappa - So Many Books Quote Poster #W",
   f"title is faa_title + ' #W': {item['remote_title']!r}")
ok(got["items"][1]["remote_title"].endswith(" #B"), "the Black one ends ' #B'")
ok(item["description"] == '"Frank Zappa - So Many Books" - white poster...',
   f"description is the engine's, folded: {item['description']!r}")
ok(item["keywords"] == ", quote, words, typography, text, minimal", "keywords appended")
ok(got["account"]["project_slug"] == "quotes", "claim reply still carries account.project_slug")
long_title = M.MasterTitle(title="x", marketplace_title="Word " * 40, project_id=proj.id)
sp_long = M.SavedPoster(variant="B", filename="f", times_listed=0)
rt = P.render_remote_title(db, long_title, sp_long, 1, project=proj)
ok(len(rt) <= 100 and rt.endswith(" #B"), f"a 200-character title keeps ' #B' inside 100 ({len(rt)})")

node = M.WorkerNode(name="n", token_hash="x", capabilities="process,upload")
db.add(node); db.flush()
# Never the real S: drive: it holds real quote files with these same names since 2026-12-08, and the route then
# served the real file instead of this test's (the test went red on this PC).
P.set_setting(db, "storage_root", str(_TMP / "no-mount"), project=proj, by="t"); db.commit()
resp = API.download_processed(item["tracking_id"], part="text", node=node, db=db)
ok(resp.media_type == "image/png" and resp.body[:4] == b"\x89PNG",
   "/upload/image/{id}?part=text returns the -text.png from the Storage Box")

# ── ENGINE PACKAGE CHANGES: listing.csv, brand paragraph, takedown.csv ───
import csv as _csv  # noqa: E402
with open(QD / "listing.csv", "w", encoding="utf-8", newline="") as f:
    _w = _csv.writer(f)
    _w.writerow(["number", "quote_id", "id", "colourway", "title", "description", "brand_line"])
    _w.writerow([2, 102, TITLES[2][0], "white", "Albert Einstein Quote - New Title", "Line one.\n\nLine two.",
                 "Part of the {brand} collection."])
Q.import_ready(db, base=QD)
t2 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=2).one()
p2w = db.query(M.SavedPoster).filter_by(master_title_id=t2.id, variant="W").one()
ok(t2.marketplace_title == "Albert Einstein Quote - New Title", "listing.csv retitles a finished quote")
ok(p2w.description == "Line one.\n\nLine two.", "listing.csv replaces the description, blank line kept")
ok(P.render_description(db, t2, project=proj, poster=p2w) == "Line one.\n\nLine two.",
   "no brand name set: the description alone")
P.set_setting(db, "quotes_brand", "Quiet Words", project=proj, by="t"); db.commit()
ok(P.render_description(db, t2, project=proj, poster=p2w)
   == "Line one.\n\nLine two.\n\nPart of the Quiet Words collection.",
   "brand name set: the brand paragraph under a blank line")
ok(P.render_remote_title(db, t2, p2w, 0, project=proj).startswith("Albert Einstein Quote - New Title"),
   "the upload title uses the new shop title")
p2w.description = "edited"; db.commit()
Q.import_ready(db, base=QD)
ok(p2w.description == "edited", "an unchanged listing.csv is not applied again")
P.set_setting(db, "quotes_brand", "", project=proj, by="t"); db.commit()
t4 = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=4).one()
p4 = db.query(M.SavedPoster).filter_by(master_title_id=t4.id).all()
with open(QD / "takedown.csv", "w", encoding="utf-8", newline="") as f:
    _w = _csv.writer(f)
    _w.writerow(["quote_id", "number", "why", "package"])
    _w.writerow([104, 4, "near-duplicate (test)", "x"])
    _w.writerow([999, "", "never rendered here (test)", "x"])
got = Q.import_ready(db, base=QD)
db.expire_all()
ok(all(p.pipeline_status == "unusable" for p in p4), f"takedown.csv drops both colours of quote 4 ({got.get('catalogue')})")
ok(all(t.status != "pending" for p in p4 for t in db.query(M.UploadTracking).filter_by(saved_poster_id=p.id)),
   "its queued uploads are skipped, never sent")
ok(db.query(M.ProcessedImage).filter(M.ProcessedImage.saved_poster_id.in_([p.id for p in p4]),
                                     M.ProcessedImage.is_current == 1,
                                     M.ProcessedImage.review_status != "unusable").count() == 0,
   "it leaves Approve Artwork")

# ── DIAGNOSTICS ─────────────────────────────────────────────────────────
scope = D.Scope(db, proj.id)
r = D.check_quote_pairs_are_whole(db, scope)
ok(r.severity == "ok" and r.count == 0, f"quote_pairs_are_whole green: {r.title}")
sp = db.query(M.SavedPoster).filter_by(variant="W", upload_seq=1).one()
sp.upload_seq = 2; db.flush()
r = D.check_quote_pairs_are_whole(db, scope)
ok(r.severity == "error" and r.count == 1, "sabotage (wrong queue place): red")
sp.upload_seq = 1; db.flush()
pic = db.query(M.ProcessedImage).filter_by(saved_poster_id=sp.id, is_current=1).one()
was = pic.review_status; pic.review_status = "pending"; db.flush()
r = D.check_quote_pairs_are_whole(db, scope)
ok(r.severity == "error", "sabotage (colours disagree): red")
pic.review_status = was; db.flush()
r = D.check_quote_pairs_are_whole(db, scope)
ok(r.severity == "ok", "restored: green again")
# The renderer check (2026-12-10: it stood still for 12 hours and every screen said "rendering").
_st, _was_dir = QD / "runner_status.json", Q.QUOTES_DIR
_was_st = _st.read_bytes() if _st.exists() else None
Q.QUOTES_DIR = QD
_st.write_text('{"state": "rendering", "given_up": []}', encoding="utf-8")
r = D.check_quote_renderer_moves(db, scope)
ok(r.severity == "ok" and r.count == 0, f"quote_renderer_moves green on a fresh report: {r.title}")
os.utime(_st, (_st.stat().st_mtime - 2 * 3600,) * 2)
r = D.check_quote_renderer_moves(db, scope)
ok(r.severity == "error" and "2.0 hours" in str(r.findings), f"a 2-hour-old report: red ({r.title})")
_st.write_text('{"state": "rendering", "given_up": ["a-1", "b-2"]}', encoding="utf-8")
r = D.check_quote_renderer_moves(db, scope)
ok(r.severity == "warn" and r.count == 2, f"given-up quotes are named: {r.title}")
_st.unlink()
ok(D.check_quote_renderer_moves(db, scope).skipped, "a site that never had the renderer: does not apply")
if _was_st is not None:
    _st.write_bytes(_was_st)
Q.QUOTES_DIR = _was_dir
# worker_agent_current: this test's fake node has no agent version.
reds = [f"{k}: {v}" for k, v in diagnostics_reds().items()
        if k not in BASELINE and k != "worker_agent_current"]
print("     Diagnostics red on quote data (beyond a fresh database):", reds or "none")
ok(not reds, "no Diagnostics check goes red on correct quote data")

# ── safe() is export.py's ──────────────────────────────────────────────
exp = ROOT.parent / "quote_engine" / "FAA-engine" / "export.py"
if exp.is_file():
    import importlib.util
    spec = importlib.util.spec_from_file_location("faa_export", exp)
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    names_ = [f"{n}. {t}" for n, (_i, t) in TITLES.items()] + [
        "7. " + "A very long quote title " * 6, '9. What? "No": a/b\\c*d', "10. Ends with dot."]
    ok(all(mod.safe(x) == Q.safe(x) for x in names_), "safe() matches export.py on every sample")
else:
    print("SKIP safe() comparison: ../quote_engine/FAA-engine/export.py not found")

db.close()
shutil.rmtree(_TMP, ignore_errors=True)
print("ALL PASS")
