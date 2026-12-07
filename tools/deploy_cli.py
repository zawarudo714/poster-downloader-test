"""
Deploy from the command line — the same steps and checks as deploy_gui.py.

WHY: from 2026-11-05 the AI session does every deploy (DECIDED by the
owner, docs/DECISIONS.md). The window needs a person at it; this does not.
It signs in with this computer's SSH key, so no password is typed or stored.

It never records a deploy it has not proved: the server's commit must match
the one pushed AND /healthz must report the APP_VERSION in app/config.py.
Only then are DEPLOY_LOG.md and PENDING_DEPLOY.md written, through the very
function the window uses (deploy_gui.record_deploy).

    python tools/deploy_cli.py "v294: what changed" [--chat quotes]

Refuses when a changed file is not claimed by the deploying chat
(tools/work_claims.py) or when APP_VERSION is already in DEPLOY_LOG.md.

Production only (origin -> 178.105.34.144). Stops at the first failure.
"""
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
sys.path.insert(0, str(HERE))

from deploy_gui import (DEFAULT_SERVER_CMDS, DISK_WARN_PCT,  # noqa: E402
                        SERVER_FREE_MARKER, SERVER_HEALTH_MARKER,
                        SERVER_SHA_MARKER, VERIFY_CMDS, local_app_version,
                        record_deploy, version_from_healthz)

HOST = "178.105.34.144"
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", f"root@{HOST}"]
REMOTE, BRANCH = "origin", "main"
TRAILER = "\n\nCo-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"


def emit(text, tag=""):
    print(("!! " if tag == "err" else "") + text, flush=True)


def run(args, **kw):
    emit("$ " + " ".join(args))
    r = subprocess.run(args, cwd=REPO, text=True, encoding="utf-8",
                       errors="replace", capture_output=True, **kw)
    out = (r.stdout or "") + (r.stderr or "")
    if out.strip():
        print(out.rstrip(), flush=True)
    return r.returncode, out


def changed_files():
    """Every path `git add -A` would ship: modified, new and deleted."""
    out = subprocess.run(["git", "status", "--porcelain", "-uall"], cwd=REPO,
                         capture_output=True, text=True, encoding="utf-8").stdout
    paths = []
    for line in out.splitlines():
        path = line[3:]
        if " -> " in path:
            path = path.split(" -> ", 1)[1]
        paths.append(path.strip().strip('"'))
    return paths


def fail(why):
    emit(why, "err")
    emit("NOT deployed and NOT recorded.", "err")
    sys.exit(1)


def main():
    # A Windows console or a redirect defaults to cp1252, which cannot print
    # the server's output and stopped the first run before it did anything.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = sys.argv[1:]
    chat = "main"
    if "--chat" in args:
        at = args.index("--chat")
        if at + 1 >= len(args):
            fail("--chat needs a name, for example --chat quotes")
        chat = args[at + 1]
        del args[at:at + 2]
    if not args or not args[0].strip():
        fail('Give a commit message: python tools/deploy_cli.py "vNNN: what changed" [--chat quotes]')
    message = args[0].strip()
    version = local_app_version(REPO)

    # Two chats share this repository and `git add -A` below ships every
    # changed file, so a deploy may only carry files the deploying chat has
    # claimed (tools/work_claims.py, DECIDED 2026-12-07).
    import work_claims
    changed = changed_files()
    emit(f"Deploying as chat '{chat}'. Changed files ({len(changed)}):")
    for path in changed:
        emit("   " + path)
    blocked = work_claims.problems(chat, changed)
    if blocked:
        fail("these changed files are not this chat's to deploy:\n   "
             + "\n   ".join(blocked)
             + f"\nClaim your own with: python tools/work_claims.py claim {chat} <path>."
             " A file another chat holds waits for that chat's deploy.")
    log = (HERE / "DEPLOY_LOG.md").read_text(encoding="utf-8")
    if version and f"· v{version} ·" in log:
        fail(f"v{version} is already in DEPLOY_LOG.md: bump APP_VERSION in app/config.py "
             "(the other chat may have deployed it).")

    code, _ = run([sys.executable, "tools/preflight.py"])
    if code != 0:
        fail("preflight failed")

    run(["git", "add", "-A"])
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=REPO).returncode != 0
    if staged:
        code, _ = run(["git", "commit", "-m", message + TRAILER])
        if code != 0:
            fail("commit failed")
    code, _ = run(["git", "push", REMOTE, BRANCH])
    if code != 0:
        fail("push failed")
    pushed = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO,
                            capture_output=True, text=True).stdout.strip()

    sha = health = used = ""
    for command in (DEFAULT_SERVER_CMDS, VERIFY_CMDS):
        code, out = run(SSH + [f"export TERM=dumb GIT_PAGER=cat; {command}"], timeout=900)
        for line in out.splitlines():
            if SERVER_SHA_MARKER in line:
                sha = line.split(SERVER_SHA_MARKER, 1)[1].strip()
            elif SERVER_HEALTH_MARKER in line:
                health = line.split(SERVER_HEALTH_MARKER, 1)[1].strip()
            elif SERVER_FREE_MARKER in line:
                used = line.split(SERVER_FREE_MARKER, 1)[1].strip()
        if code != 0:
            fail(f"server command failed (exit {code})")

    if used.isdigit() and int(used) >= DISK_WARN_PCT:
        emit(f"WARNING: the server disk is {used}% full.", "err")
    live = version_from_healthz(health)
    if not live:
        fail(f"the site reported no version: {health[:120]!r}")
    if version and live != version:
        fail(f"pushed v{version} but the site serves v{live}")
    if not (sha and (sha.startswith(pushed[:8]) or pushed.startswith(sha[:8]))):
        fail(f"pushed {pushed[:8]} but the server runs {sha[:8] or '?'}")

    emit(f"Live: v{live} at {sha[:8]} — matches what was pushed.")
    record_deploy(HOST, sha, version, message, emit)
    emit(f"Released {work_claims.release(chat)} claim(s) of chat '{chat}'.")
    speed_sweep()


def speed_sweep():
    """
    Time every page on a copy of the live data, after every deploy.

    Pages slow down as the data grows, which tests on tiny databases never
    see: Peek worker took 3.5 s and Review 2.65 s before anyone noticed
    (2026-12-01). Reported, never a failure: the deploy is already live, and
    the session that deployed must say what was slow.
    """
    code, out = run(SSH + ["cd /opt/poster && docker compose exec -T web "
                           "python tools/speed_sweep.py"], timeout=900)
    slow = [l for l in out.splitlines() if l.startswith("SPEED_SLOW")]
    if code != 0 or not any(l.startswith("SPEED_SUMMARY") for l in out.splitlines()):
        emit("SPEED: the sweep did not finish, so page speed is NOT checked.", "err")
    elif slow:
        emit(f"SPEED: {len(slow)} page(s) took a second or more on the live data. "
             "Fix them or say why not:", "err")
        for line in slow:
            emit("  " + line, "err")


if __name__ == "__main__":
    main()
