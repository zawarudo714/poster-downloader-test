"""
Behaviour test: no key word set apart (owner 2026-12-12) and no plum or green
(owner 2026-12-16) on any quote poster (quote_engine/DECISIONS.md). Two halves:

Site (app/quotes.retire_unwanted, run by every import tick):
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

got = Q.retire_unwanted(db, proj, QD)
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
ok(Q.retire_unwanted(db, proj, QD)["queued"] == 0, "a second tick does nothing")
diag = D.check_quotes_no_highlight(db, D.Scope(db))
ok(diag.count == 0, f"Diagnostics green after ({diag.title})")

# re-rendered through a bulk request and STILL highlighted: named, never queued again
g = quote(7, HL)
(QD / "requests" / "bulk-done").mkdir(parents=True, exist_ok=True)
(QD / "requests" / "bulk-done" / f"{g}.newlook").write_text(g, encoding="utf-8")
ok(D.check_quotes_no_highlight(db, D.Scope(db)).count == 1, "Diagnostics names it before the tick")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == 0 and got["again"] == [(g, "highlight")] and not (bulk / f"{g}.newlook").exists(),
   f"came back highlighted: not queued again ({got})")
dropped = lambda pid: all(p.review_status == "unusable" for p in pics(pid)) and all(
    sp.pipeline_status == "unusable" for sp in db.query(M.SavedPoster).filter_by(source_url=f"quote:{pid}"))
ok(dropped(g), "and dropped from the approve page, both colours (2026-12-18: the engine found no other look)")
ok(Q.retire_unwanted(db, proj, QD)["again"] == [] and D.check_quotes_no_highlight(db, D.Scope(db)).count == 0,
   "a second tick: nothing waits, Diagnostics green")
ok(D.check_quotes_no_highlight in D.CHECKS, "that check is on the Diagnostics list")

# the time budget: nothing started past it, the rest next tick
h = quote(8, HL)
got = Q.retire_unwanted(db, proj, QD, budget_s=-1)
ok(got["queued"] == 0 and got.get("later") == 1 and all(p.is_current for p in pics(h)), f"over budget: left ({got})")
ok(Q.retire_unwanted(db, proj, QD)["queued"] == 1, "taken off on the next tick")

# the importer's tick (every 60 s on the server) does it
k = quote(9, HL)
(QD / "ready.csv").write_text("id,number,quote_id,version,finished,folder\nnone-0,999,1,1,x,none-0.v1\n",
                              encoding="utf-8")
got = Q.import_ready(db, base=QD)
ok((got.get("retired") or {}).get("queued") == 1 and all(not p.is_current for p in pics(k)),
   f"the import tick takes them off ({got.get('retired')})")

# ── plum and green (owner 2026-12-16) ────────────────────────────────────
from PIL import Image, ImageDraw  # noqa: E402
NEUTRAL = {"white": ("#f8f6f1", "#161514"), "black": ("#171513", "#ece6d8")}
INKS = {"plum": {"white": "#46223b", "black": "#a8749a"}, "green": {"white": "#26432b", "black": "#7fa077"},
        "teal": {"white": "#173f44", "black": "#6aa39e"}, "red": {"white": "#6e2219", "black": "#c0563f"}}


def coloured(n, ink, shows=True, paper=None, **kw):
    """A quote given `ink`; its previews print the credit in it (shows) or everything in the neutral ink."""
    pid = quote(n, PLAIN + [{"token": f"ink:{ink}", "part": "Second colour", "name": ink}], **kw)
    for c_, (bg, fg) in NEUTRAL.items():
        im = Image.new("RGB", (1200, 780), (paper or {}).get(c_, bg))
        d_ = ImageDraw.Draw(im)
        d_.rectangle((200, 200, 1000, 400), fill=fg)
        d_.rectangle((500, 600, 700, 620), fill=INKS[ink][c_] if shows else fg)
        im.save(QD / "ready" / f"{pid}.v1" / f"preview-{c_}.jpg", quality=88)
    return pid


cbulk = QD / "requests" / "bulk-colour"
plum, green = coloured(20, "plum"), coloured(21, "green")
unseen = coloured(22, "plum", shows=False)                      # given plum, prints nothing in it
tinted = coloured(23, "green", shows=False, paper={"black": "#243630"})   # a black paper that leans blue-green
teal, red = coloured(24, "teal"), coloured(25, "red")
sold = coloured(26, "plum", status="approved", upload="uploaded")
blind = coloured(27, "green")
for c_ in NEUTRAL:
    (QD / "ready" / f"{blind}.v1" / f"preview-{c_}.jpg").unlink()
(QD / "requests" / "bulk-done" / f"{plum}.20261213-000000.newlook").write_text(plum, encoding="utf-8")
for c_ in NEUTRAL:
    ok(Q.banned_ink(plum, 1, c_, QD) == "plum" and Q.banned_ink(green, 1, c_, QD) == "green",
       f"plum and green are seen on the {c_} poster")
ok(not any(Q.banned_ink(x, 1, c_, QD) for x in (unseen, tinted, teal, red) for c_ in NEUTRAL),
   "not found: a colour given but not printed, a tinted black paper, teal, red")
ok(D.check_quotes_no_highlight(db, D.Scope(db)).count == 3, "Diagnostics red: 3 in a banned colour (the one named above was dropped)")
kept_before = Q.retire_unwanted(db, proj, QD, dry=True)["kept_on_shop"]
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == got["colour"] == 3 and got["highlight"] == 0, f"plum, green and the one with no preview are taken off ({got})")
for pid in (plum, green, blind):
    ok((cbulk / f"{pid}.newlook").exists() and not (bulk / f"{pid}.newlook").exists()
       and all(p.review_status == "rerun" and not p.is_current for p in pics(pid)),
       f"{pid}: off the approve page, a request in bulk-colour (also when it went through bulk before)")
for pid in (unseen, tinted, teal, red, sold):
    ok(all(p.is_current for p in pics(pid)) and not (cbulk / f"{pid}.newlook").exists(), f"{pid}: left where it is")
ok(kept_before == 3, f"the plum one on the shop is counted as kept ({kept_before})")
(QD / "requests" / "bulk-colour-done").mkdir(parents=True, exist_ok=True)
back = coloured(28, "green")
(QD / "requests" / "bulk-colour-done" / f"{back}.20261216-000000.newlook").write_text(back, encoding="utf-8")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == 0 and (back, "colour") in got["again"] and dropped(back),
   f"came back green: dropped, never queued twice ({got})")

# ── the light red (owner 2026-12-16): salmon small text on black only; rust on black and deep red on white stay ──
INKS["salmon"] = {"white": "#6e2219", "black": "#d49885"}


def reddish(n, black, **kw):
    """A quote given ink:red whose black poster prints it in `black` (a key of INKS)."""
    pid = coloured(n, black, **kw)
    meta = QD / "ready" / f"{pid}.v1" / "meta.json"
    meta.write_text(meta.read_text(encoding="utf-8").replace(f"ink:{black}", "ink:red"), encoding="utf-8")
    return pid


rbulk = QD / "requests" / "bulk-red"
INKS["edges"] = {"white": "#c08a80", "black": "#c0563f"}     # deep red type on white softens to this at its edges
edges = reddish(35, "edges")


def drawn_by(pid, script):
    """Record the script face in the raw look, as every engine does: it tells the engines apart."""
    meta = QD / "ready" / f"{pid}.v1" / "meta.json"
    m = json.loads(meta.read_text(encoding="utf-8"))
    for r_ in m["manifest"].values():
        r_["look"] = json.dumps({"script": script})
    meta.write_text(json.dumps(m), encoding="utf-8")
    return pid


newred, oldred = drawn_by(reddish(36, "salmon"), "bailey"), drawn_by(reddish(37, "salmon"), "norican")
ok(Q.banned_ink(newred, 1, "black", QD) == "" and Q.banned_ink(oldred, 1, "black", QD) == "red",
   "the light red is looked for on the old engines' posters only (the new one's big rust type has soft edges)")
for pid in (newred, oldred):
    for p_ in pics(pid):
        p_.is_current = 0
db.commit()
pale, rust = reddish(30, "salmon"), reddish(31, "red")
paleshop = reddish(32, "salmon", status="approved", upload="uploaded")
palequeue = reddish(33, "salmon", status="approved", upload="pending")
ok(Q.banned_ink(pale, 1, "black", QD) == "red" and Q.banned_ink(pale, 1, "white", QD) == "",
   "the light red is seen on the black poster; the deep red on white is fine")
ok(not any(Q.banned_ink(x, 1, c_, QD) for x in (rust, edges) for c_ in NEUTRAL),
   "rust on black, and the soft edges of deep red on white, are not the light red")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == got["red"] == 2 and got["colour"] == 0, f"the two waiting light red ones are taken off ({got})")
for pid in (pale, palequeue):
    ok((rbulk / f"{pid}.newlook").exists() and all(p.review_status == "rerun" and not p.is_current for p in pics(pid)),
       f"{pid}: both colours off, a request in bulk-red")
for pid in (rust, edges, paleshop):
    ok(all(p.is_current for p in pics(pid)) and not (rbulk / f"{pid}.newlook").exists(), f"{pid}: left where it is")
(QD / "requests" / "bulk-red-done").mkdir(parents=True, exist_ok=True)
pback = reddish(34, "salmon")
(QD / "requests" / "bulk-red-done" / f"{pback}.20261216-000000.newlook").write_text(pback, encoding="utf-8")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == 0 and (pback, "red") in got["again"], f"came back light red: named, never queued twice ({got})")

# ── the two old script fonts (owner 2026-12-16: "fully gone") ──
sbulk = QD / "requests" / "bulk-signature"


def scripted(n, look, row=None, **kw):
    """A plain quote whose raw look is `look`; `row` = its batch row (speaker, date)."""
    pid = quote(n, PLAIN, **kw)
    (QD / "ready" / f"{pid}.v1" / "meta.json").write_text(json.dumps({"row": row or {}, "manifest": {
        c_: {"colourway": c_, "look_parts": json.dumps(PLAIN), "look": json.dumps(look)} for c_ in NEUTRAL}}), encoding="utf-8")
    return pid


OLD = "yesteryear"
DATE = {"dstyle": "script", "dscript": "norican", "rec": "D|HBQ"}
gone = [scripted(40, {"script": OLD, "cred": "sig", "layout": "center"}),
        scripted(41, {"script": "norican", "cred": "author", "layout": "signature"}),
        scripted(42, {"script": OLD, "treatment": "scriptword"}, status="approved", upload="pending"),
        scripted(43, {"layout": "stack", "st": DATE}, {"speaker": "Jane Eyre"}),
        scripted(44, {"layout": "stack", "st": DATE}, {"date": "1847"}),
        scripted(45, {"script": "thankfully", "layout": "sign", "nl": {"small": "norican"}})]
stays = [scripted(46, {"script": OLD, "cred": "author", "layout": "center", "treatment": "italic", "st": None}),
         scripted(47, {"script": "thankfully", "cred": "sig", "layout": "center"}),
         scripted(50, {"script": OLD, "layout": "stack", "st": DATE}),                            # nothing to say there
         scripted(51, {"layout": "stack", "st": dict(DATE, dstyle="italic")}, {"date": "1847"}),
         scripted(52, {"layout": "stack", "st": dict(DATE, rec="HBQ")}, {"date": "1847"}),
         scripted(53, {"layout": "center", "st": DATE}, {"date": "1847"}),
         scripted(54, {"layout": "stack", "st": dict(DATE, dscript="x")}, {"date": "1847"}),
         scripted(48, {"script": OLD, "cred": "sig"}, status="approved", upload="uploaded")]
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == got["signature"] == 6, f"every place an old script prints is found ({got})")
for pid in gone:
    ok((sbulk / f"{pid}.newlook").exists() and all(p.review_status == "rerun" and not p.is_current for p in pics(pid)),
       f"{pid}: old script: both colours off, a request in bulk-signature")
for pid in stays:
    ok(all(p.is_current for p in pics(pid)) and not (sbulk / f"{pid}.newlook").exists(),
       f"{pid}: stays (face recorded but not printed / a new signature / on the shop)")
(QD / "requests" / "bulk-signature-done").mkdir(parents=True, exist_ok=True)
sback = scripted(49, {"script": OLD, "cred": "sig"})
(QD / "requests" / "bulk-signature-done" / f"{sback}.20261216-000000.newlook").write_text(sback, encoding="utf-8")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == 0 and (sback, "signature") in got["again"], f"old poster came back: named, never queued twice ({got})")

# ── the first line in another font (owner 2026-12-17) ──
OPEN = PLAIN + [{"token": "lx:open", "part": "Long-quote design", "name": "o"}]
COLS = PLAIN + [{"token": "lx:cols", "part": "Long-quote design", "name": "c"}]
fbulk = QD / "requests" / "bulk-firstline"
fgone = [quote(60, OPEN), quote(61, OPEN, "approved", upload="pending")]
fstays = [quote(62, COLS), quote(63, OPEN, "approved", upload="uploaded")]
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == got["firstline"] == 2, f"a first line in another font is found ({got})")
for pid in fgone:
    ok((fbulk / f"{pid}.newlook").exists() and all(p.review_status == "rerun" and not p.is_current for p in pics(pid)),
       f"{pid}: first line: both colours off, a request in bulk-firstline")
for pid in fstays:
    ok(all(p.is_current for p in pics(pid)) and not (fbulk / f"{pid}.newlook").exists(),
       f"{pid}: stays (another long-quote design / on the shop)")
(QD / "requests" / "bulk-firstline-done").mkdir(parents=True, exist_ok=True)
fback = quote(64, OPEN)
(QD / "requests" / "bulk-firstline-done" / f"{fback}.20261217-000000.newlook").write_text(fback, encoding="utf-8")
got = Q.retire_unwanted(db, proj, QD)
ok(got["queued"] == 0 and (fback, "firstline") in got["again"] and dropped(fback),
   f"came back the same: dropped, never queued twice ({got})")

# ── the renderer ─────────────────────────────────────────────────────────
rows, hdr = R.with_avoid(["x"], {"x": {"id": "x", "quote": "q"}}, ["id", "quote"])
ok(rows[0]["avoid"] == "group:highlight; ink:plum; ink:green; lx:open" and "avoid" in hdr,
   "every engine CSV avoids group:highlight, plum, green and the other-font first line")
ok({t[4:] for t in R.ALWAYS_AVOID if t.startswith("ink:")} == set(Q.BANNED_INKS) - {"red"},
   "the renderer avoids the colours the site takes off (red: the engine itself never draws the light one)")
ok(not any(t.startswith(("group:script", "script:", "cred:")) for t in R.ALWAYS_AVOID), "signatures are allowed")
ok({(QD / a_, QD / b_) for a_, b_, _ in Q.RETIRE.values()} == set(R.BULKS.values()),
   "the renderer reads every folder the site writes")
R.batches = lambda: [Path("part-01"), Path("part-02")]
R.batch_rows = lambda path: ({k: {"id": k} for k in {"part-01": ["z-pop", "m-mid"], "part-02": ["a-low"]}[path.name]}, ["id"])
for d_ in (R.REQ, R.BULK):
    d_.mkdir(parents=True, exist_ok=True)
for name in ("a-low", "m-mid", "z-pop"):
    (R.BULK / f"{name}.newlook").write_text(name, encoding="utf-8")
(R.REQ / "own-1.newlook").write_text("own-1", encoding="utf-8")
held = [False]
R.held_back = lambda: held[0]
req, dest, why = R.next_request()
ok(req.name == "own-1.newlook" and dest == R.REQ / "done", "the owner's own request first")
(R.REQ / "own-1.newlook").unlink()
req, dest, why = R.next_request()
ok(req.stem == "z-pop" and dest == R.BULK_DONE, f"then the most popular bulk one, not by name ({req.stem})")
(R.BULK / "z-pop.newlook").unlink()
ok(R.next_request()[0].stem == "m-mid", "then the next most popular")
held[0] = True
ok(R.next_request() == (None, None, None), "bulk waits while new rendering is held (disk, unpushed files)")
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

# plum/green requests: the same line, by popularity across both folders; one new look answers every request
CB, CD = R.BULKS["colour"]
CB.mkdir(parents=True, exist_ok=True)
for f_ in list(R.BULK.glob("*.newlook")) + list(CB.glob("*.newlook")):
    f_.unlink()
(R.BULK / "m-mid.newlook").write_text("m-mid", encoding="utf-8")
(CB / "z-pop.newlook").write_text("z-pop", encoding="utf-8")
(CB / "a-low.newlook").write_text("a-low", encoding="utf-8")
ok(R.next_request()[0].stem == "z-pop", "the most popular first, whatever the reason")
R.do_requests({})
ok(R.load(R.STATUS, {}).get("why") == "colour" and any(CD.glob("z-pop.*.newlook")), "why = colour, done in bulk-colour-done/")
(R.REQ / "a-low.newlook").write_text("a-low", encoding="utf-8")
R.do_requests({})
ok(not (CB / "a-low.newlook").exists() and not any(CD.glob("a-low.*")) and (R.BULK / "m-mid.newlook").exists(),
   "sent back by the owner too: rendered once, the site's own request for it goes, others stay")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
