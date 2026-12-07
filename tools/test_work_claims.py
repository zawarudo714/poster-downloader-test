"""
Behaviour test: WORK CLAIMS and the deploy's refusal (DECIDED 2026-12-07).

Two chats share this repository; `deploy_cli.py` ships every changed file,
so it must refuse files the deploying chat has not claimed. Uses a temporary
claims file and stubs git and the server: it never commits, pushes or
deploys anything. Run from the repo root:

    python tools/test_work_claims.py
"""
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import work_claims as W  # noqa: E402
import deploy_cli as D  # noqa: E402

W.STORE = Path(tempfile.mkdtemp(prefix="pd_claims_")) / "claims.json"
ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

# ── CLAIMING ──────────────────────────────────────────────────────────────
ok(W.claim("main", ["app/routes/admin.py"]) == [], "main claims a free file")
ok(W.claim("quotes", ["app/routes/admin.py"]) != [], "quotes cannot claim a file main holds")
ok(W.claim("quotes", ["app/quotes/"]) == [], "quotes claims a whole folder")
ok(W.claim("main", ["app/quotes/review.py"]) != [], "main cannot claim a file inside quotes' folder")
ok(W.claim("main", ["app/"]) != [], "main cannot claim a folder that holds quotes' claim")
ok(W.claim("main", ["app/routes/admin.py"]) == [], "claiming your own file again is fine")

# ── WHAT A DEPLOY MAY CARRY ───────────────────────────────────────────────
ok(W.problems("main", ["app/routes/admin.py", "docs/DECISIONS.md", "TO_TEST.md", "app/config.py"]) == [],
   "main may deploy its own file, shared notes and app/config.py")
p = W.problems("main", ["app/quotes/review.py"])
ok(len(p) == 1 and "held by quotes" in p[0], f"main may NOT deploy quotes' file ({p})")
p = W.problems("main", ["app/static/js/new.js"])
ok(len(p) == 1 and "claimed by no chat" in p[0], f"an unclaimed file blocks the deploy ({p})")
ok(W.problems("quotes", ["app/quotes/review.py", "app/quotes/sub/x.py"]) == [],
   "quotes may deploy files inside its folder")
ok(W.release("main") == 1 and W.holder(W.load(), "app/routes/admin.py") is None,
   "release frees main's claims")

# ── THE DEPLOY TOOL REFUSES BEFORE IT COMMITS ANYTHING ────────────────────
class Reached(Exception):
    pass


def fake_run(args, **kw):
    raise Reached(" ".join(args))  # the first command the deploy runs is preflight


D.run = fake_run
D.local_app_version = lambda repo: "99999"


def deploy(changed, *argv):
    D.changed_files = lambda: list(changed)
    sys.argv = ["deploy_cli.py", *argv]
    try:
        D.main()
    except SystemExit as e:
        return f"refused {e.code}"
    except Reached as e:
        return "reached " + str(e)
    return "?"


r = deploy(["app/static/js/new.js"], "v99999: x")
ok(r.startswith("refused"), f"an unclaimed changed file stops the deploy before preflight ({r})")
W.claim("main", ["app/static/js/new.js"])
r = deploy(["app/static/js/new.js", "docs/DECISIONS.md"], "v99999: x")
ok(r.startswith("reached") and "preflight" in r,
   f"positive control: the same file once claimed goes on to preflight ({r[:60]})")
r = deploy(["app/quotes/review.py"], "v99999: x")
ok(r.startswith("refused"), "main's deploy refuses quotes' file")
r = deploy(["app/quotes/review.py"], "v99999: x", "--chat", "quotes")
ok(r.startswith("reached"), "the same file goes through as --chat quotes")
D.local_app_version = lambda repo: "311"
r = deploy(["app/static/js/new.js"], "v311: again")
ok(r.startswith("refused"), "a version already in DEPLOY_LOG.md is refused")

print("\nALL WORK CLAIM CHECKS PASSED")
