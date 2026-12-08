"""
What the quote posters' admin screens SAY (2026-12-08). Read only.

The quote posters have no workers, no Greenlight, no painting and no
Photoshop (app/quotes.py), so travel's Home stages, Pipeline blocks and Title
List columns were wrong there (owner's complaints, 2026-12-08). The screens
for a project with no workers ask this module instead. It only COUNTS: every
fact comes from the rows app/quotes.py and the upload queue already write,
and from runner_status.json. Nothing here changes a row.

ONE spelling per number, shared by Home, the quotes Pipeline page and the
Title List, so two screens can never disagree about the same stage.
"""
from __future__ import annotations

from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from .models import MasterTitle, ProcessedImage, Project, SavedPoster, UploadTracking


def is_quotes(project: Optional[Project]) -> bool:
    """A project whose posters arrive finished from the quote renderer."""
    from .pipeline import project_has_sourcing
    return project is not None and not project_has_sourcing(project)


def _current_quotes(db: Session, proj: Project, *cond) -> int:
    """Distinct QUOTES (titles) with a current, live picture matching cond."""
    return (db.query(func.count(func.distinct(SavedPoster.master_title_id)))
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.project_id == proj.id,
                      ProcessedImage.is_current == 1,
                      SavedPoster.deleted_at.is_(None), *cond)
              .scalar() or 0)


def upload_counts(db: Session, proj: Project) -> dict:
    """Upload rows (one per POSTER per account) of this project, by status."""
    rows = (db.query(UploadTracking.status, func.count(UploadTracking.id))
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .filter(UploadTracking.project_id == proj.id,
                      SavedPoster.deleted_at.is_(None))
              .group_by(UploadTracking.status).all())
    return {status: int(n or 0) for status, n in rows}


def stage_counts(db: Session, proj: Project) -> dict:
    """Every stage of a quote, in the order a quote goes through them."""
    from . import quotes as Q
    runner = Q.runner_status()
    imported = (db.query(func.count(MasterTitle.id))
                  .filter(MasterTitle.project_id == proj.id).scalar() or 0)
    up = upload_counts(db, proj)
    return {
        "runner": runner,
        # Rendered by the engine (runner_status.json), and of how many.
        "rendered": int(runner.get("done") or 0),
        "total": int(runner.get("total") or 0),
        "imported": imported,
        "waiting_review": _current_quotes(db, proj, ProcessedImage.review_status == "pending"),
        "parked": _current_quotes(db, proj, ProcessedImage.review_status == Q.PARKED),
        "approved": _current_quotes(db, proj, ProcessedImage.review_status == "approved"),
        "uploads": up,
        "to_upload": up.get("pending", 0) + up.get("failed", 0) + up.get("relist", 0),
        "uploading": up.get("uploading", 0),
        "live": up.get("uploaded", 0),
    }


def home_strip(c: dict) -> list:
    """The Home page's journey for a quote, left to right (same card UI as travel)."""
    rendered = (f"{c['rendered']:,} of {c['total']:,}" if c["total"] else c["rendered"])
    return [
        {"label": "quotes rendered", "n": rendered, "href": "/admin/pipeline"},
        {"label": "quotes waiting for your review", "n": c["waiting_review"],
         "href": "/admin/pipeline/review"},
        {"label": "posters approved, waiting to upload", "n": c["to_upload"],
         "href": "/admin/pipeline"},
        {"label": "posters uploading now", "n": c["uploading"], "href": "/admin/pipeline"},
        {"label": "posters live on the marketplace", "n": c["live"], "href": "/admin/pipeline"},
    ]


def title_facts(db: Session, proj: Project, title_ids: list) -> dict:
    """
    {title id: {version, review, upload}} for the Title List's quote columns.

    `version` is the engine version of the current picture ("v2" after one
    re-render). `review` and `upload` are said once per QUOTE: when the two
    colours differ, both are shown ("W approved · B pending").
    """
    if not title_ids:
        return {}
    pics = (db.query(SavedPoster.master_title_id, SavedPoster.variant,
                     ProcessedImage.review_status, ProcessedImage.attempt)
              .join(ProcessedImage, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(SavedPoster.master_title_id.in_(title_ids),
                      SavedPoster.deleted_at.is_(None),
                      ProcessedImage.is_current == 1).all())
    ups = (db.query(SavedPoster.master_title_id, SavedPoster.variant, UploadTracking.status)
             .join(UploadTracking, UploadTracking.saved_poster_id == SavedPoster.id)
             .filter(SavedPoster.master_title_id.in_(title_ids),
                     SavedPoster.deleted_at.is_(None)).all())
    out: dict = {}
    for tid, variant, review, attempt in pics:
        f = out.setdefault(tid, {"version": 0, "review": {}, "upload": {}})
        f["version"] = max(f["version"], int(attempt or 1))
        f["review"][variant or "?"] = review or "pending"
    for tid, variant, status in ups:
        f = out.setdefault(tid, {"version": 0, "review": {}, "upload": {}})
        f["upload"][variant or "?"] = status or "pending"

    def said(by_colour: dict) -> str:
        if not by_colour:
            return ""
        values = set(by_colour.values())
        if len(values) == 1:
            return values.pop()
        return " · ".join(f"{k} {v}" for k, v in sorted(by_colour.items()))

    return {tid: {"version": f"v{f['version']}" if f["version"] else "",
                  "review": REVIEW_WORDS.get(said(f["review"]), said(f["review"])),
                  "upload": UPLOAD_WORDS.get(said(f["upload"]), said(f["upload"]))}
            for tid, f in out.items()}


# The owner's words for the stored states (a mixed W/B state is shown raw).
REVIEW_WORDS = {"pending": "waiting for review", "approved": "approved",
                "rerun": "re-rendering", "parked": "set aside",
                "unusable": "dropped", "superseded": "replaced"}
UPLOAD_WORDS = {"pending": "waiting to upload", "uploading": "uploading",
                "uploaded": "live", "failed": "failed", "removed": "taken down",
                "skipped": "not uploaded", "relist": "waiting to go up again"}
