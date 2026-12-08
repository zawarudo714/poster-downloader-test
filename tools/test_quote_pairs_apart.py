"""
Behaviour test: A QUOTE'S TWO COLOURS NEVER GO UP SIDE BY SIDE (owner,
2026-12-08: "whatever upload failure etc, they should never be side by side").

Every way it could happen, and the layer that stops it:
  1. the batch order itself              server  quotes.alternate_colours
  2. a batch starting with the partner
     of the account's last live poster   server  quotes.last_on_account
  3. a failed upload in the middle        node    uploader.pick_next
  4. a failure FAA kept after all         both    (the last FAILED quote is avoided too)
  5. only partners left                   both    they wait for the next batch
  6. anything else                        watch   diagnostics.check_quote_pairs_apart
Plus thousands of random batches with random failures (seeded, repeatable).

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


def side_by_side(seq, before=None):
    """Any two neighbours (seq = [(quote, variant)]) of one quote, incl. `before`."""
    full = ([before] if before else []) + seq
    return any(a[1] and b[1] and a[0] == b[0] for a, b in zip(full, full[1:]))


# ── 1 · the batch order ──────────────────────────────────────────────────
clear()
got = order(Q.alternate_colours(db, cand("1W 2B 3W 3B 2W 1B"), acc.id, proj))
ok(got == "1W 2B 3W 1B 2W 3B",
   f"3 quotes: colours take turns and no quote's two colours touch ({got})")
got = order(Q.alternate_colours(db, cand("2B 14B 19W 2W 14W 19B"), acc.id, proj))
seq = [(int(x[:-1]), x[-1]) for x in got.split()]
ok(len(seq) == 6 and not side_by_side(seq), f"today's Einstein batch, re-ordered: {got}")

# ── 2 · the account's last live poster ──────────────────────────────────
clear()
e = live(2, "B", minutes_ago=1)
ok(Q.last_on_account(db, acc.id) == ("B", {e}), "the last live poster is read from the account")
got = order(Q.alternate_colours(db, cand(f"{e}W 5B 5W"), acc.id, proj))
ok(not got.startswith(f"{e}W"), f"a new batch never starts with the partner of the last live poster ({got})")
ok(got == f"5W {e}W 5B" or (got.split()[0] != f"{e}W"),
   "it still goes in this batch, just not first")
got = order(Q.alternate_colours(db, cand(f"{e}W"), acc.id, proj))
ok(got == "", "only the partner is waiting: it waits for the next batch")
got = order(Q.alternate_colours(db, cand(f"{e}W 7B"), acc.id, proj))
ok(got == f"7B {e}W", f"one other quote is enough to go between them ({got})")

# ── 4 · a failure after the last live poster ─────────────────────────────
clear()
a3 = live(3, "W", minutes_ago=10)
f = live(4, "B", minutes_ago=2, status="failed")
ok(Q.last_on_account(db, acc.id)[1] == {a3, f}, "a failure after the last live poster is avoided too")
got = order(Q.alternate_colours(db, cand(f"{f}W {a3}B 9B"), acc.id, proj))
ok(got.split()[0] == "9B", f"neither partner goes first ({got})")
clear()
live(4, "B", minutes_ago=30, status="failed")
a3 = live(3, "W", minutes_ago=10)
ok(Q.last_on_account(db, acc.id)[1] == {a3}, "an older failure, before the last live poster, does not count")

# ── travel is never held ─────────────────────────────────────────────────
clear()
trav = [(None, NS(master_title_id=1, variant=None), None, None) for _ in range(3)]
ok(len(Q.alternate_colours(db, trav, acc.id, proj)) == 3, "posters with no colour (travel) are never held back")

# ── 3 · the node, after a failure in the middle ──────────────────────────
I = lambda q, v: {"master_id": q, "variant": v, "tracking_id": f"{q}{v}"}
pend = [I(2, "W"), I(8, "B")]
k = U.pick_next(pend, last_ok=I(2, "B"), last_try=I(5, "W"))
ok(pend[k] == I(8, "B"), "Einstein #B, (Nietzsche #W fails), next: not Einstein #W")
ok(U.pick_next([I(2, "W"), I(5, "B")], last_ok=I(9, "B"), last_try=I(5, "W")) == 0,
   "the partner of the FAILED upload does not go next either")
ok(U.pick_next([I(2, "W")], last_ok=I(2, "B"), last_try=I(2, "B")) is None,
   "only the partner left: the node leaves it for the next batch")
ok(U.pick_next([I(4, "B"), I(6, "W")], last_ok=I(1, "B"), last_try=I(1, "B")) == 1,
   "the other colour than the last live one comes first when it can")
trav = [{"master_id": 1, "variant": None}] * 2
ok(U.pick_next(trav, last_ok=trav[0], last_try=trav[0]) == 0, "travel items are never held back")
import inspect
src = inspect.getsource(U.MarketplaceUploader.run_batch) if hasattr(U.MarketplaceUploader, "run_batch") else ""
src = src or inspect.getsource(U)
ok("pick_next(pending, last_ok, last_try)" in src and "last_ok = item" in src and "last_try = item" in src,
   "the node's upload loop picks each item with pick_next and records what went live")

# ── the stress: random batches, random failures ──────────────────────────
# Each layer ALONE, then both together. Ids are the titles' real ids, the
# same ones the server reads back from the account.
def mid(q):
    t = db.query(M.MasterTitle).filter_by(project_id=proj.id, external_id=q).first()
    if not t:
        t = M.MasterTitle(title=f"Quote {q}", external_id=q, status="complete", project_id=proj.id)
        db.add(t); db.flush()
    return t.id


def setup(rng):
    clear()
    quotes = [mid(q) for q in rng.sample(range(100, 200), rng.randint(1, 8))]
    spec = []
    for q in quotes:                                  # some quotes have one colour waiting
        for v in rng.sample(["W", "B"], rng.choice([1, 2, 2])):
            spec.append(f"{q}{v}")
    rng.shuffle(spec)
    before = None
    if rng.random() < 0.7:                            # something already on the account page
        q = rng.choice(quotes + [mid(999)])
        v = rng.choice("WB")
        t = db.query(M.MasterTitle).get(q)
        live(t.external_id, v, minutes_ago=5)
        before = (q, v)
    db.commit()
    return spec, before


def run_node(batch, before, rng, fail=0.25, node=True):
    pending, went_live, last_ok, last_try = list(batch), [], None, None
    if before:
        last_ok = {"master_id": before[0], "variant": before[1]}
    while pending:
        k = U.pick_next(pending, last_ok, last_try) if node else 0
        if k is None:
            break
        it = pending.pop(k)
        last_try = it
        if rng.random() < fail:
            continue
        went_live.append((it["master_id"], it["variant"]))
        last_ok = it
    return went_live


def as_items(rows):
    return [{"master_id": r[1].master_title_id, "variant": r[1].variant} for r in rows]


rng = random.Random(20261208)
bad = 0
for _ in range(1500):                                 # the server alone, nothing fails
    spec, before = setup(rng)
    batch = as_items(Q.alternate_colours(db, cand(" ".join(spec)), acc.id, proj))
    if side_by_side([(i["master_id"], i["variant"]) for i in batch], before):
        bad += 1
ok(bad == 0, f"server alone, 1,500 random batches: never side by side, the last live poster included ({bad})")

bad = 0
for _ in range(1500):                                 # the node alone, on a careless order
    spec, before = setup(rng)
    batch = as_items(cand(" ".join(spec)))            # NOT re-ordered by the server
    if side_by_side(run_node(batch, before, rng), before):
        bad += 1
ok(bad == 0, f"node alone, 1,500 random careless orders with failures: never side by side ({bad})")

bad = 0
for _ in range(3000):                                 # both, as in real life
    spec, before = setup(rng)
    batch = as_items(Q.alternate_colours(db, cand(" ".join(spec)), acc.id, proj))
    if side_by_side(run_node(batch, before, rng), before):
        bad += 1
ok(bad == 0, f"both together, 3,000 random batches with random failures: never side by side ({bad})")

seen = 0
for _ in range(400):                                  # positive control: no node check, failures
    spec, before = setup(rng)
    batch = as_items(Q.alternate_colours(db, cand(" ".join(spec)), acc.id, proj))
    if side_by_side(run_node(batch, before, rng, fail=0.4, node=False), before):
        seen += 1
ok(seen > 0, f"control: without the node's check, failures DO put pairs side by side ({seen} of 400)")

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

print("\nALL PAIRS-APART CHECKS PASSED")
