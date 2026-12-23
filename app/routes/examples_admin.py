"""
The Examples page (v346): the owner's side under /admin/examples, and the
worker's side under /examples, which exists only while the owner shows it.
The rules live in app/teaching.py. Both sides draw the same list with the
same script (static/js/examples.js), so the owner sees what the worker sees.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from .. import teaching
from ..audit import log as log_activity
from ..auth import require_admin, require_user
from ..db import get_db
from ..models import User
from ..projects import active_project
from ..templating import templates
from .admin import TRAVEL_ONLY, current_project, workers_page_elsewhere

router = APIRouter()


# ── The owner's side ────────────────────────────────────────────────────────

@router.get("/admin/examples", response_class=HTMLResponse)
def examples_page(request: Request, admin: User = Depends(require_admin),
                  db: Session = Depends(get_db)):
    away = workers_page_elsewhere(request, admin, db)
    if away is not None:
        return away
    return templates.TemplateResponse(
        request, "admin_examples.html",
        {"user": admin, "admin": admin, "active_tab": "examples"})


@router.get("/admin/api/examples", dependencies=[TRAVEL_ONLY])
def api_examples(request: Request, admin: User = Depends(require_admin),
                 db: Session = Depends(get_db)):
    proj = current_project(request, admin, db)
    teaching.save_searches_soon(db)          # picks up anything a restart cut short
    return JSONResponse({"round": teaching.summary(db, proj.id),
                         "entries": teaching.entries(db, proj.id)})


@router.get("/admin/api/examples/round", dependencies=[TRAVEL_ONLY])
def api_examples_round(request: Request, admin: User = Depends(require_admin),
                       db: Session = Depends(get_db)):
    """For the zoom on Worker Images: whether to offer FINE, and the count."""
    proj = current_project(request, admin, db)
    return JSONResponse(dict(teaching.state(db, proj.id),
                             marks=teaching.marks(db, proj.id)))


@router.post("/admin/api/examples/recording", dependencies=[TRAVEL_ONLY])
def api_examples_recording(request: Request, on: int = Form(...),
                           admin: User = Depends(require_admin),
                           db: Session = Depends(get_db)):
    proj = current_project(request, admin, db)
    r = teaching.round_of(db, proj.id, create=True)
    r.recording = 1 if on else 0
    log_activity(db, user=admin, action="examples_recording", target_type="project",
                 target_id=proj.id, details={"on": bool(on), "count": teaching.count(db, r)})
    db.commit()
    return JSONResponse({"ok": True, "round": teaching.summary(db, proj.id)})


@router.post("/admin/api/examples/show", dependencies=[TRAVEL_ONLY])
def api_examples_show(request: Request, on: int = Form(...),
                      admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    proj = current_project(request, admin, db)
    r = teaching.round_of(db, proj.id, create=True)
    if on:
        teaching.show_for_a_week(r)
    else:
        r.shown_until = None
    log_activity(db, user=admin, action="examples_shown", target_type="project",
                 target_id=proj.id,
                 details={"on": bool(on), "until": r.shown_until.isoformat() if on else None})
    db.commit()
    return JSONResponse({"ok": True, "round": teaching.summary(db, proj.id)})


def _picture(db: Session, project, entry_id: int, side: str, *, shown_only: bool):
    if side not in ("theirs", "own"):
        raise HTTPException(404, "Picture not found.")
    p = teaching.entry_picture(db, project.id, entry_id, side, shown_only=shown_only)
    if p is None:
        raise HTTPException(404, "Picture not found.")
    return FileResponse(p)


@router.get("/admin/api/examples/image/{entry_id}/{side}")
def api_examples_image(entry_id: int, side: str, request: Request,
                       admin: User = Depends(require_admin),
                       db: Session = Depends(get_db)):
    return _picture(db, current_project(request, admin, db), entry_id, side,
                    shown_only=False)


# ── The worker's side ───────────────────────────────────────────────────────

def _open_project(request: Request, user: User, db: Session):
    """The worker's project, or 404 while the page is hidden."""
    proj = active_project(request, db, user)
    if not teaching.worker_can_see(db, proj):
        raise HTTPException(404, "This page is not open.")
    return proj


@router.get("/examples", response_class=HTMLResponse)
def worker_examples_page(request: Request, user: User = Depends(require_user),
                         db: Session = Depends(get_db)):
    if user.role == "admin":
        return RedirectResponse("/admin/examples", status_code=302)
    if not teaching.worker_can_see(db, active_project(request, db, user)):
        return RedirectResponse("/", status_code=302)
    return templates.TemplateResponse(
        request, "user_examples.html", {"user": user, "active_tab": "examples"})


@router.get("/api/examples")
def worker_api_examples(request: Request, user: User = Depends(require_user),
                        db: Session = Depends(get_db)):
    proj = _open_project(request, user, db)
    return JSONResponse({"entries": teaching.entries(db, proj.id)})


@router.get("/api/examples/image/{entry_id}/{side}")
def worker_api_examples_image(entry_id: int, side: str, request: Request,
                              user: User = Depends(require_user),
                              db: Session = Depends(get_db)):
    return _picture(db, _open_project(request, user, db), entry_id, side,
                    shown_only=True)
