"""
Behaviour test: a quote's description names a second colour only when the
poster prints it (owner 2026-12-17: "the author's name in plum" on an
all-black poster). app/quotes.fix_colour_words, run by every import tick:
  * colour named, not on the preview: the words go, the sentence still reads;
  * colour printed, no preview, on the shop, uploading: untouched;
  * every engine colour word is known, on white and on black paper;
  * the import tick itself runs it, and a second tick changes nothing.

Run: python tools/test_quotes_descriptions.py
"""
import ast
import json
import os
import sys
import tempfile
from datetime import date
from pathlib import Path

_TMP = Path(tempfile.mkdtemp(prefix="pd_words_"))
os.environ["WORKSPACE_DIR"] = str(_TMP / "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + str(_TMP / "t.db").replace("\\", "/")
os.environ["QUOTES_DIR"] = str(_TMP / "quotes")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db import init_db, SessionLocal  # noqa: E402
from app import models as M, pipeline as P, quotes as Q  # noqa: E402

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
from PIL import Image, ImageDraw  # noqa: E402

INK = {"red": ((110, 34, 25), (192, 86, 63)), "blue": ((28, 49, 92), (130, 160, 200)),
       "green": ((35, 75, 45), (140, 180, 140)), "ochre": ((130, 84, 20), (214, 165, 70)),
       "plum": ((95, 35, 80), (200, 140, 185)), "teal": ((20, 80, 85), (110, 185, 185))}
PAPER = {"white": (238, 236, 230), "black": (26, 25, 24)}
TEXT = {"white": (20, 20, 20), "black": (236, 232, 218)}
n_ = [0]


def poster(words, ink=None, variant="W", upload=None, preview=True):
    """One poster with description `words`; its preview prints a credit in `ink` (None = the text colour)."""
    n_[0] += 1
    n, pid, col = n_[0], f"q-{n_[0]}", {"W": "white", "B": "black"}[variant]
    t = M.MasterTitle(title=f"Quote {n}", external_id=n, status="complete", project_id=proj.id)
    db.add(t); db.flush()
    folder = QD / "ready" / f"{pid}.v1"
    folder.mkdir(parents=True, exist_ok=True)
    if preview:
        im = Image.new("RGB", (1200, 1500), PAPER[col])
        d = ImageDraw.Draw(im)
        for y in range(300, 900, 100):
            d.rectangle((200, y, 1000, y + 40), fill=TEXT[col])
        d.rectangle((450, 1200, 750, 1230), fill=INK[ink][variant == "B"] if ink else TEXT[col])
        im.save(folder / f"preview-{col}.jpg", quality=85)
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", variant=variant, project_folder="q",
                       original_save_date=date(2026, 12, 1), title_folder_path="x", filename=f"{n}.jpg",
                       source_url=f"quote:{pid}", upload_seq=n, description=words)
    db.add(sp); db.flush()
    pi = M.ProcessedImage(saved_poster_id=sp.id, project_id=proj.id, storage_path="x", filename="x", is_current=1,
                          review_status="pending", attempt=1, script_version="engine v1")
    db.add(pi); db.flush()
    if upload:
        db.add(M.UploadTracking(saved_poster_id=sp.id, processed_image_id=pi.id, account_id=acc.id,
                                project_id=proj.id, status=upload, remote_title="x"))
    db.commit()
    return sp.id


def words(i):
    db.expire_all()
    return db.get(M.SavedPoster, i).description


A = 'From X (1813): "It is a truth."\n\nA black and white typographic design, with '
Z = "\n\nThis artwork is part of the collection: the author's name in plum."
gone = [(poster(A + "the author's name in plum and italic type." + Z), A + "italic type." + Z),
        (poster(A + "the author's name in navy blue, small capitals and a thin ruled border." + Z),
         A + "small capitals and a thin ruled border." + Z),
        (poster(A + "the character and author names in gold." + Z, variant="B"), A[:-7] + "." + Z),
        (poster(A + "the author's name in mauve and italic type." + Z, variant="B", upload="pending"), A + "italic type." + Z)]
same = {"printed on white": poster(A + "the author's name in plum and italic type.", "plum"),
        "printed on black": poster(A + "the author's name in gold and italic type.", "ochre", "B"),
        "no preview to look at": poster(A + "the author's name in plum.", preview=False),
        "on the shop": poster(A + "the author's name in plum.", upload="uploaded"),
        "uploading": poster(A + "the author's name in plum.", upload="uploading"),
        "names no colour": poster(A + "italic type.")}
before = {k: words(i) for k, i in same.items()}
got = Q.fix_colour_words(db, proj, QD)
ok(got == len(gone), f"only the false ones are changed ({got})")
for i, want in gone:
    ok(words(i) == want, f"reads: {words(i)[34:120]!r}")
for k, i in same.items():
    ok(words(i) == before[k], f"untouched: {k}")
ok(Q.fix_colour_words(db, proj, QD) == 0, "a second tick changes nothing")

src = (ROOT.parent / "quote_engine/FAA-engine/engine/describe.py").read_text(encoding="utf-8")
accent = next(ast.literal_eval(x.value) for x in ast.parse(src).body
              if isinstance(x, ast.Assign) and getattr(x.targets[0], "id", "") == "ACCENT")
ok(accent == Q._COLOUR_WORDS, "the engine's colour words are the ones looked for")
for ink, names in accent.items():
    for v, name in zip("WB", names):
        a, b = (poster(A + f"the author's name in {name} and italic type.", x, v) for x in (ink, None))
        Q.fix_colour_words(db, proj, QD)
        ok(name in words(a) and name not in words(b), f"{name}: kept when printed, gone when not")

late = poster(A + "the author's name in plum and italic type.")
(QD / "ready.csv").write_text("id,number,quote_id,version,finished,folder\nq-1,1,1,1,x,q-1.v1\n", encoding="utf-8")
got = Q.import_ready(db, base=QD)
ok(got.get("colour_words") == 1 and "plum" not in words(late), f"the import tick runs it ({got})")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
