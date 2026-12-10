"""
Admin-facing pipeline routes — everything the dashboard needs.

Mounted at /admin/pipeline. Session-authenticated as admin; the machine-facing
counterpart lives in routes/pipeline_api.py and uses node tokens instead.

────────────────────────────────────────────────────────────────────────────
WHAT THIS EXPOSES
────────────────────────────────────────────────────────────────────────────
  Pipeline overview   funnel counts, greenlight queue, live job feed
  Greenlight          promote titles / date ranges into the pipeline
  Processing          edit the JSX + Photoshop settings, no deploy needed
  Upload accounts     CRUD, credentials, per-account timings and quota
  Upload settings     selector map, title/keyword templates, batch sizes
  Needs Attention     everything stopped or stuck, grouped by what fixes it
  Test & Debug        run one stage on one image and watch the log
  Worker nodes        register, rotate tokens, health

────────────────────────────────────────────────────────────────────────────
CONVENTIONS TO KEEP
────────────────────────────────────────────────────────────────────────────
Settings are written through pipeline.set_setting(), which validates the key
against pipeline.DEFAULTS. That's what stops the dashboard from silently
persisting a typo that then resolves to nothing at runtime. If you add a
knob, add it to DEFAULTS first — the UI will pick it up automatically.

Everything accepts an optional project_id and passes it down. Today there's
one project; the day there are three, none of these handlers change.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from fastapi import (
    APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile,
)
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from sqlalchemy import and_, case, func, or_
from sqlalchemy.orm import Session

from .. import pipeline as P
from .. import reedit as RE
from ..audit import log as log_activity
from ..auth import require_admin
from ..config import WORKSPACE_DIR
from ..db import get_db
from ..models import (
    AccountProject, LedgerEntry, MasterTitle, PipelineJob, ProcessedImage,
    Project, SavedPoster, UploadAccount, UploadTracking, User, WorkerNode,
)
from ..templating import templates
from ..timeutil import fmt_local, local_today


router = APIRouter(prefix="/admin/pipeline", tags=["pipeline-admin"])
# Actions that exist only for projects with workers and painting refuse in
# a quote-posters tab (quotes_view.travel_only, 2026-12-08).
from ..quotes_view import travel_only as _travel_only
TRAVEL_ONLY = Depends(_travel_only)


# ═══════════════════════════════════════════════════════════════════════════
#  PAGE
# ═══════════════════════════════════════════════════════════════════════════

# ─────────────────────────────────────────────────────────────────────────
# ONE TEMPLATE, THREE DOORS (2026-09-06, UI Revamp Part 1).
#
# The old Pipeline page mixed three activities nobody does at the same time:
# WATCHING the machinery, DECIDING what to promote, and CONFIGURING it. They
# are now three nav entries — Pipeline, Greenlight, Settings — but ONE
# template and ONE script, because the sections already live behind tabs and
# the script switches them by name. Each door renders only its own tab
# buttons; every section's markup still renders on every door, so the script
# finds every hook it queries wherever it runs, and clicking through to a
# section another door owns is a normal navigation (the script redirects).
#
# A real three-file split was considered and rejected: cutting an 874-line
# template three ways is the most expensive class of edit in this project's
# history, for zero behaviour the mode flag does not already buy.
# ─────────────────────────────────────────────────────────────────────────

def _pipeline_shell(request, admin, db, *, page_mode, active_tab,
                    default_section):
    P.ensure_default_project(db)
    db.commit()

    # Which processing panel this project gets. A GPT project has no
    # Photoshop executable, no JSX script and no sharpen radius; showing
    # those to it is worse than clutter, it implies settings that do nothing.
    from ..routes.admin import current_project
    project = current_project(request, admin, db)
    # QUOTE POSTERS (no workers, 2026-12-08): the same page in "quotes mode"
    # shows the renderer and the quote stages and hides travel's machinery
    # (funnel, greenlight, painting, Photoshop). Greenlight does not exist
    # there, so its door goes to the quotes Pipeline instead.
    quotes_mode = not P.project_has_sourcing(project)
    if quotes_mode and page_mode == "greenlight":
        return RedirectResponse(url="/admin/pipeline", status_code=303)

    if default_section == "_settings_first":
        # The settings door opens on the first settings tab this project
        # actually has: image search only exists for in-page projects.
        default_section = ("search" if project.search_mode == "inpage"
                          else "processing")

    return templates.TemplateResponse(
        request, "admin_pipeline.html",
        {"user": admin, "active_tab": active_tab,
         "page_mode": page_mode,
         "default_section": default_section,
         "project": project,
         "processor": project.processor,
         # 'inpage' means the workers search inside the site, so the Brave
         # phrasing boxes have something to govern. An 'external' project
         # sends its workers to another site and must not be shown search
         # settings that would do nothing — the same reasoning as the
         # processor panels below it.
         "search_mode": project.search_mode,
         "quotes_mode": quotes_mode,
         "has_review_gate": bool(project.has_review_gate),
         "item_noun": project.item_noun,
         "item_nouns": project.item_noun_plural},
    )


@router.get("", response_class=HTMLResponse)
def pipeline_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The live-operations door: overview, needs attention, nodes."""
    return _pipeline_shell(request, admin, db, page_mode="ops",
                           active_tab="pipeline",
                           default_section="overview")


@router.get("/greenlight", response_class=HTMLResponse)
def greenlight_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The deciding door: a work queue, like Worker Images — its own tab."""
    return _pipeline_shell(request, admin, db, page_mode="greenlight",
                           active_tab="greenlight",
                           default_section="greenlight")


@router.get("/settings", response_class=HTMLResponse)
def pipeline_settings_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The configuring door: image search, processing, upload, test."""
    return _pipeline_shell(request, admin, db, page_mode="settings",
                           active_tab="pipe_settings",
                           default_section="_settings_first")



# Encrypted at rest with the same Fernet key that protects marketplace
# passwords, and never echoed back to the browser. Listed explicitly rather
# than guessed from the field name: a rule like "anything containing
# 'password'" would silently stop protecting `openai_api_key`, which is just
# as much a credential.
SECRET_KEYS = {
    "storage_sftp_password",
    "openai_api_key",
    "brave_api_key_free", "brave_api_key_paid",
}
# EVERY setting rendered as a password box on the Pipeline page must be in
# the set above, or four things break at once: the "saved" badge reads "not
# set" forever, the value is sent to the browser, a re-save with a blank box
# wipes it, and it is stored unencrypted. google_vision_api_key (the Google
# place check, removed in v297) was left out when it shipped and hit all
# four (owner, 2026-09-15). The two lists are compared by check_password_fields_are_secret in preflight.py so a
# new key field cannot be added to one and forgotten in the other.


def _project(request: Request, admin: User, db: Session, explicit=None):
    """
    Which project a pipeline API call operates on.

    ════════════════════════════════════════════════════════════════════════
    WHY NOT _project(request, admin, db, project_id)
    ════════════════════════════════════════════════════════════════════════
    Every endpoint here used to do exactly that, with `project_id` coming
    from a query parameter the dashboard never actually sends. So it always
    resolved to None -> ensure_default_project() -> the MOVIE project.

    The visible symptom: standing inside MUSIK, the Greenlight tab listed
    Inception and Fight Club. The dangerous version of the same bug: pressing
    GREENLIGHT there would have promoted movie posters from a page that said
    MUSIK at the top.

    Falling back to the ACTIVE project instead of the default fixes every
    endpoint at once, because they all funnel through here. An explicit
    project_id still wins, so a caller that genuinely wants another project
    (or a future cross-project view) can still ask for one.
    """
    if explicit:
        return P.resolve_project(db, explicit)
    from ..routes.admin import current_project
    return current_project(request, admin, db)


def _title_scope(db: Session, project):
    """
    Scope a MasterTitle query to one project, honouring the NULL rule.

    Three endpoints here hand-rolled `or_(project_id == X, project_id IS
    NULL)`, which reads as "this project plus anything unassigned" and is
    wrong for every project except the default one — MUSIK would have
    inherited all 101,605 NULL movie rows. `P.project_scope()` already knows
    the rule; use it rather than repeating it.
    """
    from ..pipeline import _default_project_id
    return P.project_scope(project.id, default_project_id=_default_project_id(db))


# ═══════════════════════════════════════════════════════════════════════════
#  OVERVIEW
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/overview")
def api_overview(
    request: Request,
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Everything the Pipeline tab renders on load: the funnel, per-account
    quota, node health, recent jobs, and failure counts.

    One endpoint rather than five so the page has a single source of truth
    per refresh and can't display internally inconsistent numbers.
    """
    project = _project(request, admin, db, project_id)
    funnel = P.funnel_counts(db, project_id=project.id)

    accounts = []
    for account in P.accounts_for_project(db, project.id):
        quota = P.account_quota(db, account)
        pending = (
            db.query(func.count(UploadTracking.id))
              .filter(UploadTracking.account_id == account.id,
                      # Scoped to THIS project: a shared account's queue for
                      # another niche is not this screen's business.
                      UploadTracking.project_id == project.id,
                      UploadTracking.status.in_(("pending", "failed")))
              .scalar() or 0
        )
        accounts.append({
            **P.account_payload(db, account),
            "quota": quota,
            "pending": pending,
            "available": P.account_is_available(account),
            # The SECOND of the two screens that draw an account row. Both
            # send this, because a gap visible on one panel and invisible on
            # the other is the same account looking broken on one of them.
            "gap": _gap_for_screen(P.upload_gap_state(db, account)),
            "run": _run_for_screen(P.upload_run_state(db, account)),
        })

    nodes = []
    now = datetime.utcnow()
    stale_after = now - timedelta(minutes=5)
    for node in db.query(WorkerNode).order_by(WorkerNode.id.asc()).all():
        nodes.append({
            "id": node.id,
            "name": node.name,
            "capabilities": [c.strip() for c in (node.capabilities or "").split(",") if c.strip()],
            "is_enabled": bool(node.is_enabled),
            "hostname": node.hostname,
            "agent_version": node.agent_version,
            "last_seen_at": fmt_local(node.last_seen_at, "%Y-%m-%d %H:%M") if node.last_seen_at else None,
            # HOW LONG AGO, not just a timestamp. ONLINE means "seen within
            # five minutes", a window that stops the label flickering between
            # 30-second polls — but it also means a node that died two
            # minutes ago still reads ONLINE next to a stale clock time, and
            # you are left comparing timestamps in your head to notice.
            # Reading the age out loud makes a stopping node obvious before
            # the label catches up.
            "last_seen_age_s": (
                int((now - node.last_seen_at).total_seconds())
                if node.last_seen_at else None
            ),
            "online": bool(node.last_seen_at and node.last_seen_at > stale_after),
        })

    quotes_mode = not P.project_has_sourcing(project)
    jobs_q = db.query(PipelineJob)
    if quotes_mode:
        # The quote posters' page lists ITS OWN jobs (its upload runs), not
        # travel's listing checks and paint tests (2026-12-08).
        jobs_q = jobs_q.filter(PipelineJob.project_id == project.id)
    jobs = [
        _job_summary(j) for j in
        jobs_q.order_by(PipelineJob.created_at.desc())
          .limit(15)
          .all()
    ]

    # ── Work in flight right now ────────────────────────────────────────
    # Which exact images a node is holding, and for how long. Without this the
    # only signal during a five-minute Photoshop run is a stage counter ticking
    # up, which is indistinguishable from a hang.
    now = datetime.utcnow()
    in_flight = []
    # STALE means what the reaper means: past the timeout AND its node has
    # gone quiet (P.claim_is_stale). Claim age alone marked a whole healthy
    # upload batch stale (MEASURED 2026-12-08).
    flight_cutoff = now - timedelta(minutes=int(P.get_setting(db, "claim_timeout_min")))
    flight_live = P.live_claim_nodes(db, flight_cutoff)

    processing_rows = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "processing",
                  SavedPoster.deleted_at.is_(None),
                  # Scoped like every other query on this page. Unscoped, the
                  # MUSIK overview showed movie posters moving through
                  # Photoshop and read as if its own stage were running.
                  _title_scope(db, project))
          .order_by(SavedPoster.claimed_at.asc().nullslast())
          .limit(50)
          .all()
    )
    for poster, title in processing_rows:
        elapsed = int((now - poster.claimed_at).total_seconds()) if poster.claimed_at else None
        in_flight.append({
            "stage": "processing",
            "poster_id": poster.id,
            "title": title.title,
            "year": title.year,
            "external_id": title.external_id,
            "filename": poster.filename,
            "node": poster.claimed_by,
            "elapsed_s": elapsed,
            # The dispatcher reaps a claim once it goes stale; surface that so a
            # long-running image reads differently from an abandoned one.
            "stale": P.claim_is_stale(poster.claimed_at, poster.claimed_by,
                                      flight_cutoff, flight_live),
        })

    uploading_rows = (
        db.query(UploadTracking, SavedPoster, MasterTitle, UploadAccount)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .join(UploadAccount, UploadTracking.account_id == UploadAccount.id)
          .filter(UploadTracking.status == "uploading",
                  UploadTracking.project_id == project.id)
          .order_by(UploadTracking.claimed_at.asc().nullslast())
          .limit(50)
          .all()
    )
    for tracking, poster, title, account in uploading_rows:
        elapsed = int((now - tracking.claimed_at).total_seconds()) if tracking.claimed_at else None
        in_flight.append({
            "stage": "uploading",
            "poster_id": poster.id,
            "tracking_id": tracking.id,
            "title": title.title,
            "year": title.year,
            "external_id": title.external_id,
            "filename": poster.filename,
            "remote_title": tracking.remote_title,
            "account": account.name,
            "node": tracking.claimed_by,
            "elapsed_s": elapsed,
            "stale": P.claim_is_stale(tracking.claimed_at, tracking.claimed_by,
                                      flight_cutoff, flight_live),
        })

    process_failures = (
        db.query(func.count(SavedPoster.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "failed_processing",
                  SavedPoster.deleted_at.is_(None),
                  MasterTitle.project_id == project.id)
          .scalar() or 0
    )
    upload_failures = (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.status == "failed",
                  UploadTracking.project_id == project.id)
          .scalar() or 0
    )

    # The tab badge is P.attention_count — the same question the home page
    # asks, so the two numbers cannot disagree (v287).

    return JSONResponse({
        "ok": True,
        "project": {"id": project.id, "slug": project.slug, "name": project.name},
        "attention": P.attention_count(db, project),
        "projects": [
            {"id": p.id, "slug": p.slug, "name": p.name, "is_active": bool(p.is_active)}
            for p in db.query(Project).order_by(Project.id.asc()).all()
        ],
        "funnel": funnel,
        "in_flight": in_flight,
        "accounts": accounts,
        "nodes": nodes,
        "jobs": jobs,
        "failures": {"processing": process_failures, "upload": upload_failures},
        "greenlight_mode": P.get_setting(db, "greenlight_mode", project=project),
        "keep_wait_min": P.get_setting(db, "keep_wait_min", project=project),
        # Whether this project is running, draining or halted, plus why.
        "run_mode": P.run_mode_state(db, project),
        "history": (_project_upload_history(db, project) if quotes_mode
                    else P.upload_history(db, days=30)),
        "today": local_today().isoformat(),
    })


def _project_upload_history(db: Session, project) -> list:
    """The 30-day upload chart for ONE project's own accounts (quotes mode):
    travel's uploads are not the quote posters' (2026-12-08)."""
    days: dict = {}
    for account in P.accounts_for_project(db, project.id):
        for row in P.upload_history(db, days=30, account_id=account.id):
            key = row.get("date")
            if key in days:
                days[key]["count"] = days[key].get("count", 0) + row.get("count", 0)
            else:
                days[key] = dict(row)
    if not days:
        return [dict(r, count=0) for r in P.upload_history(db, days=30, account_id=-1)]
    return [days[k] for k in sorted(days)]


@router.get("/api/quotes")
def api_quotes(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The quote posters' Pipeline panel (2026-12-08): what the renderer is
    doing, every stage of a quote, the upload account(s) and the release
    guard. Counted by app/quotes_view.py, the one module Home and the Title
    List count with too. 404 for a project with workers (travel).
    """
    from .. import quotes as Q, quotes_view as QV
    project = _project(request, admin, db)
    if not QV.is_quotes(project):
        raise HTTPException(404, "This project is not a quote project.")
    c = QV.stage_counts(db, project)
    try:
        minimum = int(P.get_setting(db, "quotes_min_release", project=project) or 1)
    except (TypeError, ValueError):
        minimum = 1
    accounts = []
    for a in P.accounts_for_project(db, project.id):
        quota = P.account_quota(db, a)
        accounts.append({
            "name": a.name, "enabled": bool(a.is_enabled),
            "available": P.account_is_available(a),
            "used": quota["used"], "limit": quota["limit"],
            "quotes_waiting": P.quotes_waiting_by_colours(db, a.id, project),
            "released": P.release_guard_open(db, a.id, project),
            "approve": (Q.approve_more(db, a, project)
                        if a.is_enabled and quota["limit"] > 0 else None),
        })
    return JSONResponse({
        "ok": True,
        "project": {"slug": project.slug, "name": project.name},
        "runner": c.pop("runner"),
        # Readable "working on": a count, and the titles the site knows.
        "working_on": QV.working_on(db, Q.runner_status()),
        "stages": c,
        **{k: v for k, v in Q.page_counts(db, project).items()
           if k in ("waiting_import", "rerendering")},
        "release_min": minimum,
        "accounts": accounts,
        "storage_problem": Q.storage_problem(db, project),
    })


def _job_summary(job: PipelineJob) -> dict:
    return {
        "id": job.id,
        "kind": job.kind,
        "status": job.status,
        "progress": job.progress,
        "progress_note": job.progress_note,
        "requested_by": job.requested_by,
        "claimed_by": job.claimed_by,
        "error": job.error,
        "created_at": fmt_local(job.created_at, "%Y-%m-%d %H:%M"),
        "finished_at": fmt_local(job.finished_at, "%Y-%m-%d %H:%M") if job.finished_at else None,
    }


# ═══════════════════════════════════════════════════════════════════════════
#  GREENLIGHT
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/greenlight/queue")
def api_greenlight_queue(
    request: Request,
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Completed-but-not-greenlit work, grouped by save date.

    Date-grouped because that's how payment works and therefore how you
    actually think about batches — "greenlight last week" rather than
    picking 200 titles by hand. Also reports whether each date is fully
    paid, so auto-greenlight and manual greenlight agree on what's safe.
    """
    project = _project(request, admin, db, project_id)

    # Poster-based (not MasterTitle.greenlit_at) so this agrees exactly with
    # what greenlight_titles would promote, including a title that was already
    # greenlit but has since gained a new poster.
    rows = (
        db.query(
            MasterTitle.original_save_date,
            func.count(func.distinct(MasterTitle.id)),
            func.count(SavedPoster.id),
        )
        .join(SavedPoster, (SavedPoster.master_title_id == MasterTitle.id) &
                           (SavedPoster.deleted_at.is_(None)))
        .filter(MasterTitle.status == "complete",
                P.awaiting_greenlight_poster_filter(),
                _title_scope(db, project))
        .group_by(MasterTitle.original_save_date)
        .order_by(MasterTitle.original_save_date.asc())
        .all()
    )

    # Which posters are already covered by a payment run — lets the UI mark a
    # date as safe to greenlight without a second round trip.
    from ..payments import _already_paid_poster_ids
    paid_ids: set[int] = set()
    for (worker_id,) in db.query(User.id).filter(User.role == "worker").all():
        paid_ids |= _already_paid_poster_ids(db, worker_id)

    dates = []
    for save_date, title_count, poster_count in rows:
        if save_date is None:
            continue
        day_poster_ids = {
            pid for (pid,) in
            db.query(SavedPoster.id)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(MasterTitle.status == "complete",
                      P.awaiting_greenlight_poster_filter(),
                      MasterTitle.original_save_date == save_date,
                      SavedPoster.deleted_at.is_(None))
              .all()
        }
        paid_count = len(day_poster_ids & paid_ids)
        dates.append({
            "date": save_date.isoformat(),
            "titles": title_count,
            "posters": poster_count,
            "paid_posters": paid_count,
            "fully_paid": bool(day_poster_ids) and paid_count == len(day_poster_ids),
        })

    return JSONResponse({
        "ok": True,
        "dates": dates,
        "total_titles": sum(d["titles"] for d in dates),
        "total_posters": sum(d["posters"] for d in dates),
    })


@router.post("/api/greenlight", dependencies=[TRAVEL_ONLY])
def api_greenlight(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Greenlight by explicit title ids, by date range, or by a list of dates.

    Idempotent: already-greenlit titles are counted as skipped, so
    double-clicking or re-running a payment hook is harmless.
    """
    project = _project(request, admin, db, payload.get("project_id"))
    result = {"greenlit": 0, "skipped": 0, "posters": 0}

    if payload.get("title_ids"):
        result = P.greenlight_titles(
            db, payload["title_ids"], by=admin.username, reason="manual",
        )
    elif payload.get("dates"):
        for raw in payload["dates"]:
            try:
                day = date.fromisoformat(raw)
            except (TypeError, ValueError):
                raise HTTPException(400, f"Bad date: {raw}")
            part = P.greenlight_date_range(db, day, day, by=admin.username)
            for key in result:
                result[key] += part.get(key, 0)
    elif payload.get("start") and payload.get("end"):
        try:
            start = date.fromisoformat(payload["start"])
            end = date.fromisoformat(payload["end"])
        except (TypeError, ValueError):
            raise HTTPException(400, "Bad start/end date.")
        if end < start:
            raise HTTPException(400, "End is before start.")
        result = P.greenlight_date_range(db, start, end, by=admin.username)
    elif payload.get("all_paid"):
        # Everything already paid for — the common "catch me up" action.
        from ..payments import _already_paid_poster_ids
        paid_ids: set[int] = set()
        for (worker_id,) in db.query(User.id).filter(User.role == "worker").all():
            paid_ids |= _already_paid_poster_ids(db, worker_id)
        if paid_ids:
            title_ids = [
                tid for (tid,) in
                db.query(SavedPoster.master_title_id)
                  .filter(SavedPoster.id.in_(paid_ids))
                  .distinct()
                  .all()
            ]
            result = P.greenlight_titles(db, title_ids, by=admin.username,
                                         reason="all_paid")
    else:
        raise HTTPException(400, "Provide title_ids, dates, start+end, or all_paid.")

    log_activity(db, user=admin, action="pipeline_greenlight", target_type="pipeline",
                 details=result)
    db.commit()
    return JSONResponse({"ok": True, **result})


@router.post("/api/ungreenlight", dependencies=[TRAVEL_ONLY])
def api_ungreenlight(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Pull titles back out of the queue. Only unprocessed images are affected —
    anything already in storage or uploaded is left alone, because this is a
    scheduling decision, not a retraction.
    """
    title_ids = payload.get("title_ids") or []
    if not title_ids:
        raise HTTPException(400, "title_ids is required.")
    count = P.ungreenlight_titles(db, title_ids)
    log_activity(db, user=admin, action="pipeline_ungreenlight",
                 target_type="pipeline", details={"titles": count})
    db.commit()
    return JSONResponse({"ok": True, "titles": count})


# ═══════════════════════════════════════════════════════════════════════════
#  TITLE BROWSER
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/titles")
def api_titles(
    request: Request,
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=10, le=200),
    status: str = Query(""),
    q: str = Query(""),
    date_from: str = Query(""),
    date_to: str = Query(""),
    only_actionable: int = Query(0),
    ids_only: int = Query(0),
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Paged title list filtered by pipeline stage — the drill-down behind every
    funnel number, and where per-title greenlight selection happens.

    `ids_only=1` returns just the matching ids with no per-title poster
    hydration. That's what powers "select all N matching" in the browser:
    selecting across pages needs the full id set, but building poster payloads
    for thousands of titles would be pointlessly expensive.

    `only_actionable=1` narrows to titles that actually have something to
    promote — used so the greenlight buttons can't act on rows where every
    poster is already in the pipeline.
    """
    project = _project(request, admin, db, project_id)
    query = (
        db.query(MasterTitle)
          .filter(_title_scope(db, project))
    )

    # "Awaiting greenlight" is poster-based, matching greenlight_titles'
    # own rule — a title already greenlit but holding a new poster belongs here.
    if status == "awaiting_greenlight" or only_actionable:
        query = (
            query.filter(MasterTitle.status == "complete")
                 .filter(MasterTitle.id.in_(
                     db.query(SavedPoster.master_title_id)
                       .filter(SavedPoster.deleted_at.is_(None),
                               P.awaiting_greenlight_poster_filter())
                 ))
        )
    elif status == "reedit":
        # Live posters being RE-EDITED (v306), whatever their stage.
        query = query.filter(MasterTitle.id.in_(
            db.query(SavedPoster.master_title_id)
              .filter(SavedPoster.deleted_at.is_(None),
                      SavedPoster.reedit_at.isnot(None))))
    elif status:
        query = query.filter(MasterTitle.pipeline_status == status)

    if q.strip():
        query = query.filter(MasterTitle.title.ilike(f"%{q.strip()}%"))
    if date_from:
        try:
            query = query.filter(MasterTitle.original_save_date >= date.fromisoformat(date_from))
        except ValueError:
            raise HTTPException(400, "Bad date_from.")
    if date_to:
        try:
            query = query.filter(MasterTitle.original_save_date <= date.fromisoformat(date_to))
        except ValueError:
            raise HTTPException(400, "Bad date_to.")

    total = query.count()

    if ids_only:
        # Cap generously — enough to select an entire realistic backlog in one
        # action, low enough that a stray call can't build a million-item list.
        ids = [
            r[0] for r in
            query.with_entities(MasterTitle.id)
                 .order_by(MasterTitle.original_save_date.asc().nullslast(),
                           MasterTitle.external_id.asc().nullslast())
                 .limit(20_000)
                 .all()
        ]
        return JSONResponse({"ok": True, "total": total, "ids": ids,
                             "truncated": total > len(ids)})

    rows = (
        query.order_by(MasterTitle.original_save_date.asc().nullslast(),
                       MasterTitle.external_id.asc().nullslast())
             .offset((page - 1) * page_size)
             .limit(page_size)
             .all()
    )

    items = []
    for title in rows:
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.master_title_id == title.id,
                      SavedPoster.deleted_at.is_(None))
              .order_by(SavedPoster.created_at.asc())
              .all()
        )
        live_ids = {pid for (pid,) in
                    db.query(UploadTracking.saved_poster_id)
                      .filter(UploadTracking.saved_poster_id.in_([p.id for p in posters] or [0]),
                              UploadTracking.status == "uploaded").all()}
        uploaded = (
            db.query(func.count(UploadTracking.id))
              .filter(UploadTracking.saved_poster_id.in_([p.id for p in posters] or [0]),
                      UploadTracking.status == "uploaded")
              .scalar() or 0
        ) if posters else 0

        # How many posters greenlighting this title would actually promote, and
        # how many are already moving. Surfaced so the browser can show
        # "2 of 3 already in pipeline" instead of the operator guessing why a
        # greenlight click reported fewer titles than they selected.
        pending = sum(1 for p in posters
                      if p.pipeline_status in (None, "", "skipped"))
        in_pipeline = len(posters) - pending

        items.append({
            "id": title.id,
            "external_id": title.external_id,
            "title": title.title,
            "year": title.year,
            "content_type": title.content_type,
            "status": title.status,
            "save_date": title.original_save_date.isoformat() if title.original_save_date else None,
            "pipeline_status": title.pipeline_status,
            "greenlit_at": fmt_local(title.greenlit_at, "%Y-%m-%d %H:%M") if title.greenlit_at else None,
            "greenlit_by": title.greenlit_by,
            "poster_count": len(posters),
            "uploaded_count": uploaded,
            "pending_count": pending,
            "in_pipeline_count": in_pipeline,
            # True when a greenlight click would do something on this row.
            # Selectable if there is ANYTHING to act on — greenlightable
            # OR already in the pipeline so PULL BACK applies. Was only the
            # greenlight case, which left uploaded rows un-tickable so you
            # could only "select all matching" (owner's find, 2026-09-06).
            # Both bulk endpoints filter server-side, so selecting an
            # ineligible row is a safe no-op.
            "actionable": len(posters) > 0,
            "posters": [
                {"id": p.id, "filename": p.filename, "status": p.pipeline_status,
                 "attempts": p.process_attempts, "error": p.process_error,
                 # RE-EDIT (v306): may this poster be taken back, and where
                 # its re-edit stands (to_redo/painting/to_review/ready).
                 "live": p.id in live_ids,
                 "reedit": RE.stage(db, p)}
                for p in posters
            ],
        })

    return JSONResponse({
        "ok": True, "page": page, "page_size": page_size, "total": total,
        "pages": (total + page_size - 1) // page_size, "items": items,
        "reedit_total": (db.query(func.count(SavedPoster.id))
                           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                           .filter(_title_scope(db, project),
                                   SavedPoster.deleted_at.is_(None),
                                   SavedPoster.reedit_at.isnot(None)).scalar() or 0),
    })


# ═══════════════════════════════════════════════════════════════════════════
#  RE-EDIT A LIVE POSTER (v306, owner 2026-12-03) — app/reedit.py
# ═══════════════════════════════════════════════════════════════════════════

def _reedit_poster(request: Request, admin: User, db: Session, poster_id) -> SavedPoster:
    try:
        pid = int(poster_id)
    except (TypeError, ValueError):
        raise HTTPException(400, "poster_id is required.")
    poster = db.query(SavedPoster).filter_by(id=pid).first()
    if poster is None or poster.deleted_at is not None:
        raise HTTPException(404, "That picture is no longer on its title.")
    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    here = _project(request, admin, db)
    owner = P.project_for_title(db, title) if title else None
    if owner is None or owner.id != here.id:
        raise HTTPException(404, "That picture belongs to another project.")
    return poster


@router.post("/api/reedit/start", dependencies=[TRAVEL_ONLY])
def api_reedit_start(request: Request, payload: dict = Body(...),
                     admin: User = Depends(require_admin),
                     db: Session = Depends(get_db)):
    """RE-EDIT: take a live poster back onto Approve Artwork (RE-EDITS)."""
    poster = _reedit_poster(request, admin, db, payload.get("poster_id"))
    why = RE.start(db, poster, now=datetime.utcnow())
    if why:
        raise HTTPException(409, why)
    log_activity(db, user=admin, action="reedit_start", target_type="saved_poster",
                 target_id=poster.id, details={"old_picture": poster.reedit_old_pid})
    db.commit()
    return JSONResponse({"ok": True, "stage": RE.stage(db, poster)})


@router.post("/api/reedit/cancel", dependencies=[TRAVEL_ONLY])
def api_reedit_cancel(request: Request, payload: dict = Body(...),
                      admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    """Give up a re-edit before anything was redone."""
    poster = _reedit_poster(request, admin, db, payload.get("poster_id"))
    why = RE.cancel(db, poster)
    if why:
        raise HTTPException(409, why)
    log_activity(db, user=admin, action="reedit_cancel", target_type="saved_poster",
                 target_id=poster.id, details={})
    db.commit()
    return JSONResponse({"ok": True})


@router.get("/api/reedit/download/{poster_id}")
def api_reedit_download(poster_id: int, request: Request,
                        admin: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    """DOWNLOAD the new print file of a re-edited poster, to swap on the
    shop by hand. Only once it is approved: before that there is no print
    file, and a half-decided picture must not reach the shop."""
    from fastapi.responses import Response
    from ..storage_remote import StorageError, read_bytes
    poster = _reedit_poster(request, admin, db, poster_id)
    if RE.stage(db, poster) != "ready":
        raise HTTPException(409, "There is no approved new picture to download yet.")
    new = RE.current_picture(db, poster)
    if not new.storage_path:
        raise HTTPException(409, "The new picture has no print file yet. Approve it again.")
    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    try:
        data = read_bytes(db, new.storage_path, project=P.project_for_title(db, title))
    except StorageError as e:
        raise HTTPException(502, f"Could not fetch the file: {e}")
    live = (db.query(UploadTracking.remote_title)
              .filter(UploadTracking.saved_poster_id == poster.id,
                      UploadTracking.status == "uploaded").first())
    name = (live[0] if live and live[0] else
            new.storage_path.rsplit("/", 1)[-1].rsplit(".", 1)[0])
    ext = new.storage_path.rsplit(".", 1)[-1].lower()
    safe = re.sub(r"[^A-Za-z0-9 ,._()-]+", "", name).strip() or f"poster_{poster.id}"
    return Response(content=data,
                    media_type="image/png" if ext == "png" else "image/jpeg",
                    headers={"Content-Disposition":
                             f'attachment; filename="{safe}.{ext}"'})


@router.post("/api/reedit/replaced", dependencies=[TRAVEL_ONLY])
def api_reedit_replaced(request: Request, payload: dict = Body(...),
                        admin: User = Depends(require_admin),
                        db: Session = Depends(get_db)):
    """REPLACED ON FAA: the owner swapped the picture on the shop himself.
    The listing record moves onto the new picture, the re-edit ends, and the
    old picture's files are deleted from the Storage Box (after the commit,
    so a Storage Box having a moment cannot undo his tick; leftovers show in
    Diagnostics as orphan files)."""
    poster = _reedit_poster(request, admin, db, payload.get("poster_id"))
    old_pid = poster.reedit_old_pid
    why, doomed = RE.replaced(db, poster)
    if why:
        raise HTTPException(409, why)
    new = RE.current_picture(db, poster)
    log_activity(db, user=admin, action="reedit_replaced", target_type="saved_poster",
                 target_id=poster.id,
                 details={"old_picture": old_pid, "new_picture": new.id if new else None,
                          "files": doomed})
    db.commit()
    removed = 0
    if doomed:
        from ..storage_remote import delete_paths
        from ..review_cache import clear as _clear_cache
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        removed = delete_paths(db, doomed, project=P.project_for_title(db, title))
        _clear_cache(doomed)
    return JSONResponse({"ok": True, "files_removed": removed})


# ═══════════════════════════════════════════════════════════════════════════
#  SETTINGS  (processing + upload, incl. JSX and selectors)
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/api/search_cache/clear", dependencies=[TRAVEL_ONLY])
def api_clear_search_cache(
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Forget every stored search result (owner's request, 2026-09-06).

    The cache exists to stop the same query spending the Brave quota twice,
    but while the owner is EXPERIMENTING with wording he sometimes wants
    the same button to genuinely re-ask. Editing a phrasing already misses
    the cache (the key is the words); this is for re-running the SAME
    words. All rows, all projects: the cache is cheap to refill and a
    partial clear would need explaining on the screen.
    """
    from ..models import SearchCache
    n = db.query(SearchCache).delete(synchronize_session=False)
    log_activity(db, user=admin, action="search_cache_cleared",
                 target_type="pipeline", target_id=None, details={"rows": n})
    db.commit()
    return JSONResponse({"ok": True, "cleared": n})


@router.get("/api/settings")
def api_get_settings(
    request: Request,
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Every knob with its effective value, plus the code defaults so the UI can
    show "modified" badges and offer a per-field reset.
    """
    project = _project(request, admin, db, project_id)
    effective = P.all_settings(db, project=project)

    # Secrets are NEVER sent to the browser. Two reasons, one of which was a
    # real bug: the field rendered the stored value back into the form, so
    # re-saving the panel encrypted the already-encrypted string a second time
    # and the key silently stopped working. And a credential that never leaves
    # the server cannot leak from a screenshot or a shoulder.
    #
    # The UI shows an empty box plus "a value is saved", and a blank
    # submission means "leave it alone" (see api_set_settings).
    for key in SECRET_KEYS:
        if key in effective:
            effective[key] = ""

    # Which keys have an explicit override, and at what scope — this is what
    # lets the UI distinguish "inherited" from "set for this project".
    overrides = {}
    for key in P.DEFAULTS:
        global_row = db.query(P.AppSetting).filter_by(key=f"{P.SETTINGS_ROOT}.{key}").first()
        project_row = db.query(P.AppSetting).filter_by(
            key=f"{P.SETTINGS_ROOT}.{project.slug}.{key}").first()
        overrides[key] = {
            "global": global_row is not None,
            "project": project_row is not None,
            # For secrets the UI cannot tell "set" from "empty" by looking at
            # the value, because it never receives it.
            "has_value": bool(
                (project_row and project_row.value) or (global_row and global_row.value)
            ) if key in SECRET_KEYS else None,
        }

    return JSONResponse({
        "ok": True,
        "project": {"id": project.id, "slug": project.slug, "name": project.name},
        "settings": effective,
        "defaults": P.DEFAULTS,
        "overrides": overrides,
        "script_version": P.script_version(db, project=project),
        # Whose Storage Box sign-in is REALLY used: a project with no host
        # of its own uses travel's (storage_remote._settings). The panel
        # read NOT SET for the quote posters while every file went to
        # travel's box (owner, 2026-12-08).
        "storage_sign_in": _storage_sign_in(db, project),
        # The quote posters' Settings hide what does nothing there.
        "quotes_mode": not P.project_has_sourcing(project),
    })


def _storage_sign_in(db: Session, project) -> dict:
    from ..storage_remote import sign_in_source
    try:
        return sign_in_source(db, project)
    except Exception as e:                      # noqa: BLE001 — never 500 the settings
        return {"source": "unknown", "error": str(e)}


@router.post("/api/settings")
def api_set_settings(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Persist one or more settings.

    `scope` decides whether the change is global or project-specific — the
    mechanism that lets the celebrity niche override just its JSX and keyword
    list while inheriting everything else.

    Unknown keys are rejected by pipeline.set_setting() rather than silently
    stored, which is what keeps a UI typo from becoming a runtime mystery.
    """
    updates = payload.get("settings") or {}
    if not isinstance(updates, dict) or not updates:
        raise HTTPException(400, "settings object is required.")

    scope = payload.get("scope", "global")
    project = _project(request, admin, db, payload.get("project_id"))
    target = project if scope == "project" else None

    applied = []
    changed = []       # which keys really moved — the Usage tab marks them
    for key, value in updates.items():
        try:
            if key not in SECRET_KEYS and key in P.DEFAULTS:
                before = P.get_setting(db, key, project=target)
            if key in SECRET_KEYS and value:
                # A blank submission means "leave it alone", not "erase it" —
                # the form renders secrets masked, so an untouched field
                # arrives empty and must not wipe a working credential.
                value = P.encrypt_secret(str(value))
            elif key in SECRET_KEYS and not value:
                applied.append(f"{key} (unchanged)")
                continue
            P.set_setting(db, key, value, project=target, by=admin.username)
            if key not in SECRET_KEYS and key in P.DEFAULTS:
                db.flush()
                if str(P.get_setting(db, key, project=target)) != str(before):
                    changed.append(key)
        except (KeyError, ValueError) as e:
            # KeyError: unknown key. ValueError: a number box holding a
            # non-number — refused at the door so it can never 500 one of
            # the twenty pages that read it with int() later.
            raise HTTPException(400, str(e))
        applied.append(key)

    # Two keys on one screen must differ — checked over the whole save, so a
    # swap goes through and a clash already stored can be fixed (v287).
    db.flush()
    clash = P.key_clash(db, updates.keys(), project=project)
    if clash:
        db.rollback()
        raise HTTPException(400, clash)

    log_activity(db, user=admin, action="pipeline_settings", target_type="pipeline",
                 details={"keys": applied, "changed": changed, "scope": scope,
                          "project": project.slug})
    db.commit()
    return JSONResponse({
        "ok": True, "applied": applied,
        "script_version": P.script_version(db, project=project),
    })


@router.post("/api/settings/reset")
def api_reset_setting(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Drop an override so the next tier down (global, then code default) applies."""
    key = payload.get("key")
    if not key:
        raise HTTPException(400, "key is required.")
    scope = payload.get("scope", "global")
    project = _project(request, admin, db, payload.get("project_id"))
    target = project if scope == "project" else None
    # What is about to be removed goes into the log, so a reset pressed by
    # mistake — on a prompt that took him days to write — can be undone by
    # reading it back (v270).
    slug = target.slug if target is not None and key not in P.SITE_WIDE else None
    row = P._setting_row(db, f"{P.SETTINGS_ROOT}.{slug}.{key}" if slug
                         else f"{P.SETTINGS_ROOT}.{key}")
    previous = row.value if row is not None else None
    P.clear_setting(db, key, project=target)
    # A reset brings back the default, which can clash with a key set since.
    db.flush()
    clash = P.key_clash(db, [key], project=project)
    if clash:
        db.rollback()
        raise HTTPException(400, clash)
    # A settings change is exactly what you want to find when behaviour
    # changes and nobody remembers touching anything.
    log_activity(db, user=admin, action="setting_reset", target_type="setting",
                 details={"key": key, "scope": scope,
                          "project": project.slug if project and scope == "project" else None,
                          "previous": previous})
    db.commit()
    return JSONResponse({"ok": True})


@router.get("/api/settings/script_preview")
def api_script_preview(
    request: Request,
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The JSX exactly as the node will receive it, with numeric placeholders
    substituted. Lets you confirm a template edit produced valid-looking
    script before spending a Photoshop run on it.
    """
    project = _project(request, admin, db, project_id)
    return JSONResponse({
        "ok": True,
        "script": P.render_process_script(db, project=project),
        "version": P.script_version(db, project=project),
    })


# ═══════════════════════════════════════════════════════════════════════════
#  UPLOAD ACCOUNTS
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/accounts")
def api_accounts(
    request: Request,
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    project = _project(request, admin, db, project_id)
    out = []
    for account in P.accounts_for_project(db, project.id):
        stats = {
            status: count for status, count in
            db.query(UploadTracking.status, func.count(UploadTracking.id))
              .filter(UploadTracking.account_id == account.id,
                      UploadTracking.project_id == project.id)
              .group_by(UploadTracking.status)
              .all()
        }
        out.append({
            **P.account_payload(db, account),          # never includes password
            "quota": P.account_quota(db, account),
            "available": P.account_is_available(account),
            # WHY AN ACCOUNT IS QUIET, not just that it is. Without this the
            # gap looks exactly like a fault: quota not used up, account not
            # paused, and nothing uploading. "A working feature that looks
            # like a fault is a bad feature."
            "gap": _gap_for_screen(P.upload_gap_state(db, account)),
            "run": _run_for_screen(P.upload_run_state(db, account)),
            "stats": stats,
        })
    return JSONResponse({"ok": True, "accounts": out})


def _gap_for_screen(state: dict) -> dict:
    """
    The upload gap in words a person can act on, with LOCAL times.

    The state itself carries UTC datetimes, because a duration must be
    compared in one clock. A screen needs the opposite — the time on the
    wall where the owner is — so the conversion happens here, once, rather
    than in each place that draws it.
    """
    return {
        "on": bool(state.get("on")),
        "waiting": bool(state.get("waiting")),
        "hours": state.get("hours") or 0,
        "minutes_left": state.get("minutes_left") or 0,
        "ready_at": (fmt_local(state["ready_at"], "%H:%M")
                     if state.get("ready_at") else ""),
        "last_at": (fmt_local(state["last_at"], "%Y-%m-%d %H:%M")
                    if state.get("last_at") else ""),
    }


def _run_for_screen(state: dict) -> dict:
    """The daily upload run (v308) in local times, for both account rows."""
    return {
        "on": bool(state.get("on")),
        "at": state.get("at") or "",
        "open": bool(state.get("open")),
        "opens_now": bool(state.get("opens_now")),
        "closes_at": (fmt_local(state["closes_at"], "%H:%M")
                      if state.get("closes_at") else ""),
    }


@router.get("/api/accounts/available")
def api_accounts_available(
    request: Request,
    project_id: Optional[int] = None,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Accounts that exist but are NOT yet attached to this project.

    This is the list behind ADD EXISTING ACCOUNT. Its whole reason for
    existing is that the same FineArtAmerica account carries both niches:
    without it the only way to upload MUSIK through the account already
    serving movies was to create it a second time, which meant two Chrome
    profiles, two copies of the password, and a daily limit the marketplace
    applies once being counted twice.
    """
    project = _project(request, admin, db, project_id)
    attached = {a.id for a in P.accounts_for_project(db, project.id)}

    out = []
    for account in db.query(UploadAccount).order_by(UploadAccount.name).all():
        if account.id in attached:
            continue
        others = [
            n for (n,) in db.query(Project.name)
                            .join(AccountProject,
                                  AccountProject.project_id == Project.id)
                            .filter(AccountProject.account_id == account.id).all()
        ]
        out.append({
            "id": account.id,
            "name": account.name,
            "target_site": account.target_site,
            "email": account.email,
            "banned": bool(account.banned_at),
            # So the picker can say "already used by MUSIK" rather than
            # presenting an account with no context.
            "used_by": others,
        })
    return JSONResponse({"ok": True, "accounts": out, "project": project.name})


@router.post("/api/accounts/{account_id}/attach")
def api_attach_account(
    account_id: int,
    request: Request,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Let this project upload through an account that already exists.

    Deliberately does NOT queue the back catalogue — same rule as creating an
    account. Attaching is a safe, reversible act; use REQUEUE BACK CATALOGUE
    when you actually want the existing work sent there.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")
    if account.banned_at is not None:
        raise HTTPException(400, f"{account.name} is banned — attaching it "
                                 f"would queue work that can never upload.")

    project = _project(request, admin, db, payload.get("project_id"))
    added = P.attach_account(db, account_id=account_id, project_id=project.id,
                             by=admin.username)
    if added:
        log_activity(db, user=admin, action="pipeline_account_attached",
                     target_type="upload_account", target_id=account_id,
                     details={"project": project.name, "name": account.name})
    db.commit()
    return JSONResponse({"ok": True, "attached": added})


@router.post("/api/accounts/{account_id}/detach")
def api_detach_account(
    account_id: int,
    request: Request,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stop sending THIS project's work to this account.

    The account, its credentials and its entire upload history all survive —
    this is not a delete. Anything already queued for the pair is left in
    place rather than removed, because a half-finished set that silently
    disappeared would be unexplainable a week later. It simply stops being
    handed out, because the dispatcher only walks attached accounts.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")

    project = _project(request, admin, db, payload.get("project_id"))
    queued = (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.account_id == account_id,
                  UploadTracking.project_id == project.id,
                  UploadTracking.status.in_(("pending", "failed")))
          .scalar() or 0
    )
    removed = P.detach_account(db, account_id=account_id, project_id=project.id)
    if removed:
        log_activity(db, user=admin, action="pipeline_account_detached",
                     target_type="upload_account", target_id=account_id,
                     details={"project": project.name, "name": account.name,
                              "left_queued": queued})
    db.commit()
    return JSONResponse({"ok": True, "detached": removed, "left_queued": queued})


def _daily_limit(value) -> int:
    """
    The daily upload limit the owner typed. Only a BLANK means the default.

    `int(value or 100)` turned a deliberate 0 into 100: the owner set 0 to
    hold uploads back while building up a stock of pictures, and the account
    saved as 100 (2026-10-29; fixed in v281). The page had been fixed for
    the same mistake earlier, and the server still undid it.
    """
    if value is None or str(value).strip() == "":
        return 100
    return max(0, int(value))


def _rotation_order(value) -> int:
    """The account's turn in the rotation. Only a BLANK means the default:
    0 is a real place in the order (first), which `or 100` moved to the
    back (v287). The page already keeps it (`??`, numOr)."""
    if value is None or str(value).strip() == "":
        return 100
    return int(value)


@router.post("/api/accounts")
def api_create_account(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Create a marketplace account.

    The password is Fernet-encrypted immediately and only ever decrypted for
    an authenticated worker node. Creating an account does NOT retroactively
    queue the back catalogue — use /api/accounts/{id}/requeue for that, so
    adding an account is a safe, reversible act.
    """
    name = (payload.get("name") or "").strip()
    email = (payload.get("email") or "").strip()
    password = payload.get("password") or ""
    if not name or not email or not password:
        raise HTTPException(400, "name, email and password are required.")

    # `attach_to_project` false means an earn-only account: it will appear on
    # Earnings and nothing will ever be uploaded to it. That is how the
    # TeePublic accounts are added.
    attach = payload.get("attach_to_project", True)
    project = _project(request, admin, db, payload.get("project_id")) if attach else None

    # An account name is unique per MARKETPLACE now, not per project. It used
    # to be per project, which is exactly what forced the same FineArtAmerica
    # account to be created twice under two names.
    target_site = (payload.get("target_site") or "fineartamerica").strip().lower()
    # Rejected loudly rather than stored. An unknown marketplace name creates
    # an account that nothing can read, that appears in no total, and that
    # gives no clue why — the worst kind of failure for a value you typed by
    # hand.
    if target_site not in P.MARKETPLACES:
        raise HTTPException(
            400, f"'{target_site}' is not a marketplace this app knows. "
                 f"Use one of: {', '.join(P.MARKETPLACES)}.")

    if db.query(UploadAccount).filter_by(target_site=target_site, name=name).first():
        raise HTTPException(
            400, f"An account named '{name}' already exists on {target_site}. "
                 f"Use ADD EXISTING ACCOUNT to attach it to this project "
                 f"instead of creating a second copy.")

    account = UploadAccount(
        project_id=project.id if project else None,
        name=name,
        target_site=target_site,
        email=email,
        password_enc=P.encrypt_secret(password),
        profile_url=(payload.get("profile_url") or "").strip() or None,
        chrome_profile_dir=(payload.get("chrome_profile_dir") or "").strip() or None,
        daily_limit=_daily_limit(payload.get("daily_limit")),
        rotation_order=_rotation_order(payload.get("rotation_order")),
        rotation_size=(int(payload["rotation_size"])
                       if payload.get("rotation_size") else None),
        is_enabled=1 if payload.get("is_enabled", True) else 0,
        timing_json=json.dumps(payload["timings"]) if payload.get("timings") else None,
        selectors_json=json.dumps(payload["selectors"]) if payload.get("selectors") else None,
        created_by=admin.username,
    )
    db.add(account)
    db.flush()
    if project is not None:
        P.attach_account(db, account_id=account.id, project_id=project.id,
                         by=admin.username)
    log_activity(db, user=admin, action="pipeline_account_created",
                 target_type="upload_account", target_id=account.id,
                 details={"name": name, "target": account.target_site})
    db.commit()
    return JSONResponse({"ok": True, "account_id": account.id})


@router.post("/api/accounts/{account_id}")
def api_update_account(
    account_id: int,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Update an account. A blank/absent password leaves the stored one intact,
    so editing timings doesn't require retyping credentials.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")

    if payload.get("name"):
        account.name = payload["name"].strip()
    if payload.get("email"):
        account.email = payload["email"].strip()
    if payload.get("password"):
        account.password_enc = P.encrypt_secret(payload["password"])
    if "profile_url" in payload:
        account.profile_url = (payload.get("profile_url") or "").strip() or None
    if "chrome_profile_dir" in payload:
        account.chrome_profile_dir = (payload.get("chrome_profile_dir") or "").strip() or None
    if "target_site" in payload and payload["target_site"]:
        account.target_site = payload["target_site"].strip()
    if "daily_limit" in payload:
        account.daily_limit = _daily_limit(payload["daily_limit"])
    if "rotation_order" in payload:
        account.rotation_order = _rotation_order(payload["rotation_order"])
    if "rotation_size" in payload:
        account.rotation_size = (int(payload["rotation_size"])
                                 if payload["rotation_size"] else None)
    if "is_enabled" in payload:
        account.is_enabled = 1 if payload["is_enabled"] else 0
    if "timings" in payload:
        account.timing_json = json.dumps(payload["timings"]) if payload["timings"] else None
    if "selectors" in payload:
        account.selectors_json = json.dumps(payload["selectors"]) if payload["selectors"] else None

    log_activity(db, user=admin, action="pipeline_account_updated",
                 target_type="upload_account", target_id=account.id)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/accounts/{account_id}/resume")
def api_resume_account(
    account_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Clear a pause set by the node after a bot-check or login failure."""
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")
    account.paused_until = None
    account.pause_reason = None
    log_activity(db, user=admin, action="pipeline_account_resumed",
                 target_type="upload_account", target_id=account.id)
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/run_mode")
def api_set_run_mode(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stop or resume this project's pipeline.

    'drain' and 'halt' both stop NEW work being handed out and both let work
    already claimed finish — the difference is only what the dashboard tells
    you, and that difference matters at 2am when you are trying to remember
    whether you stopped this on purpose.

    There is no mode that abandons work in flight. An image mid-generation
    has already been paid for and an image mid-upload is halfway into a form;
    stopping the intake and waiting a few minutes is always cheaper than
    unpicking either.
    """
    mode = str(payload.get("mode") or "run").strip()
    if mode not in ("run", "drain", "halt"):
        raise HTTPException(400, "mode must be run, drain or halt.")

    project = _project(request, admin, db, payload.get("project_id"))
    reason = (payload.get("reason") or "").strip()

    P.set_setting(db, "run_mode", mode, project=project, by=admin.username)
    P.set_setting(db, "run_mode_reason",
                  "" if mode == "run" else reason, project=project, by=admin.username)

    log_activity(db, user=admin, action="pipeline_run_mode", target_type="pipeline",
                 details={"mode": mode, "reason": reason, "project": project.slug})
    db.commit()

    # What is still out there, so the UI can say "draining — 3 to go" rather
    # than implying everything has already stopped.
    in_flight = (
        db.query(func.count(SavedPoster.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "processing",
                  SavedPoster.deleted_at.is_(None), _title_scope(db, project))
          .scalar() or 0
    ) + (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.status == "uploading",
                  UploadTracking.project_id == project.id)
          .scalar() or 0
    )
    return JSONResponse({"ok": True, "mode": mode, "in_flight": in_flight})


@router.post("/api/accounts/{account_id}/ban")
def api_ban_account(
    account_id: int,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Record that a marketplace has closed this account.

    This is the destructive one, and the destruction has already happened
    elsewhere — the button only makes the database agree with reality. What
    it changes is that several thousand rows stop claiming to be live on a
    site where the listings no longer exist.

    A reason is required. In a year the only thing distinguishing "banned for
    copyright" from "banned for uploading too fast" will be this field, and
    they lead to completely different decisions about the replacement.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")
    if account.banned_at is not None:
        raise HTTPException(400, f"{account.name} is already marked banned.")

    reason = (payload.get("reason") or "").strip()
    if not reason:
        raise HTTPException(400, "A reason is required — it is the only record of why.")

    counts = P.ban_account(db, account, reason=reason, by=admin.username)
    log_activity(db, user=admin, action="pipeline_account_banned",
                 target_type="upload_account", target_id=account.id,
                 details={"reason": reason, **counts})
    db.commit()
    return JSONResponse({"ok": True, "account": account.name, **counts})


@router.post("/api/accounts/{account_id}/handover")
def api_handover_account(
    account_id: int,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Rebuild a banned account's catalogue on a replacement account.

    Separate from the ban on purpose: the replacement usually does not exist
    yet when the ban is discovered, and forcing both decisions at once would
    mean either delaying the ban or picking the wrong destination.

    Safe to run more than once — the underlying requeue skips images the
    target already has a row for, so a second press adds only what is new.
    """
    replacement_id = payload.get("replacement_id")
    if not replacement_id:
        raise HTTPException(400, "replacement_id is required.")

    try:
        counts = P.hand_over_account(db, dead_id=account_id,
                                     replacement_id=int(replacement_id))
    except ValueError as e:
        raise HTTPException(400, str(e))

    log_activity(db, user=admin, action="pipeline_account_handover",
                 target_type="upload_account", target_id=account_id,
                 details={"replacement_id": replacement_id, **counts})
    db.commit()
    return JSONResponse({"ok": True, **counts})


@router.post("/api/accounts/{account_id}/requeue")
def api_requeue_account(
    account_id: int,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Queue the processed back catalogue onto this account — the ban-recovery
    path.

    Pass `source_account_id` to mirror only what a specific dead account had
    live, so a replacement rebuilds exactly that catalogue. No reprocessing
    happens: everything is already in storage.
    """
    try:
        created = P.requeue_for_account(
            db, account_id=account_id,
            source_account_id=payload.get("source_account_id"),
        )
    except ValueError as e:
        raise HTTPException(404, str(e))
    log_activity(db, user=admin, action="pipeline_account_requeued",
                 target_type="upload_account", target_id=account_id,
                 details={"queued": created})
    db.commit()
    return JSONResponse({"ok": True, "queued": created})


@router.post("/api/accounts/{account_id}/delete")
def api_delete_account(
    account_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Delete an account, and release the work that was queued against it.

    FINISHED history is preserved — uploaded / removed / skipped rows are the
    record of what went live where, and that record is what makes rebuilding
    onto a replacement account possible.

    UNFINISHED rows are discarded, and this is the important half. A queued
    row is only ever handed out by walking the list of live, enabled accounts
    (`claim_upload_batch`), so once its account no longer exists the row can
    never be claimed by anything — while the poster it belongs to sits at
    'uploading' forever, counted as in-flight on the funnel. Deleting an
    account to re-add it therefore used to strand every design that had
    reached the upload stage, permanently and silently.

    The posters go back to 'processed', which is the state the greenlight and
    REQUEUE BACK CATALOGUE paths both seed from, so adding the replacement
    account picks them straight back up.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise HTTPException(404, "Account not found.")
    name = account.name

    unfinished = (
        db.query(UploadTracking)
          .filter(UploadTracking.account_id == account_id,
                  UploadTracking.status.in_(
                      ("pending", "uploading", "failed", P.RELIST_WAITING)))
          .all()
    )
    released = 0
    for row in unfinished:
        poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
        if poster is not None and poster.pipeline_status in ("uploading", "failed_upload"):
            poster.pipeline_status = "processed"
            released += 1
        db.delete(row)

    # ── Earnings rows go with it ─────────────────────────────────────────
    # A ledger row belongs to the ACCOUNT it was read from. Leaving them
    # behind was how deleting the duplicate FineArtAmerica account would have
    # left its 70 sales in the totals forever — every figure on the Earnings
    # page double-counted, with nothing on screen to explain it.
    #
    # Safe to delete rather than soft-delete: unlike a poster, nothing here is
    # our own work. It is a copy of a page on someone else's site and one
    # READ NOW brings it all back.
    ledger_rows = (
        db.query(LedgerEntry)
          .filter(LedgerEntry.account_id == account_id).delete()
    )
    # NOTE: title aliases are deliberately NOT deleted. An alias belongs to a
    # MARKETPLACE, not to an account — another account on the same site still
    # needs it, and re-teaching those matches by hand would be real work lost.

    # Which projects it served, and anything pointing at it.
    db.query(AccountProject).filter(
        AccountProject.account_id == account_id).delete()
    db.query(UploadAccount).filter(
        UploadAccount.replaced_by_id == account_id
    ).update({"replaced_by_id": None}, synchronize_session=False)

    # ── Ask the node to remove this account's Chrome profile ─────────────
    #
    # The website cannot reach the node's disk, so this is a job like any
    # other. Queued BEFORE the row disappears, because the folder name is
    # derived from the account's id and name and there is no way to work it
    # out afterwards.
    #
    # Deliberately names one folder rather than telling the node to tidy up.
    # The worst this can do is leave a folder behind — which is where things
    # already stood — whereas "delete anything that looks unused" could wipe
    # live sessions if it were ever told the wrong thing.
    P.create_job(db, kind="profile_cleanup", requested_by=admin.username,
                 payload={"account_id": account_id, "name": name,
                          "chrome_profile_dir": account.chrome_profile_dir or ""})

    db.delete(account)
    log_activity(db, user=admin, action="pipeline_account_deleted",
                 target_type="upload_account", target_id=account_id,
                 details={"name": name,
                          "queued_rows_discarded": len(unfinished),
                          "posters_released": released,
                          "earnings_rows_removed": ledger_rows})
    db.commit()
    return JSONResponse({"ok": True, "released": released,
                         "discarded": len(unfinished),
                         "earnings_removed": ledger_rows})


# ═══════════════════════════════════════════════════════════════════════════
#  FAILURES
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/api/inflight/release")
def api_release_inflight(
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Hand claimed work back to the queue immediately.

    The dispatcher reaps stale claims automatically, but only after
    `claim_timeout_min` AND only when a node next asks for work. If you close
    the agent window mid-batch — or a node dies — those items sit visibly
    "processing" with nothing working on them until both conditions are met.
    Waiting 45 minutes to undo a Ctrl+C is not a reasonable operator
    experience, so this releases them on demand.

    Safe by construction: it only touches rows still in a *claimed* state
    (processing / uploading). Anything that actually completed has already
    moved on and is left alone.

    Pass `all_stale: true` to release everything past the timeout, or explicit
    `poster_ids` / `tracking_ids`.
    """
    released_posters = released_uploads = 0
    in_batch = 0
    now = datetime.utcnow()

    if payload.get("all_stale"):
        timeout = int(P.get_setting(db, "claim_timeout_min"))
        cutoff = now - timedelta(minutes=timeout)
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.pipeline_status == "processing",
                      SavedPoster.claimed_at.isnot(None),
                      SavedPoster.claimed_at < cutoff)
              .all()
        )
        rows = (
            db.query(UploadTracking)
              .filter(UploadTracking.status == "uploading",
                      UploadTracking.claimed_at.isnot(None),
                      UploadTracking.claimed_at < cutoff)
              .all()
        )
        # Never a live node's work: releasing what it is still uploading
        # lets the next claim hand the same picture out twice. The same
        # rule the reaper uses (P.claim_is_stale).
        live = P.live_claim_nodes(db, cutoff)
        posters = [p for p in posters
                   if P.claim_is_stale(p.claimed_at, p.claimed_by, cutoff, live)]
        rows = [r for r in rows
                if P.claim_is_stale(r.claimed_at, r.claimed_by, cutoff, live)]
    else:
        poster_ids = payload.get("poster_ids") or []
        tracking_ids = payload.get("tracking_ids") or []
        if not poster_ids and not tracking_ids:
            raise HTTPException(400, "Provide poster_ids, tracking_ids, or all_stale.")
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.id.in_(poster_ids),
                      SavedPoster.pipeline_status == "processing")
              .all()
        ) if poster_ids else []
        # A picture out at OpenAI in a BATCH is not stuck: it may honestly
        # take 24 hours. Freeing it sends it again — paid twice, and the
        # first answer is dropped as "changed while at OpenAI" (v269). Its
        # way out is STOP on the batch, which puts it back with the mark.
        in_batch = sum(1 for p in posters if (p.claimed_by or "").startswith("batch:"))
        posters = [p for p in posters if not (p.claimed_by or "").startswith("batch:")]
        rows = (
            db.query(UploadTracking)
              .filter(UploadTracking.id.in_(tracking_ids),
                      UploadTracking.status == "uploading")
              .all()
        ) if tracking_ids else []

    for poster in posters:
        # Back to greenlit, not failed — nothing went wrong with the image,
        # it just lost its worker. Attempts are untouched so this can't be
        # used to dodge the retry cap.
        poster.pipeline_status = "greenlit"
        poster.claimed_at = None
        poster.claimed_by = None
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title:
            P.recompute_title_status(db, title)
        released_posters += 1

    for row in rows:
        row.status = "pending"
        row.claimed_at = None
        row.claimed_by = None
        poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
        if poster is not None and poster.pipeline_status == "uploading":
            poster.pipeline_status = "processed"
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                P.recompute_title_status(db, title)
        released_uploads += 1

    log_activity(db, user=admin, action="pipeline_release_claims",
                 target_type="pipeline",
                 details={"posters": released_posters, "uploads": released_uploads})
    db.commit()
    return JSONResponse({
        "ok": True,
        "released_posters": released_posters,
        "released_uploads": released_uploads,
        "left_in_batch": in_batch,
    })


@router.get("/api/failures")
def api_failures(
    request: Request,
    kind: str = Query("upload"),
    project_id: Optional[int] = Query(None),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Failure list with everything needed to diagnose without leaving the page:
    the error text, attempt count, and the failure screenshot the node
    captured at the moment things broke.
    """
    project = _project(request, admin, db, project_id)

    if kind == "processing":
        rows = (
            db.query(SavedPoster, MasterTitle)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(SavedPoster.pipeline_status == "failed_processing",
                      SavedPoster.deleted_at.is_(None),
                      _title_scope(db, project))
              .order_by(SavedPoster.claimed_at.desc().nullslast())
              .limit(200)
              .all()
        )
        max_attempts = int(P.get_setting(db, "process_max_attempts", project=project))
        return JSONResponse({
            "ok": True, "kind": "processing",
            "items": [
                {
                    "poster_id": p.id, "master_id": t.id,
                    "title": t.title, "year": t.year,
                    "filename": p.filename,
                    "attempts": p.process_attempts,
                    "exhausted": (p.process_attempts or 0) >= max_attempts,
                    "error": p.process_error,
                    "save_date": p.original_save_date.isoformat() if p.original_save_date else None,
                }
                for p, t in rows
            ],
        })

    rows = (
        db.query(UploadTracking, SavedPoster, MasterTitle, UploadAccount)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .join(UploadAccount, UploadTracking.account_id == UploadAccount.id)
          .filter(UploadTracking.status == "failed",
                  UploadTracking.project_id == project.id)
          .order_by(UploadTracking.claimed_at.desc().nullslast())
          .limit(200)
          .all()
    )
    max_attempts = int(P.get_setting(db, "upload_max_attempts", project=project))
    return JSONResponse({
        "ok": True, "kind": "upload",
        "items": [
            {
                "tracking_id": tr.id, "poster_id": p.id, "master_id": t.id,
                "title": t.title, "year": t.year,
                "remote_title": tr.remote_title,
                "account": acc.name, "account_id": acc.id,
                "target_site": tr.target_site,
                "attempts": tr.attempts,
                "exhausted": (tr.attempts or 0) >= max_attempts,
                "error": tr.last_error,
                "screenshot": tr.last_screenshot,
            }
            for tr, p, t, acc in rows
        ],
    })


@router.post("/api/failures/retry")
def api_retry_failures(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Requeue failures. Attempt counters reset, so an exhausted row gets a real
    fresh start after you've fixed whatever broke it.
    """
    kind = payload.get("kind", "upload")

    if kind == "processing":
        poster_ids = payload.get("poster_ids") or []
        if not poster_ids:
            raise HTTPException(400, "poster_ids is required.")
        from ..quotes_view import refuse_quote_posters
        refuse_quote_posters(db, poster_ids)
        # Only a picture that is NOT being painted. Without this, a row
        # ticked on a page that was a few minutes old could take a picture
        # that is out at OpenAI (live or in a batch) and send it again —
        # paid twice — or put a finished one back to be repainted (v269).
        posters = (db.query(SavedPoster)
                     .filter(SavedPoster.id.in_(poster_ids),
                             SavedPoster.pipeline_status.in_(("failed_processing", "greenlit")))
                     .all())
        for poster in posters:
            poster.pipeline_status = "greenlit"
            poster.process_attempts = 0
            poster.process_error = None
            poster.claimed_at = None
            poster.claimed_by = None
            # Named by hand: painted even while Step 1 is off (v266).
            poster.paint_requested_at = datetime.utcnow()
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                P.recompute_title_status(db, title)
        # This branch used to return without a log line, while the upload
        # branch below has always written one — a state change with no
        # record (found 2026-09-14 while adding the repaint button).
        log_activity(db, user=admin, action="pipeline_retry", target_type="pipeline",
                     details={"kind": "processing", "count": len(posters),
                              "poster_ids": poster_ids})
        db.commit()
        return JSONResponse({"ok": True, "requeued": len(posters),
                             "left_alone": len(set(poster_ids)) - len(posters)})

    tracking_ids = payload.get("tracking_ids") or []
    if not tracking_ids:
        raise HTTPException(400, "tracking_ids is required.")
    count = P.retry_uploads(db, tracking_ids)
    log_activity(db, user=admin, action="pipeline_retry", target_type="pipeline",
                 details={"kind": kind, "count": count})
    db.commit()
    return JSONResponse({"ok": True, "requeued": count})


@router.post("/api/failures/skip")
def api_skip_failures(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Permanently exclude items from the pipeline — for images that genuinely
    shouldn't be published rather than ones that failed transiently.
    """
    if payload.get("tracking_ids"):
        rows = (
            db.query(UploadTracking)
              .filter(UploadTracking.id.in_(payload["tracking_ids"]))
              .all()
        )
        for row in rows:
            row.status = "skipped"
            row.claimed_at = None
            row.claimed_by = None
        # RETRY next door logs and this did not — and this is the one that
        # cannot be undone. Without a record, "why was this never uploaded"
        # has no answer at all.
        log_activity(db, user=admin, action="pipeline_skip", target_type="pipeline",
                     details={"kind": "upload", "count": len(rows),
                              "tracking_ids": payload["tracking_ids"][:50]})
        db.commit()
        return JSONResponse({"ok": True, "skipped": len(rows)})

    if payload.get("poster_ids"):
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.id.in_(payload["poster_ids"]))
              .all()
        )
        for poster in posters:
            poster.pipeline_status = "skipped"
            poster.claimed_at = None
            poster.claimed_by = None
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                P.recompute_title_status(db, title)
        log_activity(db, user=admin, action="pipeline_skip", target_type="pipeline",
                     details={"kind": "process", "count": len(posters),
                              "poster_ids": payload["poster_ids"][:50]})
        db.commit()
        return JSONResponse({"ok": True, "skipped": len(posters)})

    raise HTTPException(400, "Provide tracking_ids or poster_ids.")


@router.post("/api/failures/mark_removed")
def api_mark_removed(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Record a marketplace takedown (copyright/DMCA).

    Distinct from 'failed' because it's a permanent outcome for that account
    and must not be retried — but the processed file stays in storage so the
    image can still be listed elsewhere.
    """
    tracking_ids = payload.get("tracking_ids") or []
    if not tracking_ids:
        raise HTTPException(400, "tracking_ids is required.")
    count = P.mark_removed(db, tracking_ids, reason=payload.get("reason", ""))
    log_activity(db, user=admin, action="pipeline_mark_removed",
                 target_type="pipeline", details={"count": count})
    db.commit()
    return JSONResponse({"ok": True, "marked": count})


@router.get("/api/artifacts")
def api_artifacts(
    limit: int = 40,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The newest screenshots and page dumps, newest first.

    A plain listing of the folder, deliberately, rather than a lookup keyed on
    an upload row. Evidence is captured by anything that drives a browser —
    including an earnings read for an account attached to no project — and
    those were being written to disk with nothing on any screen pointing at
    them. A file nobody can find is a file that was not really saved.
    """
    base = (WORKSPACE_DIR / "_pipeline_artifacts").resolve()
    if not base.is_dir():
        return JSONResponse({"ok": True, "artifacts": []})

    rows = []
    for kind_dir in base.iterdir():
        if not kind_dir.is_dir():
            continue
        for f in kind_dir.iterdir():
            if not f.is_file():
                continue
            try:
                stat = f.stat()
            except OSError:
                continue
            rows.append({
                "kind": kind_dir.name,
                "name": f.name,
                "path": f"_pipeline_artifacts/{kind_dir.name}/{f.name}",
                "bytes": stat.st_size,
                "when": datetime.utcfromtimestamp(stat.st_mtime).isoformat(),
            })

    rows.sort(key=lambda r: r["when"], reverse=True)
    return JSONResponse({"ok": True, "artifacts": rows[:max(1, min(limit, 200))]})


@router.get("/api/artifact")
def api_artifact(
    path: str = Query(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Serve a failure screenshot / page dump.

    Confined to the artifacts directory and resolved before comparison, so a
    crafted `path` can't escape into the rest of the filesystem.
    """
    base = (WORKSPACE_DIR / "_pipeline_artifacts").resolve()
    target = (WORKSPACE_DIR / path).resolve()
    if not str(target).startswith(str(base)):
        raise HTTPException(403, "Path outside the artifact directory.")
    if not target.is_file():
        raise HTTPException(404, "Artifact not found.")
    return FileResponse(target)


# ═══════════════════════════════════════════════════════════════════════════
#  TEST & DEBUG
# ═══════════════════════════════════════════════════════════════════════════

# NOTE: the two literal /api/test routes below MUST stay above
# /api/test/{kind}. FastAPI matches in declaration order, so the
# wildcard would otherwise capture "gpt_process" as a kind and reject
# it as invalid — a 400 that reads like the test is broken.
@router.post("/api/test/gpt_process", dependencies=[TRAVEL_ONLY])
def api_test_gpt_process(
    request: Request,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Run the image model on ONE image, right now, and hand back the result.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS NOT /api/test/process
    ════════════════════════════════════════════════════════════════════════
    That one queues a job for the Windows node, because Photoshop lives
    there. Generation lives HERE, in this process. Routing a GPT test through
    the node queue would mean waiting for a machine that has no part in the
    stage being tested — and would report "no node available" as though the
    thing you were testing were broken.

    So it runs inline and answers in one request. Roughly 60 seconds, which
    is why the browser is told not to give up early.

    ════════════════════════════════════════════════════════════════════════
    WHAT IT DELIBERATELY DOES NOT DO
    ════════════════════════════════════════════════════════════════════════
    No ProcessedImage row, no change to the poster's state, no review-gate
    entry. Output goes under a `_tests/` prefix. You can run it fifty times
    on the same image while tuning the prompt and the pipeline neither
    notices nor ships any of it.

    It DOES record the spend, because the money is just as real as in a batch
    run and a test that quietly under-reports cost is worse than no test.
    """
    from .. import gpt_images as G
    from ..config import WORKSPACE_DIR
    from ..imagefetch import make_preview, upscale_to_width
    from ..storage_remote import StorageError, write_bytes
    from ..utils import saved_poster_path

    poster_id = payload.get("poster_id")
    if not poster_id:
        raise HTTPException(400, "poster_id is required.")

    project = _project(request, admin, db, payload.get("project_id"))
    if project.processor != "gpt":
        raise HTTPException(400, f"{project.name} does not use image generation.")

    poster = db.query(SavedPoster).filter_by(id=poster_id).first()
    if poster is None or poster.deleted_at is not None:
        raise HTTPException(404, "No such image.")

    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    if title is None:
        raise HTTPException(404, "That image has no title attached.")
    # A test that silently reaches into another project would be a very
    # confusing way to discover the settings you are tuning are not the ones
    # being applied.
    owner = P.project_for_title(db, title)
    if owner.id != project.id:
        raise HTTPException(400, f"Image {poster_id} belongs to {owner.name}, not {project.name}.")

    lines: list[str] = []

    def emit(msg, level="info"):
        lines.append(f"[{level}] {msg}")

    style_rel = str(P.get_setting(db, "openai_style_image", project=project) or "")
    style = WORKSPACE_DIR / style_rel if style_rel else Path("")
    source = saved_poster_path(poster)
    emit(f"source: {source.name}")

    started = datetime.utcnow()
    try:
        gen = G.generate(db, source=source, style=style, project=project,
                         location=(title.title or ""), log_fn=emit,
                         poster_id=poster.id, purpose="test")
    except G.PermanentFailure as e:
        return JSONResponse({"ok": False, "fatal": True, "kind": e.kind,
                             "categories": getattr(e, "categories", []),
                             "error": str(e), "log": lines}, status_code=200)
    except G.TransientFailure as e:
        return JSONResponse({"ok": False, "fatal": False,
                             "error": str(e), "log": lines}, status_code=200)

    # The commit keeps the token counts G.generate recorded: a test is paid
    # for like any painting, and the Usage tab shows it as "test" (v292).
    db.commit()
    emit(f"generated in {gen.duration_ms} ms, "
         f"{gen.input_tokens} in / {gen.output_tokens} out tokens")

    tmp = WORKSPACE_DIR / "_gpt_tmp" / f"test_{poster.id}.jpg"
    tmp.parent.mkdir(parents=True, exist_ok=True)
    tmp.write_bytes(gen.image_bytes)

    width = int(P.get_setting(db, "upscale_width_px", project=project) or 4000)
    sharpen = int(P.get_setting(db, "upscale_sharpen", project=project) or 0)
    grain = int(P.get_setting(db, "upscale_grain", project=project) or 0)
    quality = int(P.get_setting(db, "upscale_jpeg_quality", project=project) or 92)
    out_w, out_h = upscale_to_width(tmp, width=width, sharpen=sharpen, grain=grain,
                                    quality=quality)
    emit(f"upscaled to {out_w}x{out_h} (sharpen {sharpen}, grain {grain}, quality {quality})")

    preview_tmp = tmp.with_name(f"test_{poster.id}_preview.jpg")
    make_preview(tmp, preview_tmp)

    rel = f"_tests/{project.slug}/{poster.id}.jpg"
    preview_rel = f"_tests/{project.slug}/{poster.id}_preview.jpg"
    stored = True
    try:
        write_bytes(db, rel, tmp.read_bytes(), project=project)
        write_bytes(db, preview_rel, preview_tmp.read_bytes(), project=project)
        emit(f"written to {rel}")
    except StorageError as e:
        # Reported, not raised. The generation worked and you paid for it;
        # a storage problem is a separate finding and shouldn't read as
        # "the prompt failed".
        stored = False
        emit(f"storage failed: {e}", level="error")
    finally:
        tmp.unlink(missing_ok=True)
        preview_tmp.unlink(missing_ok=True)

    return JSONResponse({
        "ok": True,
        "stored": stored,
        "width": out_w, "height": out_h,
        "bytes": len(gen.image_bytes),
        "duration_ms": gen.duration_ms,
        "total_ms": int((datetime.utcnow() - started).total_seconds() * 1000),
        # No cost figure any more — the spend metering was removed in v172.
        # The token counts stay, because they say how big a picture the model
        # chose to make, which is worth seeing on a test.
        "input_tokens": gen.input_tokens, "output_tokens": gen.output_tokens,
        "preview_path": preview_rel if stored else None,
        "log": lines,
    })


@router.post("/api/test/{kind}")
def api_test(
    request: Request,
    kind: str,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Queue a single-stage diagnostic and return its job id to tail.

    This is the answer to "I don't want to run the whole pipeline to find out
    if one fix worked". Each kind exercises exactly one stage on exactly one
    item, using the same settings resolution a real batch would:

      test_download — pull one title's sources to the node
      test_process  — run the current JSX on one image, output to _tests/
      test_upload   — walk one image through login → form → submit,
                      logging each phase, without mutating tracking state

    Test jobs are prioritised over batch work so you get an answer in
    seconds rather than behind a queue.
    """
    if kind not in ("download", "process", "upload"):
        raise HTTPException(400, "kind must be download, process or upload.")

    job_kind = f"test_{kind}"
    project = _project(request, admin, db, payload.get("project_id"))
    if kind != "upload":
        from ..quotes_view import refuse_if_quotes
        refuse_if_quotes(project, f"{kind} stage to test")

    if kind == "download":
        if not payload.get("master_id"):
            raise HTTPException(400, "master_id is required.")
    elif kind == "process":
        if not payload.get("poster_id"):
            raise HTTPException(400, "poster_id is required.")
    else:
        if not payload.get("tracking_id") and not (
            payload.get("poster_id") and payload.get("account_id")
        ):
            raise HTTPException(400, "Provide tracking_id, or poster_id + account_id.")

    job = P.create_job(
        db, kind=job_kind, payload=payload,
        project_id=project.id, requested_by=admin.username,
    )
    P.append_job_log(db, job, f"Queued {job_kind} by {admin.username}")
    db.commit()
    return JSONResponse({"ok": True, "job_id": job.id})


@router.get("/api/test/image")
def api_test_image(
    request: Request,
    path: str = Query(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stream a test output back to the browser.

    Confined to the `_tests/` prefix. Without that check this would be an
    admin-authenticated read of any path on the Storage Box, which is a
    bigger door than a preview button needs.
    """
    from ..storage_remote import read_bytes, StorageError

    clean = (path or "").replace("\\", "/").lstrip("/")
    if not clean.startswith("_tests/") or ".." in clean:
        raise HTTPException(403, "Only test output can be served here.")
    try:
        data = read_bytes(db, clean, project=_project(request, admin, db))
    except StorageError as e:
        raise HTTPException(404, str(e))
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=60"})


@router.get("/api/jobs")
def api_jobs(
    limit: int = Query(25, ge=1, le=100),
    kind: str = Query(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    query = db.query(PipelineJob)
    if kind:
        query = query.filter(PipelineJob.kind == kind)
    jobs = query.order_by(PipelineJob.created_at.desc()).limit(limit).all()
    return JSONResponse({"ok": True, "jobs": [_job_summary(j) for j in jobs]})


@router.get("/api/jobs/{job_id}")
def api_job_detail(
    job_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Full job detail including the log — what the Live Console polls.

    Returns the whole log each time rather than a delta: logs are capped at
    200KB and this keeps the client trivial and immune to missed offsets.
    """
    job = db.query(PipelineJob).filter_by(id=job_id).first()
    if job is None:
        raise HTTPException(404, "Job not found.")

    result = None
    if job.result_json:
        try:
            result = json.loads(job.result_json)
        except (TypeError, ValueError):
            result = {"raw": job.result_json}

    payload = None
    if job.payload_json:
        try:
            payload = json.loads(job.payload_json)
        except (TypeError, ValueError):
            payload = None
    # Credentials can appear in a resolved test payload; never echo them back
    # to a browser even for an admin.
    if isinstance(payload, dict):
        payload.pop("account", None)

    return JSONResponse({
        "ok": True,
        **_job_summary(job),
        "log": job.log_text or "",
        "result": result,
        "payload": payload,
    })


@router.post("/api/jobs/{job_id}/cancel")
def api_cancel_job(
    request: Request,
    job_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Cancel a job. A queued job will simply never be claimed; a running one is
    marked cancelled and the node's next report is ignored.
    """
    job = db.query(PipelineJob).filter_by(id=job_id).first()
    if job is None:
        raise HTTPException(404, "Job not found.")
    if job.status in ("done", "error"):
        raise HTTPException(400, "Job already finished.")
    job.status = "cancelled"
    job.finished_at = datetime.utcnow()
    P.append_job_log(db, job, f"Cancelled by {admin.username}", level="warn")
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/run")
def api_trigger_run(
    request: Request,
    payload: dict = Body(default={}),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Ask a node to start a batch now rather than waiting for its schedule.

    Purely a convenience: the node would pick this work up on its own poll.
    Queuing a job makes the request visible and gives the run a log to tail.
    """
    kind = payload.get("kind", "process")
    if kind not in ("process", "upload"):
        raise HTTPException(400, "kind must be process or upload.")
    project = _project(request, admin, db, payload.get("project_id"))
    if kind == "process":
        from ..quotes_view import refuse_if_quotes
        refuse_if_quotes(project, "processing stage")
    job = P.create_job(db, kind=kind, payload=payload,
                       project_id=project.id, requested_by=admin.username)
    P.append_job_log(db, job, f"Manual {kind} run requested by {admin.username}")
    db.commit()
    return JSONResponse({"ok": True, "job_id": job.id})


# ═══════════════════════════════════════════════════════════════════════════
#  WORKER NODES
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/api/nodes")
def api_create_node(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Register a worker node and return its token.

    The token is shown exactly once — only its hash is stored. Copy it into
    the node's config; if it's lost, rotate rather than recover.
    """
    name = (payload.get("name") or "").strip()
    if not name:
        raise HTTPException(400, "name is required.")
    if db.query(WorkerNode).filter_by(name=name).first():
        raise HTTPException(400, f"A node named '{name}' already exists.")

    capabilities = payload.get("capabilities") or ["process", "upload"]
    if isinstance(capabilities, str):
        capabilities = [capabilities]

    node, token = P.create_node(db, name=name, capabilities=",".join(capabilities))
    log_activity(db, user=admin, action="pipeline_node_created",
                 target_type="worker_node", target_id=node.id,
                 details={"name": name, "capabilities": capabilities})
    db.commit()
    return JSONResponse({
        "ok": True, "node_id": node.id, "token": token,
        "note": "Copy this token now — it is not stored and cannot be shown again.",
    })


@router.post("/api/nodes/{node_id}/rotate")
def api_rotate_node(
    node_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    node = db.query(WorkerNode).filter_by(id=node_id).first()
    if node is None:
        raise HTTPException(404, "Node not found.")
    token = P.rotate_node_token(db, node)
    log_activity(db, user=admin, action="pipeline_node_rotated",
                 target_type="worker_node", target_id=node.id)
    db.commit()
    return JSONResponse({"ok": True, "token": token})


@router.post("/api/nodes/{node_id}")
def api_update_node(
    node_id: int,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    node = db.query(WorkerNode).filter_by(id=node_id).first()
    if node is None:
        raise HTTPException(404, "Node not found.")
    if "is_enabled" in payload:
        node.is_enabled = 1 if payload["is_enabled"] else 0
    if payload.get("capabilities"):
        caps = payload["capabilities"]
        node.capabilities = ",".join(caps) if isinstance(caps, list) else str(caps)
    # Its siblings — ban, delete and update ACCOUNT — all log. This did not,
    # and switching a node off or taking a capability away from it stops work
    # happening with nothing on record saying why.
    log_activity(db, user=admin, action="node_updated", target_type="node",
                 target_id=node.id,
                 details={"name": node.name, "is_enabled": node.is_enabled,
                          "capabilities": node.capabilities})
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/nodes/{node_id}/delete")
def api_delete_node(
    node_id: int,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    node = db.query(WorkerNode).filter_by(id=node_id).first()
    if node is None:
        raise HTTPException(404, "Node not found.")
    db.delete(node)
    log_activity(db, user=admin, action="pipeline_node_deleted",
                 target_type="worker_node", target_id=node_id)
    db.commit()
    return JSONResponse({"ok": True})


# ═══════════════════════════════════════════════════════════════════════════
#  PROJECTS
# ═══════════════════════════════════════════════════════════════════════════

@router.post("/api/projects")
def api_create_project(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Create a niche.

    This is the multi-workflow entry point: a new project starts by
    inheriting every global setting, so you only override the parts that
    differ (source site, JSX, keyword list, images per title). No schema
    change, no code change.
    """
    slug = (payload.get("slug") or "").strip().lower()
    name = (payload.get("name") or "").strip()
    if not slug or not name:
        raise HTTPException(400, "slug and name are required.")
    if not slug.replace("-", "").replace("_", "").isalnum():
        raise HTTPException(400, "slug must be alphanumeric with - or _ only.")
    if db.query(Project).filter_by(slug=slug).first():
        raise HTTPException(400, f"Project '{slug}' already exists.")

    project = Project(
        slug=slug,
        name=name,
        source_site=(payload.get("source_site") or "").strip() or None,
        images_per_title=int(payload["images_per_title"]) if payload.get("images_per_title") else None,
        notes=(payload.get("notes") or "").strip() or None,
    )
    db.add(project)
    db.flush()
    log_activity(db, user=admin, action="pipeline_project_created",
                 target_type="project", target_id=project.id,
                 details={"slug": slug, "name": name})
    db.commit()
    return JSONResponse({"ok": True, "project_id": project.id, "slug": slug})


# ═══════════════════════════════════════════════════════════════════════════
#  GPT PROJECTS — prompt, style reference, spend
# ═══════════════════════════════════════════════════════════════════════════

@router.get("/api/gpt")
def api_gpt_state(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Everything the PROCESSING tab needs for a GPT project in one call."""
    project = _project(request, admin, db)
    style = str(P.get_setting(db, "openai_style_image", project=project) or "")
    return JSONResponse({
        "prompt": P.get_setting(db, "openai_prompt", project=project),
        "style_image": style,
        "style_url": f"/admin/pipeline/style_image?v={int(datetime.utcnow().timestamp())}" if style else "",
        # The cache-buster matters: the file keeps ONE name per project, so
        # without it the browser shows the picture you replaced.
        "signature_url": (f"/admin/pipeline/signature_image"
                          f"?v={int(datetime.utcnow().timestamp())}"
                          if str(P.get_setting(db, "signature_image",
                                               project=project) or "") else ""),
    })


# ═══════════════════════════════════════════════════════════════════════════
#  STEP 1 / STEP 2 / BATCHES — the AI PAINTING panel on the Pipeline page (v266)
# ═══════════════════════════════════════════════════════════════════════════

def _ai_counts(db: Session, project) -> dict:
    """Every number the AI PAINTING panel and the status strip show, each
    from the one query that defines it."""
    from .. import ai_batches as AB
    from ..gpt_worker import paint_queue
    from ..models import ProcessedImage as _PI

    scope = _title_scope(db, project)
    greenlit_total = (db.query(func.count(SavedPoster.id))
                        .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                        .filter(SavedPoster.deleted_at.is_(None),
                                SavedPoster.pipeline_status == "greenlit", scope)
                        .scalar() or 0)
    named = (db.query(func.count(SavedPoster.id))
               .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
               .filter(SavedPoster.deleted_at.is_(None),
                       SavedPoster.pipeline_status.in_(("greenlit", "failed_processing")),
                       SavedPoster.paint_requested_at.isnot(None), scope)
               .scalar() or 0)
    # The photos Step 1 holds back while it is off: released, not named by
    # hand. The panel once printed "N named · M other" with M counting the
    # named ones a second time (site audit, 2026-10-29).
    unnamed = (db.query(func.count(SavedPoster.id))
                 .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                 .filter(SavedPoster.deleted_at.is_(None),
                         SavedPoster.pipeline_status == "greenlit",
                         SavedPoster.paint_requested_at.is_(None), scope)
                 .scalar() or 0)
    in_batch_1 = (db.query(func.count(SavedPoster.id))
                    .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                    .filter(SavedPoster.pipeline_status == "processing",
                            SavedPoster.claimed_by.like("batch:%"), scope)
                    .scalar() or 0)
    step2_all = P.waiting_for_step2(db, project).count()
    away2 = len(AB.open_item_ids(db, project, stage=2))
    failed2 = (db.query(func.count(_PI.id))
                 .join(SavedPoster, _PI.saved_poster_id == SavedPoster.id)
                 .filter(_PI.project_id == project.id, _PI.is_current == 1,
                         _PI.review_status == "step2_failed",
                         SavedPoster.deleted_at.is_(None))
                 .scalar() or 0)
    return {
        "step1_enabled": P.step1_open(db, project),
        "step2_active": P.step2_active(db, project),
        "batch_enabled": P.batch_enabled(db, project),
        "waiting_to_paint": greenlit_total,
        # What will actually be painted next: everything, or only the ones
        # named by hand while Step 1 is off.
        "will_paint": paint_queue(db, project).count(),
        "named_by_hand": named,
        "waiting_unnamed": unnamed,
        # One send takes at most this many (ai_batches.send_due, step 2
        # first), so "will paint" is NOT "in the next send" past it.
        "send_cap": (max(1, int(P.get_setting(db, "batch_max_items", project=project) or 1))
                     if P.batch_enabled(db, project) else None),
        "painting_in_batch": in_batch_1,
        "step2_waiting": max(0, step2_all - away2),
        "step2_in_batch": away2,
        "step2_failed": failed2,
        "catchup": P.painted_before_step2(db, project).count(),
    }


@router.get("/api/ai")
def api_ai_state(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """The AI PAINTING panel: the two switches, what is waiting where, and
    the newest batches with OpenAI's own progress counts."""
    from .. import ai_batches as AB
    project = _project(request, admin, db)
    return JSONResponse({
        "ok": True,
        **_ai_counts(db, project),
        "batches": AB.summary(db, project),
        "last_error": AB.last_error(project),
    })


@router.post("/api/ai/catchup", dependencies=[TRAVEL_ONLY])
def api_ai_catchup(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    SEND THE PAINTINGS ALREADY MADE TO STEP 2 — the one-click catch-up.

    Every painting made before step 2 (waiting for review, left for
    Photoshop, approved and waiting to upload, or LIVE) goes on to be
    flattened. Nothing is deleted; each painting keeps its files.
    """
    project = _project(request, admin, db)
    if not P.step2_active(db, project):
        raise HTTPException(409, "Step 2 is switched off for this project.")
    n = P.send_painted_to_step2(db, project, by=admin.username)
    log_activity(db, user=admin, action="step2_catchup", target_type="pipeline",
                 details={"project": project.slug, "paintings": n})
    db.commit()
    return JSONResponse({"ok": True, "sent": n})


@router.post("/api/ai/step2/retry", dependencies=[TRAVEL_ONLY])
def api_ai_step2_retry(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Try step 2 again for paintings it gave up on. `poster_ids` from the
    ticked rows on Needs Attention, or `all: true` for every one — the
    usual case after fixing a key or topping up.
    """
    from ..models import ProcessedImage as _PI
    project = _project(request, admin, db)
    # Switched off, nothing sends a painting marked for step 2, and it is on
    # no other screen — RETRY would hide it where Diagnostics' "step 2 work
    # can move" is the only thing that sees it. Same refusal as the
    # catch-up above (site audit, 2026-10-29).
    if not P.step2_active(db, project):
        raise HTTPException(409, "Step 2 is switched off for this project. "
                                 "Switch it on first, then retry.")
    q = (db.query(_PI)
           .join(SavedPoster, _PI.saved_poster_id == SavedPoster.id)
           .filter(_PI.project_id == project.id, _PI.is_current == 1,
                   _PI.review_status == "step2_failed",
                   SavedPoster.deleted_at.is_(None)))
    if not payload.get("all"):
        ids = [int(i) for i in (payload.get("poster_ids") or []) if str(i).isdigit()]
        if not ids:
            raise HTTPException(400, "Tick the rows to retry, or send all.")
        q = q.filter(_PI.saved_poster_id.in_(ids))
    n = 0
    for pi in q.all():
        pi.review_status = "step2"
        pi.step2_attempts = 0
        pi.step2_error = None
        n += 1
    log_activity(db, user=admin, action="step2_retry", target_type="pipeline",
                 details={"project": project.slug, "count": n})
    db.commit()
    return JSONResponse({"ok": True, "requeued": n})


@router.post("/api/ai/batch/{batch_id}/cancel", dependencies=[TRAVEL_ONLY])
def api_ai_batch_cancel(
    batch_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    STOP a batch at OpenAI. You pay only for what has already finished, and
    that is still filed; everything else goes back to the queue when the
    batch is collected, a few minutes later. The way to stop the spending
    yourself when something looks wrong.
    """
    from .. import ai_batches as AB
    from .. import gpt_images as G
    project = _project(request, admin, db)
    try:
        out = AB.cancel(db, project, batch_id, by=admin.username)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except (G.PermanentFailure, G.TransientFailure) as e:
        raise HTTPException(502, f"OpenAI did not accept the stop: {e}")
    log_activity(db, user=admin, action="batch_cancel", target_type="pipeline",
                 details={"project": project.slug, "batch": batch_id, **out})
    db.commit()
    return JSONResponse(out)


@router.post("/api/gpt/prompt", dependencies=[TRAVEL_ONLY])
def api_save_gpt_prompt(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Save the generation prompt for this project.

    Editing it does NOT affect images already processed — each ProcessedImage
    records the model it was made with, and a rerun is the only thing that
    regenerates.
    """
    project = _project(request, admin, db)
    text = (payload.get("prompt") or "").strip()
    if not text:
        raise HTTPException(400, "The prompt cannot be empty.")
    P.set_setting(db, "openai_prompt", text, project=project, by=admin.username)
    log_activity(db, user=admin, action="pipeline_setting", target_type="pipeline",
                 details={"key": "openai_prompt", "project": project.slug})
    db.commit()
    return JSONResponse({"ok": True})


@router.post("/api/gpt/style", dependencies=[TRAVEL_ONLY])
async def api_upload_style(
    request: Request,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Replace the style reference sent as the FIRST image on every request.

    Stored under the workspace rather than on the Storage Box because it is
    read on every single generation — a local file avoids an SFTP round trip
    per image, and it is small enough that backups don't care.
    """
    from ..imagefetch import sniff_format
    from ..config import WORKSPACE_DIR

    project = _project(request, admin, db)
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    if sniff_format(raw[:16]) is None:
        raise HTTPException(400, "That file is not an image.")

    rel = f"_style/{project.slug}.png"
    target = WORKSPACE_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(raw)

    P.set_setting(db, "openai_style_image", rel, project=project, by=admin.username)
    log_activity(db, user=admin, action="pipeline_setting", target_type="pipeline",
                 details={"key": "openai_style_image", "project": project.slug,
                          "bytes": len(raw)})
    db.commit()
    return JSONResponse({"ok": True, "path": rel})


@router.post("/api/gpt/signature", dependencies=[TRAVEL_ONLY])
async def api_upload_signature(
    request: Request,
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Replace the signature painted onto every approved print file.

    Stored under the workspace beside the style reference, and for the same
    reason: it is opened on every build, so a local file avoids an SFTP
    round trip per poster and it is far too small for backups to care.

    Kept as PNG whatever arrives, because the transparency is the whole
    point — a JPEG signature would paint its own white box onto the poster.
    """
    from ..imagefetch import sniff_format
    from ..config import WORKSPACE_DIR

    project = _project(request, admin, db)
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "Empty file.")
    if sniff_format(raw[:16]) is None:
        raise HTTPException(400, "That file is not an image.")

    # REFUSED IF IT IS NOT SEE-THROUGH, and refusing is the kind answer. A
    # signature with a solid background paints a rectangle over the corner
    # of every poster, and the first time anybody would notice is on the
    # marketplace. The check is cheap and the message says what to do.
    from PIL import Image
    import io
    try:
        probe = Image.open(io.BytesIO(raw))
        probe.load()
    except Exception as e:              # noqa: BLE001
        raise HTTPException(400, f"That image could not be read: {e}")
    if probe.mode not in ("RGBA", "LA", "PA") and "transparency" not in probe.info:
        raise HTTPException(
            400, "That picture has no see-through background, so it would "
                 "paint a solid rectangle over the corner of every poster. "
                 "Save it as a PNG with transparency and upload it again.")

    out = io.BytesIO()
    probe.convert("RGBA").save(out, "PNG")

    rel = f"_signature/{project.slug}.png"
    target = WORKSPACE_DIR / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(out.getvalue())

    P.set_setting(db, "signature_image", rel, project=project, by=admin.username)
    log_activity(db, user=admin, action="pipeline_setting", target_type="pipeline",
                 details={"key": "signature_image", "project": project.slug,
                          "bytes": len(raw),
                          "size": f"{probe.width}x{probe.height}"})
    db.commit()
    return JSONResponse({"ok": True, "path": rel,
                         "width": probe.width, "height": probe.height})


@router.get("/signature_image")
def serve_signature_image(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..config import WORKSPACE_DIR
    project = _project(request, admin, db)
    rel = str(P.get_setting(db, "signature_image", project=project) or "")
    if not rel:
        raise HTTPException(404, "No signature set.")
    path = WORKSPACE_DIR / rel
    if not path.is_file():
        raise HTTPException(404, "The signature file is missing.")
    return FileResponse(path)


@router.get("/style_image")
def serve_style_image(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    from ..config import WORKSPACE_DIR
    project = _project(request, admin, db)
    rel = str(P.get_setting(db, "openai_style_image", project=project) or "")
    if not rel:
        raise HTTPException(404, "No style reference set.")
    path = WORKSPACE_DIR / rel
    if not path.is_file():
        raise HTTPException(404, "Style reference file is missing.")
    return FileResponse(path)



# ═══════════════════════════════════════════════════════════════════════════
#  NEEDS ATTENTION
# ═══════════════════════════════════════════════════════════════════════════
#
# One page answering one question: what has stopped, and what do I press?
#
# ─────────────────────────────────────────────────────────────────────────
# WHY THIS IS NOT JUST THE FAILURES TAB
# ─────────────────────────────────────────────────────────────────────────
# Failures lists rows whose status is literally 'failed'. That misses every
# way this pipeline stops WITHOUT anything being marked failed:
#
#   · spend cap reached          — the GPT stage simply stops claiming
#   · a bad API key              — every image fails identically, for one
#                                  reason, and 400 rows say so one at a time
#   · a title held pre-dispatch  — 'failed', but RETRY re-fails forever
#                                  because the fix is editing the title
#   · a stale claim              — status says 'processing', nothing is
#   · a half-finished title      — image 1 listed, image 2 retired
#
# The unifying idea is FINDINGS, the same shape diagnostics.py uses: a thing
# that is true, why it matters, and the specific action that resolves it.
# Silence here should mean the pipeline is genuinely fine — which is only
# worth anything if the checks cover the quiet failures too.
#
# ─────────────────────────────────────────────────────────────────────────
# GENERIC ACROSS PROJECTS
# ─────────────────────────────────────────────────────────────────────────
# Nothing below mentions GPT, Photoshop, Brave or FineArtAmerica. A check
# either applies to whatever this project's processor is, or it is skipped by
# asking the project what it does. Project three inherits this for free.

SLOW_PAGE_MS = 2000
# Slow on purpose, and only when pressed: Diagnostics walks the whole disk.
SLOW_PAGE_EXEMPT = ("/admin/api/diagnostics",)


def slow_pages_now(threshold_ms: int = SLOW_PAGE_MS) -> list:
    """Pages whose answer reached the threshold since the restart (main._SLOW)."""
    from ..main import slow_since_restart
    return [{"kind": "page", "path": p["path"], "worst_s": round(p["worst_ms"] / 1000, 1),
             "avg_s": round(p["avg_ms"] / 1000, 1), "hits": p["hits"]}
            for p in slow_since_restart()
            if p["worst_ms"] >= threshold_ms and p["path"] not in SLOW_PAGE_EXEMPT]


def _attention_finding(key, label, why, action, severity="warn", items=None, note=""):
    return {
        "key": key, "label": label, "why": why, "action": action,
        "severity": severity, "note": note,
        "items": items or [], "count": len(items or []),
    }


@router.get("/api/attention")
def api_attention(
    request: Request,
    project_id: Optional[int] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Everything stopped or stuck in this project, grouped by what fixes it.

    Item lists are capped at `limit` while COUNTS are exact — a check that
    materialises 3,000 rows to tell you there are 3,000 is how a diagnostics
    page becomes the thing you avoid opening.
    """
    project = _project(request, admin, db, project_id)
    scope = _title_scope(db, project)
    findings: list[dict] = []
    now = datetime.utcnow()

    def title_of(t):
        return {"master_id": t.id, "external_id": t.external_id,
                "title": t.title, "year": t.year}

    # ── 1 · Whole stage stopped ─────────────────────────────────────────
    # Checked FIRST and reported as one line, not N. When the spend cap trips
    # or a key is wrong, every image fails for the same reason; a per-image
    # list buries the single fact that matters.

    # ── Is the stage that does the work actually running? ───────────────
    # Checked BEFORE the per-image failures, because when the answer is no,
    # every other number on this page is explained by it. Nothing is marked
    # failed when a worker stops — the queue just stops moving, which is the
    # hardest kind of stoppage to notice.
    if project.processor == "gpt":
        from .. import gpt_worker as GW

        h = GW.health()
        waiting = (
            db.query(func.count(SavedPoster.id))
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(SavedPoster.pipeline_status == "greenlit",
                      SavedPoster.deleted_at.is_(None), scope)
              .scalar() or 0
        )
        # Only a problem if there is work it should be doing. A stopped
        # worker with an empty queue is just a quiet afternoon.
        if waiting and (not h["alive"] or h["stale"]):
            if not h["alive"]:
                why = ("The image generation worker is not running. It is "
                       "restarted automatically within a minute, so if this "
                       "persists it is failing to start rather than having "
                       "stopped.")
            else:
                why = (f"The worker is running but has done nothing for "
                       f"{h['age_s']} seconds. It is most likely stuck waiting "
                       f"on a request that never came back. It is NOT restarted "
                       f"automatically, because it may still be inside a call "
                       f"you have already paid for and a second worker could "
                       f"pay for the same image twice.")
            findings.append(_attention_finding(
                "generation_stopped",
                f"Image generation has stopped with {waiting} waiting",
                why + (f" Last error: {h['last_error']}" if h["last_error"] else ""),
                "Usually nothing — it revives itself. If it keeps happening, "
                "restart the server and tell whoever maintains this.",
                severity="stop",
                items=[{"kind": "worker", "alive": h["alive"], "age_s": h["age_s"],
                        "restarts": h["restarts"], "processed": h["processed"],
                        "waiting": waiting}],
                note=(f"Restarted {h['restarts']} time(s) since the server "
                      f"started." if h["restarts"] else ""),
            ))

    # ── Is there a machine to do this project's node work? ──────────────
    #
    # The node is SHARED and does two jobs: Photoshop processing, and
    # marketplace uploads for every project. So a project depends on it if it
    # processes there OR has anything queued to upload — MUSIK generates its
    # images on this server but still uploads through that Windows box.
    #
    # This originally checked `processor == 'photoshop'` only, which meant
    # standing inside MUSIK said nothing at all while the node its uploads
    # depend on was dead. The account-wide version of this lives on the
    # master dashboard; this one explains what it means for THIS project.
    stale_node_after = datetime.utcnow() - timedelta(minutes=10)
    nodes = db.query(WorkerNode).filter(WorkerNode.is_enabled == 1).all()
    online_nodes = [n for n in nodes
                    if n.last_seen_at and n.last_seen_at > stale_node_after]

    waiting_process = (
        db.query(func.count(SavedPoster.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "greenlit",
                  SavedPoster.deleted_at.is_(None), scope)
          .scalar() or 0
    ) if project.processor in P.NODE_PROCESSORS else 0

    waiting_upload = (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.status.in_(("pending", "failed")),
                  UploadTracking.project_id == project.id)
          .scalar() or 0
    )

    if nodes and not online_nodes and (waiting_process or waiting_upload):
        held = []
        if waiting_process:
            held.append(f"{waiting_process} waiting to be processed")
        if waiting_upload:
            held.append(f"{waiting_upload} waiting to upload")
        last = max((n.last_seen_at for n in nodes if n.last_seen_at), default=None)
        findings.append(_attention_finding(
            "node_offline",
            "No worker machine is running — " + " and ".join(held),
            "Every machine that can do this work is offline. The usual cause "
            "is that the Windows box rebooted — Windows updates do this on "
            "their own schedule — and came back without starting the agent. "
            + ("Image generation is unaffected; that runs on this server."
               if project.processor == "gpt" else ""),
            "Log into the machine over Remote Desktop. The agent starts itself "
            "once you do.",
            severity="stop",
            items=[{"kind": "node", "name": n.name,
                    "last_seen": fmt_local(n.last_seen_at, "%Y-%m-%d %H:%M")
                                 if n.last_seen_at else "never"}
                   for n in nodes],
            note=(f"Last contact {fmt_local(last, '%Y-%m-%d %H:%M')}." if last
                  else "No machine has ever checked in."),
        ))

    # ── Do our costs match the bill? ────────────────────────────────────
    # Surfaced here as well as on the spend panel, because the spend panel
    # is somewhere you go when you are already thinking about money, and
    # this is something you need told rather than something you go looking
    # for. The consequence is that the cap stops meaning anything.

    # A configuration failure repeats identically on every image. Group by the
    # error text so a wrong API key reads as one problem with a count, rather
    # than as 400 separate ones.
    config_rows = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "failed_processing",
                  SavedPoster.deleted_at.is_(None),
                  or_(SavedPoster.process_error.like("[auth]%"),
                      SavedPoster.process_error.like("[billing]%")),
                  scope)
          .limit(500)
          .all()
    )
    if config_rows:
        by_error: dict[str, int] = {}
        for poster, _t in config_rows:
            by_error[(poster.process_error or "")[:200]] = \
                by_error.get((poster.process_error or "")[:200], 0) + 1
        findings.append(_attention_finding(
            "config_blocked",
            "Images are failing for a configuration reason",
            "These are not bad images — the account, key or billing is the "
            "problem, and every image will fail the same way until it is fixed.",
            "Fix the setting, then RETRY these — they cost nothing so far.",
            severity="stop",
            items=[{"kind": "group", "error": e, "count": n} for e, n in by_error.items()],
            note=f"{len(config_rows)} images affected.",
        ))

    # ── Step 2 gave up on these paintings (v266) ─────────────────────────
    # The painting exists and is paid for; it is the flatten that did not
    # come back — refused by OpenAI, or failed step2_max_attempts times.
    # RETRY sends it to step 2 again; nothing is repainted.
    s2_failed = (
        db.query(ProcessedImage, SavedPoster, MasterTitle)
          .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(ProcessedImage.project_id == project.id,
                  ProcessedImage.is_current == 1,
                  ProcessedImage.review_status == "step2_failed",
                  SavedPoster.deleted_at.is_(None))
    )
    s2_total = s2_failed.count()
    if s2_total:
        findings.append(_attention_finding(
            "step2_failed",
            "Step 2 could not finish these paintings",
            "The painting is fine and already paid for — it is the flatten "
            "that failed. If they all say the same thing (no credit, a wrong "
            "key), fix that first.",
            "RETRY STEP 2 sends them to step 2 again. Nothing is repainted.",
            severity="warn",
            items=[{"poster_id": sp.id, **title_of(t), "filename": pi.filename,
                    "attempts": pi.step2_attempts,
                    "error": (pi.step2_error or "")[:400]}
                   for pi, sp, t in s2_failed.limit(limit).all()],
            note=f"{s2_total} painting(s) waiting for a retry.",
        ))

    # ── OpenAI refused a whole batch (v266) ─────────────────────────────
    # Shown as one STOP line: a refused send means every picture is waiting
    # for the same fix (no credit, a wrong key, a model OpenAI will not
    # batch). The pictures are already back in the queue; nothing was spent.
    # Gone as soon as a later batch of that step is taken (v307).
    from ..ai_batches import open_refusal
    refused = open_refusal(db, project)
    if refused is not None:
        findings.append(_attention_finding(
            "batch_refused",
            "OpenAI refused a batch",
            "Nothing was sent and nothing was charged. Every picture in it "
            "went back in the queue. The site tries again an hour after the "
            "refusal.",
            "Fix what OpenAI says below — or switch 'Send to OpenAI as "
            "batches' off on the Settings page to paint them one at a time "
            "at full price.",
            severity="stop",
            items=[{"kind": "group", "count": refused.total,
                    "error": (refused.error or "")[:400]}],
        ))

    # ── 2 · The processor refused the image itself ──────────────────────
    # Distinct from a transient failure because retrying spends money to be
    # refused again. The decision here is edit-the-source or retire it.
    rejected_q = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "failed_processing",
                  SavedPoster.deleted_at.is_(None),
                  SavedPoster.process_error.like("[rejected]%"),
                  scope)
    )
    rejected_count = rejected_q.count()
    if rejected_count:
        from ..gpt_images import extract_categories, extract_moderation_stage
        items = []
        for poster, t in rejected_q.order_by(SavedPoster.id.desc()).limit(limit).all():
            items.append({
                "kind": "poster", "poster_id": poster.id, **title_of(t),
                "filename": poster.filename,
                "error": poster.process_error,
                "categories": extract_categories(poster.process_error or ""),
                # WHERE it was refused decides whether a repaint can work —
                # see extract_moderation_stage for the two cases.
                "stage": extract_moderation_stage(poster.process_error or ""),
                "attempts": poster.process_attempts,
            })
        findings.append(_attention_finding(
            "rejected",
            "Refused by the image model",
            "The safety filter refused this, and WHERE it refused decides "
            "whether trying again can work. 'refused at output' means the "
            "model's OWN painting tripped the filter — repainting rolls "
            "fresh dice and often passes. 'refused at input' means the "
            "worker's photo itself tripped it — the same photo is refused "
            "every time, so only a different photo fixes it.",
            "SEND BACK TO PAINTING repaints the ticked rows — each try "
            "costs one generation, and you decide how many tries are "
            "enough. MARK UNUSABLE retires them. For an 'input' refusal, "
            "replace the photo yourself (Worker Images → paste a new URL "
            "on the title). Nothing goes back to the worker — they were "
            "paid when they saved it.",
            items=items,
            note=(f"Showing {len(items)} of {rejected_count}." if rejected_count > len(items) else ""),
        ))

    # ── 3 · Titles the marketplace would refuse ─────────────────────────
    # Held BEFORE dispatch, so nothing was sent. RETRY is the wrong verb here
    # and is deliberately not offered: the row would fail identically.
    held_q = (
        db.query(UploadTracking, SavedPoster, MasterTitle)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(UploadTracking.status == "failed",
                  UploadTracking.project_id == project.id,
                  UploadTracking.last_error.like("title held:%"))
    )
    held_count = held_q.count()
    if held_count:
        items = []
        for tr, poster, t in held_q.order_by(UploadTracking.id.desc()).limit(limit).all():
            items.append({
                "kind": "tracking", "tracking_id": tr.id, "poster_id": poster.id,
                **title_of(t),
                "remote_title": tr.remote_title,
                "error": (tr.last_error or "").replace("title held: ", ""),
            })
        findings.append(_attention_finding(
            "title_held",
            "Held — the marketplace would reject this title",
            "The marketplace deletes characters it does not accept, and a "
            "title that survives as nothing is refused with an error PAGE "
            "rather than an error code. These were stopped before being sent, "
            "so no attempt was wasted.",
            "Type a title that works and press SAVE & QUEUE.",
            items=items,
            note=(f"Showing {len(items)} of {held_count}." if held_count > len(items) else ""),
        ))

    # ── 4 · Ordinary exhausted failures ─────────────────────────────────
    max_process = int(P.get_setting(db, "process_max_attempts", project=project) or 3)
    # THE CATCH-ALL, and it must stay one (owner's find, 2026-09-06).
    # This bucket used to exclude EVERY bracket-tagged error, on the
    # assumption the buckets above covered them all. They covered three of
    # four: a "[bad_request]" failure — a real kind the classifier emits —
    # fell through every filter, so six failed images showed a badge of 6
    # and a panel explaining none of them. The filter now excludes ONLY the
    # kinds a bucket above already displays, so a kind nobody anticipated
    # lands HERE with its full error text instead of vanishing.
    proc_q = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "failed_processing",
                  SavedPoster.deleted_at.is_(None),
                  # or_ with IS NULL, because in SQL `NOT LIKE` is
                  # unknown for a NULL — three NOT-LIKEs alone would
                  # silently drop every failure that has no error text,
                  # recreating the exact invisibility being fixed.
                  or_(SavedPoster.process_error.is_(None),
                      and_(~SavedPoster.process_error.like("[auth]%"),
                           ~SavedPoster.process_error.like("[billing]%"),
                           ~SavedPoster.process_error.like("[rejected]%"))),
                  scope)
    )
    proc_count = proc_q.count()
    if proc_count:
        items = [
            {"kind": "poster", "poster_id": p.id, **title_of(t),
             "filename": p.filename, "error": p.process_error,
             "attempts": p.process_attempts,
             "exhausted": (p.process_attempts or 0) >= max_process}
            for p, t in proc_q.order_by(SavedPoster.id.desc()).limit(limit).all()
        ]
        findings.append(_attention_finding(
            "process_failed",
            "Processing gave up after retrying",
            "These failed for a reason that looked temporary — a network "
            "error, storage being unreachable — and used every attempt.",
            "Fix the cause, then RETRY. Attempts reset to zero.",
            items=items,
            note=(f"Showing {len(items)} of {proc_count}." if proc_count > len(items) else ""),
        ))

    max_upload = int(P.get_setting(db, "upload_max_attempts", project=project) or 3)
    up_q = (
        db.query(UploadTracking, SavedPoster, MasterTitle, UploadAccount)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .join(UploadAccount, UploadTracking.account_id == UploadAccount.id)
          .filter(UploadTracking.status == "failed",
                  UploadTracking.project_id == project.id,
                  or_(UploadTracking.last_error.is_(None),
                      ~UploadTracking.last_error.like("title held:%")))
    )
    up_count = up_q.count()
    if up_count:
        items = [
            {"kind": "tracking", "tracking_id": tr.id, "poster_id": p.id,
             **title_of(t), "account": acc.name, "account_id": acc.id,
             "remote_title": tr.remote_title, "error": tr.last_error,
             "screenshot": tr.last_screenshot, "attempts": tr.attempts,
             "exhausted": (tr.attempts or 0) >= max_upload}
            for tr, p, t, acc in up_q.order_by(UploadTracking.id.desc()).limit(limit).all()
        ]
        findings.append(_attention_finding(
            "upload_failed",
            "Upload failed",
            "The marketplace refused, timed out, or changed its page. A "
            "screenshot from the moment it broke is attached where the node "
            "managed to take one.",
            "RETRY after checking the screenshot, or MARK REMOVED if the "
            "listing was taken down.",
            items=items,
            note=(f"Showing {len(items)} of {up_count}." if up_count > len(items) else ""),
        ))

    # ── 5 · Claimed, but nothing is happening ───────────────────────────
    # Status says in-progress, so no failure check sees these. If the node
    # died between claiming and reporting, this is the only place it shows.
    timeout_s = int(P.get_setting(db, "claim_timeout_min", project=project) or 30) * 60
    cutoff = now - timedelta(seconds=timeout_s)
    # Only what its node stopped working on (P.claim_is_stale). Claim age
    # alone listed a whole healthy upload batch here, every batch, because
    # a batch of 40 takes longer than the timeout (MEASURED 2026-12-08).
    live = P.live_claim_nodes(db, cutoff)
    stalled = []
    for poster, t in (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "processing",
                  SavedPoster.claimed_at.isnot(None),
                  SavedPoster.claimed_at < cutoff,
                  SavedPoster.deleted_at.is_(None), scope)
          .filter(or_(SavedPoster.claimed_by.is_(None),
                      SavedPoster.claimed_by.notin_(live or [""])))
          .limit(limit).all()
    ):
        stalled.append({"kind": "poster", "poster_id": poster.id, **title_of(t),
                        "stage": "processing", "node": poster.claimed_by,
                        "held_min": int((now - poster.claimed_at).total_seconds() // 60)})
    for tr, poster, t in (
        db.query(UploadTracking, SavedPoster, MasterTitle)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(UploadTracking.status == "uploading",
                  UploadTracking.project_id == project.id,
                  UploadTracking.claimed_at.isnot(None),
                  UploadTracking.claimed_at < cutoff)
          .filter(or_(UploadTracking.claimed_by.is_(None),
                      UploadTracking.claimed_by.notin_(live or [""])))
          .limit(limit).all()
    ):
        stalled.append({"kind": "tracking", "tracking_id": tr.id, "poster_id": poster.id,
                        **title_of(t), "stage": "uploading", "node": tr.claimed_by,
                        "held_min": int((now - tr.claimed_at).total_seconds() // 60)})
    if stalled:
        findings.append(_attention_finding(
            "stalled",
            "Claimed but not finished",
            "A machine took this work and never reported back — usually it "
            "was rebooted or lost its connection mid-item. The dispatcher "
            "frees these automatically; they are listed so a node that keeps "
            "doing it is visible.",
            "Usually nothing. RELEASE forces it back into the queue now.",
            severity="info", items=stalled,
        ))

    # ── 6 · Retired images ──────────────────────────────────────────────
    unusable_q = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "unusable",
                  SavedPoster.deleted_at.is_(None), scope)
    )
    unusable_count = unusable_q.count()
    if unusable_count:
        items = [
            {"kind": "poster", "poster_id": p.id, **title_of(t),
             "reason": p.unusable_reason, "by": p.unusable_by,
             "at": fmt_local(p.unusable_at, "%Y-%m-%d") if p.unusable_at else None}
            for p, t in unusable_q.order_by(SavedPoster.unusable_at.desc().nullslast())
                                  .limit(limit).all()
        ]
        findings.append(_attention_finding(
            "unusable",
            "Artwork retired by you — reversible",
            "One PAINTING pulled out of the pipeline on purpose, with the "
            "reason kept. Nothing was deleted and the worker was still "
            "paid. Listed so the decision stays reversible if the model "
            "improves. (Retired TITLES — the other kind — have their own "
            "card below.)",
            "RETURN TO PIPELINE to try the same photo again, or USE MY OWN "
            "PICTURE on a row when the photo itself was the problem.",
            severity="info", items=items,
            note=(f"Showing {len(items)} of {unusable_count}." if unusable_count > len(items) else ""),
        ))

    # ── 6b · Retired TITLES ─────────────────────────────────────────────
    # The other retire (2026-09-20): the whole TITLE withdrawn because the
    # place itself has no good photograph anywhere — picture deleted,
    # worker still paid, status 'unusable' with the reason on the row.
    # Since v239 it can come back: USE MY OWN PICTURE on a row puts the
    # owner's own picture on the title and sends it to painting. Shown
    # here at the owner's word — this is where he looks for anything he
    # retired.
    retired_titles_q = (
        db.query(MasterTitle)
          .filter(MasterTitle.status == "unusable",
                  _title_scope(db, project))
          .order_by(MasterTitle.updated_at.desc().nullslast())
    )
    retired_count = retired_titles_q.count()
    if retired_count:
        t_items = [
            {"kind": "title", "master_id": t.id, "title": t.title,
             "reason": t.unusable_reason or "",
             "at": fmt_local(t.updated_at, "%Y-%m-%d") if t.updated_at else None}
            for t in retired_titles_q.limit(limit).all()
        ]
        findings.append(_attention_finding(
            "retired_titles",
            "Titles retired by you — worker paid",
            "The place itself had no good photograph, so you withdrew the "
            "whole title: its picture was removed, the worker was still "
            "paid, and the title never returns to a worker's queue.",
            "Nothing, unless you have found a good picture yourself: USE MY "
            "OWN PICTURE on a row brings the title back with your picture "
            "and sends it to painting. The same rows sit on the Title List "
            "under the 'Unusable (retired)' filter.",
            severity="info", items=t_items,
            note=(f"Showing {len(t_items)} of {retired_count}." if retired_count > len(t_items) else ""),
        ))

    # ── 7 · Titles that will list short ─────────────────────────────────
    # Every image here is already counted above; the finding is about the
    # TITLE. An artist listing with one image instead of two is a decision
    # you may want to revisit, and no per-image row says that.
    expected = int(project.images_per_title or 0)
    short = []
    if expected > 1:
        rows = (
            db.query(MasterTitle.id, MasterTitle.external_id, MasterTitle.title,
                     MasterTitle.year,
                     func.count(SavedPoster.id).label("total"),
                     func.sum(
                         case((SavedPoster.pipeline_status.in_(
                             ("processed", "uploading", "uploaded")), 1), else_=0)
                     ).label("good"))
              .join(SavedPoster, SavedPoster.master_title_id == MasterTitle.id)
              .filter(SavedPoster.deleted_at.is_(None), scope)
              .group_by(MasterTitle.id)
              .having(func.sum(
                  case((SavedPoster.pipeline_status.in_(
                      ("processed", "uploading", "uploaded")), 1), else_=0)) > 0)
              .having(func.sum(
                  case((SavedPoster.pipeline_status.in_(
                      ("greenlit", "processing", "uploading")), 1), else_=0)) == 0)
              .limit(limit * 4)
              .all()
        )
        for mid, ext, name, year, total, good in rows:
            if (good or 0) < expected:
                short.append({"kind": "title", "master_id": mid, "external_id": ext,
                              "title": name, "year": year,
                              "have": int(good or 0), "expected": expected})
    if short:
        findings.append(_attention_finding(
            "short_titles",
            f"Fewer than {expected} images will list",
            "Nothing is stuck — these titles have simply finished with fewer "
            "images than planned, because the rest were refused, retired or "
            "never found. Each individual image appears under one of the "
            "groups above; this says which ARTISTS come out thin.",
            "Send the title back to a worker for another source image, or "
            "accept it.",
            severity="info", items=short[:limit],
            note=(f"Showing {min(len(short), limit)} of {len(short)}."
                  if len(short) > limit else ""),
        ))

    # ── Pages that answered slowly in real use ──────────────────────────
    # Peek worker sat loading for 3.5 s a refresh before anyone said so
    # (2026-12-01): pages slow down as the data grows, and nothing told the
    # owner until it felt broken. The server already times every answer
    # (the slow-page ring in main.py); this puts the slow ones in front of
    # him instead of on a panel nobody opens.
    slow = slow_pages_now()
    if slow:
        findings.append(_attention_finding(
            "slow_pages",
            f"{len(slow)} page(s) took more than {SLOW_PAGE_MS // 1000} seconds",
            "The server itself took this long to answer, so it is not your "
            "internet. Usually a page does one lookup per row and the data has "
            "grown. The list is since the last restart.",
            "Tell Claude which pages are listed. They can be made fast without "
            "changing what they show.",
            severity="warn", items=slow,
        ))

    # The quote posters see only what is true for a quote (quotes_view).
    from .. import quotes_view as QV
    if QV.is_quotes(project):
        findings = QV.attention_for_quotes(findings)

    return JSONResponse({
        "ok": True,
        "project": {"id": project.id, "slug": project.slug, "name": project.name,
                    "item_noun": project.item_noun,
                    "item_noun_plural": project.item_noun_plural},
        "findings": findings,
        "total": sum(f["count"] for f in findings if f["severity"] != "info"),
        "checked_at": fmt_local(now, "%Y-%m-%d %H:%M"),
    })


@router.post("/api/attention/retitle")
def api_attention_retitle(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Replace a held title with one the marketplace accepts, and queue it.

    The submitted text is put through the SAME normalisation the uploader
    would apply, and stored as the normalised result — not as typed. That is
    the whole reason the reconciliation scanner can later compare our
    remote_title against the live listing and expect them to be equal.

    Validated again after normalising, so an edit that still comes out empty
    is refused here rather than being queued to fail at the marketplace.
    """
    tracking_id = payload.get("tracking_id")
    raw = (payload.get("title") or "").strip()
    if not tracking_id:
        raise HTTPException(400, "tracking_id is required.")
    if not raw:
        raise HTTPException(400, "A title is required.")

    tracking = db.query(UploadTracking).filter_by(id=tracking_id).first()
    if tracking is None:
        raise HTTPException(404, "That upload row no longer exists.")

    cleaned = P.tidy_separators(P.clean_for_marketplace(raw))
    problem = P.validate_marketplace_title(raw, cleaned)
    if problem:
        raise HTTPException(400, problem)

    # ── Refuse a name this account already lists ────────────────────────────
    # FAA does not refuse a duplicate title — it silently renumbers it to
    # "... #2" (measured 2026-09-03), which puts the listing at an address we
    # never computed, so the listing checker reads it as missing for ever.
    # The catalogue was made unique at import; a hand-typed replacement is
    # the one door a duplicate can still walk in through, so it is checked
    # here, where the fix is free — he is already holding the keyboard.
    # Compared case-insensitively on the FOLDED form, because that is the
    # form the marketplace keeps.
    clash = (db.query(UploadTracking)
               .filter(UploadTracking.account_id == tracking.account_id,
                       UploadTracking.id != tracking.id,
                       func.lower(UploadTracking.remote_title) == cleaned.lower())
               .first())
    if clash is not None:
        raise HTTPException(400,
            f'This account already has a listing named "{cleaned}" '
            f"(upload row #{clash.id}). FineArtAmerica would silently rename "
            f'this one to "{cleaned} #2" and the listing checker could never '
            f"find it again. Pick a different name.")

    tracking.remote_title = cleaned
    tracking.status = "pending"
    tracking.attempts = 0
    tracking.last_error = None
    tracking.claimed_at = None
    tracking.claimed_by = None

    poster = db.query(SavedPoster).filter_by(id=tracking.saved_poster_id).first()
    if poster is not None and poster.pipeline_status == "failed_upload":
        poster.pipeline_status = "processed"

    log_activity(db, user=admin, action="pipeline_retitle", target_type="pipeline",
                 details={"tracking_id": tracking.id, "typed": raw, "stored": cleaned})
    db.commit()
    return JSONResponse({"ok": True, "remote_title": cleaned})


@router.post("/api/attention/preview_title")
def api_attention_preview_title(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
):
    """
    What the marketplace would store for this text — live, as you type.

    Worth an endpoint of its own so the fold table has exactly ONE
    implementation. A JavaScript copy would drift the first time a character
    was added to it, and the admin would be editing against a lie.
    """
    raw = (payload.get("title") or "")
    cleaned = P.tidy_separators(P.clean_for_marketplace(raw))
    return JSONResponse({
        "ok": True, "rendered": cleaned, "length": len(cleaned),
        "problem": P.validate_marketplace_title(raw, cleaned),
    })


@router.post("/api/attention/retry_group", dependencies=[TRAVEL_ONLY])
def api_attention_retry_group(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Retry every image affected by a single shared cause.

    Only offered for `config_blocked`, where by definition every row failed
    for the same reason — a wrong key, an unpaid account. Ticking 400 boxes
    to express "the thing I just fixed" is busywork, and the count is exact
    rather than limited to what the page happened to show.

    Deliberately NOT offered for rejections: those failed individually, on
    their own content, and a blanket retry there spends real money to be
    refused again.
    """
    if payload.get("key") != "config_blocked":
        raise HTTPException(400, "Only the configuration group can be retried as a whole.")

    project = _project(request, admin, db, payload.get("project_id"))
    rows = (
        db.query(SavedPoster)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status == "failed_processing",
                  SavedPoster.deleted_at.is_(None),
                  or_(SavedPoster.process_error.like("[auth]%"),
                      SavedPoster.process_error.like("[billing]%")),
                  _title_scope(db, project))
          .all()
    )
    for poster in rows:
        poster.pipeline_status = "greenlit"
        poster.process_attempts = 0
        poster.process_error = None
        poster.claimed_at = None
        poster.claimed_by = None
        # Named by hand: painted even while Step 1 is off (v266) — this is
        # how the owner sends the 95 parked for credit through both steps
        # as the test of step 1 by batch.
        poster.paint_requested_at = datetime.utcnow()
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title:
            P.recompute_title_status(db, title)

    log_activity(db, user=admin, action="pipeline_retry_group", target_type="pipeline",
                 details={"key": "config_blocked", "count": len(rows)})
    db.commit()
    return JSONResponse({"ok": True, "requeued": len(rows)})


@router.post("/api/attention/release")
def api_attention_release(
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Free a stale claim now rather than waiting for the reaper.

    Only touches rows that are genuinely claimed — releasing something a node
    is actively working on would hand the same item to a second machine.
    """
    freed = 0
    for pid in payload.get("poster_ids") or []:
        poster = db.query(SavedPoster).filter_by(id=pid).first()
        if poster is not None and poster.pipeline_status == "processing":
            poster.pipeline_status = "greenlit"
            poster.claimed_at = None
            poster.claimed_by = None
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                P.recompute_title_status(db, title)
            freed += 1
    for tid in payload.get("tracking_ids") or []:
        tracking = db.query(UploadTracking).filter_by(id=tid).first()
        if tracking is not None and tracking.status == "uploading":
            tracking.status = "pending"
            tracking.claimed_at = None
            tracking.claimed_by = None
            freed += 1

    log_activity(db, user=admin, action="pipeline_release", target_type="pipeline",
                 details={"freed": freed})
    db.commit()
    return JSONResponse({"ok": True, "freed": freed})


@router.post("/api/images/unusable", dependencies=[TRAVEL_ONLY])
def api_mark_unusable(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Take an image out of the pipeline permanently — "the AI cannot render
    this acceptably, and paying to try again is throwing money away".

    ════════════════════════════════════════════════════════════════════════
    NOT A DELETION
    ════════════════════════════════════════════════════════════════════════
    Everything stays: the source file, the poster row, the worker's pay for
    finding it, every generation that was attempted, and the reason. The only
    thing that changes is that the pipeline stops offering it work.

    That matters because the alternative — deleting it — destroys the answer
    to the question you will actually ask in three years: "why is there no
    listing for this artist?" A row that says
    `unusable: AI keeps merging her with the background` answers itself.

    `unusable` is in IN_PIPELINE_STATES, so re-greenlighting a date range
    cannot quietly drag it back and re-spend on the same bad output. Only
    `return_to_pipeline` below reverses it, deliberately.
    """
    poster_ids = payload.get("poster_ids") or []
    # Even from a travel tab, never a quote poster (quotes_view).
    from ..quotes_view import refuse_quote_posters
    refuse_quote_posters(db, poster_ids)
    reason = (payload.get("reason") or "").strip()
    if not poster_ids:
        raise HTTPException(400, "poster_ids is required.")
    if not reason:
        # Enforced, not optional. A blank reason makes this indistinguishable
        # from a bug three years from now, which is the whole thing we are
        # trying to avoid.
        raise HTTPException(400, "A reason is required — it is the only record of why.")

    posters = db.query(SavedPoster).filter(SavedPoster.id.in_(poster_ids)).all()
    now = datetime.utcnow()
    for poster in posters:
        poster.pipeline_status = "unusable"
        poster.unusable_reason = reason[:2000]
        poster.unusable_at = now
        poster.unusable_by = admin.username
        poster.claimed_at = None
        poster.claimed_by = None
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title:
            P.recompute_title_status(db, title)

    log_activity(db, user=admin, action="pipeline_unusable", target_type="pipeline",
                 details={"poster_ids": [p.id for p in posters], "reason": reason})
    db.commit()
    return JSONResponse({"ok": True, "count": len(posters)})


@router.post("/api/images/return_to_pipeline", dependencies=[TRAVEL_ONLY])
def api_return_to_pipeline(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Undo `unusable` — the model improved, or the judgement was wrong.

    Deliberately a separate, explicit action rather than something greenlight
    does by accident.
    """
    poster_ids = payload.get("poster_ids") or []
    # Even from a travel tab, never a quote poster (quotes_view).
    from ..quotes_view import refuse_quote_posters
    refuse_quote_posters(db, poster_ids)
    if not poster_ids:
        raise HTTPException(400, "poster_ids is required.")

    posters = (
        db.query(SavedPoster)
          .filter(SavedPoster.id.in_(poster_ids),
                  SavedPoster.pipeline_status == "unusable")
          .all()
    )
    for poster in posters:
        poster.pipeline_status = "greenlit"
        poster.process_attempts = 0
        poster.process_error = None
        # Named by hand: painted even while Step 1 is off (v266).
        poster.paint_requested_at = datetime.utcnow()
        # The reason is kept, not cleared: the history of "this was once
        # judged unusable" is worth more than a tidy row.
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title:
            P.recompute_title_status(db, title)

    log_activity(db, user=admin, action="pipeline_return", target_type="pipeline",
                 details={"poster_ids": [p.id for p in posters]})
    db.commit()
    return JSONResponse({"ok": True, "count": len(posters)})


@router.post("/api/storage/test")
def api_storage_test(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Prove this server can actually WRITE to the archive.

    Writes a small file and reports the result, rather than only opening a
    connection. The failure that happens in practice is a path that is
    readable but not writable — a login test passes that and you find out
    when a batch of generated images has nowhere to go.
    """
    from ..storage_remote import check
    ok, message = check(db, project=_project(request, admin, db))
    return JSONResponse({"ok": ok, "message": message})


@router.get("/review", response_class=HTMLResponse)
def review_page(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The review screen.

    Gated on the project's CAPABILITY, not on whether the gate is currently
    switched on. Turning it off releases nothing that was already waiting, so
    the page has to stay reachable to clear that backlog — the nav hides the
    tab once the backlog is empty, which is a display decision, not an
    access one.
    """
    project = _project(request, admin, db)
    if not project.has_review_gate:
        raise HTTPException(404, "This project has no review step.")
    return templates.TemplateResponse(
        request, "admin_review_images.html",
        {"user": admin, "admin": admin, "active_tab": "review",
         "project": project},
    )


# ═══════════════════════════════════════════════════════════════════════════
#  REVIEW GATE — admin approval of AI output
# ═══════════════════════════════════════════════════════════════════════════
#
# Only for projects that declare has_review_gate. Photoshop output is
# deterministic and has always gone straight to upload; GPT output varies, so
# it gets a look before anything is listed.
#
# The unit of review is the TITLE, not the image. You judge an artist's pair
# together — that is how a customer sees them, and it is the only way to spot
# "these two are basically the same picture".

def _safe_batch_size(db: Session, project) -> int:
    """Review batch size, or 0 (no batching) if the stored value is bad."""
    try:
        return int(P.get_setting(db, "review_batch_size", project=project) or 0)
    except Exception:
        return 0


def _reedit_door_filter():
    """The RE-EDITS door (v306): current pictures of live posters being
    re-edited that want a look — the old live picture itself until
    something is redone, then each new one waiting for a verdict. An
    approved new picture has left the door: it waits for REPLACED ON FAA
    on the title search."""
    from sqlalchemy import and_, or_
    return and_(SavedPoster.reedit_at.isnot(None),
                or_(ProcessedImage.review_status.in_(("pending", "held")),
                    ProcessedImage.id == SavedPoster.reedit_old_pid))


def _reedit_door(db: Session, project):
    return (db.query(ProcessedImage.id)
              .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.is_current == 1,
                      ProcessedImage.project_id == project.id,
                      SavedPoster.deleted_at.is_(None),
                      _reedit_door_filter()))


def _quotes_start_screen(db: Session, project) -> dict:
    from .. import quotes as Q
    return {"quotes": {**Q.page_counts(db, project), "runner": Q.runner_status()}}


@router.get("/api/quotes/look")
def api_quotes_look(
    request: Request,
    ids: str = Query(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    The RE-RENDER tick menu of one quote (owner, 2026-12-08): what its
    posters are made of, what the quote already avoids, and every part the
    engine can avoid. Read only. `ids`: the quote's picture ids, comma
    separated.
    """
    from .. import quotes as Q
    want = [int(x) for x in ids.split(",") if x.strip().isdigit()][:4]
    return {**Q.look_parts(db, want), "menu": Q.avoid_menu()}


@router.get("/api/review/dates")
def api_review_dates(
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Which save-dates have images waiting, and how many.

    Grouped by date because that is how the work arrives and how you will
    want to sit down to it — "everything since Monday", not "the next 40".
    """
    project = _project(request, admin, db)
    rows = (
        db.query(SavedPoster.original_save_date,
                 func.count(func.distinct(MasterTitle.id)),
                 func.count(ProcessedImage.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
          .filter(ProcessedImage.is_current == 1,
                  ProcessedImage.review_status == "pending",
                  ProcessedImage.project_id == project.id,
                  # A withdrawn picture's painting is never work (v239).
                  SavedPoster.deleted_at.is_(None),
                  # Re-edits of live posters wait in their own door (v306).
                  SavedPoster.reedit_at.is_(None))
          .group_by(SavedPoster.original_save_date)
          .order_by(SavedPoster.original_save_date.desc())
          .all()
    )
    return JSONResponse({
        "dates": [
            {"date": d.isoformat() if d else None, "titles": t, "images": i}
            for d, t, i in rows
        ],
        # Fresh attempts AWAITING review, not the superseded originals —
        # those keep status 'rerun' for ever as evidence, so counting them
        # left this button reading 4 with nothing to review (owner's find,
        # 2026-09-06).
        "reruns": db.query(func.count(ProcessedImage.id))
                    .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                    .filter(ProcessedImage.review_status == "pending",
                            ProcessedImage.is_current == 1,
                            ProcessedImage.attempt > 1,
                            SavedPoster.reedit_at.is_(None),
                            ProcessedImage.project_id == project.id).scalar() or 0,
        # Pictures LEFT FOR PHOTOSHOP, waiting in their own door. Current
        # rows only, the same spelling as every other count on this screen.
        "held": db.query(func.count(ProcessedImage.id))
                  .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                  .filter(ProcessedImage.review_status == "held",
                          ProcessedImage.is_current == 1,
                          SavedPoster.reedit_at.is_(None),
                          ProcessedImage.project_id == project.id).scalar() or 0,
        # RE-EDITS of live posters waiting for a look (v306): the old live
        # picture before anything is redone, and each new one to judge.
        "reedits": _reedit_door(db, project).count(),
        # QUOTE POSTERS (2026-12-07): what the renderer is doing, and the
        # quotes waiting on it (re-rendering) or set aside (parked by the
        # old re-render limit, removed v325). Absent for every other project.
        **(_quotes_start_screen(db, project)
           if project.processor in P.PRERENDERED_PROCESSORS else {}),
        # How many painted images the REVIEW EVERYTHING WAITING button loads
        # at once. 0 means all of them (batching off). The button label reads
        # this to say "REVIEW NEXT 20" instead of "everything". Guarded so a
        # garbage stored value degrades to "no batching" rather than killing
        # the review start screen (2026-09-11 audit).
        "batch_size": _safe_batch_size(db, project),
    })


@router.get("/api/review/queue")
def api_review_queue(
    request: Request,
    start: str = Query(""),
    end: str = Query(""),
    status: str = Query("pending"),
    sort: str = Query("saved"),
    batch: str = Query(""),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Every title awaiting review in a date range, with its images.

    `batch` is the title ids of the batch the screen already has open,
    comma-separated (v291). See "BATCH IT" below.

    Returns the WHOLE range in one call rather than paging. A review session
    is arrow-keyed at a couple of seconds per title, and a network round trip
    between each one would make it feel broken. Even 500 titles is a small
    JSON payload — the images themselves are fetched lazily as previews.
    """
    project = _project(request, admin, db)
    q = (
        db.query(ProcessedImage, SavedPoster, MasterTitle)
          .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(ProcessedImage.is_current == 1,
                  ProcessedImage.project_id == project.id,
                  # A withdrawn picture's painting is never work (v239).
                  SavedPoster.deleted_at.is_(None))
    )
    if status == "reedit":
        q = q.filter(_reedit_door_filter())
    else:
        q = q.filter(SavedPoster.reedit_at.is_(None))
    if status == "reedit":
        pass
    elif status == "rerun":
        # "Review reruns" means the FRESH attempts awaiting a verdict, not
        # the superseded originals (those keep status 'rerun' for ever, as
        # evidence). Asking for the originals gave the owner a button
        # reading 4 with nothing behind it (2026-09-06).
        q = q.filter(ProcessedImage.review_status == "pending",
                     ProcessedImage.attempt > 1)
    else:
        q = q.filter(ProcessedImage.review_status == status)
    if start:
        try:
            q = q.filter(SavedPoster.original_save_date >= date.fromisoformat(start))
        except ValueError:
            raise HTTPException(400, "Bad start date.")
    if end:
        try:
            q = q.filter(SavedPoster.original_save_date <= date.fromisoformat(end))
        except ValueError:
            raise HTTPException(400, "Bad end date.")

    # QUOTE POSTERS are reviewed by their number (the popularity rank),
    # which is also the order they upload in (owner, 2026-12-07).
    quotes_layout = project.processor in P.PRERENDERED_PROCESSORS
    if quotes_layout:
        sort = "number"
    # ── HOW THE QUEUE IS ORDERED — the admin's choice, remembered by the
    # screen (owner's ask, 2026-09-13). 'saved' is the old behaviour and
    # stays the default; an unknown word falls back to it rather than
    # erroring, so a stale stored value can never break the page.
    if sort == "number":
        order = (MasterTitle.external_id.asc().nullslast(),
                 SavedPoster.id.asc())
    elif sort == "modified":
        # Freshest paintings first — 'modified' is when the current
        # generation was painted, so a rerun that just came back leads.
        order = (ProcessedImage.created_at.desc().nullslast(),
                 SavedPoster.id.desc())
    else:
        order = (SavedPoster.original_save_date.asc(),
                 MasterTitle.external_id.asc().nullslast(),
                 SavedPoster.id.asc())
    rows = q.order_by(*order).all()

    # ── EVERY GENERATION OF EACH POSTER, NOT ONLY THE NEWEST ────────────
    #
    # The queue still SELECTS on the current row — which poster needs a
    # verdict is unchanged. What travels with it is the whole history, so
    # the screen can offer "v1 · v2 · v3" and the admin can settle on the
    # third attempt after a fourth came out worse (owner's ask 2026-09-09).
    #
    # One query for the lot rather than one per poster: a 500-title review
    # would otherwise be 500 round trips before the first picture appeared.
    poster_ids = [poster.id for _p, poster, _t in rows]
    siblings: dict[int, list] = {}
    if poster_ids:
        for row in (db.query(ProcessedImage)
                      .filter(ProcessedImage.saved_poster_id.in_(poster_ids))
                      .order_by(ProcessedImage.saved_poster_id.asc(),
                                ProcessedImage.attempt.asc(),
                                ProcessedImage.id.asc()).all()):
            siblings.setdefault(row.saved_poster_id, []).append(row)

    from .. import signature as SIG
    sig_base = SIG.settings_for(db, project)     # once per request, not per picture

    def _signature_for_screen(db_, project_, row):
        """What the screen should draw, or None when nothing is painted."""
        place = SIG.placement(db_, project_, row, base=sig_base)
        if place is None:
            return None
        return {
            "x_pct": place["x_pct"],
            "y_pct": place.get("y_pct", place["margin_pct"]),
            "w_pct": place["w_pct"],
            "opacity": place["opacity"],
            "margin_pct": place["margin_pct"],
            "dark": bool(place["dark"]),
            "url": "/admin/pipeline/signature_image",
        }

    # WHAT BACKGROUND EACH PICTURE SHOWS. What you chose wins. A picture
    # still waiting for you that was painted with the dashboard's old
    # one-colour default (the top colour alone, before the top-into-bottom
    # blend existed — 2026-09-29) shows TODAY's default instead, so the
    # blend reaches the pictures already waiting without you touching each
    # one. Approving sends what is shown, and the print file is rebuilt to
    # match. Anything released keeps what it was painted with.
    from ..imagefetch import normalise_background as _norm_bg
    default_bg = P.default_background(db, project)
    default_top = _norm_bg(str(P.get_setting(db, "gpt_background_color",
                                             project=project) or ""))

    def _bg_shown(p) -> str:
        chosen = _norm_bg(p.background_chosen)
        if chosen:
            return chosen
        painted = _norm_bg(p.background_color)
        if (p.review_status or "") in ("pending", "held") \
                and painted in ("", default_top):
            return default_bg
        return painted

    # How many step-2 pictures each painting has had, so a redo reads
    # "v2 step 2 #2" rather than two buttons that look the same.
    s2_rank: dict[int, int] = {}
    for _pid, rows_ in siblings.items():
        seen: dict[int, int] = {}
        for r in rows_:
            if (r.stage or 1) == 2 and not r.variant:
                seen[r.step2_from or 0] = seen.get(r.step2_from or 0, 0) + 1
                s2_rank[r.id] = seen[r.step2_from or 0]

    def _label(p) -> str:
        if (p.stage or 1) != 2:
            return f"v{p.attempt or 1}{p.variant or ''}"
        n = s2_rank.get(p.id) or s2_rank.get(p.healed_from or 0) or 1
        return (f"v{p.attempt or 1} step 2" + (f" #{n}" if n > 1 else "")
                + (p.variant or "") + (" · sky" if p.step2_sky else ""))

    def _version(p) -> dict:
        is_step2 = (p.stage or 1) == 2
        return {
            "processed_id": p.id,
            "attempt": p.attempt or 1,
            # STEP 2 (v266): which step made this picture, and the name the
            # version bar shows — "v2" for a painting, "v2 step 2" for the
            # flatten made from it.
            "stage": 2 if is_step2 else 1,
            "label": _label(p),
            # The painting a step-2 picture was made from, so the screen can
            # show photo, painting and step 2 side by side (owner, 2026-10-29).
            "step2_from": (p.step2_from or 0) if is_step2 else 0,
            # Made with the sky gradient prompt (v288).
            "sky": bool(p.step2_sky) if is_step2 else False,
            # 'b', 'c', … for a healed (brush-edited) derivative; '' for an
            # ordinary generation. The screen shows it as v1b, sorted inside
            # its family.
            "variant": p.variant or "",
            "filename": p.filename,
            "width": p.output_width,
            "height": p.output_height,
            "is_current": bool(p.is_current),
            "review_status": p.review_status or "",
            # Whether this generation's PICTURE still exists. A row marked
            # 'discarded' had its files removed when another generation was
            # approved, so the screen must not offer it — the row is the
            # audit record, not something you can still look at.
            "file_kept": (p.review_status or "") != "discarded",
            "created_at": p.created_at.isoformat() if p.created_at else "",
            "preview_url": f"/admin/pipeline/review/image/{p.id}",
            # The colour already flattened in, and whether there is a
            # transparent master to re-flatten from. No master means the
            # generation was opaque and the colour control does nothing —
            # so the screen hides it rather than offering a dead knob.
            # THE CHOSEN COLOUR WINS OVER THE PAINTED ONE. `background_chosen`
            # is what the admin picked and has not released yet, so it is what
            # the screen must show when he comes back to a poster he tweaked
            # earlier. Falling back to the painted colour is right for
            # everything he has not touched.
            "background_color": _bg_shown(p),
            # Where this poster's signature sits. The project's defaults with
            # the poster's own nudges over the top, worked out server-side so
            # the screen and the builder can never disagree about it — two
            # copies of one rule is two chances to drift.
            "signature": _signature_for_screen(db, project, p),
            # A step-2 picture comes back SOLID — the model paints the sky
            # itself — so there is nothing see-through to put a colour behind
            # and the colour controls would be a dead knob (owner, 2026-10-28).
            "can_recolor": bool(p.master_path) and not is_step2,
            "master_url": (f"/admin/pipeline/review/master/{p.id}"
                           if p.master_path and not is_step2 else ""),
            # The editor needs a full-size picture to work on; a step-2 row
            # has no print file until it is approved, so it edits its master.
            "edit_url": (f"/admin/pipeline/review/master/{p.id}?full=1"
                         if p.master_path else
                         f"/admin/pipeline/review/full/{p.id}"),
        }

    titles: dict = {}
    for processed, poster, title in rows:
        block = titles.setdefault(title.id, {
            "title_id": title.id,
            "external_id": title.external_id,
            "title": title.title,
            # The kind word from the sheet — city, castle, waterfall — shown
            # with its drawing so the judge has the same context the worker
            # had while choosing the photograph.
            "kind": title.description or "",
            "date": poster.original_save_date.isoformat() if poster.original_save_date else "",
            "images": [],
        })
        # Only generations whose picture still exists can be chosen. One whose
        # files were deleted when an earlier approval settled the choice is
        # left out entirely rather than offered and then failing to load.
        versions = [_version(p) for p in siblings.get(poster.id, [processed])
                    if (p.review_status or "") != "discarded"
                    or p.id == processed.id]
        block["images"].append({
            **_version(processed),
            "poster_id": poster.id,
            "source_url": f"/admin/file/{poster.id}",
            # Which search found the photograph — 'brave', 'google' or
            # 'pasted'. Empty for saves that predate the column, and the
            # screen then says nothing rather than guessing.
            "image_source": poster.image_source or "",
            # A quote poster's colourway ('W' / 'B'); '' for travel.
            "variant": poster.variant or "",
            # The owner's own picture (USE MY OWN PICTURE), so the review
            # card can say so — it is still judged like any painting.
            "admin_pick": bool(poster.added_by),
            "admin_pick_note": poster.added_note or "",
            "versions": versions,
        })

    # ── BATCH IT, IF THE DASHBOARD ASKS ─────────────────────────────────
    # The owner reviews in small batches on purpose: inspect N, release N,
    # then the next N. Fewer at a time means a forgotten RERUN cannot ride
    # along with a hundred others (his ask, 2026-09-11). The batch is the
    # FIRST N of whatever order he chose above — and because releasing a
    # batch removes it from the pending set, asking for the first N again
    # naturally returns the NEXT N. No page numbers to keep in step.
    # Only the "everything waiting" flow batches; a named DATE range or the
    # reruns list is targeted and returns whole.
    all_titles = list(titles.values())
    total_waiting = len(all_titles)
    # ONE spelling of the batch-size read (_safe_batch_size), shared with
    # /review/dates — two inline copies of "read it, tolerate garbage" is
    # exactly the drift this repo keeps paying for.
    size = (_safe_batch_size(db, project)
            if status == "pending" and not start and not end else 0)
    # A BATCH KEEPS ITS DESIGNS UNTIL IT IS SAVED (owner, 2026-11-01).
    # "The first N" is asked again on every reload — coming back to the
    # page, saving a Photopea edit, deleting a variant — and a repaint that
    # came back meanwhile is an OLDER design, so it sorted to the front,
    # pushed a design off the end, and was the first thing NEXT NOT MARKED
    # jumped to. So the screen sends the titles of the batch it has open
    # and gets exactly those back, still in the chosen order; what has
    # left review elsewhere drops out. Only when none are left (or the
    # screen sends none, after a save) is a new first N picked.
    keep = {int(x) for x in batch.split(",") if x.strip().isdigit()}
    shown = ([t for t in all_titles if t["title_id"] in keep]
             if size > 0 and keep else [])
    if not shown:
        shown = all_titles[:size] if size > 0 else all_titles

    return JSONResponse({"titles": shown,
                         # 'quotes' draws one colour per quote on pages of
                         # several (admin_review_images.js, quotes mode).
                         "layout": "quotes" if quotes_layout else "",
                         "count": len(shown),
                         "total_waiting": total_waiting,
                         "batch_size": size,
                         # What the screen sends back as `batch` until it
                         # saves; empty when this door does not batch.
                         "batch_title_ids": ([t["title_id"] for t in shown]
                                             if size > 0 else []),
                         "status": status,
                         # One colour, or "top/bottom" blended — see
                         # imagefetch.normalise_background.
                         "default_background": P.default_background(
                             db, project),
                         # The shortcut keys come from the settings rather
                         # than being written into the script, so changing
                         # them is a box on a screen and not a deploy.
                         "sig_keys": {
                             "left": str(P.get_setting(
                                 db, "signature_key_left",
                                 project=project) or ","),
                             "right": str(P.get_setting(
                                 db, "signature_key_right",
                                 project=project) or "."),
                         },
                         # The three decision keys (7 / 8 / 9 by default).
                         "review_keys": {
                             "rerun": str(P.get_setting(
                                 db, "review_key_rerun",
                                 project=project) or "7"),
                             "photoshop": str(P.get_setting(
                                 db, "review_key_photoshop",
                                 project=project) or "8"),
                             "keep": str(P.get_setting(
                                 db, "review_key_keep",
                                 project=project) or "9"),
                             "step2": str(P.get_setting(
                                 db, "review_key_step2",
                                 project=project) or "3"),
                         },
                         # Whether this project has step 2, so the screen can
                         # offer REDO STEP 2 and call RERUN what it now is —
                         # a repaint of both steps (v266).
                         "step2": P.step2_active(db, project)})


@router.get("/review/image/{processed_id}")
def serve_review_preview(
    processed_id: int,
    full: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stream a processed image for the review screen.

    Serves the 1200px PREVIEW by default, not the 4000px print file: two
    images per screen at full resolution is ~6 MB, which makes arrow-keying
    through 250 titles unusable. `full=1` fetches the real thing for when you
    want to look closely at one.
    """
    from ..storage_remote import read_bytes, StorageError

    processed = db.query(ProcessedImage).filter_by(id=processed_id).first()
    if processed is None:
        raise HTTPException(404, "No such image.")
    rel = processed.storage_path if full else (processed.preview_path or processed.storage_path)
    cache = _review_cache_file(rel, "raw")
    if cache.is_file():
        return Response(content=cache.read_bytes(), media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=3600"})
    try:
        # The project comes off the ROW, not off the request. This picture
        # was written by whichever project owns it, and it must be read back
        # with that project's storage settings — see the module note in
        # storage_remote.py for the day this was learnt.
        data = read_bytes(db, rel, project=P.resolve_project(db, processed.project_id))
    except StorageError as e:
        raise HTTPException(404, str(e))
    if not full:
        # THE SCREEN NEVER GETS PRINT PIXELS, whatever the row says. A row
        # with no preview_path used to fall back to the 4000×6000 print
        # file — the owner watched it trickle in twice (2026-09-06). If
        # what came back is big, it is downscaled to 1200px HERE, once,
        # and the small version is what gets cached. Self-healing: it no
        # longer matters why a preview is missing.
        if len(data) > 400_000:
            try:
                import io
                from PIL import Image
                with Image.open(io.BytesIO(data)) as img:
                    img.load()
                    if img.width > 1200 or img.height > 1200:
                        img.thumbnail((1200, 1200), Image.LANCZOS)
                    out = io.BytesIO()
                    img.convert("RGB").save(out, "JPEG", quality=85)
                    data = out.getvalue()
            except Exception:
                pass          # serving big beats serving a 500
        cache.parent.mkdir(parents=True, exist_ok=True)
        try:
            cache.write_bytes(data)
        except OSError:
            pass
    return Response(content=data, media_type="image/jpeg",
                    headers={"Cache-Control": "private, max-age=3600"})


@router.get("/review/master/{processed_id}")
def serve_review_master(
    processed_id: int,
    # v155 SHIPPED WITHOUT THIS PARAMETER while the body referenced `full` —
    # a NameError on every request, so the poster pane rendered EMPTY. The
    # owner's screenshot found it within the hour. The lesson is recorded in
    # MEGA_AUDIT.md: the undefined-name check missed a name that exists in a
    # SIBLING route's signature, and a sabotage-test of the new cache path
    # would have caught it before deploy.
    full: int = Query(0),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stream the TRANSPARENT original for the review screen.

    The live colour preview is done in the browser: this picture sits on a
    coloured box and the browser composites it. That is the same arithmetic
    the server does when flattening, so what you see is what you get — and it
    costs no round trip, so dragging a colour picker is instant.

    Two costs were stacking up here (owner's find, 2026-09-06 — "this area
    loads quite slow"):

      * the transparent master went out at its FULL generated size, and a
        full-art PNG is megabytes — reviewing needs eyes, not print pixels;
      * every view re-fetched it from the Storage Box over SFTP, transport
        handshake included.

    So: the master is downscaled once to display size (1000px, alpha kept —
    the live recolour and the eyedropper need the alpha, not the pixels),
    and both the fetch and the downscale are cached on THIS server's disk.
    The flatten-on-approve still uses the full master server-side; `full=1`
    still serves it to the browser when you truly want to pore over one.
    """
    from ..storage_remote import read_bytes, StorageError

    processed = db.query(ProcessedImage).filter_by(id=processed_id).first()
    if processed is None or not processed.master_path:
        raise HTTPException(404, "No transparent original for this image.")

    # Display copies go out as WEBP: a full-art PNG at 1000px is still one
    # to three megabytes, and the owner measured the pane lagging behind
    # the arrow keys (2026-09-06). WebP keeps the alpha the live recolour
    # needs at roughly a tenth of the bytes. `full=1` still serves the
    # untouched PNG master.
    variant = "full" if full else "dispw"
    media = "image/png" if full else "image/webp"
    cache = _review_cache_file(processed.master_path, variant)
    if cache.is_file():
        return Response(content=cache.read_bytes(), media_type=media,
                        headers={"Cache-Control": "private, max-age=3600"})
    try:
        data = read_bytes(db, processed.master_path,
                          project=P.resolve_project(db, processed.project_id))
    except StorageError as e:
        raise HTTPException(404, str(e))

    if not full:
        try:
            import io
            from PIL import Image
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                img = img.convert("RGBA")
                if img.width > 1000 or img.height > 1000:
                    img.thumbnail((1000, 1000), Image.LANCZOS)
                out = io.BytesIO()
                img.save(out, "WEBP", quality=82)
                data = out.getvalue()
        except Exception:
            # A failed conversion serves the original PNG and does NOT
            # cache it — caching PNG bytes under the webp key would make
            # every later hit lie about its content type.
            return Response(content=data, media_type="image/png",
                            headers={"Cache-Control": "private, max-age=3600"})
    cache.parent.mkdir(parents=True, exist_ok=True)
    try:
        cache.write_bytes(data)
    except OSError:
        pass              # a full disk must not break the review
    return Response(content=data, media_type=media,
                    headers={"Cache-Control": "private, max-age=3600"})


def _review_cache_file(rel_path: str, variant: str):
    """Where a review image's local copy lives — see app/review_cache.py."""
    from ..review_cache import cache_file
    return cache_file(rel_path, variant)


def print_treatment(width: int, sharpen: int, grain: int, quality: int) -> str:
    """The enlargement settings a print file was made with, as one string.

    `_build_print_file` writes it onto the row and compares it with what the
    settings say now; `app/print_remake.py` counts the rows that differ.
    """
    return json.dumps({"width": int(width), "sharpen": int(sharpen),
                       "grain": int(grain), "quality": int(quality)},
                      sort_keys=True)


def _build_print_file(db: Session, processed, color: str, project,
                      title=None) -> str:
    """
    Make the finished print file: the colour and the signature, one encode.

    ════════════════════════════════════════════════════════════════════════
    THIS IS THE ONLY PLACE A PRINT FILE IS MADE FOR A GATED PROJECT
    ════════════════════════════════════════════════════════════════════════
    It used to be called `_reflatten` and it only ever RE-made a file that
    the generator had already built, when the admin changed the colour.
    Since 2026-09-09 the generator does not build that file at all for a
    project with a review gate — see gpt_worker.process_one() — so this both
    builds it the first time and rebuilds it when something changes.

    Nothing here talks to OpenAI. The see-through original was kept at
    generation time precisely so that the colour, and now the signature, are
    a local re-render instead of paying for the picture again.

    ════════════════════════════════════════════════════════════════════════
    WHEN IT DOES NOTHING, AND WHY THAT LIST IS EXPLICIT
    ════════════════════════════════════════════════════════════════════════
    Work this expensive must be skipped whenever it would change nothing, so
    the four reasons to DO it are named rather than implied:

      · the file does not exist yet (`storage_path` is empty)
      · the colour is different from the one baked in
      · the signature that would be painted differs from the one already on
      · the enlargement settings differ from the ones it was made with
        (`print_treatment`, v295 — the Junique sharpen and grain)

    The last is why `signature_applied` is written onto the row. Without a
    record of what was painted, every approval would have to rebuild just in
    case, and a second approval of the same unchanged poster would redo
    several megabytes of work for nothing.

    Returns a note for the log, or "" if nothing needed doing.
    """
    import json as _json

    from ..imagefetch import (flatten_onto, make_preview,
                              normalise_background, upscale_to_width)
    from ..storage_remote import read_bytes, write_bytes
    from ..config import WORKSPACE_DIR
    from .. import signature as SIG

    if not processed.master_path:
        # An opaque generation has no see-through original, so its print
        # file was built at generation time and cannot be rebuilt here.
        return ""

    place = SIG.placement(db, project, processed)
    mark = SIG.load_mark(WORKSPACE_DIR, place["image"]) if place else None
    if place and mark is None:
        # A signature was asked for and the file is not there. Refusing is
        # the honest answer: silently shipping an unsigned poster is the
        # kind of quiet wrong outcome that is only noticed on the
        # marketplace, weeks later.
        raise RuntimeError(
            "A signature is switched on but its file is missing. Upload it "
            "again on the Settings page, or switch the signature off.")

    wanted_sig = _json.dumps(
        {k: place[k] for k in ("x_pct", "w_pct", "opacity", "dark")},
        sort_keys=True) if place else ""

    needs_file = not (processed.storage_path or "").strip()
    needs_colour = normalise_background(processed.background_color) \
        != normalise_background(color)
    needs_sig = (processed.signature_applied or "") != wanted_sig

    # HOW THE ENLARGEMENT IS DONE, recorded like the signature. Junique
    # refused plain Lanczos enlargements as "upscaled" (v294 added sharpening
    # and grain), so a print file made before a change of these settings is
    # out of date even though nothing else about it changed. NULL is a file
    # made before this record existed, which is exactly an old file.
    w = int(P.get_setting(db, "upscale_width_px", project=project) or 4000)
    sharpen = int(P.get_setting(db, "upscale_sharpen", project=project) or 0)
    grain = int(P.get_setting(db, "upscale_grain", project=project) or 0)
    quality = int(P.get_setting(db, "upscale_jpeg_quality", project=project) or 92)
    wanted_treatment = print_treatment(w, sharpen, grain, quality)
    needs_treatment = (processed.print_treatment or "") != wanted_treatment
    if not (needs_file or needs_colour or needs_sig or needs_treatment):
        return ""

    rel = (processed.storage_path or "").strip()
    if not rel and processed.stage == 2:
        # A STEP-2 picture (or a Photopea edit of one) has its own family of
        # names, read off its master: X_step2.png prints as X_step2.jpg. The
        # painting's name would collide with the painting's own print file —
        # for one of the 417 that is the LIVE file, which the approval below
        # then deletes as a loser (v266).
        rel = processed.master_path.rsplit(".", 1)[0] + ".jpg"
    if not rel and title is not None and processed.saved_poster is not None:
        rel, _name = P.storage_path_for(db, title, processed.saved_poster,
                                        project=project,
                                        attempt=processed.attempt or 1)
    if not rel:
        raise RuntimeError("Cannot work out where this print file should go.")
    # Never over the file a live listing is selling while it is re-edited.
    from .. import reedit as RE
    moved = RE.safe_print_path(db, processed, rel)
    if moved != rel:
        rel = moved
        needs_file = True
        if processed.preview_path in RE.spared_paths(db, processed.saved_poster):
            processed.preview_path = None

    tmpdir = WORKSPACE_DIR / "_recolor"
    tmpdir.mkdir(parents=True, exist_ok=True)
    raw = tmpdir / f"{processed.id}_master.png"
    flat = tmpdir / f"{processed.id}_flat.png"
    out = tmpdir / f"{processed.id}.jpg"
    prev = tmpdir / f"{processed.id}_preview.jpg"
    try:
        raw.write_bytes(read_bytes(db, processed.master_path, project=project))
        # Flatten THEN enlarge, the same order as generation. Doing it the
        # other way drags dark fringes along every soft edge. The signature
        # goes on AFTER the enlargement — see imagefetch.upscale_to_width().
        flatten_onto(raw, flat, color)
        overlay = (lambda im: SIG.paint(im, mark, place)) if place else None
        out_w, out_h = upscale_to_width(flat, width=w, sharpen=sharpen, grain=grain,
                                        quality=quality, dest=out,
                                        overlay=overlay)
        make_preview(out, prev)

        preview_rel = processed.preview_path
        if not preview_rel:
            bits = rel.rsplit("/", 1)
            preview_rel = (bits[0] + "/previews/" + bits[1]) if len(bits) == 2 \
                else f"previews/{rel}"

        write_bytes(db, rel, out.read_bytes(), project=project)
        write_bytes(db, preview_rel, prev.read_bytes(), project=project)
        # Drop the stale cached copies, or the review screen keeps showing
        # the old picture after a rebuild.
        from ..review_cache import clear as _clear_review_cache
        _clear_review_cache([rel, preview_rel, processed.master_path])

        processed.storage_path = rel
        processed.preview_path = preview_rel
        processed.output_width, processed.output_height = out_w, out_h
        processed.file_size = out.stat().st_size
        processed.signature_applied = wanted_sig
        processed.print_treatment = wanted_treatment
        what = []
        if needs_file: what.append("built")
        if needs_colour: what.append(f"colour {color}")
        if needs_sig and place: what.append("signature")
        if needs_treatment and not needs_file: what.append("sharpen and grain")
        return " · ".join(what)
    finally:
        for f in (raw, flat, out, prev):
            f.unlink(missing_ok=True)


# ════════════════════════════════════════════════════════════════════════════
#  SEND WORK BACK TO THE START — a testing tool, and destructive
# ════════════════════════════════════════════════════════════════════════════

def _recall_targets(db: Session, project, scope: str, title_ids: list):
    """
    Which posters a recall would touch. Read-only, so the preview uses it too.

    The preview and the run ask the SAME function, which is what stops the
    number on the screen being a different number from what the button does.

    ════════════════════════════════════════════════════════════════════════
    THE SCOPING GOES THROUGH `_title_scope`, NOT THROUGH A SECOND COPY
    ════════════════════════════════════════════════════════════════════════
    The first version of this function called `P.project_scope()` with a
    QUERY as its first argument. That function takes a project id and hands
    back a filter CONDITION, so the call raised TypeError and every press of
    the count button returned a 500 (owner's find, 2026-09-09). `_title_scope`
    at the top of this file already wraps `project_scope` correctly and is
    what every other endpoint here uses — rule 3c-ter, reuse the path that
    already works instead of writing a second one.
    """
    from ..models import MasterTitle, SavedPoster

    scoped_titles = (db.query(MasterTitle.id)
                       .filter(_title_scope(db, project))
                       .scalar_subquery())

    q = (db.query(SavedPoster)
           .filter(SavedPoster.deleted_at.is_(None),
                   SavedPoster.master_title_id.in_(scoped_titles)))

    if scope == "selected":
        # The ids the owner ticked in the Title Browser. They are MasterTitle
        # ids, exactly as the greenlight and pull-back buttons send, so the
        # three bulk actions on that panel all speak the same language.
        wanted = [int(n) for n in (title_ids or []) if str(n).strip().isdigit()]
        if not wanted:
            return []
        q = q.filter(SavedPoster.master_title_id.in_(
            db.query(MasterTitle.id)
              .filter(MasterTitle.id.in_(scoped_titles),
                      MasterTitle.id.in_(wanted))
              .scalar_subquery()))
    elif scope == "uploaded":
        q = q.filter(SavedPoster.pipeline_status == "uploaded")
    elif scope == "processed":
        q = q.filter(SavedPoster.pipeline_status == "processed")
    elif scope == "all":
        q = q.filter(SavedPoster.pipeline_status.in_(
            ("processed", "uploaded", "uploading", "failed_upload")))
    else:
        return []
    return q.all()


@router.post("/api/recall", dependencies=[TRAVEL_ONLY])
def api_recall(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Forget that these posters were painted, and put them back in Greenlight.

    ════════════════════════════════════════════════════════════════════════
    WHAT THIS IS FOR, AND WHY IT IS ALLOWED TO BE DESTRUCTIVE
    ════════════════════════════════════════════════════════════════════════
    Asked for on 2026-09-09. While the owner is testing a change to the
    painting, the alternative is claiming a title as a worker, finding an
    image, saving it, approving it and greenlighting it — for every single
    picture, every time. This puts the same posters back at the painting
    step in one press.

    ════════════════════════════════════════════════════════════════════════
    IT DELETES, AND THAT IS THE POINT — SO IT SAYS SO AND ASKS
    ════════════════════════════════════════════════════════════════════════
    The house rule is soft deletes and an audit trail that survives. This
    breaks it deliberately, because a recall that LEFT the old generations
    and upload rows behind would not be a recall: the poster would come back
    carrying its old pictures, the version picker would offer them, and the
    uploader would find a pending row and send the same title again.

    So the guards are at the door instead of in the data:

      · the caller must send `confirm` exactly, typed by a person
      · nothing outside the ACTIVE project can be reached, ever
      · every recall is written to the activity log with its counts
      · the worker's own saved photograph is never touched, so nothing
        anybody was paid for is destroyed

    The one thing it cannot undo is on the marketplace. That warning lives
    on the panel, where it is read, rather than only here.
    """
    from ..models import MasterTitle, SavedPoster, UploadTracking

    if (payload.get("confirm") or "").strip().upper() != "SEND BACK":
        raise HTTPException(400, 'Type SEND BACK to confirm.')

    project = _project(request, admin, db)
    scope = str(payload.get("scope") or "selected")
    posters = _recall_targets(db, project, scope, payload.get("title_ids") or [])
    if not posters:
        return JSONResponse({"ok": True, "posters": 0, "images": 0,
                             "uploads": 0, "files": 0})

    ids = [p.id for p in posters]
    rows = (db.query(ProcessedImage)
              .filter(ProcessedImage.saved_poster_id.in_(ids)).all())

    doomed = []
    for r in rows:
        doomed += [r.storage_path, r.preview_path, r.master_path]
    files = 0
    if doomed:
        from ..storage_remote import delete_paths
        from ..review_cache import clear as _clear_cache
        files = delete_paths(db, doomed, project=project)
        _clear_cache(doomed)

    uploads = (db.query(UploadTracking)
                 .filter(UploadTracking.saved_poster_id.in_(ids)).delete(
                     synchronize_session=False))
    images = (db.query(ProcessedImage)
                .filter(ProcessedImage.saved_poster_id.in_(ids)).delete(
                    synchronize_session=False))

    touched_titles = set()
    for poster in posters:
        # CLEARED TO NOTHING, not to 'greenlit'. greenlight_titles() refuses
        # anything already in the pipeline, so a poster left on a pipeline
        # status would be silently skipped by the very button this tool
        # exists to feed.
        poster.pipeline_status = None
        poster.process_attempts = 0
        poster.process_error = None
        poster.claimed_at = None
        poster.claimed_by = None
        poster.unusable_reason = None
        poster.unusable_at = None
        poster.unusable_by = None
        # DELIBERATELY NOT reset: poster.times_listed. It counts how many times
        # this listing has already gone live on the marketplace, and a recall
        # is precisely the moment we need that memory kept — the next send has
        # to carry the next letter ("Kyoto B", then "Kyoto C") so FAA does not
        # silently renumber it. Clearing it here would send the bare name again
        # and reintroduce the exact drift this counter exists to prevent.
        touched_titles.add(poster.master_title_id)

    for tid in touched_titles:
        t = db.query(MasterTitle).filter_by(id=tid).first()
        if t is not None:
            t.pipeline_status = None
            t.greenlit_at = None
            t.greenlit_by = None
            t.greenlit_source = None
            P.recompute_title_status(db, t)

    log_activity(db, user=admin, action="pipeline_recall", target_type="pipeline",
                 details={"project": project.slug, "scope": scope,
                          "posters": len(posters), "titles": len(touched_titles),
                          "images": images, "uploads": uploads,
                          "files_removed": files})
    db.commit()
    return JSONResponse({"ok": True, "posters": len(posters),
                         "titles": len(touched_titles), "images": images,
                         "uploads": uploads, "files": files})


@router.post("/api/recall/preview", dependencies=[TRAVEL_ONLY])
def api_recall_preview(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    What this would throw away. Same query as the real thing, no writes.

    It exists so the numbers can be read BEFORE the confirmation is typed.
    The difference between "12 pictures" and "1,400 pictures" is the whole
    reason this is two presses instead of one.
    """
    project = _project(request, admin, db)
    posters = _recall_targets(db, project, str(payload.get("scope") or "selected"),
                              payload.get("title_ids") or [])
    ids = [p.id for p in posters]
    images = (db.query(func.count(ProcessedImage.id))
                .filter(ProcessedImage.saved_poster_id.in_(ids)).scalar() or 0) \
        if ids else 0
    return JSONResponse({"ok": True, "posters": len(posters),
                         "titles": len({p.master_title_id for p in posters}),
                         "images": images})


@router.post("/api/review/remember")
def api_review_remember(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Keep a colour or a signature nudge WITHOUT approving anything.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS (owner, 2026-09-09)
    ════════════════════════════════════════════════════════════════════════
    Every tweak used to live only in the browser's memory until SAVE &
    RELEASE. Closing the tab, clicking a link, or a reload threw away every
    adjustment made since. His words: he will be doing hundreds of images at
    once, so losing them to one mis-click or one interruption is a blunder
    he cannot afford.

    ════════════════════════════════════════════════════════════════════════
    IT DECIDES NOTHING, AND THAT IS THE WHOLE POINT
    ════════════════════════════════════════════════════════════════════════
    This writes WHAT HE WANTS. It does not approve, does not build a print
    file, does not create upload work, and does not touch the columns that
    record what was actually painted. So there is no half-released state: a
    poster with a remembered colour and no decision is exactly as unreleased
    as one nobody has opened.

    KEEP / RERUN / UNUSABLE are deliberately NOT stored here. A decision is
    unsent intent, and a "pending decision" is a state no other part of the
    pipeline understands — the greenlight query, the funnel counts and the
    node would all have to learn it. Those stay in the browser instead.

    The one exception is LEAVE FOR PHOTOSHOP, which since v238 is sent as
    its own decision ('held', in /review/decide) rather than kept here. It
    needed no other part of the pipeline to learn anything: a held poster
    is still 'processed', exactly like a pending one, and the uploader only
    ever takes 'approved'.
    """
    from ..imagefetch import normalise_background
    import json as _json
    from .. import signature as SIG

    pid = payload.get("processed_id")
    processed = db.query(ProcessedImage).filter_by(id=pid).first()
    if processed is None:
        raise HTTPException(404, "No such image.")

    # SCOPED. Reached by an id from the page, so it gets the same check as
    # anything else that picks a row — see MULTIPROJECT.md.
    project = _project(request, admin, db)
    poster = db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
    title = (db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
             if poster else None)
    if title is None or P.project_for_title(db, title) is None \
            or P.project_for_title(db, title).id != project.id:
        raise HTTPException(404, "That image is not in this project.")

    changed = []

    sig = payload.get("signature")
    if isinstance(sig, dict):
        keep = {k: float(sig[k]) for k in SIG.NUMERIC_KEYS
                if isinstance(sig.get(k), (int, float))}
        keep["dark"] = bool(sig.get("dark"))
        processed.signature_json = _json.dumps(keep, sort_keys=True)
        changed.append("signature")

    if "background_color" in payload:
        raw_colour = str(payload.get("background_color") or "").strip()
        colour = normalise_background(raw_colour)
        # A value that is not a colour is refused, not stored: stored, it
        # would quietly become black at approval (parse_color never raises).
        if raw_colour and not colour:
            raise HTTPException(400, f"Not a background: {raw_colour!r}")
        # Written to the CHOSEN column, never to `background_color`. That one
        # means "already flattened into the file", and `_build_print_file`
        # compares against it — so writing here would tell the builder the
        # work was done and the old colour would ship.
        processed.background_chosen = colour or None
        changed.append("colour")

    if not changed:
        return JSONResponse({"ok": True, "saved": []})

    db.commit()
    return JSONResponse({"ok": True, "saved": changed})




def _store_variant_row(db, *, admin, project, title, poster, processed,
                       image, tool, detail):
    """
    File and record a FREE edited derivative of a generation — the tail of
    the Photopea save-back. (A home-made heal brush shared this tail for
    one version, v200–v201, and was removed at the owner's word once
    Photopea covered it better; the lettered-version machinery is what
    survives of it.)

    The rule for what the edit BECOMES: if the parent has a transparent
    master, the edit is the new MASTER whatever its mode — an editor that
    flattened the picture still hands back the thing the print file is
    built from, so a flattened edit becomes a fully opaque master rather
    than a small "print file" that would upload at editing size. A parent
    with no master (an opaque generation) gets its full-size file replaced
    under the lettered name instead.

    Returns (row, label). Commits nothing — the caller owns the commit.
    """
    from ..imagefetch import flatten_onto, make_preview, normalise_background
    from ..storage_remote import StorageError, write_bytes
    from ..pipeline import storage_path_for
    from ..config import WORKSPACE_DIR

    # ── The letter: next unused in this attempt's family ────────────────
    siblings = (db.query(ProcessedImage.variant)
                  .filter(ProcessedImage.saved_poster_id == poster.id,
                          ProcessedImage.attempt == processed.attempt,
                          ProcessedImage.variant.isnot(None)).all())
    used = {v for (v,) in siblings if v}
    letter = "b"
    while letter in used:
        letter = chr(ord(letter) + 1)
    if letter > "z":
        raise HTTPException(400, "This generation has been edited 25 times — "
                                 "rerun it instead.")

    # ── Files: the family's deterministic paths, plus the letter ────────
    is_step2 = processed.stage == 2
    if is_step2:
        # A step-2 picture's family is named after its own master
        # (X_step2.png), so its edit is X_step2b — never a name from the
        # painting's family, whose print file may be the LIVE one (v266).
        stem = processed.master_path.rsplit(".", 1)[0]
        ext = "jpg"
        name_stem = processed.filename.rsplit(".", 1)[0]
        name_ext = "jpg"
    else:
        base_rel, base_name = storage_path_for(db, title, poster, project=project,
                                               attempt=processed.attempt)
        stem, ext = base_rel.rsplit(".", 1)
        name_stem, name_ext = base_name.rsplit(".", 1)
    filename = f"{name_stem}{letter}.{name_ext}"
    parts = f"{stem}{letter}.{ext}".rsplit("/", 1)
    preview_rel = (parts[0] + "/previews/" + parts[1]) if len(parts) == 2 \
        else f"previews/{parts[0]}"

    # The flatten colour for the preview: what the parent shows right now.
    colour = (normalise_background(processed.background_chosen)
              or normalise_background(processed.background_color)
              or P.default_background(db, project))

    as_master = bool(processed.master_path)
    if as_master and image.mode != "RGBA":
        image = image.convert("RGBA")

    tmp_dir = WORKSPACE_DIR / "_gpt_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    edit_tmp = tmp_dir / f"variant_{processed.id}_{letter}.png"
    flat_tmp = tmp_dir / f"variant_{processed.id}_{letter}_flat.png"
    prev_tmp = tmp_dir / f"variant_{processed.id}_{letter}_prev.jpg"
    stored_size = 0
    try:
        image.save(edit_tmp, "PNG")
        stored_size = edit_tmp.stat().st_size
        master_rel = None
        storage_rel = ""
        if as_master:
            # Same deferred shape as generation: the print file is built at
            # approval, from this master, with colour and signature.
            master_rel = (f"{stem}{letter}.png" if is_step2
                          else f"{stem}{letter}_master.png")
            flatten_onto(edit_tmp, flat_tmp, colour)
            make_preview(flat_tmp, prev_tmp)
            write_bytes(db, master_rel, edit_tmp.read_bytes(), project=project)
        else:
            # An opaque parent has no master; the edited full-size file IS
            # the picture, saved under the family path with its letter.
            storage_rel = f"{stem}{letter}.{ext}"
            image.convert("RGB").save(flat_tmp, "PNG")
            make_preview(flat_tmp, prev_tmp)
            write_bytes(db, storage_rel, flat_tmp.read_bytes(), project=project)
        write_bytes(db, preview_rel, prev_tmp.read_bytes(), project=project)
    except StorageError as e:
        raise HTTPException(502, f"Edited, but could not store the result: {e}")
    finally:
        edit_tmp.unlink(missing_ok=True)
        flat_tmp.unlink(missing_ok=True)
        prev_tmp.unlink(missing_ok=True)

    # ── The row: same family, one letter on, current from this moment ───
    db.query(ProcessedImage).filter(
        ProcessedImage.saved_poster_id == poster.id,
        ProcessedImage.is_current == 1,
    ).update({ProcessedImage.is_current: 0}, synchronize_session=False)

    label = f"v{processed.attempt}{letter}"
    row = ProcessedImage(
        saved_poster_id=poster.id,
        project_id=processed.project_id,
        storage_path=storage_rel,
        filename=filename,
        file_size=stored_size,
        output_width=processed.output_width,
        output_height=processed.output_height,
        script_version=f"{tool} from #{processed.id}",
        processed_by="server",
        is_current=1,
        attempt=processed.attempt,
        variant=letter,
        healed_from=processed.id,
        preview_path=preview_rel,
        # An edit of a picture LEFT FOR PHOTOSHOP stays left: the edit is
        # made from the held door, and a 'pending' child would jump out of
        # that door into the normal queue the moment it was saved.
        review_status=(("held" if processed.review_status == "held" else "pending")
                       if processed.review_status else None),
        master_path=master_rel,
        background_color=(colour if as_master and not is_step2 else None),
        signature_json=processed.signature_json,
        # An edit of a step-2 picture is still a step-2 picture: no colour
        # controls, its own print-file name, and the same painting behind it.
        stage=processed.stage,
        step2_from=processed.step2_from,
        step2_sky=processed.step2_sky or 0,
    )
    db.add(row)
    db.flush()

    log_activity(db, user=admin, action=tool, target_type="processed_image",
                 target_id=row.id,
                 details={"from": processed.id, "label": label, **(detail or {})})
    return row, label


def _variant_parent_checked(request, admin, db, processed_id):
    """
    Load a generation row and prove it belongs to the admin's project —
    the shared front door of every variant endpoint (heal, edited, full,
    delete), reached by an id from the page.
    """
    processed = db.query(ProcessedImage).filter_by(id=processed_id).first()
    if processed is None:
        raise HTTPException(404, "No such image.")
    project = _project(request, admin, db)
    poster = db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
    title = (db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
             if poster else None)
    if title is None or P.project_for_title(db, title) is None \
            or P.project_for_title(db, title).id != project.id:
        raise HTTPException(404, "That image is not in this project.")
    return processed, poster, title, project


@router.get("/review/full/{processed_id}")
def serve_review_full(
    processed_id: int,
    request: Request,
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Stream a generation's FULL-SIZE opaque file — for the editor overlay.

    Only needed when a version has no transparent master (those go out
    through /review/master?full=1): editing the web-sized preview would
    hand a small picture back and quietly downgrade the print.
    """
    from ..storage_remote import StorageError, read_bytes

    processed, _poster, _title, project = \
        _variant_parent_checked(request, admin, db, processed_id)
    if not processed.storage_path:
        raise HTTPException(404, "This version has no full-size file — "
                                 "use its transparent master instead.")
    try:
        data = read_bytes(db, processed.storage_path, project=project)
    except StorageError as e:
        raise HTTPException(502, f"Could not fetch the file: {e}")
    media = "image/png" if processed.storage_path.lower().endswith(".png") \
        else "image/jpeg"
    from fastapi.responses import Response
    return Response(content=data, media_type=media)


@router.post("/api/review/edited", dependencies=[TRAVEL_ONLY])
async def api_review_edited(
    request: Request,
    processed_id: int = Form(...),
    file: UploadFile = File(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    File a picture edited in the Photopea overlay as a lettered version.

    Same rails as the heal brush: v1 edited becomes v1b, free, sorted in
    its family, losing files cleaned by the ordinary approval sweep. The
    editor is fluent-Photoshop territory — pen-tool selections, clone
    stamp — so this door accepts whatever PNG it hands back and applies
    the master-or-opaque rule in _store_variant_row.
    """
    from PIL import Image as _Image
    import io as _io

    processed, poster, title, project = \
        _variant_parent_checked(request, admin, db, processed_id)
    if (processed.review_status or "") == "discarded":
        raise HTTPException(409, "That version's picture was already deleted "
                                 "by an approval.")

    raw = await file.read()
    if len(raw) > 60 * 1024 * 1024:
        raise HTTPException(413, "That file is over 60 MB — export a PNG of "
                                 "the artwork itself, not a layered project file.")
    try:
        image = _Image.open(_io.BytesIO(raw))
        image.load()
    except Exception:
        raise HTTPException(400, "That is not an image the server can read — "
                                 "export as PNG and try again.")

    row, label = _store_variant_row(db, admin=admin, project=project,
                                    title=title, poster=poster,
                                    processed=processed, image=image,
                                    tool="edited",
                                    detail={"bytes": len(raw)})
    db.commit()
    return JSONResponse({"ok": True, "label": label, "processed_id": row.id})


@router.post("/api/review/variant/delete", dependencies=[TRAVEL_ONLY])
def api_review_variant_delete(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Delete a LETTERED version outright — row and files.

    A botched heal or edit used to squat on the version bar until an
    approval swept it (owner's find, 2026-09-14: "if i had healed wrongly
    i am stuck with it"). A lettered version cost nothing and proves
    nothing, so unlike a paid generation — whose row is the record of
    money spent and is never deleted — it can simply go.

    Two refusals keep the record straight: a PAID generation (no letter)
    is never deletable here, and a version that something else was edited
    FROM must outlive its children — delete v1c before v1b — or the
    provenance chain would dangle (the Diagnostics check
    healed_versions_are_sound watches exactly that).
    """
    from ..storage_remote import delete_paths

    processed, poster, _title, project = \
        _variant_parent_checked(request, admin, db, payload.get("processed_id"))
    if not processed.variant:
        raise HTTPException(400, "Only lettered versions can be deleted — "
                                 "a paid generation is the record of money spent.")
    child = (db.query(ProcessedImage)
               .filter(ProcessedImage.healed_from == processed.id).first())
    if child is not None:
        raise HTTPException(409, f"v{child.attempt}{child.variant or ''} was "
                                 f"made from this one — delete that first.")

    label = f"v{processed.attempt}{processed.variant}"
    removed = delete_paths(db, [processed.storage_path, processed.preview_path,
                                processed.master_path], project=project)

    was_current = bool(processed.is_current)
    parent = (db.query(ProcessedImage).filter_by(id=processed.healed_from).first()
              if processed.healed_from else None)
    db.delete(processed)
    db.flush()
    if was_current:
        # The spotlight goes back to the parent it was edited from, or to
        # the newest survivor if the parent is somehow gone.
        heir = parent or (db.query(ProcessedImage)
                            .filter(ProcessedImage.saved_poster_id == poster.id)
                            .order_by(ProcessedImage.attempt.desc(),
                                      ProcessedImage.id.desc()).first())
        if heir is not None:
            heir.is_current = 1

    log_activity(db, user=admin, action="variant_deleted",
                 target_type="processed_image", target_id=payload.get("processed_id"),
                 details={"label": label, "files_removed": removed,
                          "poster_id": poster.id})
    db.commit()
    return JSONResponse({"ok": True, "label": label, "files_removed": removed})


@router.post("/api/review/decide")
def api_review_decide(
    request: Request,
    payload: dict = Body(...),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """
    Record decisions on one or more processed images.

        approve  — release for upload
        hold     — LEAVE FOR PHOTOSHOP: out of the normal queue, not
                   released, waiting in its own door until edited and kept
        rerun    — discard and generate again; lands in the rerun list
        unusable — permanently out of the pipeline, reason required

    Batched because the reviewer approves a whole date range at the end of a
    session rather than one title at a time.
    """
    from ..imagefetch import normalise_background
    decisions = payload.get("decisions") or []
    if not decisions:
        raise HTTPException(400, "decisions is required.")

    now = datetime.utcnow()
    counts = {"approved": 0, "held": 0, "rerun": 0, "unusable": 0,
              "step2": 0, "withdrawn": 0, "files_removed": 0,
              "painting_kept_back": 0, "step2_off": 0, "other_project": 0,
              "parked": 0}
    batch_doomed: list = []
    # THE RULES ARE THE SERVER'S, NOT THE PAGE'S (v287). Until then only the
    # page stopped KEEP on a painting while step 2 was on, and only the page
    # stopped REDO STEP 2 while it was off — so a page loaded before the
    # catch-up released a painting all the way to the uploader. The project
    # is checked too, as every sibling endpoint already did.
    here = _project(request, admin, db)
    step2_on = P.step2_active(db, here)
    # QUOTE POSTERS: one decision covers both colours (app/quotes.py), so
    # the other colour's picture joins the list and goes through the same
    # approve / unusable code below. RE-RENDER is a request to the renderer.
    quotes_mode = here.processor in P.PRERENDERED_PROCESSORS
    if quotes_mode:
        from .. import quotes as Q
        decisions = Q.widen_to_pairs(db, decisions)
    # SKY GRADIENT with no sky prompt is refused BEFORE anything is saved:
    # decisions commit one at a time, so a refusal half way through would
    # leave the earlier ones done and the rest not (v288).
    sky_asked = any(d.get("action") == "step2" and d.get("sky") for d in decisions)
    if sky_asked and not str(P.get_setting(db, "step2_prompt_sky", project=here) or "").strip():
        raise HTTPException(409, "SKY GRADIENT is ticked, but the sky gradient "
                                 "version of the step 2 prompt is blank. Write it "
                                 "on the Settings page (Step 2), or untick it.")

    for item in decisions:
        doomed_here: list = []
        processed = db.query(ProcessedImage).filter_by(id=item.get("processed_id")).first()
        if processed is None:
            continue
        poster = db.query(SavedPoster).filter_by(id=processed.saved_poster_id).first()
        # A PAINTING OF A WITHDRAWN PICTURE IS NEVER DECIDED. Retire and USE
        # MY OWN PICTURE take the picture off its title while the review
        # screen may still hold its painting from an earlier load; approving
        # it would queue an upload of a picture that no longer exists. The
        # screen is told how many it dropped.
        if poster is None or poster.deleted_at is not None:
            counts["withdrawn"] += 1
            continue
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first() if poster else None
        owner = P.project_for_title(db, title) if title else None
        if owner is None or owner.id != here.id:
            counts["other_project"] += 1
            continue
        action = item.get("action")
        if action == "approve" and step2_on and (processed.stage or 1) != 2:
            counts["painting_kept_back"] += 1
            continue
        if action == "step2" and not step2_on:
            counts["step2_off"] += 1
            continue
        if action == "rerun" and quotes_mode:
            # A new look from the engine for BOTH colours, as often as he
            # likes (no limit since v325); nothing is painted here. `avoid`:
            # the quote's whole list as the tick menu left it (v326), or
            # absent when the menu never loaded (the list stays as it is).
            avoid = item.get("avoid")
            try:
                Q.request_rerender(db, processed, by=admin.username,
                                   avoid=avoid if isinstance(avoid, list) else None)
            except OSError as e:
                db.rollback()
                raise HTTPException(500, f"Could not ask the renderer for a new "
                                         f"look of {processed.filename}: {e}")
            counts["rerun"] += 1
            if title:
                P.recompute_title_status(db, title)
            db.commit()
            continue

        if action == "approve":
            # THE COLOUR IS SETTLED HERE, ON APPROVAL, AND NOWHERE ELSE.
            #
            # Approving is what releases the picture for upload, so it is the
            # last moment anybody looks at it. Recording the colour at the
            # same instant means an approved image can never be sitting in
            # the upload queue with nobody having decided what is behind it.
            # ── THE SIGNATURE PLACEMENT, RECORDED BEFORE THE BUILD ───────
            #
            # Written onto the row first, because `_build_print_file` reads
            # it back through `signature.placement()`. Doing it that way
            # means the builder has ONE source for where the mark goes,
            # whether it was called from here or from anywhere later —
            # rather than a placement passed in by one caller and read from
            # the row by another, which is two paths to one fact.
            sig = item.get("signature")
            if isinstance(sig, dict):
                from .. import signature as SIG_KEYS
                keep = {k: sig[k] for k in SIG_KEYS.NUMERIC_KEYS
                        if isinstance(sig.get(k), (int, float))}
                keep["dark"] = bool(sig.get("dark"))
                processed.signature_json = json.dumps(keep, sort_keys=True)

            # The colour the browser sent, then the one remembered from an
            # earlier visit, then the project default. The middle step is what
            # makes a tweak made yesterday still count today — without it, a
            # poster whose colour was set on another day would silently
            # release with the default.
            wanted = (normalise_background(item.get("background_color"))
                      or normalise_background(processed.background_chosen))
            if processed.master_path:
                if not wanted:
                    wanted = P.default_background(
                        db, P.project_for_title(db, title) if title else None)
                try:
                    _build_print_file(
                        db, processed, wanted,
                        P.project_for_title(db, title) if title else None,
                        title=title)
                except Exception as e:          # noqa: BLE001
                    # THE APPROVAL MUST FAIL, LOUDLY. Since 2026-09-09 this
                    # is not a cosmetic recolour of a file that already
                    # exists — for a gated project it is where the print
                    # file is MADE. Swallowing this would mark the poster
                    # approved, create its upload rows, and hand the
                    # marketplace a path with nothing behind it.
                    db.rollback()
                    raise HTTPException(
                        500, f"Could not build the print file for "
                             f"{processed.filename}: {e}")
                processed.background_color = wanted
            processed.review_status = "approved"

            # ── APPROVING AN OLDER GENERATION MAKES IT THE CURRENT ONE ───
            #
            # `is_current` is what the uploader reads, so choosing the third
            # attempt has to move that mark or the fourth one would be sent
            # to the marketplace instead. The losing generations are set
            # aside rather than deleted: their rows and (since 2026-09-09)
            # their files both stand, which is what the whole version picker
            # rests on. They are marked 'superseded' so they can never come
            # back round in the pending queue — a sibling left on 'pending'
            # would reappear as work with no picture anybody was waiting on.
            if poster is not None:
                losers = (db.query(ProcessedImage)
                            .filter(ProcessedImage.saved_poster_id == poster.id,
                                    ProcessedImage.id != processed.id).all())
                for other in losers:
                    other.is_current = 0
                    # 'held' too: a sibling left for Photoshop is settled
                    # the moment another generation of it is kept.
                    if (other.review_status or "") in ("pending", "", "held"):
                        other.review_status = "superseded"
                processed.is_current = 1

                # ── THE PICTURES NOBODY CHOSE ARE DELETED HERE ───────────
                #
                # Approving is the moment the choice between generations is
                # settled, so it is the moment the losing pictures stop
                # being worth their space. Each generation costs a 4000px
                # print file plus its see-through original, and a poster
                # rerun four times would otherwise hold four sets for ever
                # (the owner asked for this on 2026-09-09).
                #
                # THE ROWS STAY. Only the FILES go. The row is the record
                # that a generation happened, what it cost and what was
                # decided about it, and that record is the audit trail —
                # deleting it would leave the money spent on OpenAI with
                # nothing to point at. `storage_path` on a losing row now
                # names a file that is gone, which the row's
                # 'superseded' status already says.
                #
                # Tidying must never be able to fail an approval: see
                # `delete_paths`, which swallows everything and reports a
                # count. Anything it leaves behind shows up in Diagnostics
                # as an orphan file, so the net is already there.
                # NEVER A FILE THE KEPT PICTURE IS USING. Two rows of one
                # poster can name the same path — an edit built at approval
                # takes its family's print-file name, which is the parent's
                # own — and deleting the loser's copy would delete the file
                # just built (found building step 2, v266, where the parent
                # of one of the 417 owns the LIVE print file).
                kept_paths = {processed.storage_path, processed.preview_path,
                              processed.master_path}
                # RE-EDIT (v306): approving the OLD live picture again ends
                # the re-edit; approving a new one keeps the old picture's
                # files until the owner ticks REPLACED ON FAA, because the
                # shop is still selling it until he swaps it.
                if RE.in_reedit(poster) and processed.id == poster.reedit_old_pid:
                    RE.clear(poster)
                old_live = poster.reedit_old_pid if RE.in_reedit(poster) else None
                for other in losers:
                    if other.id == old_live:
                        if (other.review_status or "") != "discarded":
                            other.review_status = "superseded"
                        continue
                    # A row already emptied on an earlier approval is skipped,
                    # so pressing approve twice does not count the same files
                    # again and does not have to reach the Storage Box at all.
                    if (other.review_status or "") == "discarded":
                        continue
                    doomed_here += [p for p in (other.storage_path,
                                                 other.preview_path,
                                                 other.master_path)
                                     if p and p not in kept_paths]
                    # 'discarded' rather than 'superseded' ON PURPOSE. The two
                    # look alike and mean different things: superseded is "set
                    # aside, the picture is still there", discarded is "the
                    # picture has been deleted". The version picker reads this
                    # to decide what it may still offer, and one word for both
                    # would offer a version whose file is gone — which is the
                    # exact family of bug that started this work.
                    other.review_status = "discarded"
                # COLLECTED, NOT DELETED YET. Every file operation opens its
                # own connection to the Storage Box, so deleting inside this
                # loop meant one extra sign-in per approved poster on top of
                # the download and two uploads the rebuild already costs.
                # The whole batch goes in one call after the loop.
            # RELEASING IS WHAT CREATES THE UPLOAD WORK.
            #
            # On the Photoshop path, report_processed() seeds an upload row
            # per enabled account the moment the derivative exists — there is
            # no gate to wait for. A gated project cannot do that: seeding at
            # generation time would queue an image for the marketplace before
            # anyone had looked at it, which is the one thing the gate is for.
            #
            # So the rows are created HERE, on approval. Without this the
            # review screen said "released", the funnel showed 'processed',
            # and nothing ever uploaded — because no upload row existed for
            # the dispatcher to find.
            # A RE-EDITED poster is never queued for upload (v306): the
            # owner swaps the picture on FineArtAmerica by hand.
            if poster is not None and title is not None \
                    and not RE.in_reedit(poster):
                P.ensure_upload_rows(db, poster=poster, title=title,
                                     processed=processed,
                                     project=P.project_for_title(db, title))
            # A LIVE poster stays live. One of the 417 that went round
            # again for a repaint came back 'processed'; approving its
            # new picture does not send it again (its 'uploaded' row is
            # left alone by ensure_upload_rows — RE-UPLOAD on the Listing
            # check tab is the way, v289), so it says 'uploaded' again.
            if poster is not None:
                P.restore_live_status(db, poster)
            # The review cache exists to make revisiting fast; once an image
            # is approved and heading for upload nobody reviews it again, so
            # this is the right moment — and the ONLY moment — to let it go.
            from ..review_cache import clear as _clear_review_cache
            _clear_review_cache([processed.storage_path, processed.preview_path,
                                 processed.master_path])
            counts["approved"] += 1

        elif action == "hold":
            # ── LEFT FOR PHOTOSHOP: ITS OWN QUEUE, NOT A BROWSER MARK ────
            #
            # Until v238 this mark lived only in the browser, so the image
            # stayed 'pending' and kept its place in the normal queue. With
            # twenty of them waiting, REVIEW NEXT 20 loaded the same twenty
            # every time and no new work could be reached (owner,
            # 2026-09-27). 'held' takes it out of the pending counts and the
            # batch, and JUST THE PHOTOSHOP ONES is the door back in.
            #
            # Nothing is released and nothing is deleted. The generation on
            # screen becomes the current one, exactly as approving would
            # make it, so the door reopens on the version he chose. The
            # siblings keep their statuses: he may still pick another one
            # when he comes back to it.
            processed.review_status = "held"
            if poster is not None:
                (db.query(ProcessedImage)
                   .filter(ProcessedImage.saved_poster_id == poster.id,
                           ProcessedImage.id != processed.id)
                   .update({ProcessedImage.is_current: 0},
                           synchronize_session=False))
            processed.is_current = 1
            # No colour or signature is written here: tweaks are already
            # kept on the row by /review/remember as he makes them.
            counts["held"] += 1
        elif action == "rerun":
            processed.review_status = "rerun"
            # The rejected generation is set aside, never deleted — its row
            # AND its file both stand, so the next review can offer it as
            # "v2" and you can settle on it if the new one comes out worse.
            processed.is_current = 0
            # No generation of this poster is the current one until the new
            # one lands. Any sibling still reading 'pending' is closed off
            # here: leaving one would put a picture nobody is waiting on
            # back in the queue the moment the fresh attempt supersedes it.
            if poster is not None:
                for other in (db.query(ProcessedImage)
                                .filter(ProcessedImage.saved_poster_id == poster.id,
                                        ProcessedImage.id != processed.id).all()):
                    other.is_current = 0
                    if (other.review_status or "") in ("pending", "held"):
                        other.review_status = "superseded"
            if poster:
                poster.pipeline_status = "greenlit"
                poster.process_attempts = 0
                poster.process_error = None
                # Named by hand, so it is painted even while Step 1 is
                # switched off (v266 — SavedPoster.paint_requested_at).
                poster.paint_requested_at = now
            counts["rerun"] += 1

        elif action == "step2":
            # ── REDO STEP 2, WITHOUT REPAINTING (v266) ───────────────────
            #
            # The picture on screen decides the painting: a PAINTING version
            # (the owner picked v1 or v3 in the version bar) is flattened
            # again as it is; a STEP-2 picture is redone from the painting it
            # came from. That is what "redo on v2 instead of paying for a new
            # painting" means (owner, 2026-10-28).
            source = processed
            if (processed.stage or 1) == 2:
                source = (db.query(ProcessedImage)
                            .filter_by(id=processed.step2_from).first()
                          if processed.step2_from else None)
            if source is None or not (source.master_path or source.storage_path) \
                    or (source.review_status or "") == "discarded":
                raise HTTPException(409, "That painting's files are gone — "
                                         "REPAINT it instead.")
            # Everything else steps aside; step-2 pictures are KEPT (with
            # their files) as 'rerun', so the next review can still offer
            # them if the redo comes out worse.
            for other in (db.query(ProcessedImage)
                            .filter(ProcessedImage.saved_poster_id == processed.saved_poster_id,
                                    ProcessedImage.id != source.id).all()):
                other.is_current = 0
                if (other.review_status or "") in ("pending", "held"):
                    other.review_status = "rerun" if (other.stage or 1) == 2 \
                        else "superseded"
            source.is_current = 1
            source.review_status = "step2"
            source.step2_attempts = 0
            source.step2_error = None
            # Which prompt this redo is sent: set on EVERY redo, so a tick
            # used once does not follow the painting into the next one.
            source.step2_sky = 1 if item.get("sky") else 0
            counts["step2"] += 1

        elif action == "unusable":
            reason = (item.get("reason") or "").strip()
            if not reason:
                raise HTTPException(400, "A reason is required to mark an image unusable.")
            processed.review_status = "unusable"
            if poster:
                poster.pipeline_status = "unusable"
                poster.unusable_reason = reason[:2000]
                poster.unusable_at = now
                poster.unusable_by = admin.username
            counts["unusable"] += 1
        else:
            continue

        processed.reviewed_at = now
        processed.reviewed_by = admin.username
        if title:
            P.recompute_title_status(db, title)
        # ── EACH DECISION IS SAVED ON ITS OWN (v286) ─────────────────────
        #
        # One commit at the end held SQLite's write lock from the first
        # decision's write to the last, across every print file built in
        # between — 10 to 17 seconds a SAVE chunk. Everything else that
        # writes waits 5 seconds and then fails: the painting thread could
        # not record batch #52 after OpenAI took it, and the worker's hello
        # got a 500 (owner's screenshot, 2026-10-29). Committing here means
        # the next build runs with the database free. A later failure in
        # the same chunk now keeps the decisions before it, and pressing
        # SAVE again repeats them harmlessly (a rebuild is skipped when
        # nothing changed). The files are only queued for deletion once
        # their decision is saved.
        db.commit()
        batch_doomed += doomed_here

    # ── THE TIDY-UP, ONCE, AT THE END ────────────────────────────────────
    #
    # One connection for the batch instead of one per poster. It runs after
    # every decision is recorded, so a Storage Box having a moment cannot
    # cost the owner an approval he had already made — the files simply
    # stay, and `check_orphan_files` in diagnostics.py reports them.
    if batch_doomed:
        from ..storage_remote import delete_paths
        from ..review_cache import clear as _clear_cache
        counts["files_removed"] = delete_paths(
            db, batch_doomed, project=here)
        _clear_cache(batch_doomed)

    log_activity(db, user=admin, action="pipeline_review", target_type="pipeline",
                 details=counts)
    db.commit()
    return JSONResponse({"ok": True, **counts})

@router.get("/api/stats")
def api_stats(
    request: Request,
    project_id: Optional[int] = Query(None),
    days: int = Query(30, ge=7, le=365),
    admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Aggregates for the pipeline charts — per-day uploads plus all-time totals."""
    project = _project(request, admin, db, project_id)
    history = P.upload_history(db, days=days)

    totals = {
        "processed": db.query(func.count(ProcessedImage.id))
                       .filter(ProcessedImage.project_id == project.id,
                               ProcessedImage.is_current == 1).scalar() or 0,
        "uploaded": db.query(func.count(UploadTracking.id))
                      .filter(UploadTracking.project_id == project.id,
                              UploadTracking.status == "uploaded").scalar() or 0,
        "removed": db.query(func.count(UploadTracking.id))
                     .filter(UploadTracking.project_id == project.id,
                             UploadTracking.status == "removed").scalar() or 0,
        "pending": db.query(func.count(UploadTracking.id))
                     .filter(UploadTracking.project_id == project.id,
                             UploadTracking.status == "pending").scalar() or 0,
    }

    counts = [h["count"] for h in history]
    active = [c for c in counts if c > 0]
    return JSONResponse({
        "ok": True,
        "history": history,
        "totals": totals,
        "best_day": max(counts) if counts else 0,
        "avg_active_day": round(sum(active) / len(active), 1) if active else 0,
        "days_active": len(active),
    })
