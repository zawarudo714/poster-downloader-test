"""
Scrap every quote poster that never went to the shop, so the renderer draws it again with a new engine.

DECIDED 2026-12-24 (owner; quote_engine/review-2026-12-24/RESTART-PLAN.md): "everything in queue to upload plus all
rendered would be deleted and we start again with these better fixes". What is on the shop stays.

Not on any screen, on purpose: it is run by hand with the renderer stopped (render/README.md, "Start again").

    plan(db, proj)                      what would go and what stays. Changes nothing.
    run(db, proj, expect=N, day=...)    does it. Refuses when more than N quotes would go: N is the number the owner said
                                        yes to. Refuses a second run for the same day.

A quote is scrapped only when NO upload of either colour was ever tried (`_never_sent`). Any other state keeps the whole
quote, so an unknown or new status can never cost him a live listing. A quote set aside as unusable stays set aside.

Nothing is erased here. Posters get the site's own soft delete: row numbers are never used twice, so no page or browser
can show an old picture under a new poster. Previews and the renderer's old lists move to
data/quotes/scrapped-<day>/, beside a copy of the database. The full-size files on the Storage Box are replaced one by
one, because a quote keeps its number and folder.
"""
import csv
import json
import os
import shutil
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path

from . import quotes as Q
from .models import MasterTitle, ProcessedImage, SavedPoster, UploadTracking

SCRAP_NOTE = "Restart with the new quote engine"      # delete_note of every scrapped poster; Diagnostics reads it
OUT_LISTS = ("done.csv", "manifest.csv", "descriptions.csv", "needs-a-look.csv", "failed.csv", "errors.csv")
BACKED_UP = (["ready.csv", "avoid.json", "runner_state.json", "site_state.json", "listing.csv", "takedown.csv",
              "rerender_failed.csv", "runner_status.json"] + [f"out/{n}" for n in OUT_LISTS]
             + ["out/_work/_history.json", "out/_work/_history.add.jsonl"])


def _never_sent(row) -> bool:
    """This upload row was only ever waiting in the queue, or set aside before anything was tried."""
    return (row.status in ("pending", "skipped") and not row.attempts and row.uploaded_at is None
            and row.claimed_at is None and not row.remote_id)


def plan(db, proj) -> dict:
    """{scrap: [title ids], keep: [title ids], keep_ids: {poster ids that stay}, groups: {words: count}}."""
    rows = defaultdict(list)
    for t in db.query(UploadTracking).filter(UploadTracking.project_id == proj.id):
        rows[t.saved_poster_id].append(t)
    pics = {p.saved_poster_id: p.review_status for p in
            db.query(ProcessedImage).filter(ProcessedImage.project_id == proj.id, ProcessedImage.is_current == 1)}
    quotes = defaultdict(list)
    for sp in (db.query(SavedPoster).join(MasterTitle, MasterTitle.id == SavedPoster.master_title_id)
                 .filter(MasterTitle.project_id == proj.id)):
        quotes[sp.master_title_id].append(sp)
    out = {"scrap": [], "keep": [], "keep_ids": set(), "groups": defaultdict(int)}
    for title_id, posters in quotes.items():
        sent = [t for sp in posters for t in rows[sp.id] if not _never_sent(t)]
        alive = [sp for sp in posters if sp.deleted_at is None]
        if sent:
            out["keep"].append(title_id)
            out["keep_ids"] |= {Q.poster_id_of(sp) for sp in posters} - {""}
            whole = all(any(t.status == "uploaded" for t in rows[sp.id]) for sp in alive)
            out["groups"]["stay: both colours on the shop" if whole
                          else "stay: one colour on the shop, the other still to go"] += 1
        elif "unusable" in {pics.get(sp.id) for sp in alive}:
            out["keep"].append(title_id)
            out["keep_ids"] |= {Q.poster_id_of(sp) for sp in posters} - {""}
            out["groups"]["stay: set aside as unusable"] += 1
        elif alive:
            out["scrap"].append(title_id)
            out["groups"]["go: approved, nothing on the shop" if {pics.get(sp.id) for sp in alive} == {"approved"}
                          else "go: waiting for approval or a re-render"] += 1
    out["groups"] = dict(out["groups"])
    return out


def _filter_csv(p: Path, keep) -> int:
    """Rewrite a list without the rows whose id does not stay. Returns how many went."""
    if not p.exists():
        return 0
    with open(p, encoding="utf-8-sig", newline="") as f:
        r = csv.DictReader(f)
        fields, rows = r.fieldnames, list(r)
    stay = [x for x in rows if x.get("id") in keep]
    tmp = p.with_suffix(".restart.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields or ["id"], extrasaction="ignore")
        w.writeheader()
        w.writerows(stay)
    os.replace(tmp, p)
    return len(rows) - len(stay)


def _write_json(p: Path, data, **kw) -> None:
    tmp = p.with_suffix(".restart.tmp")
    tmp.write_text(json.dumps(data, **kw), encoding="utf-8")
    os.replace(tmp, p)


def _history(work: Path, keep) -> int:
    """The engine reuses a quote's saved look wherever it is still allowed (package HANDOFF.md, 2026-12-25): the looks of
    every quote that goes are forgotten, the rejected ones too ("<id>#rej3")."""
    gone = 0
    stays = lambda e: str(e.get("id", "")).split("#rej")[0] in keep
    p = work / "_history.json"
    if p.exists():
        old = json.loads(p.read_text(encoding="utf-8"))
        new = [e for e in old if stays(e)]
        gone += len(old) - len(new)
        _write_json(p, new, ensure_ascii=False)
    p = work / "_history.add.jsonl"
    if p.exists():
        lines = []
        for x in p.read_text(encoding="utf-8").splitlines():
            try:
                e = json.loads(x)
            except ValueError:
                continue                       # a last line cut off when the renderer was stopped
            if stays(e):
                lines.append(x)
            else:
                gone += 1
        p.write_text("".join(x + "\n" for x in lines), encoding="utf-8")
    return gone


def _copy_database(db, dest: Path) -> None:
    path = db.get_bind().url.database
    src, dst = sqlite3.connect(path), sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        src.close()
        dst.close()


def _package_rerenders(base: Path) -> set:
    """Every "re-render" row of the installed package, as the renderer's `applied` keys. After a restart the only finished
    quotes left are on the shop, and those are never drawn again."""
    p = base / "engine" / "quotes" / "handoff-changes.csv"
    if not p.exists():
        return set()
    with open(p, encoding="utf-8-sig", newline="") as f:
        return {f"{r['quote_id']}|{r['action']}|{r['after']}" for r in csv.DictReader(f)
                if r["action"].startswith("re-render")}


def run(db, proj, *, expect: int, day: str, base: Path = None) -> dict:
    """Scrap. Every step can be repeated: after a crash, run it again with the same `day`."""
    base = base or Q.QUOTES_DIR
    stash = base / f"scrapped-{day}"
    if (stash / "finished.json").exists():
        raise RuntimeError(f"the restart of {day} is already finished; it never runs twice")
    db.rollback()
    first = plan(db, proj)
    if len(first["scrap"]) > expect:
        raise RuntimeError(f"{len(first['scrap'])} quotes would go, the owner agreed to {expect}: nothing changed")

    (stash / "before").mkdir(parents=True, exist_ok=True)
    if not (stash / "poster.db").exists():
        _copy_database(db, stash / "poster.db.part")
        for name in BACKED_UP:
            if (base / name).exists():
                (stash / "before" / name).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(base / name, stash / "before" / name)
        os.replace(stash / "poster.db.part", stash / "poster.db")        # last: it says the copies are whole

    # 1 · The site stops importing what goes, before its rows go.
    keep, got = first["keep_ids"], {"quotes": len(first["scrap"]), "groups": first["groups"]}
    got["ready lines"] = _filter_csv(base / "ready.csv", keep)

    # 2 · The site's rows, in one transaction, asked again: an upload may have started since.
    now = datetime.utcnow()
    db.rollback()
    db.connection().exec_driver_sql("BEGIN IMMEDIATE")      # nobody else writes until the commit
    again = plan(db, proj)
    agreed, keep = set(first["scrap"]), again["keep_ids"]                # what started uploading meanwhile stays, files too
    scrap = [t for t in again["scrap"] if t in agreed]
    for k in range(0, len(scrap), 400):
        part = scrap[k:k + 400]
        posters = [i for (i,) in db.query(SavedPoster.id).filter(SavedPoster.master_title_id.in_(part),
                                                                 SavedPoster.deleted_at.is_(None))]
        for j in range(0, len(posters), 400):
            ids = posters[j:j + 400]
            db.query(UploadTracking).filter(UploadTracking.saved_poster_id.in_(ids),
                                            UploadTracking.status == "pending").update(
                {"status": "skipped"}, synchronize_session=False)
            db.query(ProcessedImage).filter(ProcessedImage.saved_poster_id.in_(ids),
                                            ProcessedImage.review_status != "discarded").update(
                {"review_status": "superseded", "is_current": 0}, synchronize_session=False)
            db.query(SavedPoster).filter(SavedPoster.id.in_(ids)).update(
                {"deleted_at": now, "delete_note": f"{SCRAP_NOTE}, {day}"},
                synchronize_session=False)
        db.query(MasterTitle).filter(MasterTitle.id.in_(part)).update(
            {"pipeline_status": None}, synchronize_session=False)
    db.commit()
    got["scrapped on the site"] = len(scrap)

    # 3 · The renderer forgets them.
    out = base / "out"
    for name in OUT_LISTS:
        got[name] = _filter_csv(out / name, keep)
    got["looks forgotten"] = _history(out / "_work", keep)
    p = base / "avoid.json"
    if p.exists():
        old = json.loads(p.read_text(encoding="utf-8"))
        _write_json(p, {k: v for k, v in old.items() if k in keep}, indent=1, sort_keys=True)
    p = base / "runner_state.json"
    st = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    st["seen"] = sorted(x for x in st.get("seen", []) if x.rsplit("|", 1)[0] in keep)
    st["runs"] = {k: v for k, v in (st.get("runs") or {}).items() if k in keep}
    st["applied"] = sorted(set(st.get("applied", [])) | _package_rerenders(base))
    _write_json(p, st, indent=1)

    # 4 · Their files, aside. The done records too: retire_unwanted reads them as "already re-rendered once for this
    #     reason" and would drop a brand new poster on the first doubt.
    moved = 0
    for f in sorted((base / "requests").rglob("*.newlook")) if (base / "requests").exists() else []:
        if f.name.split(".")[0] not in keep:
            dest = stash / f.relative_to(base)
            dest.parent.mkdir(parents=True, exist_ok=True)
            os.replace(f, dest)
            moved += 1
    got["requests moved"], moved = moved, 0
    (stash / "ready").mkdir(exist_ok=True)
    for f in sorted((base / "ready").iterdir()):
        if f.name.lstrip(".").rsplit(".v", 1)[0] not in keep:
            os.replace(f, stash / "ready" / f.name)
            moved += 1
    got["preview folders moved"] = moved
    for f in out.iterdir() if out.exists() else []:
        if f.is_file() and f.suffix in (".jpg", ".png") and not any(f.name.startswith(k + "-") for k in keep):
            f.unlink()                         # a poster cut off between drawing and handing over
    _write_json(stash / "finished.json", {"at": now.isoformat(), **got}, indent=1)
    return got
