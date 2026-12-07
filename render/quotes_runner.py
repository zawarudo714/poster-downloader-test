"""The quote renderer's loop (`render` service; quote_engine/BUILD_PLAN.md Part 1). Runs nonstop in its capped container.

Folders (host /opt/poster/data/quotes = /data/quotes here = /app/data/quotes in the web container):
  engine/            the locked engine package (engine/, quotes/), copied by hand; never edited. Nothing renders
                     until `python -I engine/lock.py verify` passes there.
  batches/*.csv      quote batches, rendered in name order (part-01-final.csv = the 9,968 numbered quotes).
  requests/<id>.newlook   a re-render asked by the approve page (the site writes it). Done ones go to requests/done/.
  out/               the engine's one work folder for every batch (never delete out/_work/).
  ready/<id>.v<version>/  a finished quote, moved out of out/ (like export.py): <id>-white.jpg, -black.jpg,
                     -white-text.png, -black-text.png, preview-white.jpg, preview-black.jpg (1200 px), meta.json.
  ready.csv          one line per ready folder; the site's importer reads it (written last, one whole line).
  runner_status.json what the runner is doing, for the site.

Each turn: (1) re-render requests first (`newlook`); (2) else the next CHUNK not-yet-finished quotes (`render` on a
small CSV, so a request waits one chunk at most); (3) every new done.csv line: fit_size both JPGs (50,000,000 byte
limit), previews, move to ready/, then the ready.csv line. A quote that ends a chunk unfinished (technical errors) is
tried once more later (TRIES); the engine's own needs-a-look/failed lists are never shown.
"""
import csv
import datetime
import json
import os
import shutil
import subprocess
import sys
import time
import traceback
from pathlib import Path

from PIL import Image

import fit_size

Image.MAX_IMAGE_PIXELS = None
ROOT = Path(os.environ.get("QUOTES_DIR", "/data/quotes"))
ENGINE, OUT, BATCHES, REQ, READY_DIR = (ROOT / n for n in ("engine", "out", "batches", "requests", "ready"))
READY, STATE, STATUS = ROOT / "ready.csv", ROOT / "runner_state.json", ROOT / "runner_status.json"
CHUNK = 5
TRIES = 2                      # chunk attempts per quote (the engine itself retries a technical error 3 times inside one)
SCALE = os.environ.get("QUOTES_SCALE", "8")
PREVIEW_W = 1200
KINDS = ("white.jpg", "black.jpg", "white-text.png", "black-text.png")
READY_FIELDS = ["id", "number", "quote_id", "version", "finished", "folder"]
IDLE_S = 60
MAX_UNPUSHED = 200             # finished quotes holding full-size files on the server (about 6-12 GB)
MIN_FREE = 15e9                # bytes free on the server disk below which rendering waits
ONCE = os.environ.get("QUOTES_ONCE") == "1"      # tests: stop at the first idle turn


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def read_csv(p):
    if not p.exists():
        return []
    with open(p, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def load(p, default):
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save(p, data):
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    os.replace(tmp, p)


def status(state, **kw):
    s = load(STATUS, {})
    if state != "paused":
        s.pop("reason", None)
    s.update(kw, at=now(), done=len(read_csv(OUT / "done.csv")), ready=max(0, len(read_csv(READY))),
             needs_look=len(read_csv(OUT / "needs-a-look.csv")), failed=len(read_csv(OUT / "failed.csv")),
             state=state)
    save(STATUS, s)
    print(f"{s['at']} {state} {kw if kw else ''}", flush=True)


def engine(*args):
    """One engine command, in the engine folder, its output into our log. Returns the exit code."""
    cmd = [sys.executable, "-I", "engine/server.py", *args, "--workers", "1", "--scale", SCALE]
    print(now(), "engine:", " ".join(cmd[2:])[:300], flush=True)
    return subprocess.run(cmd, cwd=ENGINE).returncode


def lock_ok():
    return subprocess.run([sys.executable, "-I", "engine/lock.py", "verify"], cwd=ENGINE).returncode == 0


_ids_cache = {}


def batch_rows(path):
    """{poster id: raw row}, header — exactly as the engine makes ids (its own function, imported, not copied)."""
    key = (str(path), path.stat().st_mtime)
    if key not in _ids_cache:
        if str(ENGINE / "engine") not in sys.path:
            sys.path.insert(0, str(ENGINE / "engine"))
        import server as eng                                  # the locked engine's own reader
        _ids_cache[key] = eng.raw_rows_by_id(str(path))
    return _ids_cache[key]


def ledger():
    """The engine's fixed numbers, keyed on quote_id: number + title (export.py names the shop folder from it)."""
    return {r["quote_id"]: r for r in read_csv(ENGINE / "quotes" / "numbers.csv")}


def batches():
    return sorted(BATCHES.glob("*.csv"))


def write_chunk(rows, hdr, name):
    p = ROOT / "_chunk" / name
    p.parent.mkdir(exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=hdr)
        w.writeheader()
        w.writerows(rows)
    return p


def previews(src_jpg, dest):
    with Image.open(src_jpg) as im:
        im.draft("RGB", (PREVIEW_W, PREVIEW_W * im.height // im.width))   # decodes at 1/2..1/8: little memory
        im = im.convert("RGB")
        im.thumbnail((PREVIEW_W, 10 ** 6))
        im.save(dest, "JPEG", quality=85, optimize=True)


def harvest(state):
    """Every done.csv line not handled yet → fit, previews, move to ready/, ready.csv line (last)."""
    seen = set(state.setdefault("seen", []))
    manifest = read_csv(OUT / "manifest.csv")
    descs = read_csv(OUT / "descriptions.csv")
    for d in read_csv(OUT / "done.csv"):
        key = f"{d['id']}|{d['version']}"
        if key in seen:
            continue
        pid = d["id"]
        files = {k: OUT / f"{pid}-{k}" for k in KINDS}
        folder = READY_DIR / f"{pid}.v{d['version']}"
        if not all(p.exists() for p in files.values()):
            if folder.exists():                               # moved before a restart; only the line is missing
                pass
            else:
                print(now(), "done line without files, skipped:", key, flush=True)
                seen.add(key)
                continue
        else:
            for k in ("white.jpg", "black.jpg"):
                print(now(), fit_size.fit(files[k]), flush=True)
            tmp = READY_DIR / f".{pid}.v{d['version']}.tmp"
            shutil.rmtree(tmp, ignore_errors=True)
            tmp.mkdir(parents=True)
            for c in ("white", "black"):
                previews(files[f"{c}.jpg"], tmp / f"preview-{c}.jpg")
            row = next((r for b in batches() for i, r in batch_rows(b)[0].items() if i == pid), {})
            meta = {"done": d,
                    "ledger": ledger().get(d.get("quote_id", ""), {}),     # number + folder title (export.py's)
                    "row": row,                                            # the batch row: faa_title, quote, author

                    "manifest": {r["colourway"]: r for r in manifest if r["id"] == pid},
                    "descriptions": {r["colourway"]: r for r in descs if r["id"] == pid}}
            (tmp / "meta.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
            for k, p in files.items():
                shutil.move(str(p), str(tmp / p.name))
            shutil.rmtree(folder, ignore_errors=True)
            os.replace(tmp, folder)
        new = not READY.exists()
        with open(READY, "a", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=READY_FIELDS)
            if new:
                w.writeheader()
            w.writerow({**{k: d.get(k, "") for k in READY_FIELDS[:5]}, "folder": folder.name})
        seen.add(key)
        state["seen"] = sorted(seen)
        save(STATE, state)


def do_requests(state):
    """Re-render requests from the approve page. Returns True if one was handled."""
    reqs = sorted(REQ.glob("*.newlook")) if REQ.exists() else []
    if not reqs:
        return False
    req = reqs[0]
    pid = req.read_text(encoding="utf-8").strip() or req.stem
    home = next((b for b in batches() if pid in batch_rows(b)[0]), None)
    dest = REQ / ("done" if home else "bad")
    dest.mkdir(exist_ok=True)
    if home:
        status("re-rendering", current=pid)
        rows, hdr = batch_rows(home)
        rc = engine("newlook", str(write_chunk([rows[pid]], hdr, "newlook.csv")), str(OUT), pid)
        print(now(), f"newlook {pid} exit {rc}", flush=True)
    else:
        print(now(), f"request for unknown id {pid}: moved to requests/bad", flush=True)
    os.replace(req, dest / f"{req.stem}.{datetime.datetime.now():%Y%m%d-%H%M%S}.newlook")
    harvest(state)
    return True


def held_back():
    """Why new rendering must wait, or "" to go on. Full-size files stay on this shared server until the site's
    importer has pushed them to the Storage Box (then it deletes them); if the importer is down, rendering on would
    fill the disk (~30-60 MB a quote). Re-render requests are never held: they are few and the owner waits on them."""
    waiting = sum(1 for f in READY_DIR.iterdir() if f.is_dir() and any(f.glob("*-white.jpg")))
    if waiting >= MAX_UNPUSHED:
        return f"{waiting} finished quotes still wait for the site to push them to the Storage Box"
    free = shutil.disk_usage(ROOT).free
    if free < MIN_FREE:
        return f"only {free / 1e9:.1f} GB free on the server disk"
    return ""


def do_chunk(state):
    """The next CHUNK quotes nobody finished or set aside. Returns True if it rendered something."""
    why = held_back()
    if why:
        status("paused", reason=why)
        return False
    finished = {r["id"] for n in ("done.csv", "needs-a-look.csv", "failed.csv") for r in read_csv(OUT / n)}
    tried = state.setdefault("tried", {})
    for b in batches():
        rows, hdr = batch_rows(b)
        todo = [i for i in rows if i not in finished and tried.get(i, 0) < TRIES][:CHUNK]
        if not todo:
            continue
        for i in todo:
            tried[i] = tried.get(i, 0) + 1
        save(STATE, state)
        status("rendering", batch=b.name, current=todo)
        rc = engine("render", str(write_chunk([rows[i] for i in todo], hdr, "chunk.csv")), str(OUT))
        print(now(), f"chunk exit {rc}", flush=True)
        harvest(state)
        return True
    return False


def main():
    for d in (OUT, BATCHES, REQ, READY_DIR):
        d.mkdir(parents=True, exist_ok=True)
    while not (ENGINE / "engine" / "lock.py").exists() or not lock_ok():
        status("waiting-for-engine", note="copy the locked engine to data/quotes/engine; lock.py verify must pass")
        time.sleep(600)
    state = load(STATE, {})
    while True:
        try:
            harvest(state)                                    # finishes anything a restart cut off
            if not (do_requests(state) or do_chunk(state)):
                if not held_back():                       # else do_chunk already said "paused" and why
                    status("idle", current=None)
                if ONCE:
                    return
                time.sleep(IDLE_S)
        except Exception:                                     # report, wait, go on: one bad quote never stops the queue
            status("error", last_error=traceback.format_exc()[-1500:])
            time.sleep(IDLE_S)


if __name__ == "__main__":
    main()
