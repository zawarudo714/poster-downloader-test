"""
Behaviour test: the sign-in never runs out while the site is used (v310,
main.renew_sign_in).

    python tools/test_endless_sign_in.py

Throw-away SQLite database; never touches poster.db. Every line prints PASS
or FAIL; the first FAIL stops it with exit code 1.
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_signin_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient

from app.db import init_db, SessionLocal
from app import models as M
from app.auth import make_session_cookie
from app.config import SESSION_COOKIE_NAME, SESSION_MAX_AGE
from app.main import app

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

init_db()
from app.schema_migrations import migrate_schema; migrate_schema()
db = SessionLocal()
db.add_all([M.User(username="boss", password_hash="x", role="admin"),
            M.User(username="gone", password_hash="x", role="worker", is_active=0)])
db.commit()

ok(SESSION_MAX_AGE >= 60 * 60 * 24 * 399, f"the cookie lasts 400 days (got {SESSION_MAX_AGE // 86400})")


def cookies_set(resp):
    return [v for k, v in resp.headers.multi_items()
            if k.lower() == "set-cookie" and v.startswith(SESSION_COOKIE_NAME + "=")]


c = TestClient(app, follow_redirects=False)
c.cookies.set(SESSION_COOKIE_NAME, make_session_cookie("boss"))
r = c.get("/admin")
renewed = cookies_set(r)
ok(r.status_code == 200, f"a signed-in admin opens /admin ({r.status_code})")
ok(len(renewed) == 1 and f"Max-Age={SESSION_MAX_AGE}" in renewed[0],
   f"the answer renews the sign-in for {SESSION_MAX_AGE // 86400} days")
ok(renewed and "HttpOnly" in renewed[0], "the renewed cookie is still HttpOnly")

r = c.get("/static/js/image_zoom.js")
ok(not cookies_set(r), "a static file does not renew it (cached for ever)")

r = c.get("/logout")
gone = cookies_set(r)
ok(r.status_code == 302 and len(gone) == 1 and ('Max-Age=0' in gone[0] or 'expires=' in gone[0].lower()),
   f"sign-out still deletes the cookie and is not undone by the renewal ({gone})")

c2 = TestClient(app, follow_redirects=False)
c2.cookies.set(SESSION_COOKIE_NAME, "not-a-real-token")
r = c2.get("/admin")
ok(not cookies_set(r) and r.status_code in (302, 303, 401), "a forged cookie is not renewed and gets no page")

c3 = TestClient(app, follow_redirects=False)
c3.cookies.set(SESSION_COOKIE_NAME, make_session_cookie("gone"))
r = c3.get("/")
ok(r.status_code in (302, 303, 401), f"a switched-off user still gets no page ({r.status_code})")

c4 = TestClient(app, follow_redirects=False)
r = c4.get("/login")
ok(not cookies_set(r), "a browser that is not signed in gets no cookie")

print("ALL PASS")
