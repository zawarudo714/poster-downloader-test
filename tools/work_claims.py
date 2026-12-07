"""
Work claims: which chat is changing which site file (DECIDED 2026-12-07).

WHY: two Claude chats now change this one repository, the travel chat
("main") and the quote-poster chat ("quotes"). `deploy_cli.py` commits
EVERY changed file (`git add -A`), so one chat's deploy would ship the
other chat's half-finished edit. A written rule ("ask the other chat
first") would be missed; this makes the deploy refuse instead.

    python tools/work_claims.py claim   <chat> <path> [<path> ...]
    python tools/work_claims.py release <chat> [<path> ...]    (no path = all of that chat's)
    python tools/work_claims.py show

Claim a file BEFORE editing it. A path ending in "/" claims a whole folder.
A file another chat holds cannot be claimed; ask that chat (or the owner)
to release it. Deploying checks every changed file:
  - Markdown files (*.md) are shared notes: anyone may deploy them;
  - `app/config.py` is shared (both chats bump APP_VERSION);
  - every other changed file must be claimed by the chat that deploys.
A successful deploy releases all the deploying chat's claims.

The claims live in `tools/.work_claims.json`, which git ignores.
"""
import json
import sys
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
STORE = REPO / "tools" / ".work_claims.json"
SHARED = {"app/config.py"}


def norm(path: str) -> str:
    p = Path(path)
    if p.is_absolute():
        try:
            p = p.resolve().relative_to(REPO)
        except ValueError:
            pass
    text = p.as_posix()
    if path.endswith(("/", "\\")) and not text.endswith("/"):
        text += "/"
    return text[2:] if text.startswith("./") else text


def load() -> dict:
    try:
        return json.loads(STORE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save(claims: dict) -> None:
    STORE.write_text(json.dumps(claims, indent=1, sort_keys=True), encoding="utf-8")


def holder(claims: dict, path: str):
    """The chat holding this path (directly or through a folder claim), or None."""
    if path in claims:
        return claims[path]["chat"]
    for claimed, row in claims.items():
        if claimed.endswith("/") and path.startswith(claimed):
            return row["chat"]
    return None


def is_shared(path: str) -> bool:
    return path.lower().endswith(".md") or path in SHARED


def claim(chat: str, paths) -> list:
    claims, refused = load(), []
    for raw in paths:
        path = norm(raw)
        owner = holder(claims, path)
        clash = [c for c, row in claims.items()
                 if path.endswith("/") and c.startswith(path) and row["chat"] != chat]
        if (owner and owner != chat) or clash:
            refused.append(f"{path} is held by {owner or claims[clash[0]]['chat']}")
            continue
        claims[path] = {"chat": chat, "since": datetime.now().isoformat(timespec="minutes")}
    save(claims)
    return refused


def release(chat: str, paths=None) -> int:
    claims = load()
    wanted = {norm(p) for p in paths} if paths else None
    gone = [c for c, row in claims.items()
            if row["chat"] == chat and (wanted is None or c in wanted)]
    for c in gone:
        del claims[c]
    save(claims)
    return len(gone)


def problems(chat: str, changed) -> list:
    """Why `chat` may not deploy these changed files ([] = it may)."""
    claims, out = load(), []
    for raw in changed:
        path = norm(raw)
        if is_shared(path):
            continue
        owner = holder(claims, path)
        if owner is None:
            out.append(f"{path}: claimed by no chat")
        elif owner != chat:
            out.append(f"{path}: held by {owner}")
    return out


def main(argv) -> int:
    if not argv or argv[0] not in {"claim", "release", "show"}:
        print(__doc__)
        return 2
    cmd = argv[0]
    if cmd == "show":
        claims = load()
        for path, row in sorted(claims.items(), key=lambda kv: (kv[1]["chat"], kv[0])):
            print(f"{row['chat']:<10} {path}  (since {row['since']})")
        if not claims:
            print("no claims")
        return 0
    if len(argv) < 2:
        print(f"usage: work_claims.py {cmd} <chat> [<path> ...]")
        return 2
    chat, paths = argv[1], argv[2:]
    if cmd == "claim":
        if not paths:
            print("give at least one path")
            return 2
        refused = claim(chat, paths)
        for r in refused:
            print("REFUSED: " + r)
        print(f"{chat} now holds {len(paths) - len(refused)} new claim(s)")
        return 1 if refused else 0
    print(f"released {release(chat, paths or None)} claim(s) of {chat}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
