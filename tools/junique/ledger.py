"""
The laptop's record of what went to Junique, and the fetch queue.

WHY on the laptop: the owner wants it there while the Junique tools are a
blueprint; it moves to the server only if they work out (DECIDED
2026-11-05, docs/DECISIONS.md). One JSON file, keyed by `saved_poster_id`
(the poster, which a re-approved picture keeps).

The queue rule (the owner's words, 2026-11-05): fetch 50, 48 upload; the
next fetch of 20 gives 49, 50, then the next 18 new ones. So anything
fetched or failed and not yet uploaded comes first, then new designs in the
server's order (approval order). A design counts as uploaded only after
Junique confirmed Publish (`mark_uploaded`, called by junique_upload.py).

A design that failed MAX_TRIES times stops coming back to the front, so one
picture Junique always refuses cannot block every batch; it shows as
"gave up" in the summary.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
LOCAL = HERE / "local"                      # git-ignored: ledger, Chrome profile, screenshots
LEDGER = LOCAL / "ledger.json"
MANUAL = HERE / "MANUAL_UPLOADS.csv"
DEFAULT_FOLDER = Path(os.path.expanduser("~")) / "Downloads" / "Junique uploads"
STORAGE_ROOT = Path("S:/")

# The same server and key the deploy uses (tools/deploy_cli.py).
SSH = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=20", "root@178.105.34.144"]
LIST_CMD = "cd /opt/poster && docker compose exec -T -w /app web python -m app.junique_list"

MAX_TRIES = 3
WAITING = ("fetched", "failed")              # not uploaded yet; these go first


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load(path: Path = LEDGER) -> dict:
    if path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"designs": {}, "batch": [], "next_seq": 1}


def save(led: dict, path: Path = LEDGER) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(led, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)                    # never a half-written ledger


FETCH_AGAIN = "fetch again"     # in junique_status: a hand pick Junique refused; the tool takes it


def _manual_rows(path: Path = MANUAL) -> list[dict]:
    import csv
    if not path.exists():
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("saved_poster_id")]


def manual_ids(path: Path = MANUAL) -> set[int]:
    """The designs the owner handles by hand; never uploaded by the tool."""
    return {int(r["saved_poster_id"]) for r in _manual_rows(path)
            if FETCH_AGAIN not in r.get("junique_status", "")}


def manual_wanted(path: Path = MANUAL) -> list[int]:
    """Hand picks Junique refused as "upscaled" (before v294's grain); the
    owner wants the tool to fetch their remade files first (2026-11-05)."""
    return [int(r["saved_poster_id"]) for r in _manual_rows(path)
            if FETCH_AGAIN in r.get("junique_status", "")]


def server_list() -> list[dict]:
    """The designs ready for Junique, from the server (app/junique_list.py)."""
    r = subprocess.run(SSH + [LIST_CMD], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=120)
    if r.returncode != 0:
        raise RuntimeError(f"The server list failed (exit {r.returncode}): "
                           f"{(r.stderr or r.stdout).strip()[:300]}")
    return json.loads(r.stdout)["designs"]


def pick(led: dict, ready: list[dict], n: int, skip: set[int],
         prefer: list[int] = ()) -> tuple[list[int], list[str]]:
    """Which designs the next fetch of `n` takes, in order, and any notes.
    `prefer` (the owner's own picks) go before other new designs.
    Pure: changes nothing, so the rule can be tested on its own."""
    by_id = {d["saved_poster_id"]: d for d in ready}
    notes = []
    first = []
    for key, d in sorted(led["designs"].items(), key=lambda kv: kv[1]["seq"]):
        if d["status"] not in WAITING:
            continue
        if d.get("tries", 0) >= MAX_TRIES:
            continue
        if int(key) not in by_id:
            notes.append(f"{d['title']}: not ready on the server now (re-made or no longer approved), left for later")
            continue
        first.append(int(key))
    new = [d["saved_poster_id"] for d in ready
           if str(d["saved_poster_id"]) not in led["designs"] and d["saved_poster_id"] not in skip]
    wanted = []
    for spid in prefer:
        if str(spid) in led["designs"] or spid in skip:
            continue                         # already fetched: the rule above handles it
        if spid not in by_id:
            notes.append(f"Hand pick {spid}: not ready on the server now, left for later")
            continue
        wanted.append(spid)
    new = wanted + [s for s in new if s not in wanted]
    return (first + new)[:max(0, n)], notes


def safe_name(title: str) -> str:
    return re.sub(r'[<>:"/\\|?*]', "", title).strip().rstrip(".") or "design"


def redo_list(led: dict, wanted: list[int]) -> list[int]:
    """The owner's "fetch again" picks not yet uploaded by the tool: the
    re-upload button fetches exactly these and nothing else (2026-11-26:
    five hand uploads Junique's quality check deactivated; the owner deletes
    the old designs himself and wants only these five fetched)."""
    return [s for s in wanted if led["designs"].get(str(s), {}).get("status") != "uploaded"]


def fetch(n: int, folder: Path = DEFAULT_FOLDER, *, ready: list[dict] | None = None,
          root: Path = STORAGE_ROOT, ledger_path: Path = LEDGER, emit=print,
          only: list[int] | None = None) -> dict:
    """Copy the next `n` print files into `folder` and record them.
    With `only`, take just those designs (in that order), whatever the queue
    holds; the next plain fetch still takes the queue as before."""
    if not root.exists():
        raise RuntimeError("The Storage Box (S:) is not connected. Open S: in File Explorer, "
                           "type the Storage Box password, then fetch again.")
    led = load(ledger_path)
    if ready is None:
        emit("Asking the server which designs are ready (about 10 seconds)…")
        ready = server_list()
    by_id = {d["saved_poster_id"]: d for d in ready}
    if only is not None:
        chosen, notes = [], []
        for spid in only:
            if spid in by_id:
                chosen.append(spid)
            else:
                notes.append(f"{spid}: not ready on the server now (no grain-made file yet), left out")
        chosen = chosen[:max(0, n)]
    else:
        chosen, notes = pick(led, ready, n, manual_ids(), manual_wanted())
    for note in notes:
        emit(note)

    folder.mkdir(parents=True, exist_ok=True)
    # Clear the files this tool put there for designs already uploaded.
    for d in led["designs"].values():
        f = Path(d.get("file") or "")
        if d["status"] == "uploaded" and f.parent == folder and f.exists():
            f.unlink()

    used: set[str] = set()
    batch, copied, missing = [], 0, 0
    if chosen:
        emit(f"Copying {len(chosen)} files from S: (a few seconds each)…")
    for spid in chosen:
        src_row = by_id[spid]
        key = str(spid)
        d = led["designs"].get(key)
        if d is None:
            d = led["designs"][key] = {"saved_poster_id": spid, "seq": led["next_seq"],
                                       "status": "fetched", "tries": 0}
            led["next_seq"] += 1
        remade = d.get("processed_image_id") not in (None, src_row["processed_image_id"])
        d.update(title=src_row["title"], processed_image_id=src_row["processed_image_id"],
                 storage_path=src_row["storage_path"])
        name = safe_name(d["title"])
        stem, k = name, 2
        while name.lower() in used:
            name = f"{stem} ({k})"; k += 1
        used.add(name.lower())
        src = root / src_row["storage_path"]
        dst = folder / f"{name}.jpg"
        if not src.exists():
            d.update(status="failed", error=f"file missing on S: ({src})")
            d["tries"] = d.get("tries", 0) + 1
            emit(f"MISSING  {d['title']}  ({src})")
            missing += 1
            continue
        size = src.stat().st_size
        here = not remade and dst.is_file() and dst.stat().st_size == size
        if not here:
            # Under another name until it is whole, so a fetch that dies
            # never leaves half a picture that looks ready.
            part = dst.with_name(dst.name + ".part")
            shutil.copyfile(src, part)
            if part.stat().st_size != size:
                raise RuntimeError(f"{d['title']}: the copy from S: is not whole. Press Fetch again; "
                                   "the files already here are kept.")
            os.replace(part, dst)
        d.update(file=str(dst), fetched_at=now())
        if d["status"] != "failed":
            d["status"] = "fetched"
        batch.append(spid)
        copied += 1
        # Recorded file by file: on 2026-12-09 a fetch of 30 died at the 5th
        # and the window then said "waiting 0", because only the end was saved.
        led.update(batch=batch, folder=str(folder))
        save(led, ledger_path)
        emit(f"OK       {d['title']}  ({size / 1e6:.1f} MB{', already here' if here else ''})")
    led["batch"] = batch
    led["folder"] = str(folder)
    save(led, ledger_path)
    out = {"copied": copied, "missing": missing, "folder": str(folder), **summary(led)}
    emit(f"{copied} copied, {missing} missing. Folder: {folder}")
    return out


def summary(led: dict) -> dict:
    c = {"uploaded": 0, "waiting": 0, "gave_up": 0}
    for d in led["designs"].values():
        if d["status"] == "uploaded":
            c["uploaded"] += 1
        elif d.get("tries", 0) >= MAX_TRIES:
            c["gave_up"] += 1
        else:
            c["waiting"] += 1
    return c


def batch_todo(led: dict) -> list[dict]:
    """The fetched batch, minus what is uploaded already, in order."""
    return [led["designs"][str(s)] for s in led.get("batch", [])
            if led["designs"][str(s)]["status"] != "uploaded"]


def mark_uploaded(spid: int, junique_id: str, ledger_path: Path = LEDGER,
                  shop: str | None = None) -> None:
    led = load(ledger_path)
    d = led["designs"][str(spid)]
    d.update(status="uploaded", uploaded_at=now(), junique_design_id=junique_id, error="")
    if shop:
        d["shop"] = shop
    save(led, ledger_path)


# ── shops (2026-11-26) ──────────────────────────────────────────────────────
# The owner fills one Junique shop to its cap, then the next (shops.json, in
# order). A design uploaded before shops existed has no "shop" and belongs to
# the first shop, where all of those went.
SHOPS = HERE / "shops.json"


def load_shops(path: Path = SHOPS) -> list[dict]:
    shops = json.loads(path.read_text(encoding="utf-8"))["shops"]
    ids = [s["id"] for s in shops]
    if not shops or len(set(ids)) != len(ids):
        raise RuntimeError(f"{path.name}: the shop list is empty or names a shop twice")
    return shops


def shop_counts(led: dict, shops: list[dict]) -> dict[str, int]:
    """Designs in each shop: the tool's uploads there plus its by_hand ones."""
    counts = {s["id"]: int(s.get("by_hand", 0)) for s in shops}
    for d in led["designs"].values():
        if d["status"] != "uploaded":
            continue
        shop = d.get("shop") or shops[0]["id"]
        if shop in counts:
            counts[shop] += 1
    return counts


def current_shop(led: dict, shops: list[dict], skip: set[str] = frozenset()) -> dict | None:
    """The first shop with room, or None when every shop is full. `skip`:
    shops Junique itself showed as full in this run."""
    counts = shop_counts(led, shops)
    for s in shops:
        if s["id"] not in skip and counts[s["id"]] < int(s.get("cap", 100)):
            return s
    return None


def shops_line(led: dict, shops: list[dict]) -> str:
    counts = shop_counts(led, shops)
    return " · ".join(f"{s['name']} {counts[s['id']]}/{s.get('cap', 100)}" for s in shops)


def mark_failed(spid: int, error: str, junique_id: str | None = None,
                ledger_path: Path = LEDGER) -> None:
    led = load(ledger_path)
    d = led["designs"][str(spid)]
    d["tries"] = d.get("tries", 0) + 1
    d.update(status="failed", error=error[:500], failed_at=now())
    if junique_id:
        # A draft is left on Junique; the owner deletes it (the tool never deletes).
        d.setdefault("drafts_left", []).append(junique_id)
    save(led, ledger_path)

