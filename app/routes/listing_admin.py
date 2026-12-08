"""
Dashboard API for listing reconciliation — /admin/listings.

MASTER level, not per project. A listing belongs to an ACCOUNT, and one
FineArtAmerica account carries both niches; showing this inside a project
would hide half of it from the other one.

Everything here is started by hand. There is no schedule and no automatic
mode, by the owner's instruction — the same as the TeePublic tab. He runs it
when he wants to know.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from .. import listing_check as LC
from .. import pipeline as P
from ..audit import log as log_activity
from ..auth import require_admin
from ..db import get_db
from ..models import (ActivityLog, ListingSweep, PipelineJob, UploadAccount,
                      UploadTracking)
from ..templating import templates

router = APIRouter(prefix="/admin", tags=["listing-admin"])

JOB_KIND = "listing_check"
LIVE_JOB = ("queued", "running")


@router.get("/listings", response_class=HTMLResponse)
def listings_page(request: Request, admin=Depends(require_admin),
                  db: Session = Depends(get_db)):
    # `user` is NOT optional and is not the same as `admin`: base.html picks
    # which navigation to draw with `user.role`, and Jinja treats a missing
    # name as falsy rather than raising. Omitting it rendered the page with
    # NO navigation at all — no error, no warning, just a screen you cannot
    # leave. `active_tab` is what highlights the current one.
    return templates.TemplateResponse(
        request, "admin_listings.html",
        {"user": admin, "admin": admin, "active_tab": "listings"},
    )


# ════════════════════════════════════════════════════════════════════════════
#  READING
# ════════════════════════════════════════════════════════════════════════════

@router.get("/api/listings/overview")
def api_overview(admin=Depends(require_admin), db: Session = Depends(get_db)):
    sweep = LC.active(db)
    have, missing = LC.ready(db)

    return JSONResponse({
        "accounts": [{
            "id": a.id,
            "name": a.name,
            "artist_name": a.artist_name or "",
            "ready": bool((a.artist_name or "").strip()),
            # Scoped to THIS marketplace, exactly as `counts()` scopes it.
            # Without the target_site filter this column counted every
            # upload row on the account and the panel above counted only
            # FineArtAmerica ones — so the screen said "19 listings" and
            # "0 can be checked" at the same time, with no way to tell which
            # was lying. Two counts on one screen must be countable the same
            # way or they will eventually disagree.
            "claimed": db.query(UploadTracking).filter_by(
                account_id=a.id, status="uploaded",
                target_site=LC.MARKETPLACE).count(),
            # RE-UPLOAD (v289): what the button would take now, and where
            # the ones already sent back stand.
            "relistable": P.relistable(db, a.id).count(),
            "relist_waiting": db.query(UploadTracking).filter_by(
                account_id=a.id, status=P.RELIST_WAITING).count(),
            "relist_queued": db.query(UploadTracking).filter(
                UploadTracking.account_id == a.id,
                UploadTracking.relisted_at.isnot(None),
                UploadTracking.status.in_(("pending", "failed", "uploading"))).count(),
            "relist_live": db.query(UploadTracking).filter(
                UploadTracking.account_id == a.id,
                UploadTracking.relisted_at.isnot(None),
                UploadTracking.status == "uploaded").count(),
        } for a in LC.accounts(db)],
        "counts": LC.counts(db, sweep),
        "sweep": _sweep_payload(db, sweep) if sweep else None,
        # ── THE MACHINE PANEL MUST BE THERE WHEN THERE IS NO SWEEP TOO ───
        #
        # It was hung off the RUNNING sweep, so the moment a sweep finished
        # the whole panel disappeared — and the owner, looking for it
        # afterwards, could not find it at all (2026-09-09). The question
        # "what did the worker machine actually do" is asked most often
        # AFTER the thing has stopped, which is exactly when it was hidden.
        #
        # So it falls back to the most recent finished sweep. `sweep_id` and
        # `live` say which of the two is being shown, so the screen never
        # presents an old log as if it were happening now.
        "machine": _last_machine(db, sweep),
        "history": [{
            "id": s.id, "status": s.status, "account_id": LC.sweep_scope(s),
            "started_at": s.started_at.isoformat() if s.started_at else None,
            "finished_at": s.finished_at.isoformat() if s.finished_at else None,
            "note": s.note or "",
        } for s in (db.query(ListingSweep)
                      .filter(ListingSweep.status.in_(LC.FINISHED))
                      .order_by(ListingSweep.id.desc()).limit(5).all())],
        "settings": {
            "listing_check_chunk":  int(P.get_setting(db, "listing_check_chunk")),
            "listing_check_gap_ms": int(P.get_setting(db, "listing_check_gap_ms")),
        },
    })


@router.get("/api/listings/findings")
def api_findings(admin=Depends(require_admin), db: Session = Depends(get_db)):
    return JSONResponse(LC.findings(db))


def _sweep_payload(db: Session, sweep: ListingSweep) -> dict:
    return {
        "id": sweep.id,
        "status": sweep.status,
        "note": sweep.note or "",
        "started_at": sweep.started_at.isoformat() if sweep.started_at else None,
        "started_by": sweep.started_by,
        "attempts": sweep.attempts or 0,
        "counts": LC.counts(db, sweep),
        # The guard against a wrong artist name. Surfaced on the RUNNING
        # sweep, not only at the end, so a bad address is caught two minutes
        # in rather than an hour in.
        "suspect": LC.artist_name_suspect(db, sweep),
        "working": bool(_live_jobs(db, sweep)),
        "job": _job_payload(db, sweep),
    }


# ════════════════════════════════════════════════════════════════════════════
#  "IS IT STUCK?" — ANSWERED FROM THE JOB'S OWN HEARTBEAT
# ════════════════════════════════════════════════════════════════════════════

def _last_machine(db: Session, active: Optional[ListingSweep]) -> Optional[dict]:
    """
    What the worker machine is doing, or was doing last time.

    The running sweep if there is one; otherwise the newest sweep of any
    kind, so the log survives the sweep that produced it. Returns None only
    when no sweep has ever been started, which is the one case where there
    is genuinely nothing to say.
    """
    sweep = active or (db.query(ListingSweep)
                         .order_by(ListingSweep.id.desc()).first())
    if sweep is None:
        return None
    payload = _job_payload(db, sweep)
    if payload is None:
        return None
    payload["sweep_id"] = sweep.id
    payload["sweep_status"] = sweep.status
    payload["live"] = bool(active)
    return payload


def _sweep_jobs(db: Session, sweep: ListingSweep) -> list[PipelineJob]:
    """Every job ever created for this sweep, newest first."""
    import json

    out = []
    for job in (db.query(PipelineJob)
                  .filter(PipelineJob.kind == JOB_KIND)
                  .order_by(PipelineJob.id.desc()).limit(200).all()):
        try:
            payload = json.loads(job.payload_json or "{}")
        except (TypeError, ValueError):
            payload = {}
        if payload.get("sweep_id") == sweep.id:
            out.append(job)
    return out


def _job_payload(db: Session, sweep: ListingSweep) -> Optional[dict]:
    """
    What the worker machine is doing right now, in its own words.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    The owner watched a sweep sit at "0 of 15 in this sweep" and had no way
    to tell the difference between four situations that look identical on
    screen: the worker machine is switched off, it is busy with a Photoshop
    job and has not reached this one, it is checking addresses and simply
    has not reported yet, or it died mid-chunk. His words on 2026-09-09:
    "how do I know if it's stuck? Need some sort of log."

    So this hands back the job's own log lines and, more importantly, the
    heartbeat: `last_report_at` is stamped on every line the machine writes.
    "Is it alive" is a question about the last thing it SAID — never about
    how long ago it started, which is the mistake that once cancelled a
    perfectly healthy hour-long job at minute 45.

    `quiet_for_s` is the raw number of seconds since it last spoke. The
    screen decides what to call that; nothing here declares it stuck,
    because a chunk legitimately reports only once every 25 addresses.
    """
    jobs = _sweep_jobs(db, sweep)
    if not jobs:
        return None
    job = jobs[0]
    last = job.last_report_at or job.started_at or job.created_at
    quiet = (datetime.utcnow() - last).total_seconds() if last else None
    lines = [ln for ln in (job.log_text or "").splitlines() if ln.strip()]
    return {
        "id": job.id,
        "status": job.status,
        "progress": job.progress or 0,
        # WHICH MACHINE. The listing check is a Windows-node job, never the
        # Linux server: FineArtAmerica answers 403 to the server for these
        # pages, public ones included. Naming the machine on the screen is
        # what stops "it is stuck" being investigated on the wrong box.
        "machine": job.claimed_by or "",
        "created_at": job.created_at.isoformat() if job.created_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "last_report_at": job.last_report_at.isoformat() if job.last_report_at else None,
        "quiet_for_s": int(quiet) if quiet is not None else None,
        "error": (job.error or "")[:1000],
        # The tail only. A full chunk writes a line every 25 addresses, so
        # forty lines is several minutes of history and the whole log would
        # be a large payload every five seconds for no extra meaning.
        "log": lines[-40:],
        "chunks": len(jobs),
    }


def _live_jobs(db: Session, sweep: ListingSweep) -> list[PipelineJob]:
    """Jobs belonging to THIS sweep that are still queued or running."""
    import json

    out = []
    for job in (db.query(PipelineJob)
                  .filter(PipelineJob.kind == JOB_KIND,
                          PipelineJob.status.in_(LIVE_JOB)).all()):
        try:
            payload = json.loads(job.payload_json or "{}")
        except (TypeError, ValueError):
            payload = {}
        if payload.get("sweep_id") == sweep.id:
            out.append(job)
    return out


# ════════════════════════════════════════════════════════════════════════════
#  DOING
# ════════════════════════════════════════════════════════════════════════════

def dispatch_chunk(db: Session, sweep: ListingSweep, *, by: str) -> int:
    """
    Send the next batch of addresses to the worker machine.

    ONE definition, three callers — the START button, the node's own report
    handing over to the next chunk, and the stall sweeper picking up after a
    job that died. A second copy of "how does a chunk go out" is how the
    automatic path and the manual path drift into behaving differently, and
    the automatic one is the path nobody is watching.

    Returns how many addresses went out. Zero means there is nothing left.
    """
    size = int(P.get_setting(db, "listing_check_chunk"))
    items = LC.next_chunk(db, sweep, size)
    if not items:
        return 0

    P.create_job(db, kind=JOB_KIND, payload={
        "sweep_id": sweep.id,
        "marketplace": LC.MARKETPLACE,
        "items": items,
        "gap_ms": int(P.get_setting(db, "listing_check_gap_ms")),
        # How often the node posts back mid-chunk. Also how quickly STOP
        # lands, since the reply to each post is the only way it can hear.
        "report_every": 25,
    }, requested_by=by)
    return len(items)


@router.post("/api/listings/start")
def api_start(payload: dict = Body(default={}), admin=Depends(require_admin),
              db: Session = Depends(get_db)):
    """
    Begin a sweep. Manual only — there is no schedule, by instruction.
    `account_id` (optional, owner 2026-12-08): check ONE account's listings
    only; absent or null = every account, as before.
    """
    if LC.active(db) is not None:
        raise HTTPException(409, "A sweep is already running.")

    have, missing = LC.ready(db)
    if not have:
        raise HTTPException(
            409, "No account has an artist name on file, so no address can "
                 "be built. Add one to each account first.")
    account_id = (payload or {}).get("account_id")
    if account_id not in (None, ""):
        try:
            account_id = int(account_id)
        except (TypeError, ValueError):
            raise HTTPException(400, "account_id must be a number.")
        if account_id not in {a.id for a in have}:
            raise HTTPException(
                409, "That account has no artist name on file (or is not a "
                     "FineArtAmerica account), so its addresses cannot be built.")
        have, missing = [a for a in have if a.id == account_id], []
    else:
        account_id = None

    sweep = ListingSweep(marketplace=LC.MARKETPLACE, started_by=admin.username,
                         account_id=account_id)
    db.add(sweep)
    db.flush()

    sent = dispatch_chunk(db, sweep, by=admin.username)
    if not sent:
        LC.finish(db, sweep, status="done",
                  note="Nothing to check — no uploaded listings on file.")
        db.commit()
        return JSONResponse({"ok": True, "sweep": sweep.id, "queued": 0})

    # Handed-out rows stay "sweepable" until the node reports them, so they
    # are already in this list; adding `sent` counted them twice (found 2026-12-08).
    total = len(LC.sweepable(db, sweep))
    sweep.note = LC.scope_label(db, sweep) + f"Checking {total} listing(s), {sent} at a time."
    log_activity(db, user=admin, action="listing_sweep_started",
                 target_type="listing_sweep", target_id=sweep.id,
                 details={"listings": total, "accounts": len(have),
                          "account_id": account_id,
                          "skipped_accounts": [a.name for a in missing]})
    db.commit()
    return JSONResponse({"ok": True, "sweep": sweep.id, "queued": sent,
                         "total": total})


@router.post("/api/listings/stop")
def api_stop(admin=Depends(require_admin), db: Session = Depends(get_db)):
    """
    Stop the sweep, and stop the WORK — not just the screen.

    Cancelling the outstanding job is the important half. Ending a run
    without it is how a stopped TeePublic sweep carried on switching live
    listings off for two hours while the tab read "abandoned". Nothing here
    changes a listing, so the cost is only wasted time, but the shape of the
    mistake is the same and so is the fix.
    """
    sweep = LC.active(db)
    if sweep is None:
        raise HTTPException(404, "No sweep is running.")

    LC.finish(db, sweep, status="abandoned", note="Stopped by hand.")
    killed = 0
    for job in _live_jobs(db, sweep):
        job.status = "cancelled"
        job.finished_at = datetime.utcnow()
        P.append_job_log(db, job, "Cancelled — sweep stopped", level="warn")
        killed += 1

    log_activity(db, user=admin, action="listing_sweep_stopped",
                 target_type="listing_sweep", target_id=sweep.id,
                 details={"jobs_cancelled": killed})
    db.commit()
    return JSONResponse({"ok": True, "jobs_cancelled": killed})


@router.post("/api/listings/artist-name")
def api_artist_name(payload: dict = Body(...), admin=Depends(require_admin),
                    db: Session = Depends(get_db)):
    """
    Set the name the marketplace prints on this account's listings.

    Typed rather than derived because it CANNOT be derived: one real
    account's profile is /profiles/elton-odhiambo while its listings live at
    …-golden-reel.html. Copy it from the Artist Name box on any Edit Image
    page, exactly as it appears there.
    """
    account = db.query(UploadAccount).filter_by(
        id=payload.get("account_id")).first()
    if account is None:
        raise HTTPException(404, "No such account.")

    name = (payload.get("artist_name") or "").strip()
    account.artist_name = name or None
    log_activity(db, user=admin, action="listing_artist_name_set",
                 target_type="upload_account", target_id=account.id,
                 details={"artist_name": name})
    db.commit()

    # Show what an address would look like, so a typo is visible before an
    # hour is spent proving it. A wrong name makes every listing read GONE.
    sample = (db.query(UploadTracking)
                .filter_by(account_id=account.id, status="uploaded").first())
    return JSONResponse({
        "ok": True,
        "example": LC.listing_url(sample, name) if (sample and name) else "",
    })


@router.post("/api/listings/explain")
def api_explain(payload: dict = Body(...), admin=Depends(require_admin),
                db: Session = Depends(get_db)):
    """
    Record what a finding MEANS, and correct the database accordingly.

    ════════════════════════════════════════════════════════════════════════
    THE SWEEP NEVER DOES THIS ON ITS OWN
    ════════════════════════════════════════════════════════════════════════
    An observation is written to `listing_status`, beside what we believe.
    Only a person moves `status`, here. That separation is the entire value:
    a sweep that quietly corrected the database would erase the very
    disagreement it was run to find, and the second time you looked there
    would be nothing to see.

    Three answers, and they go to different places:

      taken_down — it really is gone. Mark it removed with the reason, which
                   is what `removed` / `removed_reason` were added for.
      requeue    — the upload was recorded as a success and never happened.
                   Send it back to pending so the pipeline does it properly.
      ignore     — the note is kept AND this observation is acknowledged, so
                   the row stops being reported while the marketplace keeps
                   giving the same answer.
      unsettle   — undo an acknowledgement.
    """
    row = db.query(UploadTracking).filter_by(id=payload.get("id")).first()
    if row is None:
        raise HTTPException(404, "No such upload record.")

    answer = payload.get("answer")
    reason = (payload.get("reason") or "").strip()

    if answer == "taken_down":
        row.status = "removed"
        row.removed_at = datetime.utcnow()
        row.removed_reason = reason or "Not on the marketplace when checked."
    elif answer == "requeue" and row.status == "uploaded" \
            and row.listing_status == "gone":
        # A listing that really WAS there and is now removed (410) goes back
        # up the way RE-UPLOAD sends them (v289): its new picture, a plain
        # title, the front of the queue. The old plain requeue below kept
        # the old picture pointer and the re-send letter.
        account = db.query(UploadAccount).filter_by(id=row.account_id).first()
        before = P.relist_listing(db, row, now=datetime.utcnow())
        _log_relist(db, admin, row, before, account, reason=reason)
    elif answer == "requeue":
        # Back to the start of the upload path. `attempts` is reset because
        # the previous attempts were recorded as successes, not failures —
        # leaving them would park it against the retry cap immediately.
        row.status = "pending"
        row.attempts = 0
        row.last_error = None
        row.claimed_at = None
        row.claimed_by = None
        row.removed_at = None
        row.removed_reason = reason or "Recorded as uploaded but not on the site."
    elif answer == "ignore":
        # ── "I HAVE LOOKED AT THIS. STOP TELLING ME." ────────────────────
        #
        # This used to write a sentence into `removed_reason` and change
        # nothing else, so the very next sweep asked the marketplace the
        # same question, got the same answer, and put the row straight back
        # on the list. The owner had no way to finish with anything.
        #
        # The note is now attached to the OBSERVATION it answers. What is
        # recorded is "I know this one reads gone", not "never mention this
        # row again" — so the day the answer changes, the row comes back on
        # its own. Nothing has to be remembered, cleared or expired.
        row.listing_note = reason or "Checked by hand — no action needed."
        row.listing_ack_status = row.listing_status or ""
        row.listing_ack_at = datetime.utcnow()
        row.listing_ack_by = admin.username
        # Left in place too, because it is what the older screens read.
        row.removed_reason = row.listing_note
    elif answer == "unsettle":
        # Undo. The row goes back to being reported, which is the only
        # honest way to offer a decision that can be wrong.
        row.listing_note = None
        row.listing_ack_status = None
        row.listing_ack_at = None
        row.listing_ack_by = None
    else:
        raise HTTPException(400, "Unknown answer.")

    log_activity(db, user=admin, action="listing_finding_explained",
                 target_type="upload_tracking", target_id=row.id,
                 details={"answer": answer, "reason": reason,
                          "title": row.remote_title})
    db.commit()
    return JSONResponse({"ok": True, "status": row.status})


def _log_relist(db: Session, admin, row: UploadTracking, before: dict,
                account: Optional[UploadAccount], *, reason: str = "") -> None:
    """One activity-log line per re-uploaded listing: when it first went
    live and at what address. The row itself is reused (one row per picture
    per account), so this is the only place the old listing is remembered."""
    old_addr = ""
    artist = _artist_name_when_checked(db, account, before.get("listing_checked_at"))
    if artist and before.get("remote_title"):
        probe = UploadTracking(remote_title=before["remote_title"])
        old_addr = LC.listing_url(probe, artist) or ""
    log_activity(db, user=admin, action="listing_relisted",
                 target_type="upload_tracking", target_id=row.id,
                 details={**before, "old_address": old_addr,
                          "artist_name_then": artist,
                          "artist_name_now": (account.artist_name if account else None),
                          "reason": reason or None})


def _artist_name_when_checked(db: Session, account: Optional[UploadAccount],
                              checked_at: Optional[str]) -> str:
    """The artist name the Listing check used when it read this row 410.

    The owner types the NEW shop name before pressing RE-UPLOAD, so the
    name on the account now builds the NEW address, not the one that was
    removed. The name in force at the check is the last one saved before
    it (each save is in the activity log); none saved since means the
    current one is it."""
    if account is None:
        return ""
    when = None
    try:
        when = datetime.fromisoformat(checked_at) if checked_at else None
    except ValueError:
        when = None
    if when is not None:
        changed_since = (db.query(ActivityLog)
                           .filter(ActivityLog.action == "listing_artist_name_set",
                                   ActivityLog.target_id == account.id,
                                   ActivityLog.created_at > when)
                           .first())
        if changed_since is not None:
            then = (db.query(ActivityLog)
                      .filter(ActivityLog.action == "listing_artist_name_set",
                              ActivityLog.target_id == account.id,
                              ActivityLog.created_at <= when)
                      .order_by(ActivityLog.created_at.desc()).first())
            if then is None:
                return ""
            try:
                import json as _json
                return (_json.loads(then.details or "{}").get("artist_name") or "")
            except ValueError:
                return ""
    return account.artist_name or ""


@router.post("/api/listings/relist")
def api_relist(payload: dict = Body(...), admin=Depends(require_admin),
               db: Session = Depends(get_db)):
    """
    RE-UPLOAD THE LISTINGS YOU DELETED (v289) — one account at a time.

    Takes ONLY the rows the Listing check last read as 410 Page Removed
    (P.relistable): proof the listing existed and is gone. Each goes back up
    as a NEW listing with its current picture and a plain title — see
    pipeline.relist_listing for why the plain title is only safe after the
    shop has been renamed. Approved pictures join the upload queue now, at
    the front; the rest join it when approved on Approve Artwork.

    Nothing reaches the marketplace from here: uploads only leave when the
    account's daily limit lets them.
    """
    account = db.query(UploadAccount).filter_by(id=payload.get("account_id")).first()
    if account is None:
        raise HTTPException(404, "No such account.")
    rows = P.relistable(db, account.id).order_by(UploadTracking.id).all()
    if not rows:
        raise HTTPException(409, (
            "Nothing to re-upload: no listing on this account reads "
            "'Page Removed'. Run the Listing check BEFORE typing the new "
            "artist name — after it, the old addresses are no longer the "
            "ones being checked."))
    now = datetime.utcnow()
    queued = waiting = 0
    for row in rows:
        before = P.relist_listing(db, row, now=now)
        _log_relist(db, admin, row, before, account)
        if row.status == "pending":
            queued += 1
        else:
            waiting += 1
    log_activity(db, user=admin, action="listings_relisted",
                 target_type="upload_account", target_id=account.id,
                 details={"account": account.name, "count": len(rows),
                          "queued": queued, "waiting_for_approval": waiting,
                          "artist_name": account.artist_name})
    db.commit()
    return JSONResponse({"ok": True, "count": len(rows), "queued": queued,
                         "waiting": waiting})


@router.post("/api/listings/settings")
def api_settings(payload: dict = Body(...), admin=Depends(require_admin),
                 db: Session = Depends(get_db)):
    changed = {}
    for key in ("listing_check_chunk", "listing_check_gap_ms"):
        if key in payload:
            P.set_setting(db, key, str(int(payload[key])))
            changed[key] = int(payload[key])
    log_activity(db, user=admin, action="listing_settings_changed",
                 target_type="listing_sweep", target_id=None, details=changed)
    db.commit()
    return JSONResponse({"ok": True, "changed": changed})


# ════════════════════════════════════════════════════════════════════════════
#  THE INVARIANT, WATCHED BY THE CLOCK
# ════════════════════════════════════════════════════════════════════════════

def sweep_stalled(db: Session) -> list[str]:
    """
    A sweep with nothing working on it either carries on or ends. Never sits.

    Same invariant as the TeePublic run, stated about STATE rather than
    about the sequence of events: a sweep that is `running` must have a job
    running. If the worker machine reboots mid-chunk, nothing else would
    ever move it — it would read "checking" for ever and the owner would
    come back in the morning to a screen that had been lying all night.

    Cheaper here than there, because this holds nothing: the cost of a stuck
    sweep is a wrong screen, not an idle pipeline. It still must not happen.
    """
    notes: list[str] = []
    for sweep in (db.query(ListingSweep)
                    .filter(ListingSweep.status == "running").all()):
        if _live_jobs(db, sweep):
            continue

        if not LC.sweepable(db, sweep):
            LC.finish(db, sweep, status="done",
                      note="Finished — the last report was lost, but every "
                           "listing had already been checked.")
            notes.append(f"sweep #{sweep.id}: completed from the data")
            continue

        limit = int(P.get_setting(db, "listing_check_max_attempts"))
        sweep.attempts = (sweep.attempts or 0) + 1
        if sweep.attempts > limit:
            left = len(LC.sweepable(db, sweep))
            LC.finish(db, sweep, status="failed",
                      note=(f"Gave up: the worker machine stopped reporting "
                            f"{sweep.attempts} times with {left} listing(s) "
                            f"still to check."))
            notes.append(f"sweep #{sweep.id}: failed after {sweep.attempts}")
            continue

        sent = dispatch_chunk(db, sweep, by="stall-sweeper")
        notes.append(f"sweep #{sweep.id}: restarted with {sent} address(es) "
                     f"(attempt {sweep.attempts} of {limit})")

    if notes:
        db.commit()
    return notes
