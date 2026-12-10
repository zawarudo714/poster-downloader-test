"""
Behaviour test: HOW THE QUOTE POSTERS' COLOURS ARE SPACED on the account's
page (owner, 2026-12-08: a quote's two colours "should never be side by
side, whatever upload failure"; 2026-12-10: at least 20 posters between them,
and never two of one colour in a row).

Every way it could break, and the layer that stops it:
  1. the batch order itself              server  quotes.order_spaced
  2. what is already on the page         server  quotes.recent_on_account
  3. failed uploads inside a batch        node    uploader.pick_next
  4. a failure FAA kept after all         both    (it keeps its partner away too)
  5. nothing allowed is left              both    the rest waits
  6. anything else                        watch   diagnostics.check_quote_colours_spaced,
                                                  check_quote_pairs_apart
Plus whole simulated weeks: real claims of 40, random failures, the node's
own picker, new quotes arriving (seeded, repeatable). And the Pipeline
page's "more quotes to approve" number (quotes.approve_more).

Throw-away SQLite database; never touches poster.db or a marketplace.
    python tools/test_quote_pairs_apart.py
"""
import os
import random
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_pairs_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import date, datetime, timedelta
from types import SimpleNamespace as NS
from app.db import init_db, SessionLocal
from app import models as M, pipeline as P, quotes as Q, diagnostics as D
from worker_service import uploader as U

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for c in P.sync_projects(db): pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()
acc = M.UploadAccount(name="one", email="a@x", password_enc="x", project_id=proj.id,
                      artist_name="artist-one", daily_limit=100)
db.add(acc); db.flush(); db.commit()

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
now = datetime.utcnow()
n = [0]


def live(quote_no, variant, minutes_ago=0, status="uploaded"):
    """A poster of quote `quote_no` that went live (or failed) on the account."""
    n[0] += 1
    t = (db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=quote_no).first()
         or M.MasterTitle(title=f"Quote {quote_no}", external_id=quote_no, status="complete",
                          project_id=proj.id))
    db.add(t); db.flush()
    sp = M.SavedPoster(master_title_id=t.id, user_id=boss.id, username="boss", variant=variant,
                       project_folder="q", original_save_date=date(2026, 12, 1),
                       title_folder_path="x", filename=f"{n[0]}.jpg", source_url=f"u{n[0]}")
    db.add(sp); db.flush()
    when = now - timedelta(minutes=minutes_ago)
    tr = M.UploadTracking(saved_poster_id=sp.id, account_id=acc.id, project_id=proj.id,
                          status=status, remote_title="x",
                          uploaded_at=when if status == "uploaded" else None,
                          failed_at=when if status == "failed" else None)
    db.add(tr); db.flush()
    return t.id


def clear():
    db.query(M.UploadTracking).delete()
    db.commit()


def cand(spec):
    """'1W 2B' -> claim candidates for quotes 1 and 2 (master ids = quote numbers)."""
    return [(None, NS(master_title_id=int(x[:-1]), variant=x[-1]), None, None)
            for x in spec.split()]


def order(rows):
    return " ".join(f"{r[1].master_title_id}{r[1].variant}" for r in rows)


def faults(page, gap=None):
    """Broken rules on a page = [(quote, variant)], oldest first."""
    gap = Q.PAIR_GAP if gap is None else gap
    out = []
    for i, (q, v) in enumerate(page):
        if i and v and page[i - 1][1] == v:
            out.append(("colour", i))
        if any(page[j][0] == q and page[j][1] != v for j in range(max(0, i - gap), i)):
            out.append(("gap", i))
    return out


def pairs(quotes):
    return [(q, v) for q in quotes for v in (("W", "B") if q % 2 else ("B", "W"))]


L = lambda q, v, live=True: {"master_id": q, "variant": v, "live": live}
two = lambda seq: [x[:2] for x in seq]
ok(Q.PAIR_GAP == 20, "the spacing is 20 posters (owner, 2026-12-10)")

# ── 1 · the order ────────────────────────────────────────────────────────
got = two(Q.order_spaced(pairs(range(1, 55)), []))
ok(len(got) == 108 and not faults(got), f"54 quotes: all {len(got)} go up, every rule kept")
where = {}
for i, (q, v) in enumerate(got): where.setdefault(q, []).append(i)
ok(sorted(b - a - 1 for a, b in where.values())[:1] >= [20] and sum(b - a - 1 >= 26 for a, b in where.values()) > 45,
   "never under 20 in between, and 26 for most pairs (room for failures)")
got = two(Q.order_spaced(pairs(range(1, 6)), []))
ok(len(got) == 5 and not faults(got), f"5 quotes: one colour of each goes, the second colours wait ({got})")
got = Q.order_spaced([(1, "B"), (2, "B"), (3, "B")], [L(9, "B")])
ok(got == [], "only Blacks left after a live Black: they wait, never two in a row")
ok(two(Q.order_spaced([(1, "B"), (2, "B"), (3, "W")], [L(9, "B")])) == [(3, "W"), (1, "B")],
   "control: one White lets one Black follow")
page = [L(1, "B")] + [L(100 + k, "WB"[k % 2]) for k in range(20)]
ok(two(Q.order_spaced([(1, "W")], page)) == [(1, "W")], "20 posters in between: the partner may go")
ok(Q.order_spaced([(1, "W")], page[:1] + page[3:]) == [], "18 in between: it waits")
ok(Q.order_spaced([(1, "W")], page[:1] + page[2:-1] + [L(5, "B", False), page[-1]]) == [],
   "a failed upload does not count as a poster in between")
far = [L(1, "B")] + [L(100 + k, "WB"[k % 2]) for k in range(26)]
ok(two(Q.order_spaced([(7, "W"), (1, "W")], far, up={1}))[0] == (1, "W"),
   "from 26 in between, the missing second colour goes before a new quote")
ok(two(Q.order_spaced([(7, "W"), (1, "W")], page, up={1}))[0] == (7, "W"),
   "at only 20, a new quote goes first (room for failures)")
ok(len(Q.order_spaced([(1, None)] * 3, [])) == 3, "posters with no colour (travel) are never held back")

# ── 2 + 4 · what is on the page already ──────────────────────────────────
clear()
e = live(2, "B", minutes_ago=100)
for k in range(19):
    live(300 + k, "WB"[k % 2], minutes_ago=90 - k)
db.commit()
r = Q.recent_on_account(db, acc.id, gap=20)
ok(len(r) == 20 and r[0] == L(e, "B"), "the last live posters are read, oldest first")
for k in range(10):
    live(340 + k, "WB"[k % 2], minutes_ago=400 - k)
db.commit()
ok(len(Q.recent_on_account(db, acc.id)) == 26, "the claim reads the last 26")
ok(order(Q.alternate_colours(db, cand(f"{e}W"), acc.id, proj)) == "", "19 since its partner: the claim holds it")
live(330, "B", minutes_ago=1); db.commit()
ok(order(Q.alternate_colours(db, cand(f"{e}W"), acc.id, proj)) == f"{e}W", "one more live poster and it goes")
f = live(4, "W", minutes_ago=5, status="failed"); db.commit()
ok(order(Q.alternate_colours(db, cand(f"{f}B 900W 901B"), acc.id, proj)) == "900W 901B",
   "the partner of an upload that failed just now waits too")
ok(order(Q.alternate_colours(db, cand(f"{f}W"), acc.id, proj)) == f"{f}W", "the failed one itself may be tried again")
clear()
x = live(4, "B", minutes_ago=5, status="uploading"); db.commit()
ok(order(Q.alternate_colours(db, cand(f"{x}W"), acc.id, proj)) == "",
   "the partner of one being uploaded by another node waits")

# ── 3 · the node ─────────────────────────────────────────────────────────
I = lambda q, v: {"master_id": q, "variant": v}
ok(U.pick_next([I(1, "B"), I(2, "B")], [L(9, "B")], 20) is None,
   "an extra Black at the end of a batch is left for the next one (2026-12-10)")
ok(U.pick_next([I(1, "B"), I(2, "W")], [L(9, "B")], 20) == 1, "control: a White behind it goes first")
ok(U.pick_next([I(1, "W")], page, 20) == 0 and U.pick_next([I(1, "W")], page[:1] + page[3:], 20) is None,
   "the node keeps the 20 as well")
ok(U.pick_next([I(2, "W"), I(3, "W")], [L(2, "B", False), L(9, "B")], 20) == 1,
   "the partner of a FAILED upload does not go next")
ok(U.pick_next([{"variant": None}] * 2, [], 20) == 0, "travel items are never held back")
rng = random.Random(5)
for _ in range(4000):                                # one rule, written twice: they must agree
    rec = [L(rng.randint(1, 12), rng.choice("WB"), rng.random() < .8) for _ in range(rng.randint(0, 12))]
    pool = [(rng.randint(1, 12), rng.choice("WB")) for _ in range(rng.randint(1, 5))]
    g = rng.randint(1, 8)
    s, k = Q.order_spaced(pool, rec, gap=g, take=1), U.pick_next([I(*p) for p in pool], rec, g)
    # The server may prefer another one (the wider spacing); whether ONE may go must be the same answer.
    one = [bool(Q.order_spaced([p], rec, gap=g)) == (U.pick_next([I(*p)], rec, g) == 0) for p in pool]
    if bool(s) != (k is not None) or not all(one):
        ok(False, f"server and node disagree: {pool} after {rec}, gap {g}: {s} / {k}")
ok(True, "4,000 random cases: the server and the node agree on what may go")

# The node's real loop, with a pretend marketplace: what it uploads, in order.
class FakeUp:
    log, fail_names = [], set()
    def __init__(self, **k): pass
    def start(self): pass
    login = open_work_tab = stop = start
    def emit(self, *a, **k): pass
    def capture_evidence(self, *a): return None
    def upload_one(self, item, path, before_submit=None):
        if item["tracking_id"] in self.fail_names: raise U.UploadError("no")
        self.log.append((item["master_id"], item["variant"]))


def node_run(items, recent, gap, fail):
    FakeUp.log, FakeUp.fail_names = [], fail
    cls = next(c for c in vars(U).values() if isinstance(c, type) and "run_batch" in vars(c))
    w = cls.__new__(cls)
    w.config, w.log = {}, lambda *a, **k: None
    w.client = NS(claim_upload_batch=lambda **k: {
        "account": {"name": "a", "target_site": "x", "timings": {"between_images": 0}}, "items": items,
        "settings": {"storage_root": "."}, "quota": {}, "recent": recent, "pair_gap": gap},
        report_upload_failure=lambda **k: None)
    w.flush_unsent_receipts = lambda: True
    w._resolve_image = lambda *a: Path("x"); w._before_submit = lambda *a: None
    w._send_receipt = lambda *a: True
    real, U.MarketplaceUploader = U.MarketplaceUploader, FakeUp
    try: w.run_batch()
    finally: U.MarketplaceUploader = real
    return list(FakeUp.log)


batch = [dict(I(q, v), tracking_id=f"{q}{v}", remote_title="t")
         for q, v in two(Q.order_spaced(pairs(range(1, 41)), []))[:40]]
ok(len(node_run(batch, [], 20, set())) == 40, "control: nothing fails, the whole batch of 40 goes up")
bad = {batch[6]["tracking_id"], batch[10]["tracking_id"], batch[25]["tracking_id"]}
got = node_run(batch, [], 20, bad)
ok(30 <= len(got) < 37 and not faults(got), f"today's case, 3 of 40 fail: {len(got)} go up, every rule kept")
first = [dict(I(1, "W"), tracking_id="1W", remote_title="t"), dict(I(50, "W"), tracking_id="50W", remote_title="t")]
ok(node_run(first, [L(1, "B"), L(60, "B")], 20, set()) == [(50, "W")],
   "the node's loop knows what the last batch put on the page")


# ── whole weeks: claims of 40, failures, retries, new quotes ─────────────
def week(rng, fail, per_day, node=True):
    page, recent, nxt, queue, sent = [], [], 1, [], []
    for _ in range(7):
        queue += pairs(range(nxt, nxt + per_day)); nxt += per_day
        left, stuck = 100, 0
        while left > 0 and stuck < 2:
            b = two(Q.order_spaced(queue, recent[-200:], {q for q, _ in page[-400:]}))[:min(40, left)]
            before = len(page)
            b = [I(*x) for x in b]
            while b:
                k = U.pick_next(b, recent[-200:], Q.PAIR_GAP) if node else 0
                if k is None: break
                it = b.pop(k); x = (it["master_id"], it["variant"])
                good = rng.random() >= fail
                recent.append(L(*x, good))
                if good: page.append(x); queue.remove(x); left -= 1
            stuck = stuck + 1 if len(page) == before else 0
        sent.append(100 - left)
    return page, sent, queue


rng, bad = random.Random(20261210), 0
for k in range(25):
    page_, sent, queue = week(rng, rng.choice([0, .1, .3]), rng.choice([5, 20, 50, 70]))
    bad += len(faults(page_))
ok(bad == 0, f"25 simulated weeks with failures: not one broken rule ({bad})")
ok(sum(len(faults(week(rng, .1, 70, node=False)[0])) for _ in range(3)) > 0,
   "control: without the node's check, failures DO break the rules")
page_, sent, queue = week(random.Random(1), .1, 65)
ok(sent[1:] == [100] * 6, f"65 new quotes a day fill every day, 1 in 10 failing ({sent})")
page_, sent, queue = week(random.Random(1), .1, 50)
ok(sum(sent) >= 640 and len(queue) < 60, f"50 new quotes a day: nothing piles up ({sent}, {len(queue)} left)")

# ── the Pipeline page's number ───────────────────────────────────────────
clear()
real_queue, real_run = P.quotes_queue, P.upload_run_state
noon = datetime(2026, 12, 10, 9, 0)                   # 12:00 Nairobi
RUN = dict(on=True, at="10:00", open=True, closes_at=datetime(2026, 12, 10, 19, 0), next_at=datetime(2026, 12, 11, 7, 0))
Qd = []
P.quotes_queue = lambda *a: [(q, v, "pending") for q, v in Qd]
P.upload_run_state = lambda *a, **k: RUN
m = Q.approve_more(db, acc, proj, now=noon)
ok(54 <= m["more"] <= 66 and m["before"] == "10:00 tomorrow" and m["limit"] == 100,
   f"nothing waiting: {m['more']} quotes fill a day of 100 ({m})")
fresh = m["more"]
Qd = pairs(range(1, 51))
RUN["open"] = False
m2 = Q.approve_more(db, acc, proj, now=noon)
ok(0 < m2["more"] <= fresh - 45, f"50 quotes waiting and today's run over: {m2['more']} more")
RUN["open"] = True
m3 = Q.approve_more(db, acc, proj, now=noon)
ok(m3["more"] > m2["more"], f"the same 50 while today can still take them: {m3['more']} more")
m4 = Q.approve_more(db, acc, proj, now=datetime(2026, 12, 10, 18, 40))
ok(m2["more"] <= m4["more"] < m3["more"], f"20 minutes before closing only a few still go today: {m4['more']}")
Qd = pairs(range(1, 301))
ok(Q.approve_more(db, acc, proj, now=noon)["more"] == 0, "300 quotes waiting: 0 more")
RUN.update(open=False, next_at=datetime(2026, 12, 11, 7, 0))
ok(Q.approve_more(db, acc, proj, now=datetime(2026, 12, 11, 5, 0))["before"] == "10:00 today",
   "at 08:00 the next run is today's")
Qd = []
for have in (0, 10, 25, 40):                          # the promise: approve that many and the day IS full
    Qd = pairs(range(1, have + 1))
    k = Q.approve_more(db, acc, proj, now=noon)["more"]
    ok(len(Q.order_spaced(pairs(range(1, have + k + 1)), [], take=110)) >= 110,
       f"{have} waiting + {k} approved = a full day with 10 to spare")
Qd = [(7, "B")]; live(8, "B", minutes_ago=1); db.commit()
ok(Q.approve_more(db, acc, proj, now=noon)["spacing"] is True, "the page can say the spacing is what holds them")
Qd = [(7, "W")]
ok(Q.approve_more(db, acc, proj, now=noon)["spacing"] is False, "control: one that may go is not called held")
P.quotes_queue, P.upload_run_state = real_queue, real_run

# ── 6 · the watch ─────────────────────────────────────────────────────────
clear()
live(2, "B", minutes_ago=3)
live(2, "W", minutes_ago=1)
scope = D.Scope(db, None)
old = D.PAIRS_APART_SINCE
D.PAIRS_APART_SINCE = now - timedelta(hours=1)
r = D.check_quote_pairs_apart(db, scope)
ok(r.count == 1 and "side by side" in r.findings[0].what, f"Diagnostics flags a pair side by side ({r.count})")
clear()
live(2, "B", minutes_ago=3); live(5, "W", minutes_ago=2); live(2, "W", minutes_ago=1)
ok(D.check_quote_pairs_apart(db, scope).count == 0, "control: one poster between them is fine")
clear()
live(2, "B", minutes_ago=300); live(2, "W", minutes_ago=299)
ok(D.check_quote_pairs_apart(db, scope).count == 0, "pairs from before the rule are history, not flagged")
D.PAIRS_APART_SINCE = old
ok(D.check_quote_pairs_apart in D.CHECKS,
   "the check is on the Diagnostics list")

clear()
D.SPACING_SINCE = now - timedelta(hours=10)
for k in range(21):
    live(400 + k, "WB"[k % 2], minutes_ago=100 - k)
ok(D.check_quote_colours_spaced(db, scope).count == 0, "Diagnostics: colours taking turns is clean")
live(402, "B", minutes_ago=50)                        # 18 after its White
r = D.check_quote_colours_spaced(db, scope)
ok(r.count == 1 and "only 18 posters after" in str(vars(r.findings[0])), "Diagnostics flags a pair 18 apart")
live(450, "B", minutes_ago=40)
ok(D.check_quote_colours_spaced(db, scope).count == 2, "Diagnostics flags two of one colour in a row")
D.SPACING_SINCE = now
ok(D.check_quote_colours_spaced(db, scope).count == 0, "posters from before the rule are not flagged")
ok(D.check_quote_colours_spaced in D.CHECKS, "that check is on the Diagnostics list too")

print("\nALL PAIRS-APART CHECKS PASSED")
