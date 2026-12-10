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

from fastapi import Depends, HTTPException, Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from .db import get_db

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
        "dropped": _current_quotes(db, proj, ProcessedImage.review_status == "unusable"),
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


# ═════════════════════════════════════════════════════════════════════════
#  NEEDS ATTENTION FOR QUOTES (2026-12-08, second pass)
# ═════════════════════════════════════════════════════════════════════════
# The owner found travel's "Artwork retired by you" card on the quotes
# Needs Attention, offering USE MY OWN PICTURE and RETURN TO PIPELINE for a
# quote the engine package had taken down. The quotes page keeps only the
# cards that are true for a quote, and says take-downs in its own words.
#
# Kept: the machine is offline, the marketplace would refuse a title, an
# upload failed, a claim stalled, a page is slow. All concern uploading,
# which the quotes do exactly like travel.
QUOTES_ATTENTION_KEEP = ("node_offline", "title_held", "upload_failed",
                         "stalled", "slow_pages")


def attention_for_quotes(findings: list) -> list:
    """Travel's findings narrowed to the quote posters' (see the note above).
    The retired-picture rows become ONE row per quote, with no action:
    nothing can be done to a quote here (the engine decides its pictures)."""
    out = [f for f in findings if f.get("key") in QUOTES_ATTENTION_KEEP]
    retired = next((f for f in findings if f.get("key") == "unusable"), None)
    if retired and retired.get("items"):
        by_quote: dict = {}
        for i in retired["items"]:
            by_quote.setdefault(i.get("master_id"), {
                "number": i.get("external_id"), "title": i.get("title"),
                "reason": i.get("reason") or "", "by": i.get("by") or "",
                "at": i.get("at") or ""})
        items = list(by_quote.values())
        out.append({
            "key": "quotes_taken_out",
            "label": "Quotes taken out — never uploaded",
            "why": ("These quotes will not go on the shop. Either the engine "
                    "package took the quote out of the catalogue, or you "
                    "dropped it on Approve Artwork. The reason is kept on "
                    "each row."),
            "action": "Nothing. This list is for your information.",
            "severity": "info", "note": retired.get("note") or "",
            "items": items, "count": len(items),
        })
    return out


# ═════════════════════════════════════════════════════════════════════════
#  TRAVEL-ONLY ACTIONS REFUSE IN A QUOTES TAB (2026-12-08, second pass)
# ═════════════════════════════════════════════════════════════════════════
def travel_only(request: Request, db: Session = Depends(get_db)) -> None:
    """
    A route dependency: refuse an action that exists only for projects with
    workers and painting (greenlight, paint retries, step 2, prompts, USE MY
    OWN PICTURE, RETURN TO PIPELINE, worker flags, the CSV import ...) when
    the request is in a project with no workers. The screens no longer show
    these; this makes them impossible to call as well (rule 5). The project
    is the TAB's (projects.active_project: header, query, cookie).
    tools/test_quotes_screens.py posts to every one of them from a quotes tab.
    """
    from .auth import get_current_user
    from .projects import active_project
    user = get_current_user(request, db)
    proj = active_project(request, db, user) if user is not None else None
    # The TARGET counts too: a title or poster named in the path that
    # belongs to the quote posters is refused from any tab.
    pp = getattr(request, "path_params", {}) or {}
    tid = pp.get("master_id") or pp.get("title_id")
    if tid is None and pp.get("poster_id") is not None:
        tid = (db.query(SavedPoster.master_title_id)
                 .filter(SavedPoster.id == int(pp["poster_id"])).scalar())
    if tid is not None:
        pid = db.query(MasterTitle.project_id).filter(MasterTitle.id == int(tid)).scalar()
        target = db.query(Project).filter(Project.id == pid).first() if pid else None
        if is_quotes(target):
            proj = target
    if is_quotes(proj):
        raise HTTPException(
            409, f"{proj.name} has no workers and no painting, so this action "
                 f"does not exist there.")


def refuse_if_quotes(project, what: str) -> None:
    """The same refusal, for a route where only SOME requests are travel-only
    (a paint test, a process run): `what` names the refused part."""
    if is_quotes(project):
        raise HTTPException(409, f"{project.name} has no {what}.")


def refuse_quote_posters(db: Session, poster_ids) -> None:
    """Refuse when any of these posters belongs to a project with no workers."""
    ids = [int(i) for i in (poster_ids or []) if str(i).isdigit()]
    if not ids:
        return
    projects = {p for (p,) in db.query(ProcessedImage.project_id)
                  .filter(ProcessedImage.saved_poster_id.in_(ids)).distinct()}
    for proj in db.query(Project).filter(Project.id.in_(projects or [-1])).all():
        refuse_if_quotes(proj, "painting to retry")


def working_on(db: Session, runner: dict) -> dict:
    """
    What the renderer says it is working on, readable (2026-12-08).

    runner_status.json's `current` is one engine poster id, or a LIST of them
    (a chunk), and the Pipeline panel printed them joined by commas. Here it
    becomes a count plus the title of each one the site already knows (a
    re-render: SavedPoster.source_url is 'quote:<id>', app/quotes.py). A
    quote rendered for the first time is not on the site yet, so it is
    counted but not named: its title is not guessed from its id.
    """
    cur = runner.get("current")
    ids = [str(x) for x in (cur if isinstance(cur, list) else ([cur] if cur else []))]
    if not ids:
        return {"count": 0, "titles": []}
    rows = (db.query(MasterTitle.external_id, MasterTitle.title)
              .join(SavedPoster, SavedPoster.master_title_id == MasterTitle.id)
              .filter(SavedPoster.source_url.in_([f"quote:{i}" for i in ids]))
              .distinct().all())
    return {"count": len(ids),
            "titles": [f"{n}. {t}" if n is not None else t for n, t in rows]}
