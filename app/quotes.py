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
from datetime import datetime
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
# A quote re-rendered this many times without being approved parks itself
# instead of asking again (owner, DECISIONS.md "Review": "about 3").
# Version 1 is the first render, so version 1 + 3 is the last one asked for.
MAX_RERENDERS = 3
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
    """{quote number: highest version imported}, one query."""
    from sqlalchemy import func
    rows = (db.query(MasterTitle.external_id, func.max(ProcessedImage.attempt))
              .join(SavedPoster, SavedPoster.master_title_id == MasterTitle.id)
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(MasterTitle.project_id == proj.id)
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
    problem = storage_problem(db, proj)
    if problem:
        out["blocked"] = problem
        return out
    done = _imported(db, proj)
    # The newest version of each quote wins; an older line still waiting is
    # never imported over it (a v1 whose push kept failing must not come
    # back as current after v2 landed).
    newest: dict[str, int] = {}
    for r in lines:
        newest[r["id"]] = max(newest.get(r["id"], 0), int(r.get("version") or 1))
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
#  UPLOAD ORDER: the colours always take turns
# ═════════════════════════════════════════════════════════════════════════

def last_on_account(db: Session, account_id: int) -> tuple:
    """
    What sits at the top of this account's FineArtAmerica page right now:
    (variant, quote) of the last poster that went live, plus the quote of
    the last FAILED upload when that came after it. A failure counts because
    the marketplace sometimes keeps an upload the node saw fail, so its
    partner must not follow it either. Account-wide, not per project: the
    page shows every project's posters in one list.
    """
    from .models import UploadTracking
    up = (db.query(SavedPoster.variant, SavedPoster.master_title_id, UploadTracking.uploaded_at)
            .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
            .filter(UploadTracking.account_id == account_id,
                    UploadTracking.status == "uploaded",
                    UploadTracking.uploaded_at.isnot(None))
            .order_by(UploadTracking.uploaded_at.desc(), UploadTracking.id.desc())
            .first())
    avoid = set()
    variant = None
    if up:
        variant = up[0]
        if up[0]:
            avoid.add(up[1])
    fail = (db.query(SavedPoster.variant, SavedPoster.master_title_id)
              .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
              .filter(UploadTracking.account_id == account_id,
                      UploadTracking.failed_at.isnot(None),
                      UploadTracking.failed_at > (up[2] if up else datetime.min))
              .order_by(UploadTracking.failed_at.desc(), UploadTracking.id.desc())
              .first())
    if fail and fail[0]:
        avoid.add(fail[1])
    return variant, avoid


def alternate_colours(db: Session, rows: list, account_id: int, proj) -> list:
    """
    The claim's candidates (tracking, poster, title, picture), already in
    upload_seq order, re-picked for the order they go live in.

      0. NEVER A QUOTE'S TWO COLOURS SIDE BY SIDE (owner, 2026-12-08: "they
         should never be side by side, whatever upload failure"). A poster
         is never picked right after its own partner: neither inside this
         batch, nor after the account's last live poster, nor after its last
         failed upload (`last_on_account`). When only partners are left, the
         batch ENDS there and they wait for the next one. A hard rule.
      1. A poster whose partner colour is already up (or going up) comes
         first: "a run cut short sends the missing partner colours first".
      2. Each pick is the first candidate of the OTHER colour than the one
         before it (DECISIONS.md "Upload"); only when no other colour is
         waiting does the same colour follow. A soft rule: it gives way to 0.

    The node keeps rule 0 too, for the gaps a failed upload opens in the
    middle of a batch (worker_service/uploader.pick_next).
    """
    from .models import UploadTracking
    prev, avoid = last_on_account(db, account_id)
    titles = {r[1].master_title_id for r in rows}
    half_up = {t for (t,) in db.query(SavedPoster.master_title_id)
                 .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
                 .filter(SavedPoster.master_title_id.in_(titles),
                         UploadTracking.account_id == account_id,
                         UploadTracking.status.in_(("uploaded", "uploading")))}
    pool = sorted(rows, key=lambda r: 0 if r[1].master_title_id in half_up else 1)   # stable: seq order kept
    out = []
    while pool:
        allowed = [k for k, r in enumerate(pool)
                   if not (r[1].variant and r[1].master_title_id in avoid)]
        if not allowed:
            break                                   # only partners left: they wait
        i = next((k for k in allowed if pool[k][1].variant != prev), allowed[0])
        pick = pool.pop(i)
        out.append(pick)
        prev = pick[1].variant
        avoid = {pick[1].master_title_id} if pick[1].variant else set()
    return out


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


def _take_down(db: Session, poster: SavedPoster, why: str, now, live: list) -> bool:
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
        poster.unusable_by = "engine package"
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


def request_rerender(db: Session, processed: ProcessedImage, *, by: str,
                     base: Path = None) -> str:
    """
    RE-RENDER on the approve page: both colours get a new look from the
    engine (`newlook`). Writes requests/<poster id>.newlook for the renderer
    and takes both pictures out of the queue ('rerun', not current) until
    the new version is imported. A quote already re-rendered MAX_RERENDERS
    times without approval parks itself instead (both 'parked').
    Returns 'requested' or 'parked'. Raises OSError if the request file
    cannot be written, before anything is changed.
    """
    base = base or QUOTES_DIR
    poster = db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
    pics = [processed]
    other = partner_current(db, poster) if poster else None
    if other is not None:
        pics.append(other)
    version = max(int(p.attempt or 1) for p in pics)
    now = datetime.utcnow()
    if version >= 1 + MAX_RERENDERS:
        for p in pics:
            p.review_status = PARKED
            p.reviewed_at, p.reviewed_by = now, by
        return "parked"
    pid = poster_id_of(poster) if poster else ""
    if not pid:
        raise OSError("this poster has no engine id, so it cannot be re-rendered")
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


def page_counts(db: Session, proj: Project) -> dict:
    """What the approve page's start screen says beside the renderer status."""
    from sqlalchemy import func
    def count(*cond):
        return (db.query(func.count(func.distinct(SavedPoster.master_title_id)))
                  .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
                  .filter(ProcessedImage.project_id == proj.id,
                          SavedPoster.deleted_at.is_(None), *cond).scalar() or 0)
    rerendering = count(ProcessedImage.review_status == "rerun",
                        ~SavedPoster.id.in_(db.query(ProcessedImage.saved_poster_id)
                                              .filter(ProcessedImage.is_current == 1)))
    return {"parked": count(ProcessedImage.review_status == PARKED,
                            ProcessedImage.is_current == 1),
            "rerendering": rerendering, "max_rerenders": MAX_RERENDERS,
            "storage_problem": storage_problem(db, proj)}
