"""
Behaviour test: MY SALES START ON, per marketplace account (2026-12-08).

The owner has two reused FineArtAmerica accounts that started on different
days: travel on 2026-09-01, the quotes account (Inner Eye Press) on
2026-12-08. One site-wide date could not serve both. Each account now has
`UploadAccount.sales_start_on`; NULL falls back to the site-wide
`earnings_start_date`; blank or unreadable means no cutoff.

`earnings.matching.start_dates` is the one decider. This test checks that
its three readers agree: the matcher (`is_previous_business` via
MatchIndex), the unmatched queue (`unmatched_summary`, an SQL condition)
and WHAT SOLD (`service.by_design`).

Builds a throw-away SQLite database in a temp folder, so it never touches
poster.db. Never talks to a marketplace. Run from the repo root:

    python tools/test_sales_start_per_account.py
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_salesstart_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
os.environ.setdefault("APP_TZ", "Africa/Nairobi")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from datetime import date, datetime
from sqlalchemy import text
from app.db import init_db, SessionLocal
from app import models as M, pipeline as P
from app.earnings import matching, service

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
for c in P.sync_projects(db): pass
db.commit()
proj = db.query(M.Project).filter_by(slug="travel").one()
boss = M.User(username="boss", password_hash="x", role="admin")
db.add(boss); db.flush()

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
FAA = "fineartamerica"


def account(name, start=None):
    a = M.UploadAccount(name=name, email=f"{name}@x", password_enc="x",
                        project_id=proj.id, target_site=FAA,
                        sales_start_on=start)
    db.add(a); db.flush()
    return a


travel = account("travel", date(2026, 9, 1))
quotes = account("quotes", date(2026, 12, 8))
fresh = account("fresh")                       # no own date: site-wide applies

n = [0]


def sale(acc, when, name):
    n[0] += 1
    e = M.LedgerEntry(account_id=acc.id, marketplace=FAA, occurred_at=when,
                      entry_type="sale", artwork_name=name, credit="10.00",
                      debit="0", dedupe_key=f"k{n[0]}")
    db.add(e); db.flush()
    return e


rows = [
    sale(travel, datetime(2026, 8, 31, 23, 59), "Travel Before"),   # previous
    sale(travel, datetime(2026, 9, 1, 0, 0), "Travel Edge"),        # ours (boundary)
    sale(travel, datetime(2026, 10, 10, 12), "Travel After"),       # ours
    sale(quotes, datetime(2026, 10, 15, 12), "Quotes Before"),      # previous
    sale(quotes, datetime(2026, 12, 8, 10), "Quotes After"),        # ours
    sale(fresh, datetime(2026, 9, 15, 12), "Fresh Before"),         # previous by site date
    sale(fresh, datetime(2026, 10, 2, 12), "Fresh After"),          # ours
]
# A design that BOTH a previous-business row and an ours row would match,
# so the matcher's refusal is actually exercised.
t = M.MasterTitle(title="Travel After", external_id=1, status="complete",
                  project_id=proj.id)
db.add(t); db.flush()
for nm in ("Travel Before", "Travel After"):
    db.add(M.TitleAlias(marketplace=FAA, artwork_name=nm, master_title_id=t.id))
db.commit()


def setting(key, value):
    P.set_setting(db, key, value, by="t"); db.commit()


def three_views():
    """(matcher's ours, unmatched queue names, WHAT SOLD names)."""
    idx = matching.MatchIndex(db, FAA)
    ours = {e.artwork_name for e in rows
            if not matching.is_previous_business(e, idx.starts)}
    queue = {r["artwork_name"] for r in matching.unmatched_summary(db)}
    sold = {r["title"] for r in service.by_design(db, days=3650)}
    return ours, queue, sold


# ── TWO ACCOUNTS, TWO DATES, SITE-WIDE FALLBACK ──────────────────────────
setting("earnings_start_date", "2026-10-01")
expect = {"Travel Edge", "Travel After", "Quotes After", "Fresh After"}

idx = matching.MatchIndex(db, FAA)
for e in rows:
    matched = matching.match_entry(db, e, idx)
db.commit()
ok(rows[0].master_title_id is None,
   "matcher refuses a travel sale from before travel's own date (2026-09-01)")
ok(rows[2].master_title_id == t.id,
   "matcher names a travel sale after travel's own date")

ours, queue, sold = three_views()
ok(ours == expect, f"matcher: previous business per account {sorted(ours)}")
ok("Quotes Before" not in ours and "Quotes After" in ours,
   "quotes account cuts at ITS date (2026-12-08), not travel's")
ok("Travel After" in ours and "Travel Edge" in ours,
   "travel sales after 2026-09-01 are ours although quotes' date is later")
ok("Fresh Before" not in ours and "Fresh After" in ours,
   "account with no date falls back to the site-wide 2026-10-01")
ok(queue == expect - {"Travel After"},
   f"unmatched queue agrees with the matcher {sorted(queue)}")
ok(sold == expect, f"WHAT SOLD agrees with the matcher {sorted(sold)}")

# ── SITE-WIDE BLANK: the dateless account gets no cutoff, others unchanged ─
setting("earnings_start_date", "")
ours, queue, sold = three_views()
expect2 = expect | {"Fresh Before"}
ok(ours == expect2, "site-wide blank: dateless account has no cutoff; dated ones keep theirs")
ok(queue == expect2 - {"Travel After"}, "unmatched queue agrees (site-wide blank)")
ok(sold == expect2, "WHAT SOLD agrees (site-wide blank)")

# ── AN UNREADABLE OWN DATE MEANS NO CUTOFF FOR THAT ACCOUNT ──────────────
# Only reachable by hand-editing the database: the route refuses it. Ids are
# read first because loading the account ORM row would trip on the value.
setting("earnings_start_date", "2026-10-01")
quotes_id = quotes.id
db.execute(text("UPDATE upload_accounts SET sales_start_on = 'garbage' WHERE id = :i"),
           {"i": quotes_id}); db.commit()
ours, queue, sold = three_views()
ok("Quotes Before" in ours, "unreadable account date: no cutoff, nothing hidden")
ok(queue == ours - {"Travel After"} and sold == ours,
   "unmatched queue and WHAT SOLD agree (unreadable date)")
db.execute(text("UPDATE upload_accounts SET sales_start_on = NULL WHERE id = :i"),
           {"i": quotes_id}); db.commit()
db.expire_all()

# ── THE ROUTE SETS THE COLUMN AND WRITES AN ACTIVITY LOG ROW ─────────────
from fastapi import HTTPException
from app.routes.earnings_admin import api_account_sales_start
api_account_sales_start(quotes.id, {"sales_start_on": "2026-12-08"}, admin=boss, db=db)
db.expire_all()
ok(db.get(M.UploadAccount, quotes.id).sales_start_on == date(2026, 12, 8),
   "POST .../accounts/{id}/sales-start stores sales_start_on")
log = (db.query(M.ActivityLog).filter_by(action="earnings_sales_start_set",
                                         target_id=quotes.id).all())
ok(len(log) == 1, "saving writes one activity log row")
ours, _, _ = three_views()
ok("Quotes Before" not in ours, "the saved date takes effect")
try:
    api_account_sales_start(quotes.id, {"sales_start_on": "8/12/2026"}, admin=boss, db=db)
    refused = False
except HTTPException as exc:
    refused = exc.status_code == 400
ok(refused, "a value that is not YYYY-MM-DD is refused, not stored")
api_account_sales_start(quotes.id, {"sales_start_on": ""}, admin=boss, db=db)
db.expire_all()
ok(db.get(M.UploadAccount, quotes.id).sales_start_on is None,
   "a blank clears it (the account falls back to the site-wide date)")

print("ALL PASS")
