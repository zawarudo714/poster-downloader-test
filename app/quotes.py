"""
The quote posters' side of the site (quote_engine/BUILD_PLAN.md Part 2, 2026-12-07).

The `render` service (render/quotes_runner.py) renders every quote with the
locked engine and leaves each finished one in the shared data folder:

    <QUOTES_DIR>/ready.csv             one whole line per finished quote version
    <QUOTES_DIR>/ready/<id>.v<ver>/    four full-size files, two 1200 px previews, meta.json
    <QUOTES_DIR>/requests/<id>.newlook a re-render the approve page asks for (written HERE)
    <QUOTES_DIR>/runner_status.json    what the renderer is doing (shown on the approve page)

This module is NEW only where quotes add something travel does not do. The
rest is travel's code, called (reuse table in BUILD_PLAN.md):
  * files go to the Storage Box through storage_remote.write_bytes, at the
    project's `storage_layout` (export.py's folder layout and safe() name);
  * each quote is a MasterTitle with two SavedPosters (W and B), each with a
    ProcessedImage waiting on Approve Artwork (review_status 'pending');
  * approving goes through api_review_decide, ensure_upload_rows and the
    node's /upload/claim, exactly as travel; this module only widens a
    decision to the quote's other colour and turns RE-RENDER into a request.

`import_ready` is one tick of backups._scheduler_loop (every 60 s). It is
idempotent and restart-safe: a quote version counts as imported when its
ProcessedImage row exists, and that row is written only after every file is
on the Storage Box. A failed push leaves nothing behind but the files, and
is tried again next tick; it never stops the quotes after it.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy.orm import Session

from .config import BACKUPS_DIR
from .models import MasterTitle, ProcessedImage, Project, SavedPoster, User

log = logging.getLogger("uvicorn.error")

# /app/data/quotes in the web container (docker-compose: ./data:/app/data;
# the render service sees the same folder as /data/quotes).
QUOTES_DIR = Path(os.environ.get("QUOTES_DIR") or (BACKUPS_DIR.parent / "quotes"))
PROJECT_SLUG = "quotes"
COLOURS = (("W", "white"), ("B", "black"))
FULL_KINDS = ("{c}.jpg", "{c}-text.png")
# 'parked': a quote set aside after 3 re-renders. The limit was removed on
# 2026-12-08 (owner); none were parked then. The status is still read so an
# old row would show, not vanish.
PARKED = "parked"
# One tick stops STARTING new quotes after this long, so the backups and the
# other jobs of the scheduler loop are never kept waiting by a big backlog.
TICK_BUDGET_S = 40
RUN = 50        # quotes per half-run of the W/B rotation (DECISIONS.md "Upload")


# ═════════════════════════════════════════════════════════════════════════
#  NAMES
# ═════════════════════════════════════════════════════════════════════════

def safe(name: str, limit: int = 90) -> str:
    """The shop folder name. A COPY of quote_engine/FAA-engine/export.py's
    safe(), because the engine is not inside this repo or its image; the
    test tools/test_quotes_site.py compares the two on real titles, so the
    copies cannot drift unseen."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", name).strip().rstrip(".")
    return name if len(name) <= limit else name[:limit].rsplit(" ", 1)[0].rstrip(" -–,")


def upload_seq_for(number: int, variant: str) -> int:
    """
    The place of one poster in the upload queue (owner, DECISIONS.md
    "Upload"). Runs of 50 quotes = 100 uploads: the first half is Q1W Q2B
    Q3W ... Q50B, the second half the other colours rotated by one, Q2W Q3B
    ... Q50W Q1B. No two posters of one colour touch, inside a run or across
    runs (a run ends on B, the next starts on W).
    """
    n = int(number)
    run, k = divmod(n - 1, RUN)
    first_colour = "W" if k % 2 == 0 else "B"
    if variant == first_colour:
        pos = k
    else:
        pos = RUN + (k - 1) % RUN
    return run * 2 * RUN + pos + 1


def poster_id_of(poster: SavedPoster) -> str:
    """The engine's poster id, kept in source_url as 'quote:<id>'."""
    src = poster.source_url or ""
    return src[len("quote:"):] if src.startswith("quote:") else ""


def project(db: Session) -> Optional[Project]:
    return db.query(Project).filter_by(slug=PROJECT_SLUG).first()


# ═════════════════════════════════════════════════════════════════════════
#  READING WHAT THE RENDERER LEFT
# ═════════════════════════════════════════════════════════════════════════

def ready_lines(base: Path = None) -> list[dict]:
    """Every WHOLE line of ready.csv. A last line with no newline is being
    written right now and is left for the next tick."""
    path = (base or QUOTES_DIR) / "ready.csv"
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return []
    if not text.endswith("\n"):
        text = text[:text.rfind("\n") + 1]
    import csv
    import io
    return [r for r in csv.DictReader(io.StringIO(text)) if r.get("id") and r.get("folder")]


def runner_status(base: Path = None) -> dict:
    """runner_status.json, or {} when the renderer has never written one."""
    try:
        return json.loads(((base or QUOTES_DIR) / "runner_status.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# ═════════════════════════════════════════════════════════════════════════
#  THE IMPORTER (one scheduler tick)
# ═════════════════════════════════════════════════════════════════════════

def _admin_user(db: Session) -> Optional[User]:
    """The poster rows need a user; the owner's admin account, like his own
    picks (routes/admin.py). No worker is ever attributed, so no pay."""
    return (db.query(User).filter(User.role == "admin")
              .order_by(User.id.asc()).first())


def _imported(db: Session, proj: Project) -> dict[int, int]:
    """{quote number: highest version imported}, one query. Posters that are deleted do not count: after a restart
    (quotes_restart.py) a quote's versions begin at 1 again."""
    from sqlalchemy import func
    rows = (db.query(MasterTitle.external_id, func.max(ProcessedImage.attempt))
              .join(SavedPoster, SavedPoster.master_title_id == MasterTitle.id)
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(MasterTitle.project_id == proj.id, SavedPoster.deleted_at.is_(None))
              .group_by(MasterTitle.external_id).all())
    return {int(n): int(v or 0) for n, v in rows if n is not None}


def _drop_full_size(folder: Path) -> None:
    """The server keeps only the previews (and meta.json) once the Storage
    Box holds the files."""
    for p in folder.glob("*"):
        if p.name.startswith("preview-") or p.name == "meta.json":
            continue
        try:
            p.unlink()
        except OSError:
            pass


def storage_problem(db: Session, proj: Project) -> str:
    """
    Why the importer must not push, or ''. Travel keeps its Storage Box
    sign-in as TRAVEL's own settings (storage_remote.py's module note), so a
    new project starts with none — and storage_remote then quietly writes to
    a local folder on the server that the node can never see. Refused here
    instead, and said on the approve page, until the quotes project has a
    Storage Box host (or a local folder is set on purpose, as the tests do).
    """
    from . import pipeline as P
    from . import storage_remote
    if storage_remote.has_box(db, proj):         # its own sign-in, or travel's (one box; storage_remote._settings)
        return ""
    local = str(P.get_setting(db, "storage_local_root", project=proj) or "")
    if local != str(P.DEFAULTS.get("storage_local_root")):
        return ""
    return ("The quote posters have no Storage Box set (Settings, this project: "
            "storage host, user, password). Nothing is imported until it is.")


def _newest(lines: list) -> dict[str, int]:
    """{poster id: its highest finished version}."""
    newest: dict[str, int] = {}
    for r in lines:
        newest[r["id"]] = max(newest.get(r["id"], 0), int(r.get("version") or 1))
    return newest


def waiting_import(db: Session, proj: Project, base: Path = None) -> int:
    """
    Finished quotes the importer has still to bring in, by its own rule.
    The renderer's `ready` is NOT this: it counts every version ever
    finished, and the Pipeline page showed it as "waiting to be imported"
    (1,064 with 979 quotes rendered; owner, 2026-12-10).
    """
    lines = ready_lines(base or QUOTES_DIR)
    done, newest, n = _imported(db, proj), _newest(lines), 0
    for r in lines:
        try:
            number, version = int(r["number"]), int(r.get("version") or 1)
        except (TypeError, ValueError):
            continue
        n += version > done.get(number, 0) and version >= newest[r["id"]]
    return n


def import_ready(db: Session, *, base: Path = None, budget_s: float = TICK_BUDGET_S) -> dict:
    """
    Import every finished quote version not yet on the site. Returns counts
    for the log and the tests: imported, failed, skipped (an older version
    of a quote that already has a newer one).
    """
    base = base or QUOTES_DIR
    out = {"imported": 0, "failed": 0, "skipped": 0, "errors": []}
    lines = ready_lines(base)
    if not lines:
        return out
    proj = project(db)
    if proj is None or not proj.is_active:
        return out
    try:
        out["no_look_left"] = apply_rerender_failures(db, proj, base)
    except Exception as e:                          # noqa: BLE001 — never blocks importing
        db.rollback()
        log.warning("Quote re-render failures not applied (tried again next tick): %s", e)
    try:
        out["retired"] = retire_unwanted(db, proj, base)
    except Exception as e:                          # noqa: BLE001 — never blocks importing
        db.rollback()
        log.warning("Unwanted quote posters not taken off (tried again next tick): %s", e)
    try:
        out["colour_words"] = fix_colour_words(db, proj, base)
    except Exception as e:                          # noqa: BLE001 — never blocks importing
        db.rollback()
        log.warning("Quote descriptions not checked for colours (tried again next tick): %s", e)
    problem = storage_problem(db, proj)
    if problem:
        out["blocked"] = problem
        return out
    done = _imported(db, proj)
    # The newest version of each quote wins; an older line still waiting is
    # never imported over it (a v1 whose push kept failing must not come
    # back as current after v2 landed).
    newest = _newest(lines)
    try:
        out["catalogue"] = apply_catalogue(db, proj, base)
    except Exception as e:                          # noqa: BLE001 — never blocks importing
        db.rollback()
        log.warning("Quote catalogue update failed (tried again next tick): %s", e)
    started = time.monotonic()
    for r in lines:
        try:
            number, version = int(r["number"]), int(r.get("version") or 1)
        except (TypeError, ValueError):
            continue
        folder = base / "ready" / r["folder"]
        if version <= done.get(number, 0) or version < newest[r["id"]]:
            if version > done.get(number, 0):
                out["skipped"] += 1          # older than a newer render of it
            # Full-size files left by a restart between commit and clean-up,
            # or by an older version nobody will import: one stat per line.
            if (folder / f"{r['id']}-white.jpg").exists():
                _drop_full_size(folder)
            continue
        if time.monotonic() - started > budget_s:
            break
        try:
            import_one(db, proj, r, folder)
            db.commit()
            done[number] = version
            out["imported"] += 1
            _drop_full_size(folder)
        except Exception as e:                  # noqa: BLE001 — one quote never blocks the rest
            db.rollback()
            out["failed"] += 1
            out["errors"].append(f"{r.get('folder')}: {e}")
            log.warning("Quote import failed for %s (retried next tick): %s", r.get("folder"), e)
    return out


def import_one(db: Session, proj: Project, line: dict, folder: Path) -> MasterTitle:
    """One ready folder → the Storage Box, then the rows. Raises on any
    failure, BEFORE any row is written."""
    from . import pipeline as P
    from .review_cache import clear as clear_review_cache
    from .storage_remote import write_bytes
    from .timeutil import local_today

    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    pid = line["id"]
    number = int(line["number"])
    version = int(line.get("version") or 1)
    ledger = meta.get("ledger") or {}
    row = meta.get("row") or {}
    descs = meta.get("descriptions") or {}
    folder_title = (ledger.get("title") or row.get("faa_title") or pid).strip()
    listing = (row.get("faa_title") or folder_title).strip()

    title = (db.query(MasterTitle)
               .filter(P.project_scope(proj.id, default_project_id=P._default_project_id(db)),
                       MasterTitle.external_id == number).first())
    now = datetime.utcnow()
    if title is None:
        # export.py: a new quote gets today's date folder; one that already
        # has a folder keeps it, so N never moves (re-renders replace files).
        title = MasterTitle(
            title=folder_title, external_id=number, marketplace_title=listing,
            project_id=proj.id, status="complete", completed_at=now,
            original_save_date=local_today(),
            title_folder_path=safe(f"{number}. {folder_title}"),
            greenlit_at=now, greenlit_by="quote engine", greenlit_source="quotes")
    folder_date = title.original_save_date or local_today()

    layout = P.get_setting(db, "storage_layout", project=proj)

    def rel(filename: str) -> str:
        return P._render(layout, {
            "date": folder_date.isoformat(), "title_folder": title.title_folder_path,
            "filename": filename, "project": P._path_token(proj.name or proj.slug),
            "project_slug": proj.slug, "site": P._path_token(proj.target_site or "unknown"),
            "username": "", "external_id": number}).replace("\\", "/")

    # 1 · Every file onto the Storage Box first. Streamed from disk, one at
    #     a time, so a 30 MB poster is never held in memory.
    pushed: list[str] = []
    for _v, c in COLOURS:
        for kind in FULL_KINDS:
            name = kind.format(c=c)
            src = folder / f"{pid}-{name}"
            if not src.is_file():
                raise FileNotFoundError(f"{src.name} is missing from {folder.name}")
            pushed.append(write_bytes(db, rel(f"{number}-{name}"), src, project=proj))
        prev = folder / f"preview-{c}.jpg"
        if not prev.is_file():
            raise FileNotFoundError(f"preview-{c}.jpg is missing from {folder.name}")
        # Travel's layout: previews beside the print files, in previews/.
        pushed.append(write_bytes(db, rel(f"previews/{number}-{c}.jpg"), prev, project=proj))
    # The same paths are rewritten by a re-render, so the review screen's
    # local copies must go (review_cache.py's rule).
    clear_review_cache(pushed)

    # 2 · The rows.
    if title.id is None:
        db.add(title)
        db.flush()
    admin = _admin_user(db)
    if admin is None:
        raise RuntimeError("no admin user to own the quote posters")
    posters = {p.variant: p for p in db.query(SavedPoster)
               .filter(SavedPoster.master_title_id == title.id,
                       SavedPoster.deleted_at.is_(None),
                       SavedPoster.variant.isnot(None)).all()}
    if not posters:                                   # new, or scrapped and drawn again: today's catalogue names it
        title.marketplace_title = listing
    from PIL import Image
    for variant, c in COLOURS:
        jpg = folder / f"{pid}-{c}.jpg"
        with Image.open(jpg) as im:                   # the header only
            w, h = im.size
        size = jpg.stat().st_size
        desc = ((descs.get(c) or {}).get("description") or "").strip() or None
        remember_brand_line(base_of(folder), (descs.get(c) or {}).get("brand_line") or "")
        poster = posters.get(variant)
        if poster is None:
            poster = SavedPoster(
                master_title_id=title.id, user_id=admin.id, username=admin.username,
                project_folder=P._path_token(proj.name or proj.slug),
                original_save_date=folder_date, title_folder_path=title.title_folder_path,
                filename=f"{number}-{c}.jpg", source_url=f"quote:{pid}",
                image_source="engine", file_size=size, image_width=w, image_height=h,
                reviewed_at=now, variant=variant,
                upload_seq=upload_seq_for(number, variant))
            db.add(poster)
            db.flush()
        poster.description = desc
        poster.file_size, poster.image_width, poster.image_height = size, w, h
        poster.pipeline_status = "processed"
        # A re-render (version 2+) replaces the picture: every older
        # generation of this poster stops being current, and one still
        # waiting is closed so it never comes back as work.
        for old in (db.query(ProcessedImage)
                      .filter(ProcessedImage.saved_poster_id == poster.id).all()):
            old.is_current = 0
            if (old.review_status or "") in ("pending", "", PARKED):
                old.review_status = "superseded"
        db.add(ProcessedImage(
            saved_poster_id=poster.id, project_id=proj.id,
            storage_path=rel(f"{number}-{c}.jpg"), filename=f"{number}-{c}.jpg",
            file_size=size, output_width=w, output_height=h,
            script_version=f"engine v{version}", processed_by="render",
            is_current=1, review_status="pending",
            preview_path=rel(f"previews/{number}-{c}.jpg"),
            attempt=version, master_path=None))
    db.flush()
    P.recompute_title_status(db, title)
    return title


# ═════════════════════════════════════════════════════════════════════════
#  UPLOAD ORDER: colours take turns, a quote's two colours stay far apart
# ═════════════════════════════════════════════════════════════════════════

# At least this many other posters between a quote's White and Black on the
# account's page (owner, 2026-12-10). Sent to the node with every batch.
PAIR_GAP = 20
# The batch order AIMS this much wider. Every failed upload brings the pairs
# after it one closer; packed at exactly 20, one early failure would end the
# node's batch at 18 of 40, and each new batch is a new sign-in at the shop.
PAIR_GAP_SPARE = 6


def recent_on_account(db: Session, account_id: int, gap: int = None, in_flight: bool = True) -> list[dict]:
    """
    The top of this account's FineArtAmerica page, oldest first: the last
    `gap` posters that went live (default: all the order looks at), and every upload that FAILED since the
    oldest of them. A failure counts for its partner (the marketplace
    sometimes keeps an upload the node saw fail) but not as a poster in
    between. `in_flight` adds what another node is uploading right now.
    Account-wide, not per project: the page shows every project in one list.
    """
    from .models import UploadTracking as T
    gap = PAIR_GAP + PAIR_GAP_SPARE if gap is None else gap
    base = (db.query(SavedPoster.master_title_id, SavedPoster.variant, T.uploaded_at, T.failed_at)
              .join(T, T.saved_poster_id == SavedPoster.id)
              .filter(T.account_id == account_id))
    up = (base.filter(T.status == "uploaded", T.uploaded_at.isnot(None))
              .order_by(T.uploaded_at.desc(), T.id.desc()).limit(max(gap, 1)).all())
    since = up[-1][2] if len(up) >= max(gap, 1) else datetime.min
    failed = base.filter(T.failed_at.isnot(None), T.failed_at > since).order_by(T.failed_at, T.id).all()
    entry = lambda r, live: {"master_id": r[0], "variant": r[1], "live": live}
    timed = [(r[2], entry(r, True)) for r in reversed(up)] + [(r[3], entry(r, False)) for r in failed]
    out = [e for _, e in sorted(timed, key=lambda x: x[0])]
    if in_flight:
        out += [entry(r, False) for r in base.filter(T.status == "uploading").order_by(T.id).all()]
    return out


def order_spaced(pool: list, recent: list, up=(), gap: int = None, take: int = None) -> list:
    """
    The order posters go live in. `pool` = tuples starting (quote, variant),
    in the order they should go if nothing were in the way; `recent` = what
    recent_on_account gives. Two HARD rules, never traded for speed:

      1. never the same colour as the last live poster (2026-12-10: failed
         uploads left two Blacks in a row at the end of a batch);
      2. never within `gap` live posters of the quote's other colour.

    Among what is allowed, a quote whose other colour is already up goes
    first, once it is PAIR_GAP_SPARE further away than it must be; closer than
    that only when nothing else can go. Nothing allowed = the order ends there
    and the rest waits for more quotes. A poster with no colour (travel) is never held.
    worker_service/uploader.pick_next keeps the same two rules on the node.
    """
    gap = PAIR_GAP if gap is None else gap
    pool, recent, up, out = list(pool), list(recent), set(up), []
    while pool and (take is None or len(out) < take):
        i = None
        for wide in (gap + PAIR_GAP_SPARE, gap):
            near, between, last = {}, 0, None
            for e in reversed(recent):
                near.setdefault(e["master_id"], set()).add(e["variant"])
                if e["live"]:
                    last = e["variant"] if between == 0 else last
                    between += 1
                    if between >= wide:
                        break
            free = [k for k, it in enumerate(pool)
                    if not it[1] or (it[1] != last and not (near.get(it[0], set()) - {it[1], None}))]
            if free:
                i = next((k for k in free if pool[k][0] in up), free[0])
                break
        if i is None:
            break
        pick = pool.pop(i)
        out.append(pick)
        up.add(pick[0])
        recent.append({"master_id": pick[0], "variant": pick[1], "live": True})
    return out


def _half_up(db: Session, account_id: int, titles: set) -> set:
    """Of these quotes, the ones with a colour already live on this account."""
    from .models import UploadTracking
    live = {t for (t,) in db.query(SavedPoster.master_title_id)
              .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
              .filter(UploadTracking.account_id == account_id, UploadTracking.status == "uploaded",
                      SavedPoster.variant.isnot(None))}
    return live & set(titles)


def alternate_colours(db: Session, rows: list, account_id: int, proj, recent: list = None) -> list:
    """The claim's candidates (tracking, poster, title, picture), already in
    upload_seq order, re-picked for the order they go live in (order_spaced)."""
    if recent is None:
        recent = recent_on_account(db, account_id)
    pool = [(r[1].master_title_id, r[1].variant, r) for r in rows]
    return [x[2] for x in order_spaced(pool, recent, _half_up(db, account_id, {x[0] for x in pool}))]


# ── How many more quotes to approve (owner, 2026-12-10) ─────────────────
# MEASURED 2026-12-10: 49 uploads in 195 minutes; 5 of 54 tries failed.
MINUTES_PER_UPLOAD = 4
SPARE_FOR_FAILURES = 0.10


def approve_more(db: Session, account, proj, now: datetime = None) -> dict:
    """
    How many more quotes to approve so the NEXT daily run can fill the day:
        more      quotes still to approve (0 = enough are ready)
        limit     the account's uploads a day
        before    "10:00 tomorrow", "10:00 today"; "tomorrow" with no daily run
        spacing   True when posters wait but the spacing lets none go up now

    Plays the rest of today, then the next run, with the real order
    (order_spaced) on the real queue: the spacing keeps some second colours
    back, so a day of 100 needs more than 50 quotes. Asks for 10% more
    than the limit, because some uploads fail.
    """
    import math
    from . import pipeline as P
    from .timeutil import to_local
    now = now or datetime.utcnow()
    quota, run = P.account_quota(db, account, now=now), P.upload_run_state(db, account, now=now)
    queue = P.quotes_queue(db, account.id, proj)
    flying = [(q, v) for q, v, st in queue if st == "uploading"]
    waiting = [(q, v) for q, v, st in queue if st != "uploading"]
    up = _half_up(db, account.id, {q for q, _, _ in queue})
    recent = recent_on_account(db, account.id, in_flight=False)

    rest = quota["remaining"] if run["open"] else len(flying)
    if run["open"] and run["closes_at"]:
        left = int((run["closes_at"] - now).total_seconds() // 60 // MINUTES_PER_UPLOAD)
        rest = min(rest, max(left, len(flying)))
    pool = [(q, v, k) for k, (q, v) in enumerate(flying + waiting)]
    today = order_spaced(pool, recent, up, take=rest)
    gone = {x[2] for x in today}
    pool = [x for x in pool if x[2] not in gone]
    recent2 = recent + [{"master_id": q, "variant": v, "live": True} for q, v, _ in today]
    up2 = up | {x[0] for x in today}

    goal = math.ceil(quota["limit"] * (1 + SPARE_FOR_FAILURES))

    def fills(n):
        new = [(-1 - k, v, None) for k in range(n) for v in (("W", "B") if k % 2 == 0 else ("B", "W"))]
        return len(order_spaced(pool + new, recent2, up2, take=goal)) >= goal
    lo, hi = 0, goal + 1                    # `goal` new quotes always do: one colour of each, taking turns
    while lo < hi:
        mid = (lo + hi) // 2
        lo, hi = (lo, mid) if fills(mid) else (mid + 1, hi)

    before = "tomorrow"
    if run["on"] and run["next_at"]:
        same_day = to_local(run["next_at"]).date() == to_local(now).date()
        before = f"{run['at']} {'today' if same_day else 'tomorrow'}"
    return {"more": lo, "limit": quota["limit"], "before": before,
            "spacing": bool(waiting) and not flying and not order_spaced(waiting, recent, up, take=1)}


# ═════════════════════════════════════════════════════════════════════════
#  ENGINE PACKAGE CHANGES: titles, descriptions, brand, take-downs
# ═════════════════════════════════════════════════════════════════════════
#
# A new engine package can change finished quotes (HANDOFF.md; 2026-12-08:
# 1,234 shop titles got the author's full name, descriptions v3, 222 quotes
# left the catalogue). The render service applies the package once and leaves
# two files here; this applies them to the site, each time one changes:
#   listing.csv   number, quote_id, id, colourway, title, description, brand_line
#   takedown.csv  quote_id, number, why
# Already-queued uploads pick the new title up by themselves: the claim
# renders the title again (pipeline.claim_upload_items).

SITE_STATE = "site_state.json"
BRAND_LINE = "brand_line.txt"


def base_of(folder: Path) -> Path:
    return folder.parent.parent                  # <base>/ready/<folder>


def _state(base: Path) -> dict:
    try:
        return json.loads((base / SITE_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _save_state(base: Path, st: dict) -> None:
    tmp = base / (SITE_STATE + ".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    os.replace(tmp, base / SITE_STATE)


def remember_brand_line(base: Path, line: str) -> None:
    """The engine's ONE fixed brand paragraph (holds {brand}); kept so every listing, old or new, uses the latest."""
    line = (line or "").strip()
    if not line:
        return
    p = base / BRAND_LINE
    try:
        if p.exists() and p.read_text(encoding="utf-8") == line:
            return
        p.write_text(line, encoding="utf-8")
    except OSError:
        pass


def brand_paragraph(db: Session, proj, base: Path = None) -> str:
    """The brand paragraph to add under every description, or '' (HANDOFF.md: no brand name set → description
    alone; never type the brand into the engine). The name is the setting `quotes_brand`."""
    from . import pipeline as P
    brand = str(P.get_setting(db, "quotes_brand", project=proj) or "").strip()
    if not brand:
        return ""
    try:
        line = ((base or QUOTES_DIR) / BRAND_LINE).read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return line.replace("{brand}", brand)


def _csv_rows(p: Path) -> list[dict]:
    import csv
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def apply_catalogue(db: Session, proj, base: Path) -> dict:
    """listing.csv and takedown.csv onto the quotes already on the site, each time one of them changes."""
    from . import pipeline as P
    st = _state(base)
    got = {"retitled": 0, "redescribed": 0, "taken_down": 0, "live_to_take_down": 0}
    titles = None

    def by_number():
        return {t.external_id: t for t in db.query(MasterTitle).filter(
            P.project_scope(proj.id, default_project_id=P._default_project_id(db)))}

    lst = base / "listing.csv"
    if lst.exists() and st.get("listing") != lst.stat().st_mtime_ns:
        titles = by_number()
        for r in _csv_rows(lst):
            t = titles.get(int(r["number"])) if (r.get("number") or "").isdigit() else None
            if t is None:
                continue
            new_title = (r.get("title") or "").strip()
            if new_title and t.marketplace_title != new_title:
                t.marketplace_title = new_title
                got["retitled"] += 1
            remember_brand_line(base, r.get("brand_line") or "")
            variant = {"white": "W", "black": "B"}.get(r.get("colourway"))
            poster = (db.query(SavedPoster).filter(SavedPoster.master_title_id == t.id,
                                                   SavedPoster.variant == variant,
                                                   SavedPoster.deleted_at.is_(None)).first())
            desc = (r.get("description") or "").strip() or None
            if poster is not None and desc and poster.description != desc:
                poster.description = desc
                got["redescribed"] += 1
        db.commit()
        st["listing"] = lst.stat().st_mtime_ns

    td = base / "takedown.csv"
    if td.exists() and st.get("takedown") != td.stat().st_mtime_ns:
        titles = titles or by_number()
        rows = {int(r["number"]): r for r in _csv_rows(td) if (r.get("number") or "").isdigit()}
        now = datetime.utcnow()
        live = []
        for number, r in rows.items():
            t = titles.get(number)
            if t is None:
                continue
            why = f"Taken out of the catalogue by the engine package: {r.get('why') or ''}"[:2000]
            for poster in db.query(SavedPoster).filter(SavedPoster.master_title_id == t.id,
                                                      SavedPoster.deleted_at.is_(None)):
                if _take_down(db, poster, why, now, live):
                    got["taken_down"] += 1
            P.recompute_title_status(db, t)
        db.commit()
        got["live_to_take_down"] = len(live)
        st["live_to_take_down"] = sorted(set(st.get("live_to_take_down", [])) | set(live))
        if live:
            log.warning("Quote listings to take down on the marketplace by hand: %s", live)
        st["takedown"] = td.stat().st_mtime_ns
    _save_state(base, st)
    return got


def _take_down(db: Session, poster: SavedPoster, why: str, now, live: list, by: str = "engine package") -> bool:
    """Never upload a quote that left the catalogue. One already live is listed for the owner (FAA listings are
    deleted by hand; nothing here deletes on the marketplace). True when this changed something."""
    from .models import UploadTracking
    changed, is_live = False, False
    for tr in db.query(UploadTracking).filter(UploadTracking.saved_poster_id == poster.id):
        if tr.status == "uploaded":
            is_live = True
            live.append(tr.remote_title or tr.remote_id or f"poster {poster.id}")
        elif tr.status in ("pending", "failed", "relist"):
            tr.status = "skipped"
            changed = True
    if is_live:
        return changed
    if poster.pipeline_status != "unusable":
        poster.pipeline_status = "unusable"
        poster.unusable_reason = why
        poster.unusable_at = now
        poster.unusable_by = by
        changed = True
    for pi in db.query(ProcessedImage).filter(ProcessedImage.saved_poster_id == poster.id,
                                              ProcessedImage.is_current == 1):
        if pi.review_status != "unusable":
            pi.review_status = "unusable"
            changed = True
    return changed


# ═════════════════════════════════════════════════════════════════════════
#  THE APPROVE PAGE'S DECISIONS
# ═════════════════════════════════════════════════════════════════════════

def partner_current(db: Session, poster: SavedPoster) -> Optional[ProcessedImage]:
    """The current picture of the quote's OTHER colour, or None."""
    if not poster.variant:
        return None
    other = (db.query(SavedPoster)
               .filter(SavedPoster.master_title_id == poster.master_title_id,
                       SavedPoster.id != poster.id,
                       SavedPoster.deleted_at.is_(None),
                       SavedPoster.variant.isnot(None)).first())
    if other is None:
        return None
    return (db.query(ProcessedImage)
              .filter(ProcessedImage.saved_poster_id == other.id,
                      ProcessedImage.is_current == 1).first())


def widen_to_pairs(db: Session, decisions: list) -> list:
    """
    One approval covers both colours (owner, DECISIONS.md "Review"), and DROP
    removes both. The page sends the colour on screen; this adds the same
    decision for the other colour's current picture, so travel's own approve
    and unusable code handles each poster. Decisions on posters with no
    colourway pass through untouched.
    """
    out, seen = [], set()
    for item in decisions:
        pid = item.get("processed_id")
        if pid in seen:
            continue
        seen.add(pid)
        out.append(item)
        if item.get("action") not in ("approve", "unusable"):
            continue
        processed = db.query(ProcessedImage).filter_by(id=pid).first()
        poster = (db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
                  if processed else None)
        other = partner_current(db, poster) if poster else None
        if other is not None and other.id not in seen \
                and (other.review_status or "") in ("pending", ""):
            seen.add(other.id)
            out.append({**item, "processed_id": other.id})
    return out


# ═════════════════════════════════════════════════════════════════════════
#  AVOID, PER QUOTE (owner 2026-12-08, quote_engine/DECISIONS.md)
# ═════════════════════════════════════════════════════════════════════════
# On RE-RENDER he ticks what he dislikes about that poster; that quote never
# gets it again. Per quote only, never site-wide. The list lives in
# <QUOTES_DIR>/avoid.json (written only here); the renderer passes it to the
# engine as the `avoid` column on every render of that quote, since the
# engine keeps no memory of it. "previous" is the list before the last
# re-render: when the engine finds no look left, the old poster comes back
# and the list goes back to "previous".
AVOID_FILE, MENU_FILE, NOLOOK_FILE = "avoid.json", "avoid_menu.json", "rerender_failed.csv"
_TOKEN = re.compile(r"^[a-z]+:[a-z0-9_.\-]+$")
MAX_TOKENS = 300


def _avoid_store(base: Path) -> dict:
    try:
        d = json.loads((base / AVOID_FILE).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def avoid_of(pid: str, base: Path = None) -> list:
    return list((_avoid_store(base or QUOTES_DIR).get(pid) or {}).get("tokens") or [])


def clean_tokens(tokens) -> list:
    """Only well-formed part:value tokens, lower case, each once, in order."""
    out = []
    for t in tokens or []:
        t = "".join(str(t).split()).lower()
        if _TOKEN.match(t) and t not in out:
            out.append(t)
    return out[:MAX_TOKENS]


def _save_avoid(base: Path, store: dict) -> None:
    base.mkdir(parents=True, exist_ok=True)
    tmp = base / (AVOID_FILE + ".tmp")
    tmp.write_text(json.dumps(store, indent=1, sort_keys=True), encoding="utf-8")
    os.replace(tmp, base / AVOID_FILE)


def set_avoid(pid: str, avoid, base: Path = None) -> None:
    """One re-render of `pid`: remember the list before it, then the new one
    (None = unchanged). Raises OSError before the request is written."""
    base = base or QUOTES_DIR
    store = _avoid_store(base)
    old = list((store.get(pid) or {}).get("tokens") or [])
    new = old if avoid is None else clean_tokens(avoid)
    if not old and not new and pid not in store:
        return                                   # nothing to remember
    store[pid] = {"tokens": new, "previous": old}
    _save_avoid(base, store)


def avoid_menu(base: Path = None) -> list:
    """Every avoidable part, as the engine's `avoid.py menu` prints it (the
    renderer copies it once per package). [] before the first package that
    has it."""
    try:
        m = json.loads(((base or QUOTES_DIR) / MENU_FILE).read_text(encoding="utf-8"))
        return m if isinstance(m, list) else []
    except (OSError, ValueError):
        return []


_engine_avoid = {}


def _engine_parts(look: dict, base: Path) -> list:
    """The engine's own avoid.parts() for a poster rendered before posters
    recorded their parts (imported from the locked package, never copied).
    [] when the package has no avoid.py."""
    path = base / "engine" / "engine" / "avoid.py"
    try:
        key = (str(path), path.stat().st_mtime)
    except OSError:
        return []
    mod = _engine_avoid.get(key)
    if mod is None:
        import importlib.util
        import sys
        spec = importlib.util.spec_from_file_location("faa_engine_avoid", path)
        mod = importlib.util.module_from_spec(spec)
        before = list(sys.path)
        sys.modules.pop("sigfonts", None)        # avoid.py's helper: read again with a new package
        try:
            spec.loader.exec_module(mod)
        finally:
            # avoid.py puts the engine's folder first on the import path; its render.py, server.py and the rest
            # must never answer the site's own imports
            sys.path[:] = before
        _engine_avoid.clear()
        _engine_avoid[key] = mod
    return list(mod.parts(look))


def key_words(row: dict) -> list:
    """The word(s) the engine sets apart: the batch row's `emph` ("a, b" for
    two) and `emph2`, as make_posters.py reads them. Only a word that is in
    the quote: for one that is not, the engine picks its own, which the site
    cannot know, so it names none (owner 2026-12-09: "how am I supposed to
    find it")."""
    raw = [x for x in re.split(r"[,;|]", str(row.get("emph") or "")) if x.strip()]
    raw += [str(row.get("emph2") or "")]
    in_quote = {re.sub(r"\W", "", w).lower() for w in str(row.get("quote") or "").split()}
    out = []
    for w in raw[:2]:
        w = w.strip().strip(".,;:!?\"'“”‘’")
        key = re.sub(r"\W", "", w).lower()
        if key and key in in_quote and w not in out:
            out.append(w)
    return out


def look_parts(db: Session, processed_ids: list, base: Path = None) -> dict:
    """What a quote's posters are made of, for the tick menu: {parts: [{token,
    part, name}] (both colours, each token once), avoided: the quote's list,
    keywords: the word(s) set apart, see key_words}.
    From the ready folder's meta.json: the engine's `look_parts` when the
    poster has it, else avoid.parts() of its raw `look`."""
    base = base or QUOTES_DIR
    parts, seen, pid_seen, keywords = [], set(), "", []
    for pi in (db.query(ProcessedImage).filter(ProcessedImage.id.in_(list(processed_ids or []))).all()):
        poster = db.query(SavedPoster).filter_by(id=pi.saved_poster_id).first()
        pid = poster_id_of(poster) if poster else ""
        if not pid:
            continue
        pid_seen = pid_seen or pid
        try:
            meta = json.loads((base / "ready" / f"{pid}.v{int(pi.attempt or 1)}" / "meta.json")
                              .read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        keywords = keywords or key_words(meta.get("row") or {})
        for row in (meta.get("manifest") or {}).values():
            got = []
            try:
                if row.get("look_parts"):
                    got = json.loads(row["look_parts"])
                elif row.get("look"):
                    got = _engine_parts(json.loads(row["look"]), base)
            except Exception as e:                  # noqa: BLE001 — a menu without parts, never a 500
                log.warning("Quote look parts unreadable for %s: %s", pid, e)
            for x in got:
                if isinstance(x, dict) and x.get("token") and x["token"] not in seen:
                    seen.add(x["token"])
                    parts.append({k: x.get(k, "") for k in ("token", "part", "name")})
    return {"parts": parts, "avoided": avoid_of(pid_seen, base) if pid_seen else [], "keywords": keywords}


def apply_rerender_failures(db: Session, proj: Project, base: Path = None) -> int:
    """A re-render that gave no new version (rerender_failed.csv, written by
    the renderer): the quote's pictures are back on the approve page as they
    were, and its avoid list goes back to what it was before that re-render
    (the engine: "offer the owner a shorter list"). Each line once."""
    import csv
    from . import pipeline as P
    base = base or QUOTES_DIR
    path = base / NOLOOK_FILE
    if not path.exists():
        return 0
    st = _state(base)
    applied = set(st.get("nolook_applied") or [])
    recent = list(st.get("nolook_recent") or [])
    store, store_changed, n = _avoid_store(base), False, 0
    with open(path, encoding="utf-8-sig", newline="") as f:
        lines = [r for r in csv.DictReader(f) if r.get("id")]
    for r in lines:
        key = f"{r['id']}|{r.get('at', '')}"
        if key in applied:
            continue
        posters = (db.query(SavedPoster)
                     .filter(SavedPoster.source_url == f"quote:{r['id']}",
                             SavedPoster.deleted_at.is_(None)).all())
        title = None
        for poster in posters:
            pics = (db.query(ProcessedImage).filter(ProcessedImage.saved_poster_id == poster.id)
                      .order_by(ProcessedImage.id.desc()).all())
            if not pics or any(p.is_current for p in pics) or (pics[0].review_status or "") != "rerun":
                continue                     # a newer version came in, or it was decided meanwhile
            pics[0].is_current, pics[0].review_status = 1, "pending"
            title = title or db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            n += 1
        entry = store.get(r["id"])
        if entry is not None and entry.get("tokens") != entry.get("previous"):
            entry["tokens"] = list(entry.get("previous") or [])
            store_changed = True
        if title is not None:
            P.recompute_title_status(db, title)
            recent.append({"number": title.external_id, "title": title.title, "why": r.get("why", ""),
                           "at": r.get("at", "")})
        applied.add(key)
    if store_changed:
        _save_avoid(base, store)
    db.commit()                                  # the rows first: a crash here retries the line next tick
    st["nolook_applied"] = sorted(applied)
    st["nolook_recent"] = recent[-20:]
    _save_state(base, st)
    return n


def request_rerender(db: Session, processed: ProcessedImage, *, by: str,
                     base: Path = None, avoid=None) -> str:
    """
    RE-RENDER on the approve page: both colours get a new look from the
    engine (`newlook`). Writes requests/<poster id>.newlook for the renderer
    and takes both pictures out of the queue ('rerun', not current) until
    the new version is imported. There is no limit on how often: the owner
    re-renders until he likes it (2026-12-08, quote_engine/DECISIONS.md:
    the 3-re-render park rule was "not ideal with scenarios like this").
    `avoid`: the quote's whole avoid list as the tick menu left it (None =
    the page sent none: the list stays as it is). Written BEFORE the request,
    so the renderer never takes the request with the old list.
    Returns 'requested'. Raises OSError if the request file cannot be
    written, before anything is changed.
    """
    base = base or QUOTES_DIR
    poster = db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
    pics = [processed]
    other = partner_current(db, poster) if poster else None
    if other is not None:
        pics.append(other)
    now = datetime.utcnow()
    pid = poster_id_of(poster) if poster else ""
    if not pid:
        raise OSError("this poster has no engine id, so it cannot be re-rendered")
    # The partner colour's decision comes second in the same save, its
    # picture already taken out by the first: the list was set then, and its
    # "previous" (what a failure goes back to) must stay the one before it.
    if not ((processed.review_status or "") == "rerun" and not processed.is_current):
        set_avoid(pid, avoid, base)
    req = base / "requests"
    req.mkdir(parents=True, exist_ok=True)
    tmp = req / f".{pid}.newlook.tmp"
    tmp.write_text(pid, encoding="utf-8")
    os.replace(tmp, req / f"{pid}.newlook")
    for p in pics:
        p.review_status = "rerun"
        p.is_current = 0
        p.reviewed_at, p.reviewed_by = now, by
    return "requested"


# ═════════════════════════════════════════════════════════════════════════
#  NO HIGHLIGHTED KEY WORD, NO PLUM, NO GREEN (owner, 2026-12-12 and 2026-12-16)
# ═════════════════════════════════════════════════════════════════════════
# The owner re-rendered mostly because the key word set apart "doesn't sound
# right". From 2026-12-12 the renderer avoids `group:highlight` on every quote
# (render/quotes_runner.ALWAYS_AVOID). A poster rendered before that, still
# waiting for the owner or for its upload, is taken off and re-rendered:
# requests/bulk/<id>.newlook, which the renderer takes after the owner's own
# requests, most popular quote first. A quote with a colour on the shop or
# uploading is left as it is (the owner: the shop keeps its posters).
#
# NO PLUM AND NO GREEN (owner, 2026-12-16: "i dont like the pink color ...
# remove it, together with the green color"): the same two halves. The
# renderer avoids `ink:plum` and `ink:green` on every quote, and a waiting
# poster that SHOWS one is re-rendered through requests/bulk-colour/ (its own
# folder: "already re-rendered once for this reason" is asked per reason, and
# nearly every quote has been through requests/bulk/). Shows, not "was given":
# MEASURED 2026-12-16, 4 in 10 posters given one of them print nothing in it.
BULK_DIR, BULK_DONE_DIR = Path("requests") / "bulk", Path("requests") / "bulk-done"
COLOUR_DIR, COLOUR_DONE_DIR = Path("requests") / "bulk-colour", Path("requests") / "bulk-colour-done"
# NO PALE RED (owner, 2026-12-16, of a salmon credit on black: "Remove the light red color from the pool as well").
# The engine's red is three tones: a deep red on white, rust on black, and rust lightened to salmon for small text on
# black. Only the salmon is taken off here. The engine of 2026-12-16 never draws it (rust on large type, cream on small).
RED_DIR, RED_DONE_DIR = Path("requests") / "bulk-red", Path("requests") / "bulk-red-done"
# NO OLD SCRIPT FONT (owner, 2026-12-16, of Yesteryear, the "George Carlin" font, and its look-alike Norican: "fully
# gone"). The engine of that day has neither; a script there is only the author's signature, in four other faces.
SIG_DIR, SIG_DONE_DIR = Path("requests") / "bulk-signature", Path("requests") / "bulk-signature-done"
OLD_SCRIPTS = ("yesteryear", "norican")
# NO FIRST LINE IN ANOTHER FONT (owner, 2026-12-17, of Einstein's "A human being": "remove this type where the first
# line is a different font"). The engine's `lx:open`, a design for long quotes. Asked of the recorded look, not of what
# prints: MEASURED that day, 27 waiting posters had it and about 20 showed it, none approved yet, so all are re-rendered.
LINE_DIR, LINE_DONE_DIR = Path("requests") / "bulk-firstline", Path("requests") / "bulk-firstline-done"
# Engine ink name -> its hue band in degrees (white and black posters, the lightened small text too). The renderer's
# half is quotes_runner.ALWAYS_AVOID; tools/test_quotes_no_highlight.py holds the two together.
BANNED_INKS = {"plum": (280, 350), "green": (75, 170), "red": (4, 26)}
# reason -> (request folder, done folder, what reviewed_by says)
RETIRE = {"highlight": (BULK_DIR, BULK_DONE_DIR, "no highlights (2026-12-12)"),
          "colour": (COLOUR_DIR, COLOUR_DONE_DIR, "no plum or green (2026-12-16)"),
          "red": (RED_DIR, RED_DONE_DIR, "no light red (2026-12-16)"),
          "signature": (SIG_DIR, SIG_DONE_DIR, "signature font (2026-12-16)"),
          "firstline": (LINE_DIR, LINE_DONE_DIR, "no first line in another font (2026-12-17)")}
_look_seen: dict = {}                            # (poster id, version, colour) -> its look tokens, read once
_ink_seen: dict = {}                             # the same key -> the banned ink it shows, or ""
_script_seen: dict = {}                          # (poster id, version) -> does it print an old script font


def _look_tokens(pid: str, version: int, colour: str, base: Path = None) -> Optional[list]:
    """The tokens of this poster's look: the parts the engine recorded (look_parts), else avoid.parts() of its raw
    look, the same rule look_parts() shows the owner. None = nothing to read."""
    base = base or QUOTES_DIR
    key = (pid, int(version or 1), colour)
    if key not in _look_seen:
        try:
            meta = json.loads((base / "ready" / f"{pid}.v{key[1]}" / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        manifest = meta.get("manifest") or {}
        toks = None
        for name, row in manifest.items():
            if colour not in str(name).lower() and len(manifest) > 1:
                continue
            try:
                got = (json.loads(row["look_parts"]) if row.get("look_parts")
                       else _engine_parts(json.loads(row["look"]), base) if row.get("look") else [])
                toks = [x["token"] for x in got] or None
            except (KeyError, TypeError, ValueError):
                toks = None
        _look_seen[key] = toks
    return _look_seen[key]


def is_highlighted(pid: str, version: int, colour: str, base: Path = None) -> Optional[bool]:
    """Does this poster set a key word apart? True when its look parts hold `group:highlight` (the rule the
    2026-12-12 count used: 4,436 of 4,556 rendered). None = nothing to read: the poster stays where it is."""
    toks = _look_tokens(pid, version, colour, base)
    return None if toks is None else "group:highlight" in toks


def has_open_line(pid: str, version: int, colour: str, base: Path = None) -> bool:
    """Was this poster designed with its first line in another font (the look part `lx:open`)? Nothing to read = False."""
    return "lx:open" in (_look_tokens(pid, version, colour, base) or ())


def _prints_hue(path: Path, band: tuple, dark_paper: bool, pale: bool = False) -> bool:
    """Does this preview hold type or line work in that hue band? Counted at 600 px, where a one-ink poster gives at
    most 8 such pixels and a credit set in the colour gives hundreds (MEASURED 2026-12-16). On black paper only what is
    lighter than the paper counts: some black papers lean blue-green themselves (27 false finds in the first dry run).
    `pale`: only light, washed tones of the hue (salmon, not rust). MEASURED 2026-12-16 on 436 red designs: 218 print
    it (48 pixels or more), 218 do not (8 or fewer), and none of 600 posters in other inks."""
    from PIL import Image, ImageChops
    with Image.open(path) as im:
        im.draft("RGB", (600, 600))
        im = im.convert("RGB")
        im.thumbnail((600, 600))
        h, sat, val = im.convert("HSV").split()
    lo, hi = (round(x * 255 / 360) for x in band)
    hit = ImageChops.multiply(h.point([255 if lo <= i <= hi else 0 for i in range(256)]),
                              sat.point([255 if (60 <= i <= 125 if pale else i >= 33) else 0 for i in range(256)]))
    hit = ImageChops.multiply(hit, val.point([255 if i >= (170 if pale else 70 if dark_paper else 45) else 0
                                             for i in range(256)]))
    return hit.histogram()[255] >= 20


def _new_engine(pid: str, version: int, base: Path) -> bool:
    """Was this version drawn by the engine of 2026-12-16 or later? Every look records a script face, and the engines
    before it had only OLD_SCRIPTS. Asked for the pale red: the new engine sets big type in rust, whose soft edges in a
    preview counted as salmon on 3 of 15 (MEASURED 2026-12-16), and it refuses the salmon itself (qa:palered)."""
    try:
        meta = json.loads((base / "ready" / f"{pid}.v{version}" / "meta.json").read_text(encoding="utf-8"))
        faces = {json.loads(r["look"]).get("script") for r in meta["manifest"].values()}
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        return False
    return bool(faces - {None, ""}) and not faces & set(OLD_SCRIPTS)


def banned_ink(pid: str, version: int, colour: str, base: Path = None) -> str:
    """The banned second colour this poster SHOWS ('plum', 'green', 'red' = the pale red, black posters only), or ''. No preview to look at: the look's word
    for it counts, so a poster is never kept only because it could not be seen."""
    base = base or QUOTES_DIR
    key = (pid, int(version or 1), colour)
    if key not in _ink_seen:
        toks = _look_tokens(pid, version, colour, base)
        if toks is None:
            return ""
        ink = next((i for i in BANNED_INKS if f"ink:{i}" in toks), "")
        if ink == "red" and (colour != "black" or _new_engine(pid, key[1], base)):
            ink = ""        # red on white paper is the deep one: kept; the new engine draws rust or cream, never salmon
        if ink:
            try:
                path = base / "ready" / f"{pid}.v{key[1]}" / f"preview-{colour}.jpg"
                ink = ink if _prints_hue(path, BANNED_INKS[ink], colour == "black", ink == "red") else ""
            except OSError:
                return ink
        _ink_seen[key] = ink
    return _ink_seen[key]


def has_old_script(pid: str, version: int, base: Path = None) -> bool:
    """Does this version print one of the two old script fonts? Read from the raw look (the same for both colours).
    Every look records a script face; it is printed only in a signature, in the two script text styles, in the sign
    layout's small words, and in a book page's date line, which is there only when the quote has a speaker or a date
    (MEASURED 2026-12-16: 97 waiting book pages recorded one, six looked at printed none).
    Nothing to read = False: the poster stays where it is."""
    base = base or QUOTES_DIR
    key = (pid, int(version or 1))
    if key not in _script_seen:
        try:
            meta = json.loads((base / "ready" / f"{pid}.v{key[1]}" / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        hit, said = False, meta.get("row") or {}
        for row in (meta.get("manifest") or {}).values():
            try:
                lk = json.loads(row["look"])
            except (KeyError, TypeError, ValueError):
                continue
            st, nl = lk.get("st") or {}, lk.get("nl") or {}
            hit = hit or (nl.get("small") in OLD_SCRIPTS
                          or lk.get("script") in OLD_SCRIPTS
                          and (lk.get("cred") == "sig" or lk.get("layout") == "signature"
                               or lk.get("treatment") in ("scriptcaps", "scriptword"))
                          or lk.get("layout") == "stack" and st.get("dstyle") == "script"
                          and st.get("dscript") in OLD_SCRIPTS and "D" in str(st.get("rec"))
                          and bool(said.get("speaker") or said.get("date")))
        _script_seen[key] = hit
    return _script_seen[key]


def retire_unwanted(db: Session, proj: Project, base: Path = None, *, dry: bool = False,
                    budget_s: float = 20) -> dict:
    """Every quote whose current poster sets a key word apart, shows a banned colour, an old script font or a first line in another font, and is still waiting (approve
    page or upload queue): both colours out ('rerun', not current) and a bulk re-render request. `dry`: count only
    (Diagnostics). Returns {queued, kept_on_shop, again, highlight, colour, red, signature, firstline}: the last five split `queued` by reason;
    `again` = (quote, reason) re-rendered for that reason once and STILL so (an engine fault: never queued twice, so
    it cannot loop; Diagnostics names them)."""
    from . import pipeline as P
    from .models import UploadTracking
    base = base or QUOTES_DIR
    out = {"queued": 0, "kept_on_shop": 0, "again": [], "highlight": 0, "colour": 0, "red": 0, "signature": 0, "firstline": 0}
    rows = (db.query(ProcessedImage, SavedPoster)
              .join(SavedPoster, SavedPoster.id == ProcessedImage.saved_poster_id)
              .filter(ProcessedImage.project_id == proj.id, ProcessedImage.is_current == 1,
                      ProcessedImage.review_status.in_(("pending", "approved")),
                      SavedPoster.deleted_at.is_(None), SavedPoster.variant.isnot(None)).all())
    by_quote: dict = {}
    for pi, sp in rows:
        by_quote.setdefault(sp.master_title_id, []).append((pi, sp))
    on_shop = {t for (t,) in (db.query(SavedPoster.master_title_id)
                              .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
                              .filter(UploadTracking.status.in_(("uploaded", "uploading"))).distinct().all())}
    now, started = datetime.utcnow(), time.monotonic()
    for title_id, pics in by_quote.items():
        colours = {sp.variant: (pi, sp) for pi, sp in pics}
        seen = [(poster_id_of(sp), pi.attempt, dict(COLOURS)[sp.variant], base) for pi, sp in colours.values()]
        inks = {banned_ink(*x) for x in seen} - {""}
        why = ("highlight" if any(is_highlighted(*x) for x in seen)
               else "colour" if inks - {"red"} else "red" if inks
               else "signature" if any(has_old_script(p_, v_, b_) for p_, v_, _c, b_ in seen)
               else "firstline" if any(has_open_line(*x) for x in seen) else "")
        if not why:
            continue
        if title_id in on_shop:
            out["kept_on_shop"] += 1
            continue
        pid = seen[0][0]
        if not pid:
            continue
        req, done_dir, by = base / RETIRE[why][0], base / RETIRE[why][1], RETIRE[why][2]
        if done_dir.exists() and any(done_dir.glob(f"{pid}.*")):
            out["again"].append((pid, why))
            # MEASURED 2026-12-18: Tolkien "Roads Go Ever On" and Maas "Thorns and All" came back the same because the
            # engine found no look without the removed part ("sparse" on every layout), so apply_rerender_failures
            # put the OLD poster back on the approve page. A removed look must never wait: drop both colours, as
            # the approve page's "unusable" does (owner: "find out", 2026-12-18). Never queued again: no loop.
            if not dry:
                for _pi, sp in colours.values():
                    _take_down(db, sp, f"No new design without it: {by}. The engine found no other look.", now, [],
                               by=by)
                title = db.query(MasterTitle).filter_by(id=title_id).first()
                if title is not None:
                    P.recompute_title_status(db, title)
                db.commit()
            continue
        if not dry and time.monotonic() - started > budget_s:     # a first tick can have ~2,000: the rest next tick
            out["later"] = out.get("later", 0) + 1
            continue
        out["queued"] += 1
        out[why] += 1
        if dry:
            continue
        req.mkdir(parents=True, exist_ok=True)
        tmp = req / f".{pid}.newlook.tmp"
        tmp.write_text(pid, encoding="utf-8")
        os.replace(tmp, req / f"{pid}.newlook")
        for pi, _sp in colours.values():
            pi.review_status, pi.is_current = "rerun", 0
            pi.reviewed_at, pi.reviewed_by = now, by
        title = db.query(MasterTitle).filter_by(id=title_id).first()
        if title is not None:
            P.recompute_title_status(db, title)
        db.commit()                              # per quote: a crash leaves the rest for the next tick
    return out


# ── A DESCRIPTION NAMES ONLY A COLOUR THE POSTER PRINTS (owner, 2026-12-17, of "the author's name in plum" on an
# all-black Pride and Prejudice poster). The engine gives nearly every look a second colour and its description says
# the credit is set in it, but several layouts (captions, diagonal, tower, ledger ...) print their credit in the text
# colour. MEASURED that day over 859 such posters: 321 print none of it, and a preview holds either under 5 pixels of
# the colour or 60 and more, never between.
_COLOUR_WORDS = {"red": ("oxblood red", "rust red"), "blue": ("navy blue", "steel blue"),
                 "green": ("bottle green", "sage green"), "ochre": ("ochre brown", "gold"),
                 "plum": ("plum", "mauve"), "teal": ("deep teal", "sea green")}      # the engine's describe.ACCENT
_ACCENT_HUE = {"red": (0, 26), "blue": (195, 250), "green": (75, 170), "ochre": (26, 48), "plum": (280, 350),
               "teal": (160, 200)}
_NAME_IN = re.compile(r"(?P<before>, with |\bwith )(?:the author's name|the character and author names) in (?P<colour>"
                      + "|".join(w for ws in _COLOUR_WORDS.values() for w in ws) + r")(?P<after> and |, |\.)")
_accent_seen: dict = {}                          # (poster id, version, colour, ink) -> does its preview print that ink


def _prints_accent(pid: str, version: int, colour: str, ink: str, base: Path) -> bool:
    """Does the preview show this second colour? No preview to look at = True: the words stay."""
    from PIL import Image, ImageChops
    key = (pid, int(version or 1), colour, ink)
    if key not in _accent_seen:
        try:
            with Image.open(base / "ready" / f"{pid}.v{key[1]}" / f"preview-{colour}.jpg") as im:
                im.draft("RGB", (600, 600))
                im = im.convert("RGB")
        except OSError:
            return True
        im.thumbnail((600, 600))
        h, sat, val = im.convert("HSV").split()
        lo, hi = (round(x * 255 / 360) for x in _ACCENT_HUE[ink])
        hit = ImageChops.multiply(h.point([255 if lo <= i <= hi else 0 for i in range(256)]),
                                  sat.point([255 if i >= (90 if ink == "ochre" else 45) else 0 for i in range(256)]))
        hit = ImageChops.multiply(hit, val.point([255 if i >= (90 if colour == "black" else 45) else 0
                                                 for i in range(256)]))
        _accent_seen[key] = hit.histogram()[255] >= 20
    return _accent_seen[key]


def without_name_colour(text: str) -> str:
    """The description without "the author's name in <colour>"; the rest of its sentence stays."""
    return _NAME_IN.sub(lambda m: "." if m["after"] == "." else m["before"], text, count=1)


def fix_colour_words(db: Session, proj: Project, base: Path = None, *, budget_s: float = 20) -> int:
    """Every waiting poster whose description names a colour it does not print loses those words (each import tick, so
    new renders and new engine packages are covered too). A poster on the shop or uploading is left: the shop keeps
    the text it was sent. Returns how many were changed."""
    from sqlalchemy import or_
    from .models import UploadTracking
    base = base or QUOTES_DIR
    sent = db.query(UploadTracking.saved_poster_id).filter(UploadTracking.status.in_(("uploaded", "uploading")))
    rows = (db.query(SavedPoster, ProcessedImage.attempt)
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.project_id == proj.id, ProcessedImage.is_current == 1,
                      SavedPoster.deleted_at.is_(None), SavedPoster.variant.isnot(None),
                      or_(SavedPoster.description.like("%author's name in %"),
                          SavedPoster.description.like("%author names in %")),
                      ~SavedPoster.id.in_(sent)).all())
    n, started = 0, time.monotonic()
    for sp, version in rows:
        m = _NAME_IN.search(sp.description)
        if not m:
            continue
        ink = next(i for i, ws in _COLOUR_WORDS.items() if m["colour"] in ws)
        if _prints_accent(poster_id_of(sp), version, dict(COLOURS)[sp.variant], ink, base):
            continue
        sp.description = without_name_colour(sp.description)
        n += 1
        if time.monotonic() - started > budget_s:
            break                                # the rest next tick
    if n:
        db.commit()
    return n


def rerendering_quotes(db: Session, proj: Project) -> int:
    """Quotes with a re-render asked and no new version yet: a 'rerun' picture and no current one. The one count
    the approve page, the Pipeline page and the Live status panel all show."""
    from sqlalchemy import func
    return (db.query(func.count(func.distinct(SavedPoster.master_title_id)))
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.project_id == proj.id, SavedPoster.deleted_at.is_(None),
                      ProcessedImage.review_status == "rerun",
                      ~SavedPoster.id.in_(db.query(ProcessedImage.saved_poster_id)
                                            .filter(ProcessedImage.is_current == 1)))
              .scalar() or 0)


def page_counts(db: Session, proj: Project) -> dict:
    """What the approve page's start screen says beside the renderer status."""
    from sqlalchemy import func
    def count(*cond):
        return (db.query(func.count(func.distinct(SavedPoster.master_title_id)))
                  .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
                  .filter(ProcessedImage.project_id == proj.id,
                          SavedPoster.deleted_at.is_(None), *cond).scalar() or 0)
    rerendering = rerendering_quotes(db, proj)
    return {"parked": count(ProcessedImage.review_status == PARKED,
                            ProcessedImage.is_current == 1),
            "rerendering": rerendering,
            "waiting_import": waiting_import(db, proj),
            # Re-renders with no look left in the last 2 days (the old poster
            # came back), the newest last. `at` is the renderer's local time.
            "no_look_left": [r for r in (_state(QUOTES_DIR).get("nolook_recent") or [])
                             if str(r.get("at") or "") >= (datetime.now() - timedelta(days=2)).isoformat()][-5:],
            "storage_problem": storage_problem(db, proj)}
