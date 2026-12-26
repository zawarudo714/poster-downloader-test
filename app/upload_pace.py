"""
Uploads spread over the daily run, with a random wait between designs
(owner, 2026-12-26, travel only).

The owner: "have uploads for TP start anytime between 1 to 3 ... max is 6
hours from then", finishing 5 to 6 hours after the start. The random waits are
a TEST: does FineArtAmerica's button / form error follow short waits? So every
try is written to `upload_attempts` with the wait in front of it.

The random START lives in `pipeline.upload_run_state` (`upload_run_spread_min`).
This module decides the WAIT, and whether a node may go on with its batch.

THE SERVER DECIDES, THE NODE WAITS. After every try the node reports, the
answer carries `wait_s` or `stop`. The node keeps its browser open through the
wait on purpose: it signs in every time it opens Chrome (MEASURED 2026-12-26,
all 101 earnings reads found the sign-in form), so one design per Chrome would
be about 100 sign-ins a night.
"""
from __future__ import annotations

import random
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.orm import Session

from .models import (
    PipelineJob, ProcessedImage, SavedPoster, UploadAccount, UploadAttempt,
    UploadTracking,
)

#: Aim this long before the run closes: a 6-hour run finishes 5 to 6 hours in.
AIM_BEFORE_CLOSE_MIN = 30
#: One travel upload, MEASURED December 2026. A wrong guess corrects itself:
#: every wait is worked out again from the time and the designs left.
UPLOAD_S = 47
#: Never longer, so a few designs finish early instead of being held for hours,
#: and the node is never silent for `claim_timeout_min` (45).
LONGEST_WAIT_S = 30 * 60


def start_offset_min(account_id: Any, day: Any, spread_min: float) -> int:
    """Minutes after `upload_run_at` that this account's run starts on `day`.
    Random between days, the same all through one day: no state to keep, and
    the screens can show it before it happens."""
    if spread_min <= 0:
        return 0
    return random.Random(f"upload-run|{account_id}|{day}").randint(0, int(spread_min))


def plan_wait(now: datetime, closes_at: datetime, left: int,
              rng: Any = random) -> float:
    """Seconds to wait before the next design, so that `left` designs end
    about AIM_BEFORE_CLOSE_MIN before the run closes. Anything from 0 to twice
    the wait that would land exactly on time; behind time, no wait at all."""
    if left <= 0:
        return 0.0
    aim = closes_at - timedelta(minutes=AIM_BEFORE_CLOSE_MIN)
    average = (aim - now).total_seconds() / left - UPLOAD_S
    if average <= 0:
        return 0.0
    return rng.uniform(0, min(2 * average, LONGEST_WAIT_S))


def paced_run(db: Session, account: UploadAccount, *,
              now: Optional[datetime] = None) -> Optional[dict]:
    """The account's daily run when its uploads are spread out, else None."""
    from . import pipeline as P
    pids = P.project_ids_for_account(db, account.id)
    if len(pids) != 1:
        return None
    project = P.resolve_project(db, pids[0])
    if not P.get_setting(db, "upload_pace_enabled", project=project):
        return None
    run = P.upload_run_state(db, account, now=now)
    return dict(run, project=project) if run["on"] else None


def is_waiting(db: Session, account: UploadAccount, *,
               now: Optional[datetime] = None) -> bool:
    """True while the wait after this account's last design is still running."""
    now = now or datetime.utcnow()
    if account.upload_next_at is None or account.upload_next_at <= now:
        return False
    return paced_run(db, account, now=now) is not None


def _stop_reason(db: Session, account: UploadAccount, run: dict) -> str:
    """Why the node must end its batch now, or "" to carry on."""
    from . import pipeline as P
    if not run["open"]:
        return "the run is over for today"
    if not P.account_is_available(account):
        return "the account is paused"
    if not P.intake_open(db, run["project"]):
        return "new work is paused"
    # A batch now lasts hours. A job somebody queued must not sit behind it.
    if db.query(PipelineJob.id).filter(PipelineJob.status == "queued").first():
        return "another job is waiting for this machine"
    return ""


def after_attempt(db: Session, account: UploadAccount, *,
                  now: Optional[datetime] = None, rng: Any = random) -> dict:
    """
    The answer to a reported upload: {} for an account that is not spread out
    (the node then behaves as it always did), else {paced, wait_s, stop}.
    The wait is also kept on the account, so a new batch cannot skip it.
    """
    from . import pipeline as P
    now = now or datetime.utcnow()
    db.flush()                      # the counts below read what is on disk
    run = paced_run(db, account, now=now)
    if run is None:
        return {}
    stop = _stop_reason(db, account, run)
    wait = 0.0
    if run["open"] and run["closes_at"]:
        left = min(P.uploads_left_in_run(db, account, run["project"], run["closes_at"]),
                   P.account_quota(db, account, now=now)["remaining"])
        wait = plan_wait(now, run["closes_at"], left, rng)
        if now + timedelta(seconds=wait) >= run["closes_at"]:
            stop = stop or "the run is over for today"
    account.upload_next_at = now + timedelta(seconds=wait)
    return {"paced": True, "wait_s": round(wait, 1), "stop": stop}


def may_go(db: Session, tracking: UploadTracking, *, node: str,
           now: Optional[datetime] = None) -> dict:
    """
    Asked by the node after a wait, right before a design goes up. A batch is
    handed out hours before its last design, so the picture is checked again:
    one taken back, replaced or deleted since must not be listed.
    """
    now = now or datetime.utcnow()
    account = db.get(UploadAccount, tracking.account_id)
    run = paced_run(db, account, now=now) if account is not None else None
    stop = _stop_reason(db, account, run) if run else ""
    if stop:
        return {"go": False, "stop": stop}
    picture = db.get(ProcessedImage, tracking.processed_image_id or 0)
    poster = db.get(SavedPoster, tracking.saved_poster_id)
    go = bool(
        tracking.status == "uploading" and tracking.claimed_by == node
        and picture is not None and picture.is_current == 1
        and picture.review_status in (None, "approved")
        and poster is not None and poster.deleted_at is None
        and poster.pipeline_status != "unusable")
    if go:
        tracking.attempt_started_at = now
    return {"go": go, "stop": ""}


def record_attempt(db: Session, tracking: UploadTracking, *, ok: bool,
                   error: Optional[str] = None,
                   now: Optional[datetime] = None) -> None:
    """
    One line per try, worked or failed. `upload_tracking` forgets a failure as
    soon as its retry works, so without this the test could not be read.
    `wait_s` is the REAL time since the account's last try in the same run;
    None when it was not measured (the first of a run, or a project whose
    uploads are not spread out).
    """
    now = now or datetime.utcnow()
    started, wait_s, took_s = tracking.attempt_started_at, None, None
    if started is not None:
        took_s = round((now - started).total_seconds(), 1)
        account = db.get(UploadAccount, tracking.account_id)
        last = (db.query(UploadAttempt.at)
                  .filter(UploadAttempt.account_id == tracking.account_id,
                          UploadAttempt.at <= started)
                  .order_by(UploadAttempt.at.desc()).first())
        opened = account.run_opened_at if account is not None else None
        if last and opened and last[0] >= opened:
            wait_s = round((started - last[0]).total_seconds(), 1)
    db.add(UploadAttempt(
        tracking_id=tracking.id, account_id=tracking.account_id,
        project_id=tracking.project_id, at=now, ok=1 if ok else 0,
        error=(error or "")[:4000] or None, wait_s=wait_s, took_s=took_s))
    tracking.attempt_started_at = None
