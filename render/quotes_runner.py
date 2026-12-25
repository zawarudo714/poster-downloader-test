"""The quote renderer's loop (`render` service; quote_engine/BUILD_PLAN.md Part 1). Runs nonstop in its capped container.

Folders (host /opt/poster/data/quotes = /data/quotes here = /app/data/quotes in the web container):
  engine/            the locked engine package (engine/, quotes/), copied by hand; never edited. Nothing renders
                     until `python -I engine/lock.py verify` passes there.
  batches/           copies of the package's quotes/parts/part-NN-final.csv, made by the runner (never by hand);
                     rendered in name order. A new part in a new package renders by itself.
  takedown.csv       quotes the package took out of the catalogue (quote_id, number, why): the site drops them.
  listing.csv        title + description + brand_line of every finished poster, rewritten once per package.
  requests/<id>.newlook   a re-render asked by the approve page (the site writes it). Done ones go to requests/done/.
  requests/bulk/<id>.newlook  a re-render the site queued itself (2026-12-12: every poster with a highlighted key
                     word not yet on the shop). Taken after the owner's own requests, most popular quote first (the
                     batches' order), and held like new rendering when the disk is short. Done ones: requests/bulk-done/.
                     bulk-colour/, bulk-red/, bulk-signature/ and bulk-firstline/ are the same for other reasons (BULKS).
  avoid.json         {poster id: {"tokens": [...], "previous": [...]}}: what the owner never wants again on that
                     quote (site writes it, 2026-12-08). Passed to the engine as the quotes CSV's `avoid` column on
                     every render and newlook of that quote: the column is the engine's only memory of it.
  avoid_menu.json    `engine/avoid.py menu` (every avoidable part, plain names), written once per package: the
                     approve page's tick menu.
  rerender_failed.csv  a newlook that gave no new version (id, at, why): the site brings the old poster back.
  out/               the engine's one work folder for every batch (never delete out/_work/).
  ready/<id>.v<version>/  a finished quote, moved out of out/ (like export.py): <id>-white.jpg, -black.jpg,
                     -white-text.png, -black-text.png, preview-white.jpg, preview-black.jpg (1200 px), meta.json.
  ready.csv          one line per ready folder; the site's importer reads it (written last, one whole line).
  runner_status.json what the runner is doing, for the site.

Each turn: (1) re-render requests first (`newlook`); (2) else the next CHUNK not-yet-finished quotes (`render` on a
small CSV, so a request waits one chunk at most); (3) every new done.csv line: fit_size both JPGs (50,000,000 byte
limit), previews, move to ready/, then the ready.csv line. A quote that ends a chunk unfinished (technical errors) is
tried once more later (TRIES), then given up and named in runner_status.json (`given_up`); the engine's own
needs-a-look/failed lists are never shown. An engine run that prints nothing for STALL_S is stopped (2026-12-10).
"""
import csv
import datetime
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

from PIL import Image

import fit_size

Image.MAX_IMAGE_PIXELS = None
ROOT = Path(os.environ.get("QUOTES_DIR", "/data/quotes"))
ENGINE, OUT, BATCHES, REQ, READY_DIR = (ROOT / n for n in ("engine", "out", "batches", "requests", "ready"))
READY, STATE, STATUS = ROOT / "ready.csv", ROOT / "runner_state.json", ROOT / "runner_status.json"
TAKEDOWN, LISTING = ROOT / "takedown.csv", ROOT / "listing.csv"
AVOID, MENU, NOLOOK = ROOT / "avoid.json", ROOT / "avoid_menu.json", ROOT / "rerender_failed.csv"
NOLOOK_FIELDS = ["id", "at", "why"]
CHUNK = 5
TRIES = 2                      # chunk attempts per quote (the engine itself retries a technical error 3 times inside one)
SCALE = os.environ.get("QUOTES_SCALE", "8")
PREVIEW_W = 1200
KINDS = ("white.jpg", "black.jpg", "white-text.png", "black-text.png")
READY_FIELDS = ["id", "number", "quote_id", "version", "finished", "folder"]
IDLE_S = 60
STALL_S = 15 * 60              # an engine run silent this long is stuck. MEASURED 2026-12-10 over 123 runs: the longest
                               # silence of a healthy run was 164 s
STALLED = -99                  # engine()'s exit code for a run it stopped
MAX_UNPUSHED = 200             # finished quotes holding full-size files on the server (about 6-12 GB)
MIN_FREE = 15e9                # bytes free on the server disk below which rendering waits
ONCE = os.environ.get("QUOTES_ONCE") == "1"      # tests: stop at the first idle turn
BULK, BULK_DONE = REQ / "bulk", REQ / "bulk-done"
# The site's own re-renders, one folder per reason (app/quotes.RETIRE): what `why` says -> (requests, done).
BULKS = {"plain": (BULK, BULK_DONE), "colour": (REQ / "bulk-colour", REQ / "bulk-colour-done"),
         "red": (REQ / "bulk-red", REQ / "bulk-red-done"),
         "signature": (REQ / "bulk-signature", REQ / "bulk-signature-done"),
         "firstline": (REQ / "bulk-firstline", REQ / "bulk-firstline-done")}
# Avoided on EVERY quote, on top of its own list (owner 2026-12-12, quote_engine/DECISIONS.md): no key word or phrase
# is ever set apart. The owner re-rendered mostly because the labeller's key word "doesn't sound right".
# Plum and green (owner 2026-12-16: "i dont like the pink color ... remove it, together with the green color").
# The 2026-12-16 engine itself never draws the pale red or the two old scripts (Yesteryear, Norican), so ink:red and
# group:script (here for a few hours that day) are out: group:script would now forbid every author's signature.
# lx:open (owner 2026-12-17: "remove this type where the first line is a different font"): a long quote's first line
# in the display face.
ALWAYS_AVOID = ("group:highlight", "ink:plum", "ink:green", "lx:open")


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
    if state != "re-rendering":
        s.pop("why", None)                # "yours" / "plain": only true while re-rendering
    s.pop("given_up", None)
    s.update(kw, at=now(), done=len(read_csv(OUT / "done.csv")), ready=max(0, len(read_csv(READY))),
             needs_look=len(read_csv(OUT / "needs-a-look.csv")), failed=len(read_csv(OUT / "failed.csv")),
             state=state)
    if state != "waiting-for-engine":
        try:
            every = {i: r for b in batches() for i, r in batch_rows(b)[0].items()}
            ids = set(every)
            s["total"] = len(ids)
            # quotes, not done lines: a re-render adds a line, and a quote that left the catalogue no longer counts
            made, drawn = {r["id"] for r in read_csv(OUT / "done.csv")}, drawn_quotes()
            s["done"] = sum(1 for i, r in every.items() if i in made or r.get("quote_id") in drawn)
            s["given_up"] = sorted(i for i, n in load(STATE, {}).get("runs", {}).items()
                                   if n >= TRIES and i in ids - finished_ids()
                                   and every[i].get("quote_id") not in drawn)
        except Exception:                                     # a count must never stop the loop
            pass
    save(STATUS, s)
    print(f"{s['at']} {state} {kw if kw else ''}", flush=True)


def finished_ids():
    return {r["id"] for n in ("done.csv", "needs-a-look.csv", "failed.csv") for r in read_csv(OUT / n)}


def drawn_quotes():
    """quote_ids with a finished poster. A package that fixes a quote's text can give it a new poster id; asked by id
    alone, the quote looked unfinished and was drawn again, and the site then ignored the picture, because it already
    has that quote number (2026-12-25: Tolstoy 396, on the shop)."""
    return {r["quote_id"] for r in read_csv(OUT / "done.csv") if r.get("quote_id")}


def kill_tree(pid):
    """Stop a process and everything under it. By parent, not by process group: Playwright starts each browser in a
    group of its own, so killing the engine's group would leave the browsers holding the container's 2 GB."""
    if os.name == "nt":                                       # tests on the owner's machine
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)
        return
    kids = {}
    for p in Path("/proc").iterdir():
        if p.name.isdigit():
            try:
                ppid = int((p / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue                                      # it ended while we looked
            kids.setdefault(ppid, []).append(int(p.name))
    tree = [pid]
    for p in tree:                                            # grows as it goes: children, then theirs
        tree += kids.get(p, [])
    for p in tree:
        try:
            os.kill(p, signal.SIGKILL)
        except ProcessLookupError:
            pass


def engine(*args):
    """One engine command, in the engine folder, its output into our log. Returns the exit code, or STALLED for a run
    that went silent and was stopped. When the container's memory cap kills one of the engine's browsers, the engine
    usually recovers, but on 2026-12-09 it waited for the dead one for 12 hours and nothing rendered."""
    cmd = [sys.executable, "-I", "engine/server.py", *args, "--workers", "1", "--scale", SCALE]
    print(now(), "engine:", " ".join(cmd[2:])[:300], flush=True)
    return run_watched(cmd, ENGINE)


def run_watched(cmd, cwd):
    p = subprocess.Popen(cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         encoding="utf-8", errors="replace")
    heard = [time.monotonic()]

    def relay():
        for line in p.stdout:
            heard[0] = time.monotonic()
            print(line, end="", flush=True)

    reader = threading.Thread(target=relay, daemon=True)
    reader.start()
    while True:
        try:
            rc = p.wait(timeout=min(5, STALL_S))
            break
        except subprocess.TimeoutExpired:
            quiet = time.monotonic() - heard[0]
            if quiet >= STALL_S:
                print(now(), f"engine silent for {quiet / 60:.0f} min: stopped, its unfinished quotes are tried again",
                      flush=True)
                kill_tree(p.pid)
                p.wait()
                rc = STALLED
                break
    reader.join(timeout=10)                                   # the last lines; never wait on a pipe a stray child holds
    return rc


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
    """The engine package's batches (quotes/parts/part-NN-final.csv, all locked), copied to batches/ when new or
    changed: a new package or a new part renders with no hand copy, and the engine's id reader writes its temp file
    beside the copy, never inside the locked folder. Rendered in name order."""
    for src in sorted((ENGINE / "quotes" / "parts").glob("part-*-final.csv")):
        dst = BATCHES / src.name
        if not dst.exists() or dst.read_bytes() != src.read_bytes():
            shutil.copyfile(src, dst)
            print(now(), f"batch {src.name} copied from the engine package", flush=True)
    return sorted(BATCHES.glob("part-*-final.csv"))


def all_batches_csv():
    """One CSV holding every batch (the engine's describe.py and newlook take one quotes file)."""
    bs = batches()
    if len(bs) == 1:
        return bs[0]
    rows, hdr = [], []
    for b in bs:
        for r in read_csv(b):
            hdr += [k for k in r if k not in hdr]
            rows.append(r)
    return write_chunk(rows, hdr, "all-batches.csv")


def package_key():
    return hashlib.sha256((ENGINE / "engine" / "LOCK.sha256").read_bytes()).hexdigest()[:16]


def apply_package(state):
    """Once per engine package (its LOCK changes), what the package's HANDOFF.md asks of finished quotes:
    - descriptions rebuilt for everything finished (`describe.py`, no re-render);
    - `quotes/handoff-changes.csv`: "re-render (both colourways)" for a finished quote → a newlook request (the
      credit printed on it changed); "take down" → a row in takedown.csv, which the site applies (never upload,
      or take the listing down). A row is applied once (state "applied"), so a later package repeats nothing;
    - listing.csv: title and description of every finished poster, which the site copies onto its posters (a
      package can change shop titles, e.g. 2026-12-08: 1,234 titles got the author's full name)."""
    key = package_key()
    if state.get("package") == key:
        return
    status("applying-package", package=key)
    rc = subprocess.run([sys.executable, "-I", "engine/describe.py", str(all_batches_csv()), str(OUT)],
                        cwd=ENGINE).returncode
    if rc:
        raise RuntimeError(f"engine/describe.py stopped with exit {rc}")
    latest = {d["quote_id"]: d["id"] for d in read_csv(OUT / "done.csv")}
    numbers = ledger()
    applied = set(state.get("applied", []))
    take = {r["quote_id"]: r for r in read_csv(TAKEDOWN)}
    for r in read_csv(ENGINE / "quotes" / "handoff-changes.csv"):
        k = f"{r['quote_id']}|{r['action']}|{r['after']}"
        if k in applied:
            continue
        if r["action"].startswith("re-render") and r["quote_id"] in latest:
            pid = latest[r["quote_id"]]
            REQ.mkdir(exist_ok=True)
            (REQ / f"{pid}.newlook").write_text(pid, encoding="utf-8")
            print(now(), f"package: re-render {pid} ({r['why']})", flush=True)
        elif r["action"] == "take down":
            take[r["quote_id"]] = {"quote_id": r["quote_id"],
                                   "number": r["number"] or numbers.get(r["quote_id"], {}).get("number", ""),
                                   "why": r["why"], "package": key}
        applied.add(k)
    write_rows(TAKEDOWN, list(take.values()), ["quote_id", "number", "why", "package"])
    write_listing(latest)
    write_menu()
    state.update(package=key, applied=sorted(applied))
    save(STATE, state)


def write_menu():
    """avoid_menu.json from the package's own `avoid.py menu` (HANDOFF.md: build the menu from it, never a copy, so
    new parts show up by themselves). A package without avoid.py has no menu; that never stops the loop."""
    if not (ENGINE / "engine" / "avoid.py").exists():
        return
    r = subprocess.run([sys.executable, "-I", "engine/avoid.py", "menu"], cwd=ENGINE, capture_output=True,
                       text=True, encoding="utf-8")
    try:
        menu = json.loads(r.stdout)
    except ValueError:
        print(now(), f"avoid.py menu gave no JSON (exit {r.returncode}): {r.stderr[-300:]}", flush=True)
        return
    save(MENU, menu)


def with_avoid(ids, rows, hdr):
    """The rows of `ids` for the engine's CSV, each with the owner's avoid list for that quote (avoid.json) and
    ALWAYS_AVOID added to any the batch row already has. Returns (rows, header)."""
    store = load(AVOID, {})
    out, any_avoid = [], False
    for i in ids:
        r = dict(rows[i])
        toks = [t.strip() for t in str(r.get("avoid") or "").replace(",", ";").split(";") if t.strip()]
        toks += [t for t in (store.get(i) or {}).get("tokens") or [] if t not in toks]
        toks += [t for t in ALWAYS_AVOID if t not in toks]
        if toks:
            r["avoid"] = "; ".join(t.strip() for t in toks)
            any_avoid = True
        out.append(r)
    return out, (hdr + ["avoid"] if any_avoid and "avoid" not in hdr else hdr)


def latest_version(pid):
    return max((int(d.get("version") or 1) for d in read_csv(OUT / "done.csv") if d["id"] == pid), default=0)


def why_no_version(pid, rc):
    """Why a newlook left no new version: the engine's own lists, newest file first."""
    for n in ("failed.csv", "needs-a-look.csv", "errors.csv"):
        for r in read_csv(OUT / n):
            if r.get("id") == pid:
                return f"{n[:-4]}: {r.get('why') or r.get('warn') or 'no reason given'}"
    if rc == STALLED:
        return f"the engine got stuck and was stopped after {STALL_S // 60} silent minutes"
    return f"the engine stopped with exit {rc}" if rc else "the engine gave no new version"


def write_rows(p, rows, fields):
    tmp = p.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, p)


def write_listing(latest):
    """listing.csv: number, quote_id, id, colourway, title (faa_title), description, brand_line — every finished
    quote still in the catalogue. The site applies it when the file changes."""
    titles = {r.get("quote_id", ""): r.get("faa_title", "") for b in batches() for r in batch_rows(b)[0].values()}
    descs = {(r["id"], r["colourway"]): r for r in read_csv(OUT / "descriptions.csv")}
    numbers = ledger()
    rows = []
    for qid, pid in latest.items():
        if qid not in titles:                                 # left the catalogue
            continue
        for c in ("white", "black"):
            d = descs.get((pid, c), {})
            rows.append({"number": numbers.get(qid, {}).get("number", ""), "quote_id": qid, "id": pid,
                         "colourway": c, "title": titles[qid], "description": d.get("description", ""),
                         "brand_line": d.get("brand_line", "")})
    write_rows(LISTING, rows, ["number", "quote_id", "id", "colourway", "title", "description", "brand_line"])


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


def popularity():
    """{poster id: place}: the batches' own order, which is the catalogue's popularity order (part-01 first)."""
    order = {}
    for b in batches():
        for i in batch_rows(b)[0]:
            order.setdefault(i, len(order))
    return order


def next_request():
    """(request file, where it goes when done, why), or three Nones. The owner's own first: he waits on those. Then the
    site's bulk ones, most popular quote first, and only while new rendering would not be held (disk, unpushed files)."""
    own = sorted(REQ.glob("*.newlook")) if REQ.exists() else []
    if own:
        return own[0], REQ / "done", "yours"
    bulk = [(p, done, why) for why, (folder, done) in BULKS.items() if folder.exists() for p in folder.glob("*.newlook")]
    if not bulk or held_back():
        return None, None, None
    order = popularity()
    return min(bulk, key=lambda x: (order.get(x[0].stem, len(order)), x[0].name))


def do_requests(state):
    """One re-render request (next_request). Returns True if one was handled."""
    req, done_dir, reason = next_request()
    if req is None:
        return False
    pid = req.read_text(encoding="utf-8").strip() or req.stem
    home = next((b for b in batches() if pid in batch_rows(b)[0]), None)
    dest = done_dir if home else REQ / "bad"
    dest.mkdir(parents=True, exist_ok=True)
    if home:
        # yours = the owner sent it back; plain = the site's bulk re-render without a highlighted key word
        # (2026-12-12); colour = the one without plum or green, red = without the light red, signature = without the two old script fonts (2026-12-16)
        status("re-rendering", current=pid, why=reason)
        rows, hdr = batch_rows(home)
        before = latest_version(pid)
        rc = engine("newlook", str(write_chunk(*with_avoid([pid], rows, hdr), "newlook.csv")), str(OUT), pid)
        print(now(), f"newlook {pid} exit {rc}", flush=True)
        if latest_version(pid) <= before:
            # No new version (no look left without the avoided parts, or an engine fault): the site must give the
            # owner his old poster back, or the quote would wait as "re-rendering" for ever (rule 8).
            why = why_no_version(pid, rc)
            new = not NOLOOK.exists()
            with open(NOLOOK, "a", encoding="utf-8", newline="") as f:
                w = csv.DictWriter(f, fieldnames=NOLOOK_FIELDS)
                if new:
                    w.writeheader()
                w.writerow({"id": pid, "at": now(), "why": why[:500]})
            print(now(), f"newlook {pid}: no new version ({why})", flush=True)
    else:
        print(now(), f"request for unknown id {pid}: moved to requests/bad", flush=True)
    os.replace(req, dest / f"{req.stem}.{datetime.datetime.now():%Y%m%d-%H%M%S}.newlook")
    # One new look answers every request for that quote: without this, a quote the owner sent back from a page he
    # had open while the site queued it too was rendered twice, the second over the one he was judging (2026-12-16).
    if home:
        for folder, _done in BULKS.values():
            (folder / f"{pid}.newlook").unlink(missing_ok=True)
    harvest(state)
    return True


def holds_full_size(folder):
    """True while a ready folder still holds a full-size file, by its EXACT name (<id>-white.jpg etc.). A pattern
    such as *-white.jpg also matched the kept preview-white.jpg, so every pushed quote counted and rendering paused
    at 200 (2026-12-08)."""
    pid = folder.name.rsplit(".v", 1)[0]
    return any((folder / f"{pid}-{k}").exists() for k in KINDS)


def held_back():
    """Why new rendering must wait, or "" to go on. Full-size files stay on this shared server until the site's
    importer has pushed them to the Storage Box (then it deletes them); if the importer is down, rendering on would
    fill the disk (~30-60 MB a quote). Re-render requests are never held: they are few and the owner waits on them."""
    waiting = sum(1 for f in READY_DIR.iterdir() if f.is_dir() and holds_full_size(f))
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
    finished, drawn = finished_ids(), drawn_quotes()
    # Runs that ENDED (or got stuck), counted after the run. The old count, `tried`, went up before it, so two
    # restarts of this container gave a quote up that was never at fault: 5 quotes by 2026-12-10.
    state.pop("tried", None)
    runs = state.setdefault("runs", {})
    for b in batches():
        rows, hdr = batch_rows(b)
        todo = [i for i in rows if i not in finished and rows[i].get("quote_id") not in drawn
                and runs.get(i, 0) < TRIES][:CHUNK]
        if not todo:
            continue
        status("rendering", batch=b.name, current=todo)
        rc = engine("render", str(write_chunk(*with_avoid(todo, rows, hdr), "chunk.csv")), str(OUT))
        print(now(), f"chunk exit {rc}", flush=True)
        for i in todo:
            runs[i] = runs.get(i, 0) + 1
        save(STATE, state)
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
    if not MENU.exists():
        write_menu()                                          # a package installed before the runner knew menus
    while True:
        try:
            apply_package(state)                              # once per new engine package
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
