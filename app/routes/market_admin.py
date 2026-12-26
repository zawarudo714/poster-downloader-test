"""
The "What sells" page (v349): FineArtAmerica's recently sold prints, as
app/market.py saved them. For every project, so it sits in the master menu.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from sqlalchemy.orm import Session

from .. import market
from ..audit import log as log_activity
from ..auth import require_admin
from ..db import get_db
from ..models import User
from ..templating import templates

router = APIRouter()


@router.get("/admin/market", response_class=HTMLResponse)
def market_page(request: Request, admin: User = Depends(require_admin)):
    return templates.TemplateResponse(
        request, "admin_market.html",
        {"user": admin, "admin": admin, "active_tab": "market"})


@router.get("/admin/api/market")
def api_market(admin: User = Depends(require_admin)):
    return JSONResponse(market.summary())


@router.get("/admin/api/market/day/{day}")
def api_market_day(day: str, admin: User = Depends(require_admin)):
    if not re.fullmatch(r"\d{4}-\d\d-\d\d", day):
        raise HTTPException(404, "No such day.")
    return JSONResponse({"day": day, "sales": market.sales_of(day)})


@router.get("/admin/api/market/image/{name}")
def api_market_picture(name: str, admin: User = Depends(require_admin)):
    p = market.picture_path(name)
    if p is None:
        raise HTTPException(404, "Picture not found.")
    return FileResponse(p, media_type="image/jpeg",
                        headers={"Cache-Control": "private, max-age=604800"})


@router.post("/admin/api/market/saving")
def api_market_saving(on: int = Form(...), admin: User = Depends(require_admin),
                      db: Session = Depends(get_db)):
    market.start() if on else market.stop()
    log_activity(db, user=admin, action="market_saving", target_type="system",
                 details={"on": bool(on)})
    db.commit()
    return JSONResponse(market.summary())
