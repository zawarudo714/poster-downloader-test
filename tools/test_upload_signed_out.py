"""
Behaviour test: the marketplace drops the session mid-run (2026-12-08,
Inner Eye Press; also travel 2026-12-04, failures 372/665/666). The profile
page then comes back in its public form with a "Sign In" link, and the
Upload Image link is missing. The uploader must sign in again ONCE and carry
on, never for the Error Code 2404 log-out (that stops the run), never when
the page is signed in and the link is missing for another reason, and never
more than MAX_RESIGNINS times in one run.

No Chrome: the uploader's browser and its find/login are stand-ins; the
page markup is the measured header link (saved page of failed upload 741).
    python tools/test_upload_signed_out.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from worker_service import uploader as U

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

SIGNED_OUT = '<a href="/loginchoosetype.php" class="navigationMenuMainLink2020">Sign In</a>'
SIGNED_IN = '<a href="/logout.php">Sign Out</a> <a href="/profiles/innereyepress">Profile</a>'
ACTIVITY = "You have been logged out of your account. Error Code: 2404"


def make(pages, link_after_login=True, resignins=0):
    """pages: page_source before sign-in; after login() the page is signed in
    and has the link when link_after_login."""
    up = object.__new__(U.MarketplaceUploader)
    up.account = {"profile_url": "https://fineartamerica.com/profiles/x"}
    up.resignins = resignins
    st = {"signed_in": False, "logins": 0, "gets": 0}

    class D:
        @property
        def page_source(self):
            return SIGNED_IN if st["signed_in"] else pages

        def get(self, url):
            st["gets"] += 1

    up.driver = D()
    up.t = lambda key, default=1.0: 0
    up.emit = lambda *a, **k: None

    def find(key, **_kw):
        if st["signed_in"] and link_after_login:
            return "LINK"
        raise U.UploadError(f"Element '{key}' not found within 60s.")

    def login():
        st["logins"] += 1
        st["signed_in"] = True

    up.find, up.login = find, login
    return up, st


def outcome(up):
    try:
        return up._upload_link(), None
    except U.UploadError as e:
        return None, e


# ── the measured markup ──────────────────────────────────────────────────
ok(U.signed_out_page(SIGNED_OUT), "the public header's Sign In link reads as signed out")
ok(not U.signed_out_page(SIGNED_IN), "a signed-in page does not")

# ── signed out once: sign in again and carry on ─────────────────────────
up, st = make(SIGNED_OUT)
link, err = outcome(up)
ok(link == "LINK" and err is None, f"signed out: the link is found after signing in again ({err})")
ok(st["logins"] == 1 and up.resignins == 1, f"exactly one sign-in ({st['logins']}, {up.resignins})")
ok(st["gets"] == 2, f"the profile page is opened again after the sign-in ({st['gets']})")

# ── signed in, link missing for another reason: fail as before ──────────
up, st = make(SIGNED_IN)
st["signed_in"] = False
link, err = outcome(up)
ok(err is not None and st["logins"] == 0, "signed in but no link: fails, no sign-in")

# ── the 2404 activity log-out: stop the run, no sign-in ─────────────────
up, st = make(ACTIVITY)
link, err = outcome(up)
ok(err is not None and err.fatal and err.pause_minutes == U.LOGGED_OUT_PAUSE_MINUTES
   and st["logins"] == 0, "Error Code 2404: stops the run and pauses, never signs in again")

# ── the cap ──────────────────────────────────────────────────────────────
up, st = make(SIGNED_OUT, resignins=U.MAX_RESIGNINS)
link, err = outcome(up)
ok(err is not None and st["logins"] == 0, f"after {U.MAX_RESIGNINS} sign-ins in a run: fails, no more")

# ── signed in again but still no link: the item fails ───────────────────
up, st = make(SIGNED_OUT, link_after_login=False)
link, err = outcome(up)
ok(err is not None and st["logins"] == 1, "a sign-in that does not bring the link back: the item fails")

# ── it is the path upload_one takes ─────────────────────────────────────
import inspect
src = inspect.getsource(U.MarketplaceUploader.upload_one)
ok("self._upload_link()" in src and 'self.find("upload_button")' not in src,
   "upload_one opens the form through _upload_link")

print("\nALL SIGNED-OUT CHECKS PASSED")
