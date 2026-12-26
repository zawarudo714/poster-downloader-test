"""
What sells on FineArtAmerica (v349, owner 2026-12-26).

WHY: the owner wants to know which niche to do next. FineArtAmerica shows a
public page of recently sold prints. This saves it several times a day for
30 days, with every picture, so a month of sales can be read afterwards.

WHY NOT THREE REFRESHES AT MIDNIGHT, which is what he first asked for: a
refresh shuffles the ORDER, not the sales. MEASURED 2026-12-26: five loads
over nine minutes gave 194 sales and then only 4 new ones, and the oldest
sale listed was 11 hours old, so the page holds the latest couple of hundred.
Saves spread over the day see what one midnight cannot.

ON DISK (config.MARKET_DIR, beside the workspace; no database table):
  state.json              on/off, when it started, when it ends
  saves.jsonl             one line per try: when, worked or why not, counts
  sales.jsonl             one line per SALE, never the same sale twice
  pages/<day>/<HHMM>.html.gz   the page exactly as it came
  pictures/<hash>.jpg     each picture once, whatever number of sales

The pictures follow slowly behind the sales (see PICTURE_PAUSE_S).

Every try ends in a line in saves.jsonl. A try cut short by a restart leaves
no line, so the next minute's tick simply starts it again.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import logging
import re
import threading
import time
from datetime import datetime, timedelta
from html import unescape
from pathlib import Path
from urllib.parse import urlparse

from . import config, imagefetch
from .timeutil import local_now, to_local

log = logging.getLogger("uvicorn.error")

PAGE_URL = "https://fineartamerica.com/recentprintsales.html"
SITE = "https://fineartamerica.com"
HEADERS = {"User-Agent": "Mozilla/5.0 PosterDownloader/1.0"}   # as imagefetch
SAVE_HOURS = (0, 4, 8, 12, 16, 20)      # local time (APP_TZ)
RUN_DAYS = 30
MAX_TRIES = 3
RETRY_AFTER = timedelta(minutes=10)
# Fewer than this means FineArtAmerica changed the page, not a quiet day
# (194 on Christmas night). Reported as a failure; the page itself is kept.
FEWEST_SALES = 40
# The pictures trickle in behind the sales: 15 s apart is 5,760 a day, several
# times what a day of sales needs. A refusal is their "slow down" and is
# obeyed for an hour, never worked around.
PICTURE_PAUSE_S = 15
REFUSED_WAIT = timedelta(hours=1)
# "3 Hours Ago" is rounded down, so the same sale is placed up to an hour
# apart by two saves. Anything closer than this is the same sale.
SAME_SALE = timedelta(minutes=75)

_busy = threading.Lock()
_fetching = threading.Lock()
_pictures: dict = {"wait_until": None, "tries": {}}
_write = threading.Lock()


# ── Files ───────────────────────────────────────────────────────────────────

def _dir() -> Path:
    return config.MARKET_DIR


def _lines(name: str) -> list[dict]:
    p = _dir() / name
    if not p.exists():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue                     # half a line, from a stop mid-write
    return out


def _append(name: str, rows: list[dict]) -> None:
    if not rows:
        return
    _dir().mkdir(parents=True, exist_ok=True)
    with _write, open(_dir() / name, "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))


def saves() -> list[dict]:
    return _lines("saves.jsonl")


def sales() -> list[dict]:
    return _lines("sales.jsonl")


# ── On and off ──────────────────────────────────────────────────────────────

def state() -> dict:
    try:
        return json.loads((_dir() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"on": False, "started": None, "until": None}


def _set_state(s: dict) -> dict:
    _dir().mkdir(parents=True, exist_ok=True)
    tmp = _dir() / "state.tmp"
    tmp.write_text(json.dumps(s), encoding="utf-8")
    tmp.replace(_dir() / "state.json")
    return s


def start(now: datetime | None = None) -> dict:
    """Save for RUN_DAYS from now. What is already saved stays."""
    now = now or datetime.utcnow()
    return _set_state({"on": True, "started": now.isoformat(),
                       "until": (now + timedelta(days=RUN_DAYS)).isoformat()})


def stop() -> dict:
    return _set_state(dict(state(), on=False))


def is_running(now: datetime | None = None) -> bool:
    s = state()
    return bool(s["on"] and s["until"]
                and (now or datetime.utcnow()) < datetime.fromisoformat(s["until"]))


# ── When ────────────────────────────────────────────────────────────────────

def slot_of(local: datetime) -> str:
    """The save the clock is in now, for example '2026-12-26 08:00'."""
    hour = max(h for h in SAVE_HOURS if h <= local.hour)
    return f"{local:%Y-%m-%d} {hour:02d}:00"


def is_due(slot: str, now: datetime) -> bool:
    mine = [s for s in saves() if s["slot"] == slot]
    if any(s["ok"] for s in mine) or len(mine) >= MAX_TRIES:
        return False
    return not mine or now - datetime.fromisoformat(mine[-1]["at"]) >= RETRY_AFTER


def tick() -> bool:
    """Once a minute, from the backup scheduler. True when a save was begun."""
    if state()["on"] and not _fetching.locked() and not _told_to_wait() and pictures_waiting():
        threading.Thread(target=fetch_pictures, name="market-pictures", daemon=True).start()
    if _busy.locked() or not is_running():
        return False
    slot = slot_of(local_now())
    if not is_due(slot, datetime.utcnow()):
        return False
    # Its own thread: a slow website must not hold up the scheduler's other work.
    threading.Thread(target=save, args=(slot,), name="market-save", daemon=True).start()
    return True


# ── Reading the page ────────────────────────────────────────────────────────

_AGO = re.compile(r"(\d+)\s+(Second|Minute|Hour|Day)s?\s+Ago", re.I)


def _text(pattern: str, block: str) -> str:
    m = re.search(pattern, block, re.S)
    return unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def read_page(html: str, now: datetime) -> list[dict]:
    """Every sale on the page. A block missing its link or time is left out."""
    out = []
    for block in html.split("<div class='productImageDiv'>")[1:]:
        link = _text(r"<a href='([^']+)'", block)
        sold = _text(r"class='orderLocation'>(.*?)</p>", block)
        ago = _AGO.search(sold)
        if not link or not ago:
            continue
        path, _, query = link.partition("?")
        unit = {"second": "seconds", "minute": "minutes", "hour": "hours",
                "day": "days"}[ago.group(2).lower()]
        out.append({
            "title": _text(r"class='artworkName'>(.*?)</p>", block),
            "artist": _text(r"class='artistName'>(.*?)</p>", block),
            "product": query.removeprefix("product="),
            "place": _text(r"buyer from (.*?)\.?\s*</p>", block),
            "sold_at": (now - timedelta(**{unit: int(ago.group(1))})).isoformat(timespec="minutes"),
            "path": path,
            "picture_url": _text(r"<img[^>]+src=\"([^\"]+)\"", block),
        })
    return out


def _new_only(found: list[dict], known: list[dict]) -> list[dict]:
    """Leave out sales an earlier save already has."""
    earlier: dict[tuple, list[datetime]] = {}
    for s in known:
        earlier.setdefault((s["path"], s["product"], s["place"]), []).append(
            datetime.fromisoformat(s["sold_at"]))
    fresh = []
    for s in found:
        at = datetime.fromisoformat(s["sold_at"])
        times = earlier.get((s["path"], s["product"], s["place"]), [])
        same = next((t for t in times if abs(t - at) <= SAME_SALE), None)
        if same is None:
            fresh.append(s)
        else:
            times.remove(same)           # one earlier sale answers for one, not for two
    return fresh


# ── Saving ──────────────────────────────────────────────────────────────────

def _fetch_page() -> str:
    r = imagefetch.get_public(PAGE_URL, headers=HEADERS, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"FineArtAmerica answered {r.status_code}")
    return r.content.decode("utf-8", "replace")


_ARTWORK = re.compile(r"/(images/artworkimages/medium/\d+|images-medium(?:-\d+)?)/([^/?]+)\.jpg")


def artwork_url(preview: str) -> str:
    """The plain artwork behind the framed preview the sales page shows, or ''.

    MEASURED 2026-12-26: FineArtAmerica will not draw new previews for our
    server (403), but serves the plain artwork openly (23 of 23), and an
    artwork without its frame says more about the niche. The address is the
    one every listing page names as its own picture (og:image).
    """
    host = urlparse(preview)
    m = _ARTWORK.search(preview)
    if host.scheme != "https" or not (host.hostname or "").endswith(".fineartamerica.com") or not m:
        return ""
    folder, name = m.groups()
    folder = (folder.replace("/medium/", "/mediumlarge/") if "artworkimages" in folder
              else folder.replace("images-medium", "images-medium-large"))
    if "/canvas-print/" in preview:
        name = name.removesuffix("-canvas-print")
    return f"https://images.fineartamerica.com/{folder}/{name}.jpg"


def picture_name(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:20] + ".jpg"


def _told_to_wait(now: datetime | None = None) -> bool:
    until = _pictures["wait_until"]
    return bool(until and (now or datetime.utcnow()) < until)


def pictures_waiting(rows: list[dict] | None = None) -> list[str]:
    """Pictures of saved sales that are not on disk, oldest first. One that
    failed MAX_TRIES times for its own reasons is given up on."""
    folder = _dir() / "pictures"
    have = {p.name for p in folder.glob("*.jpg")} if folder.exists() else set()
    urls = dict.fromkeys(artwork_url(s["picture_url"]) for s in (sales() if rows is None else rows))
    return [u for u in urls if u and picture_name(u) not in have
            and _pictures["tries"].get(u, 0) < MAX_TRIES]


def fetch_pictures() -> int:
    """Fetch what is waiting, slowly. Ends when all is done, when saving is
    stopped, or when FineArtAmerica says it is too much."""
    if not _fetching.acquire(blocking=False):
        return 0
    saved = 0
    try:
        folder = _dir() / "pictures"
        folder.mkdir(parents=True, exist_ok=True)
        for url in pictures_waiting():
            if not state()["on"]:
                break
            try:
                data = imagefetch.download_bytes(url)
                if imagefetch.sniff_format(data[:16]) != "jpeg":
                    raise RuntimeError("not a JPEG")
                target = folder / picture_name(url)
                tmp = target.with_suffix(".tmp")
                tmp.write_bytes(data)
                tmp.replace(target)
                saved += 1
            except Exception as e:       # noqa: BLE001 — counted on the page
                # Counted for a refusal too: one picture that is always
                # refused must not hold up all the others for good.
                _pictures["tries"][url] = _pictures["tries"].get(url, 0) + 1
                if getattr(e, "status", None) in (403, 429):
                    _pictures["wait_until"] = datetime.utcnow() + REFUSED_WAIT
                    log.warning("FineArtAmerica refused a picture; waiting an hour: %s", e)
                    break
                log.warning("Sales page picture not saved: %s", e)
            time.sleep(PICTURE_PAUSE_S)
    finally:
        _fetching.release()
    return saved


def save(slot: str) -> dict | None:
    """One save of the page. Always ends in a line in saves.jsonl."""
    if not _busy.acquire(blocking=False):
        return None
    now = datetime.utcnow()
    line = {"slot": slot, "at": now.isoformat(timespec="seconds"), "ok": False,
            "listed": 0, "new": 0, "error": ""}
    try:
        html = _fetch_page()
        day, hour = slot.split(" ")
        page = _dir() / "pages" / day / f"{hour.replace(':', '')}.html.gz"
        page.parent.mkdir(parents=True, exist_ok=True)
        page.write_bytes(gzip.compress(html.encode("utf-8")))
        found = read_page(html, now)
        line["listed"] = len(found)
        if len(found) < FEWEST_SALES:
            raise RuntimeError(f"only {len(found)} sales could be read, so FineArtAmerica "
                               f"may have changed the page. The page itself is saved.")
        day_ago = (now - timedelta(hours=48)).isoformat()
        fresh = _new_only(found, [s for s in sales() if s["sold_at"] >= day_ago])
        for s in fresh:
            s["slot"] = slot
        line["new"] = len(fresh)
        _append("sales.jsonl", fresh)
        line["ok"] = True
    except Exception as e:               # noqa: BLE001 — reported, on the page and in Diagnostics
        line["error"] = f"{e}"[:300]
        log.warning("Saving the sales page failed: %s", e)
    finally:
        try:
            _append("saves.jsonl", [line])
        finally:
            _busy.release()
    return line


# ── What the screen shows ───────────────────────────────────────────────────

def summary() -> dict:
    all_saves, all_sales, s = saves(), sales(), state()
    days: dict[str, dict] = {}
    for x in all_saves:
        d = days.setdefault(x["slot"][:10], {"slots": {}, "sales": 0, "error": ""})
        d["slots"][x["slot"][11:]] = d["slots"].get(x["slot"][11:]) or x["ok"]
        if x["error"]:
            d["error"] = x["error"]
    for x in all_sales:
        days.setdefault(x["slot"][:10], {"slots": {}, "sales": 0, "error": ""})["sales"] += 1
    done = bool(s["on"] and not is_running())
    started = to_local(datetime.fromisoformat(s["started"])) if s["started"] else None
    until = to_local(datetime.fromisoformat(s["until"])) if s["until"] else None
    return {
        "running": is_running(), "finished": done, "busy": _busy.locked(),
        "started": f"{started:%d %b %Y}" if started else None,
        "until": f"{until:%d %b %Y}" if until else None,
        "hours": [f"{h:02d}:00" for h in SAVE_HOURS],
        "sales": len(all_sales),
        "artworks": len({x["path"] for x in all_sales}),
        "pictures_waiting": len(pictures_waiting(all_sales)),
        "pictures_paused": _told_to_wait(),
        "days": [{"day": k, "good": sum(1 for v in d["slots"].values() if v),
                  "sales": d["sales"],
                  # Only a time that never worked is worth showing him.
                  "error": d["error"] if not all(d["slots"].values()) else ""}
                 for k, d in sorted(days.items(), reverse=True)],
    }


def sales_of(day: str) -> list[dict]:
    folder = _dir() / "pictures"
    out = []
    for s in sales():
        if s["slot"][:10] != day:
            continue
        url = artwork_url(s["picture_url"])
        name = picture_name(url) if url else ""
        sold = to_local(datetime.fromisoformat(s["sold_at"]))
        out.append({"title": s["title"], "artist": s["artist"], "place": s["place"],
                    "product": s["product"].replace("-", " "),
                    "sold": f"{sold:%d %b %H:%M}", "url": SITE + s["path"],
                    "picture": name if name and (folder / name).exists() else ""})
    return out


def picture_path(name: str) -> Path | None:
    if not re.fullmatch(r"[0-9a-f]{20}\.jpg", name):
        return None
    p = _dir() / "pictures" / name
    return p if p.exists() else None


def trouble(now: datetime | None = None) -> str:
    """Why the saving is not working, or ''. Read by Diagnostics."""
    now = now or datetime.utcnow()
    if not is_running(now):
        return ""
    said = []
    good = [x for x in saves() if x["ok"]]
    since = datetime.fromisoformat(good[-1]["at"] if good else state()["started"])
    # Two saves in a row missed: one bad moment at FineArtAmerica is not news.
    if now - since >= timedelta(hours=9):
        last = saves()[-1]["error"] if saves() else ""
        said.append(f"nothing has been saved since {to_local(since):%d %b %H:%M}"
                    + (f". The last try said: {last}" if last else ""))
    late = len(pictures_waiting(
        [s for s in sales() if s["sold_at"] < (now - timedelta(days=3)).isoformat()]))
    if late:
        said.append(f"{late} picture(s) of sales older than 3 days have still not been fetched")
    return "; ".join(said)
