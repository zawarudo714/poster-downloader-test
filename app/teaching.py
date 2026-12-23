"""
THE TEACHING ROUND (v346, DECIDED 2026-12-23).

The owner checks 300 worker pictures by hand, once. Each decision is written
down as it is made, for two readers:

  * the worker's temporary Examples page: the worker's picture beside the
    owner's, in the order they were checked, with the reason;
  * the AI picture check that comes after, which learns from and is tested
    on these answers. A picture is only "generic" next to what else exists
    of that place, so Brave's pictures of it are saved with each decision.

What is written, and when:
  KEEP                 -> 'kept'     counted, not shown to the worker
  FINE, then KEEP      -> 'fine'     shown, with the note if there is one
  USE MY OWN PICTURE   -> 'changed'  shown, both pictures and the reason
  undoing a KEEP, flagging, deleting or retiring removes the entry.

Only the owner's marks on Worker Images make NEW entries. An entry that
exists follows its picture whichever screen changes it.
"""
from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional

from sqlalchemy import or_
from sqlalchemy.orm import Session

from . import config
from .models import ExampleEntry, ExampleRound, MasterTitle, SavedPoster

log = logging.getLogger("uvicorn.error")

SHOW_DAYS = 7
SHOWN = ("fine", "changed")
PICTURES_PER_PLACE = 24
MAX_TRIES = 3


# ── The round ───────────────────────────────────────────────────────────────

def round_of(db: Session, project_id: int, *, create: bool = False) -> Optional[ExampleRound]:
    r = db.query(ExampleRound).filter_by(project_id=project_id).first()
    if r is None and create:
        r = ExampleRound(project_id=project_id, recording=0, target=300)
        db.add(r)
        db.flush()
    return r


def count(db: Session, r: Optional[ExampleRound]) -> int:
    return db.query(ExampleEntry).filter_by(round_id=r.id).count() if r else 0


def is_shown(r: Optional[ExampleRound]) -> bool:
    return bool(r and r.shown_until and r.shown_until > datetime.utcnow())


def worker_can_see(db: Session, project) -> bool:
    return bool(project) and is_shown(round_of(db, project.id))


def state(db: Session, project_id: int) -> dict:
    """What the zoom needs: is a decision recorded now, and how far along."""
    r = round_of(db, project_id)
    n = count(db, r)
    target = r.target if r else 300
    return {"recording": bool(r and r.recording and n < target),
            "switched_on": bool(r and r.recording), "count": n, "target": target}


def marks(db: Session, project_id: int) -> dict:
    r = round_of(db, project_id)
    if r is None:
        return {}
    return {e.worker_poster_id: e.verdict
            for e in db.query(ExampleEntry).filter_by(round_id=r.id).all()}


# ── Writing a decision down ─────────────────────────────────────────────────

def _entry(db: Session, poster_id: int) -> Optional[ExampleEntry]:
    return db.query(ExampleEntry).filter_by(worker_poster_id=poster_id).first()


def _add(db: Session, sp: SavedPoster, project_id: int, **fields) -> Optional[ExampleEntry]:
    """A NEW entry, or None when the round is off, full, or the picture is
    the owner's own."""
    r = round_of(db, project_id)
    if r is None or not r.recording or sp.added_by or count(db, r) >= r.target:
        return None
    e = ExampleEntry(round_id=r.id, master_title_id=sp.master_title_id,
                     worker_poster_id=sp.id, search_state="waiting", **fields)
    db.add(e)
    db.flush()
    return e


def record_keep(db: Session, sp: SavedPoster, project_id: int, *,
                fine: bool, note: str = "") -> Optional[ExampleEntry]:
    verdict = "fine" if fine else "kept"
    note = (note or "").strip()[:2000] if fine else ""
    e = _entry(db, sp.id)
    if e is None:
        return _add(db, sp, project_id, verdict=verdict, note=note or None)
    e.verdict, e.note, e.own_poster_id = verdict, note or None, None
    return e


def record_change(db: Session, live: list, new_sp: SavedPoster, project_id: int, *,
                  reason: str, new_entries: bool) -> None:
    """The owner's picture took the place of `live`."""
    reason = (reason or "").strip()[:2000]
    for sp in live:
        if sp.added_by:
            # His own earlier pick is replaced again: the row follows.
            for e in db.query(ExampleEntry).filter_by(own_poster_id=sp.id).all():
                e.own_poster_id = new_sp.id
                e.note = reason or e.note
            continue
        e = _entry(db, sp.id)
        if e is None:
            if new_entries:
                _add(db, sp, project_id, verdict="changed", note=reason or None,
                     own_poster_id=new_sp.id)
            continue
        e.verdict, e.own_poster_id, e.note = "changed", new_sp.id, reason or None


def forget(db: Session, poster_id: int) -> None:
    """The decision about this picture was taken back."""
    (db.query(ExampleEntry)
       .filter(or_(ExampleEntry.worker_poster_id == poster_id,
                   ExampleEntry.own_poster_id == poster_id))
       .delete(synchronize_session=False))


# ── Showing it ──────────────────────────────────────────────────────────────

def picture_path(sp: Optional[SavedPoster]) -> Optional[Path]:
    """The picture's file: in place while it is live, else the copy kept
    when the owner turned it down (app/rejected_originals.py)."""
    from .utils import saved_poster_path
    if sp is None:
        return None
    if sp.deleted_at is None:
        p = saved_poster_path(sp)
        return p if p.is_file() else None
    if not config.REJECTED_DIR.is_dir():
        return None
    kept = sorted(config.REJECTED_DIR.glob(f"{sp.id}-*"))
    return kept[-1] if kept else None


def entries(db: Session, project_id: int) -> list[dict]:
    """The rows of the Examples page, first checked at the top."""
    r = round_of(db, project_id)
    if r is None:
        return []
    rows = (db.query(ExampleEntry, MasterTitle)
              .join(MasterTitle, MasterTitle.id == ExampleEntry.master_title_id)
              .filter(ExampleEntry.round_id == r.id, ExampleEntry.verdict.in_(SHOWN))
              .order_by(ExampleEntry.created_at.asc(), ExampleEntry.id.asc()).all())
    ids = {i for e, _ in rows for i in (e.worker_poster_id, e.own_poster_id) if i}
    pics = {sp.id: sp for sp in
            db.query(SavedPoster).filter(SavedPoster.id.in_(ids)).all()} if ids else {}

    def pic(pid):
        sp = pics.get(pid)
        return {"id": pid, "w": sp.image_width, "h": sp.image_height} if sp else None

    return [{"id": e.id, "verdict": e.verdict, "note": e.note or "",
             "number": t.external_id, "title": t.title, "kind": t.description or "",
             "theirs": pic(e.worker_poster_id),
             "own": pic(e.own_poster_id) if e.own_poster_id else None}
            for e, t in rows]


def entry_picture(db: Session, project_id: int, entry_id: int, side: str,
                  *, shown_only: bool) -> Optional[Path]:
    r = round_of(db, project_id)
    e = db.query(ExampleEntry).filter_by(id=entry_id).first()
    if r is None or e is None or e.round_id != r.id:
        return None
    if shown_only and e.verdict not in SHOWN:
        return None
    pid = e.own_poster_id if side == "own" else e.worker_poster_id
    return picture_path(db.query(SavedPoster).filter_by(id=pid).first()) if pid else None


def summary(db: Session, project_id: int) -> dict:
    """The numbers in the owner's bar above the list."""
    r = round_of(db, project_id)
    out = dict(state(db, project_id), kept=0, fine=0, changed=0,
               searched=0, search_failed=0, shown=is_shown(r),
               shown_until=(r.shown_until.isoformat() + "Z") if is_shown(r) else None)
    if r is not None:
        for e in db.query(ExampleEntry).filter_by(round_id=r.id).all():
            out[e.verdict] = out.get(e.verdict, 0) + 1
            out["searched"] += e.search_state == "saved"
            out["search_failed"] += e.search_state == "failed" and e.search_tries >= MAX_TRIES
    return out


def show_for_a_week(r: ExampleRound) -> None:
    r.shown_until = datetime.utcnow() + timedelta(days=SHOW_DAYS)


# ── Brave's pictures of the same place ──────────────────────────────────────
#
# Saved while the owner works, because Brave's small pictures expire. One
# thread at a time; it waits for the free key's one-search-a-second window
# instead of spilling to the paid key. A search that fails is tried again at
# the next decision, MAX_TRIES in all, and the owner's bar counts the ones
# that never worked. Files: <example_searches>/<title id>/results.json and
# 01.jpg, 02.jpg …

_busy = threading.Lock()


def _todo(db: Session):
    return (db.query(ExampleEntry)
              .filter(ExampleEntry.search_state.in_(("waiting", "failed")),
                      ExampleEntry.search_tries < MAX_TRIES))


def save_searches_soon(db: Session) -> None:
    """Start the saver if there is anything to save and it is not running."""
    if _busy.locked() or _todo(db).first() is None:
        return
    threading.Thread(target=save_searches, name="example-searches", daemon=True).start()


def save_searches() -> None:
    from .db import SessionLocal
    if not _busy.acquire(blocking=False):
        return
    db = SessionLocal()
    try:
        tried: set = set()
        while True:
            q = _todo(db)
            if tried:
                q = q.filter(~ExampleEntry.id.in_(tried))
            e = q.order_by(ExampleEntry.search_tries.asc(), ExampleEntry.id.asc()).first()
            if e is None:
                return
            entry_id = e.id
            tried.add(entry_id)
            err = None
            try:
                save_one(db, e.master_title_id)
            except Exception as ex:                      # noqa: BLE001 — reported on the row
                db.rollback()
                err = str(ex)[:300] or type(ex).__name__
                log.warning("example search for entry %s: %s", entry_id, err)
            # Asked for again: an undone KEEP may have removed it meanwhile.
            e = db.query(ExampleEntry).filter_by(id=entry_id).first()
            if e is not None:
                e.search_tries = (e.search_tries or 0) + 1
                e.search_state = "failed" if err else "saved"
                e.search_error = err
            db.commit()
    finally:
        db.close()
        _busy.release()


def save_one(db: Session, master_id: int) -> int:
    """Search one place and keep Brave's small pictures. Returns how many."""
    from . import brave_search as BS
    from .imagefetch import download_bytes
    from .pipeline import resolve_project, search_text

    done = config.EXAMPLES_DIR / str(master_id)
    if (done / "results.json").is_file():
        return 0                                         # an undone and redone KEEP
    t = db.query(MasterTitle).filter_by(id=master_id).first()
    project = resolve_project(db, t.project_id)
    wait = BS._FREE_MIN_INTERVAL - (time.time() - BS._last_free_call)
    if wait > 0:
        time.sleep(wait + 0.05)
    found = BS.search(db, search_text(t), project=project,
                      kind=(t.description or ""), display_title=(t.title or ""))
    title = t.title
    db.commit()                                          # no transaction held while downloading

    tmp = config.EXAMPLES_DIR / f"{master_id}.part"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    rows = []
    for res in found.results[:PICTURES_PER_PLACE]:
        try:
            data = download_bytes(res.thumb)
        except Exception:                                # noqa: BLE001 — one dead picture is normal
            continue
        name = f"{len(rows) + 1:02d}.jpg"
        (tmp / name).write_bytes(data)
        rows.append(dict(res.as_dict(), file=name))
    if found.results and not rows:
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("Brave answered, but none of its pictures could be downloaded")
    (tmp / "results.json").write_text(json.dumps(
        {"title": title, "queries": found.queries, "key": found.key_used,
         "at": datetime.utcnow().isoformat(timespec="seconds"), "results": rows},
        ensure_ascii=False), encoding="utf-8")
    shutil.rmtree(done, ignore_errors=True)
    tmp.rename(done)
    return len(rows)
