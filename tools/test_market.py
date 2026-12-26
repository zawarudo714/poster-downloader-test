"""
Behaviour test: SAVING WHAT SELLS ON FINEARTAMERICA (v349, app/market.py).

With a pretend FineArtAmerica, no internet:
  * nothing is saved until it is switched on, and nothing after 30 days;
  * one save per time of day; a failure is tried 3 times, 10 minutes apart;
  * the page, the sales and every picture are on disk, each picture once;
  * a sale still listed at the next save is counted once, though its "hours
    ago" moved; two sales of one artwork to one town are two;
  * a changed page, a refused page and a broken picture each end in a line;
  * pictures follow slowly, and stop for an hour when FineArtAmerica refuses;
  * pictures are only fetched from FineArtAmerica;
  * Diagnostics speaks after 9 hours of nothing, and not before;
  * only the owner reaches the page;
  * sabotage: without the same-sale rule, the count goes wrong and is seen.

Run from the repo root:  python tools/test_market.py
"""
import gzip
import io
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_market_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.pop("MARKET_DIR", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from PIL import Image

from app import config, market as K, models as M, pipeline as P
from app.auth import make_session_cookie
from app.config import SESSION_COOKIE_NAME
from app.db import SessionLocal, init_db
from app.main import app
from app.schema_migrations import migrate_schema

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
init_db(); migrate_schema()
db = SessionLocal()
P.sync_projects(db)
db.add_all([M.User(username="boss", password_hash="x", role="admin"),
            M.User(username="humphrey", password_hash="x", role="worker")])
db.commit()
K.PICTURE_PAUSE_S = 0


def block(n, ago="3 Hours Ago", place="Forest City, NC (United States)", host="render.fineartamerica.com"):
    return (f"<div class='productImageDiv'>\n<a href='/featured/art-{n}.html?product=canvas-print'>"
            f"<img class='productImage' src=\"https://{host}/images/rendered/default/canvas-print/9/9/images/artworkimages/medium/3/{n}-canvas-print.jpg?a=1&amp;b=2\" alt=\"x\"></a>\n"
            f"<p class='artworkName'><a href='/featured/art-{n}.html?product=canvas-print'>Lake &amp; Loon {n}</a></p>\n"
            f"<p class='artistName'><a href='/profiles/a.html'>Ann O&#39;Dell</a></p>\n"
            f"<p class='orderLocation'>{ago} - Sold to a buyer from {place}.</p>\n</div>\n")


page = [""]
status = [200]
fetched = []


class Reply:
    def __init__(self):
        self.status_code, self.content = status[0], page[0].encode("utf-8")


def picture(url):
    fetched.append(url)
    if "/7.jpg" in url:
        raise K.imagefetch.FetchError("gone")
    b = io.BytesIO(); Image.new("RGB", (30, 20), (9, 9, 9)).save(b, "JPEG")
    return b.getvalue()


K.imagefetch.get_public = lambda url, **kw: Reply()
K.imagefetch.download_bytes = picture

# ── 1. Reading ──────────────────────────────────────────────────────────────
now = datetime(2026, 12, 26, 12, 0)
one = K.read_page("<h1>x</h1>" + block(1), now)[0]
ok((one["title"], one["artist"], one["product"], one["place"], one["sold_at"], one["path"], one["picture_url"]) ==
   ("Lake & Loon 1", "Ann O'Dell", "canvas-print", "Forest City, NC (United States)", "2026-12-26T09:00",
    "/featured/art-1.html", "https://render.fineartamerica.com/images/rendered/default/canvas-print/9/9/images/artworkimages/medium/3/1-canvas-print.jpg?a=1&b=2"),
   "a sale is read whole")
R = "https://render.fineartamerica.com/images/rendered/default/"
I = "https://images.fineartamerica.com/"
ok([K.artwork_url(u) for u in (one["picture_url"], R + "framed-print/images/artworkimages/medium/1/petco-park-doug-barr.jpg?imgWI=10",
                               R + "print/12/16/break/images-medium-5/a-corset-horst.jpg", R + "x/images-medium/lavra.jpg", R + "x/new-shape/a.jpg")]
   == [I + "images/artworkimages/mediumlarge/3/1.jpg", I + "images/artworkimages/mediumlarge/1/petco-park-doug-barr.jpg",
       I + "images-medium-large-5/a-corset-horst.jpg", I + "images-medium-large/lavra.jpg", ""],
   "the plain artwork is asked for, by the address the listing page gives")
ok([K.read_page(block(1, a), now)[0]["sold_at"][5:] for a in ("5 Minutes Ago", "1 Hour Ago", "1 Day Ago")]
   == ["12-26T11:55", "12-26T11:00", "12-25T12:00"], "minutes, hours and days are placed right")

# ── 2. Off until switched on ────────────────────────────────────────────────
began = []
real_thread = K.threading.Thread
K.threading.Thread = lambda target, args, **kw: type("T", (), {"start": lambda s: began.append(args[0])})()
ok(not K.tick() and not began, "nothing is saved until it is switched on")
K.start()
ok(K.tick() and len(began) == 1, "switched on, the save of this time of day begins")
ok(K.slot_of(datetime(2026, 12, 26, 3, 59)) == "2026-12-26 00:00"
   and K.slot_of(datetime(2026, 12, 26, 23, 30)) == "2026-12-26 20:00", "the day has its six times, midnight first")
K._set_state(dict(K.state(), until=(datetime.utcnow() - timedelta(minutes=1)).isoformat()))
ok(not K.tick() and K.summary()["finished"], "after 30 days it stops by itself and says so")
K.start()
days = datetime.fromisoformat(K.state()["until"]) - datetime.fromisoformat(K.state()["started"])
K.threading.Thread = real_thread
ok(days.days == 30, "it runs 30 days")

# ── 3. One save ─────────────────────────────────────────────────────────────
page[0] = "<h1>Sold</h1>" + "".join(block(n) for n in range(1, 51))
s1 = "2026-12-26 00:00"
line = K.save(s1)
d = config.MARKET_DIR
ok(line["ok"] and (line["listed"], line["new"]) == (50, 50) and not fetched and K.summary()["pictures_waiting"] == 50,
   f"50 sales are saved at once; their pictures wait ({line})")
ok(K.fetch_pictures() == 49 and K.summary()["pictures_waiting"] == 1, "49 pictures follow; the broken one still waits")
ok(gzip.decompress((d / "pages/2026-12-26/0000.html.gz").read_bytes()).decode() == page[0], "the page is kept as it came")
ok(len(list((d / "pictures").glob("*.jpg"))) == 49, "the pictures are on disk")
ok(d.parent == config.WORKSPACE_DIR.parent, "the folder sits beside the workspace, not in it")
ok(not K.is_due(s1, datetime.utcnow()), "that time of day is not saved twice")

# ── 4. The next save: the same sales, later, plus new ones ──────────────────
real_dt = K.datetime


class Later(datetime):
    ahead = timedelta(hours=4)

    @classmethod
    def utcnow(cls):
        return real_dt.utcnow() + cls.ahead


K.datetime = Later
had = len(fetched)
page[0] = ("".join(block(n, "7 Hours Ago") for n in range(1, 41)) + block(41, "6 Hours Ago")
           + "".join(block(n, "1 Hour Ago") for n in (1, 2)) + block(1, "7 Hours Ago", "Rome (Italy)") + block(60, "2 Hours Ago"))
line = K.save("2026-12-26 04:00")
ok(line["ok"] and line["listed"] == 45 and line["new"] == 4,
   f"sales still listed are counted once; two more of a known artwork, another town and a new artwork count ({line['new']})")
ok(K.fetch_pictures() == 1 and len(fetched) - had == 2, "only the new picture and the broken one are fetched")
K.fetch_pictures()
ok(K.summary()["pictures_waiting"] == 0, "after 3 tries the broken one is given up on")
ok(K.summary()["sales"] == 54 and K.summary()["artworks"] == 51, "the totals agree")

# ── 5. Failures end in a line ───────────────────────────────────────────────
s3 = "2026-12-26 08:00"
status[0] = 403
ok("403" in K.save(s3)["error"], "a refused page is reported")
ok(not K.is_due(s3, Later.utcnow()) and K.is_due(s3, Later.utcnow() + timedelta(minutes=11)),
   "it is tried again after 10 minutes, not at once")
status[0] = 200
page[0] = "<h1>a new design</h1>"
ok("changed the page" in K.save(s3)["error"] and (d / "pages/2026-12-26/0800.html.gz").exists(),
   "a page that cannot be read is reported and still kept")
K.save(s3)
ok(not K.is_due(s3, Later.utcnow() + timedelta(hours=1)), "after 3 tries it waits for the next time of day")
day = K.summary()["days"][0]
ok(day["good"] == 2 and "changed the page" in day["error"], "the screen's day says 2 saves worked, and why one did not")
had = len(fetched)
page[0] = "".join(block(n, "5 Minutes Ago", host="evil.test") for n in range(100, 150))
line = K.save("2026-12-26 12:00")
K.fetch_pictures()
ok(line["ok"] and line["new"] == 50 and len(fetched) == had and K.summary()["pictures_waiting"] == 0, "pictures from any other website are never fetched")

# FineArtAmerica says slow down
page[0] = "".join(block(n, "5 Minutes Ago") for n in range(300, 350))
K.save("2026-12-26 16:00")


def refuse_after_ten(url):
    if len(fetched) - had >= 10:
        fetched.append(url)
        raise K.imagefetch.FetchError("the website answered 403", status=403)
    return picture(url)


had = len(fetched)
K.imagefetch.download_bytes = refuse_after_ten
ok(K.fetch_pictures() == 10 and len(fetched) - had == 11, "a refusal stops the pictures at once")
K.threading.Thread = lambda target, args=(), **kw: type("T", (), {"start": lambda s: began.append(target.__name__)})()
began.clear(); K.tick()
ok("fetch_pictures" not in began and K.summary()["pictures_paused"], "nothing more is asked for during the pause, and the page says so")
Later.ahead += timedelta(minutes=61)
K.tick()
ok("fetch_pictures" in began, "after an hour it goes on")
K.threading.Thread = real_thread
K.imagefetch.download_bytes = picture
ok("40 picture(s)" in K.trouble(Later.utcnow() + timedelta(days=4)), "pictures that never come are reported")
ok(K.fetch_pictures() == 40, "and the rest is fetched, none twice")


def always_refuse_first(url):
    if "/400.jpg" in url:
        raise K.imagefetch.FetchError("the website answered 403", status=403)
    return picture(url)


page[0] = "".join(block(n, "5 Minutes Ago") for n in range(400, 450))
K.save("2026-12-26 20:00")
K.imagefetch.download_bytes = always_refuse_first
got = []
for _ in range(4):
    Later.ahead += timedelta(minutes=61)
    got.append(K.fetch_pictures())
ok(got == [0, 0, 0, 49], f"one picture that is always refused holds the others up for 3 hours at most ({got})")
K.imagefetch.download_bytes = picture

# ── 6. Diagnostics ──────────────────────────────────────────────────────────
last = real_dt.fromisoformat(K.saves()[-1]["at"])
ok(K.trouble(last + timedelta(hours=8)) == "" and "nothing has been saved since" in K.trouble(last + timedelta(hours=10)),
   "Diagnostics speaks after 9 hours of nothing, not before")
K.stop()
ok(K.trouble(last + timedelta(hours=10)) == "" and not K.tick(), "stopped, it saves nothing and reports nothing")
K.datetime = real_dt

# ── 7. The page ─────────────────────────────────────────────────────────────
def client(name):
    c = TestClient(app, follow_redirects=False)
    c.cookies.set(SESSION_COOKIE_NAME, make_session_cookie(name))
    return c


A, W = client("boss"), client("humphrey")
ok(A.get("/admin/market").status_code == 200 and 'href="/admin/market"' in A.get("/admin/market").text, "the page opens and is in the menu")
rows = A.get("/admin/api/market/day/2026-12-26").json()["sales"]
ok(len(rows) == 204 and A.get("/admin/api/market/image/" + rows[0]["picture"]).status_code == 200
   and [r for r in rows if r["title"].endswith(" 7")][0]["picture"] == "", "a day lists its sales with their pictures")
ok(A.get("/admin/api/market/image/..%2Fstate.json").status_code == 404, "only pictures can be asked for")
ok(A.post("/admin/api/market/saving", data={"on": 1}).json()["running"] and K.is_running()
   and not A.post("/admin/api/market/saving", data={"on": 0}).json()["running"], "the button starts and stops it")
ok(all(r.status_code in (302, 303, 401, 403) for r in (W.get("/admin/market"), W.get("/admin/api/market"),
       W.post("/admin/api/market/saving", data={"on": 1}))) and not K.is_running(), "a worker reaches none of it")

# ── 8. Sabotage ─────────────────────────────────────────────────────────────
page[0] = "".join(block(n) for n in range(200, 250))
K.save("2026-12-27 00:00")
keep = K.SAME_SALE
K.SAME_SALE = timedelta(seconds=-1)
ok(K.save("2026-12-27 04:00")["new"] == 50, "sabotage seen: without the same-sale rule all 50 count again")
K.SAME_SALE = keep
print("ALL PASS")
