"""
Admin-facing routes. Mounted under /admin.

Endpoints:
    GET  /admin                           → dashboard (counts + per-user stats)
    GET  /admin/users                     → user management page
    POST /admin/users/create              → create user
    POST /admin/users/{id}/toggle         → toggle is_active
    POST /admin/users/{id}/reset_password → set new password
    POST /admin/users/{id}/release_queue  → release ALL claims (started or not) back to pending
    GET  /admin/master                    → paginated master sheet view
    GET  /admin/api/master                → JSON paginated master (same paging used by user/master)
    POST /admin/master/{id}/status        → set status for one row (admin override)
    POST /admin/master/bulk_status        → bulk status change for filtered/selected ids
    POST /admin/master/clear              → wipe all master rows
    POST /admin/master/upload             → start background import
    GET  /admin/import/{id}               → poll import status
    GET  /admin/browse                    → image browser shell
    GET  /admin/api/browse                → JSON of all live posters for (worker, date)
    GET  /admin/file/{poster_id}          → serve a SavedPoster image
    POST /admin/poster/{id}/flag          → flag a SavedPoster
    POST /admin/poster/{id}/unflag        → resolve all open flags on a poster
    GET  /admin/revisions                 → revisions list page
    GET  /admin/audit                     → activity log page
    GET  /admin/api/audit                 → activity log JSON
    GET  /admin/api/tree                  → workspace fs tree
    POST /admin/zip/start                 → start background zip job
    GET  /admin/zip/status/{job_id}       → poll zip job
    GET  /admin/zip/download/{job_id}     → download finished zip
"""

from __future__ import annotations

import csv
import io
import json
import os
import re
import shutil
import threading
import time
import zipfile
from datetime import date, date as date_type, datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from ..audit import log as log_activity
from ..auth import hash_password, require_admin
from ..config import MASTER_PAGE_SIZE
from ..config import WORKSPACE_DIR
from ..db import SessionLocal, get_db
from ..models import (
    ActivityLog, AppSetting, ChatMessage, ChatReadState,
    DELETION_VERDICT_PREFIX,
    ImportJob, MasterTitle, PaymentRun, ProcessedImage, Project, Revision,
    SavedPoster, UploadAccount, UploadTracking, User, UserProject,
)
from ..pipeline import (RELIST_WAITING, WAITING_REVIEW_STATES,
                        ensure_default_project, pull_back_pictures)
from ..projects import (
    active_project, allowed_projects, project_by_slug, remember_project,
    scope_titles, set_project_cookie,
)
from ..timeutil import fmt_local, local_today
from ..templating import templates, _flag_history
from .. import teaching
from ..rejected_originals import remove_picture_file
from ..utils import (
    count_live_posters_for_master,
    count_user_saves_for_date, count_user_saves_for_week,
    list_date_folders, list_users_with_workspaces, live_flag_title_ids,
    pictures_awaiting_your_look,
    safe_under_workspace, saved_later_on, saved_poster_folder, saved_poster_path,
)


router = APIRouter(prefix="/admin")
# Actions that exist only for projects with workers and painting refuse in
# a quote-posters tab (quotes_view.travel_only, 2026-12-08).
from ..quotes_view import travel_only as _travel_only
TRAVEL_ONLY = Depends(_travel_only)


# ── Project switching ────────────────────────────────────────────────────────
#
# The active project is session state, not part of the URL — see the module
# docstring in app/projects.py for why. These two routes are the only way it
# changes, which keeps the "where am I" logic in one place.

@router.get("/project/{slug}")
def enter_project(
    slug: str,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Enter a project. The nav replaces itself from here on."""
    proj = project_by_slug(db, slug)
    if proj is None:
        raise HTTPException(status_code=404, detail="No such project")

    # Land on the project HOME — the "what is going on" page — rather than
    # in the middle of one specific job. Owner's request, 2026-09-06.
    resp = RedirectResponse(url="/admin/home", status_code=303)
    set_project_cookie(resp, proj)
    remember_project(db, admin, proj)
    db.commit()
    return resp


@router.get("/projects/exit")
def exit_project(admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """Back out to the master level."""
    resp = RedirectResponse(url="/admin", status_code=303)
    set_project_cookie(resp, None)
    remember_project(db, admin, None)
    db.commit()
    return resp


def current_project(request: Request, admin: User, db: Session) -> Project:
    """
    The project a project-scoped route operates on.

    Falls back to the default project rather than erroring, because every
    existing page was written before projects existed and its behaviour on a
    single-project install must be byte-identical to what it does today.
    """
    return active_project(request, db, admin) or ensure_default_project(db)


def workers_page_elsewhere(request: Request, admin: User, db: Session):
    """
    A redirect to the project's Home when the project has NO workers.

    Stats, Usage and Peek describe workers and paid painting. Opened inside
    the quote posters (no workers) they showed travel's people and numbers,
    a door from one project into the other's machinery (owner, 2026-12-08).
    The nav hides them there; this closes a typed URL or old bookmark too.
    """
    from ..pipeline import project_has_sourcing
    proj = active_project(request, db, admin)
    if proj is not None and not project_has_sourcing(proj):
        return RedirectResponse(url="/admin/home", status_code=303)
    return None


def projects_with_workers(db: Session) -> list:
    """Projects a worker filter may offer: never one that has no workers."""
    from ..pipeline import project_has_sourcing
    return [p for p in db.query(Project).order_by(Project.id.asc()).all()
            if project_has_sourcing(p)]


# ── The project home page, and the pulse behind every screen ────────────────

@router.get("/home", response_class=HTMLResponse)
def project_home(request: Request, admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    """
    What greets you when you open a project: where everything stands, and
    what is waiting on YOU. Added 2026-09-06 at the owner's request — landing
    straight in a work screen answered a question nobody had asked yet.

    The numbers are fetched by /admin/api/pulse from the page's own script,
    so this route stays a cheap shell and the strip refreshes live.
    """
    return templates.TemplateResponse(
        request, "admin_project_home.html",
        {"user": admin, "admin": admin, "active_tab": "home"})


def _skip_is_unread():
    """
    The ONE spelling of "this skip is still waiting on the admin".

    A skip is waiting until it is acknowledged, and again the moment it is
    skipped anew after the acknowledgement — the comparison, never a flag,
    so nothing has to be remembered or cleared. Both the WAITING ON YOU
    count and the Skipped page's split use THIS condition, because two
    spellings of one rule drift and the copy that breaks is the newer one.
    """
    return or_(MasterTitle.skip_acked_at.is_(None),
               and_(MasterTitle.skipped_at.isnot(None),
                    MasterTitle.skipped_at > MasterTitle.skip_acked_at))


# What the worker machine's jobs are called on the screen. Painting and
# uploading are left out on purpose: they are counted in PICTURES, which is
# the more useful number ("3 painting" beats "1 paint job").
_JOB_WORDS = {
    "listing_check":   "checking listings",
    "listing_swap":    "swapping listing pictures (removed v289)",
    "earnings_read":   "reading the money",
    "profile_cleanup": "tidying a browser profile",
    "test_download":   "running a download test",
    "test_process":    "running a paint test",
    "test_upload":     "running an upload test",
}


def _pulse_projects(db: Session, proj, node_names: list) -> dict:
    """
    The sidebar status panel's facts, PER PROJECT (2026-12-08).

    The owner: with two projects on one machine he could not tell "which one
    is doing which work". The old strip summed everything across projects;
    this says the same numbers split by project, so the panel can put the
    project's own tag beside each one. Every count is one GROUP BY, so the
    whole answer is a handful of queries whatever the number of projects.

    Pictures belong to a project through their master title; a title with
    no project is the default project's (the 101,605 old rows), exactly as
    projects.project_scope() decides it.
    """
    from .. import pipeline as P
    from ..models import AIBatch, AIBatchItem, PipelineJob, Project as _Project

    projects = (db.query(_Project).filter(_Project.is_active == 1)
                  .order_by(_Project.id).all())
    default_id = next((p.id for p in projects
                       if p.slug == P.DEFAULT_PROJECT_SLUG), None)

    def grouped(rows):
        out = {}
        for pid, n in rows:
            key = pid if pid is not None else default_id
            out[key] = out.get(key, 0) + int(n or 0)
        return out

    def posters(*cond):
        return grouped(db.query(MasterTitle.project_id, func.count(SavedPoster.id))
                         .select_from(SavedPoster)
                         .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                         .filter(SavedPoster.deleted_at.is_(None), *cond)
                         .group_by(MasterTitle.project_id).all())

    processing = SavedPoster.pipeline_status == "processing"
    in_batch = SavedPoster.claimed_by.like("batch:%")
    on_node = SavedPoster.claimed_by.in_(node_names or ["\x00"])
    painting_server = posters(processing, ~on_node,
                              or_(SavedPoster.claimed_by.is_(None), ~in_batch))
    painting_node = posters(processing, on_node)
    to_paint = posters(SavedPoster.pipeline_status == "greenlit")

    step2_out = grouped(db.query(AIBatch.project_id, func.count(AIBatchItem.id))
                          .join(AIBatch, AIBatch.id == AIBatchItem.batch_id)
                          .filter(AIBatch.stage == 2, AIBatch.collected_at.is_(None),
                                  AIBatchItem.outcome.is_(None))
                          .group_by(AIBatch.project_id).all())
    at_openai = posters(processing, in_batch)
    for pid, n in step2_out.items():
        at_openai[pid] = at_openai.get(pid, 0) + n

    def images(*cond):
        return grouped(db.query(ProcessedImage.project_id, func.count(ProcessedImage.id))
                         .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                         .filter(ProcessedImage.is_current == 1,
                                 SavedPoster.deleted_at.is_(None), *cond)
                         .group_by(ProcessedImage.project_id).all())
    step2_waiting = images(ProcessedImage.review_status == "step2")
    # The same spelling as the nav's Approve Artwork badge (current rows
    # only, live posters only), so the panel and the badge agree.
    to_approve = images(ProcessedImage.review_status == "pending")

    def uploads(status):
        return grouped(db.query(UploadTracking.project_id, func.count(UploadTracking.id))
                         .filter(UploadTracking.status == status)
                         .group_by(UploadTracking.project_id).all())
    uploading = uploads("uploading")
    to_upload = uploads("pending")

    jobs, shared_jobs = {}, []
    try:
        for pid, kind in (db.query(PipelineJob.project_id, PipelineJob.kind)
                            .filter(PipelineJob.status == "running")
                            .distinct().all()):
            if kind in ("process", "upload"):
                continue
            word = _JOB_WORDS.get(kind, (kind or "").replace("_", " "))
            bucket = shared_jobs if pid is None else jobs.setdefault(pid, [])
            if word not in bucket:
                bucket.append(word)
    except Exception:      # noqa: BLE001 — the panel must never 500
        pass

    # A project with no workers (quote posters) counts what waits for you
    # in QUOTES — one decision covers a quote's White and Black — with the
    # same helper its nav badge uses, so the panel and the badge agree.
    from .. import quotes_view as QV
    from .. import quotes as Q
    rerendering = {}
    for p in projects:
        if QV.is_quotes(p):
            to_approve[p.id] = QV._current_quotes(
                db, p, ProcessedImage.review_status == "pending")
            rerendering[p.id] = Q.rerendering_quotes(db, p)

    out = []
    for p in projects:
        sourcing = P.project_has_sourcing(p)
        out.append({
            "id": p.id, "slug": p.slug, "name": p.name,
            # The same two letters as the brand in the top bar (base.html
            # `proj.name[:2]`), so the tag and the header match.
            "tag": (p.name or p.slug or "?")[:2].upper(),
            "active": bool(proj is not None and proj.id == p.id),
            "sourcing": sourcing,
            "prerendered": (p.processor or "") in P.PRERENDERED_PROCESSORS,
            "painting": painting_server.get(p.id, 0),
            "at_openai": at_openai.get(p.id, 0),
            "to_paint": to_paint.get(p.id, 0),
            "step1_off": bool(p.processor == "gpt" and not P.step1_open(db, p)),
            "to_step2": max(0, step2_waiting.get(p.id, 0) - step2_out.get(p.id, 0)),
            "to_approve": to_approve.get(p.id, 0),
            "to_upload": to_upload.get(p.id, 0),
            # Quotes sent back to the renderer, no new version yet (v337).
            "rerendering": rerendering.get(p.id, 0),
            # What the WINDOWS MACHINE is doing for this project right now.
            "node": {"uploading": uploading.get(p.id, 0),
                     "painting": painting_node.get(p.id, 0),
                     "jobs": jobs.get(p.id, [])},
        })

    # THE SERVER RENDERER (quote posters). Its own report, plus how old the
    # report is from the FILE's clock — the renderer writes its time in its
    # own container's zone, which the site cannot be sure of.
    renderer = None
    rp = next((p for p in projects
               if (p.processor or "") in P.PRERENDERED_PROCESSORS), None)
    if rp is not None:
        from .. import quotes as Q
        st = Q.runner_status()
        age = None
        try:
            age = int(time.time() - (Q.QUOTES_DIR / "runner_status.json").stat().st_mtime)
        except OSError:
            pass
        # `current` is the engine's poster id; the owner never sees raw ids
        # (2026-12-08): the panel shows the titles the site knows instead.
        from .. import quotes_view as QV
        try:
            titles = QV.working_on(db, st)["titles"]
        except Exception:      # noqa: BLE001 — the panel must never 500
            titles = []
        renderer = {"project": rp.slug, "age_s": age, "titles": titles,
                    **{k: st.get(k) for k in ("state", "why", "done", "total",
                                              "ready", "needs_look", "failed",
                                              "reason", "last_error", "at")}}
    return {"projects": out, "shared_jobs": shared_jobs, "renderer": renderer}


@router.get("/api/pulse")
def api_pulse(request: Request, admin: User = Depends(require_admin),
              db: Session = Depends(get_db)):
    """
    One cheap answer to "what is going on right now", polled by the status
    strip on EVERY admin screen and by the project home page.

    ════════════════════════════════════════════════════════════════════════
    ONE ENDPOINT, ONE TIMER
    ════════════════════════════════════════════════════════════════════════
    Five widgets each polling their own endpoint would mean five requests
    per open tab every few seconds. Everything the strip, the nav badges and
    the home page need rides in this single reply, and they all share one
    timer in pulse.js.

    A shared fact is reported here whatever screen you are on — the rule
    from the node-offline incident: an alarm displayed inside one project is
    invisible to every other one.
    """
    from .. import pipeline as P
    from ..models import WorkerNode

    now = datetime.utcnow()
    proj = active_project(request, db, admin)

    # ── The machines (shared, always reported) ──────────────────────────
    stale_after = now - timedelta(minutes=5)
    nodes = db.query(WorkerNode).filter(WorkerNode.is_enabled == 1).all()
    offline = [n.name for n in nodes
               if not (n.last_seen_at and n.last_seen_at > stale_after)]

    # A painting sitting in a BATCH at OpenAI is 'processing' too, but it is
    # not the machine working this second — it may be a day away. Counted
    # apart, so "1,142 painting" never reads as a busy machine (v266).
    processing_now = (db.query(func.count(SavedPoster.id))
                        .filter(SavedPoster.pipeline_status == "processing",
                                or_(SavedPoster.claimed_by.is_(None),
                                    ~SavedPoster.claimed_by.like("batch:%")),
                                SavedPoster.deleted_at.is_(None)).scalar() or 0)
    from ..models import AIBatch, AIBatchItem, Project as _Project
    at_openai = (db.query(func.count(SavedPoster.id))
                   .filter(SavedPoster.pipeline_status == "processing",
                           SavedPoster.claimed_by.like("batch:%"),
                           SavedPoster.deleted_at.is_(None)).scalar() or 0) \
        + (db.query(func.count(AIBatchItem.id))
             .join(AIBatch, AIBatch.id == AIBatchItem.batch_id)
             .filter(AIBatch.stage == 2, AIBatch.collected_at.is_(None),
                     AIBatchItem.outcome.is_(None)).scalar() or 0)
    step2_waiting = max(0, (db.query(func.count(ProcessedImage.id))
                              .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                              .filter(ProcessedImage.is_current == 1,
                                      ProcessedImage.review_status == "step2",
                                      SavedPoster.deleted_at.is_(None)).scalar() or 0)
                        - (db.query(func.count(AIBatchItem.id))
                             .join(AIBatch, AIBatch.id == AIBatchItem.batch_id)
                             .filter(AIBatch.stage == 2, AIBatch.collected_at.is_(None),
                                     AIBatchItem.outcome.is_(None)).scalar() or 0))
    # Projects whose STEP 1 is switched off, so "N to paint" can say why it
    # is not moving instead of looking like a jam.
    step1_off = [p.name for p in db.query(_Project).filter(
                     _Project.is_active == 1, _Project.processor == "gpt").all()
                 if not P.step1_open(db, p)]
    uploading_now = (db.query(func.count(UploadTracking.id))
                       .filter(UploadTracking.status == "uploading")
                       .scalar() or 0)

    # ── WHAT IS QUEUED BEHIND THE MACHINE ───────────────────────────────
    #
    # "Machine on, idle" was true and told the owner nothing: idle with a
    # hundred images waiting is a fault, and idle with nothing waiting is a
    # finished day. The strip could not tell those apart, so these two
    # counts are what turn it into an answer (owner's ask 2026-09-09).
    #
    # Counted across EVERY project on purpose, exactly like the two counts
    # above. The machine is shared, so a number about the machine that only
    # covered the project you happen to be standing in would be the very
    # defect rule 3b is about.
    process_waiting = (db.query(func.count(SavedPoster.id))
                         .filter(SavedPoster.pipeline_status == "greenlit",
                                 SavedPoster.deleted_at.is_(None)).scalar() or 0)
    upload_waiting = (db.query(func.count(UploadTracking.id))
                        .filter(UploadTracking.status == "pending")
                        .scalar() or 0)

    run = P.run_mode_state(db, proj)
    quiet = run.get("quiet") or {}

    def _running_job_kinds(db):
        """
        What the worker machine is running right now, by kind, in plain words.

        ════════════════════════════════════════════════════════════════════
        WHY THIS IS DERIVED RATHER THAN COUNTED
        ════════════════════════════════════════════════════════════════════
        The strip used to build "doing now" from two numbers — pictures being
        painted and pictures being uploaded. Those are counts of IMAGES in a
        state, so they can only ever describe two of the machine's eight
        jobs. A listing check or an earnings read has no picture attached, so
        the strip read "nothing" while one ran for an hour.

        The jobs table already stores the kind of every job, so this asks the
        table instead of keeping a counter per kind. Adding a ninth kind then
        costs nothing — it shows up because it is in the table, which is the
        same reason `scan_incomplete` is a query rather than a flag.

        The words are for the owner, not for the code. `earnings_read` is a
        key in a database; "reading the money" is what he would call it.
        """
        from ..models import PipelineJob

        # PAINTING AND UPLOADING ARE LEFT OUT ON PURPOSE. They already have
        # their own counts above, said in images rather than in jobs, which
        # is the more useful number — "3 painting" beats "1 paint job".
        SAY = _JOB_WORDS     # module level: the sidebar panel says them per project too
        try:
            kinds = [k for (k,) in db.query(PipelineJob.kind)
                     .filter(PipelineJob.status == "running").distinct().all()]
        except Exception:      # noqa: BLE001 — the strip must never 500
            return []
        # An unknown kind is SHOWN, spelled out from its own name, rather
        # than dropped. A job the strip cannot name is still a job running,
        # and silence about it is the fault this whole change is fixing.
        return [SAY.get(k, (k or "").replace("_", " ")) for k in sorted(kinds)
                if k not in ("process", "upload")]

    workers_online = (db.query(func.count(User.id))
                        .filter(User.role == "worker", User.is_deleted == 0,
                                User.last_seen_at > now - timedelta(minutes=5))
                        .scalar() or 0)

    # ── THE LAST THING A WORKER DID (owner's ask, 2026-09-15) ───────────
    # The newest activity-log row made by a WORKER — never the admin's own
    # actions — as one readable line with month-day and time, no year. One
    # entry across all workers, so a glance at the strip answers "is anyone
    # actually working" without opening the log. Joined on the user's ROLE
    # rather than trusting the denormalised username, because the role is
    # the fact this filter is actually about.
    last_worker_action = None
    try:
        import json as _json
        from ..models import ActivityLog
        act = (db.query(ActivityLog)
                 .join(User, ActivityLog.user_id == User.id)
                 .filter(User.role == "worker")
                 .order_by(ActivityLog.id.desc())
                 .first())
        if act is not None:
            SAY = {"saved": "saved", "deleted": "deleted",
                   "replaced": "replaced", "resolved": "answered a flag on",
                   "claimed": "claimed", "released": "released",
                   "completed": "completed", "skipped": "skipped",
                   "chat_sent": "sent a chat message",
                   "receipt_ack": "confirmed a receipt"}
            verb = SAY.get(act.action, (act.action or "").replace("_", " "))
            try:
                dd = _json.loads(act.details or "{}")
            except Exception:
                dd = {}
            # THE TITLE FIRST, because "humphrey completed" answers nothing
            # — the owner wants to see WHICH place was worked on (his ask,
            # 2026-09-15). Many log rows carry no name in their details
            # (completed, claimed, skipped point at a title by id only), so
            # the name is looked up from the row the action points at.
            detail = str(dd.get("title") or "")
            if not detail and act.target_id:
                try:
                    if act.target_type == "master_title":
                        detail = (db.query(MasterTitle.title)
                                    .filter_by(id=act.target_id).scalar() or "")
                    elif act.target_type == "saved_poster":
                        detail = (db.query(MasterTitle.title)
                                    .join(SavedPoster,
                                          SavedPoster.master_title_id == MasterTitle.id)
                                    .filter(SavedPoster.id == act.target_id)
                                    .scalar() or "")
                    elif act.target_type == "revision":
                        detail = (db.query(MasterTitle.title)
                                    .join(SavedPoster,
                                          SavedPoster.master_title_id == MasterTitle.id)
                                    .join(Revision,
                                          Revision.saved_poster_id == SavedPoster.id)
                                    .filter(Revision.id == act.target_id)
                                    .scalar() or "")
                except Exception:
                    detail = ""
            if not detail:
                detail = str(dd.get("filename") or dd.get("title_folder") or "")
            text = f"{act.username or 'a worker'} {verb}"
            if detail:
                text += f" {detail}"
            last_worker_action = {
                "text": text[:120],
                "when": fmt_local(act.created_at, "%m-%d %H:%M"),
            }
    except Exception:      # noqa: BLE001 — the strip must never 500
        last_worker_action = None

    # ── Alarms: red things from ANYWHERE, in words with a link ──────────
    alarms = []
    if nodes and offline:
        held = (db.query(func.count(UploadTracking.id))
                  .filter(UploadTracking.status.in_(("pending", "failed")))
                  .scalar() or 0)
        alarms.append({
            "text": (f"The worker machine ({', '.join(offline)}) has not been "
                     f"seen for over 5 minutes — processing and uploads are "
                     f"stopped" + (f", {held} uploads waiting" if held else "")),
            "href": "/admin/pipeline"})
    paused_accounts = (db.query(func.count(UploadAccount.id))
                         .filter(UploadAccount.paused_until.isnot(None),
                                 UploadAccount.paused_until > now).scalar() or 0)
    if paused_accounts:
        alarms.append({
            "text": f"{paused_accounts} marketplace account(s) are paused "
                    f"after failures",
            "href": "/admin/pipeline"})
    failed_uploads = (db.query(func.count(UploadTracking.id))
                        .filter(UploadTracking.status == "failed").scalar() or 0)
    if failed_uploads:
        alarms.append({
            "text": f"{failed_uploads} upload(s) have failed and are waiting "
                    f"for a decision",
            "href": "/admin/pipeline"})
    if run.get("mode") and run["mode"] != "run":
        alarms.append({
            "text": f"The pipeline is switched to '{run['mode']}'"
                    + (f" — {run['reason']}" if run.get("reason") else ""),
            "href": "/admin/pipeline"})

    # ── What is waiting on the admin, in the ACTIVE project ─────────────
    badges = {}
    funnel = {}
    strip = []
    today_line = ""
    if proj is not None:
        def scoped_titles(status):
            return (scope_titles(db.query(func.count(MasterTitle.id)), proj)
                    .filter(MasterTitle.status == status).scalar() or 0)

        # Scoped through the SAME helper as every other title query — by a
        # subquery of the project's title ids, never a hand-rolled filter.
        title_ids = scope_titles(db.query(MasterTitle.id), proj).scalar_subquery()
        # The Changes Requested badge counts CARDS WAITING ON THE ADMIN —
        # completions, standalone fixes and unreviewed deletions — from the
        # SAME helper that page builds its cards from, so the sidebar
        # number and the page always agree. It used to count single fixes
        # only, so completions and deletions waited invisibly and the
        # owner wondered what the worker had skipped (2026-09-23).
        _c_ids, _f_ids, _d_ids = _changes_waiting_sets(db, proj)
        rev_open = len(_c_ids) + len(_f_ids) + len(_d_ids)
        review_art = (db.query(func.count(ProcessedImage.id))
                        .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                        .filter(ProcessedImage.review_status == "pending",
                                # CURRENT rows only — the same spelling as the
                                # review screen's own counts. Without it every
                                # Photopea edit added one to this badge: the
                                # parent v1 and its v1b both read 'pending'
                                # while you choose between them, but they are
                                # ONE decision, not two (owner's find,
                                # 2026-09-14: "the number keeps going up").
                                ProcessedImage.is_current == 1,
                                SavedPoster.deleted_at.is_(None),
                                SavedPoster.master_title_id.in_(title_ids))
                        .scalar() or 0)

        funnel = P.funnel_counts(db, project_id=proj.id)
        pending = scoped_titles("pending")
        working = scoped_titles("in_progress")
        awaiting_you = scoped_titles("complete_pending")
        # Only skips the admin has NOT read yet. A skip he has acknowledged
        # is finished business — it stays on the Skipped page but must not
        # sit in WAITING ON YOU for ever, which is what it did while this
        # counted every skipped title (owner, 2026-09-10).
        skipped = (scope_titles(db.query(func.count(MasterTitle.id)), proj)
                   .filter(MasterTitle.status == "skipped",
                           _skip_is_unread())
                   .scalar() or 0)

        badges = {
            "browse": awaiting_you,
            "revisions": rev_open,
            "skipped": skipped,
            "review": review_art,
            "greenlight": funnel.get("awaiting_greenlight", 0),
            # The same question as the Pipeline tab's badge (v287).
            "attention": P.attention_count(db, proj),
        }

        # The journey, left to right, each step a link. A step is only shown
        # by the page when its count matters — that is the page's decision.
        strip = [
            {"label": "waiting to be claimed", "n": pending,
             "href": "/admin/master"},
            {"label": "being worked on", "n": working, "href": "/admin/master?status=in_progress"},
            {"label": "awaiting your review", "n": awaiting_you,
             "href": "/admin/browse"},
            {"label": "waiting for greenlight", "n": funnel.get("awaiting_greenlight", 0),
             "href": "/admin/pipeline/greenlight"},
            {"label": "being processed", "n": (funnel.get("greenlit", 0)
                                               + funnel.get("processing", 0)),
             "href": "/admin/pipeline"},
            {"label": "artwork awaiting approval", "n": review_art,
             "href": "/admin/pipeline/review"},
            {"label": "waiting to upload", "n": P.waiting_to_upload_count(db, proj),
             "href": "/admin/pipeline"},
            {"label": "live on the marketplace", "n": funnel.get("uploaded", 0),
             "href": "/admin/pipeline"},
        ]

        today = local_today()
        saved_today = (db.query(func.count(SavedPoster.id))
                         .filter(SavedPoster.deleted_at.is_(None),
                                 func.date(SavedPoster.created_at) == today.isoformat(),
                                 SavedPoster.master_title_id.in_(title_ids))
                         .scalar() or 0)
        today_line = (f"{saved_today} image(s) saved today · "
                      f"{processing_now} processing · {uploading_now} uploading")

        # QUOTE POSTERS (no workers, 2026-12-08): the owner saw travel's
        # worker stages on the quotes Home ("waiting to be claimed",
        # greenlight, painting). A quote's own stages instead, from the one
        # module every quotes screen counts with; the badges are only the
        # ones that exist there (Approve Artwork, the Pipeline's attention).
        from .. import quotes_view as QV
        if QV.is_quotes(proj):
            qc = QV.stage_counts(db, proj)
            # Narrowed from the full dict above, never a second dict
            # literal: preflight's check_every_badge_has_a_card reads the
            # badge keys from the one literal.
            badges = {k: v for k, v in badges.items() if k in ("review", "attention")}
            badges["review"] = qc["waiting_review"]
            strip = QV.home_strip(qc)
            today_line = (f"{qc['imported']:,} quotes on the site · "
                          f"{qc['uploading']} posters uploading now")

    # ── UNREAD CHAT, for the strip's red chip ───────────────────────────
    # The sidebar badge alone was missable twice over (2026-09-18 and
    # 2026-09-20), so the count also rides the pulse — the one reply every
    # admin screen already polls, per this endpoint's own one-timer rule.
    # A message from a worker is a shared, master-level fact, same family
    # as the machine being offline.
    from ..chat import unread_count as _chat_unread_count
    chat_unread = 0
    for (wid,) in (db.query(User.id)
                     .filter(User.role == "worker", User.is_active == 1,
                             User.is_deleted == 0).all()):
        chat_unread += _chat_unread_count(db, worker_id=wid, viewer_id=admin.id)

    return JSONResponse({
        "ok": True,
        "chat_unread": chat_unread,
        "scope": "project" if proj is not None else "master",
        "project": ({"id": proj.id, "name": proj.name, "slug": proj.slug,
                     # False for the quote posters: no workers, so the
                     # screens leave out worker words (2026-12-08).
                     "has_workers": P.project_has_sourcing(proj)}
                    if proj is not None else None),
        "last_worker_action": last_worker_action,
        # THE NUMBERS RAW, THE SENTENCE BUILT ON THE SCREEN.
        #
        # `busy` used to be a pre-baked string and the strip printed it. That
        # meant the wording lived in Python, where nobody looking at the
        # screen would think to go and change it, and the strip could not
        # colour one part of it differently from another. The screen gets
        # the figures and decides how to say them.
        "node": {
            "total": len(nodes),
            "offline": offline,
            "processing": processing_now,
            "uploading": uploading_now,
            "to_process": process_waiting,
            "to_upload": upload_waiting,
            # v266: pictures in a batch at OpenAI (both steps), paintings
            # waiting to be sent to step 2, and which projects have step 1
            # switched off — so a still "to paint" number explains itself.
            "at_openai": at_openai,
            "to_step2": step2_waiting,
            "step1_off": step1_off,
            # EVERY OTHER JOB THE MACHINE DOES. The two counts above are
            # PICTURES in a state, so they can only ever describe painting
            # and uploading. The machine also runs the listing check, the
            # earnings read and the browser-profile cleanup, and those have
            # no picture attached — so the strip said "doing nothing" through
            # an hour-long listing check (owner, 2026-09-09).
            #
            # DERIVED from the jobs table rather than counted per kind. The
            # table already records the kind of every job, so a ninth kind
            # added next year appears here on its own instead of waiting for
            # somebody to remember a ninth counter.
            "jobs": _running_job_kinds(db),
        },
        "run": {"running": bool(run.get("running")),
                "reason": run.get("reason") or ""},
        "quiet": {"blocking": bool(quiet.get("blocking")),
                  "starts_at": quiet.get("starts_at") or ""},
        "workers_online": workers_online,
        # How many things are sitting waiting for a DECISION from the owner,
        # in the project he is standing in. Summed from the same badges the
        # nav shows, so the strip and the badges can never disagree — a
        # second query counting "roughly the same thing" is how two numbers
        # on one screen drift apart.
        "needs_you": sum(badges.values()) if badges else 0,
        "alarms": alarms,
        "badges": badges,
        "strip": strip,
        "today_line": today_line,
        # The sidebar status panel (pulse.js): the same facts split by
        # project, the server renderer, and each machine's last check-in.
        "panel": _pulse_panel_safe(db, proj, nodes, now),
    })


def _pulse_panel_safe(db, proj, nodes, now):
    """_pulse_projects, guarded: a fault in the panel's extra numbers must
    never take the nav badges and alarms down with it (they ride the same
    reply)."""
    try:
        panel = _pulse_projects(db, proj, [n.name for n in nodes])
    except Exception:      # noqa: BLE001 — the pulse must never 500
        import logging
        logging.getLogger("uvicorn.error").exception("pulse panel")
        db.rollback()
        panel = {"projects": [], "shared_jobs": [], "renderer": None,
                 "error": "the panel's numbers could not be read"}
    panel["machines"] = [
        {"name": n.name,
         "seen_s": (int((now - n.last_seen_at).total_seconds())
                    if n.last_seen_at else None)}
        for n in nodes]
    return panel


@router.get("/api/slow_pages")
def api_slow_pages(admin: User = Depends(require_admin)):
    """
    The slowest pages this server process has served recently.

    Fed by the timing middleware in main.py — the same clock that stamps the
    Server-Timing header on every response. This is the SERVER's share only:
    a page that feels slow while these numbers stay small is the network,
    which is exactly the distinction that once cost an evening.
    """
    from ..main import slowest_pages
    return JSONResponse({"ok": True, "pages": slowest_pages()})


# ── Diagnostics ──────────────────────────────────────────────────────────────

@router.get("/diagnostics", response_class=HTMLResponse)
def diagnostics_page(request: Request, admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    """
    Master-level: spans every project by default.

    That is the useful default — the question this page answers is "is
    anything wrong anywhere", and having to visit each niche in turn to ask
    it would guarantee the quiet one goes unchecked. The filter narrows it
    when you already know where you are looking.
    """
    return templates.TemplateResponse(
        request, "admin_diagnostics.html",
        {"user": admin, "admin": admin, "active_tab": "diagnostics",
         "projects": db.query(Project).order_by(Project.id.asc()).all()},
    )


@router.get("/api/diagnostics")
def api_diagnostics(project_id: int = Query(0),
                    admin: User = Depends(require_admin),
                    db: Session = Depends(get_db)):
    """
    Run the consistency scan, optionally for one project only.

    Fetched on demand rather than on page load: the disk walk is the slow part
    and it should be something the admin chooses to start, not something that
    fires every time they land on the page.
    """
    from ..diagnostics import run_all
    return JSONResponse(run_all(db, project_id=project_id or None))


# ── Dashboard ────────────────────────────────────────────────────────────────

@router.get("", response_class=HTMLResponse)
@router.get("/", response_class=HTMLResponse)
def admin_dashboard(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    today = local_today()
    users = db.query(User).filter_by(role="worker", is_deleted=0).order_by(User.username.asc()).all()
    user_stats = []
    for w in users:
        claims = (
            db.query(MasterTitle)
              .filter(MasterTitle.claimed_by_id == w.id, MasterTitle.status == "in_progress")
              .count()
        )
        user_stats.append({
            "id": w.id,
            "username": w.username,
            "today":  count_user_saves_for_date(db, w.username, today),
            "week":   count_user_saves_for_week(db, w.username, today),
            "claims": claims,
            "is_active": bool(w.is_active),
            "presence": _presence_label(w.last_seen_at),
        })
    open_revs = db.query(Revision).filter_by(status="open").count()
    awaiting_revs = db.query(Revision).filter_by(status="awaiting_approval").count()

    # Master totals
    pending_master   = db.query(MasterTitle).filter_by(status="pending").count()
    in_progress      = db.query(MasterTitle).filter_by(status="in_progress").count()
    complete_master  = db.query(MasterTitle).filter_by(status="complete").count()
    complete_pending = db.query(MasterTitle).filter_by(status="complete_pending").count()
    skipped_master   = db.query(MasterTitle).filter_by(status="skipped").count()
    revision_master  = db.query(MasterTitle).filter(MasterTitle.needs_revision == 1).count()
    total_master     = db.query(MasterTitle).count()

    # ── "Needs your attention" digest counts ────────────────────────────────
    # Deletion review = revision auto-resolved by worker delete that admin
    # hasn't yet acknowledged or escalated. Same logic as the revisions page.
    pending_deletions = (
        db.query(Revision)
          .filter(
              Revision.status == "resolved",
              Revision.admin_verdict.like(DELETION_VERDICT_PREFIX + "%"),
              Revision.admin_acked_at.is_(None),
          )
          .count()
    )

    # Unread chats for this admin viewer.
    from ..chat import admin_thread_summaries
    threads = admin_thread_summaries(db, viewer_id=admin.id)
    unread_chats = sum(t["unread"] for t in threads)

    # Owed since last payment per worker — sum eligible posters across
    # all workers using current rate (matches what /admin/payments would show
    # if you hit "this week" preset). Cap query: we only care about a count.
    from ..payments import eligible_poster_ids, get_rate_kes, parse_decimal, week_bounds_containing, get_week_start_day
    week_start_day = get_week_start_day(db)
    week_start, _ = week_bounds_containing(today, week_start_day)
    rate_dec = parse_decimal(get_rate_kes(db))
    eligible_total = 0
    workers_with_eligible = 0
    for w in users:
        n = len(eligible_poster_ids(db, worker_id=w.id, start=week_start, end=today))
        eligible_total += n
        if n > 0:
            workers_with_eligible += 1
    eligible_amount = str(rate_dec * eligible_total)
    if "." in eligible_amount:
        eligible_amount = eligible_amount.rstrip("0").rstrip(".") or "0"

    digest = {
        "awaiting_approval": awaiting_revs,
        "pending_completions": complete_pending,
        "pending_deletions": pending_deletions,
        "unread_chats":      unread_chats,
        "owed_amount_kes":   eligible_amount,
        "owed_count":        eligible_total,
        "owed_worker_count": workers_with_eligible,
        "week_start":        week_start.isoformat(),
        "week_end":          today.isoformat(),
    }

    # ── Per-project cards ───────────────────────────────────────────────────
    # The master dashboard's job is to answer "which project needs me?", so
    # each card carries the numbers you'd otherwise have to enter the project
    # to see. Counts are grouped in two queries rather than one per project —
    # with ten pipelines the naive version is 40 queries per page load.
    projects = allowed_projects(db, admin)
    status_counts: dict[tuple[int | None, str], int] = {
        (pid, st): n
        for pid, st, n in db.query(
            MasterTitle.project_id, MasterTitle.status, func.count(MasterTitle.id)
        ).group_by(MasterTitle.project_id, MasterTitle.status).all()
    }
    default_proj_id = ensure_default_project(db).id

    def _count(proj_id: int, status: str) -> int:
        # NULL project_id means the default project — the 101k imported rows
        # have never been backfilled, and treating NULL as "unassigned" here
        # would show the primary project as empty.
        n = status_counts.get((proj_id, status), 0)
        if proj_id == default_proj_id:
            n += status_counts.get((None, status), 0)
        return n

    project_cards = [
        {
            "id":       p.id,
            "slug":     p.slug,
            "name":     p.name,
            "site":     p.target_site,
            "source":   p.source_site,
            "pending":  _count(p.id, "pending"),
            "active":   _count(p.id, "in_progress"),
            "awaiting": _count(p.id, "complete_pending"),
            "complete": _count(p.id, "complete"),
            "skipped":  _count(p.id, "skipped"),
            # QUOTE POSTERS (2026-12-08): travel's worker stages read
            # "0 pending · 205 done" while 204 quotes waited for review. A
            # project with no workers shows its own stages instead, counted
            # by the same module as its Home and its Approve Artwork badge.
            "stages": _quote_card_stages(db, p),
        }
        for p in projects
    ]

    # ── Shared machines, checked at MASTER level ─────────────────────────
    #
    # A worker node is not per-project. One Windows box does the Photoshop
    # work for the movie project AND the marketplace uploads for every
    # project, MUSIK included. So "is there a machine running" is an
    # account-wide question and belongs on the first page you land on, not
    # inside one project's tab where the other projects would never see it.
    #
    # This was originally written as a per-project check gated on
    # processor == 'photoshop'. Standing in MUSIK, whose processor is 'gpt',
    # it therefore stayed silent while the very node MUSIK uploads through
    # was dead.
    from ..models import WorkerNode

    node_stale_after = datetime.utcnow() - timedelta(minutes=5)
    all_nodes = db.query(WorkerNode).filter(WorkerNode.is_enabled == 1).all()
    offline_nodes = [
        {
            "name": n.name,
            "last_seen": fmt_local(n.last_seen_at, "%Y-%m-%d %H:%M") if n.last_seen_at else None,
            "age_s": (int((datetime.utcnow() - n.last_seen_at).total_seconds())
                      if n.last_seen_at else None),
        }
        for n in all_nodes
        if not (n.last_seen_at and n.last_seen_at > node_stale_after)
    ]

    # What is actually held up by it, so the banner states a consequence
    # rather than just a status.
    node_waiting = {
        "processing": (
            db.query(func.count(SavedPoster.id))
              .filter(SavedPoster.pipeline_status == "greenlit",
                      SavedPoster.deleted_at.is_(None))
              .scalar() or 0
        ),
        "uploads": (
            db.query(func.count(UploadTracking.id))
              .filter(UploadTracking.status.in_(("pending", "failed")))
              .scalar() or 0
        ),
    }

    return templates.TemplateResponse(
        request,
        "admin_dashboard.html",
        {"user": admin, "admin": admin, "today": today.isoformat(),
            "projects": project_cards,
            "node_total": len(all_nodes),
            "offline_nodes": offline_nodes,
            "node_waiting": node_waiting,
            "users": user_stats, "open_revisions": open_revs,
            "awaiting_revisions": awaiting_revs,
            "master_pending": pending_master, "master_in_progress": in_progress,
            "master_complete": complete_master,
            "master_complete_pending": complete_pending,
            "master_skipped": skipped_master,
            "master_needs_revision": revision_master, "master_total": total_master,
            "digest": digest,
            "active_tab": "dashboard",
        },
    )


def _presence_label(last_seen_at) -> str:
    """Convert last_seen_at (UTC datetime) → 'online' | 'away' | 'offline' | 'never'."""
    if last_seen_at is None:
        return "never"
    delta = datetime.utcnow() - last_seen_at
    secs = delta.total_seconds()
    if secs < 60:    return "online"
    if secs < 600:   return "away"        # 1–10 min
    return "offline"


# ── User management ─────────────────────────────────────────────────────────

@router.get("/users", response_class=HTMLResponse)
def users_page(request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    """
    Users live in the live users table — single env, simpler than before.
    Claim counts come straight from the same DB. Soft-deleted users
    (is_deleted=1) are hidden by default.
    """
    users = (
        db.query(User)
          .filter(User.is_deleted == 0)
          .order_by(User.role.desc(), User.username.asc())
          .all()
    )
    claim_counts = dict(
        db.query(MasterTitle.claimed_by_id, func.count(MasterTitle.id))
          .filter(MasterTitle.claimed_by_id.isnot(None),
                  MasterTitle.status == "in_progress")
          .group_by(MasterTitle.claimed_by_id)
          .all()
    )

    # Project assignments, one query for everyone rather than one per user.
    all_projects = db.query(Project).filter(Project.is_active == 1).order_by(Project.id).all()
    assigned: dict[int, set[int]] = {}
    for row in db.query(UserProject).all():
        assigned.setdefault(row.user_id, set()).add(row.project_id)
    return templates.TemplateResponse(
        request,
        "admin_users.html",
        {"user": admin, "admin": admin, "users": users,
         "claim_counts": claim_counts,
         "all_projects": all_projects,
         "assigned": {uid: sorted(pids) for uid, pids in assigned.items()},
         "active_tab": "users"},
    )


@router.post("/users/{user_id}/projects")
def set_user_projects(
    user_id: int,
    project_ids: str = Form(""),   # comma-separated; empty = every project
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Set which projects a worker draws work from.

    An EMPTY list deliberately means "no restriction" rather than "no work".
    Every worker in the database today has no rows here, and the upgrade must
    not silently stop them working — so absence of a rule means absence of a
    restriction, and turning a worker off is what the disable button is for.

    Claims already held are left alone. A worker mid-way through titles from
    a project they're being removed from should finish them; yanking the work
    out from under someone is how posters end up half-saved with nobody
    responsible for them.
    """
    u = db.query(User).filter_by(id=user_id, is_deleted=0).first()
    if not u:
        raise HTTPException(404, "User not found.")
    if u.role == "admin":
        raise HTTPException(400, "Admins already see every project.")

    wanted = {int(x) for x in project_ids.split(",") if x.strip().isdigit()}
    valid = {p.id for p in db.query(Project).filter(Project.is_active == 1).all()}
    wanted &= valid

    db.query(UserProject).filter(UserProject.user_id == user_id).delete()
    now = datetime.utcnow()
    for pid in sorted(wanted):
        db.add(UserProject(user_id=user_id, project_id=pid,
                           assigned_at=now, assigned_by=admin.username))

    # If they were last in a project they can no longer reach, forget it so
    # their next login resolves to one they can.
    if wanted and u.last_project_id not in wanted:
        u.last_project_id = None

    log_activity(
        db, user=admin, action="projects_assigned", target_type="user",
        target_id=user_id,
        details={"worker": u.username, "project_ids": sorted(wanted)},
    )
    db.commit()
    return RedirectResponse(url="/admin/users", status_code=303)


@router.post("/users/create")
def create_user(
    username: str = Form(...),
    password: str = Form(...),
    role: str = Form("worker"),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    username = username.strip()
    if not re.match(r"^[A-Za-z0-9_.-]{2,64}$", username):
        raise HTTPException(400, "Username must be 2–64 chars, alnum / _ . -")
    if len(password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters.")
    if role not in ("admin", "worker"):
        raise HTTPException(400, "Role must be admin or worker.")
    if db.query(User).filter_by(username=username).first():
        raise HTTPException(409, "Username already exists.")
    u = User(username=username, password_hash=hash_password(password), role=role)
    db.add(u)
    db.flush()
    log_activity(db, user=admin, action="user_created", target_type="user", target_id=u.id,
                 details={"username": username, "role": role})
    db.commit()
    return RedirectResponse("/admin/users", status_code=302)


@router.post("/users/{user_id}/toggle")
def toggle_user(user_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    u = db.query(User).filter_by(id=user_id).first()
    if not u:
        raise HTTPException(404, "User not found")
    if u.id == admin.id:
        raise HTTPException(400, "Cannot disable your own account.")
    u.is_active = 0 if u.is_active else 1
    log_activity(db, user=admin, action="user_toggled", target_type="user", target_id=u.id,
                 details={"is_active": bool(u.is_active)})
    db.commit()
    return RedirectResponse("/admin/users", status_code=302)


@router.post("/users/{user_id}/reset_password")
def reset_password(
    user_id: int,
    new_password: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if len(new_password) < 6:
        raise HTTPException(400, "Password must be at least 6 characters.")
    u = db.query(User).filter_by(id=user_id).first()
    if not u:
        raise HTTPException(404, "User not found")
    u.password_hash = hash_password(new_password)
    log_activity(db, user=admin, action="password_reset", target_type="user", target_id=u.id)
    db.commit()
    return RedirectResponse("/admin/users", status_code=302)


@router.post("/users/{user_id}/delete")
def delete_user(
    user_id: int,
    confirm_username: str = Form(...),
    admin_password:   str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Soft-delete a user. Required confirmations: caller types the target
    user's username AND re-enters their own admin password.

    What this does:
      - Sets is_deleted=1, deleted_at=now on the User row. The user can no
        longer log in (auth filters is_deleted=0).
      - Reattributes the user's saved_posters.username to "[deleted: X]"
        so the admin gallery still shows them but no future query treats
        the original name as live.
      - Releases any titles the user had claimed (status → pending).
      - Keeps chat history and payment history intact (they reference the
        user's id, which still exists).

    Guards:
      - Cannot delete yourself.
      - Cannot delete the only remaining admin.
    """
    from ..auth import verify_password
    if not verify_password(admin_password, admin.password_hash):
        raise HTTPException(400, "Admin password is incorrect.")

    target = db.query(User).filter_by(id=user_id).first()
    if not target:
        raise HTTPException(404, "User not found.")
    if target.is_deleted:
        raise HTTPException(400, "User is already deleted.")
    if target.id == admin.id:
        raise HTTPException(400, "You can't delete your own account.")
    if confirm_username.strip() != target.username:
        raise HTTPException(
            400,
            f"Username confirmation didn't match. Expected: {target.username!r}",
        )
    if target.role == "admin":
        # Don't allow deleting the only remaining (active+non-deleted) admin.
        remaining_admins = (
            db.query(User)
              .filter(User.role == "admin",
                      User.is_active == 1,
                      User.is_deleted == 0,
                      User.id != target.id)
              .count()
        )
        if remaining_admins == 0:
            raise HTTPException(400, "Cannot delete the only remaining admin.")

    placeholder = f"[deleted: {target.username}]"
    now = datetime.utcnow()

    # Soft-delete the user row.
    target.is_deleted  = 1
    target.deleted_at  = now
    target.is_active   = 0
    target.locked_master_id = None

    # Reattribute saved-poster username for visual clarity. The user_id FK
    # remains correct so existing queries still join.
    db.query(SavedPoster).filter(SavedPoster.user_id == target.id) \
      .update({SavedPoster.username: placeholder}, synchronize_session=False)

    # Release any titles claimed by this user — pending for someone else.
    claims = (
        db.query(MasterTitle)
          .filter(MasterTitle.claimed_by_id == target.id,
                  MasterTitle.status == "in_progress")
          .all()
    )
    released = 0
    for t in claims:
        t.claimed_by_id   = None
        t.claimed_by_name = None
        t.claimed_at      = None
        t.status          = "pending"
        t.updated_at      = now
        released += 1

    log_activity(
        db, user=admin, action="user_deleted", target_type="user", target_id=target.id,
        details={"username": target.username, "released_claims": released,
                 "role": target.role},
    )
    db.commit()
    return JSONResponse({"ok": True, "released_claims": released})


@router.post("/users/{user_id}/release_queue")
def release_user_queue(
    user_id: int,
    keep_started: int = Form(1),  # default: only release un-started
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin override: release a user's claimed-but-unworked rows back to the pool.
    keep_started=1 (default) protects rows where work has begun (started_at set).
    keep_started=0 releases EVERYTHING back to pending, including started rows
    (their saved posters remain on disk; the title returns to the pool for someone else).
    """
    u = db.query(User).filter_by(id=user_id).first()
    if not u:
        raise HTTPException(404, "User not found")
    q = db.query(MasterTitle).filter(
        MasterTitle.claimed_by_id == user_id,
        MasterTitle.status == "in_progress",
    )
    if keep_started:
        q = q.filter(MasterTitle.started_at.is_(None))
    rows = q.all()
    now = datetime.utcnow()
    released_ids = []
    for r in rows:
        r.claimed_by_id = None
        r.claimed_by_name = None
        r.claimed_at = None
        r.status = "pending"
        r.updated_at = now
        released_ids.append(r.id)
    if u.locked_master_id in released_ids:
        u.locked_master_id = None
    log_activity(
        db, user=admin, action="released", target_type="user", target_id=user_id,
        details={"count": len(released_ids), "keep_started": bool(keep_started)},
    )
    db.commit()
    return JSONResponse({"ok": True, "released": len(released_ids)})


# ── Master sheet ─────────────────────────────────────────────────────────────

@router.get("/master", response_class=HTMLResponse)
def master_page(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(MASTER_PAGE_SIZE, ge=10, le=500),
    q: str = Query(""),
    status: str = Query(""),
    content_type: str = Query(""),
    needs_revision: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Initial render of the master page; the JS app pages further via /admin/api/master."""
    proj = current_project(request, admin, db)
    return templates.TemplateResponse(
        request,
        "admin_master.html",
        {"user": admin, "admin": admin,
            "page": page, "page_size": page_size, "q": q, "status": status,
            "content_type": content_type, "needs_revision": needs_revision,
            # A one-column artist sheet has no year and no movie/tv split, so
            # those column headers and the TYPE filter are dead controls.
            # Declared by the project rather than branched on its slug.
            "has_year": bool(proj.has_year),
            "has_content_type": bool(proj.has_content_type),
            "item_noun": proj.item_noun,
            "item_nouns": proj.item_noun_plural,
            "active_tab": "master",
            # QUOTE POSTERS (2026-12-08): quote facts instead of worker
            # columns, and the renderer's "N of M rendered" (no day count:
            # the owner does not want one).
            **_quotes_list_context(proj),
        },
    )


def _quote_card_stages(db: Session, proj) -> list:
    """[(number, label, tone)] for a quotes project's dashboard card, else []."""
    from .. import quotes_view as QV
    if not QV.is_quotes(proj):
        return []
    c = QV.stage_counts(db, proj)
    rendered = (f"{c['rendered']:,} / {c['total']:,}" if c["total"] else f"{c['rendered']:,}")
    return [(rendered, "RENDERED", ""),
            (f"{c['waiting_review']:,}", "AWAITING YOU", "error" if c["waiting_review"] else ""),
            (f"{c['to_upload']:,}", "TO UPLOAD", ""),
            (f"{c['live']:,}", "LIVE", "success")]


def _quotes_list_context(proj) -> dict:
    from .. import quotes_view as QV
    if not QV.is_quotes(proj):
        return {"quotes_mode": False}
    from .. import quotes as Q
    r = Q.runner_status()
    return {"quotes_mode": True,
            "quotes_rendered": int(r.get("done") or 0),
            "quotes_total": int(r.get("total") or 0)}


def _master_query(db: Session, q: str, status: str, content_type: str, needs_revision: int,
                  project: Optional[Project] = None):
    """
    The single funnel for both the Title List page and its JSON API.

    `project` is not optional in practice — every caller passes the active
    project. It defaults to None only so the signature stays honest about
    what an unscoped query would mean (all projects), which is what the
    diagnostic tooling wants and what a project page must never get.
    """
    query = scope_titles(db.query(MasterTitle), project)
    # 'unusable' joined this list the day its dropdown option shipped
    # WITHOUT it (2026-09-20): the option selected fine and the filter fell
    # through to "show everything" — a whitelist and the menu it serves are
    # two lists, and the menu had a member the whitelist did not.
    if status in ("pending", "in_progress", "complete", "complete_pending",
                  "skipped", "unusable"):
        query = query.filter(MasterTitle.status == status)
    if content_type:
        query = query.filter(MasterTitle.content_type == content_type)
    if q.strip():
        like = f"%{q.strip()}%"
        query = query.filter(MasterTitle.title.ilike(like))
    if needs_revision:
        query = query.filter(MasterTitle.needs_revision == 1)
    return query


@router.get("/api/master")
def api_master(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(MASTER_PAGE_SIZE, ge=10, le=500),
    q: str = Query(""),
    status: str = Query(""),
    content_type: str = Query(""),
    needs_revision: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = _master_query(db, q, status, content_type, needs_revision,
                          project=current_project(request, admin, db))
    total = query.count()
    rows = (
        query
        .order_by(MasterTitle.external_id.asc().nullslast(), MasterTitle.id.asc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    # The quote posters' columns (render version, review, upload), one
    # batch of queries for the page (quotes_view.title_facts).
    from .. import quotes_view as QV
    here = current_project(request, admin, db)
    facts = (QV.title_facts(db, here, [r.id for r in rows])
             if QV.is_quotes(here) else None)
    return JSONResponse({
        "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size,
        "quotes": facts is not None,
        "items": [
            {
                "id": r.id, "external_id": r.external_id,
                "title": r.title, "year": r.year, "content_type": r.content_type,
                "votes": r.votes, "rating": r.rating,
                "status": r.status, "needs_revision": bool(r.needs_revision),
                "unusable_reason": r.unusable_reason or "",
                "claimed_by": r.claimed_by_name,
                "skip_reason": r.skip_reason or "",
                "started": t_started_str(r),
                "description": (r.description or "")[:200],
                **({"quote": facts.get(r.id, {})} if facts is not None else {}),
            }
            for r in rows
        ],
    })


def t_started_str(r: MasterTitle) -> str:
    return r.original_save_date.isoformat() if r.original_save_date else ""


@router.post("/master/{title_id}/status", dependencies=[TRAVEL_ONLY])
def master_set_status(
    title_id: int,
    status: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin override: set a master's status directly.

    When admin sets status to 'complete', this also:
      - Resolves any open / awaiting-approval revisions on this master's
        posters (so the FLAG pill goes away).
      - Preserves the existing claim attribution (claimed_by stays as the
        last worker who actually did the work — admin doesn't take credit).
      - Clears any pending admin_note (the issue is being closed).
      - Clears the claiming user's locked_master_id if this was their lock.

    Going to 'pending' clears the claim. Other transitions leave the claim
    intact.
    """
    if status not in ("pending", "in_progress", "complete", "skipped"):
        raise HTTPException(400, "Bad status.")
    t = db.query(MasterTitle).filter_by(id=title_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    old = t.status
    t.status = status
    resolved_revs = 0

    if status == "complete":
        # Resolve all active revisions on posters of this master, INCLUDING
        # revisions on soft-deleted posters. Since round 12 a worker delete
        # resolves its own flags on the way out, so deleted posters rarely
        # still carry an active one — but a flag left open by the DONE
        # flow's passive path still can, and this sweep is what closes it.
        active = (
            db.query(Revision)
              .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
              .filter(
                  SavedPoster.master_title_id == t.id,
                  Revision.status.in_(("open", "awaiting_approval")),
              )
              .all()
        )
        for r in active:
            r.status = "resolved"
            r.resolved_by = admin.username
            r.resolved_at = datetime.utcnow()
            r.admin_verdict = "force-completed by admin"
            resolved_revs += 1
        t.needs_revision = 0
        t.completed_at = datetime.utcnow()
        t.admin_note = None
        # Free the claiming user's lock if it pointed here.
        if t.claimed_by_id:
            u = db.query(User).filter_by(id=t.claimed_by_id).first()
            if u and u.locked_master_id == t.id:
                u.locked_master_id = None

    elif status == "pending":
        t.claimed_by_id = None
        t.claimed_by_name = None
        t.claimed_at = None

    log_activity(
        db, user=admin, action="status_changed", target_type="master_title", target_id=t.id,
        details={"from": old, "to": status, "by_admin": True,
                 "resolved_revs": resolved_revs},
    )
    db.commit()
    return JSONResponse({"ok": True, "resolved_revs": resolved_revs})


@router.post("/master/bulk_status", dependencies=[TRAVEL_ONLY])
def master_bulk_status(
    request: Request,
    ids: str = Form(...),
    status: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    if status not in ("pending", "complete", "skipped"):
        raise HTTPException(400, "Bad status for bulk operation.")
    try:
        id_list = [int(x) for x in ids.split(",") if x.strip().isdigit()]
    except ValueError:
        raise HTTPException(400, "Bad ids.")
    if not id_list:
        raise HTTPException(400, "No ids supplied.")

    # Scoped as well as filtered by id — the id list comes from the browser
    # and a bulk action must not reach outside the project it was fired from.
    rows = scope_titles(
        db.query(MasterTitle).filter(MasterTitle.id.in_(id_list)),
        current_project(request, admin, db),
    ).all()
    now = datetime.utcnow()
    total_resolved_revs = 0
    for r in rows:
        r.status = status
        r.updated_at = now
        if status == "pending":
            r.claimed_by_id = None
            r.claimed_by_name = None
            r.claimed_at = None
        elif status == "complete":
            r.completed_at = now
            # Resolve active flags so FLAG pill clears (same as single-row path).
            # We INCLUDE revisions on soft-deleted posters now — the round-11
            # rework changed delete-on-flagged from auto-resolve to admin-
            # pending, so deleted posters can carry awaiting_approval revisions.
            active = (
                db.query(Revision)
                  .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
                  .filter(
                      SavedPoster.master_title_id == r.id,
                      Revision.status.in_(("open", "awaiting_approval")),
                  )
                  .all()
            )
            for rev in active:
                rev.status = "resolved"
                rev.resolved_by = admin.username
                rev.resolved_at = now
                rev.admin_verdict = "force-completed by admin (bulk)"
                total_resolved_revs += 1
            r.needs_revision = 0
            r.admin_note = None
            if r.claimed_by_id:
                u = db.query(User).filter_by(id=r.claimed_by_id).first()
                if u and u.locked_master_id == r.id:
                    u.locked_master_id = None
    log_activity(
        db, user=admin, action="bulk_status", target_type="bulk", details={
            "count": len(rows), "ids": [r.id for r in rows], "status": status,
            "resolved_revs": total_resolved_revs,
        },
    )
    db.commit()
    return JSONResponse({"ok": True, "updated": len(rows),
                         "resolved_revs": total_resolved_revs})


@router.post("/master/clear", dependencies=[TRAVEL_ONLY])
def master_clear(request: Request, admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    """
    Wipe THIS PROJECT's title list.

    Scoped, not global: the button lives on a project page and clearing one
    niche must not take the others with it. Saved posters keep their data —
    their master_title_id dangles, but SavedPoster carries the immutable
    folder path so the files are still locatable.
    """
    proj = current_project(request, admin, db)

    # ── REFUSE while saved work points at this list (Mega Audit, 2026-09-06).
    # Deleting titles that living posters reference does not delete the
    # posters — it ORPHANS them: every join drops them silently, the funnel
    # stops counting them, and nothing on any screen says why. The owner's
    # own re-import is exactly when this would fire, so the message says
    # what to do instead of just "no".
    title_ids = scope_titles(db.query(MasterTitle.id), proj).scalar_subquery()
    attached = (db.query(func.count(SavedPoster.id))
                  .filter(SavedPoster.deleted_at.is_(None),
                          SavedPoster.master_title_id.in_(title_ids))
                  .scalar() or 0)
    if attached:
        raise HTTPException(400,
            f"{attached} saved image(s) still point at this title list. "
            f"Clearing it now would orphan them — they would vanish from "
            f"every count while their files stay on disk. Deal with those "
            f"images first (approve, delete, or let the pipeline finish), "
            f"then clear.")

    q = scope_titles(db.query(MasterTitle), proj)
    n = q.count()
    scope_titles(db.query(MasterTitle), proj).delete(synchronize_session=False)
    log_activity(db, user=admin, action="bulk_status", target_type="bulk",
                 details={"deleted_master_rows": n, "project": proj.slug})
    db.commit()
    return RedirectResponse("/admin/master", status_code=302)


# ── Background master import ────────────────────────────────────────────────

IMPORT_LOCK = threading.Lock()


def _import_worker(job_id: int, raw_bytes: bytes, file_ext: str, replace: bool,
                   started_by: str, project_id: int):
    """
    Runs in a background thread. Owns its own DB session.

    `project_id` is which project's title list this file becomes. Two things
    depend on it and both are destructive to get wrong:

      * Imported rows are stamped with it. Rows used to be created with
        project_id NULL, which the whole app reads as "the default project" —
        so a celebrity sheet imported without this would silently join the
        movie queue.
      * REPLACE deletes only that project's rows. It used to delete the entire
        master_titles table. Importing a 2,000-row celebrity sheet with
        Replace ticked would have destroyed all 101,605 movie titles.
    """
    db = SessionLocal()
    try:
        job = db.query(ImportJob).filter_by(id=job_id).first()
        if not job:
            return
        job.state = "running"
        db.commit()

        # Parse rows
        rows = []
        if file_ext in (".xlsx", ".xlsm"):
            try:
                from openpyxl import load_workbook
                wb = load_workbook(io.BytesIO(raw_bytes), data_only=True, read_only=True)
                ws = wb.active
                header_row = next(ws.iter_rows(min_row=1, max_row=1, values_only=True))
                headers = [str(h).strip().lower() if h is not None else "" for h in header_row]
                for r in ws.iter_rows(min_row=2, values_only=True):
                    rows.append({headers[i]: r[i] for i in range(min(len(headers), len(r)))})
            except Exception as e:
                job.state = "error"
                job.error = f"Excel read failed: {e}"
                job.finished_at = datetime.utcnow()
                db.commit()
                return
        else:
            text = raw_bytes.decode("utf-8-sig", errors="replace")
            try:
                dialect = csv.Sniffer().sniff(text[:4096], delimiters=",\t;|")
            except csv.Error:
                dialect = csv.excel
            reader = csv.DictReader(io.StringIO(text), dialect=dialect)
            for r in reader:
                rows.append({(k or "").strip().lower(): v for k, v in r.items()})

        job.total_rows = len(rows)
        db.commit()

        if replace:
            # Scoped delete — see the docstring. NULL is folded in only when
            # importing into the default project, since that's what NULL means.
            from ..pipeline import DEFAULT_PROJECT_SLUG
            from ..models import Project as _Project
            default_row = db.query(_Project.id).filter_by(slug=DEFAULT_PROJECT_SLUG).first()
            is_default = bool(default_row) and default_row[0] == project_id
            q = db.query(MasterTitle).filter(MasterTitle.project_id == project_id)
            if is_default:
                q = db.query(MasterTitle).filter(
                    or_(MasterTitle.project_id == project_id,
                        MasterTitle.project_id.is_(None))
                )

            # ── Same refusal as the CLEAR button (Mega Audit, 2026-09-06).
            # A replace-import while saved images point at the old rows
            # orphans them just as surely; and this runs in a background
            # thread, so the refusal has to land in the JOB, where the
            # progress dialog will show it.
            doomed_ids = q.with_entities(MasterTitle.id).scalar_subquery()
            attached = (db.query(func.count(SavedPoster.id))
                          .filter(SavedPoster.deleted_at.is_(None),
                                  SavedPoster.master_title_id.in_(doomed_ids))
                          .scalar() or 0)
            if attached:
                raise RuntimeError(
                    f"{attached} saved image(s) still point at the current "
                    f"title list. Importing with REPLACE would orphan them. "
                    f"Deal with those images first, then import again.")

            q.delete(synchronize_session=False)
            db.commit()

        # ── Which column holds the title? ───────────────────────────────
        # Sheets differ per niche and always will: one may have a `title`
        # column, another exactly one column called something else. Rather
        # than hardcode a list that needs editing for every future niche,
        # fall back to "the only column there is" when `title` is absent —
        # a single-column sheet is unambiguous by definition — and only then
        # to a list of likely names.
        #
        # The candidate list is a convenience, not the mechanism. Anything
        # not on it still imports fine as a single-column sheet, or by
        # naming the column `title`.
        title_key = "title"
        if rows and "title" not in rows[0]:
            headers = [k for k in rows[0].keys() if k]
            if len(headers) == 1:
                title_key = headers[0]
            else:
                for candidate in ("location", "place", "destination",
                                  "name", "subject"):
                    if candidate in rows[0]:
                        title_key = candidate
                        break

        # Insert in batches for speed
        batch = []
        BATCH_SIZE = 1000
        row_number = 0
        for r in rows:
            title = (str(r.get(title_key) or "")).strip()
            if not title:
                continue
            row_number += 1
            # external_id: try the literal "0" column (which is named "0" in our CSV header), then "num"
            ext = r.get("0") or r.get("num") or r.get("external_id")
            try:
                ext_id = int(str(ext).strip()) if ext not in (None, "") else None
            except (ValueError, TypeError):
                ext_id = None
            if ext_id is None:
                # No id column — number by position, 1-based, skipping blanks.
                # external_id is the universal join key: it prefixes the title
                # folder on disk and matches processed files back to posters,
                # so every row needs one and it must be stable for the life of
                # the sheet. Re-importing the SAME file reproduces the same
                # numbers; importing a re-ordered file would not, which is why
                # Replace exists rather than merging.
                ext_id = row_number
            # NO YEAR MEANS NULL, NEVER THE TEXT "N/A" (owner's find,
            # 2026-09-06). This used to store the literal string, and since
            # "N/A" is truthy, every screen's `year ?` guard passed — so all
            # 88,970 travel titles rendered "Cape Verde (N/A)". The guards
            # were correct everywhere; the data was poisoned at the door.
            year_raw = r.get("releaseyear") or r.get("release_year") or r.get("year") or ""
            m = re.search(r"\d{4}", str(year_raw or "").strip())
            year_str = m.group() if m else None
            try:
                votes = int(str(r.get("votes")).strip()) if r.get("votes") not in (None, "") else None
            except (ValueError, TypeError):
                votes = None
            try:
                rating = float(str(r.get("rating")).strip()) if r.get("rating") not in (None, "") else None
            except (ValueError, TypeError):
                rating = None
            content_type_raw = r.get("contenttype") or r.get("content_type") or None
            content_type = str(content_type_raw).strip() if content_type_raw else None
            description = r.get("description")
            description = str(description).strip() if description not in (None, "") else None

            # The two names a rule cannot rebuild — see MasterTitle for why.
            # Absent columns leave these NULL, which every caller treats as
            # "carry on as before", so an old sheet imports unchanged.
            sq = r.get("search_query") or r.get("brave_query")
            search_query = str(sq).strip() if sq not in (None, "") else None
            mtitle = r.get("marketplace_title") or r.get("faa_title")
            marketplace_title = (str(mtitle).strip()
                                 if mtitle not in (None, "") else None)

            mt = MasterTitle(
                external_id=ext_id, title=title, year=year_str,
                content_type=content_type, votes=votes, rating=rating,
                description=description, status="pending",
                search_query=search_query,
                marketplace_title=marketplace_title,
                project_id=project_id,
            )
            batch.append(mt)
            if len(batch) >= BATCH_SIZE:
                db.bulk_save_objects(batch)
                job.done_rows += len(batch)
                db.commit()
                batch = []

        if batch:
            db.bulk_save_objects(batch)
            job.done_rows += len(batch)
            db.commit()

        job.state = "done"
        job.finished_at = datetime.utcnow()
        db.commit()

        # Audit at the end (reuse the existing session from this worker thread)
        log_activity(
            db, user=None, action="imported", target_type="import_job", target_id=job.id,
            details={"by": started_by, "rows": job.done_rows,
                     "replaced": bool(replace), "project_id": project_id},
            commit=True,
        )
    except Exception as e:
        try:
            job = db.query(ImportJob).filter_by(id=job_id).first()
            if job:
                job.state = "error"
                job.error = str(e)
                job.finished_at = datetime.utcnow()
                db.commit()
        except Exception:
            pass
    finally:
        db.close()


@router.post("/master/upload", dependencies=[TRAVEL_ONLY])
async def master_upload(
    request: Request,
    file: UploadFile = File(...),
    replace: int = Form(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    name = (file.filename or "").lower()
    ext = ".xlsx" if name.endswith(".xlsx") or name.endswith(".xlsm") else ".csv"

    job = ImportJob(
        started_by=admin.username, state="pending",
        total_rows=0, done_rows=0, replaced=int(bool(replace)),
    )
    db.add(job)
    db.commit()
    db.refresh(job)

    # Resolved here, on the request thread, and passed in — the background
    # thread has no request and therefore no way to know which project the
    # admin was standing in.
    project = current_project(request, admin, db)

    threading.Thread(
        target=_import_worker,
        args=(job.id, raw, ext, bool(replace), admin.username, project.id),
        daemon=True,
    ).start()

    return JSONResponse({"ok": True, "job_id": job.id})


@router.get("/import/{job_id}")
def import_status(job_id: int, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    job = db.query(ImportJob).filter_by(id=job_id).first()
    if not job:
        raise HTTPException(404, "Unknown job.")
    return JSONResponse({
        "id": job.id, "state": job.state, "total": job.total_rows,
        "done": job.done_rows, "error": job.error or "",
        "replaced": bool(job.replaced),
        "started_by": job.started_by,
    })


# ── Image browser ────────────────────────────────────────────────────────────

@router.get("/browse", response_class=HTMLResponse)
def browse_page(
    request: Request,
    worker: Optional[str] = None,
    date: Optional[str] = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    # Resolved once and reused: the folder segment narrows the filesystem
    # scan to this project's tree, and the slug scopes the sticky default.
    away = workers_page_elsewhere(request, admin, db)   # quotes: no workers
    if away is not None:
        return away
    proj = current_project(request, admin, db)
    from ..workspace_migration import project_folder_for
    proj_folder = project_folder_for(proj)

    workers = list_users_with_workspaces(proj_folder)
    if not workers:
        users = db.query(User).filter_by(role="worker").order_by(User.username.asc()).all()
        workers = [u.username for u in users]

    # Sticky default: if worker param given, save it as default for this admin.
    # If no param, read the saved default. Fallback to alphabetical first.
    # Scoped per project: an admin reviewing movies and celebrities has a
    # different "usual worker" in each, and a shared key would make switching
    # project silently change who you're looking at.
    settings_key = f"admin.{admin.id}.{proj.slug}.browse_default_worker"
    if worker:
        # Save this selection as the new default.
        setting = db.query(AppSetting).filter_by(key=settings_key).first()
        if setting:
            setting.value = worker
        else:
            db.add(AppSetting(key=settings_key, value=worker))
        db.commit()
        selected_worker = worker
    else:
        setting = db.query(AppSetting).filter_by(key=settings_key).first()
        saved = setting.value if setting else None
        # Only use the saved default if that worker still has a workspace.
        if saved and saved in workers:
            selected_worker = saved
        else:
            selected_worker = workers[0] if workers else ""

    dates = list_date_folders(selected_worker, proj_folder) if selected_worker else []
    today_iso = local_today().isoformat()
    if today_iso not in dates and selected_worker:
        dates = [today_iso] + dates
    selected_date = date or (today_iso if today_iso in dates else (dates[0] if dates else today_iso))

    # PICTURES NOT YET REVIEWED, per day, for the worker on screen (owner,
    # 2026-09-27: "first and foremost put images which haven't been
    # reviewed above everything else"). Inside a day they already float to
    # the top; this is what carries it ACROSS days — the page opens on a day
    # still owed an eye, and NEXT DAY TO REVIEW walks to the next one.
    # "Owed an eye" means neither REVIEWED (the K mark, reviewed_at) nor
    # FLAGGED (an open flag, or a fix waiting for approval) — the owner's
    # definition, 2026-09-27, and the same one the page's pictureOwed()
    # uses for its order and its day count.
    unreviewed: dict = {}
    if selected_worker:
        flagged_ids = (db.query(Revision.saved_poster_id)
                         .filter(Revision.status.in_(("open", "awaiting_approval"))))
        rows = (scope_titles(
                    db.query(SavedPoster.original_save_date,
                             func.count(SavedPoster.id))
                      .join(MasterTitle,
                            SavedPoster.master_title_id == MasterTitle.id),
                    proj)
                .filter(SavedPoster.username == selected_worker,
                        SavedPoster.deleted_at.is_(None),
                        SavedPoster.reviewed_at.is_(None),
                        ~SavedPoster.id.in_(flagged_ids))
                .group_by(SavedPoster.original_save_date)
                .all())
        unreviewed = {d.isoformat(): n for d, n in rows if d is not None}

    return templates.TemplateResponse(
        request,
        "admin_image_browser.html",
        {"user": admin, "admin": admin, "workers": workers, "dates": dates,
            "selected_worker": selected_worker, "selected_date": selected_date,
            "unreviewed_by_date": unreviewed,
            "active_tab": "browse",
        },
    )


def _zoom_master_payload(db: Session, mt, project) -> dict:
    """
    The title half of what the shared image zoom (poster_lightbox.js) shows.

    ONE spelling for every screen that opens the zoom — Worker Images
    builds its browse reply from this, and Changes Requested embeds the
    same shape in its page — so the two screens can never describe the
    same picture differently.
    """
    # The GOOGLE-images link for the zoom's CHECK GOOGLE button, built from
    # the SAME google_query and address the worker's own GOOGLE button uses
    # (worker._source_search_url), so the admin and the worker search for
    # the same thing and it stays editable on the dashboard. Empty when the
    # project has no source link, which hides the button.
    from .worker import _source_search_url
    from ..pipeline import search_text

    return {
        "master_id": mt.id if mt else None,
        "title": mt.title if mt else "(unknown)",
        "year":  mt.year  if mt else "",
        # The kind word from the sheet — city, castle, waterfall — so the
        # reviewer sees the same subject drawing the worker saw while
        # choosing the photograph.
        "kind":  (mt.description or "") if mt else "",
        # The lightbox names the place with its number, and had been
        # asking for a field this reply never carried — so the number
        # silently never showed (found 2026-09-10).
        "external_id": mt.external_id if mt else None,
        # Asked of the live flags, never read off the stored column — the
        # same rule as the worker's own list. The stored copy once kept a
        # red outline on titles with no flag behind it (Beirut, 2026-09-27).
        "needs_revision": (mt.id in live_flag_title_ids(db, [mt.id])) if mt else False,
        # Google-images search for this place, or "" for no button.
        "google_url": (_source_search_url(
            db, search_text(mt), mt.content_type, project,
            kind=(mt.description or "")) if mt else ""),
    }


def _zoom_poster_payload(sp, rev) -> dict:
    """
    The picture half of the zoom's data — same one-spelling rule as above.
    `rev` is the picture's ACTIVE revision (open / awaiting_approval) or
    None; the caller supplies it because each screen already holds it.
    """
    return {
        "poster_id": sp.id,
        "filename": sp.filename,
        "title_folder": sp.title_folder_path,
        "size": sp.file_size,
        "low_quality_url": bool(sp.low_quality_url),
        "image_width":  sp.image_width,
        "image_height": sp.image_height,
        # 'brave' / 'google' / 'pasted', or empty for saves that
        # predate the column — the screen then says nothing.
        "image_source": sp.image_source or "",
        # The real save day when it is later than the title's day — the
        # "saved 13 Oct" label (utils.saved_later_on). "" when the same.
        "saved_later_on": saved_later_on(sp.created_at, sp.original_save_date),
        # The admin's K mark — green outline + sinks to the bottom on
        # the next sort. Cosmetic by design; see models.py.
        "reviewed": sp.reviewed_at is not None,
        "added_by":     sp.added_by or None,
        # Why the owner used his own picture, if he said — shown on the
        # ADMIN PICK label. Empty for a worker's picture.
        "added_note":   sp.added_note or "",
        "flagged": rev is not None,
        "revision_id": rev.id if rev else None,
        "revision_status": rev.status if rev else None,
        "revision_type":   rev.revision_type if rev else None,
        "comment": rev.comment if rev else "",
        # The flag's full history, newest first — the SAME reader the
        # Changes Requested cards use (templating._flag_history), so the
        # zoom cannot show the first flag while the card shows the latest
        # (owner, 2026-09-24: the cards were fixed, the zoom was not).
        "flag_history": _flag_history(rev) if rev else [],
        "worker_note": rev.worker_note if rev else "",
    }



def _day_pay_summary(db: Session, worker: str, rows) -> dict:
    """
    Has this worker-day been paid? What the PAID band on Worker Images shows.

    Read from the payment runs themselves (payments._already_paid_poster_ids,
    the same list the Payments page subtracts), never from a flag of its
    own, so this band and the money cannot disagree. Only pictures the
    worker could be paid for count: anything the admin added himself is
    left out, exactly as payments.payable_criteria leaves it out.

    Each unpaid picture carries the reason in plain words, taken from
    payments.unpayable_reasons — the same answer the payment run uses, so
    the band can never promise a payment the run will not make.
    """
    from ..payments import (_already_paid_poster_ids, unpayable_reasons,
                            UNPAYABLE_WORDS)
    import json as _json

    # One entry per picture: a picture with two open flags arrives twice
    # from the outer join, and must count once.
    seen: dict = {}
    for sp, mt, rev in rows:
        if sp.added_by is None and (sp.id not in seen or rev is not None):
            seen[sp.id] = (sp, mt, rev)
    payable = list(seen.values())
    empty = {"state": "none", "paid": 0, "total": 0, "paid_on": "",
             "reference": "", "unpaid": [], "never": [], "paid_ids": []}
    if not payable:
        return empty
    user = db.query(User).filter_by(username=worker).first()
    if user is None:
        return empty

    paid_ids = _already_paid_poster_ids(db, user.id)
    day_ids = {sp.id for sp, _mt, _rev in payable}
    touched = day_ids & paid_ids

    # The run(s) that paid this day: the newest one carries the date and
    # reference the band shows.
    last_run = None
    if touched:
        for run in (db.query(PaymentRun)
                      .filter(PaymentRun.worker_id == user.id)
                      .order_by(PaymentRun.created_at.desc()).all()):
            try:
                ids = set(_json.loads(run.poster_ids_json or "[]"))
            except (TypeError, ValueError):
                continue
            if ids & touched:
                last_run = run
                break

    reasons = unpayable_reasons(db, user.id, day_ids - paid_ids)
    unpaid = []
    never = []
    for sp, mt, rev in payable:
        if sp.id in paid_ids:
            continue
        r = reasons.get(sp.id)
        name = (f"{mt.external_id}. {mt.title}"
                if mt is not None and mt.external_id is not None
                else (mt.title if mt is not None else sp.filename))
        if r == "title_paid":
            # Not "still to pay": this one will NEVER be paid, because its
            # title already was (owner, 2026-09-29). Listed on its own so
            # the band does not promise money the run will not send.
            never.append({"poster_id": sp.id, "title": name,
                          "why": UNPAYABLE_WORDS[r], "kind": "title"})
            continue
        if r in ("flag", "look"):
            # Two kinds, two colours: an open flag waits on the WORKER, a
            # replacement you have not looked at waits on YOU (owner,
            # 2026-10-09: "there should be another shade").
            kind, why = r, UNPAYABLE_WORDS[r]
        elif last_run is not None and sp.created_at and sp.created_at > last_run.created_at:
            kind, why = "after", "saved after this day was paid (a replacement picture)"
        else:
            kind, why = "next", "waiting for the next payment"
        # `kind` drives the chip colour, so a flag reads apart from a
        # plain wait at a glance (owner, 2026-09-27).
        unpaid.append({"poster_id": sp.id, "title": name, "why": why, "kind": kind})

    n_paid = len(touched)
    # A day whose only unpaid pictures are replacements on already-paid
    # titles IS paid: nothing more will ever be sent for it.
    state = ("paid" if (n_paid or never) and not unpaid
             else "partly" if n_paid else "unpaid")
    return {
        "state": state, "paid": n_paid, "total": len(payable) - len(never),
        "never": never,
        "paid_on": (last_run.created_at.date().isoformat() if last_run else ""),
        "reference": ((last_run.reference or "") if last_run else ""),
        "unpaid": unpaid,
        "paid_ids": sorted(touched),
    }

@router.get("/extension/google-addon.zip")
def download_google_addon(admin: User = Depends(require_admin)):
    """
    The admin's "Google Beside Me" add-on, as a ZIP, for any computer he
    signs in from (owner, 2026-10-09). Built fresh from the copy that ships
    with the site (extensions/poster_admin_extension), so the download is
    always the version this deploy carries — never a stale ZIP somebody
    forgot to rebuild. Admins only: the add-on is no use to a worker and
    names this server's address.
    """
    import io
    import zipfile
    from ..config import BASE_DIR
    root = BASE_DIR / "extensions" / "poster_admin_extension"
    if not (root / "manifest.json").is_file():
        raise HTTPException(404, "The add-on is missing from this deploy.")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(root.rglob("*")):
            if f.is_file() and "__pycache__" not in f.parts:
                # Inside a folder of its own name, so unzipping gives the
                # one folder Chrome's "Load unpacked" asks for.
                zf.write(f, "poster_admin_extension/" + f.relative_to(root).as_posix())
    return Response(
        content=buf.getvalue(), media_type="application/zip",
        headers={"Content-Disposition":
                 'attachment; filename="poster_admin_extension.zip"'})


@router.get("/api/quick_notes")
def api_quick_notes(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The QUICK NOTE buttons for the shared zoom (poster_lightbox.js), from
    the dashboard setting `flag_quick_notes` — one note per line. Per
    project, because a different niche flags for different reasons."""
    from .. import pipeline as P
    raw = str(P.get_setting(db, "flag_quick_notes",
                            project=current_project(request, admin, db)) or "")
    notes = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    return JSONResponse({"notes": notes[:20]})


@router.get("/api/browse")
def api_browse(
    request: Request,
    worker: str,
    date: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Group all live SavedPosters for a (user, original_save_date) pair by master title.
    Each title returns its full poster set, with revision info per poster.
    """
    try:
        d = date_type.fromisoformat(date)
    except ValueError:
        raise HTTPException(400, "Bad date.")

    rows = (
        db.query(SavedPoster, MasterTitle, Revision)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .outerjoin(
              Revision,
              and_(
                  Revision.saved_poster_id == SavedPoster.id,
                  Revision.status.in_(("open", "awaiting_approval")),
              ),
          )
          .filter(
              SavedPoster.username == worker,
              SavedPoster.original_save_date == d,
              SavedPoster.deleted_at.is_(None),
          )
    )
    # Scoped through the joined MasterTitle rather than the poster: posters
    # carry no project of their own, and deliberately so — a title's project
    # is the one fact, and duplicating it onto every poster would be a second
    # copy to keep in sync through renames, replacements and reassignments.
    project = current_project(request, admin, db)
    rows = (
        scope_titles(rows, project)
          .order_by(SavedPoster.title_folder_path.asc(), SavedPoster.filename.asc())
          .all()
    )

    # Group by master title (preserve folder-name ordering)
    from collections import OrderedDict
    titles = OrderedDict()
    for sp, mt, rev in rows:
        key = mt.id if mt else None
        if key not in titles:
            titles[key] = _zoom_master_payload(db, mt, project)
            titles[key]["title_folder"] = sp.title_folder_path
            titles[key]["posters"] = []
        titles[key]["posters"].append(_zoom_poster_payload(sp, rev))

    from ..pipeline import get_setting
    try:
        min_width = int(get_setting(db, "review_min_width_px", project=project) or 0)
    except Exception:
        min_width = 800

    return JSONResponse({
        "worker": worker, "date": date,
        "min_width": min_width,
        # Was this day paid? Drives the PAID band at the top of the page.
        "pay": _day_pay_summary(db, worker, rows),
        # The "looked at it" key — the SAME setting as KEEP on Approve
        # Artwork, so one key means "this one is fine" on both screens.
        "keep_key": str(get_setting(db, "review_key_keep", project=project) or "9"),
        # The zoom's paste key — Ctrl+V without leaving the number pad.
        "paste_key": str(get_setting(db, "review_key_paste", project=project) or "3"),
        "title_count": len(titles),
        "poster_count": sum(len(t["posters"]) for t in titles.values()),
        "titles": list(titles.values()),
    })


@router.get("/api/poster/{poster_id}/timeline")
def poster_timeline(
    poster_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Everything that ever happened to one poster, oldest first.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    The state of a poster is spread across six tables — the poster row, the
    activity log, revisions, processed_images, upload_tracking and the title
    it belongs to. Answering "why is this image not on FineArtAmerica?"
    currently means opening a SQLite shell and joining them by hand.

    That question gets asked constantly and will get asked more as niches and
    marketplaces multiply, so it deserves an answer in the UI. This assembles
    one ordered list from all six, in the operator's own vocabulary.

    Read-only, by design: this is a place to understand what happened, never
    to change it. Anything that mutates state belongs on the page that owns
    that state, where the confirmation and the audit entry already exist.
    """
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp:
        raise HTTPException(404, "Poster not found.")
    title = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()

    events: list[dict] = []

    def add(when, kind: str, text: str, detail: str = "", actor: str = ""):
        if when is None:
            return
        events.append({
            "at": when.isoformat() if hasattr(when, "isoformat") else str(when),
            "kind": kind, "text": text, "detail": detail, "actor": actor,
        })

    # ── Sourcing ────────────────────────────────────────────────────────────
    add(sp.created_at, "saved",
        "Downloaded by " + (sp.added_by or sp.username),
        sp.source_url or "", sp.added_by or sp.username)
    if sp.low_quality_url:
        add(sp.created_at, "warn", "Saved past the low-quality warning",
            f"{sp.image_width or '?'}×{sp.image_height or '?'}", sp.username)

    # ── Admin/worker actions from the audit log ─────────────────────────────
    for row in (
        db.query(ActivityLog)
          .filter(ActivityLog.target_type == "saved_poster",
                  ActivityLog.target_id == poster_id)
          .order_by(ActivityLog.created_at.asc())
          .all()
    ):
        add(row.created_at, row.action, row.action.replace("_", " ").title(),
            row.details or "", row.username or "system")

    # ── Change requests ─────────────────────────────────────────────────────
    for rev in (
        db.query(Revision)
          .filter(Revision.saved_poster_id == poster_id)
          .order_by(Revision.created_at.asc())
          .all()
    ):
        add(rev.created_at, "flagged", "Changes requested", rev.comment or "")
        add(rev.submitted_at, "resubmitted", "Worker submitted a fix", rev.worker_note or "")
        add(rev.resolved_at, "resolved", f"Change request {rev.status}",
            rev.admin_verdict or "")

    # ── Pipeline: greenlight, Photoshop, upload ─────────────────────────────
    if title is not None and title.greenlit_at:
        src = title.greenlit_source or "unknown"
        add(title.greenlit_at, "greenlit",
            "Released into the pipeline",
            f"source: {src}", title.greenlit_by or "")

    for pi in (
        db.query(ProcessedImage)
          .filter(ProcessedImage.saved_poster_id == poster_id)
          .order_by(ProcessedImage.created_at.asc())
          .all()
    ):
        add(pi.created_at, "processed",
            "Processed" + ("" if pi.is_current else " (superseded)"),
            f"{pi.storage_path} · {round((pi.duration_ms or 0) / 1000)}s"
            + (f" · script {pi.script_version}" if pi.script_version else ""),
            pi.processed_by or "")

    for ut, acct in (
        db.query(UploadTracking, UploadAccount)
          .outerjoin(UploadAccount, UploadTracking.account_id == UploadAccount.id)
          .filter(UploadTracking.saved_poster_id == poster_id)
          .all()
    ):
        who = acct.name if acct else f"account {ut.account_id}"
        add(ut.created_at, "upload_queued", f"Queued for {who}", ut.target_site or "")
        add(ut.uploaded_at, "uploaded", f"Live on {who}", ut.remote_title or "")
        add(ut.removed_at, "removed", f"Removed from {who}", ut.removed_reason or "")
        if ut.status == "failed" and ut.last_error:
            # UploadTracking keeps no per-attempt timestamp, so the failure is
            # pinned to the claim that produced it. Close enough to order the
            # timeline correctly, and honest about what's actually recorded.
            add(ut.claimed_at or ut.created_at, "failed",
                f"Upload failed on {who} (attempt {ut.attempts})",
                ut.last_error[:400])

    if sp.process_error:
        add(sp.claimed_at or sp.created_at, "failed", "Processing failed",
            sp.process_error[:400], sp.claimed_by or "")

    add(sp.deleted_at, "deleted", "Deleted", sp.delete_note or "")

    events.sort(key=lambda e: e["at"])

    return JSONResponse({
        "poster": {
            "id": sp.id,
            "filename": sp.filename,
            "folder": sp.title_folder_path,
            "worker": sp.username,
            "saved_on": sp.original_save_date.isoformat() if sp.original_save_date else "",
            "size": sp.file_size,
            "dimensions": (f"{sp.image_width}×{sp.image_height}"
                           if sp.image_width and sp.image_height else ""),
            "pipeline_status": sp.pipeline_status or "not greenlit",
            "source_url": sp.source_url,
            "deleted": sp.deleted_at is not None,
        },
        "title": {
            "id": title.id if title else None,
            "name": title.title if title else "(unknown)",
            "year": title.year if title else "",
            "external_id": title.external_id if title else None,
        },
        "events": events,
    })


@router.get("/file/{poster_id}")
def serve_poster_file(
    poster_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp or sp.deleted_at is not None:
        raise HTTPException(404, "File not found.")
    p = saved_poster_path(sp)
    if not p.is_file():
        raise HTTPException(404, "File missing on disk.")
    return FileResponse(p)


# ── Admin poster management (browse page delete/upload) ──────────────────────

@router.post("/poster/{poster_id}/delete", dependencies=[TRAVEL_ONLY])
def admin_delete_poster(
    poster_id: int,
    note: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin hard-deletes a poster. Does NOT count against the worker.
    Used for cleanup — e.g. removing a poster that causes inconsistency,
    or cleaning up test data. Resolves any active revisions on it.
    """
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp:
        raise HTTPException(404, "Poster not found.")
    # The third door that takes a picture off a title, taught the same
    # lessons as the other two (v239): never one being painted or live on
    # the marketplace, and its queued uploads and paintings go with it.
    why = _picture_cannot_leave(sp)
    if why:
        raise HTTPException(409, why)
    fs_path = saved_poster_path(sp)
    _withdraw_pictures(
        db, [sp], now=datetime.utcnow(), admin=admin, pay=False,
        note=(f"[admin] {note.strip()}" if note.strip() else "[admin] deleted by admin"),
        verdict="admin-deleted" + (f": {note.strip()}" if note.strip() else ""))
    teaching.forget(db, sp.id)
    # Recompute title state
    mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if mt:
        remaining = (
            db.query(SavedPoster)
              .filter_by(master_title_id=mt.id)
              .filter(SavedPoster.deleted_at.is_(None))
              .count()
        )
        # The shared definition — open flags on LIVE pictures only. This
        # door used to count deleted pictures too (2026-09-23).
        from ..utils import live_flag_title_ids
        db.flush()
        mt.needs_revision = 1 if live_flag_title_ids(db, [mt.id]) else 0
        if remaining == 0 and mt.status in ("in_progress", "complete_pending", "complete", "skipped"):
            mt.status = "pending"
            mt.needs_revision = 0
            mt.completed_at = None
            if mt.claimed_by_id:
                u = db.query(User).filter_by(id=mt.claimed_by_id).first()
                if u and u.locked_master_id == mt.id:
                    u.locked_master_id = None
                mt.claimed_by_id = None
            # Clean up empty folder
            title_dir = fs_path.parent
            if title_dir.is_dir() and not list(title_dir.iterdir()):
                import shutil
                shutil.rmtree(title_dir, ignore_errors=True)

    log_activity(
        db, user=admin, action="admin_deleted", target_type="saved_poster", target_id=sp.id,
        details={"filename": sp.filename, "master_id": sp.master_title_id,
                 "note": note.strip() or None},
    )
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/poster/{poster_id}/reviewed", dependencies=[TRAVEL_ONLY])
def admin_toggle_reviewed(
    poster_id: int,
    fine: int = Form(0),
    note: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Toggle the admin's "I have looked at this one" mark (the K key on the
    Worker Images screen). Since v265 it is also what starts painting: a
    paid, unflagged picture with this mark goes to the painter once the mark
    has stood for `keep_wait_min` minutes (pipeline.pictures_ready_to_paint).
    Toggling, not setting, because a mis-press must be undoable with the same
    key — and un-pressing takes a picture still only QUEUED for painting back
    out, so the mistake costs nothing. It gates no approval and no payment.

    While the teaching round records (v346, app/teaching.py) the mark is also
    a decision: `fine` and `note` come from the FINE button beside KEEP, and
    un-pressing takes the decision back.
    """
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp or sp.deleted_at is not None:
        raise HTTPException(404, "Image not found.")
    now_reviewed = sp.reviewed_at is None
    now = datetime.utcnow()

    if now_reviewed:
        sp.reviewed_at = now
    else:
        sp.reviewed_at = None
    # Un-pressed K: a picture already queued for painting comes back out.
    pulled_back = 0 if now_reviewed else pull_back_pictures(db, [sp])
    t = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if now_reviewed:
        entry = teaching.record_keep(db, sp, t.project_id, fine=bool(fine), note=note)
    else:
        teaching.forget(db, sp.id)
        entry = None
    log_activity(
        db, user=admin,
        action="reviewed" if now_reviewed else "unreviewed",
        target_type="saved_poster", target_id=sp.id,
        details={"filename": sp.filename, "master_id": sp.master_title_id,
                 "pulled_back_from_painting": pulled_back,
                 "example": entry.verdict if entry else None},
    )
    db.commit()
    teaching.save_searches_soon(db)
    return JSONResponse({"ok": True, "reviewed": now_reviewed,
                         "pulled_back": pulled_back,
                         "example": entry.verdict if entry else None,
                         "round": teaching.state(db, t.project_id)})


@router.post("/title/{master_id}/rename")
def admin_rename_title(
    master_id: int,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The pencil beside the name in the zoom (v309). Rules: app/title_rename.py.
    Answers with the title half of the zoom's data, so the screen redraws
    from the same spelling every other open uses."""
    from ..title_rename import RenameRefused, rename_title
    from ..pipeline import project_for_title
    mt =db.query(MasterTitle).filter_by(id=master_id).first()
    if mt is None:
        raise HTTPException(404, "That title no longer exists.")
    try:
        done = rename_title(db, mt, payload.get("title") or "")
    except RenameRefused as e:
        raise HTTPException(400, str(e))
    log_activity(db, user=admin, action="title_rename", target_type="master_title",
                 target_id=mt.id, details=done)
    db.commit()
    return JSONResponse({"ok": True, **done,
                         "master": _zoom_master_payload(db, mt, project_for_title(db, mt))})


@router.post("/title/{master_id}/retire", dependencies=[TRAVEL_ONLY])
def admin_retire_title(
    master_id: int,
    reason: str = Form(""),
    confirm: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Retire a title as UNUSABLE — the place has no good photograph anywhere,
    which nobody could know before the worker spent the time looking. So:
    the pictures are withdrawn (soft-deleted, files removed, flags closed),
    the title leaves every queue as status 'unusable', and the worker is
    STILL PAID — each withdrawn picture carries pay_despite_delete, the one
    mark payable_criteria() honours for a deleted row (owner's design,
    2026-09-20). Also the honest way out of a both-worked duplicate pair.

    The typed reason and the typed word 'Confirm' are re-checked HERE, not
    only in the dialog — a destructive instruction is checked by the thing
    carrying it out.

    Not final since v239: USE MY OWN PICTURE on a retired title brings it
    back with the owner's own picture (admin_pick_title).
    """
    reason = (reason or "").strip()
    if not reason:
        raise HTTPException(400, "Type the reason — it is stored on the title.")
    if (confirm or "").strip() != "Confirm":
        raise HTTPException(400, "Type Confirm (with a capital C) to go ahead.")
    mt = db.query(MasterTitle).filter_by(id=master_id).first()
    if not mt:
        raise HTTPException(404, "Title not found.")
    if mt.status == "unusable":
        raise HTTPException(409, "This title is already retired.")

    posters = (db.query(SavedPoster)
                 .filter(SavedPoster.master_title_id == mt.id,
                         SavedPoster.deleted_at.is_(None))
                 .all())
    # A picture the machine is holding, or one already live on the
    # marketplace, cannot simply vanish — see _picture_cannot_leave.
    for sp in posters:
        why = _picture_cannot_leave(sp)
        if why:
            raise HTTPException(409, why)

    now = datetime.utcnow()
    # The same withdrawal USE MY OWN PICTURE does — one rule, one place.
    _withdraw_pictures(db, posters, now=now, admin=admin,
                       note=f"[retired, paid] {reason}",
                       verdict=f"title retired: {reason}")
    for sp in posters:
        teaching.forget(db, sp.id)

    mt.status = "unusable"
    mt.unusable_reason = reason
    mt.needs_revision = 0
    mt.completed_at = None
    if mt.claimed_by_id:
        u = db.query(User).filter_by(id=mt.claimed_by_id).first()
        if u and u.locked_master_id == mt.id:
            u.locked_master_id = None
        mt.claimed_by_id = None
        mt.claimed_by_name = None

    log_activity(
        db, user=admin, action="retired_title", target_type="master_title",
        target_id=mt.id,
        details={"reason": reason, "paid_posters": [sp.id for sp in posters],
                 "title": mt.title},
    )
    db.commit()
    return JSONResponse({"ok": True, "paid_posters": len(posters)})


# ── Taking pictures off a title: ONE rule, used by RETIRE and by USE MY
#    OWN PICTURE ──────────────────────────────────────────────────────────
#
# Both doors remove every live picture from a title. They were written a
# week apart and would have drifted the usual way: retire already forgot the
# PAINTINGS — a picture painted and waiting on Approve Artwork kept its
# 'pending' row, so the review queue would have offered the painting of a
# withdrawn picture, and approving it would have queued an upload of a
# picture that no longer exists (found while building v239). One function,
# so a thing learned about withdrawing is learned by both doors.

def _picture_cannot_leave(sp: SavedPoster) -> Optional[str]:
    """Why this picture cannot be taken off its title right now, or None.

    A picture the machine is painting or uploading would report into a
    void; one already on the marketplace would leave a listing pointing at
    nothing. Those need RECALL (or waiting) first."""
    if sp.pipeline_status in ("processing", "uploading", "uploaded") \
       or (sp.times_listed or 0) > 0:
        return (f"'{sp.filename}' is in the pipeline or already on the "
                f"marketplace ({sp.pipeline_status or 'listed'}). Recall or "
                f"finish it first, then try again. (One of the listings you "
                f"deleted on FineArtAmerica? Press RE-UPLOAD on the Listing "
                f"check tab first.)")
    return None


def _pick_cannot_replace(db: Session, live: list) -> Optional[str]:
    """Why USE MY OWN PICTURE cannot replace these pictures now, or None.

    Unlike _picture_cannot_leave, a picture that is LIVE on the marketplace
    may be replaced (owner, 2026-11-01: the 417 are deleted and re-uploaded,
    and a bad worker photo cannot be rescued by step 2). Its listing record
    moves onto the new picture (admin_pick_title), so RE-UPLOAD later sends
    the new one. Only a picture the machine is holding right now waits, and
    two listings on one account cannot both move onto one picture (one row
    per picture per account)."""
    for sp in live:
        if sp.pipeline_status in ("processing", "uploading"):
            return (f"'{sp.filename}' is being painted or uploaded right now. "
                    f"Wait until that is finished, then try again.")
    ids = [sp.id for sp in live]
    if not ids:
        return None
    rows = (db.query(UploadTracking)
              .filter(UploadTracking.saved_poster_id.in_(ids)).all())
    if any(r.status == "uploading" for r in rows):
        return ("This title is being uploaded right now. Wait until that is "
                "finished, then try again.")
    movers = [r for r in rows
              if r.status == "uploaded"
              or (r.status in ("pending", "failed", RELIST_WAITING)
                  and r.relisted_at is not None)]
    per_account: dict = {}
    for r in movers:
        per_account[r.account_id] = per_account.get(r.account_id, 0) + 1
    if any(n > 1 for n in per_account.values()):
        return ("This title has more than one listing on the same account, "
                "so one picture cannot take over both. Recall one of them "
                "first, then try again.")
    return None


def _withdraw_pictures(db: Session, posters: list, *, note: str,
                       verdict: str, admin: User, now: datetime,
                       pay: bool = True,
                       spare_relisted: bool = False) -> list:
    """Take these live pictures off their title, for good.

    Per picture: its open flags close with `verdict`; its file is removed;
    the row is soft-deleted with `note`; with `pay`, a WORKER's picture
    stays payable (the search was honest work — the owner's rule for
    retire, and his answer for USE MY OWN PICTURE on 2026-09-27; the plain
    admin DELETE passes pay=False); queued uploads stand down; and its
    paintings leave Approve Artwork. The admin's own earlier pick is never
    payable whatever `pay` says (payable_criteria).

    `spare_relisted` (USE MY OWN PICTURE, v289): a deleted listing waiting
    to go back up is NOT stood down — it is returned, for the caller to move
    onto the new picture with its place at the front of the queue."""
    spared: list = []
    for sp in posters:
        for rv in (db.query(Revision)
                     .filter(Revision.saved_poster_id == sp.id,
                             Revision.status.in_(("open", "awaiting_approval")))
                     .all()):
            rv.status = "resolved"
            rv.resolved_by = admin.username
            rv.resolved_at = now
            rv.admin_verdict = verdict
        fs_path = saved_poster_path(sp)
        remove_picture_file(db, sp, fs_path, reason=note, by_owner=True)
        sp.deleted_at = now
        sp.delete_note = note
        if pay and not sp.added_by:
            sp.pay_despite_delete = 1
        # Stand down any QUEUED upload. The claim already refuses deleted
        # pictures, so the node could never take it — but the row would sit
        # at 'pending' for ever, counted in the strip's "N to upload" as a
        # queue that never moves (2026-09-20 audit). 'skipped' is the word
        # the SKIP UPLOAD button writes.
        for tr in (db.query(UploadTracking)
                     .filter(UploadTracking.saved_poster_id == sp.id,
                             UploadTracking.status.in_(("pending", "failed",
                                                        RELIST_WAITING)))
                     .all()):
            if spare_relisted and tr.relisted_at is not None:
                spared.append(tr)
                continue
            tr.status = "skipped"
        # Its paintings leave Approve Artwork: no longer current, and any
        # still waiting for a verdict is set aside. The painting FILES stay,
        # as with every superseded generation.
        for pi in (db.query(ProcessedImage)
                     .filter(ProcessedImage.saved_poster_id == sp.id).all()):
            pi.is_current = 0
            if (pi.review_status or "") in WAITING_REVIEW_STATES:
                pi.review_status = "superseded"
        # Clean the title folder if this emptied it — same as a worker delete.
        title_dir = fs_path.parent
        if title_dir.is_dir() and not list(title_dir.iterdir()):
            shutil.rmtree(title_dir, ignore_errors=True)
    return spared


# ── USE MY OWN PICTURE ───────────────────────────────────────────────────────

@router.post("/title/{master_id}/admin_pick", dependencies=[TRAVEL_ONLY])
def admin_pick_title(
    master_id: int,
    request: Request,
    url: str = Form(""),
    file: Optional[UploadFile] = File(None),
    reason: str = Form(""),
    confirm_same_picture: int = Form(0),
    confirm_flagged: int = Form(0),
    teaching_round: int = Form(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The owner puts HIS OWN picture on a title, in place of whatever the
    worker saved (owner, 2026-09-27: "if I start micro-managing I might as
    well be doing the work"). One door for every screen — Worker Images,
    Changes Requested, Skipped, and the two retired lists in Needs
    Attention — replacing the old + ADD box, which put a SECOND picture
    beside the worker's (both would have been painted and uploaded, the
    second listing as "#2"), never reached painting on its own (painting
    follows payment, and the owner's picture is never paid), and stranded a
    skipped title at in_progress for ever.

    In order:
      1. The new picture arrives FIRST — downloaded from `url` or read from
         `file` — and passes the same size floor as every worker door.
         Nothing is taken down until it has.
      2. The same-picture check runs, as a WARNING only: this is the
         owner's own deliberate choice, so `confirm_same_picture=1` goes on.
      3. Every live picture on the title is withdrawn (_withdraw_pictures):
         flags closed with "replaced by admin", files removed, the worker
         still paid, queued uploads stood down, paintings set aside.
      4. The new picture is saved as the ADMIN'S PICK — under the admin's
         user_id so no worker door can reach it, filed in the worker's
         folder so the folder tree stays one tree, already marked reviewed.
      5. The title is finished: complete, flags cleared, the worker's lock
         released — and a RETIRED title comes back (its reason stays in
         the activity log). The picture goes straight to painting.
    """
    from .worker import (
        _ensure_first_save_metadata, _picture_fingerprint,
        _safe_min_px, _same_picture_hit, _title_label, _too_small,
        _validate_image_url,
    )
    from ..config import MAX_DOWNLOAD_BYTES
    from ..parsing import filename_for
    from ..pipeline import greenlight_titles, resolve_project
    from ..utils import title_folder_for
    from ..workspace_migration import project_folder_for

    t = (scope_titles(db.query(MasterTitle), current_project(request, admin, db))
         .filter(MasterTitle.id == master_id).first())
    if not t:
        raise HTTPException(404, "Title not found in this project.")
    project = resolve_project(db, t.project_id)
    reason = (reason or "").strip()[:2000]
    src_url = (url or "").strip()
    has_file = file is not None and bool(file.filename)
    if bool(src_url) == has_file:
        raise HTTPException(400, "Paste a link OR choose a file — one of the two.")

    live = (db.query(SavedPoster)
              .filter(SavedPoster.master_title_id == t.id,
                      SavedPoster.deleted_at.is_(None))
              .order_by(SavedPoster.id.asc()).all())
    why = _pick_cannot_replace(db, live)
    if why:
        raise HTTPException(409, why)

    # ── A TITLE YOU ALREADY SENT BACK TO THE WORKER ─────────────────────
    #
    # He replaces pictures in batches, and a title he flagged minutes ago
    # looks like any other in a batch (owner, 2026-09-28: "I may by mistake
    # change that one without seeing I had put it for change"). Asked here,
    # before any download, so every door gets the same question. Changes
    # Requested sends confirm_flagged=1 from the start, because there the
    # flag is the card he is pressing the button on — asking again would be
    # a warning that fires on the normal case.
    if not confirm_flagged and live:
        flag = (db.query(Revision)
                  .filter(Revision.saved_poster_id.in_([p.id for p in live]),
                          Revision.status.in_(("open", "awaiting_approval")))
                  .order_by(Revision.created_at.desc())
                  .first())
        if flag is not None:
            steps = _flag_history(flag)
            note = steps[0]["text"] if steps else ""
            where = ("The worker has already sent a new picture, and it is "
                     "waiting for your approval on Changes Requested."
                     if flag.status == "awaiting_approval"
                     else "The worker has not answered yet.")
            return JSONResponse(
                {"ok": False, "reason": "flagged_title", "can_override": True,
                 "message": (
                     f"You sent this title back to the worker for changes"
                     + (f': "{note}"' if note else "") + f". {where}\n\n"
                     f"Use your own picture anyway? The flag will close, and "
                     f"the worker is still paid for their picture.")},
                status_code=409)

    # 1 · The new picture arrives before anything old leaves — read, checked
    # and (if it is not already JPEG or PNG) converted, all in memory, so a
    # refusal leaves nothing on disk. The same reader the search grid uses
    # (imagefetch), not the paste box's raw copy: the raw copy measured
    # size from the first 64 KB and trusted the file name, so a real JPEG
    # with a large block of camera data, and an AVIF saved as ".jpg", both
    # read as "not a picture" with no reason given (owner, 2026-09-28).
    from ..imagefetch import FetchError, download_bytes, normalise_picture
    # How long each part took goes into the activity log, so the next "it
    # sat on Fetching the picture…" can be answered from a record instead
    # of a guess (owner, 2026-10-09 — the cause that day was never found).
    import time as _time
    _t0 = _time.monotonic()
    try:
        if src_url:
            ok, why = _validate_image_url(src_url, db, project)
            if not ok:
                raise HTTPException(400, why)
            data = download_bytes(src_url)
        else:
            data = file.file.read(MAX_DOWNLOAD_BYTES + 1)
            if len(data) > MAX_DOWNLOAD_BYTES:
                raise HTTPException(413, "That file is larger than the 25 MB limit.")
            if not data:
                raise HTTPException(400, "That file is empty.")
        _t_dl = _time.monotonic()
        stored, ext, img_w, img_h = normalise_picture(data)
    except FetchError as e:
        if e.status in (401, 403, 429):
            # The website refused our server. Measured 2026-09-28 on a
            # homes.com picture: 403 to the server, fine in his browser.
            raise HTTPException(400, (
                f"The website refused to let our server download this "
                f"picture (it answered {e.status}). Save the picture to "
                f"your computer from your browser, then use Choose File."))
        raise HTTPException(400, str(e))
    min_px = _safe_min_px(db, project)
    if _too_small(img_w, img_h, min_px):
        raise HTTPException(
            400, f"That picture is {img_w}×{img_h}. Every side must be at "
                 f"least {min_px}px, so it cannot be used.")

    # WHOSE FOLDER. The title's folder is fixed at its first save and never
    # moves (CLAUDE.md, immutable paths), so the pick lives where the
    # worker's pictures lived: the newest picture's worker, live or not,
    # then the claimer, then the admin for a title nobody ever touched.
    newest_any = (db.query(SavedPoster)
                    .filter(SavedPoster.master_title_id == t.id)
                    .order_by(SavedPoster.id.desc()).first())
    folder_owner = None
    if newest_any is not None:
        folder_owner = newest_any.username
    elif t.claimed_by_name:
        folder_owner = t.claimed_by_name
    folder_owner = folder_owner or admin.username

    _ensure_first_save_metadata(t, local_today())
    db.flush()
    project_folder = project_folder_for(project or ensure_default_project(db))
    folder = title_folder_for(folder_owner, t.original_save_date,
                              t.title_folder_path, project_folder)
    made_folder = not folder.exists()
    folder.mkdir(parents=True, exist_ok=True)

    # A FRESH name, with the extension of what is actually stored: the old
    # files are still on disk until step 3.
    ext_source = f"picture.{ext}"
    count = len(live) + 1
    target_name = filename_for(t.title, count, ext_source)
    target_path = folder / target_name
    while target_path.exists():
        count += 1
        target_name = filename_for(t.title, count, ext_source)
        target_path = folder / target_name
    target_path.write_bytes(stored)
    written = len(stored)

    def _clean_up():
        # The one refusal after this point (the same-picture warning) leaves
        # the disk as it found it: the incoming file goes, and so does a
        # folder made only to hold it — otherwise an empty folder would list
        # "admin" as a worker on Worker Images.
        target_path.unlink(missing_ok=True)
        if made_folder and folder.is_dir() and not list(folder.iterdir()):
            shutil.rmtree(folder, ignore_errors=True)

    # 2 · The same picture on another title — a warning he may overrule.
    sha = _picture_fingerprint(target_path)
    if not confirm_same_picture:
        hit = _same_picture_hit(db, project, t, sha)
        if hit is not None:
            other_sp, other_t = hit
            _clean_up()
            return JSONResponse(
                {"ok": False, "reason": "same_picture", "can_override": True,
                 "message": (f'This exact picture is already used for '
                             f'"{_title_label(other_t)}" '
                             f'({other_sp.username}, {other_sp.original_save_date}). '
                             f"Each place normally needs its own picture. "
                             f"Use it here anyway?"),
                 "other_title": _title_label(other_t)},
                status_code=409)

    # 3 · Everything live on the title is withdrawn.
    now = datetime.utcnow()
    said = f": {reason}" if reason else ""
    relisted = _withdraw_pictures(
        db, live, now=now, admin=admin,
        note=f"[replaced by admin, paid]{said}",
        verdict=f"replaced by admin{said}",
        spare_relisted=True)

    # A worker's DELETION of a flagged picture on this title waits on
    # Changes Requested for an ACKNOWLEDGE. Using his own picture answers
    # it, so it is acknowledged here — otherwise the card would keep asking
    # about a title that is already finished.
    for rv in (db.query(Revision)
                 .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
                 .filter(SavedPoster.master_title_id == t.id,
                         Revision.status == "resolved",
                         Revision.admin_acked_at.is_(None),
                         Revision.admin_verdict.like(DELETION_VERDICT_PREFIX + "%"))
                 .all()):
        rv.admin_acked_at = now

    # 4 · The pick itself.
    sp = SavedPoster(
        master_title_id    = t.id,
        user_id            = admin.id,
        username           = folder_owner,
        project_folder     = project_folder,
        original_save_date = t.original_save_date,
        title_folder_path  = t.title_folder_path,
        filename           = target_name,
        source_url         = src_url or f"(uploaded file) {file.filename}",
        file_size          = written,
        low_quality_url    = 0,
        image_width        = img_w,
        image_height       = img_h,
        image_source       = "pasted" if src_url else "uploaded",
        added_by           = admin.username,
        added_note         = reason or None,
        content_hash       = sha,
        # He chose it, so he has seen it: the title shows green on Worker
        # Images and never asks for his look again.
        reviewed_at        = now,
    )
    db.add(sp)
    db.flush()
    # A title being RE-EDITED (v306) stays a re-edit: the new picture is
    # painted live, approved without an upload, and the old live picture's
    # files stay until REPLACED ON FAA is ticked.
    from .. import reedit as RE
    RE.carry_to(sp, live)
    # The teaching round (v346): only a replacement made on Worker Images
    # starts a new row (teaching_round=1); a row that exists follows.
    teaching.record_change(db, live, sp, t.project_id, reason=reason,
                           new_entries=bool(teaching_round))

    # 5 · The title is finished, and a retired one comes back.
    was = t.status
    was_reason = t.unusable_reason
    t.status = "complete"
    t.completed_at = t.completed_at or now
    t.needs_revision = 0
    t.unusable_reason = None
    t.skip_reason = None
    if t.claimed_by_id:
        u = db.query(User).filter_by(id=t.claimed_by_id).first()
        if u and u.locked_master_id == t.id:
            u.locked_master_id = None
    # Straight to painting. Painting normally follows PAYMENT, and the
    # owner's own picture is never paid — so without this it would wait
    # for ever (the + ADD box's quiet failure).
    gl = greenlight_titles(db, [t.id], by=admin.username, reason="admin_pick")
    # NAMED BY HAND, so it is painted even while Step 1 is switched off —
    # the same mark REPAINT sets (v266, SavedPoster.paint_requested_at).
    # Without it the paint queue skips the pick for as long as Step 1 is
    # off, and the picture he chose waits for ever (found 2026-11-01).
    if (sp.pipeline_status or "") == "greenlit":
        sp.paint_requested_at = now

    # A DELETED LISTING WAITING TO GO BACK UP (v289) moves onto the new
    # picture with its place at the front of the queue. Its old picture is
    # gone, so it waits for the new one to be approved ('relist'), exactly
    # as it would have waited for the old one. One row per picture per
    # account (unique), and the new picture has none yet, so this is a move.
    moved = []
    # Its letter is the NEW picture's place among the title's live pictures,
    # worked out the way ensure_upload_rows does (the old one is gone now).
    siblings = [pid for (pid,) in
                db.query(SavedPoster.id)
                  .filter(SavedPoster.master_title_id == t.id,
                          SavedPoster.deleted_at.is_(None))
                  .order_by(SavedPoster.created_at.asc(), SavedPoster.id.asc())
                  .all()]
    for tr in relisted:
        tr.saved_poster_id = sp.id
        tr.letter_index = siblings.index(sp.id) if sp.id in siblings else 0
        tr.status = RELIST_WAITING
        tr.processed_image_id = None
        tr.attempts = 0
        tr.last_error = None
        moved.append(tr.id)

    # A LISTING STILL LIVE ON THE MARKETPLACE (v290, owner 2026-11-01) moves
    # onto the new picture too, and stays exactly as it is: 'uploaded', same
    # address, same live time, and still pointing at the painting the
    # listing really shows. Nothing changes on FineArtAmerica. Approving the
    # new picture does not send it (ensure_upload_rows leaves an 'uploaded'
    # row alone); once the listing is deleted and reads 410, RE-UPLOAD sends
    # the NEW picture (relist_listing takes the poster's current picture).
    live_moved = []
    if live:
        for tr in (db.query(UploadTracking)
                     .filter(UploadTracking.saved_poster_id.in_(
                                 [p.id for p in live]),
                             UploadTracking.status == "uploaded")
                     .all()):
            tr.saved_poster_id = sp.id
            tr.letter_index = siblings.index(sp.id) if sp.id in siblings else 0
            live_moved.append(tr.id)
    # The title's names spent on the marketplace go with it, so a later
    # send carries the right letter ("Kyoto B", never a second "Kyoto");
    # RE-UPLOAD sets it back to 0 on purpose, after the shop rename.
    sp.times_listed = max([p.times_listed or 0 for p in live] + [0])

    log_activity(
        db, user=admin, action="admin_pick", target_type="saved_poster",
        target_id=sp.id,
        details={"title": t.title, "master_id": t.id, "reason": reason,
                 "source": src_url or f"file: {file.filename}",
                 "replaced": [p.id for p in live],
                 "was_status": was,
                 "unretired": was == "unusable",
                 "retired_reason": was_reason if was == "unusable" else None,
                 "sent_to_painting": gl.get("posters", 0),
                 "named_for_painting": bool(sp.paint_requested_at),
                 "relist_rows_moved": moved,
                 "live_rows_moved": live_moved,
                 "seconds": {"download": round(_t_dl - _t0, 1),
                             "total": round(_time.monotonic() - _t0, 1)}},
    )
    db.commit()
    teaching.save_searches_soon(db)

    return JSONResponse({"ok": True, "poster_id": sp.id,
                         "round": teaching.state(db, t.project_id),
                         "replaced": len(live),
                         "unretired": was == "unusable",
                         "sent_to_painting": bool(gl.get("posters", 0)),
                         "live_listing_kept": bool(live_moved)})


# ── Revisions ────────────────────────────────────────────────────────────────

@router.post("/poster/{poster_id}/flag", dependencies=[TRAVEL_ONLY])
def flag_poster(
    poster_id: int,
    comment: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp or sp.deleted_at is not None:
        raise HTTPException(404, "Poster not found.")
    if sp.added_by:
        raise HTTPException(400, "This poster was added by admin — it cannot be flagged for worker revision.")

    # If there's already an active revision (open OR awaiting_approval), update it
    # back to 'open' with the new comment instead of stacking another row.
    existing = (
        db.query(Revision)
          .filter(
              Revision.saved_poster_id == sp.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .first()
    )
    # A flagged picture must not be painted while it waits for a fix, and
    # the worker must be able to swap it: if it is only QUEUED, it comes
    # back out (v265). One already being painted is left to finish.
    pull_back_pictures(db, [sp])
    teaching.forget(db, sp.id)      # sent back, so it is no longer a KEEP
    if existing:
        existing.comment       = comment.strip() or None
        existing.flagged_by    = admin.username
        existing.status        = "open"
        existing.submitted_at  = None
        existing.worker_note   = None
        existing.admin_verdict = None
        log_activity(db, user=admin, action="flagged", target_type="revision", target_id=existing.id,
                     details={"updated": True, "poster_id": sp.id})
        db.commit()
        return JSONResponse({"ok": True, "id": existing.id, "updated": True})

    mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if mt:
        mt.needs_revision = 1

    rev = Revision(
        saved_poster_id=sp.id,
        comment=comment.strip() or None,
        flagged_by=admin.username,
        status="open",
    )
    db.add(rev)
    db.flush()
    log_activity(db, user=admin, action="flagged", target_type="revision", target_id=rev.id,
                 details={"poster_id": sp.id, "filename": sp.filename})
    db.commit()
    return JSONResponse({"ok": True, "id": rev.id, "updated": False})


@router.post("/poster/{poster_id}/unflag", dependencies=[TRAVEL_ONLY])
def unflag_poster(
    poster_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Clear all flags from a single poster. Three cases to handle:

      1. Simple revision where saved_poster_id = sp.id  → delete it.
      2. Similar revision where saved_poster_id = sp.id (i.e. sp is the
         primary participant) → delete it. The whole comparison goes away
         since the primary is no longer flagged.
      3. Similar revision where sp.id is in `related_poster_ids` JSON but
         NOT the primary → remove sp from the list. If the list shrinks
         to <2 entries (a "similar pair" of one is meaningless), delete
         the whole revision.

    Without case 3, clicking CLEAR FLAG on a non-primary participant of a
    similar revision would leave the revision active, the master flagged,
    and the worker stuck (they could only clear by acting on the primary).
    """
    import json as _json
    sp = db.query(SavedPoster).filter_by(id=poster_id).first()
    if not sp:
        raise HTTPException(404, "Poster not found.")

    # Cases 1+2 — direct revisions on this poster.
    direct = (
        db.query(Revision)
          .filter(
              Revision.saved_poster_id == sp.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .all()
    )
    cleared = 0
    for r in direct:
        db.delete(r)
        cleared += 1

    # Case 3 — similar revisions where sp is in related_poster_ids but
    # not the primary. We have to scan all open similar revisions because
    # related_poster_ids is JSON-encoded text, not a relational column.
    sim_others = (
        db.query(Revision)
          .filter(
              Revision.status.in_(("open", "awaiting_approval")),
              Revision.revision_type == "similar",
              Revision.saved_poster_id != sp.id,  # primaries already handled above
          )
          .all()
    )
    for r in sim_others:
        try:
            related = _json.loads(r.related_poster_ids or "[]")
        except (TypeError, ValueError):
            related = []
        if sp.id not in related:
            continue
        new_related = [pid for pid in related if pid != sp.id]
        if len(new_related) < 2:
            # A similar revision needs ≥2 participants to make sense.
            db.delete(r)
        else:
            r.related_poster_ids = _json.dumps(new_related)
        cleared += 1

    # Recompute master.needs_revision: any active simple/similar revisions
    # tied to this master? Filter out soft-deleted posters from the JOIN
    # defensively (A3) — under normal flow their revisions would already
    # be resolved, but if anything ever wedged this prevents a stuck flag.
    mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if mt:
        # The shared definition (utils.live_flag_title_ids).
        from ..utils import live_flag_title_ids
        db.flush()
        mt.needs_revision = 1 if live_flag_title_ids(db, [mt.id]) else 0

    log_activity(db, user=admin, action="unflagged", target_type="saved_poster", target_id=sp.id,
                 details={"cleared": cleared})
    db.commit()
    return JSONResponse({"ok": True, "cleared": cleared})


# ── Mark posters as too similar (special revision type) ─────────────────────

@router.post("/posters/mark_similar", dependencies=[TRAVEL_ONLY])
def mark_similar(
    poster_ids: str = Form(...),       # comma-separated list
    comment: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin selects 2+ posters in the gallery and clicks "These are too similar".
    Creates ONE Revision of type='similar' linking all the selected posters.
    The worker sees them as a group and picks one to redo (REPLACE / DELETE).
    """
    import json as _json
    try:
        ids = [int(x) for x in poster_ids.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(400, "Bad poster_ids — must be a comma-separated list of integers.")
    ids = list(dict.fromkeys(ids))  # de-dup, preserve order
    if len(ids) < 2:
        raise HTTPException(400, "Pick at least two posters to mark as similar.")

    posters = (
        db.query(SavedPoster)
          .filter(SavedPoster.id.in_(ids), SavedPoster.deleted_at.is_(None))
          .all()
    )
    if len(posters) < 2:
        raise HTTPException(404, "Some selected posters no longer exist.")

    # Admin-added posters cannot be flagged for worker action.
    admin_added = [p for p in posters if p.added_by]
    if admin_added:
        names = ", ".join(p.filename for p in admin_added)
        raise HTTPException(400, f"Cannot include admin-added posters in similar marking: {names}")

    # All must belong to the same master title — comparing across titles is meaningless.
    master_ids = {p.master_title_id for p in posters}
    if len(master_ids) != 1:
        raise HTTPException(400, "All selected posters must belong to the same title.")
    # All must belong to the same user — the revision is for them to act on.
    user_ids = {p.user_id for p in posters}
    if len(user_ids) != 1:
        raise HTTPException(400, "All selected posters must belong to the same user.")

    # Use the first as the primary saved_poster_id; keep all in related_poster_ids
    # (including the primary, so the worker UI just iterates one list).
    primary = posters[0]
    rev = Revision(
        saved_poster_id    = primary.id,
        comment            = comment.strip() or "These two posters look too similar — pick one to replace.",
        flagged_by         = admin.username,
        status             = "open",
        revision_type      = "similar",
        related_poster_ids = _json.dumps([p.id for p in posters]),
    )
    db.add(rev)
    pull_back_pictures(db, posters)       # same reason as a single flag
    for p in posters:
        teaching.forget(db, p.id)

    # Mark the master as needing revision so it surfaces on the worker side.
    mt = db.query(MasterTitle).filter_by(id=primary.master_title_id).first()
    if mt:
        mt.needs_revision = 1

    db.flush()
    log_activity(
        db, user=admin, action="flagged_similar", target_type="revision", target_id=rev.id,
        details={"poster_ids": ids, "master_id": primary.master_title_id},
    )
    db.commit()
    return JSONResponse({"ok": True, "revision_id": rev.id})


# ── Approval / rejection of awaiting_approval revisions ─────────────────────

@router.post("/revisions/{revision_id}/approve", dependencies=[TRAVEL_ONLY])
def approve_revision(
    revision_id: int,
    verdict: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin confirms the worker's fix. Revision → resolved, flag clears from worker side."""
    rev = db.query(Revision).filter_by(id=revision_id).first()
    if not rev:
        raise HTTPException(404, "Revision not found.")
    if rev.status not in ("awaiting_approval", "open"):
        raise HTTPException(400, "Revision is not in a state that can be approved.")
    rev.status = "resolved"
    rev.resolved_by = admin.username
    rev.resolved_at = datetime.utcnow()
    rev.admin_verdict = verdict.strip() or None

    # Recompute needs_revision on the master
    sp = db.query(SavedPoster).filter_by(id=rev.saved_poster_id).first()
    if sp:
        # Approving a fix IS looking at the picture, so it carries the K
        # mark with it — the reviewed state on Worker Images agrees with
        # the decision just made here (owner's ask, 2026-09-23). Narrow on
        # purpose: only the picture this approval covered, only if it is
        # still alive, and never re-stamped (the first look keeps its date).
        if sp.deleted_at is None and sp.reviewed_at is None:
            sp.reviewed_at = datetime.utcnow()
        mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
        if mt:
            # The shared definition (utils.live_flag_title_ids); this
            # revision is already 'resolved' above, so it no longer counts.
            from ..utils import live_flag_title_ids
            db.flush()
            mt.needs_revision = 1 if live_flag_title_ids(db, [mt.id]) else 0

    log_activity(db, user=admin, action="approved", target_type="revision", target_id=rev.id,
                 details={"verdict": verdict.strip() or None})
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/revisions/{revision_id}/reject", dependencies=[TRAVEL_ONLY])
def reject_revision(
    revision_id: int,
    verdict: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Admin says 'no, redo it'. Revision → open with new comment for worker."""
    rev = db.query(Revision).filter_by(id=revision_id).first()
    if not rev:
        raise HTTPException(404, "Revision not found.")
    if rev.status != "awaiting_approval":
        raise HTTPException(400, "Revision is not awaiting approval.")
    rev.status = "open"
    rev.admin_verdict = verdict.strip() or None
    # The flag is open again, so its picture must not paint meanwhile.
    pull_back_pictures(db, [db.query(SavedPoster).filter_by(id=rev.saved_poster_id).first()])
    # Keep submitted_at so the worker side can detect this is a re-opened-after-rejection.
    # The combination (status=open AND admin_verdict set) is the "REJECTED" indicator.
    # Append the verdict to the comment so the worker sees it as the new instruction
    if verdict.strip():
        prefix = (rev.comment or "").strip()
        rev.comment = (prefix + "\n\n[admin]: " + verdict.strip()) if prefix else ("[admin]: " + verdict.strip())
    log_activity(db, user=admin, action="rejected", target_type="revision", target_id=rev.id,
                 details={"verdict": verdict.strip() or None})
    db.commit()
    return JSONResponse({"ok": True})


# ── Approval / rejection of complete_pending titles ────────────────────────

@router.post("/title/{master_id}/approve_complete", dependencies=[TRAVEL_ONLY])
def approve_complete(
    master_id: int,
    verdict: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin approves a complete_pending title. The title becomes 'complete'
    and every active revision on its posters (open or awaiting_approval)
    is resolved with the admin's verdict.

    This is the round-11 path when worker clicks DONE on a title that had
    flags or pending deletions. Replaces the round-9 force=1 bypass.
    """
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    if t.status != "complete_pending":
        raise HTTPException(400, f"Title is not pending — status is '{t.status}'.")

    # ── v15: Guard — cannot approve completion with zero live posters ──
    live_count = count_live_posters_for_master(db, t.id)
    if live_count == 0:
        raise HTTPException(
            400,
            "Cannot approve — this title has no live posters. "
            "Reject it back to the worker, or send it to Skipped."
        )

    now = datetime.utcnow()
    # Resolve ALL revisions on this title's posters (including deletes).
    revs = (
        db.query(Revision)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(
              SavedPoster.master_title_id == t.id,
              Revision.status.in_(("open", "awaiting_approval")),
          )
          .all()
    )
    resolved_ids = []
    resolved_sp_ids = set()
    suffix = (": " + verdict.strip()) if verdict.strip() else ""
    for r in revs:
        r.status = "resolved"
        r.resolved_by = admin.username
        r.resolved_at = now
        r.admin_verdict = "approved via title completion" + suffix
        resolved_ids.append(r.id)
        resolved_sp_ids.add(r.saved_poster_id)

    # A replacement you had not seen was on this card ("NEW PICTURE"), so
    # approving is looking at it: it counts as seen from now on.
    for _cp in pictures_awaiting_your_look(db, t.id):
        _cp.reviewed_at = now

    # Approving the completion IS looking at these pictures, so they carry
    # the K mark too (owner's ask, 2026-09-23). Narrow on purpose: only the
    # pictures whose flags this approval just resolved — not everything the
    # title holds — only live ones, and a mark already made keeps its date.
    if resolved_sp_ids:
        for _sp in (db.query(SavedPoster)
                      .filter(SavedPoster.id.in_(resolved_sp_ids),
                              SavedPoster.deleted_at.is_(None),
                              SavedPoster.reviewed_at.is_(None))
                      .all()):
            _sp.reviewed_at = now

    t.status = "complete"
    t.completed_at = now
    t.needs_revision = 0
    t.admin_note = None
    # Free the claiming user's lock if it pointed here (defensive — the
    # worker route already cleared it on submit, but a re-submission path
    # could leave one stale).
    if t.claimed_by_id:
        u = db.query(User).filter_by(id=t.claimed_by_id).first()
        if u and u.locked_master_id == t.id:
            u.locked_master_id = None

    log_activity(
        db, user=admin, action="approved_completion",
        target_type="master_title", target_id=t.id,
        details={"verdict": verdict.strip() or None,
                 "resolved_revisions": resolved_ids},
    )
    db.commit()
    return JSONResponse({"ok": True, "resolved": len(resolved_ids)})


@router.post("/title/{master_id}/reject_complete", dependencies=[TRAVEL_ONLY])
def reject_complete(
    master_id: int,
    verdict: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin rejects a complete_pending title. The title goes back to
    'in_progress', all its awaiting_approval revisions revert to 'open'
    with the admin's verdict pinned (so worker sees what's wrong), and
    the admin's verdict is also pinned as an admin_note on the master
    title so the worker sees a top-level summary.

    A rejection requires a verdict — otherwise the worker has no idea
    what to do differently.
    """
    verdict = (verdict or "").strip()
    if not verdict:
        raise HTTPException(400, "A verdict / note is required when rejecting.")
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    if t.status != "complete_pending":
        raise HTTPException(400, f"Title is not pending — status is '{t.status}'.")

    now = datetime.utcnow()
    revs = (
        db.query(Revision)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(
              SavedPoster.master_title_id == t.id,
              Revision.status == "awaiting_approval",
          )
          .all()
    )
    reopened_ids = []
    for r in revs:
        r.status = "open"
        r.admin_verdict = verdict  # pin on the revision so worker sees per-flag context
        r.submitted_at = None
        # Keep worker_action set — it tells the worker what they did
        # previously (so the rejection card can say "your deletion was
        # rejected" or "your replacement was rejected").
        reopened_ids.append(r.id)

    t.status = "in_progress"
    t.completed_at = None
    t.admin_note = verdict
    # You have looked at this title: whatever the worker saves next must
    # come back to you (utils.pictures_awaiting_your_look, mark (d)).
    t.completion_rejected_at = datetime.utcnow()
    # The shared definition (utils.live_flag_title_ids): the reopened flags
    # are now 'open', so the title reads flagged exactly when one of them
    # sits on a picture that still exists.
    from ..utils import live_flag_title_ids
    db.flush()
    t.needs_revision = 1 if live_flag_title_ids(db, [t.id]) else 0
    # Re-lock the title to the worker so they can pick up where they were.
    if t.claimed_by_id:
        u = db.query(User).filter_by(id=t.claimed_by_id).first()
        if u and not u.locked_master_id:
            u.locked_master_id = t.id

    log_activity(
        db, user=admin, action="rejected_completion",
        target_type="master_title", target_id=t.id,
        details={"verdict": verdict, "reopened_revisions": reopened_ids},
    )
    db.commit()
    return JSONResponse({"ok": True, "reopened": len(reopened_ids)})


# ── Skip-revise: admin sends a skipped title back to the worker with a note ──

@router.post("/title/{master_id}/skip_revise", dependencies=[TRAVEL_ONLY])
def skip_revise(
    master_id: int,
    note: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin reviews a skipped title and tells the worker to take another look.
    Resets the title to in_progress (still claimed by original worker if they're
    still around; otherwise pending) and stores the admin's note for display.
    """
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    if not t:
        raise HTTPException(404, "Title not found.")
    if t.status != "skipped":
        raise HTTPException(400, "Title is not skipped.")
    note = note.strip()
    if not note:
        raise HTTPException(400, "A note is required when sending a skipped title back.")

    # Preserve the skip_reason for the worker's reference; just add admin_note.
    t.admin_note = note
    if t.claimed_by_id is not None:
        # Original claimer is still around — bounce back to in_progress for them
        t.status = "in_progress"
    else:
        # Was unclaimed — push back to pending so anyone can pick it up
        t.status = "pending"
    log_activity(
        db, user=admin, action="skip_revised", target_type="master_title", target_id=t.id,
        details={"note": note, "previous_skip_reason": t.skip_reason or ""},
    )
    db.commit()
    return JSONResponse({"ok": True})


# `POST /title/{id}/clear_admin_note` was removed on 2026-08-24. It had no
# button, no form and no fetch anywhere on the site — it could only ever have
# been called by hand. An endpoint with zero callers is not a spare part; it
# is something a future session has to read and reason about before deciding
# it does nothing. The note is still cleared wherever it is actually edited.


def _changes_waiting_sets(db: Session, proj):
    """
    THE one definition of "waiting on you" on Changes Requested.

    Returns three ID lists — titles pending completion, titles with a
    standalone fix awaiting approval, and unacknowledged deletion records.
    The sidebar badge sums their lengths and the page builds its cards
    FROM these very sets, so the number in the sidebar and the cards on
    the page can never disagree — which they did until 2026-09-23: the
    badge counted single fixes only, completions and deletions counted
    nowhere, and the owner sat wondering what the worker had skipped.
    """
    completion_ids = [i for (i,) in
                      scope_titles(db.query(MasterTitle.id), proj)
                      .filter(MasterTitle.status == "complete_pending").all()]

    fix_title_ids = [i for (i,) in
                     scope_titles(
                         db.query(MasterTitle.id)
                           .join(SavedPoster,
                                 SavedPoster.master_title_id == MasterTitle.id)
                           .join(Revision,
                                 Revision.saved_poster_id == SavedPoster.id)
                           .filter(Revision.status == "awaiting_approval"),
                         proj).distinct().all()
                     if i not in set(completion_ids)]

    deletion_rev_ids = [i for (i,) in
                        scope_titles(
                            db.query(Revision.id)
                              .join(SavedPoster,
                                    Revision.saved_poster_id == SavedPoster.id)
                              .join(MasterTitle,
                                    SavedPoster.master_title_id == MasterTitle.id)
                              .filter(
                                  Revision.status == "resolved",
                                  Revision.admin_acked_at.is_(None),
                                  Revision.admin_verdict.like(
                                      DELETION_VERDICT_PREFIX + "%")),
                            proj).all()]
    return completion_ids, fix_title_ids, deletion_rev_ids


@router.get("/revisions", response_class=HTMLResponse)
def revisions_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin's central place to handle worker pushback.

    Round-11 layout (top → bottom):

      1. PENDING COMPLETIONS — titles in 'complete_pending'. Worker
         clicked DONE while there were changes; admin must approve the
         whole title at once. Each card shows the title's diff (all
         awaiting_approval revisions inline) so admin sees what changed.

      2. AWAITING YOUR APPROVAL — revisions in 'awaiting_approval' whose
         title is NOT in 'complete_pending' (deduped). These are
         standalone "worker fixed the flag but didn't try to complete
         the title yet" cases.

      3. OPEN — WAITING ON USER — revisions in 'open'. Admin flagged,
         worker hasn't acted. Unchanged from before.

      4. RECENT DELETIONS — the record of every flagged image a worker
         deleted. Since round 12 (2026-09-13) a delete closes its flags
         itself and files the record here, where ACKNOWLEDGE clears it
         and SEND BACK reopens the matter with a note. This panel is the
         protection: the admin always SEES that a flag was answered by
         deletion — without being asked to "approve" a file that was
         already gone, which round 11 did and which was a keystroke, not
         a decision.

      5. RESOLVED — history.
    """
    away = workers_page_elsewhere(request, admin, db)   # quotes: no workers
    if away is not None:
        return away
    # Every section on this page is scoped to the project the admin is inside.
    # Revisions hang off posters, and posters hang off titles, so the join to
    # MasterTitle is what carries the project — which is why each query below
    # joins it even where the section doesn't display title fields.
    proj = current_project(request, admin, db)

    # The page is TWO bands since 2026-09-23 (owner's ask): everything a
    # button of HIS can finish — completions, replaced pictures, deletions
    # to review — in one "waiting on you" list, and the untouched flags in
    # a "waiting on the worker" list below it. The ID sets come from the
    # SAME helper the sidebar badge counts, so the two cannot disagree.
    completion_ids, fix_title_ids, deletion_rev_ids = \
        _changes_waiting_sets(db, proj)

    # ── Pending completions: titles in complete_pending ─────────────────────
    pending_titles = (
        db.query(MasterTitle)
          .filter(MasterTitle.id.in_(completion_ids))
          .order_by(MasterTitle.updated_at.desc().nullslast())
          .all()
    ) if completion_ids else []
    pending_complete_blocks = []
    for t in pending_titles:
        # All active revisions on this title's posters (open or awaiting).
        revs_for_title = (
            db.query(Revision, SavedPoster)
              .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
              .filter(
                  SavedPoster.master_title_id == t.id,
                  Revision.status.in_(("open", "awaiting_approval")),
              )
              .order_by(Revision.created_at.asc())
              .all()
        )
        # WHAT THE TITLE HOLDS RIGHT NOW — the live images, thumbnails and
        # all, so approving never means going to Worker Images to cross-
        # check what the worker actually left behind (owner's ask,
        # 2026-09-13). This REPLACED a per-title activity-log query that
        # the template never rendered: fifty rows fetched per card, shown
        # nowhere — dead weight since the page was built.
        current_posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.master_title_id == t.id,
                      SavedPoster.deleted_at.is_(None))
              .order_by(SavedPoster.id.asc())
              .all()
        )
        # "THE TITLE NOW HOLDS" earns its place only when it says something
        # the card has not already shown: a picture that DIFFERS from the
        # changed ones above, or the honest "nothing left". In travel a
        # replacement usually IS the one live picture, so the strip was a
        # copy of the image two centimetres above it (owner, 2026-09-23).
        shown_ids = {sp.id for _rev, sp in revs_for_title}
        # Replacements you have not seen — the reason a title with no open
        # flag can be here at all (utils.pictures_awaiting_your_look). Shown
        # in their own section with the reason, not buried in "also holds".
        new_pics = [cp for cp in pictures_awaiting_your_look(db, t.id)
                    if cp.id not in shown_ids]
        new_ids = {cp.id for cp in new_pics}
        current_extra = [cp for cp in current_posters
                         if cp.id not in shown_ids and cp.id not in new_ids]
        pending_complete_blocks.append({
            "title": t,
            "revisions": revs_for_title,
            "current": current_posters,
            "new_pics": new_pics,
            "current_extra": current_extra,
            "show_holds": bool(current_extra) or not current_posters,
        })

    # ── Awaiting approval (standalone — NOT inside a pending completion) ────
    awaiting_rows = (scope_titles((
        db.query(Revision, SavedPoster, MasterTitle)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(Revision.status == "awaiting_approval",
                  MasterTitle.id.in_(fix_title_ids))
          .order_by(Revision.submitted_at.desc().nullslast())
    ), proj).all()) if fix_title_ids else []

    # ── Open (waiting on user) ──────────────────────────────────────────────
    open_rows = scope_titles((
        db.query(Revision, SavedPoster, MasterTitle)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(Revision.status == "open")
    ), proj).order_by(Revision.created_at.desc()).all()

    # ── Recent deletions — the record of flagged images workers deleted ──
    # Since round 12 (2026-09-13) worker deletes of flagged posters resolve
    # themselves with this exact verdict prefix, so this page is the ONE
    # place every such deletion surfaces. The rows come from the same ID
    # set the badge counts.
    deletion_rows = (
        db.query(Revision, SavedPoster, MasterTitle)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(Revision.id.in_(deletion_rev_ids))
          .order_by(Revision.resolved_at.desc()).all()
    ) if deletion_rev_ids else []

    # What each deleted-image title holds NOW, so "did they re-do it?" is
    # answered on the card instead of on the Worker Images page. A plain
    # dict keyed by title id; a title with nothing live shows the honest
    # "nothing yet" line in the template.
    deletion_current: dict[int, list] = {}
    for _rev, _sp, _mt in deletion_rows:
        if _mt.id not in deletion_current:
            deletion_current[_mt.id] = (
                db.query(SavedPoster)
                  .filter(SavedPoster.master_title_id == _mt.id,
                          SavedPoster.deleted_at.is_(None))
                  .order_by(SavedPoster.id.asc())
                  .all()
            )

    # ── Resolved history ────────────────────────────────────────────────────
    resolved_rows = scope_titles((
        db.query(Revision, SavedPoster, MasterTitle)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(Revision.status == "resolved")
    ), proj).order_by(Revision.resolved_at.desc()).limit(50).all()

    # ── Which pictures on this page have LOST their file on disk? ──────────
    # The database can say a picture exists while the workspace no longer
    # holds it (Atlanta, found 2026-09-18: the file vanished outside the app
    # sometime on the 15th). A card then shows a broken thumbnail neither
    # side can act on: the worker has nothing to fix, so he submits as-is;
    # the admin sees nothing, so he rejects — and that loop ran for three
    # days across four submissions. Naming the state on the card, with the
    # one action that ends it, is the fix. Diagnostics already detects this,
    # but on a screen nobody is standing on when they hit it.
    # Cost: one file-exists question per picture shown; the page renders a
    # few dozen at most.
    missing_ids: set[int] = set()

    def _note_missing(sp) -> None:
        if sp is None or sp.deleted_at is not None:
            return
        try:
            if not saved_poster_path(sp).is_file():
                missing_ids.add(sp.id)
        except Exception:
            missing_ids.add(sp.id)      # an unreadable path is as good as gone

    for _blk in pending_complete_blocks:
        for _rev, _sp in _blk["revisions"]:
            _note_missing(_sp)
        for _sp in _blk["current"]:
            _note_missing(_sp)
    for _rev, _sp, _mt in awaiting_rows:
        _note_missing(_sp)
    for _rev, _sp, _mt in open_rows:
        _note_missing(_sp)

    # ── What the shared zoom needs, per picture on this page ───────────────
    # Clicking any thumbnail here opens the same zoom Worker Images has
    # (owner's ask, 2026-09-23) instead of a bare file in a new tab. The
    # payload is built by the SAME two helpers the browse API uses, so the
    # two screens describe a picture identically. Pictures whose file is
    # missing are left out — their card already explains the state and
    # offers the one exit.
    zoom_items: dict[int, dict] = {}
    _zoom_masters: dict[int, dict] = {}

    def _zoom_add(sp, mt, rev) -> None:
        if sp is None or mt is None:
            return
        if sp.id in zoom_items or sp.id in missing_ids or sp.deleted_at is not None:
            return
        if mt.id not in _zoom_masters:
            _zoom_masters[mt.id] = _zoom_master_payload(db, mt, proj)
        zoom_items[sp.id] = {"master": _zoom_masters[mt.id],
                             "poster": _zoom_poster_payload(sp, rev)}

    for _blk in pending_complete_blocks:
        _t = _blk["title"]
        _active_rev_by_sp = {_sp.id: _rev for _rev, _sp in _blk["revisions"]}
        for _rev, _sp in _blk["revisions"]:
            _zoom_add(_sp, _t, _rev)
        for _sp in _blk["current"]:
            _zoom_add(_sp, _t, _active_rev_by_sp.get(_sp.id))
    for _rev, _sp, _mt in awaiting_rows:
        _zoom_add(_sp, _mt, _rev)
    for _rev, _sp, _mt in open_rows:
        _zoom_add(_sp, _mt, _rev)
    for _rev, _sp, _mt in deletion_rows:
        for _cp in deletion_current.get(_mt.id, []):
            _zoom_add(_cp, _mt, None)

    # ── ONE list for the WAITING ON YOU band, newest first ─────────────────
    # Each entry is a card the admin's own buttons can finish. The card
    # KIND keeps the exact story (a whole completion, one replaced picture,
    # a deletion to review); the band is what says "this is yours to do".
    _floor = datetime(1970, 1, 1)
    waiting: list[dict] = []
    for blk in pending_complete_blocks:
        waiting.append({"kind": "completion", "blk": blk,
                        "ts": blk["title"].updated_at or _floor})
    for rev, sp, mt in awaiting_rows:
        waiting.append({"kind": "fix", "rev": rev, "sp": sp, "mt": mt,
                        "ts": rev.submitted_at or rev.created_at or _floor})
    for rev, sp, mt in deletion_rows:
        waiting.append({"kind": "deletion", "rev": rev, "sp": sp, "mt": mt,
                        "ts": rev.resolved_at or _floor})
    waiting.sort(key=lambda e: e["ts"], reverse=True)

    return templates.TemplateResponse(
        request,
        "admin_revisions.html",
        {"user": admin, "admin": admin,
            "waiting": waiting,
            "open_rows": open_rows,
            "missing_ids": missing_ids,
            "deletion_current": deletion_current,
            "resolved_rows": resolved_rows,
            "zoom_items": zoom_items,
            "active_tab": "revisions",
        },
    )


# ── Skipped-title review ────────────────────────────────────────────────────

@router.get("/skipped", response_class=HTMLResponse)
def skipped_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    away = workers_page_elsewhere(request, admin, db)   # quotes: no workers
    if away is not None:
        return away
    rows = (
        scope_titles(db.query(MasterTitle), current_project(request, admin, db))
          .filter(MasterTitle.status == "skipped")
          .order_by(MasterTitle.completed_at.desc().nullslast(), MasterTitle.updated_at.desc())
          .limit(500)
          .all()
    )

    # Read and unread, split by the SAME database condition the WAITING ON
    # YOU count uses — one spelling of the rule, so the page and the card
    # can never disagree about which rows are waiting.
    waiting_ids = {tid for (tid,) in
                   (scope_titles(db.query(MasterTitle.id),
                                 current_project(request, admin, db))
                    .filter(MasterTitle.status == "skipped",
                            _skip_is_unread()).all())}
    waiting = [t for t in rows if t.id in waiting_ids]
    acked = [t for t in rows if t.id not in waiting_ids]

    return templates.TemplateResponse(
        request,
        "admin_skipped.html",
        {"user": admin, "admin": admin, "titles": waiting, "acked": acked,
         "active_tab": "skipped"},
    )


@router.post("/skipped/{master_id}/ack", dependencies=[TRAVEL_ONLY])
def ack_skip(
    master_id: int,
    request: Request,
    undo: int = Form(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    "I have read this skip, leave it skipped" — or take that back.

    Stores WHICH skip was read (a timestamp compared against skipped_at),
    never a hide-for-ever flag: if a worker skips the same title again
    later, the row returns to WAITING ON YOU on its own. Same design as the
    listing check's acknowledgement, for the same reason — a silence that
    outlives the thing it silenced is how a real problem hides.
    """
    t = (scope_titles(db.query(MasterTitle), current_project(request, admin, db))
         .filter(MasterTitle.id == master_id).first())
    if not t:
        raise HTTPException(404, "Title not found in this project.")
    if t.status != "skipped":
        raise HTTPException(400, "This title is not skipped any more.")
    t.skip_acked_at = None if undo else datetime.utcnow()
    log_activity(db, user=admin, action="ack_skip", target_type="master_title",
                 target_id=t.id, details={"undo": bool(undo)})
    db.commit()
    return JSONResponse({"ok": True})


# ── Deletion review (worker deleted a flagged poster) ───────────────────────

@router.post("/deletions/{revision_id}/acknowledge", dependencies=[TRAVEL_ONLY])
def acknowledge_deletion(
    revision_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Mark this auto-resolved-via-deletion revision as 'seen' by admin.
    It disappears from the Recent Deletions panel.
    """
    rev = db.query(Revision).filter_by(id=revision_id).first()
    if not rev:
        raise HTTPException(404, "Revision not found.")
    if rev.status != "resolved":
        raise HTTPException(400, "Revision is not resolved.")
    rev.admin_acked_at = datetime.utcnow()
    # The card showed what the title holds NOW ("now holds" strip), so a
    # replacement already saved was in front of you when you acknowledged:
    # it counts as seen, and the worker's DONE will not ask you again. A
    # replacement saved LATER is still unseen and will (see
    # utils.pictures_awaiting_your_look).
    _sp = db.query(SavedPoster).filter_by(id=rev.saved_poster_id).first()
    seen_now = []
    if _sp is not None:
        for cp in pictures_awaiting_your_look(db, _sp.master_title_id):
            cp.reviewed_at = datetime.utcnow()
            seen_now.append(cp.id)
    log_activity(db, user=admin, action="ack_deletion", target_type="revision", target_id=rev.id,
                 details={"marked_seen": seen_now} if seen_now else None)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/deletions/{revision_id}/escalate", dependencies=[TRAVEL_ONLY])
def escalate_deletion(
    revision_id: int,
    note: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin saw the deletion and disagrees. Sends the title back to the worker
    with a note (worker sees it as the admin-note banner on the active title).
    If the title was already 'complete', it's reverted to 'in_progress' so the
    worker actually sees it as something requiring action.
    """
    note = (note or "").strip()
    if not note:
        raise HTTPException(400, "A note is required when sending a deletion back.")
    rev = db.query(Revision).filter_by(id=revision_id).first()
    if not rev:
        raise HTTPException(404, "Revision not found.")
    sp = db.query(SavedPoster).filter_by(id=rev.saved_poster_id).first()
    if not sp:
        raise HTTPException(404, "Underlying poster row missing.")
    mt = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if not mt:
        raise HTTPException(404, "Underlying title row missing.")
    mt.admin_note = note
    # Deliberately does NOT set needs_revision. That marker means "a LIVE
    # flag exists on a picture that still exists" (utils.live_flag_title_ids)
    # and the picture here is deleted, so setting it made a red FLAG no
    # worker action could clear, and Diagnostics reported it stale. The
    # admin note is what carries this message to the worker.
    if mt.status == "complete":
        mt.status = "in_progress"
        mt.completed_at = None
    rev.admin_acked_at = datetime.utcnow()
    log_activity(
        db, user=admin, action="escalate_deletion", target_type="master_title", target_id=mt.id,
        details={"revision_id": rev.id, "deleted_filename": sp.filename, "note": note},
    )
    db.commit()
    return JSONResponse({"ok": True})


# ── Backups + restore ───────────────────────────────────────────────────────

@router.get("/backups", response_class=HTMLResponse)
def backups_page(
    request: Request,
    admin: User = Depends(require_admin),
):
    from ..backups import list_backups
    return templates.TemplateResponse(
        request,
        "admin_backups.html",
        {"user": admin, "admin": admin, "backups": list_backups(),
         "active_tab": "backups"},
    )


@router.post("/backups/snapshot")
def create_snapshot(
    name: str = Form(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..backups import manual_snapshot
    try:
        path = manual_snapshot(name)
    except Exception as e:
        raise HTTPException(500, f"Snapshot failed: {e}")
    log_activity(db, user=admin, action="snapshot_created", target_type="backup",
                 details={"filename": path.name, "name": name})
    db.commit()
    return JSONResponse({"ok": True, "filename": path.name})


@router.post("/backups/restore")
def restore_from_backup(
    filename: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Replace the live DB with a backup file. Disposes the SQLAlchemy engine
    pool so the next request opens against the restored file.
    """
    from ..backups import restore_backup
    from ..db import engine
    # Log first while the old DB is still live.
    log_activity(db, user=admin, action="restore_started", target_type="backup",
                 details={"filename": filename})
    db.commit()
    db.close()

    # Dispose the engine pool so SQLite handles release the file.
    engine.dispose()

    try:
        safety = restore_backup(filename)
    except FileNotFoundError:
        raise HTTPException(404, "Backup not found.")
    except PermissionError:
        raise HTTPException(403, "Bad backup path.")
    except Exception as e:
        raise HTTPException(500, f"Restore failed: {e}")

    return JSONResponse({"ok": True, "safety_snapshot": safety.name if safety else None})


@router.post("/backups/delete")
def delete_backup_route(
    filename: str = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..backups import delete_backup
    try:
        ok = delete_backup(filename)
    except PermissionError:
        raise HTTPException(403, "Bad backup path.")
    if not ok:
        raise HTTPException(404, "Backup not found.")
    log_activity(db, user=admin, action="backup_deleted", target_type="backup",
                 details={"filename": filename})
    db.commit()
    return JSONResponse({"ok": True})


# ── Audit log ────────────────────────────────────────────────────────────────

@router.get("/audit", response_class=HTMLResponse)
def audit_page(request: Request, admin: User = Depends(require_admin)):
    return templates.TemplateResponse(
        request,
        "admin_audit.html",
        {"user": admin, "admin": admin, "active_tab": "audit"},
    )


@router.get("/api/audit")
def api_audit(
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=10, le=500),
    user: str = Query(""),
    action: str = Query(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    q = db.query(ActivityLog)
    if user.strip():
        q = q.filter(ActivityLog.username == user.strip())
    if action.strip():
        q = q.filter(ActivityLog.action == action.strip())
    total = q.count()
    rows = (
        q.order_by(ActivityLog.created_at.desc())
         .offset((page - 1) * page_size)
         .limit(page_size)
         .all()
    )
    return JSONResponse({
        "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size,
        "items": [
            {
                "id": r.id,
                "username": r.username, "action": r.action,
                "target_type": r.target_type, "target_id": r.target_id,
                "details": (json.loads(r.details) if r.details else None),
                "created_at": fmt_local(r.created_at, "%Y-%m-%d %H:%M:%S"),
            }
            for r in rows
        ],
    })


# ── Filesystem tree ─────────────────────────────────────────────────────────

@router.get("/api/tree")
def filesystem_tree(admin: User = Depends(require_admin)):
    out = []
    for username in list_users_with_workspaces():
        user_node = {"name": username, "children": []}
        for d in list_date_folders(username):
            d_path = WORKSPACE_DIR / username / d
            d_node = {"name": d, "children": []}
            for tf in sorted([p for p in d_path.iterdir() if p.is_dir()], key=lambda p: p.name):
                from ..utils import list_images_in
                imgs = list_images_in(tf)
                d_node["children"].append({"name": tf.name, "count": len(imgs)})
            user_node["children"].append(d_node)
        out.append(user_node)
    return JSONResponse({"workers": out})


# ── Zip a date folder ───────────────────────────────────────────────────────

ZIP_JOBS: dict[str, dict] = {}
ZIP_LOCK = threading.Lock()


def _zip_worker(job_id: str, sources: list[tuple[str, Path]], zip_path: Path):
    """
    Build a zip from one or more (date_label, src_dir) pairs.
    Files are written into per-date subfolders: `2026-05-15/title/file.jpg`.
    """
    try:
        all_files: list[tuple[Path, str]] = []  # (abs_path, arcname)
        for date_label, src in sources:
            for root, _dirs, files in os.walk(src):
                for f in files:
                    fp = Path(root) / f
                    # arcname = date/title/file.jpg
                    rel = fp.relative_to(src)
                    arcname = f"{date_label}/{rel}"
                    all_files.append((fp, arcname))
        total = max(len(all_files), 1)
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for i, (fp, arcname) in enumerate(all_files):
                zf.write(fp, arcname)
                with ZIP_LOCK:
                    ZIP_JOBS[job_id].update(done=i + 1, total=total)
        with ZIP_LOCK:
            ZIP_JOBS[job_id].update(state="done", path=str(zip_path), error="")
    except Exception as e:
        with ZIP_LOCK:
            ZIP_JOBS[job_id].update(state="error", error=str(e))


@router.post("/zip/start")
def zip_start(
    worker: str = Form(...),
    dates: str = Form(""),
    date: str = Form(""),
    admin: User = Depends(require_admin),
):
    """
    Start a background zip job for one or more dates.

    Accepts `dates` as a comma-separated string (e.g. "2026-05-15,2026-05-16").
    Also accepts legacy `date` (single value) for backwards compatibility.
    Files are written into per-date subfolders inside the zip.
    """
    # Merge both params: JS now sends `dates`, but keep `date` for any old callers.
    raw = dates or date or ""
    date_list = [d.strip() for d in raw.split(",") if d.strip()]
    if not date_list:
        raise HTTPException(400, "No dates specified.")

    sources: list[tuple[str, Path]] = []
    for d in date_list:
        src = (WORKSPACE_DIR / worker / d).resolve()
        if not safe_under_workspace(src) or not src.is_dir():
            continue  # skip missing folders silently
        sources.append((d, src))
    if not sources:
        raise HTTPException(404, "No matching date folders found on disk.")

    zip_dir = WORKSPACE_DIR / "_zips"
    zip_dir.mkdir(exist_ok=True)
    ts = datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    if len(sources) == 1:
        zip_name = f"{worker}_{date_list[0]}_{ts}.zip"
    else:
        zip_name = f"{worker}_{date_list[0]}_to_{date_list[-1]}_{ts}.zip"
    zip_path = zip_dir / zip_name

    job_id = f"{worker}-zip-{ts}"
    with ZIP_LOCK:
        ZIP_JOBS[job_id] = {
            "state": "running", "done": 0, "total": 0,
            "path": "", "error": "", "name": zip_name,
        }
    threading.Thread(target=_zip_worker, args=(job_id, sources, zip_path), daemon=True).start()
    return JSONResponse({"ok": True, "job_id": job_id, "name": zip_name})


@router.get("/zip/status/{job_id}")
def zip_status(job_id: str, admin: User = Depends(require_admin)):
    with ZIP_LOCK:
        job = ZIP_JOBS.get(job_id)
    if not job:
        raise HTTPException(404, "Unknown job.")
    return JSONResponse(job)


@router.get("/zip/download/{job_id}")
def zip_download(job_id: str, admin: User = Depends(require_admin)):
    with ZIP_LOCK:
        job = ZIP_JOBS.get(job_id)
    if not job or job.get("state") != "done":
        raise HTTPException(404, "Zip not ready.")
    p = Path(job["path"])
    if not p.is_file():
        raise HTTPException(404, "Zip file missing.")
    return FileResponse(p, filename=p.name, media_type="application/zip")


# ═══════════════════════════════════════════════════════════════════════════
# Payments
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/payments", response_class=HTMLResponse)
def payments_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin payments page. Shows:
      - Settings (rate KES, week start day) — editable.
      - Worker-by-worker counters for today and current week.
      - History of past PaymentRuns, with per-run "push to worker" toggle.
    """
    from ..payments import get_rate_kes, get_week_start_day, all_runs

    workers = (
        db.query(User)
          .filter(User.role == "worker", User.is_active == 1, User.is_deleted == 0)
          .order_by(User.username.asc())
          .all()
    )
    rate = get_rate_kes(db)
    week_start = get_week_start_day(db)
    runs = all_runs(db, limit=200)
    # The oldest save day anywhere — where EVERYTHING BEFORE THIS WEEK
    # starts, so a picture from three weeks ago is inside the range without
    # typing a date (owner, 2026-09-28: he pays on Mondays for everything
    # before the current week). Already-paid pictures are left out by the
    # preview itself, so starting this early never pays anything twice.
    earliest_save = (db.query(func.min(SavedPoster.original_save_date)).scalar()
                     or local_today())

    return templates.TemplateResponse(
        request, "admin_payments.html",
        {
            "user": admin, "admin": admin,
            "active_tab": "payments",
            "workers": workers,
            "rate_kes": rate,
            "week_start_day": week_start,
            "runs": runs,
            "today": local_today(),
            "earliest_save": earliest_save,
        },
    )


@router.post("/payments/settings")
def payments_settings(
    rate_kes: str = Form(...),
    week_start_day: int = Form(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Save the per-poster rate (KES) + week start day (0=Mon..6=Sun)."""
    from ..payments import set_setting, parse_decimal
    from ..pipeline import set_setting as pipeline_set_setting
    try:
        rate_dec = parse_decimal(rate_kes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if rate_dec < 0:
        raise HTTPException(400, "Rate must be non-negative.")
    if not (0 <= week_start_day <= 6):
        raise HTTPException(400, "week_start_day must be 0..6.")
    # The rate lives in the pipeline cascade (payments.get_rate_kes reads
    # pipeline.pay_rate_kes), so it is written there. Writing the bare key
    # is what made SAVE look like it did nothing (2026-10-11).
    pipeline_set_setting(db, "pay_rate_kes", str(rate_dec), by=admin.username)
    set_setting(db, "week_start_day", str(week_start_day), by=admin.username)
    log_activity(db, user=admin, action="payments_settings", target_type="settings",
                 details={"rate_kes": str(rate_dec), "week_start_day": week_start_day})
    db.commit()
    return RedirectResponse("/admin/payments", status_code=302)


@router.get("/api/payments/preview")
def payments_preview(
    worker_id: int = Query(...),
    start: str = Query(...),     # YYYY-MM-DD
    end:   str = Query(...),     # YYYY-MM-DD
    pay_ahead: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Preview eligible posters and total for a worker over [start, end].
    With pay_ahead=1, what a PAY AHEAD would cover instead: the pictures
    still waiting on a check join in (`not_checked_count` says how many).
    Used by the JS to compute the totals as admin picks dates.

    Also returns `unpaid_dates_before` — a list of {"date", "count"} for
    PAST days where this worker has eligible-but-unpaid posters. The UI
    surfaces these as a "you forgot these days" indicator so admin doesn't
    accidentally skip past-day backlog (P1).
    """
    from ..payments import (
        eligible_poster_ids, get_rate_kes, parse_decimal,
        unpaid_dates_before, local_today, advance_shortfall,
        saved_later_by_day,
    )
    try:
        start_d = date.fromisoformat(start)
        end_d   = date.fromisoformat(end)
    except ValueError:
        raise HTTPException(400, "Bad date.")
    if end_d < start_d:
        raise HTTPException(400, "End is before start.")
    ids = eligible_poster_ids(db, worker_id=worker_id, start=start_d, end=end_d)
    not_checked = 0
    if pay_ahead:
        from ..payments import advance_poster_ids
        ahead = advance_poster_ids(db, worker_id=worker_id, start=start_d, end=end_d)
        not_checked = len(set(ahead) - set(ids))
        ids = ahead
    rate = get_rate_kes(db)
    rate_dec = parse_decimal(rate)
    total = rate_dec * len(ids)
    # Per-day breakdown (saved-on dates) so admin can see distribution.
    by_day: dict[str, int] = {}
    if ids:
        rows = db.query(SavedPoster.id, SavedPoster.original_save_date).filter(SavedPoster.id.in_(ids)).all()
        for _id, d in rows:
            by_day[d.isoformat()] = by_day.get(d.isoformat(), 0) + 1

    # Unpaid-but-eligible from past days that aren't in the current preview range.
    today = local_today()
    unpaid_before = unpaid_dates_before(db, worker_id=worker_id, today=today)
    # Filter out days already inside [start_d, end_d] — those are visible
    # in `by_day` already; we want days OUTSIDE the picker's current view.
    unpaid_outside = [
        u for u in unpaid_before
        if not (start_d.isoformat() <= u["date"] <= end_d.isoformat())
    ]

    return JSONResponse({
        "ok": True,
        "worker_id":    worker_id,
        "start":        start_d.isoformat(),
        "end":          end_d.isoformat(),
        "poster_count": len(ids),
        "rate_kes":     str(rate_dec),
        "computed_total_kes": str(total),
        "by_day":       by_day,
        "poster_ids":   ids,
        "unpaid_before_outside_range": unpaid_outside,
        "pay_ahead":    bool(pay_ahead),
        "not_checked_count": not_checked,
        # Pictures saved on a later day than their title's day, by that
        # title's day — the "(1 saved later, on 13 Oct)" note.
        "saved_later_by_day": saved_later_by_day(db, ids),
        # Paid-ahead pictures later removed without pay — offered as a
        # deduction (or a waiver) in the MARK PAID box.
        "advance_shortfall": advance_shortfall(db, worker_id),
    })


@router.post("/payments/mark_paid")
def payments_mark_paid(
    worker_id: int = Form(...),
    start: str = Form(...),
    end:   str = Form(...),
    amount_kes: str = Form(...),
    reference: str = Form(""),
    note: str = Form(""),
    push_to_worker: int = Form(0),
    include_back_pay_dates: str = Form(""),  # comma-separated YYYY-MM-DD list
    pay_ahead: int = Form(0),
    settle_ids: str = Form(""),       # paid-ahead pictures shown as removed
    settle_mode: str = Form(""),      # "deducted" | "waived"
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Write a PaymentRun for [start, end] for `worker_id`. Snapshots eligible
    poster IDs at this moment so future runs don't double-count them.
    Optionally pushes a receipt for worker acknowledgement.

    `include_back_pay_dates` lets admin pull in older days that have
    eligible-but-unpaid posters (e.g. "I paid Mon–Sun last week before
    realising Tuesday had a flagged poster that resolved later — include
    that Tuesday's posters in this run").
    """
    from ..payments import (
        eligible_poster_ids, get_rate_kes, parse_decimal, per_day_breakdown,
    )
    try:
        start_d = date.fromisoformat(start)
        end_d   = date.fromisoformat(end)
        amount  = parse_decimal(amount_kes)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if end_d < start_d:
        raise HTTPException(400, "End is before start.")
    if amount < 0:
        raise HTTPException(400, "Amount must be non-negative.")

    worker = db.query(User).filter_by(id=worker_id, role="worker").first()
    if worker is None:
        raise HTTPException(404, "Worker not found.")
    worker_username = worker.username

    # Primary eligible IDs from the chosen [start, end] range — or, for a
    # PAY AHEAD, every picture on those days including ones not checked yet
    # (payments.advance_poster_ids; see the column comment in models.py).
    if pay_ahead:
        from ..payments import advance_poster_ids
        ids = advance_poster_ids(db, worker_id=worker_id, start=start_d, end=end_d)
    else:
        ids = eligible_poster_ids(db, worker_id=worker_id, start=start_d, end=end_d)

    # Optionally fold in older "back-pay" days admin explicitly included.
    back_pay_dates: list[str] = []
    if include_back_pay_dates.strip():
        for raw in include_back_pay_dates.split(","):
            raw = raw.strip()
            if not raw:
                continue
            try:
                bp_d = date.fromisoformat(raw)
            except ValueError:
                raise HTTPException(400, f"Bad back-pay date: {raw}")
            # Each back-pay day is a separate one-day eligibility query.
            bp_ids = eligible_poster_ids(db, worker_id=worker_id, start=bp_d, end=bp_d)
            ids.extend(bp_ids)
            if bp_ids:
                back_pay_dates.append(bp_d.isoformat())

    # Dedup defensively (shouldn't have duplicates but safer).
    ids = sorted(set(ids))
    rate = get_rate_kes(db)

    # Per-day breakdown for receipt transparency.
    by_day = per_day_breakdown(db, poster_ids=ids)

    # ── Per-project pricing ─────────────────────────────────────────────────
    # ONE payment per worker — splitting the payout would mean two M-Pesa
    # transfers for the same week's work. What differs per project is the
    # RATE, so the amount is sum(count_in_project x rate_of_project) and the
    # receipt shows the working.
    from ..payments import price_run
    pricing = price_run(db, ids)
    by_project = pricing["by_project"]

    # Paid-ahead pictures that were removed without pay, as the BOX showed
    # them. Only ids that are still owed now are settled — the box's list is
    # what he decided about, and anything that appeared since is left for
    # next time (an implicit decision ranges over what was seen).
    #
    # A DEDUCTION settles only what this payment can cover. The box once
    # took everything off and the amount stopped at 0, while every picture
    # was recorded as repaid — so when the debt was bigger than the week's
    # pay, the rest of it was silently forgiven (site audit, 2026-10-29).
    # Pictures are taken in the box's order, skipping any that no longer
    # fit; the ones left over stay owed and come back next time. The page
    # works out the same list (admin_payments.js, settleNow) to fill the
    # amount. A WAIVE settles everything shown: that is his decision.
    settled_json = None
    if settle_mode in ("deducted", "waived") and settle_ids.strip():
        from ..payments import advance_shortfall
        owed_items = advance_shortfall(db, worker_id)["items"]
        owed = {it["poster_id"]: it for it in owed_items}
        seen = set()
        for raw in settle_ids.split(","):
            raw = raw.strip()
            if raw.isdigit() and int(raw) in owed:
                seen.add(int(raw))
        if settle_mode == "deducted":
            room = parse_decimal(str(pricing["total"]))
            fits = set()
            for it in owed_items:
                cost = parse_decimal(it["rate"])
                if it["poster_id"] in seen and cost <= room:
                    fits.add(it["poster_id"])
                    room -= cost
            seen = fits
        if seen:
            kes = sum(parse_decimal(owed[i]["rate"]) for i in seen)
            settled_json = json.dumps({settle_mode: sorted(seen),
                                       "kes": str(kes)})

    # The admin types the amount they actually sent, which is authoritative —
    # they may round, or add a bonus. But when the field is left at the
    # computed figure we record the per-project working alongside it so the
    # receipt can show HOW that number was reached across two rates.

    run = PaymentRun(
        worker_id           = worker_id,
        worker_username     = worker_username,
        period_start        = start_d,
        period_end          = end_d,
        poster_count        = len(ids),
        rate_kes            = str(parse_decimal(rate)),
        amount_kes          = str(amount),
        reference           = reference.strip() or None,
        note                = note.strip() or None,
        poster_ids_json     = json.dumps(ids),
        by_day_json         = json.dumps(by_day),
        by_project_json     = json.dumps(by_project) if by_project else None,
        back_pay_dates_json = json.dumps(back_pay_dates) if back_pay_dates else None,
        is_advance          = 1 if pay_ahead else 0,
        advance_settled_json = settled_json,
        pushed_at           = datetime.utcnow() if push_to_worker else None,
        created_by          = admin.username,
    )
    db.add(run)
    db.flush()
    log_activity(
        db, user=admin, action="paid", target_type="payment_run", target_id=run.id,
        details={"worker": worker_username, "start": start, "end": end,
                 "count": len(ids), "amount": str(amount), "pushed": bool(push_to_worker),
                 "back_pay_dates": back_pay_dates, "pay_ahead": bool(pay_ahead),
                 "advance_settled": json.loads(settled_json) if settled_json else None},
    )

    # ── Painting: whatever this payment made ready goes now ─────────────
    # Since v265 painting follows the owner's K mark, not the payment
    # (pipeline.pictures_ready_to_paint): a picture is painted once it is
    # PAID and KEPT and unflagged. This payment just made its kept pictures
    # paid, so they go at once rather than at the next minute's loop.
    # Unchecked ones wait for his K. Deliberately non-fatal: recording the
    # payment must never fail because of a pipeline problem.
    greenlit = None
    try:
        from .. import pipeline as P
        db.flush()
        greenlit = P.release_kept_pictures(db, by=admin.username)
    except Exception as e:
        greenlit = {"error": str(e)}

    db.commit()
    return JSONResponse({"ok": True, "run_id": run.id, "poster_count": len(ids),
                         "back_pay_dates": back_pay_dates,
                         "greenlit": greenlit})


@router.post("/payments/{run_id}/push")
def payments_push_run(
    run_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Push (or re-push) a receipt to the worker. Resets ack_at."""
    run = db.query(PaymentRun).filter_by(id=run_id).first()
    if run is None:
        raise HTTPException(404, "Run not found.")
    run.pushed_at = datetime.utcnow()
    run.ack_at = None           # clear any prior ack so worker has to confirm again
    run.not_received_at = None  # v15: also clear dispute flag on re-push
    log_activity(db, user=admin, action="receipt_push", target_type="payment_run", target_id=run.id)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/payments/{run_id}/delete")
def payments_delete_run(
    run_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Delete a PaymentRun. Use only to fix mistakes — its poster IDs become
    eligible again. Gives admin a way to undo a wrong "MARK PAID" click.
    """
    run = db.query(PaymentRun).filter_by(id=run_id).first()
    if run is None:
        raise HTTPException(404, "Run not found.")
    # A later payment that took money back (or waived it) for pictures THIS
    # run paid ahead for would be left settling a debt that no longer
    # exists — the worker charged for money he never got (site audit,
    # 2026-10-29, v276). That one is undone first.
    mine = set(json.loads(run.poster_ids_json or "[]"))
    for other in (db.query(PaymentRun)
                    .filter(PaymentRun.id != run.id,
                            PaymentRun.advance_settled_json.isnot(None)).all()):
        try:
            settled = json.loads(other.advance_settled_json or "{}")
        except (TypeError, ValueError):
            continue
        hit = mine & set(settled.get("deducted", []) + settled.get("waived", []))
        if hit:
            raise HTTPException(409, (
                f"Payment {other.id} settled {len(hit)} picture(s) this payment "
                f"paid ahead for. Delete payment {other.id} first, then this one."))
    snap = {"worker": run.worker_username, "amount": run.amount_kes,
            "count": run.poster_count, "period": f"{run.period_start}..{run.period_end}"}
    db.delete(run)
    log_activity(db, user=admin, action="payment_run_deleted",
                 target_type="payment_run", target_id=run_id, details=snap)
    db.commit()
    return JSONResponse({"ok": True})


# ═══════════════════════════════════════════════════════════════════════════
# Chat (admin side)
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/chat", response_class=HTMLResponse)
def chat_page(
    request: Request,
    worker_id: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin chat hub: list of worker threads + an open thread on the right.

    We DON'T auto-select the first thread anymore. Auto-selecting + the
    chat.js auto-mark-read combo meant landing on this page from a badge
    notification immediately cleared the unread state before admin had a
    chance to actually read the message. Now admin must explicitly click
    a thread to open it.
    """
    from ..chat import admin_thread_summaries
    threads = admin_thread_summaries(db, viewer_id=admin.id)
    return templates.TemplateResponse(
        request, "admin_chat.html",
        {"user": admin, "admin": admin, "active_tab": "chat",
         "threads": threads, "selected_worker_id": worker_id},
    )


@router.get("/api/chat/_summary")
def chat_summary(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Polled by admin pages to render an unread badge in the topbar.

    DECLARED ABOVE /api/chat/{worker_id} ON PURPOSE: routes are tried in
    declaration order, so below it the word "_summary" was read as a
    worker number and answered 422 — the sidebar badge never lit once
    (found 2026-09-23 from the owner's console). Watched by
    check_literal_routes_before_param_routes in preflight.py.
    """
    from ..chat import admin_thread_summaries
    threads = admin_thread_summaries(db, viewer_id=admin.id)
    total_unread = sum(t["unread"] for t in threads)
    return JSONResponse({"ok": True, "total_unread": total_unread, "threads": threads})


@router.get("/api/chat/{worker_id}")
def chat_thread(
    worker_id: int,
    after: int = Query(0, ge=0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..chat import list_messages, serialize_message, viewer_read_at
    rows = list_messages(db, worker_id=worker_id, after_id=(after or None), limit=200)
    # When the WORKER last had this thread open — sent on every poll (not
    # only when new messages arrive), so the admin's "Seen" line can appear
    # the moment the worker reads, without a new message to carry it.
    seen = viewer_read_at(db, worker_id=worker_id, viewer_id=worker_id)
    return JSONResponse({
        "ok": True,
        "messages": [serialize_message(m) for m in rows],
        "worker_seen_at_iso": (seen.isoformat() + "Z") if seen else None,
        "worker_seen_at": fmt_local(seen, "%H:%M") if seen else None,
    })


@router.post("/api/chat/{worker_id}/send")
def chat_admin_send(
    worker_id: int,
    body: str = Form(""),
    image_url: str = Form(""),
    file: Optional[UploadFile] = File(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..chat import send_message, serialize_message, save_chat_image
    # Validate recipient exists.
    if not db.query(User).filter_by(id=worker_id, role="worker").first():
        raise HTTPException(404, "Worker not found.")
    try:
        image_path = save_chat_image(file) if (file and file.filename) else None
        msg = send_message(db, worker_id=worker_id, sender=admin, body=body,
                           image_path=image_path, image_url=image_url)
    except ValueError as e:
        raise HTTPException(400, str(e))
    if getattr(msg, "_is_repeat", False):
        # A double press of the same message — nothing new was written.
        return JSONResponse({"ok": True, "repeat": True,
                             "message": serialize_message(msg)})
    log_activity(db, user=admin, action="chat_sent", target_type="chat", target_id=msg.id,
                 details={"to_worker_id": worker_id,
                          "image": bool(msg.image_path or msg.image_url)})
    db.commit()
    return JSONResponse({"ok": True, "message": serialize_message(msg)})


@router.get("/api/chat/image/{message_id}")
def chat_admin_image(
    message_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Serve an uploaded chat image. Admin sees every thread."""
    from fastapi.responses import FileResponse
    from ..config import WORKSPACE_DIR
    from ..models import ChatMessage
    msg = db.query(ChatMessage).filter_by(id=message_id).first()
    if msg is None or not msg.image_path:
        raise HTTPException(404, "No image.")
    path = (WORKSPACE_DIR / msg.image_path)
    if not path.exists():
        raise HTTPException(404, "Image file missing.")
    return FileResponse(str(path))


@router.post("/api/chat/{worker_id}/mark_read")
def chat_admin_mark_read(
    worker_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..chat import mark_read
    mark_read(db, worker_id=worker_id, viewer_id=admin.id)
    db.commit()
    return JSONResponse({"ok": True})


# (chat_summary moved ABOVE /api/chat/{worker_id} — see its docstring.)


# ═══════════════════════════════════════════════════════════════════════════
# Activity log v2 — readable, with optional comments-only filter
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/activity")
def api_activity(
    since_id: int = Query(0, ge=0),
    limit: int = Query(200, ge=1, le=500),
    user_filter: str = Query(""),
    action_filter: str = Query(""),
    comments_only: int = Query(0, ge=0, le=1),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    JSON activity log with optional filters. The page uses this to render
    the new readable list and to power the "Comments only" view.
    """
    q = db.query(ActivityLog).order_by(ActivityLog.id.desc())
    if since_id:
        q = q.filter(ActivityLog.id < since_id)  # paginate older
    if user_filter:
        q = q.filter(ActivityLog.username == user_filter)
    if action_filter:
        q = q.filter(ActivityLog.action == action_filter)
    rows = q.limit(limit).all()

    out = []
    # Batch-fetch title names for master_title targets so the activity log
    # can show "Dogma (1999)" instead of "master#1190".
    mt_ids = {r.target_id for r in rows if r.target_type == "master_title" and r.target_id}
    mt_names = {}
    if mt_ids:
        for mt in db.query(MasterTitle).filter(MasterTitle.id.in_(mt_ids)).all():
            mt_names[mt.id] = f"{mt.title} ({mt.year})" if mt.year else mt.title

    for r in rows:
        comment = ""
        details = {}
        if r.details:
            try:
                details = json.loads(r.details)
            except (TypeError, ValueError):
                details = {}
        for key in ("comment", "reason", "note", "verdict", "worker_note", "admin_note"):
            v = details.get(key)
            if v:
                comment = str(v)
                break
        if comments_only and not comment:
            continue
        # Inject the title name for master_title targets if available.
        if r.target_type == "master_title" and r.target_id in mt_names:
            details["title"] = mt_names[r.target_id]
        out.append({
            "id":          r.id,
            "created_at":  fmt_local(r.created_at, "%Y-%m-%d %H:%M:%S"),
            "username":    r.username or "",
            "action":      r.action,
            "target_type": r.target_type or "",
            "target_id":   r.target_id,
            "comment":     comment,
            "details":     details,
        })
    return JSONResponse({"ok": True, "rows": out})


# ── Admin peek mode (read-only view of worker's dashboard) ─────────────────

@router.get("/peek", response_class=HTMLResponse)
def peek_list(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """List of workers the admin can peek at."""
    away = workers_page_elsewhere(request, admin, db)
    if away is not None:
        return away
    workers = (
        db.query(User)
          .filter(User.role == "worker", User.is_deleted == 0)
          .order_by(User.username.asc())
          .all()
    )
    return templates.TemplateResponse(
        request,
        "admin_peek_list.html",
        {"user": admin, "admin": admin, "workers": workers, "active_tab": "peek"},
    )


@router.get("/peek/{username}", response_class=HTMLResponse)
def peek_worker(
    request: Request,
    username: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Render the actual worker dashboard template (user_dashboard.html) in
    read-only peek mode. The admin sees exactly what the worker sees —
    same layout, same poster sizes, same flag cards — but all buttons and
    inputs are disabled via a CSS overlay. The JS fetches state from the
    admin peek API instead of /api/state.
    """
    away = workers_page_elsewhere(request, admin, db)
    if away is not None:
        return away
    worker = db.query(User).filter_by(username=username, role="worker").first()
    if not worker:
        raise HTTPException(404, "Worker not found.")
    # Peek is a project-level page, so it shows the worker's state WITHIN the
    # project the admin is currently in — not a merged view of every project
    # that worker touches.
    from .worker import _state_payload
    state = _state_payload(db, worker, current_project(request, admin, db))
    return templates.TemplateResponse(
        request,
        "user_dashboard.html",
        {"user": admin, "admin": admin, "state": state,
         "peek_username": worker.username, "active_tab": "peek"},
    )


@router.get("/api/peek/{username}")
def api_peek_worker(
    request: Request,
    username: str,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """JSON state for a worker — same shape as /api/state but fetched by admin."""
    worker = db.query(User).filter_by(username=username, role="worker").first()
    if not worker:
        raise HTTPException(404, "Worker not found.")
    from .worker import _state_payload
    return JSONResponse(_state_payload(db, worker, current_project(request, admin, db)))


# ── Per-worker stats panel ──────────────────────────────────────────────────

@router.get("/stats", response_class=HTMLResponse)
def admin_stats_page(
    request: Request,
    worker_id: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Admin's view of worker performance. Sidebar lists workers; clicking
    one shows their full stats panel with the same chart + records the
    worker sees, plus admin-only flag rate + turnaround.
    """
    away = workers_page_elsewhere(request, admin, db)
    if away is not None:
        return away
    workers = (
        db.query(User)
          .filter(User.role == "worker", User.is_deleted == 0)
          .order_by(User.username.asc())
          .all()
    )
    if not worker_id and workers:
        worker_id = workers[0].id
    return templates.TemplateResponse(
        request, "admin_stats.html",
        {"user": admin, "admin": admin,
         "active_tab": "stats",
         "stats_scope": "project",
         "workers": workers,
         # Offered as a FILTER, not applied. Even standing inside a project,
         # "how is this worker doing" is usually the whole-person question.
         # Never a project with no workers (quote posters, 2026-12-08).
         "projects": projects_with_workers(db),
         "selected_worker_id": worker_id},
    )


@router.get("/master_stats", response_class=HTMLResponse)
def admin_master_stats_page(
    request: Request,
    worker_id: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The same worker-performance page, reached from the master nav.

    Worker output is a person-level fact, not a project-level one — a worker
    covering two niches has one throughput and one flag rate. So rather than
    build a second stats page, this renders the same one under the master nav
    so the admin doesn't have to enter an arbitrary project to answer "how is
    humphrey doing".
    """
    workers = (
        db.query(User)
          .filter(User.role == "worker", User.is_deleted == 0)
          .order_by(User.username.asc())
          .all()
    )
    if not worker_id and workers:
        worker_id = workers[0].id
    return templates.TemplateResponse(
        request, "admin_stats.html",
        {"user": admin, "admin": admin,
         "active_tab": "master_stats",
         "stats_scope": "master",
         "workers": workers,
         # Never a project with no workers (quote posters, 2026-12-08).
         "projects": projects_with_workers(db),
         "selected_worker_id": worker_id},
    )


@router.get("/api/stats/{worker_id}")
def api_admin_stats(
    worker_id: int,
    project_id: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """JSON stats for one worker — admin view (includes admin_only block)."""
    from ..stats import compute_worker_stats
    # No project_id means every project, which is what the page asks for by
    # default: a worker's throughput is one number regardless of how many
    # niches they cover. The filter narrows it when you want to compare.
    data = compute_worker_stats(db, worker_id=worker_id, is_admin_view=True,
                                project_id=project_id or None)
    return JSONResponse(data)
