"""
Attributing a marketplace sale to one of our designs.

════════════════════════════════════════════════════════════════════════════
WHY THIS IS HARDER THAN IT LOOKS
════════════════════════════════════════════════════════════════════════════
The listing title on the marketplace is not always the title we stored, for
three unrelated reasons:

  1. THE MARKETPLACE REWRITES IT. FineArtAmerica deletes every character it
     does not accept and folds accents — "Guns N' Roses" lists as "Guns N
     Roses", "Beyoncé" as "Beyonce". Rows written before we started storing
     the normalised form still hold the original.

  2. IT TRUNCATES AT 100 CHARACTERS. Long titles are cut, and cut
     differently depending on when they were made — our renderer protects
     the suffix and trims the name at a word boundary, which earlier uploads
     did not do.

  3. THE OLDEST LISTINGS WERE UPLOADED BY HAND. The movie project's back
     catalogue predates all of this. It follows no rule we control.

So exact matching fails on precisely the oldest and most valuable data.

════════════════════════════════════════════════════════════════════════════
TIERS, AND THEN A HUMAN
════════════════════════════════════════════════════════════════════════════
Each tier is exact about something. None of them is fuzzy:

    alias   a correction you made once, stored forever
    exact   the normalised listing title equals a stored remote_title
    suffix  the per-image suffix (#A, - 1994 A) plus an exact name match
    name    the name alone, once the suffix is stripped

Anything left is UNMATCHED, and stays that way until you say otherwise.

There is deliberately no similarity scoring. A sale credited to the wrong
design is worse than a sale credited to nothing, because you would act on
it — make more of something that never sold. Unmatched is visible and
fixable; wrong is invisible and permanent.

One correction fixes every past and future sale of that design at once,
because the alias is stored against the marketplace's product name rather
than against the individual sale.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Optional

from sqlalchemy import true as sa_true
from sqlalchemy.orm import Session

from ..models import (
    LedgerEntry, MasterTitle, SavedPoster, TitleAlias, UploadAccount,
    UploadTracking,
)


# The trailing per-image marker our own templates produce:
#   "Rihanna #A"                 -> "#A"
#   "Pulp Fiction - 1994 A"      -> "1994 A"  (year + letter)
#   "Carla Bruni - 1"            -> "1"       (the old numeric form)
_SUFFIX_RE = re.compile(
    r"\s*(?:#\s*(?P<letter>[A-Z]\d*)"
    r"|[-–]\s*(?:(?P<year>\d{4})\s+)?(?P<letter2>[A-Z]\d*)"
    r"|[-–]\s*(?P<index>\d{1,2}))\s*$"
)


def normalise(text: Optional[str]) -> str:
    """
    Reduce a title to what two spellings of it have in common.

    Case, punctuation and spacing are removed — the same information the
    marketplace itself throws away. Accents are folded through the SAME
    table used when rendering a listing title, so "Beyoncé" and "Beyonce"
    land on one value rather than two.
    """
    from ..pipeline import clean_for_marketplace

    folded = clean_for_marketplace(text or "", max_length=10_000)
    return re.sub(r"[^a-z0-9]+", "", folded.lower())


def split_suffix(title: Optional[str]) -> tuple[str, str]:
    """
    "Rihanna #A" -> ("Rihanna", "A").  No suffix -> (title, "").

    The suffix is short and structured, which makes it the part most likely
    to survive truncation intact — so it is worth matching on separately
    when the name has been cut.
    """
    text = (title or "").strip()
    m = _SUFFIX_RE.search(text)
    if not m:
        return text, ""
    marker = m.group("letter") or m.group("letter2") or m.group("index") or ""
    return text[: m.start()].strip(), marker.strip()


class MatchIndex:
    """
    Every lookup the matcher needs, built ONCE per run.

    Without this, matching is quadratic: each sale would re-read every
    upload row and every master title, normalising as it went. On 101,605
    titles and a few thousand sales that is minutes of work to answer a
    question that should take milliseconds — and it would be paid again on
    every alias you add, because adding one re-matches the backlog.

    Built from the database and then read-only, so it is also the thing that
    makes the tiers testable without a database at all.
    """

    def __init__(self, db: Session, marketplace: str):
        self.marketplace = marketplace

        # ── WHERE OUR BUSINESS STARTS ────────────────────────────────────
        #
        # The owner is reusing a FineArtAmerica account that carried a
        # different catalogue, rebranded for travel (2026-09-09). Its sales
        # history cannot be deleted, so every old sale would arrive here,
        # match nothing, and sit on the unmatched list for ever.
        #
        # Rows dated BEFORE this are previous business: they are still
        # imported, still counted in every total, and simply never looked at
        # by the matcher. Blank means no cutoff, which is right for a fresh
        # account and is the default.
        #
        # IT LIVES ON THE INDEX ON PURPOSE. `match_entry` is called in a
        # loop, so reading the setting per row would be a query per row. The
        # index is already built once and threaded through every path that
        # matches anything, so putting it here means no caller can forget to
        # pass it — the shape that let the AUTOMATIC tickbox be read by three
        # buttons and dropped by a fourth.
        #
        # PER ACCOUNT since 2026-12-08: see StartDates.
        self.starts = start_dates(db)

        # Corrections you made. Keyed on the RAW name, because an alias is a
        # decision about a specific string rather than a derivation.
        self.aliases: dict[str, int] = {
            a.artwork_name: a.master_title_id
            for a in db.query(TitleAlias)
                       .filter(TitleAlias.marketplace == marketplace).all()
        }

        # What we actually sent to the marketplace -> which design it was.
        # The strongest signal there is, and it needs no reasoning about
        # suffixes or truncation.
        self.remote: dict[str, int] = {}
        rows = (
            db.query(UploadTracking.remote_title, SavedPoster.master_title_id)
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .filter(UploadTracking.remote_title.isnot(None))
              .all()
        )
        for remote_title, master_id in rows:
            if not remote_title or not master_id:
                continue
            key = normalise(remote_title)
            # A key claimed by two different designs is ambiguous and is
            # dropped rather than resolved by whichever came last.
            if key in self.remote and self.remote[key] != master_id:
                self.remote[key] = 0
            else:
                self.remote.setdefault(key, master_id)

        # Our own title list, for listings we never sent (the hand-uploaded
        # back catalogue) — mapped to a LIST so collisions stay visible.
        self.titles: dict[str, list[int]] = {}
        for tid, title in db.query(MasterTitle.id, MasterTitle.title).all():
            if not title:
                continue
            self.titles.setdefault(normalise(title), []).append(tid)

    def lookup(self, artwork_name: str) -> tuple[Optional[int], Optional[str]]:
        """
        Which design is this sale for?

        Returns (master_title_id, how) — or (None, None) when nothing
        matched exactly enough to be worth asserting.
        """
        if not artwork_name:
            return None, None

        # ── 1 · An alias you set. Nothing below may override it. ────────
        if artwork_name in self.aliases:
            return self.aliases[artwork_name], "alias"

        target = normalise(artwork_name)
        if not target:
            return None, None

        # ── 2 · The exact title we told the marketplace to use ──────────
        hit = self.remote.get(target)
        if hit:
            return hit, "exact"

        # ── 3 · The name alone, once the suffix is stripped ─────────────
        name, _marker = split_suffix(artwork_name)
        name_key = normalise(name)
        if not name_key:
            return None, None

        candidates = self.titles.get(name_key) or []
        if len(candidates) == 1:
            return candidates[0], "name"
        if len(candidates) > 1:
            # Two designs whose titles normalise identically. Refusing to
            # choose is the point: picking one would be a coin toss
            # recorded as a fact.
            return None, None

        # ── 4 · Truncated names ─────────────────────────────────────────
        # The marketplace cuts at 100 characters, so a stored title may
        # merely START with what we can see. Accepted only when exactly one
        # candidate matches and the visible part is long enough to mean
        # something — a short prefix would match half the library.
        if len(name_key) >= 20:
            prefixed = [
                ids[0] for key, ids in self.titles.items()
                if len(ids) == 1 and key.startswith(name_key)
            ]
            if len(prefixed) == 1:
                return prefixed[0], "suffix"

        return None, None


def _parse_day(raw) -> Optional[date]:
    """A stored day, or None. Blank or unreadable means NO cutoff, which
    never hides anything and is the safe direction to be wrong in."""
    if raw is None:
        return None
    if isinstance(raw, date):
        return raw
    text_value = str(raw).strip()[:10]
    if not text_value:
        return None
    try:
        return date.fromisoformat(text_value)
    except ValueError:
        return None


def _start_date(db: Session):
    """The SITE-WIDE start date (`earnings_start_date`), or None. Only the
    fallback now: use `start_dates(db)` to ask about a row."""
    from ..pipeline import get_setting
    return _parse_day(get_setting(db, "earnings_start_date"))


class StartDates:
    """
    Where our own trading starts, PER ACCOUNT — the one place that decides it.

    A row's start date is its account's `sales_start_on` if set, else the
    site-wide `earnings_start_date`, else none. Per account because the
    owner runs two reused FineArtAmerica accounts that started on different
    days (2026-12-08): one shared date either hid three months of real
    travel sales or let the old quotes account's sales through.

    An account whose own value is set but unreadable gets NO cutoff rather
    than the site-wide one: the owner meant this account to have its own
    date, and hiding nothing is the safe way to be wrong.

    Built once (one query) and asked many times, so the matcher's loop and
    the two SQL screens never query per row.
    """

    def __init__(self, site: Optional[date], by_account: dict):
        self.site = site
        # account id -> its own day, or None for "set but unreadable".
        # Accounts with no own value are simply absent.
        self.by_account = by_account

    def for_account(self, account_id) -> Optional[date]:
        if account_id in self.by_account:
            return self.by_account[account_id]
        return self.site

    def sql_ours(self):
        """
        An SQL condition, true for ledger rows that are NOT previous
        business. The same rule as `is_previous_business`, written for a
        WHERE clause: `occurred_at.date() < day` is `occurred_at < midnight`.
        """
        from sqlalchemy import and_, or_
        acct, when = LedgerEntry.account_id, LedgerEntry.occurred_at
        parts = []
        for account_id, day in self.by_account.items():
            parts.append(and_(acct == account_id, when >= _midnight(day))
                         if day else acct == account_id)
        rest = (acct.notin_(list(self.by_account)) if self.by_account
                else sa_true())
        parts.append(and_(rest, when >= _midnight(self.site))
                     if self.site else rest)
        return or_(*parts)


def _midnight(day: date):
    # The stored occurred_at is compared as written, and the matcher compares
    # its .date() — so the SQL edge must be that same naive midnight, or the
    # queue and the matcher disagree about rows on the boundary day.
    return datetime.combine(day, datetime.min.time())


def start_dates(db: Session) -> StartDates:
    """Read every account's own start date and the site-wide fallback."""
    from sqlalchemy import String, type_coerce
    rows = (
        db.query(UploadAccount.id,
                 # Read as text so a hand-typed bad value reaches _parse_day
                 # instead of crashing the Date converter on the way out.
                 type_coerce(UploadAccount.sales_start_on, String))
          .filter(UploadAccount.sales_start_on.isnot(None))
          .all()
    )
    by_account = {}
    for account_id, raw in rows:
        if raw is None or not str(raw).strip():
            continue                       # blank = not set = fallback
        by_account[account_id] = _parse_day(raw)
    return StartDates(_start_date(db), by_account)


def is_previous_business(entry: LedgerEntry, starts) -> bool:
    """
    Is this row from before we started, and therefore not ours to name?

    Kept as a named function rather than an inline comparison because THREE
    places need the same answer — the matcher, the unmatched work queue, and
    the WHAT SOLD table on the Earnings screen. That sentence was written
    before the third one existed: WHAT SOLD ignored the date for a week and
    kept listing the previous owner's albums (2026-09-10). All three read
    `start_dates(db)` now (per account since 2026-12-08). A rule written three times is a rule that drifts, and
    a rule CLAIMED in three places while living in two is worse.

    A row with no date is NEVER previous business. Refusing to classify
    something we cannot date is the same instinct as the matcher refusing to
    guess: an unmatched row is visible and fixable, while one wrongly filed
    as history is invisible.
    """
    # `starts` is the StartDates for every account; a bare date (or None)
    # is still accepted and applies to every row.
    starts_on = (starts.for_account(entry.account_id)
                 if isinstance(starts, StartDates) else starts)
    if starts_on is None or entry.occurred_at is None:
        return False
    when = entry.occurred_at
    return (when.date() if hasattr(when, "date") else when) < starts_on


def match_entry(db: Session, entry: LedgerEntry,
                index: Optional[MatchIndex] = None) -> bool:
    """Attribute one ledger row. True if it now points at a design."""
    if entry.entry_type not in ("sale", "refund") or not entry.artwork_name:
        return False
    idx = index or MatchIndex(db, entry.marketplace)
    # Previous business is imported and counted, never matched. See the note
    # on MatchIndex.starts for why the date rides on the index.
    if is_previous_business(entry, idx.starts):
        return False
    title_id, how = idx.lookup(entry.artwork_name)
    if not title_id:
        return False
    entry.master_title_id = title_id
    entry.match_method = how
    return True


def rematch_unmatched(db: Session, *, marketplace: Optional[str] = None) -> int:
    """
    Try again on everything currently unattributed.

    Run after an alias is added — which is what makes one correction apply
    to every past sale of that design, not just the next one.
    """
    q = db.query(LedgerEntry).filter(
        LedgerEntry.master_title_id.is_(None),
        LedgerEntry.entry_type.in_(("sale", "refund")),
        LedgerEntry.artwork_name.isnot(None),
    )
    if marketplace:
        q = q.filter(LedgerEntry.marketplace == marketplace)

    entries = q.all()
    if not entries:
        return 0

    # One index per marketplace, reused across every row.
    indexes: dict[str, MatchIndex] = {}
    fixed = 0
    for entry in entries:
        idx = indexes.get(entry.marketplace)
        if idx is None:
            idx = indexes[entry.marketplace] = MatchIndex(db, entry.marketplace)
        if match_entry(db, entry, idx):
            fixed += 1
    return fixed


def add_alias(
    db: Session, *, marketplace: str, artwork_name: str,
    master_title_id: int, by: str = "",
) -> int:
    """
    Record a manual match and apply it everywhere.

    Returns how many previously unmatched rows it resolved — which is the
    useful feedback, because one correction on a design that has sold ten
    times fixes all ten.
    """
    existing = (
        db.query(TitleAlias)
          .filter(TitleAlias.marketplace == marketplace,
                  TitleAlias.artwork_name == artwork_name)
          .first()
    )
    if existing:
        existing.master_title_id = master_title_id
        existing.created_by = by or existing.created_by
    else:
        db.add(TitleAlias(marketplace=marketplace, artwork_name=artwork_name,
                          master_title_id=master_title_id, created_by=by))
    db.flush()
    return rematch_unmatched(db, marketplace=marketplace)


def unmatched_summary(db: Session, limit: int = 200) -> list[dict]:
    """
    The work queue: one entry per distinct product name, not per sale.

    Grouped because ten sales of one design are ONE decision. A list of
    individual sales would ask you the same question ten times.
    """
    from sqlalchemy import func

    # PREVIOUS BUSINESS IS NOT WORK. Sales from before our start date can
    # never match a design we own, so listing them would fill this queue with
    # decisions nobody can make — and a queue you cannot finish is one that
    # stops being read, which is how a real unmatched sale would go unnoticed.
    # Per account, as one SQL condition: StartDates.sql_ours.
    ours = start_dates(db).sql_ours()

    rows = (
        db.query(
            LedgerEntry.marketplace,
            LedgerEntry.artwork_name,
            func.count(LedgerEntry.id).label("sales"),
            func.min(LedgerEntry.occurred_at).label("first_seen"),
        )
        .filter(LedgerEntry.master_title_id.is_(None),
                LedgerEntry.entry_type == "sale",
                LedgerEntry.artwork_name.isnot(None))
        .filter(ours)
        .group_by(LedgerEntry.marketplace, LedgerEntry.artwork_name)
        .order_by(func.count(LedgerEntry.id).desc())
        .limit(limit)
        .all()
    )
    return [
        {"marketplace": m, "artwork_name": name, "sales": int(n or 0),
         "first_seen": first.isoformat() if first else None}
        for m, name, n, first in rows
    ]
