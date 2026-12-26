"""
FastAPI entry point.

Run locally:
    uvicorn app.main:app --reload

Make sure to create the first admin first:
    python scripts/create_admin.py
"""

import time
from fastapi import FastAPI, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles

from .config import APP_DIR, APP_VERSION, SESSION_COOKIE_NAME
from .auth import read_session_cookie, set_session
from .db import init_db
from .routes import admin as admin_routes
from .routes import earnings_admin as earnings_routes
from .routes import examples_admin as examples_routes
from .routes import market_admin as market_routes
from .routes import listing_admin as listing_routes
from .routes import auth as auth_routes
from .routes import pipeline_admin as pipeline_admin_routes
from .routes import pipeline_api as pipeline_api_routes
from .routes import usage_admin as usage_routes
from .routes import worker as worker_routes


app = FastAPI(title="Poster Downloader", version="1.0.0")

# Compress text responses (HTML, CSS, JS, JSON) before sending them.
#
# Measured 2026-08-25: the app builds the login page in 8.7ms, but the link
# from this server out to the owner in Kenya was running at 12 KB/sec that
# day — so a page that costs nothing to produce still took tens of seconds
# to arrive, and the site felt broken. Nothing here is slow; the wire is.
# Compression is the only part of that we control, and it typically cuts
# HTML/CSS/JS by 70-80%.
#
# minimum_size skips tiny replies, where the gzip header would cost more
# than it saves. Images are already compressed and are left alone.
app.add_middleware(GZipMiddleware, minimum_size=500)

# Static files (CSS, JS).
app.mount("/static", StaticFiles(directory=str(APP_DIR / "static")), name="static")


# ── The slow-page ring ──────────────────────────────────────────────────
# The last few hundred requests with their server-side cost, kept in memory
# and shown on the Diagnostics page. In memory on purpose: this is a live
# instrument, not a record — a restart clearing it is fine, and writing a
# row per request to SQLite would BE a slowdown. One process serves the
# site (uvicorn under docker), so one ring sees everything.
import time as _time_mod
from collections import deque

_TIMINGS: deque = deque(maxlen=500)


# Slow answers since the restart, one entry per page. The ring above holds
# only a few minutes of worker polls, so a slow page seen at night was gone
# by morning; this keeps it until the next restart for Needs Attention.
SLOW_RECORD_MS = 2000
_SLOW: dict = {}


def _record_timing(path: str, ms: float) -> None:
    _TIMINGS.append((_time_mod.time(), path, round(ms, 1)))
    if ms >= SLOW_RECORD_MS and len(_SLOW) < 200:
        b = _SLOW.setdefault(path, {"path": path, "hits": 0, "worst_ms": 0.0, "total_ms": 0.0})
    elif path in _SLOW:
        b = _SLOW[path]
    else:
        return
    if ms >= SLOW_RECORD_MS:
        b["hits"] += 1
        b["total_ms"] += ms
        b["worst_ms"] = max(b["worst_ms"], round(ms, 1))
        b["last_ts"] = _time_mod.time()


def slow_since_restart() -> list[dict]:
    """Every page that took SLOW_RECORD_MS or more since the restart, worst first."""
    out = []
    for b in sorted(_SLOW.values(), key=lambda b: -b["worst_ms"]):
        out.append({"path": b["path"], "hits": b["hits"], "worst_ms": b["worst_ms"],
                    "avg_ms": round(b["total_ms"] / b["hits"], 1), "last_ts": b["last_ts"]})
    return out


def slowest_pages(limit: int = 15) -> list[dict]:
    """The worst offenders of the last 500 requests, slowest first."""
    worst: dict[str, dict] = {}
    for ts, path, ms in _TIMINGS:
        b = worst.setdefault(path, {"path": path, "hits": 0, "worst_ms": 0.0,
                                    "total_ms": 0.0})
        b["hits"] += 1
        b["total_ms"] += ms
        b["worst_ms"] = max(b["worst_ms"], ms)
    out = sorted(worst.values(), key=lambda b: -b["worst_ms"])[:limit]
    for b in out:
        b["avg_ms"] = round(b["total_ms"] / b["hits"], 1)
        del b["total_ms"]
    return out


@app.middleware("http")
async def no_cache_dynamic(request: Request, call_next):
    """
    Tell browsers not to cache dynamic responses.

    Without this, GET /api/state polls were served from the disk cache —
    a worker who saved 3 posters and clicked DONE then saw "you only have
    0 posters" prompts. We exclude static assets and image-serving routes
    so those still benefit from normal caching.

    Also clears any leftover pd_env cookie from old builds. The env-switcher
    feature was removed; the cookie is harmless but no longer meaningful.
    """
    started = time.perf_counter()
    response = await call_next(request)
    elapsed_ms = (time.perf_counter() - started) * 1000
    path = request.url.path

    # ── SAY HOW LONG THE SERVER TOOK, ON EVERY ANSWER ───────────────────
    # The one measured slowness this project ever had was the NETWORK link,
    # not the server — and telling those apart cost an evening. With this
    # header, F12 shows the server's share of every load: a slow page with
    # a small number here is the connection; a big number is ours. See also
    # the SLOWEST PAGES panel on Diagnostics, fed by the same clock.
    response.headers["Server-Timing"] = f"app;dur={elapsed_ms:.0f}"
    if not path.startswith("/static/"):
        _record_timing(path, elapsed_ms)

    if path.startswith("/static/"):
        # Everything under /static is referenced with ?v={APP_VERSION}, so a
        # deploy changes every URL and the old copy can be cached for ever.
        # Without this the browser revalidated each file on every page — and
        # on the owner's measured 12 KB/s day, even a 304 costs a round trip.
        response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    elif not (path.startswith("/file_own/")
              or path.startswith("/admin/file/") or path.startswith("/admin/zip/download/")):
        response.headers["Cache-Control"] = "no-store, must-revalidate"
        response.headers["Pragma"] = "no-cache"
    # Garbage-collect leftover env cookies from older deployments.
    if request.cookies.get("pd_env"):
        response.delete_cookie("pd_env", path="/")
    return response


@app.middleware("http")
async def renew_sign_in(request: Request, call_next):
    """
    ENDLESS SIGN-IN (v310, owner 2026-12-05: "make it endless sign in").

    The cookie was set once, at sign-in, for 14 days, so the browser pane
    and every worker were sent to /login two weeks after signing in however
    much they used the site. Chrome refuses a cookie longer than 400 days,
    so "endless" is done by renewal: every answer to a signed-in browser
    sets the cookie again for SESSION_MAX_AGE. Used at least once in 400
    days, a browser never signs out.

    Still protected: a removed or switched-off user is refused on every
    request (auth.get_current_user reads is_active / is_deleted), so a lost
    laptop is cut off by switching that user off. Changing SESSION_SECRET
    signs everybody out at once.

    Never renews on the answer that signs in or out (it already sets or
    deletes the cookie), and never a cookie that does not read as ours.
    """
    response = await call_next(request)
    if request.url.path.startswith("/static/"):
        return response
    token = request.cookies.get(SESSION_COOKIE_NAME)
    if not token:
        return response
    if any(SESSION_COOKIE_NAME + "=" in v
           for v in response.headers.getlist("set-cookie")):
        return response
    username = read_session_cookie(token)
    if username:
        set_session(response, username)
    return response


@app.middleware("http")
async def attach_project_context(request: Request, call_next):
    """
    Resolve the active project once per page view and hang it off
    `request.state` so base.html can render the right nav.

    Done in middleware rather than as a dependency because EVERY template
    needs it and there are dozens of TemplateResponse calls across four
    routers. One forgotten `active_project=` would render a page with the
    wrong nav — a bug you'd only notice by looking. This way there is nothing
    to remember and nothing to forget.

    Skipped for anything that doesn't render a template (static assets, the
    JSON APIs, image serving, the machine API), because the extra DB session
    would be pure overhead on the highest-frequency requests in the app —
    the /api/state poll and the browse gallery's image loads.
    """
    path = request.url.path
    skip = (
        path.startswith("/static/")
        or path.startswith("/api/")
        or path.startswith("/admin/api/")
        or path.startswith("/admin/file/")
        or path.startswith("/admin/zip/")
        or path.startswith("/file_own/")
        or path == "/healthz"
    )
    request.state.project_ctx = None
    if not skip:
        from .db import SessionLocal
        from .auth import get_current_user
        from .projects import project_context

        db = SessionLocal()
        try:
            user = get_current_user(request, db)
            request.state.project_ctx = project_context(request, db, user)
        except Exception:
            # The nav is not worth a 500. Fall through with no context and
            # base.html degrades to the master nav.
            request.state.project_ctx = None
        finally:
            db.close()

    return await call_next(request)


# Redirects that CHANGE the project on purpose: they must land on whatever
# the cookie they set now says, never on the project of the page they left.
_PROJECT_SWITCH_PATHS = ("/admin/project/", "/admin/projects/exit",
                         "/switch_project/", "/logout", "/login")


@app.middleware("http")
async def keep_project_on_redirect(request: Request, call_next):
    """
    A redirect keeps the page's project (2026-12-08, projects.PROJECT_HEADER).

    A form posted from the quotes tab is answered with "go to /admin/master";
    without this the browser follows that bare URL, the shared cookie decides,
    and the tab lands in travel if travel was chosen last in another tab.
    One place for every redirect in every router, so no route has to remember.
    """
    response = await call_next(request)
    if not (300 <= response.status_code < 400):
        return response
    path = request.url.path
    if path.startswith(_PROJECT_SWITCH_PATHS):
        return response
    from .projects import PROJECT_PARAM, page_project_slug
    slug = page_project_slug(request)
    loc = response.headers.get("location") or ""
    if (not slug or not loc.startswith("/") or loc.startswith("//")
            or loc.startswith("/static/") or loc.startswith(_PROJECT_SWITCH_PATHS)):
        return response
    from urllib.parse import quote, urlsplit, parse_qs
    parts = urlsplit(loc)
    if PROJECT_PARAM in parse_qs(parts.query):
        return response
    sep = "&" if parts.query else "?"
    new = parts.path + (("?" + parts.query) if parts.query else "") \
        + f"{sep}{PROJECT_PARAM}={quote(slug)}" \
        + (("#" + parts.fragment) if parts.fragment else "")
    response.headers["location"] = new
    return response


@app.on_event("startup")
def on_startup():
    # Create any new tables, then add any new columns to existing ones.
    #
    # ORDER MATTERS: create_all() makes new tables but never ALTERs existing
    # ones, so the column migration has to follow it. Running this here rather
    # than as a deploy step removes an ordering trap that produced a bare
    # "Internal Server Error" with no clue as to why — see
    # app/schema_migrations.py for the full explanation.
    #
    # Only additive, idempotent changes run automatically. Anything that
    # rewrites existing rows, or could take minutes, belongs in a script a
    # human runs deliberately — never here, where it would run on every boot
    # and on every container restart.
    init_db()

    import logging
    log = logging.getLogger("uvicorn.error")
    try:
        from .schema_migrations import migrate_schema
        result = migrate_schema()
        if result["added"]:
            log.info("Schema migration added: %s", ", ".join(result["added"]))
    except Exception as e:
        # Don't take the whole app down over this — but make it loud, because
        # the symptom otherwise is 500s on whichever page uses the new column.
        log.error("Schema migration FAILED: %s", e)

    # Daily auto-backup of poster.db at 00:00:05 server time, with a catch-up
    # if today's backup is missing (e.g. server was offline over midnight).
    from .backups import start_background_scheduler
    start_background_scheduler()

    # Reconcile the projects declared in pipeline.PROJECT_DEFS into the
    # database. Projects are code, not a form — see the registry's comment for
    # why — so this is what makes a rename or a new niche take effect. Logged
    # loudly, because a project rename also changes its storage folder and
    # that should never happen invisibly.
    from .db import SessionLocal
    from .pipeline import (
        backfill_account_projects, backfill_marketplace_names, sync_projects,
    )
    db = SessionLocal()
    try:
        for change in sync_projects(db):
            log.info("Project sync: %s", change)
        db.commit()

        # Split the raw workspace by project. Safe to automate because it is
        # an atomic directory rename and because saved_poster_folder() accepts
        # both layouts — see the module docstring.
        from .workspace_migration import run_startup_migration
        run_startup_migration(db)

        # An account used to belong to ONE project. It now serves a list of
        # them, and the old column is copied into that list here. Without
        # this, every existing account comes back from the upgrade attached
        # to nothing and uploading stops dead — which is the worst possible
        # first impression of a change that is meant to be invisible.
        made = backfill_account_projects(db)
        if made:
            log.info("Attached %d existing account(s) to their project", made)

        # One spelling per marketplace, across accounts AND the rows that
        # carry a copy of the name. Must happen together or the totals split.
        renamed = backfill_marketplace_names(db)
        if renamed:
            log.info("Renamed %d row(s) to the settled marketplace names", renamed)

        # The red "flagged" marker on a title is a stored copy of a fact the
        # flags themselves hold. Fixing the doors that write it never
        # repaired rows they had already written wrong, so re-derive every
        # row here — see utils.resync_flag_markers.
        # Its own guard: a failure here must not stop the GPT worker below
        # from starting. Diagnostics still reports any row left wrong.
        try:
            from .utils import resync_flag_markers
            fixed = resync_flag_markers(db)
            db.commit()
            if fixed:
                log.info("Corrected the flag marker on %d title(s)", fixed)
        except Exception as e:
            db.rollback()
            log.error("Could not correct flag markers: %s", e)

        # Titles rejected before the rejection time was stored get it from
        # the activity log — see utils.backfill_completion_rejections.
        try:
            from .utils import backfill_completion_rejections
            filled = backfill_completion_rejections(db)
            db.commit()
            if filled:
                log.info("Recorded the rejection time on %d title(s)", filled)
        except Exception as e:
            db.rollback()
            log.error("Could not record past rejections: %s", e)

        # The owner's own picks that never reached painting (before v256 a
        # pick on an unfinished title was never greenlit) go now — see
        # utils.send_stranded_admin_picks_to_painting. Own guard.
        try:
            from .utils import send_stranded_admin_picks_to_painting
            sent = send_stranded_admin_picks_to_painting(db)
            db.commit()
            if sent:
                log.info("Sent %d title(s) of your own picks to painting", sent)
        except Exception as e:
            db.rollback()
            log.error("Could not send stranded own picks to painting: %s", e)

        # Paintings of pictures already taken off their title leave Approve
        # Artwork — see utils.set_aside_withdrawn_paintings. Own guard, same
        # reason as the flag markers above.
        try:
            from .utils import set_aside_withdrawn_paintings
            moved = set_aside_withdrawn_paintings(db)
            db.commit()
            if moved:
                log.info("Set aside %d painting(s) of withdrawn pictures", moved)
        except Exception as e:
            db.rollback()
            log.error("Could not set aside withdrawn paintings: %s", e)

        # Give every older picture a fingerprint, so the same-picture check
        # on the save doors can see it. Off the startup path: it reads files.
        try:
            from .utils import start_fingerprint_backfill
            start_fingerprint_backfill()
        except Exception as e:
            log.error("Could not start the picture fingerprint backfill: %s", e)

        # GPT generation runs HERE, not on the Windows node — it is an HTTPS
        # call, so it needs no desktop and keeps working when that box is
        # down. Started only if a project actually declares processor='gpt'.
        from .gpt_worker import start_background_worker
        start_background_worker()

        # Painting follows the owner's K mark (v265): once a minute, every
        # picture that is paid, kept and unflagged goes to painting — see
        # pipeline.pictures_ready_to_paint. For every project, whichever
        # machine paints it.
        from .pipeline import start_release_loop
        start_release_loop()
    except Exception as e:
        db.rollback()
        log.error("Could not sync projects: %s", e)
    finally:
        db.close()


# Routers — auth at root, worker routes at root, admin under /admin.
app.include_router(auth_routes.router)
app.include_router(worker_routes.router)
app.include_router(admin_routes.router)
# The teaching round's Examples page, the owner's side and the worker's (v346).
app.include_router(examples_routes.router)
app.include_router(market_routes.router)
# Pipeline: admin UI under /admin/pipeline (session auth), machine API under
# /api/pipeline (worker-node bearer token). Deliberately separate routers so a
# leaked node token can never reach admin functionality.
app.include_router(pipeline_admin_routes.router)
app.include_router(pipeline_api_routes.router)
# Earnings: master-level, read-only. Its own router because it belongs with
# diagnostics rather than with the pipeline — nothing here dispatches work.
app.include_router(earnings_routes.router)
app.include_router(listing_routes.router)
# Usage: per project, read only — what this site's OpenAI key has cost (v292).
app.include_router(usage_routes.router)


@app.get("/healthz")
def healthz():
    """
    Is it up, and WHICH VERSION is up.

    The version half was added after a real question that could not be
    answered: a run behaved like the previous release and there was no way
    to tell whether the deploy had actually landed, short of opening a page
    and reading `?v=` out of the HTML source. Docker will happily keep
    serving the old image if a build was skipped, and nothing said so.

    Deliberately unauthenticated, like the rest of this endpoint — a version
    number is not a secret, and needing to log in to check a deploy is
    exactly the friction that stops anyone checking.
    """
    return {"ok": True, "version": APP_VERSION}
