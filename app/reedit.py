"""
RE-EDIT A LIVE POSTER (v306, owner 2026-12-03).

A poster already live on FineArtAmerica with a bad painting is taken back
onto Approve Artwork (its own "RE-EDITS" door), redone with REPAINT, REDO
STEP 2, a Photopea edit or USE MY OWN PICTURE, and approved. Approving does
NOT queue an upload: the owner downloads the new print file and swaps it on
FineArtAmerica himself, so nothing about the listing changes behind his
back. When he ticks REPLACED ON FAA, the listing record moves onto the new
picture and the old picture's files are deleted from the Storage Box.

The state lives on the SavedPoster (models.py):

    reedit_at       set from RE-EDIT until REPLACED ON FAA (or CANCEL)
    reedit_old_pid  the picture the live listing shows

and the stage is read, never stored:

    to_redo    the current picture is still the old one: nothing redone yet
    painting   no current picture: a repaint or step 2 is on its way
    to_review  a new picture is waiting for a verdict (pending or held)
    ready      a new picture is approved: download it, then tick

WHY THE OLD FILES ARE SPARED UNTIL THE TICK. Approving normally deletes
every generation nobody chose. The old picture is the one the shop is
selling until he swaps it, so it stays until he says the swap is done
(owner's answer 1, 2026-12-03).

WHY NAMES CANNOT CLASH. A repaint is the poster's highest attempt + 1
(`_vN`), a step-2 redo `_step2-N`, an edit gets a letter, and old rows are
never deleted, so the numbers only climb. `safe_print_path` is the last
guard: a print file built during a re-edit never lands on the old picture's
path, and Diagnostics (`check_reedit_old_files_untouched`) watches it.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from sqlalchemy.orm import Session

from .models import ProcessedImage, SavedPoster, UploadTracking

BUSY = ("processing", "uploading")


def in_reedit(poster: Optional[SavedPoster]) -> bool:
    return poster is not None and poster.reedit_at is not None


def old_picture(db: Session, poster: SavedPoster) -> Optional[ProcessedImage]:
    if not poster.reedit_old_pid:
        return None
    return db.query(ProcessedImage).filter_by(id=poster.reedit_old_pid).first()


def current_picture(db: Session, poster: SavedPoster) -> Optional[ProcessedImage]:
    return (db.query(ProcessedImage)
              .filter(ProcessedImage.saved_poster_id == poster.id,
                      ProcessedImage.is_current == 1)
              .order_by(ProcessedImage.id.desc()).first())


def stage(db: Session, poster: SavedPoster) -> Optional[str]:
    """to_redo / painting / to_review / ready, or None when not in re-edit."""
    if not in_reedit(poster):
        return None
    cur = current_picture(db, poster)
    if cur is None or (poster.pipeline_status or "") in ("greenlit", "processing",
                                                          "failed_processing"):
        return "painting"
    if cur.id == poster.reedit_old_pid:
        return "to_redo"
    if (cur.review_status or "") == "approved":
        return "ready"
    if (cur.review_status or "") in ("step2", "step2_failed"):
        return "painting"
    return "to_review"


def live_picture_id(db: Session, poster: SavedPoster) -> Optional[int]:
    """The picture the live listing shows: its 'uploaded' row's picture,
    else the current approved one."""
    row = (db.query(UploadTracking)
             .filter(UploadTracking.saved_poster_id == poster.id,
                     UploadTracking.status == "uploaded",
                     UploadTracking.processed_image_id.isnot(None))
             .order_by(UploadTracking.id.asc()).first())
    if row is not None:
        return row.processed_image_id
    cur = current_picture(db, poster)
    if cur is not None and (cur.review_status or "") == "approved":
        return cur.id
    return None


def start(db: Session, poster: SavedPoster, *, now: datetime) -> Optional[str]:
    """Take a live poster back for re-editing. Returns why not, or None.
    Commits nothing."""
    from .pipeline import has_live_listing
    if poster is None or poster.deleted_at is not None:
        return "That picture is no longer on its title."
    if in_reedit(poster):
        return "That poster is already being re-edited."
    if not has_live_listing(db, poster.id):
        return "That poster is not live on the marketplace, so there is nothing to re-edit."
    if (poster.pipeline_status or "") in BUSY + ("greenlit", "failed_processing"):
        return ("That poster is being painted or uploaded right now. Wait "
                "until that is finished, then try again.")
    if db.query(UploadTracking.id).filter(
            UploadTracking.saved_poster_id == poster.id,
            UploadTracking.status == "uploading").first():
        return "That poster is being uploaded right now. Try again when it is done."
    cur = current_picture(db, poster)
    if cur is None or (cur.review_status or "") != "approved":
        return ("That poster's current picture is not an approved one (it is "
                "already being redone), so it cannot be re-edited now.")
    poster.reedit_at = now
    poster.reedit_old_pid = live_picture_id(db, poster) or cur.id
    return None


def cancel(db: Session, poster: SavedPoster) -> Optional[str]:
    """Give up a re-edit before anything was redone. Returns why not."""
    if not in_reedit(poster):
        return "That poster is not being re-edited."
    if stage(db, poster) != "to_redo":
        return ("Something was already redone for this poster. KEEP the old "
                "version on Approve Artwork to go back to it, or finish the "
                "re-edit and tick REPLACED ON FAA.")
    # LEAVE FOR PHOTOSHOP on the old picture made it 'held'; it is still
    # the live one, so it goes back to what it was.
    old = old_picture(db, poster)
    if old is not None and (old.review_status or "") in ("held", "pending"):
        old.review_status = "approved"
    clear(poster)
    return None


def clear(poster: SavedPoster) -> None:
    poster.reedit_at = None
    poster.reedit_old_pid = None


def spared_paths(db: Session, poster: SavedPoster) -> set:
    """Files an approval must not delete while this poster is re-edited:
    the old live picture's."""
    if not in_reedit(poster):
        return set()
    old = old_picture(db, poster)
    if old is None:
        return set()
    return {p for p in (old.storage_path, old.preview_path, old.master_path) if p}


def safe_print_path(db: Session, processed: ProcessedImage, rel: str) -> str:
    """The print file path to build `processed` at, moved off the old live
    picture's file when they would be the same (a stage-1 edit takes its
    family's name). Outside a re-edit, `rel` unchanged."""
    poster = processed.saved_poster
    if not in_reedit(poster) or processed.id == poster.reedit_old_pid:
        return rel
    taken = spared_paths(db, poster)
    if rel not in taken:
        return rel
    used = {p for (p,) in db.query(ProcessedImage.storage_path).filter(
        ProcessedImage.saved_poster_id == poster.id).all() if p} | taken
    stem, ext = rel.rsplit(".", 1)
    n = 2
    while f"{stem}_re{n}.{ext}" in used:
        n += 1
    return f"{stem}_re{n}.{ext}"


def replaced(db: Session, poster: SavedPoster) -> tuple[Optional[str], list]:
    """The owner swapped the picture on the marketplace himself.

    The listing record moves onto the new picture, the old picture is marked
    'discarded' (its files are gone) and the re-edit ends. Returns (why not,
    the old files to delete AFTER the commit). Commits nothing."""
    if not in_reedit(poster):
        return "That poster is not being re-edited.", []
    if stage(db, poster) != "ready":
        return ("The new picture is not approved yet. Approve it on Approve "
                "Artwork (RE-EDITS), download it, replace it on FineArtAmerica, "
                "then tick this."), []
    new = current_picture(db, poster)
    old = old_picture(db, poster)
    for tr in (db.query(UploadTracking)
                 .filter(UploadTracking.saved_poster_id == poster.id,
                         UploadTracking.status == "uploaded").all()):
        tr.processed_image_id = new.id
    doomed: list = []
    if old is not None and old.id != new.id:
        keep = {p for (a, b, c) in db.query(
            ProcessedImage.storage_path, ProcessedImage.preview_path,
            ProcessedImage.master_path).filter(
                ProcessedImage.id != old.id,
                ProcessedImage.review_status != "discarded",
                ProcessedImage.saved_poster_id.in_(
                    sorted({poster.id, old.saved_poster_id}))).all()
                for p in (a, b, c) if p}
        doomed = [p for p in (old.storage_path, old.preview_path, old.master_path)
                  if p and p not in keep]
        old.is_current = 0
        old.review_status = "discarded"
    clear(poster)
    return None, doomed


def carry_to(new_poster: SavedPoster, old_posters: list) -> None:
    """USE MY OWN PICTURE on a title being re-edited: the new picture takes
    over the re-edit, so it too is painted live, approved without an upload,
    and the old live picture's files stay until the tick."""
    for sp in old_posters:
        if in_reedit(sp):
            new_poster.reedit_at = sp.reedit_at
            new_poster.reedit_old_pid = sp.reedit_old_pid
            clear(sp)
            return
