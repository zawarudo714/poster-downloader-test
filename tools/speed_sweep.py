"""
SPEED SWEEP: times every page and data call, as admin and as each worker,
against a COPY of the live database. Run by `tools/deploy_cli.py` after every
deploy, inside the container:

    docker compose exec -T web python tools/speed_sweep.py

Why it exists: pages slow down as the data grows, not when code changes.
Peek worker took 3.5 s a refresh and Review 2.65 s before anyone noticed
(2026-12-01). The test databases are tiny, so tests never see it; only the
real data does.

Safe on the live server:
  * the live database is only READ, once, by SQLite's backup into /tmp; every
    request then runs against the copy, which is deleted at the end;
  * no login token is made: the cookie reader is replaced for this process;
  * the app is called directly (the image has no httpx); nothing is served.

Prints one `SPEED_SLOW <ms> <who> <path>` line per call at or over the limit
and one `SPEED_SUMMARY` line. Always exits 0: it reports, the deploy decides.
"""
import asyncio
import os
import re
import sqlite3
import sys
import shutil
import time

LIMIT_MS = int(os.environ.get("SPEED_LIMIT_MS", "1000"))
# Slow on purpose and only when pressed: Diagnostics walks the whole disk.
EXEMPT = {"/admin/api/diagnostics"}
# Calls that serve or build files, start jobs, or need ids are not timed.
SKIP = re.compile(r"logout|backup|download|export|zip|image|thumb|file|stream|events|sse|/run|start"
                  r"|sync|refresh|fetch|test|preview|open|redirect|healthz|static|docs|openapi"
                  r"|favicon|node|/api/pipeline", re.I)

live = os.environ.get("DATABASE_URL", "")
if not live.startswith("sqlite:///"):
    print(f"SPEED_SUMMARY skipped: not an SQLite database ({live[:20]})")
    sys.exit(0)
os.makedirs("/tmp/speed_sweep", exist_ok=True)
copy = "/tmp/speed_sweep/copy.db"
src = sqlite3.connect(f"file:{live[len('sqlite:///'):]}?mode=ro", uri=True)
dst = sqlite3.connect(copy)
src.backup(dst)
src.close(); dst.close()
os.environ["DATABASE_URL"] = "sqlite:///" + copy
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if not os.path.exists(os.path.join(ROOT, "app", "main.py")):
    ROOT = os.getcwd()                   # run from a copy elsewhere: use where it was started
sys.path.insert(0, ROOT)

try:
    import app.auth as AU
    from app.main import app
    from app.db import SessionLocal
    from app.models import User

    def call(path, cookie):
        path, _, qs = path.partition("?")
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(),
                 "root_path": "", "query_string": qs.encode(),
                 "headers": [(b"host", b"sweep"), (b"cookie", cookie.encode())],
                 "client": ("127.0.0.1", 1), "server": ("sweep", 80)}
        out = {"status": None}

        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(m):
            if m["type"] == "http.response.start":
                out["status"] = m["status"]

        asyncio.run(asyncio.wait_for(app(scope, receive, send), 60))
        return out["status"]

    db = SessionLocal()
    admin = db.query(User).filter_by(role="admin", is_deleted=0, is_active=1).first()
    workers = db.query(User).filter_by(role="worker", is_deleted=0, is_active=1).all()
    db.close()

    paths = []
    for r in app.routes:
        if "GET" not in (getattr(r, "methods", None) or set()) or SKIP.search(r.path):
            continue
        paths.append(r.path)

    timed, slow, worst = 0, [], (0, "", "")
    for who in [admin] + workers:
        if who is None:
            continue
        AU.read_session_cookie = lambda token, _u=who.username: _u
        cookie = f"{AU.SESSION_COOKIE_NAME}=x"
        for p in paths:
            if who.role != "admin" and p.startswith("/admin"):
                continue
            if who.role == "admin":
                # Admin pages about one worker are timed for each worker.
                targets = ([p.replace("{username}", w.username).replace("{worker_id}", str(w.id))
                            .replace("{user_id}", str(w.id)) for w in workers]
                           if re.search(r"\{(username|worker_id|user_id)\}", p) else [p])
            else:
                targets = [p]
            for t in targets:
                if "{" in t:
                    continue
                best = None
                for _ in range(2):               # the better of two: warm, not first-touch
                    s = time.perf_counter()
                    try:
                        call(t, cookie)
                    except Exception:            # noqa: BLE001 — timing only
                        pass
                    ms = (time.perf_counter() - s) * 1000
                    best = ms if best is None else min(best, ms)
                timed += 1
                if best > worst[0]:
                    worst = (best, who.username, t)
                if best >= LIMIT_MS and t not in EXEMPT:
                    slow.append((best, who.username, t))
    for ms, who, t in sorted(slow, reverse=True):
        print(f"SPEED_SLOW {ms:.0f} {who} {t}")
    print(f"SPEED_SUMMARY {timed} timed, {len(slow)} at or over {LIMIT_MS} ms; "
          f"slowest {worst[0]:.0f} ms {worst[2]} ({worst[1]})")
finally:
    try:
        shutil.rmtree("/tmp/speed_sweep")
    except OSError:
        pass
