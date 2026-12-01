"""
User-facing routes (file kept named worker.py to preserve internal layout;
URLs / UI no longer say "worker").

Endpoints:
    GET  /                  → user dashboard
    GET  /worker            → same dashboard, explicit (admins can use it)
    GET  /api/state         → JSON state poll
    GET  /api/master        → paginated master browse (read-only; for selecting)
    POST /pull_next         → claim next N pending master titles
    POST /select_titles     → claim a set of master title ids (manual select)
    POST /release           → release untouched claims back to pending
    POST /lock/{master_id}  → set active locked title; returns the source link
    POST /unlock            → clear active title
    POST /save_image        → download URL → file under the title's frozen folder
    POST /poster/{id}/delete   → soft-delete a saved poster + remove from disk
    POST /poster/{id}/replace  → replace a saved poster's bytes with a new URL
    POST /title/{id}/complete  → mark master complete
    POST /title/{id}/skip      → mark master skipped (with reason)
    POST /title/{id}/reopen    → revert a complete/skipped master back to in_progress
    POST /revisions/{id}/resolve → resolve own revision (after replace)
    GET  /file_own          → serve own file (for revision preview / inline view)
"""

from __future__ import annotations

import json
import re
import time
from datetime import date as date_type, datetime, timedelta
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import requests
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from ..audit import log as log_activity
from ..auth import require_user
from ..config import (
    DEFAULT_PULL_SIZE, DOWNLOAD_TIMEOUT_S,
    MASTER_PAGE_SIZE, MAX_DOWNLOAD_BYTES, MAX_PULL_SIZE,
    SOFT_LIMIT_PER_TITLE,
)
from ..db import get_db
from ..models import (ActivityLog, DELETION_VERDICT_PREFIX, MasterTitle,
                      Project, Revision, SavedPoster, User)
# `get_setting` IS IMPORTED HERE, AT MODULE LEVEL, AND ON PURPOSE.
#
# Four functions used to import it locally instead. A local import binds the
# name for the WHOLE function, so the module-level one becomes invisible and
# any use ABOVE the import line raises UnboundLocalError — which is exactly
# how v130 shipped and broke every paste-a-URL save. One import at the top
# cannot do that, and preflight's undefined-name check found the fifth
# instance of it before this deploy rather than after.
from ..pipeline import (get_setting, picture_can_change, resolve_project,
                        search_text, take_out_of_pipeline,
                        phrasing_cache_key as P_phrasing_cache_key,
                        search_phrasings as P_search_phrasings)
from ..projects import (
    active_project, allowed_projects, remember_project, scope_titles,
    set_project_cookie,
)
from ..timeutil import fmt_local, local_today
from ..parsing import IMAGE_EXT_RE, filename_for, folder_name_for, sanitize
from ..templating import templates
from ..rejected_originals import remove_picture_file
from ..utils import (
    count_live_posters_for_master, count_titles_worked_today, live_poster_counts,
    live_flag_title_ids, pictures_awaiting_your_look,
    count_user_saves_for_date, count_user_saves_for_week,
    saved_poster_folder, saved_poster_path, title_folder_for,
)


router = APIRouter()


# ── Helpers ──────────────────────────────────────────────────────────────────

# ── Project scoping ──────────────────────────────────────────────────────────

def _my_projects(db: Session, user: User):
    """
    Every project this worker is allowed to touch. Used for the switcher and
    for permission checks — NOT for scoping the queue. See _worker_project().

    A worker with no assignment falls back to the default project, so the
    existing install keeps working untouched.
    """
    return allowed_projects(db, user)


def _may_touch(db: Session, user: User, title) -> bool:
    """
    Is this title in a project this worker is allowed to work in?

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    Every route that HANDS OUT a title scopes it — `pull_next`,
    `select_titles` and `release` all go through `_worker_project` and
    `_scope_to_project`. `go_to_title` also hands out a title (it claims an
    unclaimed one) and did not, so a worker assigned only to MUSIK could
    claim a movie title by id. Nothing in the screen offers such an id, so it
    was never reachable by clicking — but "the caller would never send that"
    is not a guard, and this is the one route that both writes a claim and
    accepts an arbitrary id.

    Checked against PERMITTED projects rather than the ACTIVE one on purpose.
    Scoping to the active project would be tighter and would also break a
    real flow: the flag card that leads here belongs to the worker's own
    poster, which may sit in their other project. Permission is the question
    being asked; "which project am I standing in" is a different one.

    NULL project_id means the DEFAULT project — the same rule the rest of the
    scoping helpers follow, and forgetting it here would lock every worker
    out of all 101,605 imported rows.
    """
    from ..pipeline import _default_project_id

    allowed = {p.id for p in _my_projects(db, user)}
    if not allowed:
        return True                      # unassigned worker: no restriction
    pid = title.project_id or _default_project_id(db)
    return pid in allowed


def _project_ui(db: Session, project_id) -> dict:
    """
    The bits of a project the worker's screen needs to render itself.

    Sent with every title so the front end never assumes a niche: whether to
    show an external source link or the in-page grid, how many images are
    expected, and what this project calls the thing being saved. A third
    project changes these by declaring them, not by editing templates.
    """
    from ..pipeline import SITE_LABELS

    proj = resolve_project(db, project_id)
    return {
        "search_mode":      proj.search_mode,
        "images_per_title": proj.images_per_title,
        "item_noun":        proj.item_noun,
        "item_nouns":       proj.item_noun_plural,
        # The source's NAME, so no button ever names a site this project
        # has never heard of. Sent as a label rather than the raw key
        # because it is displayed, never compared.
        "source_label":     SITE_LABELS.get(proj.source_site, proj.source_site or "the source"),
        # The label for the OUTSIDE-LINK button, derived from where the link
        # actually goes. It used to reuse source_label above — the IN-PAGE
        # grid's source — so travel's Google button read "OPEN BRAVE IMAGE
        # SEARCH" (owner's find, 2026-09-06). Two different sources, two
        # labels, each derived from its own destination.
        "source_link_label": _source_link_label(db, proj),
        # Whether a year is meaningful. Artists have none, films do — and a
        # blank "(N/A)" beside every name is noise the worker learns to
        # ignore, which is how real warnings get ignored too.
        "has_year":         bool(proj.has_year),
        "has_content_type": bool(proj.has_content_type),
    }


def _source_link_label(db: Session, proj) -> str:
    """What the outside-link button should call the place it opens."""
    try:
        from urllib.parse import urlparse
        template = str(get_setting(db, "source_search_url", project=proj) or "")
        host = (urlparse(template).hostname or "").lower()
        if "google" in host:
            return "Google image search"
        if "pinterest" in host:
            return "Pinterest"
        return host.removeprefix("www.") or "the source"
    except Exception:
        return "the source"


def _default_project_id_cached(db: Session):
    """The default project's id — NULL project_id means this one."""
    from ..pipeline import _default_project_id
    return _default_project_id(db)


def _worker_project(request, db: Session, user: User):
    """
    The ONE project a worker is currently standing in.

    ════════════════════════════════════════════════════════════════════════
    WHY NOT "ALL THEIR PROJECTS AT ONCE"
    ════════════════════════════════════════════════════════════════════════
    The first version of this scoped the queue to the UNION of a worker's
    projects, on the theory that they draw from everything assigned to them.
    That was wrong, and wrong in a way that only shows up once a worker has
    two projects:

      · GET pulled a mixture — movie titles interleaved with artists, because
        both number from 1 and the query ordered by external_id across both.
      · Browse All Titles listed 201,133 rows: every movie AND every artist.
      · RETURN UNWORKED handed back titles from a project the worker wasn't
        even looking at.

    The worker's screen has a project switcher and a project name in the
    header. They are IN a project; the queue must mean the same thing the
    header says. Everything worker-facing scopes through here.

    Falls back to their first permitted project so a worker who has never
    switched still gets a coherent queue rather than an empty one.
    """
    proj = active_project(request, db, user)
    if proj is not None:
        return proj
    permitted = _my_projects(db, user)
    return permitted[0] if permitted else None


def _scope_to_project(q, project):
    """Restrict a MasterTitle query to the worker's current project."""
    return scope_titles(q, project)


def _claim_if_free(db: Session, ids: list[int], user: User, now) -> list[int]:
    """
    Claim each title that is STILL pending and unclaimed; return the ids won.

    The check and the write are one UPDATE, so two workers pressing GET at
    the same moment cannot both win a title. Checking the rows already
    loaded was not enough: they were read before the other worker's claim
    landed, so the later writer silently took titles the earlier one had
    just been told were theirs (site audit, 2026-10-29; fixed in v280).
    """
    won: list[int] = []
    for tid in ids:
        hit = (
            db.query(MasterTitle)
              .filter(
                  MasterTitle.id == tid,
                  MasterTitle.status == "pending",
                  MasterTitle.claimed_by_id.is_(None),
              )
              .update({
                  MasterTitle.claimed_by_id:   user.id,
                  MasterTitle.claimed_by_name: user.username,
                  MasterTitle.claimed_at:      now,
                  MasterTitle.status:          "in_progress",
                  MasterTitle.updated_at:      now,
              }, synchronize_session=False)
        )
        if hit:
            won.append(tid)
    return won


def _my_queue(db: Session, user: User, project=None):
    """
    MasterTitle rows claimed by `user` in the project they are standing in.

    Scoped, because a worker covering two niches holding 50 movie titles and
    50 artists should see 50 in each — not 100 interleaved in one list with
    no way to tell which is which.
    """
    return (
        scope_titles(db.query(MasterTitle), project)
          .filter(MasterTitle.claimed_by_id == user.id)
          .order_by(MasterTitle.external_id.asc().nullslast(), MasterTitle.id.asc())
          .all()
    )


def _source_search_url(db: Session, title: str, content_type: Optional[str],
                       project, *, kind: str) -> str:
    # `kind` is REQUIRED, not optional. It used to default to "", and the
    # one call site that forgot it was the OPEN title — the very button the
    # worker presses — so "{title} {kind}" quietly searched the title alone
    # (owner's find, 2026-09-10). Same shape as storage_remote's project=None:
    # an optional argument is a default wearing different clothes, and
    # deleting it turns the next forgotten call into a loud TypeError.
    """
    Where this project's workers go to find source images.

    For travel this is GOOGLE IMAGES, opened in another tab when the Brave
    grid inside the page comes up short. Brave's picture catalogue is the
    thinner of the two — MEASURED by the owner 2026-09-06, by using both —
    so the grid is the first try and this is the backstop.

    Resolves through the per-project settings cascade rather than assuming
    any one site. A project with no outside link returns an empty string,
    meaning "no button".

    One template with `{query}` substituted, and nothing else. A per-site
    branch used to live here for a source that needed two different search
    paths; it went with the project that used it, because a branch nothing
    reaches is a thing the next session has to work out before it can be
    ignored.
    """

    # CAPABILITY FIRST, CONFIGURATION SECOND — the rule survives, only the
    # field it reads has changed.
    #
    # This used to ask "does the project search in-page", and return nothing
    # if it did. That was one field answering two questions, and it broke the
    # moment travel wanted both a Brave grid AND a Google link. It now asks
    # the field that means exactly this and nothing else.
    #
    # The original bug is still worth remembering: a project never overrode
    # source_search_url, inherited a global default belonging to a different
    # niche, and every "Open source" button pointed at a site that had never
    # heard of what the worker was looking for. Asking the setting first is
    # what did that.
    if project is not None and not getattr(project, "has_source_link", 0):
        return ""

    try:
        template = str(get_setting(db, "source_search_url", project=project) or "")
    except Exception:
        template = ""
    if not template:
        return ""

    # ── WHAT THE OUTSIDE SITE IS ASKED FOR ───────────────────────────────
    #
    # Built from `google_query`, the same way the in-page grid builds its
    # own, so the two searches ask for the same thing in the same words. A
    # separate spelling here would mean the Google button quietly looking for
    # something else, which is the hardest kind of difference to notice.
    #
    # Falls back to the plain title when that setting is empty, which is what
    # every project except travel does.
    words = title or ""
    try:
        from ..brave_search import build_queries
        built = build_queries(db, title or "", project=project, kind=kind,
                              template=str(get_setting(
                                  db, "google_query", project=project) or ""))
        if built:
            words = built[0]
    except Exception:
        pass                            # a bad template must not kill the page

    from urllib.parse import quote_plus
    return (template
            .replace("{query}", quote_plus(words))
            .replace("{content_type}", quote_plus(content_type or "")))


def _serialize_master(t: MasterTitle, db: Session) -> dict:
    """
    Compact dict for a title in the worker's queue and for the open title.

    Carries the project's UI declarations (`**_project_ui`) because EVERY
    title the front end renders comes through here. An earlier version added
    those fields to three other payloads and missed this one, so the open
    title fell back to defaults: an "Open source" button pointing at
    another niche's site, no search grid, and "0 posters saved out of 3"
    when the target is 2.

    If a worker-facing dict describes a title, it is built here.
    """
    return _serialize_masters([t], db)[0]


def _serialize_masters(titles, db: Session) -> list:
    """
    `_serialize_master` for a whole queue, with each lookup done once.

    Done per title it was about 4 queries each: humphrey's 4,415-title queue
    took 3.8 s on every 8-second refresh, and Peek worker sat loading
    (MEASURED 2026-12-01). The project settings are the same for every title
    of a project, and the picture counts and flags come in one grouped pass.
    """
    ids = [t.id for t in titles]
    live_counts = live_poster_counts(db, ids)
    flagged = live_flag_title_ids(db, [i for i in ids if live_counts.get(i)])
    ui = {}
    out = []
    for t in titles:
        if t.project_id not in ui:
            ui[t.project_id] = _project_ui(db, t.project_id)
        out.append(_serialized(t, ui[t.project_id], live_counts.get(t.id, 0), flagged))
    return out


def _serialized(t: MasterTitle, project_ui: dict, live: int, flagged: set) -> dict:
    return {
        **project_ui,
        "id": t.id,
        "external_id": t.external_id,
        "title": t.title,
        "year": t.year,
        "content_type": t.content_type,
        "description": (t.description or "")[:300],
        "status": t.status,
        # DERIVED, not read from the stored marker: the red FLAG means an
        # open flag on a picture that still exists. A stale marker on a
        # title with 0 saved kept the tag lit and the worker avoided the
        # title (owner, 2026-09-23). Any admin note still shows as its own
        # ADMIN NOTE pill and banner, so the reminder survives.
        "needs_revision": bool(live) and t.id in flagged,
        "saved_count": live,
        "started": t.started_at is not None,
        "started_date": t.original_save_date.isoformat() if t.original_save_date else None,
        "skip_reason": t.skip_reason or "",
        "complete_comment": t.complete_comment or "",
        "admin_note": t.admin_note or "",
    }


def _serialize_poster(p: SavedPoster) -> dict:
    return {
        "id": p.id,
        "filename": p.filename,
        "title_folder": p.title_folder_path,
        "date": p.original_save_date.isoformat(),
        "size": p.file_size,
        "low_quality_url": bool(p.low_quality_url),
        "image_width": p.image_width,
        "image_height": p.image_height,
        "created_at": fmt_local(p.created_at, "%Y-%m-%d %H:%M"),
    }


def _active_revisions_for_user(db: Session, user: User, project=None):
    """
    Open + awaiting-approval revisions on this user's posters.

    IMPORTANT: we no longer filter out soft-deleted posters here. After the
    round-11 rework, deleting a flagged poster sends the revision to
    awaiting_approval (not auto-resolved), so the worker must still see
    it — otherwise their flag panel goes blank and they lose all signal
    that admin needs to acknowledge. Each row carries a `poster_deleted`
    flag and a `worker_action` so the UI can render a placeholder card
    instead of a broken image.
    """
    import json as _json
    rows = (
        scope_titles(db.query(Revision, SavedPoster, MasterTitle), project)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(
              Revision.status.in_(("open", "awaiting_approval")),
              SavedPoster.user_id == user.id,
          )
          .order_by(Revision.created_at.desc())
          .all()
    )
    out = []
    for (rev, sp, mt) in rows:
        # Hydrate the related-poster details for 'similar'-type revisions.
        # Filter related to live posters only — deleted ones shouldn't take
        # up a card slot in the similar grid; admin sees them differently.
        related = []
        if rev.revision_type == "similar" and rev.related_poster_ids:
            try:
                ids = _json.loads(rev.related_poster_ids)
            except Exception:
                ids = []
            if ids:
                related_rows = (
                    db.query(SavedPoster)
                      .filter(SavedPoster.id.in_(ids), SavedPoster.deleted_at.is_(None))
                      .all()
                )
                for r in related_rows:
                    related.append({
                        "poster_id": r.id,
                        "filename": r.filename,
                        "size": r.file_size,
                    })

        # "Was rejected" = status='open' AND admin_verdict was set (admin pushed back).
        was_rejected = (rev.status == "open" and bool(rev.admin_verdict))

        # Does the FILE still exist? A record can outlive its picture
        # (Atlanta, found 2026-09-18: the file vanished outside the app),
        # and the card then shows a broken thumbnail the worker cannot act
        # on — he has nothing to fix, submits as-is, and the admin rejects,
        # for ever. Named in the payload so the card can SAY it and point
        # at REPLACE FILE, which handles a missing original cleanly.
        file_missing = False
        if sp.deleted_at is None:
            try:
                file_missing = not saved_poster_path(sp).is_file()
            except Exception:
                file_missing = True     # unreadable path is as good as gone

        out.append({
            "revision_id": rev.id,
            "status": rev.status,
            "revision_type": rev.revision_type or "simple",
            "comment": rev.comment or "",
            "flagged_by": rev.flagged_by,
            "created_at": fmt_local(rev.created_at, "%Y-%m-%d %H:%M"),
            "submitted_at": fmt_local(rev.submitted_at, "%Y-%m-%d %H:%M") or None,
            "worker_note": rev.worker_note or "",
            "worker_action": rev.worker_action or "",       # "deleted" | "replaced" | "no_action" | ""
            "admin_verdict": rev.admin_verdict or "",
            "was_rejected": was_rejected,
            "poster_id": sp.id,
            "filename": sp.filename,
            "poster_deleted": sp.deleted_at is not None,
            "file_missing": file_missing,
            "related": related,                       # [{poster_id, filename, size}, ...]
            "title": mt.title,
            "year": mt.year,
            "title_folder": sp.title_folder_path,
            "date": sp.original_save_date.isoformat(),
            "master_id": mt.id,
            "source_link": _source_search_url(db, search_text(mt), mt.content_type,
                                              resolve_project(db, mt.project_id),
                                              kind=(mt.description or "")),
            **_project_ui(db, mt.project_id),
        })
    return out


def _safe_min_px(db: Session, project) -> int:
    """The too-small threshold, or its default if the stored value is bad.
    ZERO IS KEPT: the help text says "Set to 0 to switch the check off", and
    `or 350` turned that 0 back into 350 (v287)."""
    try:
        value = get_setting(db, "min_image_px", project=project)
        return 350 if value is None or str(value).strip() == "" else max(0, int(value))
    except Exception:
        return 350


def _state_payload(db: Session, user: User, project=None) -> dict:
    today = local_today()
    queue = _my_queue(db, user, project)
    queue_dicts = _serialize_masters(queue, db)

    locked_id = user.locked_master_id
    locked = None
    if locked_id:
        lt = db.query(MasterTitle).filter_by(id=locked_id).first()
        # A worker who switches project mid-title would otherwise see a movie
        # open on the MUSIK screen. The lock is kept — switching back restores
        # it — but it is not shown outside its own project.
        if lt is not None and project is not None:
            lt_project_id = lt.project_id or _default_project_id_cached(db)
            if lt_project_id != project.id:
                lt = None
        if lt and lt.claimed_by_id == user.id:
            locked = _serialize_master(lt, db)
            # search_text() and kind=, like the other three call sites — this
            # one used the raw title and no kind, so the OPEN title's Google
            # button searched different words than everything else.
            locked["source_link"] = _source_search_url(
                db, search_text(lt), lt.content_type,
                resolve_project(db, lt.project_id), kind=(lt.description or ""))
            # The PLACEHOLDER-ONLY base for the phone add-on's refine buttons:
            # "{title} {kind}" rendered, with any literal extra in the Google
            # template (for example the default "view") left OUT. A refine
            # button rebuilds the search as this base plus its one word, so
            # tapping a term REPLACES "view" and replaces a previous term
            # rather than stacking (owner's ask, 2026-09-11).
            try:
                from ..brave_search import build_queries
                _base = build_queries(
                    db, search_text(lt),
                    project=resolve_project(db, lt.project_id),
                    kind=(lt.description or ""), template="{title} {kind}")
                locked["google_base_query"] = _base[0] if _base else ""
            except Exception:
                locked["google_base_query"] = ""
            # Posters already on this title (live only)
            posters = (
                db.query(SavedPoster)
                  .filter(
                      SavedPoster.master_title_id == lt.id,
                      SavedPoster.deleted_at.is_(None),
                  )
                  .order_by(SavedPoster.created_at.asc())
                  .all()
            )
            locked["posters"] = [_serialize_poster(p) for p in posters]
        else:
            # Stale lock — clear it.
            user.locked_master_id = None
            db.commit()

    # Payments transparency: how many of today's saves are awaiting revision.
    from ..payments import count_pending_revisions_today, pending_receipts_for_worker
    pending_count = count_pending_revisions_today(db, user.id)
    # Pushed-but-not-acked receipts from admin.
    pushed = pending_receipts_for_worker(db, user.id)
    receipts = []
    for r in pushed:
        # Per-day breakdown for transparency. Frozen at run creation time.
        by_day_raw = r.by_day_json
        by_day = {}
        if by_day_raw:
            try:
                by_day = json.loads(by_day_raw)
            except (TypeError, ValueError):
                pass
        # Which projects this single payment covered. Shown on the receipt so
        # a worker who covers two niches can see the whole week accounted for
        # in one payment rather than wondering which half they were paid for.
        by_project = {}
        if r.by_project_json:
            try:
                by_project = json.loads(r.by_project_json)
            except (TypeError, ValueError):
                pass
        back_pay_dates = []
        if r.back_pay_dates_json:
            try:
                back_pay_dates = json.loads(r.back_pay_dates_json)
            except (TypeError, ValueError):
                pass
        receipts.append({
            "id":           r.id,
            "period_start": r.period_start.isoformat(),
            "period_end":   r.period_end.isoformat(),
            "poster_count": r.poster_count,
            "amount_kes":   r.amount_kes,
            "rate_kes":     r.rate_kes,
            "reference":    r.reference or "",
            "note":         r.note or "",
            "pushed_at":    fmt_local(r.pushed_at, "%Y-%m-%d %H:%M") or None,
            "by_day":       by_day,           # {"2026-04-30": 5, ...}
            "by_project":   by_project,       # {"Tell-A-Vision": 120, ...}
            "back_pay_dates": back_pay_dates, # ["2026-04-23", ...] subset of by_day
        })
    # Chat unread (worker viewing their own thread).
    from ..chat import unread_count
    chat_unread = unread_count(db, worker_id=user.id, viewer_id=user.id)

    # Titles this worker has submitted for completion approval but admin
    # hasn't reviewed yet. We surface them so the worker has visible
    # confirmation their DONE click was received (instead of the title
    # silently vanishing from the queue while it's complete_pending).
    pending_complete_titles = (
        scope_titles(db.query(MasterTitle), project)
          .filter(MasterTitle.status == "complete_pending",
                  MasterTitle.claimed_by_id == user.id)
          .order_by(MasterTitle.updated_at.desc().nullslast())
          .all()
    )
    pending_complete_for_worker = [
        {
            "id":       t.id,
            "title":    t.title,
            "year":     t.year,
            "comment":  t.complete_comment or "",
            "submitted_at": fmt_local(t.updated_at, "%Y-%m-%d %H:%M") or "",
        }
        for t in pending_complete_titles
    ]

    return {
        "username": user.username,
        "role": user.role,
        "today": today.isoformat(),
        "saved_today":   count_user_saves_for_date(db, user.username, today),
        "saved_week":    count_user_saves_for_week(db, user.username, today),
        "titles_today":  count_titles_worked_today(db, user.id, today),
        "pending_today": pending_count,    # "X not counted until revised"
        "queue": queue_dicts,
        "locked": locked,
        "revisions": _active_revisions_for_user(db, user, project),
        "receipts": receipts,
        "chat_unread": chat_unread,
        "pending_complete_titles": pending_complete_for_worker,
        "default_pull_size": user.last_pull_size or DEFAULT_PULL_SIZE,
        # The too-small threshold, read live so the phone add-on refuses a
        # tiny picture using THIS number rather than a second copy of it that
        # would drift (2026-09-11). The server still measures the real file
        # and remains the true gate — the add-on's check is only a courtesy
        # so the worker does not send an obvious thumbnail.
        # Guarded like save_image's read of the same key: a garbage stored
        # value must degrade to the default here, never 500 the whole
        # worker state call (2026-09-11 audit).
        "min_image_px": _safe_min_px(db, project),
        # The Google refine words the phone add-on turns into buttons, one
        # per line or comma. Read live so the dashboard is the single source.
        "google_refine_terms": [
            w.strip() for w in
            re.split(r"[\n,]", str(get_setting(db, "google_refine_terms",
                                                project=project) or ""))
            if w.strip()
        ],
    }


# ── Pages ────────────────────────────────────────────────────────────────────

@router.get("/", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    if user.role == "admin":
        return RedirectResponse("/admin", status_code=302)
    project = _worker_project(request, db, user)
    state = _state_payload(db, user, project)
    return templates.TemplateResponse(
        request,
        "user_dashboard.html",
        {"user": user, "state": state, "active_tab": "dashboard",
         # The owner's extra search phrasings, rendered as buttons. Read here
         # rather than per title because a phrasing belongs to the PROJECT —
         # every title in it gets the same buttons.
         "search_phrasings": P_search_phrasings(db, project=project)},
    )


@router.get("/worker")
def worker_view(user: User = Depends(require_user)):
    """
    Retired. Kept as a redirect only so old bookmarks and the browser history
    don't dead-end on a 404.

    This used to render the worker dashboard for an admin — "act as a worker"
    mode. It was removed because Peek does the same job better: it shows a
    REAL worker's live state, read-only, whereas this showed the admin's own
    empty queue and let them claim titles as themselves, quietly attributing
    work (and pay) to the admin account.
    """
    if user.role == "admin":
        return RedirectResponse("/admin/peek", status_code=302)
    return RedirectResponse("/", status_code=302)


@router.get("/api/state")
def api_state(request: Request, user: User = Depends(require_user),
              db: Session = Depends(get_db)):
    return JSONResponse(_state_payload(db, user, _worker_project(request, db, user)))


@router.get("/switch_project/{slug}")
def switch_project(
    slug: str,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    A worker moving between the projects they're assigned to.

    Validated against their own assignments, not just "does this project
    exist" — the slug arrives in a URL the worker controls, and a bare
    existence check would let anyone browse any niche's queue.
    """
    target = next((p for p in _my_projects(db, user) if p.slug == slug), None)
    if target is None:
        raise HTTPException(404, "No such project.")

    resp = RedirectResponse(url="/", status_code=303)
    set_project_cookie(resp, target)
    remember_project(db, user, target)
    db.commit()
    return resp


@router.get("/master_browse", response_class=HTMLResponse)
def master_browse_page(request: Request, user: User = Depends(require_user)):
    return templates.TemplateResponse(
        request,
        "master_browse.html",
        {"user": user, "active_tab": "dashboard"},
    )


# ── Master browse (read-only; for manual select) ─────────────────────────────

@router.get("/api/master")
def api_master(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(MASTER_PAGE_SIZE, ge=10, le=500),
    q: str = Query(""),
    status: str = Query(""),  # 'pending' | 'in_progress' | 'complete' | 'skipped' | ''=all
    content_type: str = Query(""),
    only_unclaimed: int = Query(1),  # default: hide rows already claimed by someone
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Paginated, filtered master browse for the user's manual-select view.
    Read-only — users cannot edit master content here.
    """
    project = _worker_project(request, db, user)
    query = _scope_to_project(db.query(MasterTitle), project)

    # A RETIRED title is none of the worker's business, whatever filter is
    # picked — the admin binned it with pay, and showing it here would be a
    # door back into work nobody wants (found while answering "can the
    # worker interact with a retired title", 2026-09-20).
    query = query.filter(MasterTitle.status != "unusable")

    if status in ("pending", "in_progress", "complete", "complete_pending", "skipped"):
        query = query.filter(MasterTitle.status == status)
    if content_type:
        query = query.filter(MasterTitle.content_type == content_type)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(MasterTitle.title.ilike(like))
    if only_unclaimed:
        # Show pending OR rows claimed by me; never others' in-progress.
        query = query.filter(
            or_(
                MasterTitle.claimed_by_id.is_(None),
                MasterTitle.claimed_by_id == user.id,
            )
        )

    total = query.count()
    rows = (
        query
        .order_by(MasterTitle.external_id.asc().nullslast(), MasterTitle.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    # Same derived definition as the worker's own list, asked ONCE for the
    # whole page rather than per row.
    flagged_ids = live_flag_title_ids(db, [r.id for r in rows])
    return JSONResponse({
        "page": page,
        "page_size": page_size,
        "total": total,
        "pages": (total + page_size - 1) // page_size,
        "items": [
            {
                "id": r.id,
                "external_id": r.external_id,
                "title": r.title,
                "year": r.year,
                "content_type": r.content_type,
                "status": r.status,
                "needs_revision": r.id in flagged_ids,
                "claimed_by_name": r.claimed_by_name,
                "mine": (r.claimed_by_id == user.id),
            }
            for r in rows
        ],
    })


# ── Pull / claim ─────────────────────────────────────────────────────────────

# ── In-page image search (projects whose workers don't leave the site) ───────

@router.get("/api/search/{master_id}")
def api_search(
    master_id: int,
    phrase: int = Query(-1),
    refresh: int = Query(0),
    cache_only: int = Query(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Image results for a title the worker is holding, from cache when possible.

    Cache is keyed on (title, worker, variant) and lives for the claim, so
    pressing the same button twice is free after the first look. `refresh=1`
    forces a new query — the escape hatch when results look stale or a
    thumbnail has expired.
    """
    from ..brave_search import BraveError, search
    from ..models import SearchCache

    t = _load_my_master(db, user, master_id)
    project = resolve_project(db, t.project_id)

    # ── Which words are we searching with? ──────────────────────────────
    #
    # THE CACHE IS KEYED ON THE WORDS, NOT ON THE BUTTON NUMBER, and that is
    # the whole safety of this feature. The phrasings are meant to be edited
    # constantly — that is what they are for. Key the cache on "button 2" and
    # editing button 2 leaves yesterday's results sitting there under today's
    # phrasing: the grid fills, nothing errors, and the comparison the owner
    # is running is quietly against the old words. Keying on a hash of the
    # sentence means an edited phrasing simply misses the cache and searches
    # fresh, with nothing to remember to clear.
    phrasings = P_search_phrasings(db, project=project)
    template = None
    if phrase >= 0:
        if phrase >= len(phrasings):
            # The admin edited the list while this page was open. Say so
            # rather than silently searching a different phrasing than the
            # button the worker actually pressed.
            return JSONResponse(
                {"ok": False,
                 "message": "The search phrasings were changed. Refresh the "
                            "page to get the current buttons."},
                status_code=409)
        template = phrasings[phrase]
        variant = P_phrasing_cache_key(template)
    else:
        variant = "normal"

    if not refresh:
        cached = (
            db.query(SearchCache)
              .filter_by(master_title_id=t.id, user_id=user.id, variant=variant)
              .first()
        )
        if cached and (datetime.utcnow() - cached.created_at) < timedelta(hours=24):
            payload = json.loads(cached.payload_json)
            payload["cached"] = True
            return JSONResponse(payload)

    if cache_only:
        # Opening a title must never spend a credit. A worker who reopens a
        # title to check something they already saved would otherwise trigger
        # a fresh paid query they never asked for. Cached results still show
        # (they cost nothing); otherwise the grid says "press SEARCH".
        return JSONResponse({"ok": True, "variant": variant, "results": [],
                             "queries": [], "phrase_used": template or "",
                             "filtered_small": 0, "filtered_junk": 0,
                             "on_topic": 0,
                             "cached": False, "not_searched": True})

    try:
        # Not t.title. The words that find a PHOTOGRAPH are not always the
        # words on the poster: "Niagara Falls" prints bare and searches as
        # "Niagara Falls USA", because a bare name finds the wrong continent.
        # search_text() falls back to the title, so a sheet without the
        # column searches exactly as it used to.
        # {kind} comes from the sheet's own description column — city,
        # island, mountain. Passed rather than looked up inside the search so
        # that ONE function knows where a title's words come from.
        outcome = search(db, search_text(t), project=project,
                         kind=(t.description or ""), template=template,
                         # The name with its comma, for ranking only — see
                         # place_words(). The SEARCH still uses search_text.
                         display_title=(t.title or ""))
    except BraveError as e:
        log_activity(db, user=user, action="search_failed", target_type="master_title",
                     target_id=t.id, details={"error": str(e), "variant": variant})
        db.commit()
        return JSONResponse({"ok": False, "message": e.worker_message}, status_code=503)

    payload = {
        "ok": True,
        "variant": variant,
        # The words actually used, echoed back so the worker screen can show
        # them. A button that says one thing while the server searched
        # another is exactly the confidently-wrong screen to avoid.
        "phrase_used": template or "",
        "queries": outcome.queries,
        "filtered_small": outcome.filtered_small,
        # Dropped for calling themselves a map or a flag, and how many of
        # what survived actually name the place. Both are counts the screen
        # SAYS out loud: a filter that quietly thins the grid is
        # indistinguishable from a bad search.
        "filtered_junk": outcome.filtered_junk,
        "on_topic": outcome.on_topic,
        # Hidden for naming a DIFFERENT region — the Australian Newcastle on
        # a search for the South African one. Counted apart so the screen
        # can say why they are folded away.
        "off_place": outcome.off_place,
        "results": [r.as_dict() for r in outcome.results],
        "cached": False,
    }

    # Upsert the cache row. Deliberately not fatal — a cache write failing
    # must not cost the worker the results they are looking at.
    try:
        row = (
            db.query(SearchCache)
              .filter_by(master_title_id=t.id, user_id=user.id, variant=variant)
              .first()
        )
        stored = json.dumps({k: v for k, v in payload.items() if k != "cached"})
        if row:
            row.payload_json = stored
            row.created_at = datetime.utcnow()
        else:
            db.add(SearchCache(master_title_id=t.id, user_id=user.id,
                               variant=variant, payload_json=stored))
        db.commit()
    except Exception:
        db.rollback()

    return JSONResponse(payload)


# ── ONE PICTURE LIMIT, ONE SWAP, FOR EVERY WORKER DOOR ────────────────────
#
# The search grid (and the phone add-on, which posts to the same place) and
# the paste-a-link box are the two doors a worker saves a picture through.
# They used to answer "this title already has its picture" differently: the
# grid offered to SWAP, the paste box asked "Save another?" and, on OK,
# saved a second picture beside the first. On travel, which takes ONE
# picture per title, that left titles holding two live pictures — both
# headed for painting and the marketplace, where the second becomes a "#2"
# listing (owner's find, 2026-10-09: 100 titles, 102 images on one day).
# Both doors now share the limit, the swap and the flag hand-over below, so
# neither can let a second picture through and neither can drift from the
# other again.

def _image_limit(db: Session, project) -> int:
    """How many live pictures one title of this project may hold."""
    return int(project.images_per_title
               or get_setting(db, "soft_limit_per_title", project=project)
               or SOFT_LIMIT_PER_TITLE)


def _stand_down_for_swap(db: Session, user: User, t: MasterTitle, *,
                         note: str, via: str):
    """
    Take every live picture off this title so a new pick can replace it.

    Returns (replaced_ids, old_file_paths), or None when a picture can no
    longer change: it is being painted this minute, its painting is
    approved, or it is on the marketplace (pipeline.picture_can_change).
    One only QUEUED for painting, or painted but not yet approved, is taken
    back out first and its painting leaves Approve Artwork (v265, so a flag
    raised weeks later can still be fixed). Raises 409 if the admin chose
    this title's picture himself.

    The FILES are only collected here. The caller deletes them once the new
    picture has passed every check; deleting first meant a refused swap
    rolled the row back to live with its file already gone.
    """
    _refuse_if_admin_chose(db, title_id=t.id)
    existing = (
        db.query(SavedPoster)
          .filter(SavedPoster.master_title_id == t.id,
                  SavedPoster.deleted_at.is_(None))
          .all()
    )
    if not all(picture_can_change(db, sp) for sp in existing):
        return None
    for sp in existing:
        if not take_out_of_pipeline(db, sp):
            return None              # the painter claimed it this instant
    paths = []
    for sp in existing:
        paths.append((sp, saved_poster_path(sp)))
        sp.deleted_at = datetime.utcnow()
        sp.delete_note = note
        log_activity(db, user=user, action="poster_replaced",
                     target_type="saved_poster", target_id=sp.id,
                     details={"master_id": t.id, "via": via})
    db.flush()
    return [sp.id for sp in existing], paths


def _limit_reached_meanwhile(db: Session, t: MasterTitle, limit: int,
                             target_path) -> Optional[JSONResponse]:
    """
    Ask the limit AGAIN, after the download, just before the row is written.

    The first count happens before a download that can take a minute, and
    the new row is only saved after it. Two saves on one title in that
    window — a slow paste the worker gave up on, then the same place sent
    from the phone — both counted zero and both saved, which is how five
    travel titles came to hold two pictures each (owner, 2026-10-09; the
    second file of each was named "2" while the first row was still
    unsaved). Counting again here sees the save that finished first, so the
    later one is refused and offered as a swap instead. The new file is
    removed on refusal so it does not sit in the folder unowned.
    """
    live = count_live_posters_for_master(db, t.id)
    if live < limit:
        return None
    target_path.unlink(missing_ok=True)
    return JSONResponse(
        {"ok": False, "reason": "soft_limit", "can_replace": True,
         "message": (f"Another save on this title finished first, so it now "
                     f"has {live} of {limit}. Replace it with this one?"),
         "current_count": live, "soft_limit": limit},
        status_code=409,
    )


_SWAP_IN_PIPELINE_MESSAGE = ("That image is being painted right now, or its "
                             "painting is already approved, so it cannot be "
                             "swapped here. Try again in a few minutes, or ask "
                             "the admin to rerun or drop it.")


def _hand_flags_to_successor(db: Session, replaced_ids: list, new_id: int) -> bool:
    """
    Move every open flag on the stood-down pictures onto the new one and
    submit it for approval. Returns True if any flag moved.

    A flag pinned to the old row used to just sit there, open, on a picture
    that no longer existed: the admin's card showed a REPLACED pill over a
    deleted-file placeholder while the real new image lived on a row no
    screen rendered (owner's find, 2026-09-13, the Toronto card). So the
    flag follows the picture, exactly as the paste-replacement flow does.
    """
    if not replaced_ids:
        return False
    moved_any = False
    for r in (db.query(Revision)
                .filter(Revision.saved_poster_id.in_(replaced_ids),
                        Revision.status.in_(("open", "awaiting_approval")))
                .all()):
        r.saved_poster_id = new_id
        r.status = "awaiting_approval"
        r.submitted_at = datetime.utcnow()
        r.worker_action = "replaced"
        moved_any = True
    # A similar-pair flag names its pictures in a list; a dead id there
    # would leave the pair half-pointing at nothing, so it is swapped for
    # the successor too.
    for r in (db.query(Revision)
                .filter(Revision.status.in_(("open", "awaiting_approval")),
                        Revision.revision_type == "similar")
                .all()):
        try:
            related = json.loads(r.related_poster_ids or "[]")
        except Exception:
            related = []
        changed = False
        for old_id in replaced_ids:
            if old_id in related:
                related[related.index(old_id)] = new_id
                changed = True
        if changed:
            r.related_poster_ids = json.dumps(related)
            r.status = "awaiting_approval"
            r.submitted_at = datetime.utcnow()
            r.worker_action = "replaced"
            moved_any = True
    return moved_any


@router.post("/api/search_save/{master_id}")
def api_search_save(
    master_id: int,
    url: str = Form(...),
    replace: int = Form(0),
    source: str = Form(""),
    confirm_same_picture: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Save one image the worker picked out of the grid.

    Fetches server-side the instant it is clicked — see app/imagefetch.py for
    why that matters — converts to JPEG, and then hands off to exactly the
    same save path the paste-a-URL flow uses, so duplicate detection, the
    soft limit, folder freezing and the activity log all behave identically.
    """
    from ..imagefetch import FetchError, fetch_as_jpeg

    t = _load_my_master(db, user, master_id)
    # Skip and complete both KEEP the claim, so the claim check alone let a
    # stale grid tab (or the phone add-on) save onto a closed title — a live,
    # payable picture on a skipped one (site audit, 2026-10-29, v277). The
    # same words as the paste door; a flag is answered on a REOPENED title
    # (go_to_title), so this never stands in its way.
    if t.status in ("complete", "skipped"):
        raise HTTPException(409, f"This title is marked {t.status}. Reopen it to add posters.")
    if t.status == "unusable":
        raise HTTPException(
            410, "This title was retired by the admin — it is not worked any more.")
    ok, reason = _validate_image_url(
        url, db, resolve_project(db, t.project_id))
    if not ok:
        raise HTTPException(400, reason)

    project = resolve_project(db, t.project_id)
    soft_limit = _image_limit(db, project)
    live = count_live_posters_for_master(db, t.id)
    replaced_ids: list[int] = []
    stood_down_paths: list = []
    if live >= soft_limit and not replace:
        return JSONResponse(
            {"ok": False, "reason": "soft_limit",
             "message": f"You already have {live} of {soft_limit} images for this title.",
             "current_count": live, "soft_limit": soft_limit,
             "can_replace": True},
            status_code=409,
        )

    # NOTHING IS WRITTEN UNTIL THE PICTURE HAS ARRIVED (v287). The first-save
    # fields are set on the title here but not flushed, and the swap below
    # runs after the download: SQLite has ONE write lock, and holding it
    # through a download of up to a minute made the painting thread, the
    # upload machine and every other save fail with "database is locked" —
    # batch #52's cause, in a different door.
    today = local_today()
    _ensure_first_save_metadata(t, today)

    from ..workspace_migration import project_folder_for
    project_folder = project_folder_for(project)
    folder = title_folder_for(user.username, t.original_save_date,
                              t.title_folder_path, project_folder)

    count = live + 1
    target_name = filename_for(t.title, count, ".jpg")
    target_path = folder / target_name
    while target_path.exists():
        count += 1
        target_name = filename_for(t.title, count, ".jpg")
        target_path = folder / target_name

    try:
        written, img_w, img_h = fetch_as_jpeg(url, target_path)
    except FetchError as e:
        target_path.unlink(missing_ok=True)
        return JSONResponse({"ok": False, "message": str(e)}, status_code=422)

    if live >= soft_limit:
        # ── CHANGING YOUR MIND IS NORMAL, SO LET IT REPLACE ──────────────
        # Picking a better image from the same grid used to be refused with
        # "you already have 1 of 1", which left DELETE-then-search as the
        # only route (owner's ask, 2026-09-06). With replace=1 the images
        # this title already holds are stood down and the new pick takes
        # their place — one action instead of three. See _stand_down_for_swap.
        swap = _stand_down_for_swap(
            db, user, t, via="search_save",
            note="Replaced by a different image from the search")
        if swap is None:
            target_path.unlink(missing_ok=True)
            return JSONResponse(
                {"ok": False, "reason": "in_pipeline",
                 "message": _SWAP_IN_PIPELINE_MESSAGE,
                 "current_count": live, "soft_limit": soft_limit},
                status_code=409,
            )
        replaced_ids, stood_down_paths = swap

    # ── TOO SMALL? THE SAME HARD FLOOR THE PASTE FLOW USES ───────────────
    # Every door refuses a picture under `min_image_px` on ANY side (2026-
    # 09-15). This endpoint once had its own both-sides test; it now shares
    # `_too_small`, so the grid, the phone add-on and the paste box all apply
    # one rule from one place. The in-page grid
    # also lands here, but its pictures are pre-filtered above the Brave
    # minimum, so this only ever catches a genuinely tiny Google pick — no
    # confirm, a plain refuse, which is what was asked for.
    min_px = _safe_min_px(db, project)
    if _too_small(img_w, img_h, min_px):
        target_path.unlink(missing_ok=True)
        return JSONResponse(
            {"ok": False, "reason": "low_quality",
             "message": f"That picture is too small ({img_w}×{img_h}). "
                        f"Every side must be at least {min_px}px."},
            status_code=409,
        )

    # The same picture already under another title? See _same_picture_refusal.
    sha = _picture_fingerprint(target_path)
    refusal = _same_picture_refusal(db, project, t, user, sha,
                                    bool(confirm_same_picture))
    if refusal is not None:
        target_path.unlink(missing_ok=True)
        return refusal

    late = _limit_reached_meanwhile(db, t, soft_limit, target_path)
    if late is not None:
        return late

    # Every check has passed, so the pictures this swap stands down can go.
    for old_sp, old_path in stood_down_paths:
        remove_picture_file(db, old_sp, old_path, reason="worker swapped it")

    # WHICH SEARCH FOUND IT. The site's own grid announces itself
    # ('brave'); the only other caller of this endpoint is the phone
    # add-on, which ships separately and says nothing — so silence at this
    # door means Google. If a third client ever calls it, give that client
    # its own word rather than letting it inherit 'google'.
    image_source = "brave" if source == "brave" else "google"

    sp = SavedPoster(
        master_title_id    = t.id,
        user_id            = user.id,
        username           = user.username,
        project_folder     = project_folder,
        original_save_date = t.original_save_date,
        title_folder_path  = t.title_folder_path,
        filename           = target_name,
        source_url         = url,
        file_size          = written,
        image_width        = img_w,
        image_height       = img_h,
        image_source       = image_source,
        # Stamped now, so the next save's same-picture check can see it.
        content_hash       = sha,
    )
    db.add(sp)
    db.flush()

    # ── A SWAP THAT ANSWERS A FLAG IS A REPLACEMENT ──────────────────────
    # The swap above stands down the old row and this new row takes its
    # place — but a flag pinned to the old row used to just sit there,
    # open, on a picture that no longer existed. The admin's card then
    # showed a REPLACED pill over a deleted-file placeholder while the
    # real new image lived on a row no screen rendered (owner's find,
    # 2026-09-13, the Toronto card). So the flag MOVES to the successor
    # row and is submitted for approval, exactly as the paste-replacement
    # flow does: the admin judges the image the decision is about, and
    # the worker's card reads "your replacement is awaiting approval".
    flag_submitted = _hand_flags_to_successor(db, replaced_ids, sp.id)

    log_activity(db, user=user, action="saved", target_type="saved_poster",
                 target_id=sp.id,
                 details={"via": "search", "source": image_source, "url": url,
                          # True when the worker was told this exact picture
                          # was already another title's and went ahead.
                          "same_picture_confirmed": bool(confirm_same_picture)})
    db.commit()

    new_live = count_live_posters_for_master(db, t.id)
    return JSONResponse({
        "ok": True,
        "poster": _serialize_poster(sp),
        "count": new_live,
        "soft_limit": soft_limit,
        "at_limit": new_live >= soft_limit,
        "flag_submitted": flag_submitted,
    })


@router.post("/pull_next")
def pull_next(
    request: Request,
    n: int = Form(DEFAULT_PULL_SIZE),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Claim the next N pending master rows.

    Order is queue_priority first (higher = sooner), then external_id
    ascending, which is the popularity order the sheet was built in. Almost
    every row is priority 0, so this is normally plain external_id order; the
    late-added famous landmarks carry a higher priority so they are handed out
    next without their numbers having to change. See MasterTitle.queue_priority.

    Each title is claimed by `_claim_if_free`, which re-checks it in the
    same statement that writes the claim.
    """
    if n < 1:
        raise HTTPException(400, "Pull size must be at least 1.")
    n = min(n, MAX_PULL_SIZE)

    project = _worker_project(request, db, user)
    rows = (
        _scope_to_project(db.query(MasterTitle), project)
          .filter(
              MasterTitle.status == "pending",
              MasterTitle.claimed_by_id.is_(None),
          )
          .order_by(MasterTitle.queue_priority.desc(),
                    MasterTitle.external_id.asc().nullslast(), MasterTitle.id.asc())
          .limit(n)
          .all()
    )

    now = datetime.utcnow()
    claimed_ids = _claim_if_free(db, [r.id for r in rows], user, now)

    user.last_pull_size = n
    log_activity(
        db, user=user, action="claimed", target_type="bulk",
        details={"count": len(claimed_ids), "ids": claimed_ids, "via": "pull_next", "requested": n},
    )
    db.commit()
    return JSONResponse({"ok": True, "claimed": len(claimed_ids), "ids": claimed_ids})


@router.post("/select_titles")
def select_titles(
    request: Request,
    ids: str = Form(...),  # comma-separated
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Claim a specific set of master title ids (manual-select flow).
    Skips any that are already claimed by someone else or not pending.
    """
    try:
        wanted = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    except ValueError:
        raise HTTPException(400, "Bad ids list.")
    if not wanted:
        raise HTTPException(400, "No ids supplied.")

    # Scoped as well as filtered by id: the id list comes from the browser, so
    # a worker could otherwise claim any title in the database by posting ids
    # their own master browse would never have shown them.
    project = _worker_project(request, db, user)
    rows = (
        _scope_to_project(db.query(MasterTitle), project)
          .filter(
              MasterTitle.id.in_(wanted),
              MasterTitle.status == "pending",
              MasterTitle.claimed_by_id.is_(None),
          )
          .all()
    )

    now = datetime.utcnow()
    claimed_ids = _claim_if_free(db, [r.id for r in rows], user, now)

    log_activity(
        db, user=user, action="claimed", target_type="bulk",
        details={"count": len(claimed_ids), "ids": claimed_ids, "via": "select_titles", "requested_count": len(wanted)},
    )
    db.commit()
    skipped = len(wanted) - len(claimed_ids)
    return JSONResponse({"ok": True, "claimed": len(claimed_ids), "skipped": skipped, "ids": claimed_ids})


@router.post("/release")
def release(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Release back to the pool any of my claims that have NO saved posters yet.
    Things I've actually started (started_at set) stay mine.

    Scoped to the project the worker is standing in: pressing RETURN UNWORKED
    on the MUSIK screen must not hand back movie titles they can't even see
    from there.
    """
    project = _worker_project(request, db, user)
    rows = (
        _scope_to_project(db.query(MasterTitle), project)
          .filter(
              MasterTitle.claimed_by_id == user.id,
              MasterTitle.status == "in_progress",
              MasterTitle.started_at.is_(None),
          )
          .all()
    )

    released_ids: list[int] = []
    now = datetime.utcnow()
    for r in rows:
        r.claimed_by_id   = None
        r.claimed_by_name = None
        r.claimed_at      = None
        r.status          = "pending"
        r.updated_at      = now
        released_ids.append(r.id)

    # If the locked title was just released, unlock.
    if user.locked_master_id in released_ids:
        user.locked_master_id = None

    log_activity(
        db, user=user, action="released", target_type="bulk",
        details={"count": len(released_ids), "ids": released_ids},
    )
    db.commit()
    return JSONResponse({"ok": True, "released": len(released_ids), "ids": released_ids})


# ── Lock / unlock ────────────────────────────────────────────────────────────

@router.post("/lock/{master_id}")
def lock_title(
    master_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    if t.claimed_by_id != user.id:
        raise HTTPException(403, "You haven't claimed this title.")

    # Opening a title that is ALREADY open for this person is not an event.
    # Four presses while the page loaded wrote four "opened" lines (owner's
    # find, 2026-09-10). See the note in title_skip(): the record is what a
    # pay dispute is settled from, so it holds changes, not keystrokes.
    # The lock itself is still set either way — this only decides whether a
    # line is written — so a repeat press remains harmless and still works.
    already_open = user.locked_master_id == master_id
    user.locked_master_id = master_id
    if not already_open:
        log_activity(db, user=user, action="locked",
                     target_type="master_title", target_id=master_id)
    db.commit()

    # The LOCK is already committed above. Everything below is decoration,
    # and decoration that throws must not turn a successful claim into a
    # 500 — the owner met exactly that ("Failed to open title: 500" while
    # the title was in fact locked and opened fine on refresh). Whatever
    # fails here is logged WITH its traceback, so the real cause is one
    # `cd /opt/poster && docker compose logs web --tail 100` away, and the
    # worker still gets a payload that works.
    payload = {
        "ok": True,
        "id": master_id,
        "title": t.title,
        "year": t.year,
        "content_type": t.content_type,
        "description": (t.description or "")[:600],
    }
    try:
        payload["source_link"] = _source_search_url(
            db, search_text(t), t.content_type,
            resolve_project(db, t.project_id), kind=(t.description or ""))
        payload.update(_project_ui(db, t.project_id))
    except Exception:
        import logging
        logging.getLogger("worker").exception(
            "lock_title decoration failed for title %s — the lock stands, "
            "a degraded payload was served", master_id)
        payload.setdefault("source_link", "")
        payload.setdefault("search_mode", "inpage")
        payload.setdefault("images_per_title", 1)
        payload.setdefault("item_noun", "image")
        payload.setdefault("item_nouns", "images")
        payload.setdefault("source_label", "the source")
        payload.setdefault("has_year", False)
        payload.setdefault("has_content_type", False)
    return JSONResponse(payload)


@router.post("/unlock")
def unlock(user: User = Depends(require_user), db: Session = Depends(get_db)):
    if user.locked_master_id is not None:
        log_activity(db, user=user, action="unlocked", target_type="master_title", target_id=user.locked_master_id)
        user.locked_master_id = None
        db.commit()
    return JSONResponse({"ok": True})


@router.get("/api/title/{master_id}/catalog")
def title_catalog(
    master_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Read-only list of all saved posters on this title. Used by the worker
    flag-banner "VIEW ALL POSTERS" button so they can spot duplicates and
    pick a different angle when replacing.

    Authorization: the worker can see catalogs for any title they have
    saved at least one poster on, OR any title currently claimed by them.
    This covers the flagged-but-completed case where the title is no
    longer "claimed" but the worker should still see what they did.
    """
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    # Permission check — the worker must have some link to this title.
    if t.claimed_by_id != user.id:
        saved_any = (
            db.query(SavedPoster.id)
              .filter(SavedPoster.master_title_id == t.id,
                      SavedPoster.user_id == user.id,
                      SavedPoster.deleted_at.is_(None))
              .first()
        )
        if not saved_any:
            raise HTTPException(403, "You haven't worked on this title.")
    posters = (
        db.query(SavedPoster)
          .filter(SavedPoster.master_title_id == t.id,
                  SavedPoster.deleted_at.is_(None))
          .order_by(SavedPoster.id.asc())
          .all()
    )
    return JSONResponse({
        "ok": True,
        "title": t.title,
        "year": t.year,
        "content_type": t.content_type,
        "status": t.status,
        "posters": [
            {
                "id":       p.id,
                "filename": p.filename,
                "size":     p.file_size or 0,
                "width":    p.image_width or 0,
                "height":   p.image_height or 0,
                "saved_by": p.username,
                "saved_on": p.original_save_date.isoformat() if p.original_save_date else "",
                "url":      f"/file_own/{p.id}",
            }
            for p in posters
        ],
    })


@router.post("/title/{master_id}/go_to")
def go_to_title(
    master_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    "Go to Title" from a flag card — reopens a completed/skipped title
    (if needed), locks it to the current worker, and returns the same
    payload as lock_title so the UI can immediately switch to the active
    panel.

    Three states for the source title:
      - already in_progress + claimed by this worker → just lock (cheap).
      - complete/skipped + (claim was this worker OR unclaimed) → flip
        status back to in_progress, lock to this worker.
      - claimed by SOMEONE ELSE → reject, even if status is complete.

    We never auto-resolve any active revisions here — the worker is
    explicitly going there to look at/fix them. Their actions on posters
    (replace/delete) take care of revision lifecycle as today.
    """
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    # This route CLAIMS an unclaimed title, so it has to ask the same
    # permission question the other claiming routes ask. See _may_touch().
    if not _may_touch(db, user, t):
        raise HTTPException(404, "Title not found.")
    # RETIRED IS FINAL. The claim branch below takes any UNCLAIMED title,
    # written when unclaimed could only mean pending — an early exit for
    # the old job. Without this line, opening a retired title would quietly
    # resurrect it to in_progress (caught 2026-09-20, same day the retire
    # flow shipped).
    if t.status == "unusable":
        raise HTTPException(
            410, "This title was retired by the admin — it is not worked any more.")
    # If the title is currently claimed by another worker, block.
    if t.claimed_by_id and t.claimed_by_id != user.id:
        raise HTTPException(
            409,
            f"This title is currently being worked on by {t.claimed_by_name}.",
        )

    reopened = False
    if t.status in ("complete", "skipped"):
        _refuse_if_admin_chose(db, title_id=t.id)
        t.status = "in_progress"
        t.completed_at = None
        t.skip_reason  = None
        reopened = True
        # Make sure they own the claim now (in case it was an unclaimed
        # leftover or attribution was theirs but record had no live claim).
        if t.claimed_by_id is None:
            t.claimed_by_id   = user.id
            t.claimed_by_name = user.username
            t.claimed_at      = datetime.utcnow()
        log_activity(db, user=user, action="reopened", target_type="master_title",
                     target_id=t.id, details={"via": "go_to_title"})
    elif t.claimed_by_id is None:
        # Pending unclaimed — just claim it.
        t.claimed_by_id   = user.id
        t.claimed_by_name = user.username
        t.claimed_at      = datetime.utcnow()
        t.status          = "in_progress"
        log_activity(db, user=user, action="claimed", target_type="master_title",
                     target_id=t.id, details={"via": "go_to_title"})

    user.locked_master_id = t.id
    log_activity(db, user=user, action="locked", target_type="master_title",
                 target_id=t.id, details={"via": "go_to_title"})
    db.commit()
    return JSONResponse({
        "ok": True,
        "id":           t.id,
        "title":        t.title,
        "year":         t.year,
        "content_type": t.content_type,
        "description":  (t.description or "")[:600],
        "source_link":  _source_search_url(db, search_text(t), t.content_type,
                                           resolve_project(db, t.project_id),
                                           kind=(t.description or "")),
        **_project_ui(db, t.project_id),
        "reopened":     reopened,
    })


# ── Save image ───────────────────────────────────────────────────────────────

def _host_check(host: str, resolver=None) -> tuple[str, str]:
    """
    Where does this hostname point? Returns (verdict, message).

    Verdict is one of "public", "internal", "unresolvable" — THREE answers,
    not two, and that is the point.

    ════════════════════════════════════════════════════════════════════════
    WHY THREE
    ════════════════════════════════════════════════════════════════════════
    The first version of this returned a bool and treated "could not look it
    up" the same as "it is internal". Both refuse the save, which is right —
    a name that will not resolve cannot be downloaded either — but the
    REASON shown was "that address is on this server's own network". That
    sentence is simply false for a DNS hiccup, and it would send someone
    hunting a security problem when the answer is that the resolver was
    briefly unavailable.

    Same shape as FineArtAmerica's 410 versus 404, and as the TeePublic wall
    versus an empty search: when two causes need different responses from a
    human, they must not share one message.

    `resolver` is injectable so this can be tested without a network. The
    sandbox this was written in has no DNS, and the first test run showed
    every legitimate host being rejected — which is exactly the failure this
    docstring is about, found by accident.

    ════════════════════════════════════════════════════════════════════════
    WHY BLOCK INTERNAL ADDRESSES AT ALL
    ════════════════════════════════════════════════════════════════════════
    Saving an image means the SERVER fetches a URL a person typed. Without
    this, `http://127.0.0.1/x.jpg` or `http://169.254.169.254/meta.jpg`
    makes the server fetch its own admin API or the cloud provider's
    credentials endpoint and write the result into the workspace.

    There WAS a control for this — `RESTRICT_HOSTS` plus an allow-list — and
    it was off by default, set by an environment variable the owner cannot
    see, and listed one niche's source only. Turning it on would have
    blocked every other project's
    save, because those images come from wherever Brave found them. So it
    could never actually be switched on, which is the same as not having it.
    `MEASURED 2026-08-27`: it had always been "0".

    Blocking internal addresses can never refuse a legitimate image, because
    no legitimate image is served from a loopback or private address. So it
    needs no configuration and no per-project thought.

    The name is RESOLVED rather than pattern-matched, because
    `something.example.com` can perfectly well point at 127.0.0.1 and a
    string check would wave it through.
    """
    import ipaddress
    import socket

    host = (host or "").strip().strip("[]")
    if not host:
        return "unresolvable", "URL has no host."

    resolve = resolver or (lambda h: [i[4][0] for i in socket.getaddrinfo(h, None)])
    try:
        addrs = resolve(host)
    except OSError:
        return "unresolvable", (
            f"Could not look up {host}. Check the address is spelled right; "
            f"if it is, the server's name lookup may be having a moment — "
            f"try again in a minute.")
    if not addrs:
        return "unresolvable", f"Could not look up {host}."

    for addr in addrs:
        try:
            ip = ipaddress.ip_address(str(addr).split("%")[0])
        except ValueError:
            return "unresolvable", f"Could not make sense of the address for {host}."
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return "internal", (
                "That address is inside this server's own network, so it is "
                "not an image from the internet. Check the link.")
    return "public", ""


def _validate_image_url(url: str, db: Optional[Session] = None,
                        project=None) -> tuple[bool, str]:
    """
    Is this URL safe and sensible to download an image from?

    `db`/`project` are optional so the existing call sites keep working, but
    pass them where you have them: the host allow-list is a PER-PROJECT
    setting, because what counts as a legitimate source differs per niche —
    one project took everything from a single site, another from wherever the
    image search found it. Blank means "any public host", which is what this
    has always done in practice.
    """
    url = url.strip()
    if not url:
        return False, "Empty URL."
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        return False, "URL must be http(s)."
    if not parsed.netloc:
        return False, "URL has no host."

    verdict, message = _host_check(parsed.hostname or "")
    if verdict != "public":
        return False, message

    if db is not None:
        raw = str(get_setting(db, "allowed_image_hosts", project=project) or "")
        allowed = {h.strip().lower() for h in raw.replace(",", " ").split() if h.strip()}
        if allowed and (parsed.hostname or "").lower() not in allowed:
            return False, (f"Images for this project may only come from: "
                           f"{', '.join(sorted(allowed))}")

    if not IMAGE_EXT_RE.search(parsed.path):
        return False, "URL must end in .jpg/.jpeg/.png/.webp/.gif"
    return True, ""


# ════════════════════════════════════════════════════════════════════════════
#  IS THIS PICTURE TOO SMALL? — MEASURED, NEVER GUESSED FROM THE ADDRESS
# ════════════════════════════════════════════════════════════════════════════
#
# This used to be `_is_low_quality_url`, and it answered a completely
# different question: "is this address on the film database the deleted
# movie project used". Anything else was
# declared low quality. Travel workers paste Google addresses all day, so the
# warning fired on EVERY save, said the picture was a preview when it was
# not, and told them to go and click a thumbnail on a film database that
# nothing in this system has used since the movie project was deleted.
#
# The general shape, and it is the reason this cost the owner real
# irritation: **a warning that fires on the normal case is not a warning, it
# is a keystroke.** Once every save is confirmed by reflex, the one save that
# genuinely was a thumbnail gets confirmed by reflex too.
#
# The honest question is about the PICTURE, so it is asked of the picture,
# after it is downloaded and its real size is known.
#
# THE RULE CHANGED ON 2026-09-15, at the owner's instruction: reject when
# ANY side is under the limit — every side must be at least `min_image_px`
# (350). The earlier rule warned only when BOTH sides were small, so a tall
# narrow banner or a wide panorama passed. The owner chose the stricter
# floor knowing it turns away the occasional genuine wide vista, and chose
# it as a HARD reject with NO "save anyway" on any door. So this returns
# True far more often now, and every caller REFUSES rather than warns.
#
# `_too_small` is the wrong name for "any side is small" — kept only because
# renaming it touches four call sites for no behaviour change; the docstring
# is the source of truth.

def _too_small(width: Optional[int], height: Optional[int],
               limit: int) -> bool:
    """
    True when the picture is under `limit` on EITHER side.

    Unknown dimensions mean we could not measure it, which is not the same
    as measuring it and finding it small — so an unreadable header never
    rejects. Same rule as 404 against 403 on the listing check: "we could
    not look" is its own answer and must never be presented as evidence.
    """
    if not width or not height:
        return False
    return width < limit or height < limit



# ── THE SAME PICTURE UNDER TWO TITLES ────────────────────────────────────────
#
# Each place needs its OWN picture: two listings built from one photograph
# are one product sold twice, and the worker is paid twice for one find.
# The only guard before 2026-09-27 compared the pasted ADDRESS, only for
# the same worker, only on the same day — so the same file reached from a
# different address, or on another day, sailed through with no warning at
# all (Minneapolis / Saint Paul, Manila / Metro Manila, found by the
# Diagnostics duplicate check after the fact).
#
# This compares the picture's BYTES (sha256, the same fingerprint the place
# check and Diagnostics use), across every worker in the project. It sees
# only identical files: a resized or re-saved copy is a different file and
# passes. Every save door calls ONE function, so the doors cannot disagree.
# Whether it warns or refuses is the owner's switch: `same_picture_mode`.

def _picture_fingerprint(path: Path) -> Optional[str]:
    """sha256 of the file, or None if it cannot be read. None never refuses:
    "we could not look" is not evidence of a duplicate."""
    import hashlib
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _title_label(t: MasterTitle) -> str:
    """ "57. Kyoto" — the sheet number and the name, as every screen says it."""
    return f"{t.external_id}. {t.title}" if t.external_id is not None else t.title


def _same_picture_hit(db: Session, project, title: MasterTitle,
                      sha: Optional[str]):
    """
    (picture, title) where this exact picture already lives under a
    DIFFERENT title in this project, or None. ONE lookup, asked by the
    worker doors (through _same_picture_refusal) and by the admin's own
    USE MY OWN PICTURE, so the two can never disagree about what counts
    as "the same picture".
    """
    if not sha:
        return None
    from ..pipeline import _default_project_id, project_scope
    return (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, MasterTitle.id == SavedPoster.master_title_id)
          .filter(SavedPoster.content_hash == sha,
                  SavedPoster.deleted_at.is_(None),
                  SavedPoster.master_title_id != title.id,
                  project_scope(project.id if project else None,
                                default_project_id=_default_project_id(db)))
          .order_by(SavedPoster.id.asc())
          .first()
    )


def _same_picture_refusal(db: Session, project, title: MasterTitle,
                          user: User, sha: Optional[str],
                          confirmed: bool) -> Optional[JSONResponse]:
    """
    The 409 to send back when this exact picture already lives under a
    DIFFERENT title in this project, or None to let the save go ahead.

    'warn'  — the worker may confirm and save anyway (can_override=True).
    'block' — refused outright, no way round it.
    'off'   — never asked.
    """
    if not sha:
        return None
    from ..pipeline import get_setting
    try:
        mode = str(get_setting(db, "same_picture_mode", project=project)
                   or "warn").strip().lower()
    except Exception:
        mode = "warn"
    if mode not in ("warn", "block", "off"):
        mode = "warn"
    if mode == "off" or (mode == "warn" and confirmed):
        return None
    hit = _same_picture_hit(db, project, title, sha)
    if hit is None:
        return None
    other_sp, other_t = hit
    name = _title_label(other_t)
    whose = ("you saved" if other_sp.user_id == user.id
             else f"{other_sp.username} saved")
    base = (f'This exact picture is already used for "{name}" '
            f'({whose} it on {other_sp.original_save_date}). '
            f"Each place needs its own picture.")
    block = mode == "block"
    return JSONResponse(
        {"ok": False, "reason": "same_picture",
         "can_override": not block,
         "message": base + (" It cannot be saved here — please find a "
                            "different one." if block
                            else " Save it here anyway?"),
         "other_title": name},
        status_code=409,
    )

def _download_to(url: str, target_path: Path) -> int:
    """
    Stream + size-cap download. Returns bytes written. Raises HTTPException
    on failure — and on EVERY failure the partly-written file is deleted.

    That cleanup is not optional. Opening the file creates it on disk at
    zero bytes BEFORE any picture arrives, so a connection that drops
    mid-download used to leave an empty file behind while the database
    transaction rolled back — a file no record points at, which Diagnostics
    later reports as an orphan (found 2026-09-18: a 0-byte "Ostankino
    Tower 1.jpg" with `title_folder_path` still NULL on the master row, the
    exact signature of a rollback that could not reach the filesystem).
    The too-small refusal a few lines down had this care from day one; the
    failure paths in here did not. One cleanup, in one place, covers them
    all now — including a disk error nobody anticipated.

    Both callers guarantee `target_path` is a FRESH name (save bumps the
    counter until unused; replace writes to `.incoming`), so deleting it on
    failure can never destroy an existing good picture.
    """
    from ..imagefetch import TOTAL_S, get_public   # checks every redirect hop (v271)
    # A per-read timeout is not a time limit: a site that trickles a little
    # every few seconds held this door open for minutes (v287 gives it the
    # same total deadline, and the same small pieces, as imagefetch).
    deadline = time.monotonic() + TOTAL_S
    try:
        with get_public(
            url,
            stream=True,
            timeout=DOWNLOAD_TIMEOUT_S,
            headers={"User-Agent": "Mozilla/5.0 PosterDownloader/1.0"},
        ) as resp:
            resp.raise_for_status()
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "text/html" in content_type:
                raise HTTPException(400, "URL returned an HTML page, not an image.")

            written = 0
            with open(target_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8 * 1024):
                    if time.monotonic() > deadline:
                        raise HTTPException(
                            504, f"The picture had not finished arriving after "
                                 f"{TOTAL_S} seconds. Try a different address.")
                    if not chunk:
                        continue
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise HTTPException(413, "Image exceeds maximum allowed size.")
                    f.write(chunk)

        # An empty download is not a picture. Without this, a 0-byte file
        # slips PAST the size floor, because a file with no readable
        # dimensions is deliberately not rejected there ("we could not
        # measure" must never count as evidence — see _too_small). Empty is
        # different: there is nothing to measure because nothing arrived.
        if written == 0:
            raise HTTPException(502, "The server sent an empty reply — no image arrived. Try the address again.")
        return written
    except Exception as e:
        target_path.unlink(missing_ok=True)
        if isinstance(e, HTTPException):
            raise
        if isinstance(e, requests.RequestException):
            raise HTTPException(502, f"Download failed: {e}")
        raise


def _ensure_first_save_metadata(t: MasterTitle, today: date_type) -> None:
    """
    Set immutable folder fields on first save. Called inside save_image / replace.
    Once set, never re-derived.
    """
    if t.original_save_date is None:
        t.original_save_date = today
    if not t.title_folder_path:
        num_str = str(t.external_id) if t.external_id is not None else ""
        # No "N/A" fallback. A project without years gets a folder named
        # "1. Santorini" rather than "1. Santorini (N/A)" — see
        # folder_name_for() for why that literal was worth removing.
        t.title_folder_path = folder_name_for(num_str, t.title, t.year or "")
    if t.started_at is None:
        t.started_at = datetime.utcnow()


@router.post("/save_image")
def save_image(
    url: str = Form(...),
    confirm_duplicate: int = Form(0),
    confirm_cross_title: int = Form(0),
    replace: int = Form(0),
    confirm_low_quality: int = Form(0),
    confirm_same_picture: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Download a poster URL into the locked title's frozen folder.
    Returns 409 with reason='duplicate' / 'soft_limit' / 'low_quality' for client to confirm.
    'soft_limit' is answered with replace=1, which swaps the title's picture
    for this one — this door never saves a picture beyond the limit.
    """
    if user.locked_master_id is None:
        raise HTTPException(400, "No active title — open one first.")
    t = db.query(MasterTitle).filter_by(id=user.locked_master_id).first()
    if not t or t.claimed_by_id != user.id:
        raise HTTPException(400, "Active title is invalid; open it again.")
    if t.status in ("complete", "skipped"):
        raise HTTPException(409, f"This title is marked {t.status}. Reopen it to add posters.")

    # Resolved ONCE, here, and reused. This function used to work it out
    # three separate times, each behind its own local `from ..pipeline
    # import resolve_project`. A local import binds the name for the WHOLE
    # function, so adding a use above the first one crashed with
    # UnboundLocalError — the module-level import on line 49 becomes
    # invisible. It shipped as v130 and broke every paste-a-URL save.
    project = resolve_project(db, t.project_id)

    ok, reason = _validate_image_url(url, db, project)
    if not ok:
        raise HTTPException(400, reason)
    src_url = url.strip()

    # NOTE: whether this picture is too small is no longer guessed from the
    # address. It is measured after the download, further down — see
    # `_too_small()` for why the old address test warned on every save.

    # Duplicate URL guard — same URL already saved on this title (live).
    dup = (
        db.query(SavedPoster)
          .filter(
              SavedPoster.master_title_id == t.id,
              SavedPoster.source_url == src_url,
              SavedPoster.deleted_at.is_(None),
          )
          .first()
    )
    if dup and not confirm_duplicate:
        return JSONResponse(
            {"ok": False, "reason": "duplicate",
             "message": "You already saved this URL on this title. Save again anyway?",
             "filename": dup.filename},
            status_code=409,
        )

    # ── v15: Cross-title duplicate URL warning ────────────────────────
    # Check if this exact URL was already saved today on a DIFFERENT title
    # by this worker. Common on mobile when the clipboard doesn't update.
    # Soft warning only — not a hard block.
    if not confirm_cross_title:
        today_check = local_today()
        cross_dup = (
            db.query(SavedPoster, MasterTitle)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(
                  SavedPoster.user_id == user.id,
                  SavedPoster.source_url == src_url,
                  SavedPoster.deleted_at.is_(None),
                  SavedPoster.original_save_date == today_check,
                  SavedPoster.master_title_id != t.id,
              )
              .first()
        )
        if cross_dup:
            other_poster, other_title = cross_dup
            return JSONResponse(
                {"ok": False, "reason": "cross_title_duplicate",
                 "message": (
                     f"You already used this exact image URL on "
                     f"\"{other_title.title} ({other_title.year})\". "
                     f"This often happens when the clipboard didn't update. "
                     f"Save it here anyway?"
                 ),
                 "other_title": other_title.title,
                 "other_title_id": other_title.id},
                status_code=409,
            )

    # ── THE LIMIT IS A LIMIT HERE TOO ───────────────────────────────────
    # This door used to ask "Save another?" and add a second picture on OK,
    # which is how travel titles ended up holding two (2026-10-09). It now
    # does what the search grid does: offer to SWAP the title's picture for
    # this one. See _stand_down_for_swap.
    soft_limit = _image_limit(db, project)
    live = count_live_posters_for_master(db, t.id)
    replaced_ids: list[int] = []
    stood_down_paths: list = []
    if live >= soft_limit and not replace:
        noun = getattr(project, "item_noun", None) or "image"
        return JSONResponse(
            {"ok": False, "reason": "soft_limit", "can_replace": True,
             "message": (f"This title already has {live} of {soft_limit} "
                         f"{noun}{'' if soft_limit == 1 else 's'}. "
                         f"Replace {'it' if live == 1 else 'them'} "
                         f"with this one?"),
             "current_count": live, "soft_limit": soft_limit},
            status_code=409,
        )

    # NOTHING IS WRITTEN UNTIL THE PICTURE HAS ARRIVED (v287) — see the same
    # note in api_search_save. The fields are set on the title but not
    # flushed; the swap runs after the download.
    today = local_today()
    _ensure_first_save_metadata(t, today)

    # The project's folder segment, resolved once and stamped onto the poster
    # row below so saved_poster_path() never needs a join to rebuild it.
    from ..workspace_migration import project_folder_for
    project_folder = project_folder_for(project)

    folder = title_folder_for(user.username, t.original_save_date,
                              t.title_folder_path, project_folder)

    # Compute next count using DB live-count + folder probe to avoid filename collisions.
    base = count_live_posters_for_master(db, t.id)
    count = base + 1
    target_name = filename_for(t.title, count, src_url)
    target_path = folder / target_name
    while target_path.exists():
        count += 1
        target_name = filename_for(t.title, count, src_url)
        target_path = folder / target_name

    written = _download_to(src_url, target_path)

    if live >= soft_limit:
        swap = _stand_down_for_swap(db, user, t, via="paste_save",
                                    note="Replaced by a pasted image")
        if swap is None:
            target_path.unlink(missing_ok=True)
            return JSONResponse(
                {"ok": False, "reason": "in_pipeline",
                 "message": _SWAP_IN_PIPELINE_MESSAGE,
                 "current_count": live, "soft_limit": soft_limit},
                status_code=409,
            )
        replaced_ids, stood_down_paths = swap

    # Read pixel dimensions from the file we just wrote (zero-dep header parse).
    from ..imghdr_lite import read_file_dimensions
    dims = read_file_dimensions(target_path)
    img_w, img_h = (dims if dims else (None, None))

    # ── TOO SMALL? ASK THE PICTURE, NOT THE ADDRESS ──────────────────────
    #
    # The file has to come down before its real size is known, so the check
    # happens here rather than before the download. That costs one fetch of
    # a picture that may be thrown away, which is the correct trade: the old
    # address-based guess cost a false warning on EVERY save.
    #
    # The file is deleted on refusal. Leaving it would put an unreferenced
    # picture in the worker's folder that no database row points at, which
    # Diagnostics would later report as an orphan.
    # A HARD floor on every side, no override (2026-09-15). confirm_low_quality
    # is no longer consulted — there is no "save anyway" any more.
    min_px = _safe_min_px(db, project)
    if _too_small(img_w, img_h, min_px):
        target_path.unlink(missing_ok=True)
        return JSONResponse(
            {"ok": False, "reason": "low_quality",
             "message": (
                 f"That picture is only {img_w} by {img_h} pixels. Every side "
                 f"must be at least {min_px}px, so this one cannot be saved. "
                 f"Open the picture at full size first, then copy ITS address."
             ),
             "width": img_w, "height": img_h, "min_px": min_px},
            status_code=409,
        )

    # The same picture already under another title? See _same_picture_refusal.
    sha = _picture_fingerprint(target_path)
    refusal = _same_picture_refusal(db, project, t, user, sha,
                                    bool(confirm_same_picture))
    if refusal is not None:
        target_path.unlink(missing_ok=True)
        return refusal

    late = _limit_reached_meanwhile(db, t, soft_limit, target_path)
    if late is not None:
        return late

    # Every check has passed, so the pictures this swap stands down can go.
    for old_sp, old_path in stood_down_paths:
        remove_picture_file(db, old_sp, old_path, reason="worker swapped it")

    sp = SavedPoster(
        master_title_id    = t.id,
        user_id            = user.id,
        username           = user.username,
        project_folder     = project_folder,
        original_save_date = t.original_save_date,
        title_folder_path  = t.title_folder_path,
        filename           = target_name,
        source_url         = src_url,
        file_size          = written,
        # Always 0 now: a too-small picture is refused outright above, so a
        # saved one is never low-quality. The column stays for the history it
        # already holds and for the admin gallery pill that reads it.
        low_quality_url    = 0,
        image_width        = img_w,
        image_height       = img_h,
        # A hand-pasted address. Whether the worker copied it from Google,
        # Brave or anywhere else is not knowable from here, so the honest
        # word is "pasted", not a guess at where the copy happened.
        image_source       = "pasted",
        # Stamped at save time: the same-picture check above reads this
        # column, so a picture saved a minute ago must already carry it.
        content_hash       = sha,
    )
    db.add(sp)
    db.flush()
    flag_submitted = _hand_flags_to_successor(db, replaced_ids, sp.id)

    log_activity(
        db, user=user, action="saved", target_type="saved_poster", target_id=sp.id,
        details={
            "master_id": t.id, "filename": target_name,
            "title_folder": t.title_folder_path, "url": src_url,
            "size": written, "source": "pasted",
            "replaced": replaced_ids,
            "same_picture_confirmed": bool(confirm_same_picture),
        },
    )
    db.commit()

    new_live = count_live_posters_for_master(db, t.id)
    return JSONResponse({
        "ok": True,
        "poster_id": sp.id,
        "filename": target_name,
        "title_folder": t.title_folder_path,
        "saved_count_for_title": new_live,
        "saved_today": count_user_saves_for_date(db, user.username, today),
        "saved_week":  count_user_saves_for_week(db, user.username, today),
        "replaced": bool(replaced_ids),
        "flag_submitted": flag_submitted,
    })


# ── Delete / replace a saved poster ──────────────────────────────────────────

# ── A PICTURE ALREADY MOVING IS NOT THE WORKER'S TO CHANGE ────────────────
# A worker could once reopen a finished title and DELETE, REPLACE or SKIP
# away a picture whose listing was live, or swap the photograph under a
# painting made from the old one (found 2026-09-27). Every door — the grid
# swap, the paste swap, REPLACE, DELETE and SKIP — now asks ONE question,
# pipeline.picture_can_change, and takes the picture out with
# pipeline.take_out_of_pipeline. Since v265 a picture only QUEUED for
# painting, or painted but not yet approved, may still change: a flag can
# arrive weeks later, and its unapproved painting simply leaves Approve
# Artwork. Being painted this minute, approved, uploading or uploaded still
# refuses. The pipeline STATE decides, not times_listed: a RECALLED picture
# has its state reset on purpose so the worker can redo it.


_HELD_MESSAGE = ("That image is being painted right now, its painting is "
                 "already approved, or it is on the marketplace, so it cannot "
                 "be changed here. Try again in a few minutes, or ask the "
                 "admin to recall it or rerun it.")


# ── THE ADMIN'S OWN PICK IS OUT OF EVERY WORKER'S REACH ────────────────────
#
# USE MY OWN PICTURE (v239) puts the owner's chosen picture on a title and
# finishes it. New picks are saved under the admin's user_id, so the
# ownership test below already refuses them — but picks made by the old
# + ADD box carry the WORKER's user_id, and a title-level door (reopen,
# go to, skip) never looks at user_id at all. Asked by every door that could
# reopen, empty or change such a title, and watched by the GUARDED table in
# preflight.py.
_ADMIN_PICK_MESSAGE = ("The admin chose this title's picture himself, so "
                       "the title is finished. It cannot be reopened, "
                       "skipped or changed from here.")


def _refuse_if_admin_chose(db: Session, *, title_id: Optional[int] = None,
                           poster: Optional[SavedPoster] = None) -> None:
    """Raise 409 if this picture, or any live picture on this title, is the
    admin's own pick. Pass whichever of the two the door has."""
    if poster is not None and poster.added_by:
        raise HTTPException(409, _ADMIN_PICK_MESSAGE)
    if title_id is not None and (
            db.query(SavedPoster.id)
              .filter(SavedPoster.master_title_id == title_id,
                      SavedPoster.deleted_at.is_(None),
                      SavedPoster.added_by.isnot(None))
              .first() is not None):
        raise HTTPException(409, _ADMIN_PICK_MESSAGE)


def _load_my_poster(db: Session, user: User, poster_id: int) -> SavedPoster:
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp or sp.deleted_at is not None:
        raise HTTPException(404, "Poster not found.")
    _refuse_if_admin_chose(db, poster=sp)
    if sp.user_id != user.id:
        raise HTTPException(403, "Not your poster.")
    return sp


@router.post("/poster/{poster_id}/delete")
def delete_poster(
    poster_id: int,
    note: str = Form(""),
    reason_source: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Soft-delete a saved poster file.

    Two cases:
      (a) The poster has NO active revisions. Plain deletion — soft-delete
          the row, unlink the file. No admin involvement.
      (b) The poster HAS active revisions (open or awaiting_approval), OR
          is a participant in a similar-pair revision. Each such revision
          RESOLVES itself with a recorded verdict, and the record lands in
          the admin's RECENT DELETIONS panel, which has ACKNOWLEDGE and
          SEND BACK buttons and its own dashboard count.

          The history matters here, because this flow has now swung twice:

          · Round 9 auto-resolved silently — a worker could make a flagged
            image vanish and the admin never learned whether the complaint
            was answered or buried. Bad.
          · Round 11 fixed that by parking the flag at awaiting_approval.
            But the file is unlinked ABOVE, before any of this — so the
            admin was being asked to "approve" something that had already
            happened and could not be refused. A question with one answer
            is a keystroke, not a decision, and the worker's screen said
            "awaiting approval" about nothing (owner's find, 2026-09-13).
          · Round 12 (this): resolve WITH the record. The admin still sees
            every deletion of flagged work — the panel is the protection
            round 11 wanted — but nobody is asked a question that has no
            answer. Same design as skip_acked_at: store what happened,
            not a gate that pretends to hold it.

    Response:
      {ok: true}                         — plain delete (case a)
      {ok: true, flag_closed: true,
       revision_ids: [...]}              — flags recorded closed (case b)
    """
    sp = _load_my_poster(db, user, poster_id)
    if not picture_can_change(db, sp) or not take_out_of_pipeline(db, sp):
        raise HTTPException(409, _HELD_MESSAGE)
    fs_path = saved_poster_path(sp)
    remove_picture_file(db, sp, fs_path, reason="worker deleted it")

    sp.deleted_at = datetime.utcnow()
    sp.delete_note = note.strip() or None

    if reason_source not in ("preset", "manual"):
        reason_source = ""
    submitted_revision_ids: list[int] = []

    # Direct revisions on this poster (simple or similar-where-primary).
    revs = (
        db.query(Revision)
          .filter(
              Revision.saved_poster_id == sp.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .all()
    )
    for r in revs:
        # Resolve with the record — see the docstring for why this is not
        # awaiting_approval. The verdict below is the EXACT prefix the
        # RECENT DELETIONS panel and the dashboard digest match on
        # ("auto-resolved: file deleted…"), which is what puts the record
        # in front of the admin with nothing for anyone to wait on.
        r.status = "resolved"
        r.resolved_by = user.username
        r.resolved_at = datetime.utcnow()
        r.admin_verdict = DELETION_VERDICT_PREFIX + " by worker"
        r.worker_note = (note.strip() or r.worker_note or "")
        r.worker_action = "deleted"
        submitted_revision_ids.append(r.id)

    # Similar-pair revisions where this poster is in related_poster_ids
    # but is NOT the primary saved_poster_id. Same treatment — escalate.
    import json as _json
    sim_revs = (
        db.query(Revision)
          .filter(
              Revision.status.in_(("open", "awaiting_approval")),
              Revision.revision_type == "similar",
              Revision.saved_poster_id != sp.id,
          )
          .all()
    )
    for r in sim_revs:
        try:
            related = _json.loads(r.related_poster_ids or "[]")
        except Exception:
            related = []
        if sp.id in related and r.id not in submitted_revision_ids:
            # Same treatment as the direct flags above, same verdict prefix.
            r.status = "resolved"
            r.resolved_by = user.username
            r.resolved_at = datetime.utcnow()
            r.admin_verdict = DELETION_VERDICT_PREFIX + " by worker"
            r.worker_note = (note.strip() or r.worker_note or "")
            r.worker_action = "deleted"
            submitted_revision_ids.append(r.id)

    # `needs_revision` on the master title — recompute counting any still-
    # active revisions (open OR awaiting_approval) on ANY of the master's
    # posters. The flags on the poster just deleted resolved above, so they
    # no longer count; what can still hold the title flagged is a separate
    # open flag on one of its OTHER images.
    mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if mt:
        # The shared definition — open flags on LIVE pictures only. This
        # door used to count deleted pictures too (2026-09-23).
        db.flush()
        mt.needs_revision = 1 if live_flag_title_ids(db, [mt.id]) else 0

    # If ALL posters on this title are now deleted, reset the title to
    # "pending" so it returns to the pool. Also clean up the empty
    # workspace folder. This prevents ghost titles that show as
    # in_progress with zero posters.
    if mt:
        remaining = (
            db.query(SavedPoster)
              .filter_by(master_title_id=mt.id)
              .filter(SavedPoster.deleted_at.is_(None))
              .count()
        )
        # The reset is WHOLE: it used to keep started_at, the frozen save
        # date and folder, and the old name — the next worker could not
        # RETURN UNWORKED it, and his save was filed under the first
        # worker's date, possibly in a period already paid (site audit,
        # 2026-10-29, v278). A COMPLETE title emptied this way is left for
        # the owner to send back or skip (Diagnostics "complete_empty").
        if remaining == 0 and mt.status in ("in_progress", "complete_pending"):
            mt.status = "pending"
            mt.needs_revision = 0
            mt.completed_at = None
            mt.admin_note = None
            # Unclaim from the worker
            if mt.claimed_by_id:
                u = db.query(User).filter_by(id=mt.claimed_by_id).first()
                if u and u.locked_master_id == mt.id:
                    u.locked_master_id = None
            mt.claimed_by_id = None
            mt.claimed_by_name = None
            mt.claimed_at = None
            mt.started_at = None
            mt.original_save_date = None
            mt.title_folder_path = None
            # Clean up empty date/title folder on disk
            import shutil
            title_dir = saved_poster_path(sp).parent
            if title_dir.is_dir():
                try:
                    # Remove the title subfolder if it's empty (or only has deleted files)
                    remaining_files = list(title_dir.iterdir())
                    if not remaining_files:
                        shutil.rmtree(title_dir, ignore_errors=True)
                except Exception:
                    pass

    log_activity(
        db, user=user, action="deleted", target_type="saved_poster", target_id=sp.id,
        details={"filename": sp.filename, "master_id": sp.master_title_id,
                 "note": note.strip() or None,
                 "reason_source": reason_source or None,
                 "submitted_revisions": submitted_revision_ids},
    )
    db.commit()

    payload = {"ok": True}
    if submitted_revision_ids:
        payload["flag_closed"] = True
        payload["revision_ids"] = submitted_revision_ids
    return JSONResponse(payload)


@router.post("/poster/{poster_id}/replace")
def replace_poster(
    poster_id: int,
    url: str = Form(...),
    worker_note: str = Form(""),
    confirm_low_quality: int = Form(0),
    confirm_same_picture: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Replace a saved poster's bytes (and filename, if URL extension differs).
    Used both for fixing flagged revisions and general redo.

    If the poster has open revisions, those go to 'awaiting_approval' so
    admin can verify the replacement before clearing the flag.

    Returns 409 reason='low_quality' if the new picture measures under the
    limit on BOTH sides; the client can re-call with confirm_low_quality=1.
    """
    sp = _load_my_poster(db, user, poster_id)
    if not picture_can_change(db, sp):
        raise HTTPException(409, _HELD_MESSAGE)
    _mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    ok, reason = _validate_image_url(
        url, db, resolve_project(db, _mt.project_id if _mt else None))
    if not ok:
        raise HTTPException(400, reason)
    src_url = url.strip()

    # Reuse the same poster index so naming stays stable. e.g. "Title 2.jpg" → "Title 2.webp"
    folder = saved_poster_folder(sp)
    folder.mkdir(parents=True, exist_ok=True)
    # Extract the count number from the existing filename ("...{title} {n}.ext")
    m = re.search(r" (\d+)\.(jpg|jpeg|png|webp|gif)$", sp.filename, re.IGNORECASE)
    count = int(m.group(1)) if m else 1

    old_fs = saved_poster_path(sp)
    old_filename = sp.filename
    mt = sp.master_title  # eager via relationship if loaded; safe to access
    new_name = filename_for(mt.title if mt else "Replacement", count, src_url)

    # ── THE NEW PICTURE ARRIVES BEFORE THE OLD ONE LEAVES ────────────────
    #
    # The old file used to be deleted first, which was fine while nothing
    # after the download could refuse. Measuring the picture changed that:
    # a refusal at that point would have left the row pointing at a file
    # that no longer existed, and the worker with nothing at all instead of
    # the image they already had. So the download lands on a temporary name
    # beside it, and the swap only happens once the picture is accepted.
    tmp_target = folder / (new_name + ".incoming")
    try:
        written = _download_to(src_url, tmp_target)
        from ..imghdr_lite import read_file_dimensions
        dims = read_file_dimensions(tmp_target)
        img_w, img_h = (dims if dims else (None, None))

        # Same hard floor, no override (2026-09-15).
        min_px = _safe_min_px(
            db, resolve_project(db, _mt.project_id if _mt else None))
        if _too_small(img_w, img_h, min_px):
            tmp_target.unlink(missing_ok=True)
            return JSONResponse(
                {"ok": False, "reason": "low_quality",
                 "message": (
                     f"That picture is only {img_w} by {img_h} pixels. Every "
                     f"side must be at least {min_px}px, so it cannot replace "
                     f"the current one. Open it at full size and copy ITS "
                     f"address."
                 ),
                 "width": img_w, "height": img_h, "min_px": min_px},
                status_code=409,
            )

        # The same picture already under another title? Checked on the
        # incoming file, before the old one is touched.
        sha = _picture_fingerprint(tmp_target)
        refusal = _same_picture_refusal(
            db, resolve_project(db, _mt.project_id if _mt else None),
            _mt, user, sha, bool(confirm_same_picture)) if _mt else None
        if refusal is not None:
            tmp_target.unlink(missing_ok=True)
            return refusal

        # Accepted. Only NOW does the picture leave the painting queue (or
        # its unapproved painting leave Approve Artwork): doing it before
        # the download would have dropped a painting for a swap that was
        # then refused. A painter claiming it this instant wins.
        if not take_out_of_pipeline(db, sp):
            tmp_target.unlink(missing_ok=True)
            raise HTTPException(409, _HELD_MESSAGE)
        remove_picture_file(db, sp, old_fs, reason="worker replaced it")
        target = folder / new_name
        if target.exists() and target != tmp_target:
            target.unlink(missing_ok=True)
        tmp_target.replace(target)
    except Exception:
        tmp_target.unlink(missing_ok=True)
        raise

    sp.filename        = new_name
    sp.source_url      = src_url
    sp.file_size       = written
    # Always 0: a too-small replacement is refused above, so what lands here
    # is never low-quality.
    sp.low_quality_url = 0
    sp.image_width     = img_w
    sp.image_height    = img_h
    # DIFFERENT BYTES VOID EVERY FACT ABOUT THE OLD ONES — the content
    # fingerprint included, not only the pipeline verdict below. This flow
    # is the ONE place a row's picture changes in place (everywhere else a
    # swap makes a successor row). The fingerprint is re-stamped at once,
    # from the NEW bytes: the same-picture check on the next save reads it.
    # (The place_check_* columns are left alone: the Google place check was
    # removed in v297 and nothing reads them.)
    sp.content_hash          = sha
    # The admin's K mark was earned by the OLD picture; the new one has not
    # been looked at. Cleared with the other facts, or a swapped-in image
    # would sit green in a review the admin believes is finished. WHEN a
    # mark is cleared that way is kept, because it is the only sign a look
    # ever happened — and a swap after a look must reach the admin before
    # the title can complete (utils.pictures_awaiting_your_look, rule c).
    if sp.reviewed_at is not None:
        sp.review_voided_at  = datetime.utcnow()
    sp.reviewed_at           = None

    # ── These are DIFFERENT BYTES, so any post-production verdict on the old
    # ones is void. Without this, a poster that reached failed_processing and
    # was then replaced kept that status forever: the new picture sat behind a
    # judgement passed on a picture that no longer exists, and nothing in the
    # pipeline ever looked at it again.
    #
    # Only terminal states are cleared. A poster mid-flight is left alone —
    # a node is holding it, and yanking it here would hand the same item out
    # twice. Cleared to NULL rather than 'greenlit' so the replacement goes
    # through the normal approval gate instead of inheriting an approval that
    # was given to the previous image.
    if sp.pipeline_status in ("failed_processing", "failed_upload", "unusable"):
        sp.pipeline_status  = None
        sp.process_attempts = 0
        sp.process_error    = None
        sp.claimed_at       = None
        sp.claimed_by       = None

    # Move any open revision on this poster to 'awaiting_approval'.
    # Includes 'similar'-type revisions where this poster is the primary.
    open_revs = (
        db.query(Revision)
          .filter_by(saved_poster_id=sp.id, status="open")
          .all()
    )
    submitted_ids = []
    for r in open_revs:
        r.status = "awaiting_approval"
        r.submitted_at = datetime.utcnow()
        r.worker_note = worker_note.strip() or None
        r.worker_action = "replaced"
        submitted_ids.append(r.id)

    # Also handle 'similar'-type revisions where this poster appears in
    # related_poster_ids (admin marked it as similar to another). Replacing
    # any of the linked posters resolves the comparison.
    import json as _json
    candidate_revs = (
        db.query(Revision)
          .filter(Revision.status == "open", Revision.revision_type == "similar")
          .all()
    )
    for r in candidate_revs:
        try:
            related = _json.loads(r.related_poster_ids or "[]")
        except Exception:
            related = []
        if sp.id in related and r.id not in submitted_ids:
            r.status = "awaiting_approval"
            r.submitted_at = datetime.utcnow()
            r.worker_note = worker_note.strip() or None
            r.worker_action = "replaced"
            submitted_ids.append(r.id)

    # The title's pipeline rollup is derived from its posters, so clearing one
    # above leaves it stale — the title would still read "failed" with nothing
    # under it failing.
    if mt is not None:
        from ..pipeline import recompute_title_status
        recompute_title_status(db, mt)

    log_activity(
        db, user=user, action="replaced", target_type="saved_poster", target_id=sp.id,
        details={"old_filename": old_filename, "new_filename": new_name,
                 "url": src_url, "size": written, "submitted_revisions": submitted_ids},
    )
    db.commit()

    return JSONResponse({
        "ok": True,
        "poster_id": sp.id,
        "filename": new_name,
        "submitted_revisions": submitted_ids,
    })


# ── Mark complete / skip / reopen ────────────────────────────────────────────

def _load_my_master(db: Session, user: User, master_id: int) -> MasterTitle:
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    if t.claimed_by_id != user.id:
        raise HTTPException(403, "Not your title.")
    return t


@router.post("/title/{master_id}/complete")
def title_complete(
    master_id: int,
    comment: str = Form(""),
    reason_source: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Worker clicks DONE on a title.

    Routing depends on whether there are pending changes:

      No active revisions on this title → go straight to 'complete'.
        Normal first-time completion.

      Active revisions exist (open OR awaiting_approval) → route to
        'complete_pending'. All open revisions on the title are escalated
        to awaiting_approval (treated as if the worker actioned them by
        clicking DONE). Admin must explicitly approve the completion via
        the PENDING COMPLETIONS section of /admin/revisions.

    The old force=1 bypass is gone. There is no "mark complete anyway"
    escape hatch — once admin has flagged or once a deletion is pending,
    admin always reviews the final state.

    `reason_source` is a hint about HOW the comment was produced — 'preset'
    if a preset button was clicked, 'manual' if typed. Logged for activity
    log differentiation.
    """
    t = _load_my_master(db, user, master_id)

    # ── v15: Guard — cannot complete a title with zero live posters ────
    # A title is "complete" only when it has at least one poster. If all
    # posters were deleted (e.g. admin flagged the only poster, worker
    # deleted it, admin approved the deletion), completing with 0 posters
    # makes no sense. The worker should skip instead.
    live_count = count_live_posters_for_master(db, t.id)
    if live_count == 0:
        raise HTTPException(
            400,
            "Cannot mark this title as done — it has no posters. "
            "Add at least one poster, or skip the title instead."
        )

    # IMPORTANT: do NOT filter by SavedPoster.deleted_at here. A poster
    # deleted while it had a flag now carries an awaiting_approval revision
    # that admin still needs to see — that absolutely counts toward
    # "should this be complete_pending?".
    active_revs = (
        db.query(Revision)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(
              SavedPoster.master_title_id == t.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .all()
    )

    if reason_source not in ("preset", "manual"):
        reason_source = ""

    # A picture that replaced one the admin flagged or had already looked
    # at, which he has not seen yet, holds the title for him exactly like
    # an open flag does. Without this, delete-flagged → admin acknowledges
    # → new picture → DONE completed silently (owner, 2026-09-27).
    unseen = pictures_awaiting_your_look(db, t.id)

    if active_revs or unseen:
        # Hold the title for admin review. Escalate any still-open revisions
        # to awaiting_approval — clicking DONE counts as "I'm done acting on
        # these, please review". Already-awaiting revisions are left as-is.
        escalated_ids: list[int] = []
        for r in active_revs:
            if r.status == "open":
                r.status = "awaiting_approval"
                r.submitted_at = datetime.utcnow()
                r.worker_note = comment.strip() or r.worker_note or "(none)"
                # If the underlying poster has been soft-deleted but no
                # explicit worker_action was set, treat this as a passive
                # "no-op" submission (worker chose to leave the flag as-is
                # and just submit the title). Admin can decide.
                if r.worker_action is None:
                    sp = db.query(SavedPoster).filter_by(id=r.saved_poster_id).first()
                    r.worker_action = "deleted" if (sp and sp.deleted_at) else "no_action"
                escalated_ids.append(r.id)

        t.status = "complete_pending"
        # We DO NOT set completed_at here — that's the final-approval
        # timestamp. Use updated_at for "when was it submitted".
        t.updated_at = datetime.utcnow()
        t.complete_comment = comment.strip() or None
        # Don't clear admin_note here — admin may have left notes during
        # the flag stage; preserve them for context until approval.
        if user.locked_master_id == master_id:
            user.locked_master_id = None
        log_activity(
            db, user=user, action="submitted_for_completion",
            target_type="master_title", target_id=t.id,
            details={"comment": comment.strip() or None,
                     "reason_source": reason_source or None,
                     "escalated_revisions": escalated_ids,
                     "unseen_replacements": [sp.id for sp in unseen]},
        )
        db.commit()
        return JSONResponse({
            "ok": True,
            "pending_approval": True,
            "message": "Submitted for admin approval — title will show 'awaiting approval' until reviewed.",
        })

    # No active revisions — straight to complete.
    t.status = "complete"
    t.completed_at = datetime.utcnow()
    t.complete_comment = comment.strip() or None
    t.admin_note = None  # auto-clear admin's send-back note when title is finished
    if user.locked_master_id == master_id:
        user.locked_master_id = None
    log_activity(
        db, user=user, action="completed", target_type="master_title", target_id=t.id,
        details={"comment": comment.strip() or None,
                 "reason_source": reason_source or None},
    )
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/title/{master_id}/skip")
def title_skip(
    master_id: int,
    reason: str = Form(""),
    reason_source: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    t = _load_my_master(db, user, master_id)

    # ── A SECOND PRESS OF THE SAME BUTTON IS NOT A SECOND EVENT ────────────
    # The page takes about a second to answer and nothing stopped the worker
    # pressing again, so one skip arrived twice and wrote two identical lines
    # to the Activity Log (owner's find, 2026-09-10). Nothing was corrupted —
    # skipping an already-skipped title changes nothing — but the log is the
    # evidence in a pay dispute, and a log that repeats itself is one the eye
    # learns to skim. The same noise that made "(N/A)" invisible.
    #
    # Guarding the BUTTON was not enough on its own: a slow connection, a
    # double-tap on a phone or a refresh all send it again, and none of those
    # are things the browser can be trusted to prevent. So the server decides
    # whether anything actually changed, which no fast mouse can get round.
    if t.status == "skipped":
        return JSONResponse({"ok": True, "deleted_posters": 0,
                             "unchanged": True})

    # Skipping deletes every live picture on the title, so it gets the same
    # guard as a single delete: nothing already moving may vanish this way.
    _refuse_if_admin_chose(db, title_id=t.id)
    _live = db.query(SavedPoster).filter(
        SavedPoster.master_title_id == t.id,
        SavedPoster.deleted_at.is_(None)).all()
    if not all(picture_can_change(db, sp) for sp in _live) \
            or not all(take_out_of_pipeline(db, sp) for sp in _live):
        raise HTTPException(409, _HELD_MESSAGE)

    t.status = "skipped"
    t.skip_reason = reason.strip() or None
    # Stamp WHEN. The admin's "I have read this" mark compares against this
    # time, so a title skipped again after being read reappears on its own.
    t.skipped_at = datetime.utcnow()
    t.admin_note = None  # clear admin's prior send-back note
    if user.locked_master_id == master_id:
        user.locked_master_id = None
    if reason_source not in ("preset", "manual"):
        reason_source = ""
    # Resolve any active revisions on this title — skip overrides flags.
    # Admin can review in the Skipped panel and send it back if needed.
    active_revs = (
        db.query(Revision)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(
              SavedPoster.master_title_id == t.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .all()
    )
    for r in active_revs:
        r.status = "resolved"
        r.resolved_by = user.username
        r.resolved_at = datetime.utcnow()
        r.admin_verdict = "auto-resolved: title skipped"
    t.needs_revision = 0

    # ── v15: Delete all live posters when skipping ──────────────────────
    # If the worker saved posters under this title and then clicks Skip
    # instead of Confirm/Done, those posters should not exist (they'd
    # otherwise still count towards pay, which makes no sense for a
    # skipped title). Soft-delete every live poster + unlink from disk.
    live_posters = (
        db.query(SavedPoster)
          .filter(
              SavedPoster.master_title_id == t.id,
              SavedPoster.deleted_at.is_(None),
          )
          .all()
    )
    deleted_poster_ids: list[int] = []
    for sp in live_posters:
        fs = saved_poster_path(sp)
        remove_picture_file(db, sp, fs, reason="title skipped")
        sp.deleted_at = datetime.utcnow()
        sp.delete_note = "auto-deleted: title skipped"
        deleted_poster_ids.append(sp.id)

    # Clean up the now-empty title folder on disk.
    if deleted_poster_ids and live_posters:
        import shutil
        title_dir = saved_poster_path(live_posters[0]).parent
        if title_dir.is_dir():
            try:
                remaining_files = list(title_dir.iterdir())
                if not remaining_files:
                    shutil.rmtree(title_dir, ignore_errors=True)
            except Exception:
                pass

    log_activity(
        db, user=user, action="skipped", target_type="master_title", target_id=t.id,
        details={"reason": reason.strip() or None,
                 "reason_source": reason_source or None,
                 "resolved_flags": len(active_revs),
                 "deleted_posters": deleted_poster_ids},
    )
    db.commit()
    return JSONResponse({"ok": True, "deleted_posters": len(deleted_poster_ids)})


@router.post("/title/{master_id}/reopen")
def title_reopen(
    master_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    t = _load_my_master(db, user, master_id)
    if t.status not in ("complete", "skipped"):
        raise HTTPException(400, "Title isn't completed or skipped.")
    _refuse_if_admin_chose(db, title_id=t.id)
    t.status = "in_progress"
    t.completed_at = None
    t.skip_reason = None
    log_activity(db, user=user, action="reopened", target_type="master_title", target_id=t.id)
    db.commit()
    return JSONResponse({"ok": True})


# ── Revisions (resolve directly without replace, e.g. user fixed elsewhere) ──

@router.post("/revisions/{revision_id}/resolve")
def resolve_revision(
    revision_id: int,
    worker_note: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Worker says 'I've handled this' — sends to admin for approval."""
    rev = db.query(Revision).filter_by(id=revision_id).first()
    if not rev:
        raise HTTPException(404, "Revision not found.")
    sp = db.query(SavedPoster).filter_by(id=rev.saved_poster_id).first()
    if not sp or sp.user_id != user.id:
        raise HTTPException(403, "Not your revision.")
    # Only an OPEN flag can be sent. This flipped any flag, so a closed one
    # (an old page, a second click after the admin approved) went back on
    # his list and held its picture's pay and painting again (site audit,
    # 2026-10-29). Already sent is not an error: nothing changes.
    if rev.status == "awaiting_approval":
        return JSONResponse({"ok": True, "already": True})
    if rev.status != "open":
        raise HTTPException(409, "This flag is already closed. Reload the page.")
    rev.status = "awaiting_approval"
    rev.submitted_at = datetime.utcnow()
    rev.worker_note = worker_note.strip() or None
    log_activity(db, user=user, action="submitted_for_approval", target_type="revision", target_id=rev.id)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/receipts/{run_id}/not_received")
def receipt_not_received(
    run_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    v15: Worker indicates they have NOT received a pushed payment.
    Sets not_received_at so admin can follow up. The receipt disappears
    from the worker's dashboard (same as ack), but admin sees the
    'not_received' status instead of 'acknowledged'.
    """
    from ..models import PaymentRun
    run = db.query(PaymentRun).filter_by(id=run_id).first()
    if run is None or run.worker_id != user.id:
        raise HTTPException(404, "Receipt not found.")
    if run.pushed_at is None:
        raise HTTPException(400, "Receipt was never pushed to you.")
    if run.ack_at is not None:
        raise HTTPException(400, "Already acknowledged.")
    if run.not_received_at is None:
        run.not_received_at = datetime.utcnow()
        log_activity(db, user=user, action="receipt_not_received", target_type="payment_run", target_id=run.id)
        db.commit()
    return JSONResponse({"ok": True})


# ── Serve own files (for in-page preview) ───────────────────────────────────

@router.get("/file_own/{poster_id}")
def serve_own_file(
    poster_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp or sp.deleted_at is not None or sp.user_id != user.id:
        raise HTTPException(404, "File not found.")
    p = saved_poster_path(sp)
    if not p.is_file():
        raise HTTPException(404, "File missing on disk.")
    return FileResponse(p)


# ── Chat (worker side) ─────────────────────────────────────────────────────

@router.get("/api/chat")
def chat_poll(
    after: int = Query(0, ge=0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Worker view: poll the (admin, me) thread.
    `after` is the highest message id the client already has — server returns
    only newer ones, plus an unread count summary.
    """
    from ..chat import list_messages, serialize_message, unread_count
    rows = list_messages(db, worker_id=user.id, after_id=(after or None), limit=200)
    return JSONResponse({
        "ok": True,
        "messages": [serialize_message(m) for m in rows],
        "unread":   unread_count(db, worker_id=user.id, viewer_id=user.id),
    })


@router.post("/api/chat/send")
def chat_send(
    body: str = Form(""),
    image_url: str = Form(""),
    file: Optional[UploadFile] = File(None),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    from ..chat import send_message, serialize_message, save_chat_image
    try:
        image_path = save_chat_image(file) if (file and file.filename) else None
        msg = send_message(db, worker_id=user.id, sender=user, body=body,
                           image_path=image_path, image_url=image_url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if getattr(msg, "_is_repeat", False):
        # A double press of the same message — nothing new was written.
        return JSONResponse({"ok": True, "repeat": True,
                             "message": serialize_message(msg)})
    log_activity(db, user=user, action="chat_sent", target_type="chat", target_id=msg.id,
                 details={"image": bool(msg.image_path or msg.image_url)})
    db.commit()
    return JSONResponse({"ok": True, "message": serialize_message(msg)})


@router.get("/api/chat/image/{message_id}")
def chat_image(
    message_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Serve an uploaded chat image to the worker — ONLY from their own thread.
    A worker must never be able to pull an image out of another worker's
    conversation by guessing a message id, so the thread is checked here.
    """
    from ..config import WORKSPACE_DIR
    from ..models import ChatMessage
    msg = db.query(ChatMessage).filter_by(id=message_id).first()
    if msg is None or not msg.image_path or msg.worker_id != user.id:
        raise HTTPException(404, "No image.")
    path = (WORKSPACE_DIR / msg.image_path)
    if not path.exists():
        raise HTTPException(404, "Image file missing.")
    return FileResponse(str(path))


@router.post("/api/chat/mark_read")
def chat_mark_read(
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Worker marks their own thread as read."""
    from ..chat import mark_read
    mark_read(db, worker_id=user.id, viewer_id=user.id)
    db.commit()
    return JSONResponse({"ok": True})


# ── Payment receipts (worker acknowledge) ──────────────────────────────────

@router.post("/api/receipts/{run_id}/ack")
def acknowledge_receipt(
    run_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Worker confirms they saw a pushed receipt. After ack, the receipt
    disappears from their dashboard and the admin sees the ack timestamp.
    """
    from ..models import PaymentRun
    run = db.query(PaymentRun).filter_by(id=run_id).first()
    if run is None or run.worker_id != user.id:
        raise HTTPException(404, "Receipt not found.")
    if run.pushed_at is None:
        raise HTTPException(400, "Receipt was never pushed to you.")
    if run.ack_at is None:
        run.ack_at = datetime.utcnow()
        log_activity(db, user=user, action="receipt_ack", target_type="payment_run", target_id=run.id)
        db.commit()
    return JSONResponse({"ok": True})


@router.get("/chat", response_class=HTMLResponse)
def chat_view(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """
    Worker chat page — they only ever see one thread (with admins).
    Admins hitting this URL get bounced to the admin chat hub.
    """
    if user.role == "admin":
        return RedirectResponse("/admin/chat", status_code=302)
    return templates.TemplateResponse(
        request, "user_chat.html",
        {"user": user, "active_tab": "chat"},
    )


# ── Save history (worker transparency) ────────────────────────────────────

@router.get("/history", response_class=HTMLResponse)
def history_view(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    """
    Worker-facing save history. Shows one row per day they worked, with the
    poster count + computed amount based on the current rate. Clicking a day
    expands to the per-title breakdown (loaded via /api/history/day).
    """
    if user.role == "admin":
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(
        request, "user_history.html",
        {"user": user, "active_tab": "history"},
    )


# How the worker's history names each reason from payments.unpayable_reasons.
# A picture with no reason is eligible.
_HISTORY_BUCKET = {
    "paid": "paid",
    "flag": "pending",
    "look": "pending",
    "title_paid": "not_paid",
}


@router.get("/api/history/days")
def api_history_days(
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Per-day summary for the current worker — one row per save_date that
    has at least one live poster. Each row breaks the count into:
       paid       — already in a past PaymentRun
       eligible   — counts toward future pay
       pending    — an open flag, or a new picture the admin has not
                    checked yet (paid once he approves it)
       not_paid   — a new picture on a title already paid for; a title
                    is paid once (owner, 2026-09-29)
    Plus the computed amount for the eligible bucket at the current rate.
    Newest day first.
    """
    from ..payments import (
        get_rate_kes, parse_decimal, payable_criteria, unpayable_reasons,
    )
    rate = get_rate_kes(db)
    rate_dec = parse_decimal(rate)

    # Every picture this worker could be paid for (payments.payable_criteria
    # — the same rows the payment run starts from), with its save date.
    rows = (
        db.query(SavedPoster.id, SavedPoster.original_save_date,
                 MasterTitle.project_id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(*payable_criteria(user.id))
          .all()
    )
    if not rows:
        return JSONResponse({"ok": True, "days": [], "rate_kes": str(rate_dec)})

    # Why each one is not payable now — ONE answer shared with the admin's
    # Payments page (payments.unpayable_reasons), so the worker is never
    # shown money the payment run will not send. This used to be a copy of
    # the flag rules alone, which counted a replacement on an already-paid
    # title as "eligible" (2026-09-29).
    reasons = unpayable_reasons(db, user.id, {pid for pid, _d, _p in rows})

    # Bucket by date.
    from ..pipeline import _default_project_id
    default_pid = _default_project_id(db)
    names = {p.id: p.name for p in db.query(Project).all()}

    by_day: dict[str, dict] = {}
    for pid, d, proj_id in rows:
        key = d.isoformat()
        b = by_day.setdefault(key, {"date": key, "paid": 0, "eligible": 0,
                                    "pending": 0, "not_paid": 0,
                                    "by_project": {}})
        b[_HISTORY_BUCKET.get(reasons.get(pid), "eligible")] += 1
        name = names.get(proj_id or default_pid, "")
        b["by_project"][name] = b["by_project"].get(name, 0) + 1

    days = sorted(by_day.values(), key=lambda r: r["date"], reverse=True)
    # Compute amounts.
    for d in days:
        # Eligible amount = eligible_count × rate. Paid amount = paid_count × rate
        # (assumes rate didn't change — informational only; the actual paid
        # amount is on the PaymentRun row, which we surface elsewhere).
        d["eligible_amount_kes"] = str(rate_dec * d["eligible"])
        d["paid_amount_kes"]     = str(rate_dec * d["paid"])
        # Rendered only when a day actually spans more than one project.
        # On a single-project day it would restate the total in words.
        split = d.pop("by_project", {})
        d["project_split"] = (
            " · ".join(f"{name} {n}" for name, n in
                       sorted(split.items(), key=lambda kv: -kv[1]))
            if len(split) > 1 else ""
        )

    return JSONResponse({
        "ok": True,
        "days":      days,
        "rate_kes":  str(rate_dec),
    })


@router.get("/api/history/day/{d}")
def api_history_day(
    d: str,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    Per-title breakdown for a single date: each MasterTitle the worker
    saved on that day with the count of live posters + their state
    (paid / eligible / pending).
    """
    from ..payments import payable_criteria, unpayable_reasons
    try:
        target_d = date_type.fromisoformat(d)
    except ValueError:
        raise HTTPException(400, "Bad date.")

    # Same rows and same reasons as /api/history/days above.
    rows = (
        db.query(SavedPoster.id, SavedPoster.master_title_id,
                 MasterTitle.title, MasterTitle.year, MasterTitle.project_id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(
              *payable_criteria(user.id),
              SavedPoster.original_save_date == target_d,
          )
          .all()
    )
    if not rows:
        return JSONResponse({"ok": True, "date": d, "titles": []})

    reasons = unpayable_reasons(db, user.id, {r[0] for r in rows})

    # Aggregate per master title.
    from ..pipeline import _default_project_id
    default_pid = _default_project_id(db)
    names = {p.id: p.name for p in db.query(Project).all()}

    by_title: dict[int, dict] = {}
    for pid, mid, title, year, proj_id in rows:
        b = by_title.setdefault(mid, {
            "master_id": mid, "title": title, "year": year,
            # NULL project_id means the DEFAULT project, not "no project" —
            # the 101,605 imported rows are all NULL.
            "project": names.get(proj_id or default_pid, ""),
            "paid": 0, "eligible": 0, "pending": 0, "not_paid": 0, "total": 0,
        })
        b["total"] += 1
        b[_HISTORY_BUCKET.get(reasons.get(pid), "eligible")] += 1

    titles = sorted(by_title.values(), key=lambda r: r["title"].lower())
    return JSONResponse({"ok": True, "date": d, "titles": titles})


# ── Worker performance stats ────────────────────────────────────────────────

@router.get("/stats", response_class=HTMLResponse)
def stats_page(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """Worker's own stats page — chart + totals + records + pace deltas."""
    if user.role == "admin":
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(
        request, "user_stats.html",
        {"user": user, "active_tab": "stats",
         # Only the projects this worker actually covers. A filter listing
         # niches they have never touched would be a list of zeroes.
         "projects": allowed_projects(db, user)},
    )


@router.get("/api/stats/me")
def api_stats_me(
    request: Request,
    project_id: int = Query(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
):
    """
    JSON stats for the current worker. Drives the /stats page.

    Combined across every project by default — a worker's throughput is one
    number, and a two-niche worker being shown half of their own output is
    both wrong and demoralising. `project_id` narrows it.

    The filter is checked against the worker's OWN projects rather than
    trusted: without that, editing the query string would let anyone read
    how much work exists in a niche they have no part in.
    """
    from ..stats import compute_worker_stats

    allowed = {p.id for p in allowed_projects(db, user)}
    if project_id and project_id not in allowed:
        raise HTTPException(403, "That project is not assigned to you.")

    data = compute_worker_stats(db, worker_id=user.id, is_admin_view=False,
                                project_id=project_id or None)
    return JSONResponse(data)
