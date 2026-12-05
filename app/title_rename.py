"""
Renaming a title from the zoom (v309, owner 2026-12-05).

"New River Gorge National Park and Preserve" paints badly: the painter
letters the whole name onto the poster. The owner shortens such names by
hand, one title at a time, from the pencil beside the name in the zoom.

WHAT A RENAME CHANGES, AND WHY ONLY THAT
  - `MasterTitle.title`: every screen, the painting prompt
    (ai_batches `location=`), the description template and the download
    names all read it live, so one column change reaches them all at once.
  - `MasterTitle.marketplace_title`: the name sent to FineArtAmerica.
    Upload rows render `remote_title` from it again at claim time, so a
    queued upload picks the new name up by itself. Changed only where it
    is the old title or contains it; a listing name written differently
    on the sheet is left alone (it was the sheet's decision).
  - NOT `search_query`: the worker search is done by the time a picture is
    on screen, and the long name finds the place better.
  - NOT any folder or file: they are fixed at the first save
    (`title_folder_path`, the Storage Box path from the poster's folder),
    and the stored paths are what every reader follows. Renaming files
    could only break links.

REFUSED
  - A title already on FineArtAmerica (an upload row 'uploaded' or
    'uploading'): the shop's name would no longer match ours, and a renamed
    live listing never gets its old address back (TITLE_RULES.md).
  - A name the marketplace would refuse or cut (the SAME checks dispatch
    uses), and a name another title of the project already has, because
    FAA renumbers a duplicate to "#2" silently.
"""

from __future__ import annotations

import re
from typing import Optional

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from .models import MasterTitle, SavedPoster, UploadTracking

LIVE_STATES = ("uploaded", "uploading")


class RenameRefused(ValueError):
    """The rename was refused; the message is written for the owner."""


def tidy_name(raw: str) -> str:
    """Spaces collapsed and trimmed; nothing else is changed."""
    return re.sub(r"\s+", " ", raw or "").strip()


def new_listing_name(old_title: str, old_listing: Optional[str], new_title: str) -> Optional[str]:
    """The marketplace name after the rename (None keeps the fallback)."""
    if not old_listing:
        return None                    # listing_name() falls back to title
    if old_listing == old_title:
        return new_title
    if old_title and old_title in old_listing:
        return old_listing.replace(old_title, new_title)
    return old_listing                 # written differently on the sheet


def live_on_marketplace(db: Session, title_id: int) -> bool:
    return (db.query(UploadTracking.id)
              .join(SavedPoster, SavedPoster.id == UploadTracking.saved_poster_id)
              .filter(SavedPoster.master_title_id == title_id,
                      UploadTracking.status.in_(LIVE_STATES))
              .first()) is not None


def rename_title(db: Session, t: MasterTitle, raw: str) -> dict:
    """Rename `t` in place (the caller commits). Raises RenameRefused."""
    from .pipeline import (MARKETPLACE_TITLE_MAX, clean_for_marketplace,
                           tidy_separators, validate_marketplace_title)

    new = tidy_name(raw)
    old = t.title or ""
    if not new:
        raise RenameRefused("Type a name first.")
    if new == old:
        raise RenameRefused("That is already the name.")
    if live_on_marketplace(db, t.id):
        raise RenameRefused(
            "This title is already on FineArtAmerica, so its name stays as it "
            "is. A renamed listing never gets its old address back.")

    listing = new_listing_name(old, t.marketplace_title, new)
    sent = (listing or new).strip()
    problem = validate_marketplace_title(sent, tidy_separators(clean_for_marketplace(sent)))
    if problem:
        raise RenameRefused(problem)
    if len(sent) > MARKETPLACE_TITLE_MAX:
        raise RenameRefused(
            f"The name is {len(sent)} characters; FineArtAmerica cuts at "
            f"{MARKETPLACE_TITLE_MAX}. Make it shorter.")

    # Another title of the same project with this name (either column).
    # Compared case-insensitively, the way the marketplace keeps names.
    same_project = (MasterTitle.project_id == t.project_id
                    if t.project_id is not None else MasterTitle.project_id.is_(None))
    lowered = {new.lower(), sent.lower()}
    clash = (db.query(MasterTitle)
               .filter(MasterTitle.id != t.id, same_project,
                       or_(func.lower(MasterTitle.title).in_(lowered),
                           func.lower(MasterTitle.marketplace_title).in_(lowered)))
               .first())
    if clash is not None:
        raise RenameRefused(
            f'Title {clash.external_id} is already called "{clash.title}". '
            "FineArtAmerica would rename the second one to \"#2\". Pick another name.")

    old_listing = t.marketplace_title
    t.title = new
    t.marketplace_title = listing
    return {"old": old, "title": new, "old_marketplace_title": old_listing,
            "marketplace_title": listing}
