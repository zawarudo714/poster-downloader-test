"""
Consistency scanner — read-only.

════════════════════════════════════════════════════════════════════════════
WHAT THIS IS FOR
════════════════════════════════════════════════════════════════════════════
State lives in three places that can disagree with each other:

    the database   ·   the workspace on disk   ·   the marketplace

Nothing keeps them in lockstep. A file gets deleted outside the app, a node
dies mid-batch and leaves a claim behind, a title is marked complete but its
last poster was removed, a listing is taken down for copyright. Each of those
is silent: the app carries on and the damage only surfaces weeks later as
"why is this image not on FineArtAmerica".

This module answers that class of question on demand. Every check returns a
list of findings with enough identifying detail to act on, and NOTHING here
writes. That's deliberate and it should stay that way:

  * An automatic "fix" for a missing file is a guess about which of the two
    sides is right, and it's wrong about half the time. Deleting a database
    row because a file vanished destroys the audit trail and the worker's pay
    record; re-downloading because a row exists overwrites a file an admin may
    have replaced on purpose.
  * A report you read is a decision you made. A repair that ran by itself at
    3am is a mystery you get to debug later.

So: findings, counts, and a link to the page that owns the problem. The fix is
always a deliberate action somewhere else.

════════════════════════════════════════════════════════════════════════════
MULTI-PROJECT
════════════════════════════════════════════════════════════════════════════
Every check takes a `Scope`. With no project it looks at everything and each
finding says which niche it came from; with one, it looks only there.

That is not cosmetic. "14 titles complete with no images" means nothing until
you know whether that is the movie backlog or the celebrity project you set
up yesterday, and the answers are completely different.

Two rules for anything added here:

  * Scope through `scope.posters` / `scope.titles`. Never filter on
    project_id by hand — NULL means the DEFAULT project, not "any", and
    getting that wrong makes one niche inherit another's 101,605 rows.
  * Never say "poster". Use `scope.noun` / `scope.nouns`, which come from
    the project itself. A check that says "3 posters missing" is wrong on
    every project that calls them something else.

════════════════════════════════════════════════════════════════════════════
ADDING A CHECK
════════════════════════════════════════════════════════════════════════════
Write a function taking (db, scope) and returning a `CheckResult`, then add
it to CHECKS. Keep each one bounded — LIMIT every query. This runs against
101,605 master rows and 7,972 posters today and will run against several
times that; a check that materialises the whole table will make the page
unusable exactly when the operator most needs it.

If a check cannot mean anything for a project — because that project has no
such stage — return `skipped()` rather than an empty result. "Not applicable
here" and "checked, all clear" look identical otherwise, and only one of them
is reassuring.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Optional

from sqlalchemy import func, or_, true as sa_true
from sqlalchemy.orm import Session, aliased

from .config import BASE_DIR, WORKSPACE_DIR
from .models import (
    AccountProject, LedgerEntry, MarketplaceSnapshot, MasterTitle,
    ProcessedImage, Project, Revision, SavedPoster,
    UploadAccount, UploadTracking, User, WorkerNode,
)
from .utils import saved_poster_path


# Findings are capped per check. If you hit the cap the point is already made —
# nobody triages 4,000 rows in a browser, and the count tells you the scale.
MAX_ROWS = 200


def _prerendered() -> tuple:
    """Processors whose pictures come finished from a renderer (quote posters)."""
    from .pipeline import PRERENDERED_PROCESSORS
    return tuple(PRERENDERED_PROCESSORS)


@dataclass
class Finding:
    what: str                      # one line, plain language
    detail: str = ""               # ids, paths, whatever identifies it
    link: Optional[str] = None     # page that owns the fix, if there is one
    # Which niche this belongs to. Filled in when scanning everything, so a
    # mixed list is still readable; left blank when already scoped to one.
    project: str = ""
    # Extra doors when ONE finding spans several places — a duplicate pair
    # lives on two worker-days, and one `link` can only name one of them.
    # Each entry is {"label": ..., "url": ...}; the page draws a button each.
    links: list = field(default_factory=list)


class Scope:
    """
    Which project a run covers, and the words to describe it.

    Built once per run and handed to every check, so no check has to know how
    project scoping works — or, more importantly, get it subtly wrong. The
    NULL rule in particular has caused real damage twice, and lives in
    exactly one place.
    """

    def __init__(self, db: Session, project_id: Optional[int] = None):
        from .pipeline import _default_project_id, project_scope, resolve_project

        self.db = db
        self.project_id = project_id or None
        self.all_projects = not self.project_id
        self.default_id = _default_project_id(db)
        self.names = {p.id: p.name for p in db.query(Project).all()}

        proj = resolve_project(db, self.project_id) if self.project_id else None
        self.project = proj
        self.name = proj.name if proj else "all projects"
        self.noun = (proj.item_noun if proj else "item")
        self.nouns = (proj.item_noun_plural if proj else "items")
        self.processor = (proj.processor if proj else None)

        self._title_criterion = (
            project_scope(self.project_id, default_project_id=self.default_id)
            if self.project_id else sa_true()
        )

    @property
    def titles(self):
        """Criterion for a query that already includes MasterTitle."""
        return self._title_criterion

    @property
    def posters(self):
        """Criterion for a SavedPoster query, without needing a join."""
        if not self.project_id:
            return sa_true()
        ids = self.db.query(MasterTitle.id).filter(self._title_criterion)
        return SavedPoster.master_title_id.in_(ids.scalar_subquery())

    def label(self, project_id: Optional[int]) -> str:
        """The project name for a finding. NULL means the default project."""
        if not self.all_projects:
            return ""
        return self.names.get(project_id or self.default_id, "")

    def title_of(self, t) -> str:
        """
        A title's display name, with the year only where a year means
        something. Artists have none, and "(None)" after every name is the
        kind of noise that teaches people to stop reading.
        """
        return f"{t.title} ({t.year})" if t.year else (t.title or "")


@dataclass
class CheckResult:
    key: str
    title: str
    # What it means and what to do — shown next to the result, because a
    # finding you don't understand is a finding you ignore.
    explain: str
    severity: str                  # 'error' | 'warn' | 'info'
    count: int = 0
    truncated: bool = False
    findings: list[Finding] = field(default_factory=list)
    error: Optional[str] = None    # the check itself blew up
    # "This cannot apply here", which is a different message from "all clear"
    # and must not be reported as a pass.
    skipped: str = ""

    def as_dict(self) -> dict:
        return {
            "key": self.key, "title": self.title, "explain": self.explain,
            "severity": self.severity, "count": self.count,
            "truncated": self.truncated, "error": self.error,
            "skipped": self.skipped,
            "findings": [
                {"what": f.what, "detail": f.detail, "link": f.link,
                 "project": f.project, "links": f.links}
                for f in self.findings
            ],
        }


def _result(key, title, explain, severity, rows, total=None) -> CheckResult:
    total = len(rows) if total is None else total
    return CheckResult(
        key=key, title=title, explain=explain, severity=severity,
        count=total, truncated=total > len(rows), findings=rows,
    )


_PROJECT_OF_CACHE: dict[int, Optional[int]] = {}


def _project_of(db: Session, poster) -> Optional[int]:
    """
    Which project a saved item belongs to, via its title.

    Cached per process because the poster-level checks call it once per
    finding, and 200 findings would otherwise be 200 identical queries.
    A title's project effectively never changes; if it does, a restart or
    the next deploy clears this.
    """
    mid = poster.master_title_id
    if mid not in _PROJECT_OF_CACHE:
        row = db.query(MasterTitle.project_id).filter(MasterTitle.id == mid).first()
        _PROJECT_OF_CACHE[mid] = row[0] if row else None
    return _PROJECT_OF_CACHE[mid]


def _skipped(key, title, why) -> CheckResult:
    """Not applicable to this project — reported as such, never as a pass."""
    return CheckResult(key=key, title=title, explain=why,
                       severity="info", count=0, skipped=why)


# ═══════════════════════════════════════════════════════════════════════════
#  DATABASE ↔ DISK
# ═══════════════════════════════════════════════════════════════════════════

def check_missing_files(db: Session, scope: Scope) -> CheckResult:
    """
    Live poster rows whose file is not on disk.

    Bounded by scanning the most recent rows first — the ones most likely to
    matter, and the ones an admin can still do something about. A full scan of
    every poster ever saved is what the CLI is for.
    """
    rows = (
        db.query(SavedPoster)
          .filter(SavedPoster.deleted_at.is_(None), scope.posters,
                  # Quote posters come finished from the renderer straight to
                  # the Storage Box (app/quotes.py): no workspace file, ever.
                  or_(SavedPoster.image_source.is_(None),
                      SavedPoster.image_source != "engine"))
          .order_by(SavedPoster.created_at.desc())
          .limit(4000)
          .all()
    )
    bad = []
    for sp in rows:
        try:
            if not saved_poster_path(sp).is_file():
                bad.append(Finding(
                    what=f"{sp.username} · {sp.title_folder_path} · {sp.filename}",
                    detail=f"picture record {sp.id}, saved {sp.original_save_date}",
                    link=f"/admin/browse?worker={sp.username}"
                         f"&date={sp.original_save_date}",
                    project=scope.label(_project_of(db, sp)),
                ))
        except Exception as e:                      # unreadable path, bad chars
            bad.append(Finding(f"picture record {sp.id}: {e}"))
        if len(bad) >= MAX_ROWS:
            break
    return _result(
        "missing_files", f"{scope.nouns.capitalize()} with no file on disk",
        "The database says this file exists; the workspace doesn't have it. "
        "Usually deleted outside the app. The worker was likely paid for it "
        "and the pipeline will fail on it. Decide one at a time: delete the "
        "record from the review page, or restore the file.",
        "error", bad,
    )


def check_posters_without_title(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every living poster's master title must still exist.

    ════════════════════════════════════════════════════════════════════════
    WHY (Mega Audit, 2026-09-06)
    ════════════════════════════════════════════════════════════════════════
    A poster whose title row is gone does not error anywhere — it VANISHES.
    Every screen reaches posters by joining through master_titles, so an
    orphan simply drops out of the funnel, the counts and the review queues
    while its file sits on disk and its pay record stands. The clear button
    and the replace-import now REFUSE while living posters would be
    orphaned; this check is the net underneath that guard, because a state
    that is supposed to be impossible still deserves a tripwire (the guard
    itself could be walked around by a future code path).
    """
    rows = [
        Finding(f"picture record {sp.id} · {sp.filename}",
                f"saved by {sp.user_id}, title id {sp.master_title_id} "
                f"no longer exists", "/admin/diagnostics")
        for sp in (db.query(SavedPoster)
                     .outerjoin(MasterTitle,
                                SavedPoster.master_title_id == MasterTitle.id)
                     .filter(SavedPoster.deleted_at.is_(None),
                             MasterTitle.id.is_(None))
                     .limit(MAX_ROWS).all())
    ]
    return _result(
        "posters_without_title", "Saved images whose title row is gone",
        "These images exist on disk and in pay records but appear on NO "
        "screen — their title was deleted after they were saved. Restore "
        "the title list they belonged to, or soft-delete them deliberately.",
        "error", rows,
    )


def check_orphan_files(db: Session, scope: Scope) -> CheckResult:
    """
    Files sitting in the workspace with no database row pointing at them.

    The known-file set is built by ASKING saved_poster_path() where each row
    lives, not by re-deriving the path from columns. That mattered the moment
    the workspace gained a project level: this check used to rebuild
    "{worker}/{date}/{title}/{file}" by hand, so after the split every single
    real file looked orphaned — the check was looking for `worker1/...` while
    the files sat at `GR(Movie&Series)/worker1/...`.

    One source of truth for where a file is. If the layout changes again,
    this check follows automatically instead of crying wolf.
    """
    # The known set is built from EVERY poster regardless of scope. It has to
    # be: a file belonging to another project is not an orphan, and scoping
    # this set would report every other niche's files as unknown.
    known: set[str] = set()
    for sp in db.query(SavedPoster).all():
        try:
            known.add(saved_poster_path(sp).resolve().as_posix())
        except Exception:
            continue

    # Scanning one project's subtree when asked. The workspace is laid out
    # {project}/{worker}/{date}/..., so the project's own folder is the whole
    # of its files — and on a 100k-file archive, not walking the rest is the
    # difference between a fast page and one nobody opens.
    root = WORKSPACE_DIR
    if scope.project_id and scope.project is not None:
        from .workspace_migration import project_folder_for
        candidate = WORKSPACE_DIR / project_folder_for(scope.project)
        if candidate.is_dir():
            root = candidate

    # ── A FILE CAN BE CLAIMED THREE WAYS, AND THIS KNEW ONE ──────────────
    #
    # Until 2026-09-09 the known set above was the whole answer, so this
    # check told the owner his SIGNATURE and his REFERENCE PICTURE were
    # unknown files taking up space — under a heading saying the app "has no
    # idea they exist". Acting on that would have deleted the signature and
    # stopped the poster builder, because a signature switched on with no
    # file is a hard refusal. It listed the failure screenshots too.
    #
    # The three ways, and the general shape is bigger than this screen:
    #
    #   1. A ROW points at it        — every SavedPoster, handled above.
    #   2. A SETTING names it        — signature_image, openai_style_image.
    #   3. A COLUMN elsewhere holds it — UploadTracking.last_screenshot.
    #
    # **Before a check calls something unowned, enumerate every way it could
    # be owned.** One-of-three is not coverage, it is a confident wrong
    # answer — and this one pointed at a delete button.
    known |= _claimed_by_settings(db)
    known |= _claimed_by_columns(db)

    orphans: list[Finding] = []
    total = 0
    if root.is_dir():
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            if path.resolve().as_posix() in known:
                continue
            try:
                rel = path.relative_to(WORKSPACE_DIR).as_posix()
            except ValueError:
                rel = path.as_posix()
            total += 1
            if len(orphans) < MAX_ROWS:
                orphans.append(Finding(rel, f"{path.stat().st_size} bytes"))

    return _result(
        "orphan_files", "Files on disk with no database record",
        "These take up space and will never be processed, paid for or "
        "uploaded — the app has no idea they exist. Common after a restore "
        "from backup where the database is older than the workspace. Your "
        "signature, your reference picture and the failure screenshots are "
        "NOT counted here, because something does point at those.",
        "warn", orphans, total,
    )


def _claimed_by_settings(db: Session) -> set[str]:
    """
    Workspace files that a SETTING names — the signature and the style image.

    Read from `pipeline.DEFAULTS` rather than from a list here, so a future
    setting that names a file is covered the day it is added. The rule that
    decides which keys count is "the default is a path-shaped string and the
    key ends in _image", which is derived from the shape of the setting
    rather than being an exceptions list somebody has to extend.
    """
    out: set[str] = set()
    try:
        from .pipeline import DEFAULTS, get_setting
        from .models import Project
        keys = [k for k, v in DEFAULTS.items()
                if k.endswith("_image") and isinstance(v, str)]
        if not keys:
            return out
        # Per project as well as globally: these settings are per-project, so
        # reading only the global value would miss every real one.
        projects = [None] + list(db.query(Project).all())
        for proj in projects:
            for key in keys:
                rel = str(get_setting(db, key, project=proj) or "").strip()
                if rel:
                    out.add((WORKSPACE_DIR / rel).resolve().as_posix())
    except Exception:      # noqa: BLE001 — a blind spot must not break the page
        pass
    return out


def _claimed_by_columns(db: Session) -> set[str]:
    """
    Workspace files a COLUMN points at — today, the failure screenshots and
    page dumps recorded on `UploadTracking.last_screenshot`.

    The whole `_pipeline_artifacts` folder is claimed rather than only the
    paths currently on rows. The Failure Evidence panel lists that folder
    DIRECTLY, so a file whose row has since been pruned is still something
    the screen offers to open — which is the opposite of unknown.
    """
    out: set[str] = set()
    try:
        artifacts = (WORKSPACE_DIR / "_pipeline_artifacts").resolve()
        if artifacts.is_dir():
            for path in artifacts.rglob("*"):
                if path.is_file():
                    out.add(path.resolve().as_posix())
        for (shot,) in db.query(UploadTracking.last_screenshot).filter(
                UploadTracking.last_screenshot.isnot(None)).all():
            if shot:
                out.add((WORKSPACE_DIR / shot).resolve().as_posix())
        # Uploaded chat images live under _chat and are named by
        # ChatMessage.image_path. Without this they would read as unknown
        # files the owner is invited to delete — the one-of-N reference trap
        # this whole function exists to avoid.
        from .models import ChatMessage
        for (p,) in db.query(ChatMessage.image_path).filter(
                ChatMessage.image_path.isnot(None)).all():
            if p:
                out.add((WORKSPACE_DIR / p).resolve().as_posix())
    except Exception:      # noqa: BLE001
        pass
    return out


# ═══════════════════════════════════════════════════════════════════════════
#  WORKFLOW CONSISTENCY
# ═══════════════════════════════════════════════════════════════════════════

def check_complete_without_posters(db: Session, scope: Scope) -> CheckResult:
    """Titles marked complete that have nothing saved on them at all. Not a quote scrapped by a restart: it waits for
    the renderer to draw it again (quotes_restart.py), and check_quote_renderer_moves watches the renderer."""
    from .quotes_restart import SCRAP_NOTE
    redraw = db.query(SavedPoster.master_title_id).filter(SavedPoster.delete_note.like(SCRAP_NOTE + "%"))
    sub = (
        db.query(SavedPoster.master_title_id)
          .filter(SavedPoster.deleted_at.is_(None))
          .distinct()
    )
    q = (
        db.query(MasterTitle)
          .filter(MasterTitle.status == "complete",
                  ~MasterTitle.id.in_(sub), ~MasterTitle.id.in_(redraw),
                  scope.titles)
    )
    total = q.count()
    rows = [
        Finding(scope.title_of(t),
                f"title record {t.id}, title number {t.external_id}",
                "/admin/master?q=" + (t.title or ""),
                project=scope.label(t.project_id))
        for t in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "complete_empty", f"Completed titles with no {scope.nouns}",
        "Marked done but everything saved on them has been deleted. Nothing "
        "will reach the marketplace for these. Send the title back to the "
        "worker, or accept it as genuinely unavailable and skip it.",
        "error", rows, total,
    )


def check_stale_claims(db: Session, scope: Scope) -> CheckResult:
    """
    Posters a worker node claimed and never reported back on.

    A node that dies mid-batch leaves its images in `processing` or
    `uploading` forever — they're not queued, not done, and invisible. The
    dispatcher reaps these on its own schedule; this surfaces the ones that
    have been sitting long enough to mean the node is gone, not busy.
    """
    from .pipeline import get_setting, live_claim_nodes
    cutoff = datetime.utcnow() - timedelta(hours=2)
    # Not a node that is still finishing work (pipeline.live_claim_nodes,
    # the reaper's own rule): a batch of 40 quotes takes ~2h20m, so claim
    # age alone flagged a healthy run (MEASURED 2026-12-08).
    live = live_claim_nodes(db, datetime.utcnow() - timedelta(
        minutes=int(get_setting(db, "claim_timeout_min"))))
    q = (
        db.query(SavedPoster)
          .filter(SavedPoster.pipeline_status.in_(("processing", "uploading")),
                  SavedPoster.claimed_at.isnot(None),
                  SavedPoster.claimed_at < cutoff,
                  or_(SavedPoster.claimed_by.is_(None),
                      SavedPoster.claimed_by.notin_(live or [""])),
                  scope.posters)
    )
    total = q.count()
    rows = [
        Finding(f"picture record {sp.id} · {sp.filename}",
                f"{sp.pipeline_status} on '{sp.claimed_by}' since "
                f"{sp.claimed_at:%Y-%m-%d %H:%M}",
                "/admin/pipeline",
                project=scope.label(_project_of(db, sp)))
        for sp in q.order_by(SavedPoster.claimed_at.asc()).limit(MAX_ROWS).all()
    ]
    return _result(
        "stale_claims", "Work claimed by a machine that never finished",
        "Something took these and stopped — crashed, rebooted, or lost its "
        "connection. They are in no queue and nothing is marked failed. "
        "RELEASE them from Pipeline → Needs Attention once you are sure "
        "nothing is still working on them.",
        "warn", rows, total,
    )


def check_greenlit_not_complete(db: Session, scope: Scope) -> CheckResult:
    """Work in the pipeline whose title isn't complete."""
    q = (
        db.query(SavedPoster, MasterTitle)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.pipeline_status.isnot(None),
                  SavedPoster.pipeline_status != "skipped",
                  SavedPoster.deleted_at.is_(None),
                  MasterTitle.status != "complete",
                  scope.titles)
    )
    total = q.count()
    rows = [
        Finding(f"{scope.title_of(mt)} · {sp.filename}",
                f"title is '{mt.status}', {scope.noun} is '{sp.pipeline_status}'",
                "/admin/pipeline",
                project=scope.label(mt.project_id))
        for sp, mt in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "greenlit_incomplete", "Pipeline work on titles that aren't complete",
        "These are being processed or are already live while their title is "
        "back in progress or was reopened. Not automatically wrong — a title "
        "can be reopened after its work went out — but worth knowing before "
        "you approve more on it.",
        "info", rows, total,
    )


def check_uploaded_without_processed(db: Session, scope: Scope) -> CheckResult:
    """Uploads recorded against something with no current processed file."""
    sub = (
        db.query(ProcessedImage.saved_poster_id)
          .filter(ProcessedImage.is_current == 1)
          .distinct()
    )
    q = db.query(UploadTracking).filter(
        UploadTracking.status == "uploaded",
        ~UploadTracking.saved_poster_id.in_(sub),
    )
    # UploadTracking carries its own project_id, so this one scopes directly.
    if scope.project_id:
        q = q.filter(UploadTracking.project_id == scope.project_id)
    total = q.count()
    # Account NAMES, not ids — "poster #12 → Golden Reel" is readable and
    # "poster #12 → account #3" is a number the owner has to translate.
    # Fetched once, because a lookup per row is a query per row.
    names = _account_names(db)
    rows = [
        Finding(f"picture record {ut.saved_poster_id} → "
                f"{names.get(ut.account_id, f'account record {ut.account_id}')}",
                ut.remote_title or "", "/admin/pipeline",
                project=scope.label(ut.project_id))
        for ut in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "upload_no_processed", "Live listings with no processed file on record",
        "The image is on the marketplace but the archive has no current "
        "derivative for it, so you could not re-upload it after a ban "
        "without hunting through folders.\n\n"
        "This is EXPECTED straight after a migration: the upload history "
        "comes from the old tool's own records and needs no files, while "
        "the files themselves live on the storage box, which only the "
        "worker machine can see. Press READ THE STORAGE BOX on the Pipeline "
        "page and most of these should disappear. Whatever is left is "
        "either work the old Photoshop script destroyed — the titles with a "
        "dot in the name — or a record genuinely lost.",
        "warn", rows, total,
    )


def check_unassigned_titles(db: Session, scope: Scope) -> CheckResult:
    """Master rows that were never given a project."""
    # Only meaningful across the whole install: a NULL row IS the default
    # project, so asking about it from inside a project is a contradiction.
    if not scope.all_projects:
        return _skipped(
            "unassigned_titles", "Titles with no project",
            "Only checked across all projects — a title with no project is "
            "treated as the default one, so the question does not arise "
            "inside a single project.")

    total = db.query(func.count(MasterTitle.id)).filter(
        MasterTitle.project_id.is_(None)
    ).scalar() or 0
    rows = []
    if total:
        rows = [Finding(
            f"{total:,} master rows have no project",
            "These are treated as belonging to the default project. The "
            "importer always stamps a project on every row, so this should "
            "be impossible — seeing it means rows arrived by some other "
            "route. Give them a project before a SECOND project's titles go "
            "into the same table, or the two will silently mix.",
            "/admin/master",
        )]
    return _result(
        "unassigned_titles", "Titles with no project",
        "The original import predates projects. Everything treats these as "
        "the default project, so nothing is broken — but the ambiguity should "
        "be resolved before a second niche shares the table.",
        "info", rows, 1 if total else 0,
    )


def check_sheet_columns_all_or_nothing(db: Session, scope: Scope) -> CheckResult:
    """
    Within one project, `search_query` and `marketplace_title` are either on
    EVERY title or on none.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS THE CHECK, AND WHY IT CANNOT BE A TEST
    ════════════════════════════════════════════════════════════════════════
    Both columns are optional and both fall back to the plain title. That is
    what lets an old sheet import untouched — and it is also what makes them
    dangerous, because a sheet that MEANT to carry them and lost them along
    the way fails completely silently. A renamed header, a column dropped
    while editing, a re-export that quietly changed the name: every title
    then searches on the bare name and lists under the worker's name, no
    error anywhere, and the first sign is the listing checker reporting
    healthy listings as missing weeks later.

    A test cannot catch it — the code is correct either way, and a test would
    be written by whoever chose the column names. The state is what is wrong,
    so the state is what gets watched.

    HALF a project filled is the tell. Nobody produces a sheet where some
    rows have a search query and some do not; that only happens when the
    import or the sheet went wrong.
    """
    # Grouped by project because "all or nothing" is a statement about ONE
    # sheet, and one sheet is one project. Asked per project even when the
    # run is scoped, so the query shape does not change between the two.
    totals = dict(
        db.query(MasterTitle.project_id, func.count(MasterTitle.id))
          .filter(scope.titles)
          .group_by(MasterTitle.project_id).all()
    )

    def filled_per_project(column) -> dict:
        return dict(
            db.query(MasterTitle.project_id, func.count(MasterTitle.id))
              .filter(scope.titles, column.isnot(None), column != "")
              .group_by(MasterTitle.project_id).all()
        )

    have_search = filled_per_project(MasterTitle.search_query)
    have_listing = filled_per_project(MasterTitle.marketplace_title)

    rows = []
    for project_id, total in totals.items():
        total = int(total or 0)
        if not total:
            continue
        name = scope.label(project_id) or "this project"
        for label, filled, column in (
            ("search query", int(have_search.get(project_id, 0)),
             "search_query"),
            ("marketplace title", int(have_listing.get(project_id, 0)),
             "marketplace_title"),
        ):
            if filled == 0 or filled == total:
                continue        # all or nothing — the two healthy states
            rows.append(Finding(
                f"{name}: {filled:,} of {total:,} titles have a {label}",
                f"Every title in one project should carry this column or "
                f"none of them should. A partial fill means the sheet lost "
                f"the column part-way, or two sheets were imported with "
                f"different headers. The {total - filled:,} without it will "
                f"quietly fall back to the plain title — no error, wrong "
                f"listing name. Re-import the sheet with the "
                f"`{column}` column present on every row.",
                "/admin/master",
            ))

    return _result(
        "sheet_columns_all_or_nothing",
        "Sheet columns filled on every title or none",
        "The search query and the marketplace name are optional and fall "
        "back to the title. That fallback is what makes a missing column "
        "invisible, so a half-filled project is the only sign there is.",
        "attention", rows, len(rows),
    )


def check_search_phrasings_name_a_place(db: Session, scope: Scope) -> CheckResult:
    """
    Every configured search phrasing must contain {title}.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS WATCHED AS WELL AS REFUSED
    ════════════════════════════════════════════════════════════════════════
    `pipeline.set_setting()` already refuses a phrasing with no placeholder,
    so this state should be impossible. It is watched anyway because the
    refusal is new and the settings table is old: a value written before the
    guard existed, or typed straight into the database, walks past it.

    What the bad state costs is the reason it is worth two rungs. A phrasing
    with no {title} does not fail. It searches the same literal words for
    every place in the catalogue and returns a full grid of real, plausible
    photographs — of somewhere else. The worker sees nothing wrong, saves
    one, and it is paid for, processed, and listed under a place name it has
    nothing to do with. The first person to notice would be a customer.

    Read from the settings the way the app reads them, per project, so an
    override that only exists on one niche is seen exactly as that niche's
    workers would see it.
    """
    from .pipeline import SEARCH_QUERY_KEYS, get_setting

    projects = db.query(Project).filter(Project.is_active == 1)
    if scope.project_id:
        projects = projects.filter(Project.id == scope.project_id)

    rows = []
    for project in projects.all():
        # An external project sends its workers to another site, so its
        # Brave settings govern nothing and a stray value there is clutter,
        # not a fault.
        if project.search_mode != "inpage":
            continue
        for key in SEARCH_QUERY_KEYS:
            raw = str(get_setting(db, key, project=project) or "")
            for line_no, line in enumerate(raw.splitlines(), 1):
                line = line.strip()
                if not line or "{title}" in line or "{artist}" in line:
                    continue
                rows.append(Finding(
                    f"{project.name}: {key} line {line_no} does not say which "
                    f"place to look for — {line!r}",
                    "This phrasing has no {title} in it, so every title in "
                    "the project searches for these same words and brings "
                    "back photographs of somewhere else. Nothing errors and "
                    "the grid looks normal, so nobody would notice. Fix it "
                    "on the Pipeline page under IMAGE SEARCH — for example "
                    "'places to visit in {title}'.",
                    "/admin/pipeline/settings#search",
                ))

    return _result(
        "search_phrasings_name_a_place",
        "Every search phrasing says which place to look for",
        "A phrasing without {title} searches the same words for every title "
        "and returns convincing photographs of the wrong place, with no "
        "error anywhere.",
        "error", rows, len(rows),
    )


def check_prompt_matches_style_toggle(db: Session, scope: Scope) -> CheckResult:
    """
    The prompt and the style-reference switch must agree about how many
    pictures are being sent.

    ════════════════════════════════════════════════════════════════════════
    WHY A HINT RATHER THAN A REFUSAL
    ════════════════════════════════════════════════════════════════════════
    A prompt is prose. Whether it depends on a reference image cannot be
    decided by reading it, so this cannot be a rule that blocks a save —
    that would be a check pretending to know something it does not.

    What it CAN do is spot the two obvious disagreements, and those are the
    ones that cost money:

      · the switch is OFF while the prompt talks about "the first image" —
        there is no first image, so the model reads the instruction against
        the photo itself and produces something nobody asked for
      · the switch is ON while the prompt never mentions a second image —
        a reference is sent that the prompt gives no job to, and the model
        blends two looks

    Neither one fails. Both produce a finished picture, charged for, that
    goes to the review gate looking like an ordinary bad result. Across a
    batch that is real money, and the cause is a switch nobody looked at.

    Deliberately worth checking, never certain: the wording says "worth a
    look", because a prompt could legitimately mention an image in passing.
    """
    from .pipeline import get_setting

    projects = db.query(Project).filter(Project.is_active == 1)
    if scope.project_id:
        projects = projects.filter(Project.id == scope.project_id)

    # Phrases that only make sense when two pictures are sent. Matched on the
    # WORDS a person would write, not on a single token like "image", which
    # appears in almost every prompt ever written about images.
    TWO_PICTURE_WORDS = ("first image", "second image", "1st image",
                         "2nd image", "other image", "reference image")

    rows = []
    for project in projects.all():
        if project.processor != "gpt":
            continue
        prompt = str(get_setting(db, "openai_prompt", project=project) or "")
        uses_style = bool(get_setting(db, "openai_use_style_image", project=project))
        mentions_two = any(w in prompt.lower() for w in TWO_PICTURE_WORDS)

        if mentions_two and not uses_style:
            rows.append(Finding(
                f"{project.name}: the prompt talks about more than one "
                f"picture, but the style reference is switched OFF",
                "Only the worker's photo is being sent, so there is no "
                "'first image' for the prompt to point at. The model will "
                "still produce a picture and you will still be charged for "
                "it. Either switch 'Send the style reference image' back on, "
                "or reword the prompt to describe the look in words.",
                "/admin/pipeline/settings#processing",
            ))
        elif uses_style and not mentions_two:
            rows.append(Finding(
                f"{project.name}: the style reference is switched ON, but "
                f"the prompt never mentions a second picture",
                "The reference is being sent with every request and the "
                "prompt gives it no job, so the model blends two looks and "
                "the result drifts from what the prompt asks for. Either "
                "switch the reference off, or say in the prompt what the "
                "first image is for. Worth a look rather than certainly "
                "wrong — a prompt can refer to the reference in other words.",
                "/admin/pipeline/settings#processing",
            ))

    return _result(
        "prompt_matches_style_toggle",
        "The prompt and the style-reference switch agree",
        "Sending a reference the prompt ignores, or writing a prompt about "
        "an image that is not being sent, produces a paid-for picture that "
        "is quietly wrong rather than an error.",
        "attention", rows, len(rows),
    )


def check_approved_images_have_a_background(db: Session, scope: Scope) -> CheckResult:
    """
    Every APPROVED image made from a transparent generation has a colour.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS WORTH WATCHING WHEN THE STATE IS ALREADY MEANT TO BE SAFE
    ════════════════════════════════════════════════════════════════════════
    The order is supposed to make it impossible: approving is what records
    the colour, and only approved images are released for upload. So an
    approved image without one should not exist.

    It is watched anyway because of HOW it would fail. Nothing errors, no
    upload is refused, no screen turns red — the picture simply ships on
    whatever colour it happened to have, and a semi-transparent sky that
    should have been blue goes to the marketplace looking muddy. It is a
    money defect that looks like a taste defect, and the owner would find it
    by noticing that a poster he liked on screen sells nothing.

    A single row here means someone has added a second way to approve an
    image and it does not set the colour. That is exactly the change nobody
    would think to test.
    """
    rows = []
    q = (db.query(ProcessedImage, MasterTitle)
           .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(scope.titles,
                   ProcessedImage.review_status == "approved",
                   ProcessedImage.master_path.isnot(None),
                   or_(ProcessedImage.background_color.is_(None),
                       ProcessedImage.background_color == "")))
    for processed, title in q.limit(200).all():
        rows.append(Finding(
            f"{title.title}: approved with no background colour recorded",
            "This picture came back from the model with see-through areas, "
            "and nothing says what colour was put behind them. It will "
            "upload on whatever it was last flattened onto, which for a "
            "semi-transparent sky usually means it looks muddy. Send it "
            "back through Approve Artwork and set a colour.",
            "/admin/pipeline/review",
        ))

    return _result(
        "approved_images_have_a_background",
        "Approved artwork says what colour is behind it",
        "A transparent generation must be flattened onto a chosen colour "
        "before it is listed. Nothing errors if it is not — the poster just "
        "ships looking wrong.",
        "error", rows, len(rows),
    )


def check_projects_match_registry(db: Session, scope: Scope) -> CheckResult:
    """
    Every ACTIVE project must be one the code still declares.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    On 2026-09-01 the registry was stripped to a single travel project, and
    the deleted movie project went on appearing on the dashboard, in the
    project switcher, and as somewhere a worker could stand. `sync_projects()`
    only ever created and updated, so removing a spec did nothing whatever to
    a database that already had the row.

    The OWNER found it, by opening the app and seeing a niche he had deleted.
    Nothing mechanical could have: preflight reads source and proves nothing
    is disconnected, and the registry and the database agreeing is a fact
    about DATA, which only a check against the live database can see.

    `sync_projects()` now switches undeclared projects off, so this should
    never fire. That is exactly why it is worth having — it is the invariant
    watching the fix, and it costs one query.
    """
    if not scope.all_projects:
        return _skipped(
            "projects_match_registry", "Projects match the code",
            "Only checked across all projects — this asks whether the whole "
            "registry and the database agree, which is not a question about "
            "any single project.")

    from .pipeline import PROJECT_DEFS

    declared = {spec["slug"] for spec in PROJECT_DEFS}
    stray = [
        p for p in db.query(Project).filter(Project.is_active == 1).all()
        if p.slug not in declared
    ]
    rows = [
        Finding(
            f"'{p.name}' ({p.slug}) is active but not declared in the code",
            "It is visible on the dashboard and a worker can stand in it, "
            "yet PROJECT_DEFS no longer lists it. Startup is supposed to "
            "switch these off, so seeing one means that did not run or did "
            "not finish. Its rows are safe either way.",
            "/admin",
        )
        for p in stray
    ]
    return _result(
        "projects_match_registry", "Projects match the code",
        "Projects are declared in code and reconciled on every boot. An "
        "active project the code has never heard of is one that was deleted "
        "from the registry without the database being told.",
        "warn", rows, len(stray),
    )


def check_claims_by_inactive(db: Session, scope: Scope) -> CheckResult:
    """Titles held by a worker who can no longer log in."""
    q = (
        db.query(MasterTitle, User)
          .join(User, MasterTitle.claimed_by_id == User.id)
          .filter(MasterTitle.status == "in_progress",
                  ((User.is_active == 0) | (User.is_deleted == 1)),
                  scope.titles)
    )
    total = q.count()
    rows = [
        Finding(scope.title_of(mt),
                f"held by {u.username} "
                f"({'deleted' if u.is_deleted else 'disabled'})",
                "/admin/users",
                project=scope.label(mt.project_id))
        for mt, u in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "claims_by_inactive", "Titles held by disabled or deleted workers",
        "Nobody can work on these and nobody else can claim them — they are "
        "stuck out of the queue. Release them from the Users page.",
        "warn", rows, total,
    )


def check_upload_accounts(db: Session, scope: Scope) -> CheckResult:
    """Marketplace accounts that can't actually be used."""
    q = db.query(UploadAccount)
    if scope.project_id:
        # Through the link table: an account shared with another niche must
        # still be checked here, and an earn-only account must not appear in
        # any project's scan.
        q = q.join(AccountProject,
                   AccountProject.account_id == UploadAccount.id
                   ).filter(AccountProject.project_id == scope.project_id)

    rows: list[Finding] = []
    for acct in q.all():
        # A banned account is SUPPOSED to be unusable. Reporting it here
        # every scan would be a permanent false alarm, and a list that always
        # has something in it stops being read.
        if acct.banned_at is not None:
            continue
        problems = []
        if not acct.password_enc:
            problems.append("no stored password")
        if not acct.profile_url:
            problems.append("no profile URL")
        # A daily limit of 0 is NOT a problem: it is how the owner holds an
        # account back for the day (account_quota keeps it). Reporting it
        # here made a deliberate choice read as a fault (v287).
        if problems:
            rows.append(Finding(f"{acct.name} ({acct.email})",
                                ", ".join(problems), "/admin/pipeline",
                                project=scope.label(scope.project_id)))
    return _result(
        "upload_accounts", "Marketplace accounts that can't be used",
        "The uploader will skip these. If an account is meant to be idle, "
        "disable it instead so it doesn't show up here every time. Banned "
        "accounts are excluded — being unusable is the point of them.",
        "warn", rows,
    )


def check_orphaned_bans(db: Session, scope: Scope) -> CheckResult:
    """Banned accounts whose catalogue was never rebuilt anywhere."""
    q = db.query(UploadAccount).filter(UploadAccount.banned_at.isnot(None),
                                       UploadAccount.replaced_by_id.is_(None))
    if scope.project_id:
        q = q.join(AccountProject,
                   AccountProject.account_id == UploadAccount.id
                   ).filter(AccountProject.project_id == scope.project_id)

    rows = []
    for acct in q.all():
        lost = (
            db.query(func.count(UploadTracking.id))
              .filter(UploadTracking.account_id == acct.id,
                      UploadTracking.status == "removed")
              .scalar() or 0
        )
        rows.append(Finding(
            f"{acct.name} — {lost} listing(s) not rebuilt",
            f"banned {acct.banned_at:%Y-%m-%d}: {acct.banned_reason or 'no reason recorded'}",
            "/admin/pipeline/settings#upload",
            project=scope.label(scope.project_id)))

    return _result(
        "orphaned_bans", "Banned accounts whose work was never re-listed",
        "These accounts were closed by the marketplace and their listings "
        "went with them. The images are still in the archive and still cost "
        "you money to make — until they are handed over to a replacement "
        "account they are earning nothing. Use HAND OVER TO… on the Upload "
        "tab.",
        "error", rows,
    )


def check_duplicate_accounts(db: Session, scope: Scope) -> CheckResult:
    """
    Two accounts on one marketplace that are really the same account.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    On 2026-08-25 the history import created a SECOND 'GoldenR T' row on
    FineArtAmerica, because it looked accounts up by the dead legacy
    `project_id` column and the real one — which uses the `account_projects`
    link table and leaves that column NULL — was invisible to it. The
    duplicate carried an invented email address, no artist name, and became
    the only account linked to the movie project. Every nightly earnings read
    then tried to sign in as `unknown@example.com` and failed.

    The import bug is fixed. This check exists because NOTHING WOULD HAVE
    FOUND IT: the owner spotted it on the Earnings page two days later. Both
    rows were individually valid, so no invariant over a single account could
    disagree with anything. Only comparing accounts WITH EACH OTHER shows it.

    Matched on name as well as email, because the two rows of that incident
    did not share an address — inventing one is exactly what went wrong.
    """
    rows = []
    accounts = db.query(UploadAccount).all()

    by_email: dict[tuple, list] = {}
    by_name: dict[tuple, list] = {}
    for a in accounts:
        if a.email:
            by_email.setdefault((a.target_site, a.email.strip().lower()), []).append(a)
        if a.name:
            by_name.setdefault((a.target_site, a.name.strip().lower()), []).append(a)

    seen: set[tuple[int, ...]] = set()
    for (site, email), group in sorted(by_email.items()):
        if len(group) > 1:
            key = tuple(sorted(a.id for a in group))
            seen.add(key)
            rows.append(Finding(
                f"{site}: {len(group)} accounts share {email}",
                f"ids {', '.join(str(a.id) for a in group)} — "
                f"named {', '.join(repr(a.name) for a in group)}",
                "/admin/pipeline/settings#upload"))

    for (site, name), group in sorted(by_name.items()):
        if len(group) > 1 and tuple(sorted(a.id for a in group)) not in seen:
            rows.append(Finding(
                f"{site}: {len(group)} accounts are called '{group[0].name}'",
                " · ".join(f"id={a.id} {a.email or 'no address'}"
                           for a in group),
                "/admin/pipeline/settings#upload"))

    return _result(
        "duplicate_accounts", "The same marketplace account entered twice",
        "One real account should be one row here, however many projects it "
        "serves. Two rows means a daily upload limit the marketplace applies "
        "ONCE gets counted as two, earnings get split across both, and "
        "whichever row holds the wrong password fails every night. Check "
        "which row holds the real address and the artist name, move any "
        "project links onto it, and delete the other.",
        "error", rows,
    )


def check_account_never_read(db: Session, scope: Scope) -> CheckResult:
    """
    An account that has never once been read for earnings since it was made.

    A read that fails today is ordinary — a wall, a dropped session, a site
    having a moment — and the existing cooldown handles it. An account that
    has NEVER succeeded is a different thing entirely: it means the row is
    wrong, not the network. Wrong address, wrong password, or a row nobody
    meant to create.

    Kept separate from "the last read failed" for exactly the reason this
    codebase keeps relearning: two failures that look alike but mean
    different things need two answers. One is weather; this one is a defect.

    Deliberately quiet for the first day, so a genuinely new account you have
    just typed in does not shout before its first scheduled read.
    """
    cutoff = datetime.utcnow() - timedelta(days=1)
    rows = []
    for a in db.query(UploadAccount).filter(
            UploadAccount.banned_at.is_(None)).all():
        if a.created_at and a.created_at > cutoff:
            continue
        ledger = (db.query(func.count(LedgerEntry.id))
                    .filter(LedgerEntry.account_id == a.id).scalar() or 0)
        snaps = (db.query(func.count(MarketplaceSnapshot.id))
                   .filter(MarketplaceSnapshot.account_id == a.id).scalar() or 0)
        if ledger or snaps:
            continue
        rows.append(Finding(
            f"{a.name} ({a.target_site}) has never been read",
            f"created {a.created_at:%Y-%m-%d} · {a.email or 'no address'}",
            "/admin/earnings"))

    return _result(
        "account_never_read", "Accounts that have never reported any money",
        "A read failing today is normal and sorts itself out. An account "
        "that has never succeeded ONCE since it was created is telling you "
        "the row itself is wrong — wrong address, wrong password, or a row "
        "that was created by accident. Nothing else notices, because a "
        "failure that happens every single time looks the same as a failure "
        "that happened once.",
        "error", rows,
    )


def check_upload_project_starved(db: Session, scope: Scope) -> CheckResult:
    """
    An account serving two projects that only ever uploads one of them.

    ════════════════════════════════════════════════════════════════════════
    WHY
    ════════════════════════════════════════════════════════════════════════
    `claim_upload_batch` picks which of an account's projects gets its turn.
    Until 2026-08-27 it took the FIRST one with any work — the comment said
    "whichever has waited longest", but the query it read had no ordering,
    so in practice the project attached first won every time.

    An account serving two projects where one always has work then never
    uploads the other's work AT ALL. The movie project carries a backlog of
    roughly three thousand posters, so "always has work" is its normal
    state, and one FineArtAmerica account is meant to serve both niches
    after migration. Reproduced against a real database before fixing.

    The picker is fixed. This watches for the SYMPTOM rather than the cause,
    because the symptom is what costs money and it would show up whatever
    the reason — a paused project, a quota rule, a future change to the
    rotation. Anything that makes one niche silently stop uploading through
    a shared account looks like this.
    """
    from datetime import timedelta

    cutoff = datetime.utcnow() - timedelta(days=7)
    rows = []

    for account in db.query(UploadAccount).filter(
            UploadAccount.is_enabled == 1).all():
        links = (db.query(AccountProject.project_id)
                   .filter(AccountProject.account_id == account.id).all())
        pids = [p for (p,) in links]
        if len(pids) < 2:
            continue                       # one project cannot starve another

        waiting, served = [], []
        for pid in pids:
            queued = (db.query(func.count(UploadTracking.id))
                        .filter(UploadTracking.account_id == account.id,
                                UploadTracking.project_id == pid,
                                UploadTracking.status.in_(("pending", "failed")))
                        .scalar() or 0)
            recent = (db.query(func.count(UploadTracking.id))
                        .filter(UploadTracking.account_id == account.id,
                                UploadTracking.project_id == pid,
                                UploadTracking.uploaded_at.isnot(None),
                                UploadTracking.uploaded_at >= cutoff)
                        .scalar() or 0)
            if queued and not recent:
                waiting.append((pid, queued))
            if recent:
                served.append((pid, recent))

        # Only interesting when one project is being served and another is
        # not. Both idle is a quiet week; both busy is working correctly.
        if waiting and served:
            for pid, queued in waiting:
                name = scope.label(pid) or f"project {pid}"
                other = ", ".join(f"{scope.label(p) or p} ({n})" for p, n in served)
                rows.append(Finding(
                    f"{account.name}: {name} has {queued} upload(s) waiting "
                    f"and none sent in 7 days",
                    f"the same account uploaded for {other} in that time",
                    "/admin/pipeline/settings#upload"))

    return _result(
        "upload_project_starved", "One niche not uploading through a shared account",
        "This account serves more than one project. One of them has work "
        "queued and has sent nothing for a week, while another has been "
        "uploading through the same account. That is what it looks like "
        "when the rotation always picks the same project — the queued work "
        "is never wrong, it is simply never reached.",
        "error", rows,
    )


def check_unclassified_ledger_rows(db: Session, scope: Scope) -> CheckResult:
    """
    Money rows we stored but could not name.

    ════════════════════════════════════════════════════════════════════════
    WHY
    ════════════════════════════════════════════════════════════════════════
    `classify()` maps a marketplace's Type column onto sale / payment /
    refund, and anything it does not recognise becomes 'other'. Keeping the
    row was the right call — an unknown row we can see beats a wrong one we
    cannot — but everything downstream selects BY TYPE, so an 'other' row
    was counted nowhere.

    MEASURED 2026-08-27: one row did exactly that. FineArtAmerica recorded a
    $6.00 debit against "Highlander - 1986 A - T-Shirt - Navy - Medium" with
    a word `classify()` does not know. It fell out of the balance, the
    Earnings page reported GoldenR T as $6.00 short, and it said rows were
    MISSING and to press READ NOW — a diagnosis that was wrong, for a row
    that was already stored.

    The arithmetic is fixed: totals now sum credit minus debit across every
    row, so an unnameable row still lands in the right place. What is still
    lost is the LABEL — such a row is absent from REFUNDED and from WHAT
    SOLD, and nothing would say so.

    That is what this reports. It is not an error, it is a gap in our
    vocabulary, and the fix is one word added to `classify()` — which needs
    `raw_type`, now stored for exactly this reason.
    """
    rows = []
    try:
        entries = (db.query(LedgerEntry)
                     .filter(LedgerEntry.entry_type == "other")
                     .order_by(LedgerEntry.occurred_at.desc())
                     .limit(50).all())
    except Exception as e:
        return _result(
            "unclassified_ledger", "Money rows we could not name",
            "This check could not run.", "warn",
            [Finding("The check itself failed", str(e), "/admin/earnings")])

    for r in entries:
        amount = (r.debit or "0").strip() or "0"
        if amount in ("0", "0.0", "0.00"):
            amount = (r.credit or "0").strip() or "0"
        if amount in ("0", "0.0", "0.00"):
            continue                      # a zero row costs nothing either way
        rows.append(Finding(
            f"{r.marketplace}: ${amount} on {r.occurred_at:%Y-%m-%d} "
            f"is of a kind we do not recognise",
            (f"they called it {r.raw_type!r} · " if getattr(r, "raw_type", None)
             else "their word for it was not recorded · ")
            + (r.description or "")[:70],
            "/admin/earnings"))

    return _result(
        "unclassified_ledger", "Money rows we could not name",
        "The amount is counted correctly in the balance — totals add up "
        "credits minus debits across every row, whatever it is called. But "
        "a row we cannot name is left out of REFUNDED and WHAT SOLD, "
        "because those pick rows by type. Tell Claude the word the "
        "marketplace uses and it becomes one line in classify().",
        "warn", rows,
    )


def check_earnings_retry_gave_up(db: Session, scope: Scope) -> CheckResult:
    """
    Accounts today's read never managed to read, after retrying stopped.

    ════════════════════════════════════════════════════════════════════════
    WHY A MECHANISM THAT GIVES UP QUIETLY NEEDS A WATCHER
    ════════════════════════════════════════════════════════════════════════
    The retry is deliberately bounded: a few hours after the scheduled read
    it stops trying until tomorrow, so a marketplace that is refusing us is
    not knocked on all night. That is the right behaviour and it has one
    cost — when it gives up, nothing says so. The screen looks the same as a
    day where every account reported zero.

    For a snapshot marketplace that is not a cosmetic difference. TeePublic
    publishes a running total and nothing else, so a day with no reading is
    merged into the next one and the two can never be separated afterwards.
    A week of silent give-ups is a week of figures that cannot be rebuilt
    from anything.

    Only fires once the window has closed, so an account still waiting for
    its cooldown is not reported as a failure while it is working normally.
    """
    from .earnings import service as earnings

    try:
        state = earnings.retry_state(db)
    except Exception as e:
        # A watcher that throws is a watcher that is not watching. Say so
        # rather than letting the whole Diagnostics page fail.
        return _result(
            "earnings_retry_gave_up", "Accounts today's earnings read never got",
            "This check could not run, so nothing is watching the earnings "
            "retry right now.", "error",
            [Finding("The check itself failed", str(e), "/admin/earnings")])

    rows = [
        Finding(f"{e['name']} ({e['site']}) was not read today",
                e["reason"] or "no reason recorded",
                "/admin/earnings")
        for e in state.get("gave_up", [])
    ]

    return _result(
        "earnings_retry_gave_up", "Accounts today's earnings read never got",
        "The nightly read tried these and gave up for the day. On a site "
        "that only publishes a running total, today's earnings are now "
        "merged into tomorrow's figure and cannot be separated again. Press "
        "READ NOW if the cause has passed, or open the account's Chrome "
        "profile and sign in by hand if it says signed out.",
        "warn", rows,
    )


def check_orphaned_upload_rows(db: Session, scope: Scope) -> CheckResult:
    """
    Queued uploads whose marketplace account no longer exists.

    Work is only ever handed out by walking the list of live accounts, so a
    row pointing at a deleted account can never be claimed by anything. The
    design sits at 'uploading' on the funnel and waits forever.

    Deleting an account now releases these, so this should only ever find
    rows created before that fix. It stays because the state is cheap to
    detect and impossible to notice by eye.
    """
    live = {i for (i,) in db.query(UploadAccount.id).all()}
    q = (
        db.query(UploadTracking, MasterTitle.title)
          .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(UploadTracking.status.in_(("pending", "uploading", "failed")))
    )
    if scope.project_id:
        q = q.filter(UploadTracking.project_id == scope.project_id)

    rows = [
        Finding(title or f"poster {t.saved_poster_id}",
                f"queued against account record {t.account_id}, which no longer exists",
                "/admin/pipeline/settings#upload",
                project=scope.label(t.project_id))
        for t, title in q.all() if t.account_id not in live
    ]

    return _result(
        "orphaned_upload_rows", "Uploads queued against a deleted account",
        "These images were waiting to go to a marketplace account that has "
        "since been deleted, so nothing will ever pick them up. Add the "
        "replacement account and press REQUEUE BACK CATALOGUE on the Upload "
        "tab to put them back in the queue.",
        "error", rows,
    )


def check_open_revisions_on_deleted(db: Session, scope: Scope) -> CheckResult:
    """
    Change requests still open against a poster that's already gone.

    Since round 12 (2026-09-13) this state is IMPOSSIBLE by design, so any
    hit is a real defect: a worker delete resolves its flags on the way
    out, and a grid swap moves them onto the successor image. Between
    rounds 11 and 12 the delete flow deliberately parked flags on deleted
    posters, which put this check at odds with normal operation — a red
    light on the designed path. Rows from that window read as findings
    here until approved once by hand, which is correct: they really are
    waiting on nothing.
    """
    q = (
        db.query(Revision, SavedPoster)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(Revision.status.in_(("open", "awaiting_approval")),
                  SavedPoster.deleted_at.isnot(None),
                  scope.posters)
    )
    total = q.count()
    rows = [
        Finding(f"change request {rev.id} on deleted picture record {sp.id}",
                rev.comment or "", "/admin/revisions",
                project=scope.label(_project_of(db, sp)))
        for rev, sp in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "revisions_on_deleted", "Change requests on deleted work",
        "The worker can never resolve these — the file is gone. They also "
        "block payment for it indefinitely. Close them from the Changes "
        "Requested page.",
        "error", rows, total,
    )


def check_closed_flags_stay_closed(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a change request the admin closed stays closed.

    Closing sets `resolved_at`; every admin path that re-opens a flag starts
    from "awaiting approval", which never has one. Until v273 the worker's
    "send with no change" flipped ANY flag, so a closed one could come back
    as "awaiting approval" and hold its picture's pay and painting again.
    The endpoint now takes only open flags; this watches every other path.
    """
    q = (
        db.query(Revision, SavedPoster)
          .join(SavedPoster, Revision.saved_poster_id == SavedPoster.id)
          .filter(Revision.status != "resolved",
                  Revision.resolved_at.isnot(None),
                  scope.posters)
    )
    total = q.count()
    rows = [
        Finding(f"change request {rev.id} on picture record {sp.id}",
                f"was closed, and is now '{rev.status}'", "/admin/revisions",
                project=scope.label(_project_of(db, sp)))
        for rev, sp in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "closed_flags_stay_closed",
        f"{total} closed change request(s) came back open"
        if total else "Every closed change request is still closed",
        "You closed these, but they are open again. They hold the picture's "
        "pay and painting until you close them again on the Changes "
        "Requested page.",
        "warn" if total else "ok", rows, total,
    )


def check_pending_titles_are_clean(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a title waiting in the pool carries nothing of the last
    worker who had it — no claim, no start time, no frozen save date or
    folder.

    Deleting the last picture put a title back to "pending" but kept its
    start time, save date and folder. The next worker could not RETURN
    UNWORKED it (that needs no start time), and his save was filed under
    the first worker's date, which can be in a period already paid. Since
    v278 delete_poster resets it whole; this watches every other path.
    """
    q = (
        db.query(MasterTitle)
          .filter(MasterTitle.status == "pending",
                  or_(MasterTitle.claimed_by_id.isnot(None),
                      MasterTitle.started_at.isnot(None),
                      MasterTitle.original_save_date.isnot(None)),
                  scope.titles)
    )
    total = q.count()
    rows = [
        Finding(scope.title_of(t),
                f"title record {t.id} is waiting in the pool but still carries "
                f"{t.claimed_by_name or 'a worker'}'s start"
                + (f" (save date {t.original_save_date})" if t.original_save_date else ""),
                "/admin/master?q=" + (t.title or ""),
                project=scope.label(t.project_id))
        for t in q.limit(MAX_ROWS).all()
    ]
    return _result(
        "pending_titles_are_clean",
        f"{total} title(s) in the pool still carry an earlier worker's start"
        if total else "Every title in the pool starts clean",
        "These titles are waiting for a worker, but they still hold the date "
        "and folder of the last one. The next worker's picture would be "
        "filed under that old date. Tell me the title numbers and I will "
        "clear them.",
        "warn" if total else "ok", rows, total,
    )


def check_style_picture_is_there(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a project set to send a style picture has that picture on
    the server.

    A missing one used to fail every photo of a send for good (attempts
    999), each recorded as that photo's own fault. Since v279 the painting
    loop asks `gpt_images.settings_problem` first and sends nothing while
    it answers; this says so here, where the owner looks.
    """
    from . import gpt_images as G
    from .pipeline import step2_active
    q = db.query(Project).filter(Project.is_active == 1, Project.processor == "gpt")
    if scope.project_id:
        q = q.filter(Project.id == scope.project_id)
    rows = []
    for p in q.all():
        for stage in ((1, 2) if step2_active(db, p) else (1,)):
            problem = G.settings_problem(db, p, stage=stage)
            if problem:
                rows.append(Finding(f"{p.name}, step {stage}", problem,
                                    "/admin/pipeline", project=scope.label(p.id)))
    return _result(
        "style_picture_is_there",
        f"{len(rows)} step(s) are set to send a style picture that is missing"
        if rows else "Every style picture that is used is on the server",
        "Painting is held back for these steps until the picture is uploaded "
        "again on the Pipeline page, or the setting that sends it is "
        "switched off. No photo is marked failed meanwhile.",
        "error" if rows else "ok", rows,
    )


def check_duplicate_hashes(db: Session, scope: Scope) -> CheckResult:
    """The identical file saved more than once."""
    dupes = (
        db.query(SavedPoster.content_hash, func.count(SavedPoster.id))
          .filter(SavedPoster.content_hash.isnot(None),
                  SavedPoster.deleted_at.is_(None),
                  scope.posters)
          .group_by(SavedPoster.content_hash)
          .having(func.count(SavedPoster.id) > 1)
          .limit(MAX_ROWS)
          .all()
    )
    rows = []
    for h, n in dupes:
        pairs = (
            db.query(SavedPoster, MasterTitle)
              .join(MasterTitle, MasterTitle.id == SavedPoster.master_title_id)
              .filter(SavedPoster.content_hash == h,
                      SavedPoster.deleted_at.is_(None),
                      scope.titles)
              .order_by(SavedPoster.original_save_date.asc(), SavedPoster.id.asc())
              .limit(6)
              .all()
        )
        # Named by TITLE and DAY, never by the picture's record number: the
        # zoom prints the title's sheet number ("142. Yellowstone"), so a
        # bare "#142" here read as that title and sent the owner to the
        # wrong place (2026-09-27). Each picture gets its own OPEN button
        # straight to its worker-day with the zoom open on it, because the
        # two copies usually live on different days.
        def _name(sp, mt):
            if mt is None:
                return sp.filename
            return (f"{mt.external_id}. {mt.title}"
                    if mt.external_id is not None else mt.title)
        rows.append(Finding(
            f"{n} identical pictures: "
            + " and ".join(_name(sp, mt) for sp, mt in pairs[:2])
            + ("" if n <= 2 else f" and {n - 2} more"),
            " · ".join(f"{_name(sp, mt)} — {sp.username}, saved "
                       f"{sp.original_save_date}" for sp, mt in pairs),
            links=[{"label": f"OPEN {_name(sp, mt)}",
                    "url": (f"/admin/browse?worker={sp.username}"
                            f"&date={sp.original_save_date}&open={sp.id}")}
                   for sp, mt in pairs],
        ))
    return _result(
        "duplicate_hashes", "Byte-identical files saved more than once",
        "The exact same picture file saved under two titles. Sometimes that "
        "is fine (two titles that really share one view); usually one of the "
        "two needs its own picture, and the worker was paid twice. Each OPEN "
        "button takes you to that picture's day with it already zoomed in.",
        "info", rows,
    )




# ════════════════════════════════════════════════════════════════════════════
#  LISTING HEALTH — INVARIANTS
# ════════════════════════════════════════════════════════════════════════════
#
# These assert about STATE, not about flow, and that is the whole point.
#
# A design switched off and never switched back on is a live listing earning
# nothing. It happened for real on 2026-08-24: a deactivate stage ended when
# the FIRST of two accounts reported, the run moved on, and 178 designs were
# left off with nothing on any screen saying so. It was noticed by eye,
# because a number on the page was going up instead of down.
#
# The bug is fixed. These checks exist because the NEXT one of that shape
# will be different, and none of them require anyone to have imagined it:
# they simply ask whether something that must be true still is.
#
# Marketplace-level, so they ignore `scope` — a design belongs to an ACCOUNT,
# and an account may serve several projects or none.

def check_unpayable_but_counted(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a poster shown as UNPAID must be one that can actually be paid.

    ════════════════════════════════════════════════════════════════════════
    THE INCIDENT, 2026-08-25
    ════════════════════════════════════════════════════════════════════════
    The Payments screen counted "21 unpaid posters from previous days" and
    one of them — saved 2026-05-18 — could never be paid, because the OWNER
    had added it himself and admin-added posters are deliberately excluded
    from pay. Clicking it totalled nothing. It had been doing that for
    months and the only symptom was a number that would not go away.

    Two queries carried their own copies of "what counts", and one had an
    exclusion the other lacked. `payments.payable_criteria` is now the single
    definition, which makes the mismatch impossible rather than detectable.

    This check remains because the failure is about STATE — a poster in one
    list and not the other — so it holds for any future divergence, including
    one that arrives by a route nobody has thought of. And because the thing
    it protects is money owed to a person, which is the last place to rely on
    somebody remembering a rule.
    """
    from .payments import payable_criteria
    from .models import Revision

    rows = []
    for worker in db.query(User).filter(User.role == "worker").all():
        payable = {r[0] for r in db.query(SavedPoster.id).filter(
            *payable_criteria(worker.id)).all()}
        # Everything the OLD, looser rule would have counted.
        counted = {r[0] for r in db.query(SavedPoster.id).filter(
            SavedPoster.user_id == worker.id,
            SavedPoster.deleted_at.is_(None)).all()}
        stuck = counted - payable
        if not stuck:
            continue
        rows.append(Finding(
            f"{worker.username}: {len(stuck)} poster(s) can never be paid",
            "added by an admin, so excluded from pay — they must not appear "
            "in any unpaid total",
            "/admin/payments",
        ))

    return _result(
        "unpayable_but_counted", "Posters counted as unpaid that cannot be paid",
        "These posters were added by an admin rather than saved by the "
        "worker, so the payment run will never include them. If a screen is "
        "showing them as owed, that number can never reach zero.",
        "warn", rows,
    )


def check_listing_sweep_believable(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a listing check that found almost nothing is a broken check.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS AN INVARIANT AND NOT A NICETY
    ════════════════════════════════════════════════════════════════════════
    Every listing address is built from an artist name typed in by hand. One
    wrong character and EVERY listing on that account returns 404 — and the
    screen would report thousands of copyright takedowns, confidently, with
    nothing to suggest it was nonsense. The owner cannot read the database;
    a confidently wrong screen is the most expensive thing this system can
    produce.

    So the claim "most of an account's catalogue has vanished" has to earn
    itself. Stated about STATE — what the rows now say — rather than about
    the sweep that produced them, so it holds however they got that way,
    including a route nobody has thought of.

    It deliberately does not assert which explanation is right. An account
    really can lose everything: that is what a ban looks like. Opening one
    address settles it in ten seconds, so the finding says to do that.

    The sweep itself already stops when this trips, so a finding here means
    either that guard was bypassed or the rows were left behind by an older
    sweep. Both are worth seeing.
    """
    from . import listing_check as LC
    from .models import UploadTracking

    rows = []
    for account in LC.ready(db)[0]:
        checked = (db.query(UploadTracking)
                     .filter(UploadTracking.account_id == account.id,
                             UploadTracking.listing_checked_at.isnot(None))
                     .all())
        if len(checked) < 20:
            continue
        # NO_PAGE, not gone. A 410 means the listing really was removed and
        # every one of those is true — an account emptied by a ban would be
        # all 410s. A 404 means no page ever existed at that address, and a
        # whole account of those means we are building addresses nobody
        # could have visited.
        gone = sum(1 for r in checked if r.listing_status == "no_page")
        if gone / len(checked) < 0.5:
            continue
        rows.append(Finding(
            f"{account.name}: {gone} of {len(checked)} addresses have NO PAGE",
            f"artist name on file is '{account.artist_name}'",
            "/admin/listings",
        ))

    return _result(
        "listing_sweep_believable", "A listing check nobody should believe",
        "The marketplace says no page has EVER existed at these addresses — "
        "which is different from saying the listings were removed, and it "
        "distinguishes the two. So this is almost certainly the artist name "
        "being spelled differently there than it is here. Fix it on the "
        "Listing check tab and sweep again before treating any of it as "
        "missing.",
        "warn", rows,
    )


def expected_agent_version() -> Optional[str]:
    """
    What version of the worker agent this release ships.

    READ OUT OF `worker_service/agent.py` rather than copied into a constant
    here. Two copies of one fact are two chances to drift, and the copy that
    breaks is always the newer one, silently — which is precisely the defect
    this whole check exists to catch, so having it in two places would be
    absurd.
    """
    try:
        source = (BASE_DIR / "worker_service" / "agent.py").read_text(
            encoding="utf-8")
    except OSError:
        return None
    found = re.search(r'^AGENT_VERSION\s*=\s*"([^"]+)"', source, re.M)
    return found.group(1) if found else None


def check_worker_agent_current(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: the worker machine runs the agent this release ships.

    ════════════════════════════════════════════════════════════════════════
    A FOLDER COPY HAS NO CONFIRMATION
    ════════════════════════════════════════════════════════════════════════
    Deploying updates the server. The worker machine is updated by copying
    `worker_service\\` across by hand, and nothing anywhere says whether that
    happened. So the machine can quietly keep running last week's code while
    the site shows a fresh version number, and the symptom arrives days
    later as a job failing for a reason that was fixed.

    It bit twice in one week: the folder went two releases without its
    version being bumped, so the number that was supposed to answer this
    question read the same either way.

    The version is what the MACHINE says about itself on every handshake,
    against what this release ships. Same shape as every other check worth
    having — one number from outside our own assumptions.
    """
    expected = expected_agent_version()
    nodes = db.query(WorkerNode).filter(WorkerNode.is_enabled == 1).all()

    if expected is None:
        return _result("worker_agent_current",
                       "Cannot tell which agent version this release ships",
                       "worker_service/agent.py is not readable from the "
                       "server, so there is nothing to compare against.",
                       "warn", [], 0)
    if not nodes:
        return _result("worker_agent_current", "No worker machine is enabled",
                       "Nothing to check. Processing and every upload happen "
                       "on that machine, so this is worth knowing on its "
                       "own.", "warn", [], 0)

    stale = [n for n in nodes if (n.agent_version or "") != expected]
    rows = [Finding(n.name,
                    f"reports {n.agent_version or 'nothing yet'}, "
                    f"this release ships {expected}",
                    "/admin/pipeline")
            for n in stale]
    return _result(
        "worker_agent_current",
        f"{len(stale)} worker machine(s) are running an older agent"
        if stale else f"The worker machine is running agent {expected}",
        "Copy the worker_service folder across again and restart the agent. "
        "Until then that machine is running older code, and a fix you "
        "deployed has not reached the half of the system that does the "
        "Photoshop, the uploading and the marketplace reading.",
        "error" if stale else "ok", rows, len(stale),
    )


def check_two_current_images(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a poster has at most ONE current processed image.

    `is_current` is what the uploader reads to decide which file to send. If
    two rows claim it, which image reaches the marketplace depends on the
    order a query happens to return — so the same poster could list
    differently on two accounts, and nothing would ever say so.

    Cheap to check and it holds against every path that writes one, not
    just the one that made it necessary: reprocessing after a script change,
    the pipeline's own upload, and now the archive index reading the storage
    box. Those last two can race if two walks are started at once, which is
    why only one is allowed to run — this is the net under that.
    """
    rows_q = (db.query(ProcessedImage.saved_poster_id,
                       func.count(ProcessedImage.id).label("n"))
                .filter(ProcessedImage.is_current == 1)
                .group_by(ProcessedImage.saved_poster_id)
                .having(func.count(ProcessedImage.id) > 1))
    found = rows_q.limit(MAX_ROWS).all()
    total = len(rows_q.all())

    rows = [Finding(f"picture record {poster_id}",
                    f"{n} images all marked current", "/admin/pipeline")
            for poster_id, n in found]
    return _result(
        "two_current_images",
        f"{total} poster(s) have more than one current image"
        if total else "Every poster has at most one current image",
        "The uploader picks whichever the database hands it first, so the "
        "same poster could go to two marketplaces looking different. Tell "
        "whoever built the step that created the second one — this state is "
        "supposed to be impossible.",
        "error" if total else "ok", rows, total,
    )


def check_generations_share_a_file(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: two generations of one poster must not point at one file.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS NOT OBVIOUS
    ════════════════════════════════════════════════════════════════════════
    Rerunning a poster kept the old ProcessedImage ROW and set
    `is_current = 0`, with a comment in two places saying the rejected
    picture was "superseded, never deleted". The filename it pointed at had
    no generation number in it, so the rerun wrote the new picture straight
    over the old one. The row survived; the picture did not. Nothing
    disagreed with anything, because our records only ever described
    themselves — the two rows are perfectly consistent and both correct
    about a file that holds one image.

    It only became visible when the owner asked to CHOOSE between
    generations (2026-09-09), at which point picking "v1" would have shown
    him v2. Fixed at the source: `storage_path_for` now puts the generation
    in the name, so v2 lands beside v1 instead of on top of it.

    This is the net under that fix. It is stated about STATE — two rows, one
    path — so it holds whatever future code writes an image, including code
    nobody has thought of yet.

    Rows already in the archive from before the fix will show up here, and
    that reading is honest: those older pictures really are gone.
    """
    dup_q = (db.query(ProcessedImage.saved_poster_id,
                      ProcessedImage.storage_path,
                      func.count(ProcessedImage.id).label("n"))
               # Rows whose print file has not been BUILT yet all carry an
               # empty path, and empty is not a collision — it is the absence
               # of one. Without this every poster waiting for approval would
               # be reported as sharing a file with its own siblings.
               .filter(ProcessedImage.storage_path.isnot(None),
                       ProcessedImage.storage_path != "",
                       # A quote re-render REPLACES its files on purpose (export.py's
                       # layout keeps the number and the folder; the owner only ever
                       # picks the newest). Not a loss: 182 false findings, 2026-12-12.
                       or_(ProcessedImage.project_id.is_(None),
                           ~ProcessedImage.project_id.in_(
                               db.query(Project.id).filter(
                                   Project.processor.in_(_prerendered())))))
               .group_by(ProcessedImage.saved_poster_id,
                         ProcessedImage.storage_path)
               .having(func.count(ProcessedImage.id) > 1))
    found = dup_q.limit(MAX_ROWS).all()
    total = len(dup_q.all())

    rows = [Finding(f"picture record {poster_id}",
                    f"{n} generations all stored at {path}",
                    "/admin/pipeline/review")
            for poster_id, path, n in found]
    return _result(
        "generations_share_a_file",
        f"{total} poster(s) have generations sharing one file"
        if total else "Every generation has its own file",
        "Each of these posters was generated more than once and every "
        "attempt was written to the same place, so only the newest picture "
        "still exists — the older rows point at it too. Anything from "
        "before 2026-09-09 is history and cannot be recovered; a NEW one "
        "means something started writing images without a generation "
        "number again, which is supposed to be impossible.",
        "warn" if total else "ok", rows, total,
    )


def check_live_titles_are_unique_per_account(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no two LIVE listings on one account share a name.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    FineArtAmerica spends a title name for the life of the account. To re-send
    a recalled title we mark it ourselves with the next letter — "Kyoto",
    then "Kyoto B", then "Kyoto C" — so the marketplace never renumbers it and
    the stored name always equals the live one (see render_remote_title and
    SavedPoster.times_listed). If that letter ever FAILS to advance, two sends
    would land on the same name: FAA would rename the second to "Kyoto #2",
    its address would be one we never computed, and the listing check would
    read the first as missing for ever.

    This is stated about STATE — two uploaded rows on one account with one
    name — so it holds whatever future code writes a title, and it needs no
    knowledge of how the letter is chosen. Two different titles that fold to
    the same name are a separate finding (check_titles_collide_after_folding);
    this one is about the SAME name going live twice on one account.
    """
    name = func.lower(func.trim(UploadTracking.remote_title))
    dup_q = (db.query(UploadTracking.account_id, name.label("nm"),
                      func.count(UploadTracking.id).label("n"))
               .filter(UploadTracking.status == "uploaded",
                       UploadTracking.remote_title.isnot(None),
                       func.trim(UploadTracking.remote_title) != "")
               .group_by(UploadTracking.account_id, name)
               .having(func.count(UploadTracking.id) > 1))
    if scope.project_id:
        dup_q = dup_q.filter(UploadTracking.project_id == scope.project_id)
    found = dup_q.limit(MAX_ROWS).all()
    total = len(dup_q.all())

    names = _account_names(db)
    rows = [Finding(f"{names.get(acct, f'account record {acct}')} · \"{nm}\"",
                    f"{n} live listings share this exact name",
                    "/admin/pipeline")
            for acct, nm, n in found]
    return _result(
        "live_titles_unique_per_account",
        f"{total} account(s) have a name live twice"
        if total else "Every live listing on each account has its own name",
        "Two listings on one account went up under the same name. The "
        "marketplace renames the second to \"Name #2\", which lives at an "
        "address we never computed, so the listing check reads the first as "
        "missing. This should be impossible: a re-sent title is given the "
        "next letter automatically. A finding here means that letter did not "
        "advance — worth a look before the next upload run.",
        "warn" if total else "ok", rows, total,
    )


def check_needs_revision_matches_open_flags(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: MasterTitle.needs_revision agrees with the live Revision rows.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS
    ════════════════════════════════════════════════════════════════════════
    Three title-level "flag" indicators — the Title List pill/tint, the Worker
    Images title outline, and the worker dashboard pill — all read ONE stored
    0/1 column, needs_revision, NOT the live revision rows. That column is kept
    in step BY HAND: every approve, reject, delete and unflag path recomputes
    it. Anything kept in step by hand can drift, and this one drifts in the way
    the owner reported on 2026-09-17: "I approve it and it still shows flagged."
    A stale 1 leaves the red tag lit with no open flag behind it. The opposite
    drift — an open flag while the column reads 0 — HIDES a real flag from
    those same tags.

    This is stated about STATE (the column versus the live rows), so it holds
    whatever code writes either side, and it is the watcher that would have
    caught this class without the owner noticing first. Live = a Revision whose
    status is 'open' or 'awaiting_approval' on a poster that is not soft-deleted.
    """
    flagged_ids = set(
        r[0] for r in db.query(MasterTitle.id)
                        .filter(scope.titles, MasterTitle.needs_revision == 1).all()
    )
    active_ids = set(
        r[0] for r in (
            db.query(SavedPoster.master_title_id)
              .join(MasterTitle, MasterTitle.id == SavedPoster.master_title_id)
              .join(Revision, Revision.saved_poster_id == SavedPoster.id)
              .filter(scope.titles,
                      SavedPoster.deleted_at.is_(None),
                      Revision.status.in_(("open", "awaiting_approval")))
              .distinct().all()
        )
    )
    stale  = flagged_ids - active_ids     # tag lit, nothing behind it
    hidden = active_ids - flagged_ids     # a real flag the tag does not show
    ids = list(stale | hidden)
    names: dict[int, tuple[str, Optional[int]]] = {}
    if ids:
        for tid, title, year, pid in db.query(
                MasterTitle.id, MasterTitle.title, MasterTitle.year,
                MasterTitle.project_id).filter(MasterTitle.id.in_(ids)).all():
            names[tid] = (f"{title} ({year})" if year else (title or ""), pid)

    rows = []
    for tid in stale:
        nm, pid = names.get(tid, (f"title record {tid}", None))
        rows.append(Finding(nm, "still marked flagged, but no open flag remains",
                            None, scope.label(pid)))
    for tid in hidden:
        nm, pid = names.get(tid, (f"title record {tid}", None))
        rows.append(Finding(nm, "has an open flag its title tag is not showing",
                            None, scope.label(pid)))
    total = len(stale) + len(hidden)
    return _result(
        "needs_revision_matches_open_flags",
        f"{total} title(s) whose flag tag disagrees with their flags"
        if total else "Every title's flag tag matches its open flags",
        "The red \"flag\" tag on the Title List, the Worker Images title "
        "outline and the worker dashboard all read one stored yes/no on the "
        "title, kept in step by hand. A title listed here has that stored flag "
        "set the wrong way. Either it still reads flagged after the last flag "
        "was resolved, so the tag lingers with nothing behind it — which is "
        "what \"I approved it and it still shows flagged\" looks like — or it "
        "has a live flag the tag is not showing at all. Every approve, reject, "
        "delete and unflag path is meant to keep these two in step.",
        "warn" if total else "ok", rows[:MAX_ROWS], total,
    )


def check_finished_titles_hold_no_unseen_replacement(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no finished (complete) title holds a picture that replaced one you flagged or had looked
    at, which you have not seen — utils.pictures_awaiting_your_look.

    Since 2026-09-27 the worker's DONE cannot complete such a title; it
    waits on Changes Requested. So a title listed here either slipped
    through BEFORE that fix, or reached "complete" through some door that
    does not ask the question. Either way the picture went on unseen, and
    the fix is to look at it on Worker Images (pressing the keep key marks
    it seen) or flag it.

    Candidates are narrowed by SQL first — titles with a deletion record,
    titles holding both a picture you looked at and one you have not, or a
    swapped file — so this never runs the per-title question over the
    whole catalogue.
    """
    from .utils import pictures_awaiting_your_look
    # Candidates follow the marks in pictures_awaiting_your_look: a flagged
    # picture that was taken off the title (by anyone), a rejected
    # completion, a reviewed picture, a swapped file. Until 2026-09-29 this
    # list carried its own narrower copy of mark (a) — worker deletions
    # only — so it could not see Atlanta even once the rule was widened.
    cand = set(r[0] for r in (
        db.query(SavedPoster.master_title_id)
          .join(Revision, Revision.saved_poster_id == SavedPoster.id)
          .filter(SavedPoster.deleted_at.isnot(None),
                  Revision.resolved_at.isnot(None))
          .distinct().all()))
    cand |= set(r[0] for r in (
        db.query(MasterTitle.id)
          .filter(MasterTitle.completion_rejected_at.isnot(None)).all()))
    # A title with a picture you looked at AND a live picture you have not
    # (the reopen-and-add / reopen-and-swap cases) — intersected so the
    # per-title question only runs where it can possibly answer yes.
    looked = set(r[0] for r in (
        db.query(SavedPoster.master_title_id)
          .filter(SavedPoster.reviewed_at.isnot(None)).distinct().all()))
    unlooked = set(r[0] for r in (
        db.query(SavedPoster.master_title_id)
          .filter(SavedPoster.deleted_at.is_(None),
                  SavedPoster.reviewed_at.is_(None),
                  SavedPoster.added_by.is_(None)).distinct().all()))
    cand |= (looked & unlooked)
    cand |= set(r[0] for r in (
        db.query(SavedPoster.master_title_id)
          .filter(SavedPoster.review_voided_at.isnot(None)).distinct().all()))
    rows = []
    if cand:
        titles = (db.query(MasterTitle)
                    .filter(MasterTitle.id.in_(list(cand)), scope.titles,
                            # A title keeps status "complete" while its
                            # pictures are painted and uploaded — that
                            # progress lives on MasterTitle.pipeline_status.
                            MasterTitle.status == "complete")
                    .all())
        for t in titles:
            unseen = pictures_awaiting_your_look(db, t.id)
            if not unseen:
                continue
            sp = unseen[0]
            rows.append(Finding(
                what=f"title {t.external_id} {t.title} — {len(unseen)} picture(s) you have not seen",
                detail=f"{sp.username}, filed under {sp.original_save_date}"
                       f"{' · already ' + sp.pipeline_status if sp.pipeline_status else ''}",
                link=(f"/admin/browse?worker={sp.username}"
                      f"&date={sp.original_save_date}&open={sp.id}"),
                project=scope.label(t.project_id),
            ))
    total = len(rows)
    return _result(
        "finished_titles_hold_no_unseen_replacement",
        f"{total} finished title(s) hold a replacement picture you never saw"
        if total else "No finished title holds a replacement picture you never saw",
        "A worker deleted or swapped a picture you had flagged or already "
        "looked at, saved a new one, and the title finished without you "
        "seeing it. Since v237 the worker's DONE waits on Changes Requested "
        "instead, so anything listed here got through before that, or by "
        "another door. The link opens the picture on Worker Images, filed "
        "under the title's FIRST day, which is why these are easy to miss. "
        "Mark it with the keep key if it is fine, or flag it.",
        "warn" if total else "ok", rows[:MAX_ROWS], total,
    )

def check_print_files_have_todays_enlargement(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every approved print file was enlarged with today's settings.

    Junique refuses a plain enlargement as "upscaled" (2026-11-05), so v294
    added sharpening and grain and v295 records on each row how its file was
    made (`print_treatment`). A file made with other settings will be
    refused there. `app/print_remake.py` rebuilds them; this counts what is
    left, through the same function, so the count and the remake agree.
    """
    from .print_remake import outdated
    found = [p for p in outdated(db)
             if scope.all_projects or p.project_id == scope.project_id]
    rows = [Finding(f"picture record {p.saved_poster_id}",
                    f"{p.storage_path} was made with "
                    f"{p.print_treatment or 'the settings before v295'}",
                    "/admin/pipeline/review")
            for p in found[:MAX_ROWS]]
    return _result(
        "print_files_old_enlargement",
        f"{len(found)} print file(s) made with old enlargement settings"
        if found else "Every print file has today's sharpening and grain",
        "These files were enlarged before the sharpening or grain settings "
        "changed, so Junique may refuse them as upscaled. The session remakes "
        "them with app/print_remake.py; the see-through original is kept, so "
        "nothing is lost.",
        "warn" if found else "ok", rows, len(found),
    )


def check_approved_without_a_print_file(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: an APPROVED image must have a print file to upload.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS BECAME POSSIBLE, AND WHY IT IS THE EXPENSIVE ONE
    ════════════════════════════════════════════════════════════════════════
    Until 2026-09-09 the 4000-pixel print file was made the moment a poster
    was painted, so an approved row always had one. Now, for a project with
    a review gate, it is built at APPROVAL — with the colour and the
    signature in a single encode, which is less total work and better
    quality (see `_build_print_file`).

    The cost of that trade is a state that could not exist before: a row
    marked approved, with upload work created for it, and `storage_path`
    still empty because the build failed. The uploader would then hand
    FineArtAmerica a path with nothing behind it.

    The approval endpoint refuses loudly and rolls back if the build fails,
    so this should be impossible. That is a statement about today's code;
    this check holds whatever tomorrow's does, needs no idea of how the
    failure happens, and fires the moment the state exists rather than when
    an upload goes wrong.
    """
    rows_q = (db.query(ProcessedImage)
                .filter(ProcessedImage.review_status == "approved",
                        or_(ProcessedImage.storage_path.is_(None),
                            ProcessedImage.storage_path == "")))
    found = rows_q.limit(MAX_ROWS).all()
    total = len(rows_q.all())

    rows = [Finding(f"picture record {p.saved_poster_id}",
                    f"generation {p.attempt or 1} is approved with no print "
                    f"file recorded", "/admin/pipeline/review")
            for p in found]
    return _result(
        "approved_without_print_file",
        f"{total} approved image(s) have no print file"
        if total else "Every approved image has a print file",
        "These were released for upload but the big file was never built, so "
        "the uploader has nothing to send. Approve them again on the Approve "
        "Artwork screen — that is what builds the file — and tell me if it "
        "fails, because approving is supposed to refuse rather than leave "
        "this behind.",
        "error" if total else "ok", rows, total,
    )


def check_current_image_was_discarded(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: the generation about to be UPLOADED must still have its file.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS THE ONE THAT COSTS MONEY
    ════════════════════════════════════════════════════════════════════════
    Approving an artwork now deletes the pictures of the generations that
    were not chosen (2026-09-09, at the owner's request — four print files
    per poster is not worth the space). `is_current` is what the uploader
    reads to decide which file to send. If those two ever point at the same
    row, the marketplace is handed a picture that has been deleted.

    Nothing in the approve code can do that today: the chosen row is marked
    current and the others discarded, in one place. But that is a statement
    about the code as it is now, and the whole point of an invariant is that
    it holds whatever future code does. This one is cheap, needs no
    knowledge of how a bug would happen, and goes red the moment the state
    exists rather than when an upload fails.

    The companion mechanism — a listing finding the owner has settled — gets
    no check here on purpose. It cannot go stale: the note is stored against
    the observation it answered, so a different answer brings the row back
    by itself. There is no state to drift.
    """
    rows_q = (db.query(ProcessedImage)
                .filter(ProcessedImage.is_current == 1,
                        ProcessedImage.review_status == "discarded"))
    found = rows_q.limit(MAX_ROWS).all()
    total = len(rows_q.all())

    rows = [Finding(f"picture record {p.saved_poster_id}",
                    f"generation {p.attempt or 1} is the current one and its "
                    f"file was deleted ({p.storage_path})",
                    "/admin/pipeline/review")
            for p in found]
    return _result(
        "current_image_was_discarded",
        f"{total} poster(s) point at a picture that was deleted"
        if total else "Every current picture still has its file",
        "The image the uploader would send has had its file removed, which "
        "happens to the generations you did NOT choose. Something has marked "
        "the wrong one as current. Do not upload these until it is sorted — "
        "tell whoever built the step that did it, because this state is "
        "supposed to be impossible.",
        "error" if total else "ok", rows, total,
    )


def check_titles_hold_too_many_pictures(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no title holds more live pictures than its project takes
    per title — finished or still being worked on.

    Everything live on a finished title is sent to painting and then to the
    marketplace. With one picture per title (travel), a second live picture
    becomes a second listing of the same place, which FineArtAmerica renames
    "#2" — an address the listing check can never find. The old + ADD box
    did exactly this, quietly, until v239 replaced it with USE MY OWN
    PICTURE, which takes the worker's picture down in the same step. The
    paste-a-link box did it too, with a "Save another?" question, until
    v255 made it swap like the search grid (owner's find, 2026-10-09).
    Titles still being worked on are included: since v255 no worker door
    can put a second picture on a title, so one there is already wrong.
    """
    per_title = {p.id: p.images_per_title
                 for p in db.query(Project).all() if p.images_per_title}
    if not per_title:
        return _skipped("titles_hold_too_many_pictures",
                        "Titles holding more pictures than they take",
                        "No project here sets a number of pictures per title.")
    rows_q = (db.query(MasterTitle, func.count(SavedPoster.id))
                .join(SavedPoster, SavedPoster.master_title_id == MasterTitle.id)
                .filter(SavedPoster.deleted_at.is_(None),
                        MasterTitle.status != "skipped",
                        scope.titles)
                .group_by(MasterTitle.id)
                .having(func.count(SavedPoster.id) > 1))
    found = []
    for mt, n in rows_q.all():
        limit = per_title.get(mt.project_id or scope.default_id)
        if limit and n > limit:
            found.append(Finding(
                scope.title_of(mt),
                f"title {mt.external_id} holds {n} live pictures; its project "
                f"takes {limit}",
                "/admin/pipeline", project=scope.label(mt.project_id)))
    total = len(found)
    return _result(
        "titles_hold_too_many_pictures",
        f"{total} title(s) hold more pictures than they take"
        if total else "No title holds more pictures than it takes",
        "Every live picture on a finished title goes to painting and then "
        "to the marketplace, so the extra one would become a second listing "
        "of the same place. Open the title on Worker Images and remove the "
        "one you do not want, or use USE MY OWN PICTURE, which leaves "
        "exactly one.",
        "error" if total else "ok", found[:MAX_ROWS], total,
    )


# The day "a title is paid once" became the rule (owner, 2026-09-29). A
# title paid twice BEFORE it is history that cannot be undone, so only a
# payment run made on or after this day can break the rule.
TITLE_PAID_ONCE_FROM = datetime(2026, 9, 29)


def check_titles_are_paid_once(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no payment run pays a title for more pictures than its
    project takes per title (one, for travel).

    The owner's rule, 2026-09-29: a replacement picture is paid only when
    the picture it replaced was not, "so a title is never paid twice".
    payments.unpayable_reasons enforces it for every screen. This check
    reads the payment runs THEMSELVES — the money actually sent — so it
    also catches a run written by some path that never asked that
    function. A project with no number per title has no limit and is not
    checked. Runs made before the rule existed are not reported: that
    money was sent under the old rule and nothing can be done about it.
    """
    import json as _json
    from .models import PaymentRun

    per_title = {p.id: p.images_per_title
                 for p in db.query(Project).all() if p.images_per_title}
    if not per_title:
        return _skipped("titles_are_paid_once",
                        "Titles paid more than once",
                        "No project here sets a number of pictures per title.")
    # picture id -> when it was paid (the newest run holding it)
    paid_at: dict = {}
    for raw, when in db.query(PaymentRun.poster_ids_json,
                              PaymentRun.created_at).all():
        try:
            ids = _json.loads(raw or "[]")
        except (TypeError, ValueError):
            continue
        for pid in ids:
            if isinstance(pid, int) and when is not None:
                if pid not in paid_at or when > paid_at[pid]:
                    paid_at[pid] = when
    # Money taken back for a paid-ahead picture means that picture was in
    # the end NOT paid, so a later redo on its title is not a second payment
    # (payments._every_paid_poster_id says the same, for the same reason).
    from .payments import deducted_advance_ids
    for pid in deducted_advance_ids(db):
        paid_at.pop(pid, None)
    if not paid_at:
        return _result("titles_are_paid_once",
                       "No title was paid more than once",
                       "Nothing has been paid yet.", "ok", [], 0)
    by_title: dict = {}
    ids = sorted(paid_at)
    for at in range(0, len(ids), 500):
        for pid, tid in (db.query(SavedPoster.id, SavedPoster.master_title_id)
                           .filter(SavedPoster.id.in_(ids[at:at + 500]))
                           .all()):
            by_title.setdefault(tid, []).append(pid)
    found = []
    for tid, pids in by_title.items():
        if len(pids) < 2:
            continue
        mt = (db.query(MasterTitle)
                .filter(MasterTitle.id == tid, scope.titles).first())
        if mt is None:
            continue
        limit = per_title.get(mt.project_id or scope.default_id)
        if not limit or len(pids) <= limit:
            continue
        if max(paid_at[p] for p in pids) < TITLE_PAID_ONCE_FROM:
            continue
        found.append(Finding(
            scope.title_of(mt),
            f"title {mt.external_id} was paid for {len(pids)} pictures "
            f"(picture records {', '.join(str(p) for p in sorted(pids))}); "
            f"its project pays {limit} per title",
            "/admin/payments", project=scope.label(mt.project_id)))
    total = len(found)
    return _result(
        "titles_are_paid_once",
        f"{total} title(s) paid more than once"
        if total else "No title was paid more than once",
        "A title is paid once: a replacement picture is only paid when the "
        "picture it replaced was not. Each row here is a payment that broke "
        "that rule, which means some screen built a payment without asking "
        "the shared rule. The money has already been sent; say which title "
        "and the door can be found and closed.",
        "error" if total else "ok", found[:MAX_ROWS], total,
    )


def check_paid_ahead_pictures_settled(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every picture in a PAY AHEAD run is still worth its money —
    payable itself, or redone on its title by the same worker — or has been
    settled (taken off a later payment, or waived).

    The Payments box offers the unsettled ones at the next MARK PAID, so a
    finding here is money sent for a picture that was later removed without
    pay and that no payment has dealt with yet. Not an error: it waits for
    payday. Listed so it is never invisible (payments.advance_shortfall).
    """
    from .models import User
    from .payments import advance_shortfall
    rows, total = [], 0
    for w in db.query(User).filter(User.role == "worker").all():
        sf = advance_shortfall(db, w.id)
        if not sf["count"]:
            continue
        total += sf["count"]
        for it in sf["items"][:MAX_ROWS]:
            rows.append(Finding(
                it["title"],
                f"{w.username}: picture record {it['poster_id']} from {it['day']} "
                f"was paid ahead at {it['rate']} KES and later removed without pay",
                "/admin/payments"))
    return _result(
        "paid_ahead_pictures_settled",
        f"{total} paid-ahead picture(s) were removed without pay and are not settled yet"
        if total else "Every paid-ahead picture is still worth its money, or settled",
        "Money was sent for these before they were checked, and they were "
        "removed afterwards without pay. The next MARK PAID for that worker "
        "offers to take the amount off (or let it go); either way it is "
        "settled once and does not come back.",
        "warn" if total else "ok", rows[:MAX_ROWS], total,
    )


def check_deductions_fit_their_payment(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a payment never records more paid-ahead money as taken back
    than the pictures it paid for were worth.

    Until v272 the Payments box took the whole debt off, the amount stopped
    at 0, and every owed picture was recorded as repaid — so a debt bigger
    than the week's pay was partly forgiven with nothing on screen saying
    so. MARK PAID now settles only what fits (admin.payments_mark_paid);
    this reads the payment runs themselves, so a run written by any other
    path is caught too. A waive is his decision and is not checked.
    """
    import json as _json
    from decimal import Decimal, InvalidOperation
    from .models import PaymentRun
    rows, total = [], 0
    for run in (db.query(PaymentRun)
                  .filter(PaymentRun.advance_settled_json.isnot(None)).all()):
        try:
            settled = _json.loads(run.advance_settled_json)
            if not settled.get("deducted"):
                continue
            taken = Decimal(str(settled.get("kes") or "0"))
            by_project = _json.loads(run.by_project_json or "null")
            gross = (sum(Decimal(str(p.get("subtotal") or "0"))
                         for p in by_project.values())
                     if by_project else
                     Decimal(str(run.rate_kes or "0")) * (run.poster_count or 0))
        except (TypeError, ValueError, AttributeError, InvalidOperation):
            continue
        if taken <= gross:
            continue
        total += 1
        if len(rows) < MAX_ROWS:
            rows.append(Finding(
                f"Payment {run.id} to {run.worker_username}",
                f"took back {taken} KES for paid-ahead pictures, but the "
                f"pictures it paid for were worth only {gross} KES",
                "/admin/payments"))
    return _result(
        "deductions_fit_their_payment",
        f"{total} payment(s) took back more than they paid for"
        if total else "No payment took back more than it paid for",
        "Each of these payments recorded paid-ahead money as taken back, "
        "but the payment was smaller than that money. The difference was "
        "recorded as repaid when it was not. Check that worker's payments "
        "and take the rest off a later payment by hand.",
        "warn" if total else "ok", rows, total,
    )


def check_settled_pictures_were_paid(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every picture a payment settled (took money back for, or
    waived) is still in some payment's list of pictures paid.

    A settlement is about money paid AHEAD. Deleting the payment that paid
    ahead left the later one still taking that money back, so the worker
    was charged for money he never got; since v276 the delete refuses
    until the later payment is deleted first (admin.payments_delete_run).
    This reads the runs themselves, so any other path is caught too.
    """
    import json as _json
    from .models import PaymentRun
    paid: set = set()
    settling = []
    for run in db.query(PaymentRun).all():
        try:
            paid |= {i for i in _json.loads(run.poster_ids_json or "[]") if isinstance(i, int)}
            if run.advance_settled_json:
                s = _json.loads(run.advance_settled_json)
                settling.append((run, set(s.get("deducted", []) + s.get("waived", []))))
        except (TypeError, ValueError, AttributeError):
            continue
    rows, total = [], 0
    for run, ids in settling:
        lost = ids - paid
        if not lost:
            continue
        total += 1
        if len(rows) < MAX_ROWS:
            rows.append(Finding(
                f"Payment {run.id} to {run.worker_username}",
                f"settled {len(lost)} picture(s) that no payment paid for any more "
                f"(e.g. picture record {min(lost)})",
                "/admin/payments"))
    return _result(
        "settled_pictures_were_paid",
        f"{total} payment(s) settle pictures nobody paid for"
        if total else "Every settled picture was paid for",
        "Each of these payments took money back (or let it go) for pictures "
        "paid ahead, but the payment that paid ahead for them is gone. If it "
        "took money back, the worker was charged for money he never got. "
        "Give that money back on his next payment.",
        "warn" if total else "ok", rows, total,
    )


def check_admin_picks_reach_painting(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: the owner's own picture on a finished title is on its way
    to painting (or past it).

    A worker's picture is painted once it is PAID and KEPT (v265,
    pipeline.pictures_ready_to_paint), and the owner's own picture is never
    paid — so his picks are released without payment, by their own door and
    by the minute loop. That was the old + ADD box's quiet failure; this
    watches for any pick, old or new, still sitting at the start.
    """
    from .pipeline import awaiting_greenlight_poster_filter
    q = (db.query(SavedPoster, MasterTitle)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(SavedPoster.added_by.isnot(None),
                   SavedPoster.deleted_at.is_(None),
                   awaiting_greenlight_poster_filter(),
                   scope.titles))
    total = q.count()
    rows = [Finding(scope.title_of(mt),
                    f"picture record {sp.id} is your own pick and has not been "
                    f"sent to painting (title is '{mt.status}')",
                    "/admin/pipeline", project=scope.label(mt.project_id))
            for sp, mt in q.limit(MAX_ROWS).all()]
    return _result(
        "admin_picks_reach_painting",
        f"{total} of your own pictures are not on their way to painting"
        if total else "Every picture of your own is on its way to painting",
        "Your own pictures are never paid for, so they are sent to painting "
        "without payment — by USE MY OWN PICTURE itself, and by the check "
        "that runs every minute. These were missed. A title that is not "
        "finished is not painted; otherwise greenlight it by hand on the "
        "Pipeline page and tell me which picture it was.",
        "warn" if total else "ok", rows, total,
    )


def check_kept_pictures_reach_painting(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a picture that is paid, kept (K) and unflagged is on its way
    to painting within minutes.

    Since v265 painting follows the K mark, released by the payment and by
    a loop that runs every minute (pipeline.start_release_loop). If that loop
    dies or keeps failing, nothing looks wrong anywhere — kept pictures just
    quietly stop moving. This asks the SAME rule as of an hour ago: anything
    it already called ready then and that is still not in the pipeline now
    means the release is not happening.
    """
    from datetime import datetime as _dt, timedelta as _td
    from .pipeline import pictures_ready_to_paint, release_loop_health
    stale = set(pictures_ready_to_paint(db, as_of=_dt.utcnow() - _td(hours=1)))
    rows: list = []
    if stale:
        q = (db.query(SavedPoster, MasterTitle)
               .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
               .filter(SavedPoster.id.in_(sorted(stale)[:2000]), scope.titles))
        found = q.all()
        rows = [Finding(scope.title_of(mt),
                        f"picture record {sp.id} is paid and kept, but has not "
                        f"gone to painting",
                        "/admin/pipeline", project=scope.label(mt.project_id))
                for sp, mt in found[:MAX_ROWS]]
        total = len(found)
    else:
        total = 0
    h = release_loop_health()
    note = ""
    if not h["alive"]:
        note = " The every-minute check is not running at all."
    elif h["last_error"]:
        note = f" Its last run failed: {h['last_error']}"
    return _result(
        "kept_pictures_reach_painting",
        f"{total} paid and kept picture(s) have not gone to painting"
        if total else "Every paid and kept picture has gone to painting",
        "A picture goes to painting once it is paid, you have pressed K on "
        "it, it has no open flag and its title is finished. These have met "
        "all of that for over an hour and are still waiting, so the check "
        "that sends them has stopped." + note + " Restarting the server "
        "starts it again; tell me what this says.",
        "error" if total else "ok", rows, total,
    )


def check_sales_page_is_saved(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: while the owner has the sales page being saved (v349,
    app/market.py), a save worked within the last 9 hours. A month of data
    with silent holes in it would answer his question wrongly.
    """
    from .market import trouble
    why = trouble()
    return _result(
        "sales_page_is_saved",
        "FineArtAmerica's sales page is not being saved" if why
        else "FineArtAmerica's sales page is being saved, or saving is off",
        "The What sells page saves FineArtAmerica's recently sold prints "
        "every four hours. When this says it is not working, the days "
        "missed cannot be fetched later. Tell me what it says.",
        "warn" if why else "ok",
        [Finding("What sells", why, "/admin/market")] if why else [],
    )


def check_nothing_queued_without_a_look(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a worker's picture waiting to be painted carries the owner's
    K mark. The automatic release (v265) only ever sends kept pictures; one
    without the mark got there by a manual greenlight button, or was queued
    before v265 — worth knowing, because it will be painted unseen.
    """
    q = (db.query(SavedPoster, MasterTitle)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(SavedPoster.pipeline_status == "greenlit",
                   SavedPoster.deleted_at.is_(None),
                   SavedPoster.added_by.is_(None),
                   SavedPoster.reviewed_at.is_(None),
                   scope.titles))
    total = q.count()
    rows = [Finding(scope.title_of(mt),
                    f"picture record {sp.id} is waiting to be painted, but you "
                    f"have not pressed K on it",
                    "/admin/pipeline", project=scope.label(mt.project_id))
            for sp, mt in q.limit(MAX_ROWS).all()]
    return _result(
        "nothing_queued_without_a_look",
        f"{total} picture(s) wait to be painted without your K"
        if total else "Every picture waiting to be painted has your K",
        "Painting normally starts only after you press K. These were sent by "
        "a greenlight button on the Pipeline page, or before this rule "
        "existed, so they will be painted without your look. If that is not "
        "what you meant, look at them on Worker Images now.",
        "warn" if total else "ok", rows, total,
    )


def check_withdrawn_pictures_hold_no_waiting_painting(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a picture taken off its title leaves nothing on Approve
    Artwork.

    RETIRE left the painting of the withdrawn picture current and
    'pending' until v239, so it could be kept and queue an upload of a
    picture that no longer exists. The doors are fixed and startup repairs
    old rows (utils.set_aside_withdrawn_paintings); this uses the SAME
    query, so it goes red if any door ever does it again.
    """
    from .utils import withdrawn_picture_paintings
    q = withdrawn_picture_paintings(db)
    total = q.count()
    rows = [Finding(f"picture record {pi.saved_poster_id}",
                    f"its painting (generation {pi.attempt or 1}) is still "
                    f"'{pi.review_status or 'no status'}'"
                    + (" and current" if pi.is_current else ""),
                    "/admin/pipeline/review")
            for pi in q.limit(MAX_ROWS).all()]
    return _result(
        "withdrawn_pictures_hold_no_waiting_painting",
        f"{total} painting(s) of removed pictures are still waiting"
        if total else "No painting of a removed picture is waiting",
        "The picture was retired, replaced or deleted, but its painting "
        "still counts as waiting for your verdict. Restarting the site sets "
        "these aside automatically. If they come back, tell whoever built "
        "the step that removed the picture.",
        "warn" if total else "ok", rows, total,
    )


def check_left_for_photoshop_is_reachable(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a picture LEFT FOR PHOTOSHOP is the one its poster shows.

    Since v238 "leave for Photoshop" is a server state ('held') with its
    own door on Approve Artwork, and that door — like every other — lists
    CURRENT rows only. A held row that has lost `is_current` while its
    poster's current row is something else has fallen out of that door:
    the owner's "this needs editing" is silently gone, and if the current
    row is 'pending' the normal queue would release it by silence.

    The paths that move `is_current` today all respect it (keeping another
    generation supersedes a held sibling, a rerun supersedes it, a Photopea
    edit of a held picture is itself held). This watches for the next path
    that does not.
    """
    current = aliased(ProcessedImage)
    rows_q = (db.query(ProcessedImage.saved_poster_id, ProcessedImage.attempt,
                       current.review_status)
                .outerjoin(current,
                           (current.saved_poster_id == ProcessedImage.saved_poster_id)
                           & (current.is_current == 1))
                .filter(ProcessedImage.review_status == "held",
                        ProcessedImage.is_current == 0,
                        or_(current.id.is_(None),
                            current.review_status.is_(None),
                            current.review_status != "held")))
    found = rows_q.limit(MAX_ROWS).all()
    total = rows_q.count()

    rows = [Finding(f"picture record {poster_id}",
                    f"generation {attempt or 1} was left for Photoshop, but the "
                    f"poster now shows "
                    + (f"a picture marked '{cur}'" if cur else "no current picture"),
                    "/admin/pipeline/review")
            for poster_id, attempt, cur in found]
    return _result(
        "left_for_photoshop_is_reachable",
        f"{total} picture(s) left for Photoshop have dropped out of that queue"
        if total else "Every picture left for Photoshop is in its queue",
        "These were marked LEAVE FOR PHOTOSHOP, but a different version of "
        "the same poster is now the one on show, so JUST THE PHOTOSHOP ONES "
        "no longer lists them. Open the poster on Approve Artwork and choose "
        "the version you want. Tell whoever built the step that moved it, "
        "because this is supposed to be impossible.",
        "warn" if total else "ok", rows, total,
    )


def check_upload_gap_is_holding(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: with the gap switched on, batches really are that far apart.

    ════════════════════════════════════════════════════════════════════════
    WHY A SWITCHED-ON GUARD NEEDS WATCHING AT ALL
    ════════════════════════════════════════════════════════════════════════
    `brave_daily_query_cap` sat on the Settings page for months describing
    itself as a safety net against a looping bug, and no code anywhere read
    it. It was removed in v172 rather than fixed. The lesson was that a
    control which LOOKS like protection and is not is worse than none, so
    the upload gap ships with something that can tell the owner whether it
    is actually holding.

    ════════════════════════════════════════════════════════════════════════
    IT COMPARES BATCHES, NOT DESIGNS
    ════════════════════════════════════════════════════════════════════════
    Inside one batch the uploads are seconds apart by design, so an
    invariant over individual uploads would fire constantly and be switched
    off within a day. What the gap governs is when a NEW batch may begin, so
    the uploads are first grouped into runs — a fresh run starts wherever
    there is more than half an hour of silence — and consecutive runs are
    what get measured.

    Half an hour is a judgement, not a measurement: an upload takes tens of
    seconds, so a half-hour hole is far longer than any within-batch pause
    and far shorter than the smallest sensible gap. If the owner ever sets
    the gap below an hour this would start reporting nonsense, so it simply
    declines to look in that case rather than inventing findings.
    """
    from .pipeline import get_setting

    rows, total = [], 0
    try:
        on = bool(get_setting(db, "upload_gap_enabled"))
        hours = float(get_setting(db, "upload_gap_hours") or 0)
    except Exception:      # noqa: BLE001
        on, hours = False, 0.0

    # Nothing to assert when the gap is off, and nothing trustworthy to
    # assert when it is shorter than the run-grouping window.
    if on and hours >= 1:
        RUN_GAP = timedelta(minutes=30)
        need = timedelta(hours=hours)
        for account in db.query(UploadAccount).all():
            stamps = [
                t for (t,) in db.query(UploadTracking.uploaded_at)
                .filter(UploadTracking.account_id == account.id,
                        UploadTracking.status == "uploaded",
                        UploadTracking.uploaded_at.isnot(None))
                .order_by(UploadTracking.uploaded_at.asc()).all()
            ]
            starts = [s for i, s in enumerate(stamps)
                      if i == 0 or (s - stamps[i - 1]) > RUN_GAP]
            for i in range(1, len(starts)):
                apart = starts[i] - starts[i - 1]
                if apart < need:
                    total += 1
                    if len(rows) < MAX_ROWS:
                        rows.append(Finding(
                            account.name,
                            f"two batches {round(apart.total_seconds() / 3600, 1)} "
                            f"hours apart on {starts[i]:%Y-%m-%d %H:%M}, with the "
                            f"gap set to {hours}",
                            "/admin/pipeline#upload"))

    return _result(
        "upload_gap_holding",
        f"{total} batch(es) started sooner than the gap allows"
        if total else "The gap between upload batches is holding",
        "You asked for a wait between upload batches, and these went out "
        "closer together than that. Either the wait is not being applied, or "
        "the gap was changed after those uploads happened. The second is "
        "harmless; the first means the marketplace may be seeing more from "
        "you in a day than you intended.",
        "warn", rows, total,
    )


# The two colours of one quote first went up side by side on 2026-12-08
# (Einstein, Lord of the Rings); the rule against it shipped that evening
# (v324 server, node 1.39.0). Pairs before this are history, not a fault.
PAIRS_APART_SINCE = datetime(2026, 12, 8, 17, 0)      # UTC


def check_quote_pairs_apart(db: Session, scope: Scope) -> CheckResult:
    """
    No quote's White and Black poster went live one right after the other on
    an account (owner, 2026-12-08: "they should never be side by side").

    Read from what actually went live, in the order it did, per account: the
    order the marketplace's page shows. Two layers keep the rule (the
    server's batch order, quotes.alternate_colours, and the node's re-check
    after a failure, uploader.pick_next); this is the watch on both, so a
    way round them nobody thought of still shows up here.
    """
    rows, total = [], 0
    for account in db.query(UploadAccount).all():
        live = (db.query(UploadTracking.uploaded_at, SavedPoster)
                  .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
                  .filter(UploadTracking.account_id == account.id,
                          UploadTracking.status == "uploaded",
                          UploadTracking.uploaded_at.isnot(None))
                  .order_by(UploadTracking.uploaded_at.asc(), UploadTracking.id.asc())
                  .all())
        for (_, a), (when, b) in zip(live, live[1:]):
            if not (a.variant and b.variant and a.master_title_id == b.master_title_id):
                continue
            if when < PAIRS_APART_SINCE:
                continue
            if scope.project_id and _project_of(db, b) != scope.project_id:
                continue
            total += 1
            if len(rows) < MAX_ROWS:
                title = db.query(MasterTitle).filter_by(id=b.master_title_id).first()
                rows.append(Finding(
                    f"{account.name}: both colours of "
                    f"{title.title if title else f'title {b.master_title_id}'} went up side by side",
                    f"{'White' if a.variant == 'W' else 'Black'} then "
                    f"{'White' if b.variant == 'W' else 'Black'}, the second at {when:%Y-%m-%d %H:%M} UTC",
                    "/admin/pipeline", project=scope.label(_project_of(db, b))))
    return _result(
        "quote_pairs_apart",
        f"{total} quote(s) went up with both colours side by side"
        if total else "No quote's two colours went up side by side",
        "A quote's White and Black posters should never sit next to each other "
        "on the marketplace page. The upload order and the upload machine both "
        "keep them apart; a row here means a way round both, and is a fault to "
        "report.",
        "warn", rows, total,
    )


# The wider spacing starts with the run of 2026-12-11, 10:00 Nairobi; the
# batch already on the node when v334 shipped had the older order.
SPACING_SINCE = datetime(2026, 12, 11, 7, 0)          # UTC


def check_quote_colours_spaced(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT (owner, 2026-12-10): on an account's page two quote posters of
    one colour never follow each other, and at least quotes.PAIR_GAP posters
    sit between a quote's White and Black.

    Read from what went live, in order, like check_quote_pairs_apart (which
    keeps watching the worst case). The last 7 days only: a listing that is
    up cannot be moved, so an old finding would stay for ever.
    """
    from .quotes import PAIR_GAP
    since = max(SPACING_SINCE, datetime.utcnow() - timedelta(days=7))
    rows, total = [], 0
    for account in db.query(UploadAccount).all():
        live = (db.query(UploadTracking.uploaded_at, UploadTracking.remote_title,
                         SavedPoster.variant, SavedPoster.master_title_id, UploadTracking.project_id)
                  .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
                  .filter(UploadTracking.account_id == account.id,
                          UploadTracking.status == "uploaded",
                          UploadTracking.uploaded_at.isnot(None))
                  .order_by(UploadTracking.uploaded_at.asc(), UploadTracking.id.asc()).all())
        for i, (when, name, colour, quote, pid) in enumerate(live):
            if not colour or when < since or (scope.project_id and pid != scope.project_id):
                continue
            faults = []
            if i and live[i - 1][2] == colour:
                faults.append(f"the same colour as the one before it ({live[i - 1][1]})")
            for back in range(1, min(PAIR_GAP, i) + 1):
                if live[i - back][3] == quote and live[i - back][2] not in (None, colour):
                    faults.append(f"only {back - 1} posters after its other colour (the rule is {PAIR_GAP})")
                    break
            for fault in faults:
                total += 1
                if len(rows) < MAX_ROWS:
                    rows.append(Finding(f"{account.name}: {name}", f"{fault}, at {when:%Y-%m-%d %H:%M} UTC",
                                        "/admin/pipeline", project=scope.label(pid)))
    return _result(
        "quote_colours_spaced",
        f"{total} quote poster(s) went up too close to one like it"
        if total else "Quote posters take turns in colour and each quote's two are far apart",
        "White and Black should take turns on the marketplace page, with at least "
        f"{PAIR_GAP} posters between a quote's two colours. If the Nodes tab says the "
        "upload machine runs an old version, copy the new one: only the new one keeps "
        "this after a failed upload. Otherwise it is a fault to report.",
        "warn", rows, total,
    )


def check_quotes_no_highlight(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT (owner, 2026-12-12 and 2026-12-16): no quote poster that sets a
    key word apart, or shows plum, green, the light red or an old script
    font (Yesteryear, Norican), or (2026-12-17) has its first line in another
    font, waits for approval or upload.
    quotes.retire_unwanted takes each off and queues a re-render every
    importer tick (60 s); this counts what it would still do, and names
    quotes re-rendered for that reason that came back the same.
    """
    from . import quotes as Q
    proj = Q.project(db)
    if proj is None or (scope.project_id and scope.project_id != proj.id):
        return _result("quotes_no_highlight", "No quote project", "", "warn", [], 0)
    r = Q.retire_unwanted(db, proj, dry=True)
    said = {"highlight": "re-rendered without highlights, but the new poster still sets a key word apart",
            "colour": "re-rendered without plum and green, but the new poster still shows one of them",
            "red": "re-rendered without red, but the new black poster still shows the light red",
            "signature": "re-rendered without the old script font, but the poster still shows it",
            "firstline": "re-rendered with one font throughout, but the first line is still in another font"}
    rows = [Finding(pid, said[why], "/admin/review", project=scope.label(proj.id)) for pid, why in r["again"][:MAX_ROWS]]
    total = r["queued"] + len(r["again"])
    if r["queued"]:
        rows.insert(0, Finding(f"{r['queued']} quote(s)", "set a key word apart or show plum, green, light red, the old script font or a first line in another font, and still wait; "
                               "the importer takes them off within a minute", "/admin/review",
                               project=scope.label(proj.id)))
    return _result(
        "quotes_no_highlight",
        f"{total} waiting quote(s) with a highlighted key word, plum, green, light red, the old script font or a first line in another font" if total
        else "No waiting quote poster has a highlighted key word, plum, green, light red, the old script font or a first line in another font",
        "From 2026-12-12 no key word is set apart, and from 2026-12-16 plum, green, the light red and the old script font are not used, nor from 2026-12-17 a first line in another font. If this stays "
        "red for more than a few minutes the importer is not running; a quote re-rendered and still so is an engine "
        "fault to report.",
        "warn", rows, total,
    )


def check_failure_evidence_is_pruned(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: the evidence folders never hold more than the cap.

    Pruning happens when a NEW failure arrives, which is the cheapest place
    for it and the reason it needs watching: if the prune ever stops working
    — a permission problem on the folder, a setting read that throws — the
    folders simply grow again and the only symptom is the page getting
    longer, which is exactly the thing the owner asked to stop.

    Deliberately allows a small overshoot. A prune runs after the newest file
    is written, so the count sits at the cap and never above it; a couple over
    would mean a race rather than a fault, and a check that fires on a race
    trains you to ignore it.
    """
    from .pipeline import get_setting

    try:
        keep = int(get_setting(db, "failure_evidence_keep") or 0)
    except Exception:      # noqa: BLE001
        keep = 0

    rows, total = [], 0
    base = (WORKSPACE_DIR / "_pipeline_artifacts")
    if keep > 0 and base.is_dir():
        for kind_dir in base.iterdir():
            if not kind_dir.is_dir():
                continue
            try:
                n = sum(1 for f in kind_dir.iterdir() if f.is_file())
            except OSError:
                continue
            if n > keep + 2:
                total += 1
                rows.append(Finding(
                    f"{kind_dir.name}: {n} files",
                    f"the cap is {keep}, so the oldest should have been "
                    f"deleted when the newest arrived",
                    "/admin/pipeline#attention"))

    return _result(
        "failure_evidence_pruned",
        f"{total} evidence folder(s) are over the cap"
        if total else "Failure evidence is being tidied up",
        "Old failure screenshots are supposed to delete themselves when a "
        "new one arrives, so the Failure Evidence panel stops growing. These "
        "folders are over the limit, which means the tidying has stopped "
        "working — most likely the server cannot delete in that folder. "
        "Nothing is broken by it; the page just gets longer for ever.",
        "warn", rows, total,
    )


def check_backgrounds_are_readable(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every stored background is one the painter can read — one
    colour, or a top colour and a bottom colour (imagefetch.
    normalise_background). The painter never refuses a bad value; it quietly
    paints black (parse_color explains why), so a garbled value here would
    reach the marketplace as a black background nobody chose. The doors
    refuse garbage since v248; this watches for anything that got past them
    or predates them.
    """
    from .imagefetch import normalise_background
    found = []
    for pid, spid, chosen, painted in (
            db.query(ProcessedImage.id, ProcessedImage.saved_poster_id,
                     ProcessedImage.background_chosen,
                     ProcessedImage.background_color)
              .filter(or_(ProcessedImage.background_chosen.isnot(None),
                          ProcessedImage.background_color.isnot(None)))
              .all()):
        for label, val in (("chosen", chosen), ("painted", painted)):
            if (val or "").strip() and not normalise_background(val):
                found.append(Finding(
                    f"picture record {spid}",
                    f"the {label} background reads {val!r}, which is not a "
                    f"colour", "/admin/pipeline/review"))
    total = len(found)
    return _result(
        "backgrounds_are_readable",
        f"{total} background(s) cannot be read"
        if total else "Every stored background can be read",
        "A background the painter cannot read is painted as black without "
        "any warning. Open the picture on Approve Artwork and pick its "
        "colours again.",
        "warn" if total else "ok", found[:MAX_ROWS], total,
    )


def check_chosen_colour_was_painted(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: once released, the colour CHOSEN is the colour PAINTED.

    ════════════════════════════════════════════════════════════════════════
    WHY THESE ARE TWO COLUMNS, AND WHY THAT NEEDS WATCHING
    ════════════════════════════════════════════════════════════════════════
    `background_chosen` is what the admin picked on the Approve Artwork
    screen and has not released yet. `background_color` is what is actually
    flattened into the print file. They are different facts on purpose:
    `_build_print_file` compares the wanted colour against the painted one to
    decide whether it has any work to do, so writing a mere preference into
    that column would tell the builder the job was already done and the old
    colour would ship in silence.

    Before approval the two are supposed to differ — that is the whole point.
    AFTER approval they must agree, because approving is what paints the
    chosen colour in. A released poster where they still disagree means the
    build skipped the colour, and the file on the marketplace is not the one
    on the screen.

    Nothing in today's code can leave that behind. An invariant is what holds
    whatever tomorrow's code does, and this one costs a single query.
    """
    rows_q = (db.query(ProcessedImage)
                .filter(ProcessedImage.review_status == "approved",
                        ProcessedImage.background_chosen.isnot(None),
                        ProcessedImage.background_chosen != "",
                        func.lower(func.coalesce(ProcessedImage.background_color, ""))
                        != func.lower(ProcessedImage.background_chosen)))
    found = rows_q.limit(MAX_ROWS).all()
    total = rows_q.count()

    rows = [Finding(f"picture record {p.saved_poster_id}",
                    f"you chose {p.background_chosen} and the file was built "
                    f"with {p.background_color or 'nothing'}",
                    "/admin/pipeline/review")
            for p in found]
    return _result(
        "chosen_colour_was_painted",
        f"{total} released image(s) were built with the wrong colour"
        if total else "Every released image was built with the colour you chose",
        "The background you picked was not the one painted into the print "
        "file, so what is on the marketplace does not match what you "
        "approved. Send these titles back to the start and approve them "
        "again, which rebuilds the file — and tell me, because this state is "
        "supposed to be impossible.",
        "error" if total else "ok", rows, total,
    )


def check_recalled_poster_still_painted(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a poster that is not in the pipeline must have no paintings.

    ════════════════════════════════════════════════════════════════════════
    WHAT THIS WATCHES, AND WHY IT NEEDS WATCHING
    ════════════════════════════════════════════════════════════════════════
    SEND TITLES BACK TO THE START (2026-09-09) is the one deliberately
    destructive button in the system. It clears a poster's pipeline status
    back to nothing, deletes every generation's row, and deletes the files
    behind them, so the machine paints the poster again from the worker's
    original photograph.

    Those are three separate deletions and they are not one atomic thing on
    the storage side: the database work rolls back together, but files
    already removed from the archive do not come back. So the state to watch
    for is a poster left looking un-painted while painted rows survive.

    Why that costs something rather than merely looking untidy: greenlighting
    such a poster paints it again and writes generation 1 over a file another
    row still claims — which is the same "two records, one path" family as
    `generations_share_a_file`, arriving by a different door. The version
    picker on Approve Artwork would then offer an old generation and show a
    new picture.

    Nothing in the recall code can leave this behind today. That is a
    statement about today's code, and an invariant is what holds whatever
    tomorrow's does.
    """
    rows_q = (db.query(SavedPoster)
                .filter(SavedPoster.deleted_at.is_(None),
                        SavedPoster.pipeline_status.is_(None),
                        scope.posters,
                        SavedPoster.id.in_(
                            db.query(ProcessedImage.saved_poster_id))))
    found = rows_q.limit(MAX_ROWS).all()
    total = rows_q.count()

    rows = [Finding(f"picture record {p.id}",
                    f"{p.filename} is back at the start but still has "
                    f"painted version(s) recorded",
                    "/admin/pipeline#greenlight")
            for p in found]
    return _result(
        "recalled_poster_still_painted",
        f"{total} poster(s) were sent back but kept their paintings"
        if total else "Every poster sent back to the start was fully cleared",
        "SEND TITLES BACK TO THE START is supposed to delete the painted "
        "versions along with the pipeline status. These kept theirs, so "
        "painting them again would write over a picture another record still "
        "points at. Send the same titles back once more, which redoes the "
        "deletion, and tell me if they stay on this list.",
        "error" if total else "ok", rows, total,
    )


def check_titles_collide_after_folding(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no two titles in a project fold to the same marketplace name.

    ════════════════════════════════════════════════════════════════════════
    WHY THE COMPARISON IS ON THE FOLDED FORM, NOT THE STORED TEXT
    ════════════════════════════════════════════════════════════════════════
    FineArtAmerica silently rewrites titles on save (measured 2026-08-13):
    accents fold to ASCII, punctuation is deleted, length is capped. So
    "Los Angeles" and "Los Ángeles" are DIFFERENT rows here and the SAME
    title there — and a title the account already holds is not refused, it
    is renumbered to "... #2" with no error (measured 2026-09-03). A
    renumbered listing lives at an address we never computed, so every
    listing-check sweep reads it as a 404 for as long as the pair exists.

    The sheet was deduplicated on the RAW string before import. Nothing
    anywhere has ever checked the FOLDED string, and an admin retitling a
    held upload can also create a collision after import. This check is the
    unattended watcher for both doors.

    It reads every title in the project and folds each one in Python, which
    on 88,970 rows costs a few seconds. Diagnostics runs on demand, never on
    a page load, so that is an acceptable price for a question nothing else
    asks.
    """
    from .pipeline import clean_for_marketplace, tidy_separators

    q = db.query(MasterTitle.id, MasterTitle.external_id,
                 MasterTitle.title, MasterTitle.marketplace_title)
    q = q.filter(scope.titles)

    groups: dict[str, list] = {}
    for tid, ext, title, mkt in q.all():
        name = (mkt or title or "").strip()
        # TRUNCATION IS PART OF THE FOLD, so it is part of the comparison.
        # FAA cuts at 100 characters without saying so, which means two long
        # titles that differ only after character 100 arrive as ONE name —
        # a collision with no visible cause at all. clean_for_marketplace
        # already applies that cap; naming it here is what stops a future
        # edit "simplifying" it away.
        folded = tidy_separators(clean_for_marketplace(name))
        if not folded:
            continue          # empty folds are validate_marketplace_title's job
        groups.setdefault(folded.lower(), []).append((ext, name))

    clashes = {k: v for k, v in groups.items() if len(v) > 1}
    rows = []
    for folded, members in sorted(clashes.items())[:MAX_ROWS]:
        listed = " · ".join(f"title {ext} {name!r}" for ext, name in members[:6])
        rows.append(Finding(
            f'all list as "{folded}"',
            f"{len(members)} titles become the same name on the marketplace: {listed}",
            "/admin/titles"))
    return _result(
        "titles_collide_after_folding",
        f"{len(clashes)} marketplace name(s) are shared by more than one title"
        if clashes else
        "Every title still has its own name after the marketplace's rewriting",
        "FineArtAmerica rewrites titles when they are saved, so two titles "
        "that look different here can come out identical there. The second "
        "one to upload gets '#2' stuck on its name with no error, and after "
        "that the listing checker can never find it. Rename one of each "
        "pair before these titles are released into the pipeline.",
        "error" if clashes else "ok", rows, len(clashes),
    )


def check_year_is_a_year_or_nothing(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a title's year is four digits, or there is no year at all.

    ════════════════════════════════════════════════════════════════════════
    WHAT THIS WATCHES, AND WHY IT NEEDS WATCHING
    ════════════════════════════════════════════════════════════════════════
    The `year` column used to be NOT NULL with a default of the text "N/A",
    so every travel title arrived carrying two letters instead of nothing.
    That string is TRUTHY, which is the whole problem: every screen guards
    with `year ? draw(year) : draw(nothing)`, and every one of those guards
    passed. The owner saw "(N/A)" beside titles that have no year and never
    could have one (2026-09-09).

    The column is nullable now and nothing writes a word into it, and
    preflight fails on any source line that tries. Both of those are
    statements about TODAY'S CODE. This check is a statement about the DATA,
    so it holds whatever an import, a hand edit or tomorrow's code does.

    It deliberately says nothing about which years are plausible. A year is
    four digits or it is absent; anything else is a word that will be drawn
    on a screen as though it were a fact.
    """
    rows_q = (db.query(MasterTitle)
                .filter(MasterTitle.year.isnot(None),
                        MasterTitle.year != "",
                        scope.titles,
                        ~MasterTitle.year.op("GLOB")("[0-9][0-9][0-9][0-9]")))
    found = rows_q.limit(MAX_ROWS).all()
    total = rows_q.count()

    rows = [Finding(f"title {t.external_id}",
                    f"{t.title} has the year {t.year!r}, which is not a year",
                    "/admin/titles")
            for t in found]
    return _result(
        "year_is_a_year_or_nothing",
        f"{total} title(s) hold a word in the year column"
        if total else "Every title either has a real year or none at all",
        "A year has to be four digits. Anything else is a word standing in "
        "for 'we do not know', and every screen draws it beside the title "
        "because a word counts as an answer. The fix is to empty those "
        "years rather than to tidy up what is shown.",
        "error" if total else "ok", rows, total,
    )


# ════════════════════════════════════════════════════════════════════════════
#  TITLE HEALTH — the five questions in TITLE_RULES.md
# ════════════════════════════════════════════════════════════════════════════
#
# READ `TITLE_RULES.md` BEFORE ADDING TO THESE. It is the enumeration these
# implement — every way a title can be wrong, which check covers it, and
# which gaps are deliberate. The owner asked for that list on 2026-09-10
# after the folding check found twenty duplicate place names on its first
# real run: "you cant miss things like this".
#
# All five read the whole catalogue and fold each title in Python. On 88,970
# rows that costs a few seconds. Diagnostics runs on demand and never on a
# page load, so that is the right price for a question nothing else asks.
#
# WHY FIVE CHECKS AND NOT ONE. Each has different ADVICE. "Two of your rows
# are the same place" and "the marketplace will refuse this one" and "these
# two would share a folder on the worker machine" are three different jobs
# for the owner, and a single check reporting all of them would make him sort
# the list himself.


def _title_rows(db: Session, scope: Scope):
    """Every title in scope, as (id, external_id, the name we would list)."""
    q = db.query(MasterTitle.id, MasterTitle.external_id,
                 MasterTitle.title, MasterTitle.marketplace_title)
    out = []
    for tid, ext, title, mkt in q.filter(scope.titles).all():
        out.append((tid, ext, (mkt or title or "")))
    return out


def check_titles_the_marketplace_would_reject(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every title survives FineArtAmerica's rewriting as itself.

    ════════════════════════════════════════════════════════════════════════
    WHY ASK THIS OF THE CATALOGUE AND NOT ONLY AT DISPATCH
    ════════════════════════════════════════════════════════════════════════
    `validate_marketplace_title` already refuses to send a title that folds
    to nothing — but it runs at DISPATCH, which is after a worker has been
    paid to photograph the place and the machine has been paid to paint it.
    The same question asked of the catalogue costs nothing and is answerable
    on the day the sheet is imported, when the fix is one spreadsheet edit.

    It also asks two things dispatch does not: whether the title is over the
    100-character cap FAA truncates at silently, and whether it already ends
    in FAA's own "#2" numbering — which would collide with the renumbering
    scheme itself and make the listing address unguessable.
    """
    from .pipeline import (MARKETPLACE_TITLE_MAX, clean_for_marketplace,
                           tidy_separators, validate_marketplace_title)

    rows = []
    for tid, ext, name in _title_rows(db, scope):
        folded = tidy_separators(clean_for_marketplace(name))
        why = validate_marketplace_title(name, folded)
        if not why and len(name.strip()) > MARKETPLACE_TITLE_MAX:
            why = (f"{len(name.strip())} characters — FineArtAmerica cuts at "
                   f"{MARKETPLACE_TITLE_MAX} without saying so.")
        if not why and re.search(r"#\s*\d+\s*$", name):
            why = ("ends in a # and a number, which is how FineArtAmerica "
                   "renumbers a name it already holds. Ours would be "
                   "indistinguishable from one of theirs.")
        if why:
            rows.append(Finding(f"title {ext} {name!r}", why, "/admin/master"))

    total = len(rows)
    return _result(
        "titles_the_marketplace_would_reject",
        f"{total} title(s) would be refused or silently changed"
        if total else "Every title survives the marketplace's rewriting",
        "FineArtAmerica strips accents and punctuation, cuts at 100 "
        "characters, and refuses a name that ends up empty. These titles do "
        "not survive that intact. Fix them in the sheet and re-import — "
        "doing it after a listing exists does not give the old name back.",
        "error" if total else "ok", rows[:MAX_ROWS], total,
    )


def check_titles_that_share_a_folder(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: no two titles produce one folder on the worker machine.

    ════════════════════════════════════════════════════════════════════════
    A DIFFERENT COLLISION FROM THE MARKETPLACE ONE, WITH A DIFFERENT CAUSE
    ════════════════════════════════════════════════════════════════════════
    Windows forbids nine characters in a folder name, so `folder_name_for`
    replaces them. That replacement is LOSSY, and two different titles can
    be replaced into the same folder: "Rome: Forum" and "Rome- Forum" both
    become "Rome- Forum". The second worker's photographs would then be
    saved into the first title's folder, and a poster's path is frozen at
    first save — so it would never be noticed and never be undone.

    Windows also strips a trailing dot or space silently, and refuses a
    handful of reserved device names outright. Both are checked here because
    both produce a folder that is not the one the database believes in.

    The folder name includes the title's NUMBER, so two titles only collide
    if they share that too — which cannot happen while external_ids are
    unique. This check therefore compares the title part alone, which is the
    honest question: it stays useful if the numbering ever changes.
    """
    from .parsing import sanitize

    RESERVED = {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} \
        | {f"LPT{i}" for i in range(1, 10)}

    groups: dict[str, list] = {}
    odd: list = []
    for tid, ext, name in _title_rows(db, scope):
        safe = sanitize(name)
        if not safe:
            continue                    # the reject check above owns this one
        groups.setdefault(safe.lower(), []).append((ext, name))
        # NOT AN ALARM ANY MORE, because sanitize() removes the trailing dot
        # itself now (2026-09-10). Kept as the reason that code exists: a
        # trailing dot is accepted by Windows and silently dropped, while
        # Linux keeps it — so the server wrote a folder the node could not
        # find. If sanitize ever stops doing it, this speaks again.
        if sanitize(name) != sanitize(name).rstrip(". "):
            odd.append(Finding(
                f"title {ext} {name!r}",
                "still ends in a dot or a space after the folder name is "
                "built. Windows drops those without telling anyone, so the "
                "folder on disk would not be the one the database records.",
                "/admin/master"))
        if safe.split(".")[0].strip().upper() in RESERVED:
            odd.append(Finding(
                f"title {ext} {name!r}",
                "is a name Windows reserves for a device, so a folder cannot "
                "be created with it at all.", "/admin/master"))

    clashes = {k: v for k, v in groups.items() if len(v) > 1}
    rows = [
        Finding(f'both become the folder "{sanitize(members[0][1])}"',
                " · ".join(f"title {e} {n!r}" for e, n in members[:6]),
                "/admin/master")
        for members in list(clashes.values())[:MAX_ROWS]
    ] + odd[:MAX_ROWS]

    total = len(clashes) + len(odd)
    return _result(
        "titles_that_share_a_folder",
        f"{total} title(s) cannot have a folder of their own"
        if total else "Every title gets its own folder on the worker machine",
        "Windows will not accept nine of the characters people put in place "
        "names, so the folder builder replaces them — and two different "
        "titles can end up replaced into ONE folder. The second worker's "
        "photographs would be saved into the first title's folder, and a "
        "poster's path never changes once it is set. Rename one of each pair.",
        "error" if total else "ok", rows, total,
    )


def check_titles_with_invisible_characters(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a title contains only characters a person can see.

    ════════════════════════════════════════════════════════════════════════
    THE HARDEST KIND TO DIAGNOSE BY EYE, WHICH IS WHY A MACHINE ASKS
    ════════════════════════════════════════════════════════════════════════
    A non-breaking space and a space look identical on every screen. A
    zero-width joiner looks like nothing at all. Both survive a copy out of a
    spreadsheet or a web page, and both make two titles that LOOK the same
    compare as different — so the duplicate check above passes, both get
    worked on, and the marketplace folds them together anyway.

    Leading and trailing whitespace belongs here for the same reason: it is
    invisible, it changes the folder name, and it is one strip() away from
    being fixed at the source.
    """
    INVISIBLE = {
        " ": "a non-breaking space posing as a space",
        "​": "a zero-width space",
        "‌": "a zero-width non-joiner",
        "‍": "a zero-width joiner",
        "﻿": "a byte-order mark",
        "\t": "a tab",
        "\n": "a line break",
        "\r": "a carriage return",
    }

    rows = []
    for tid, ext, name in _title_rows(db, scope):
        faults = [word for ch, word in INVISIBLE.items() if ch in name]
        if name != name.strip():
            faults.append("space at the start or the end")
        if "  " in name:
            faults.append("two spaces in a row")
        if faults:
            rows.append(Finding(f"title {ext} {name.strip()!r}",
                                "contains " + ", ".join(faults), "/admin/master"))

    total = len(rows)
    return _result(
        "titles_with_invisible_characters",
        f"{total} title(s) contain characters you cannot see"
        if total else "No title carries an invisible character",
        "These titles hold something that does not show on screen — usually "
        "a non-breaking space or stray whitespace picked up from a "
        "spreadsheet. Two titles that look identical will compare as "
        "different, so the duplicate check passes and the marketplace merges "
        "them anyway. Clean them in the sheet.",
        "error" if total else "ok", rows[:MAX_ROWS], total,
    )


def check_external_ids_are_sound(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: inside one project, every title has its own number.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS NOT A COSMETIC CHECK
    ════════════════════════════════════════════════════════════════════════
    `external_id` is column 0 of the sheet and, inside a project, the key for
    everything: the folder prefix on the worker machine, the row itself, and
    the number printed beside the title on every screen. Two rows sharing one
    number means two titles sharing one folder, and a lookup by number
    picking whichever row the database happens to return first.

    It has been expensive before. A lookup by external_id that was not scoped
    to a project matched 0 of 4,865 images while printing a confident page of
    findings about the wrong project's data. That fix was scoping; this check
    is the other half — that the numbers are sound WITHIN one project.
    """
    from sqlalchemy import func

    # Grouped per project: with every project scanned, travel's title 1 and
    # quote 1 were counted as one number shared (2,146 false errors on
    # 2026-12-12). external_id is unique only inside one project.
    dupes = (db.query(MasterTitle.project_id, MasterTitle.external_id, func.count(MasterTitle.id))
               .filter(scope.titles, MasterTitle.external_id.isnot(None))
               .group_by(MasterTitle.project_id, MasterTitle.external_id)
               .having(func.count(MasterTitle.id) > 1)
               .all())
    missing = (db.query(func.count(MasterTitle.id))
                 .filter(scope.titles, MasterTitle.external_id.is_(None))
                 .scalar() or 0)

    rows = [Finding(f"title number {ext}", f"{n} titles share this number", "/admin/master",
                    project=scope.label(pid))
            for pid, ext, n in dupes[:MAX_ROWS]]
    if missing:
        rows.append(Finding("no number at all",
                            f"{missing} title(s) have no external_id, so no "
                            f"folder name can be built for them",
                            "/admin/master"))

    total = len(dupes) + (1 if missing else 0)
    return _result(
        "external_ids_are_sound",
        f"{total} problem(s) with title numbers"
        if total else "Every title has its own number",
        "The number in column 0 of your sheet is what names the folder on "
        "the worker machine and what every screen shows beside the title. "
        "Two titles with one number share a folder, and a title with no "
        "number cannot have one built. Fix the numbering in the sheet and "
        "re-import.",
        "error" if total else "ok", rows, total,
    )


def _account_names(db: Session) -> dict[int, str]:
    """
    id -> name for every marketplace account, fetched once.

    A helper rather than a lookup inside each row, because these lists can
    be long and a query per row is a query per row. Preflight now warns
    about that shape, which is how this got written this way.
    """
    return {a_id: name for a_id, name in
            db.query(UploadAccount.id, UploadAccount.name).all()}


def check_number_settings_hold_numbers(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a setting whose default is a number holds a number.

    ════════════════════════════════════════════════════════════════════════
    WHY THE DOOR GUARD IS NOT ENOUGH ON ITS OWN
    ════════════════════════════════════════════════════════════════════════
    Since 2026-09-11 `set_setting` refuses a non-number into a numeric key
    (see `_reject_a_value_the_key_cannot_hold` in pipeline.py). That is a
    statement about tomorrow's WRITES. This is the matching statement about
    the DATA: anything stored before the door existed, or written past the
    door by hand or by an import, is found here instead of as a 500 on
    whichever of the ~20 `int(get_setting(...))` readers touches it first —
    one of which is the worker's entire state call.
    """
    from .models import AppSetting
    from .pipeline import DEFAULTS, SETTINGS_ROOT

    numeric = {k: v for k, v in DEFAULTS.items()
               if isinstance(v, (int, float)) and not isinstance(v, bool)}
    rows: list = []
    total = 0
    for row in (db.query(AppSetting)
                  .filter(AppSetting.key.like(f"{SETTINGS_ROOT}.%")).all()):
        tail = row.key.rsplit(".", 1)[-1]
        default = numeric.get(tail)
        if default is None:
            continue
        text = str(row.value or "").strip()
        try:
            float(text) if isinstance(default, float) else int(text)
        except (TypeError, ValueError):
            total += 1
            if len(rows) < MAX_ROWS:
                rows.append(Finding(
                    row.key,
                    f"holds {row.value!r} where a number belongs — every "
                    f"page that reads this setting would fail on it",
                    "/admin/pipeline/settings"))
    return _result(
        "number_settings_hold_numbers",
        f"{total} number setting(s) hold something that is not a number"
        if total else "Every number setting holds a number",
        "A number box that ends up holding text breaks the page that reads "
        "it, not the page that saved it, which makes the cause hard to see. "
        "Re-type the value on the Settings page; the save now refuses "
        "anything that is not a number.",
        "error" if total else "ok", rows, total,
    )


def check_pictures_have_a_measured_size(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every live picture had its size measured when it was saved.

    The size floor (every side at least `min_image_px`) can only refuse a
    picture it could measure. "Could not measure" is let through on
    purpose — it is not evidence of a small picture — so a picture whose
    size came back unknown skipped the floor entirely. Until 2026-09-28
    that happened to any JPEG with more than 64 KB of camera or editor data
    in front of the picture. read_file_dimensions now asks Pillow when the
    quick read fails; this lists anything saved without a size, before or
    since, so the owner can look at it.
    """
    q = (db.query(SavedPoster, MasterTitle)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(SavedPoster.deleted_at.is_(None),
                   or_(SavedPoster.image_width.is_(None),
                       SavedPoster.image_height.is_(None)),
                   scope.titles))
    total = q.count()
    rows = [Finding(scope.title_of(mt),
                    f"picture record {sp.id} ({sp.filename}) was saved without "
                    f"its size being measured, so the size rule never checked it",
                    f"/admin/browse?worker={sp.username}"
                    f"&date={sp.original_save_date}&open={sp.id}",
                    project=scope.label(mt.project_id))
            for sp, mt in q.limit(MAX_ROWS).all()]
    return _result(
        "pictures_have_a_measured_size",
        f"{total} picture(s) were saved without their size being measured"
        if total else "Every picture had its size measured",
        "The rule that every side must be at least the minimum size could not "
        "run on these, so a small picture could be among them. Open each one "
        "and check it by eye; replace it with USE MY OWN PICTURE if it is too "
        "small.",
        "warn" if total else "ok", rows, total,
    )


def check_healed_versions_are_sound(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: an edited version can always be traced to its parent.

    A `variant` letter with no `healed_from`, a parent that is not on the
    same poster, or two siblings wearing the same letter would each make
    the version bar lie — a v1b nobody can say where it came from, or two
    buttons reading v1b for different pictures. The heal endpoint cannot
    write these states; this watches for anything that arrives another way
    (an import, a hand edit).
    """
    from .models import ProcessedImage
    rows: list = []
    total = 0
    healed = (db.query(ProcessedImage)
                .filter(ProcessedImage.variant.isnot(None)).all())
    seen: dict[tuple, int] = {}
    for p in healed:
        problems = []
        if not p.healed_from:
            problems.append("has a letter but no parent recorded")
        else:
            parent = db.query(ProcessedImage).filter_by(id=p.healed_from).first()
            if parent is None:
                problems.append("its parent row does not exist")
            elif parent.saved_poster_id != p.saved_poster_id:
                problems.append("its parent belongs to a different image")
        fam = (p.saved_poster_id, p.attempt, p.variant)
        seen[fam] = seen.get(fam, 0) + 1
        if seen[fam] == 2:
            problems.append(f"two versions wear the letter v{p.attempt}{p.variant}")
        if problems:
            total += 1
            if len(rows) < MAX_ROWS:
                rows.append(Finding(f"healed version record {p.id} (v{p.attempt}{p.variant})",
                                    "; ".join(problems), "/admin/pipeline"))
    return _result(
        "healed_versions_are_sound",
        f"{total} healed version(s) cannot be traced properly"
        if total else "Every healed version traces to its parent",
        "An edited (lettered) version is a free Photopea edit. Its letter "
        "and its parent link are what let the screen show v1 · v1b honestly; "
        "a broken link means the version bar could mislabel pictures.",
        "error" if total else "ok", rows, total,
    )


def check_retired_titles_hold_nothing(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a title retired as 'unusable' holds NO live picture, and the
    pay-despite-delete mark never sits on a picture that is still alive.

    The retire flow (2026-09-20) promises both in one motion: pictures
    withdrawn (soft-deleted, still paid) and the title parked. Every door
    that could break the promise is guarded — the worker's queue and browse,
    go-to-title, the admin's add-poster box — but "kept in step by hand
    across many paths" is the definition of a thing that drifts, so this
    watches the STATE those guards protect. A live picture under a retired
    title would be invisible on most screens while quietly counting
    somewhere; an alive picture wearing the pay mark means some new path
    set the flag without doing the deletion.
    """
    rows = []
    bad_alive = (db.query(SavedPoster, MasterTitle)
                   .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                   .filter(MasterTitle.status == "unusable",
                           SavedPoster.deleted_at.is_(None))
                   .all())
    for sp, mt in bad_alive:
        rows.append(Finding(
            what=f"live picture record {sp.id} under retired title '{mt.title}'",
            detail="the title is unusable but this picture was never "
                   "withdrawn — some door around the retire flow let it in",
            project=scope.label(_project_of(db, sp)),
        ))
    bad_marked = (db.query(SavedPoster)
                    .filter(SavedPoster.pay_despite_delete == 1,
                            SavedPoster.deleted_at.is_(None))
                    .all())
    for sp in bad_marked:
        rows.append(Finding(
            what=f"picture record {sp.id} ({sp.filename}) wears the "
                 f"pay-despite-delete mark while still alive",
            detail="the mark only means anything on a withdrawn picture; "
                   "something set it without doing the deletion",
            project=scope.label(_project_of(db, sp)),
        ))
    total = len(rows)
    return _result(
        "retired_titles_hold_nothing",
        f"{total} retire promise(s) broken" if total
        else "Retired titles hold nothing, and the pay mark sits only on withdrawn pictures",
        "The RETIRE TITLE flow makes two promises in one motion: the "
        "worker's picture is withdrawn (but still paid), and the title "
        "never takes work again. Each row here is one of those promises "
        "broken by some path the guards did not cover — say which row and "
        "the door can be found and closed.",
        "warn" if total else "ok", rows[:MAX_ROWS], total,
    )


# ════════════════════════════════════════════════════════════════════════════
#  STEP 2 AND BATCHES (v266)
# ════════════════════════════════════════════════════════════════════════════

def check_batch_claims_have_an_open_batch(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a picture held by a batch ("batch:<n>") belongs to a batch that
    is still open at OpenAI.

    A batch claim carries no claim time on purpose — a batch may honestly
    take 24 hours, which the stale-claim reaper would read as abandoned — so
    the reaper never frees these. That makes this check the ONLY thing that
    would notice a batch that was closed while a picture was still marked as
    being in it: the picture would sit at 'processing' for ever, in no queue.
    Every exit of ai_batches puts its pictures back; this holds whatever the
    next exit does.
    """
    from .models import AIBatch
    open_ids = {f"batch:{i}" for (i,) in
                db.query(AIBatch.id).filter(AIBatch.collected_at.is_(None)).all()}
    q = (db.query(SavedPoster, MasterTitle)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(SavedPoster.pipeline_status == "processing",
                   SavedPoster.claimed_by.like("batch:%"),
                   SavedPoster.deleted_at.is_(None), scope.titles))
    stranded = [(sp, mt) for sp, mt in q.all() if sp.claimed_by not in open_ids]
    rows = [Finding(scope.title_of(mt),
                    f"picture record {sp.id} is held by {sp.claimed_by}, which "
                    f"is already closed", "/admin/pipeline",
                    project=scope.label(mt.project_id))
            for sp, mt in stranded[:MAX_ROWS]]
    return _result(
        "batch_claims_have_an_open_batch",
        f"{len(stranded)} picture(s) are held by a batch that has ended"
        if stranded else "Every picture held by a batch is in an open one",
        "These pictures are marked as being painted in a batch at OpenAI, but "
        "that batch has already been collected, so nothing would bring them "
        "back. Restarting the site puts them back in the paint queue (the "
        "painter's start-up repair does it). Tell whoever maintains this too — "
        "the batch code should have done it itself.",
        "error" if stranded else "ok", rows, len(stranded),
    )


def check_batch_pictures_stay_in_their_batch(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: while a painting batch is open, each of its pictures is still
    held by it.

    The mirror of the check above. A picture taken out of an open batch —
    RELEASE or RETRY did it until v269 — goes back in the paint queue and is
    painted AGAIN, paid twice, and the batch's own answer is then dropped as
    "changed while at OpenAI". The buttons now refuse; this watches every
    path that is not a button.
    """
    from .models import AIBatch, AIBatchItem
    q = (db.query(SavedPoster, MasterTitle, AIBatch)
           .join(AIBatchItem, AIBatchItem.saved_poster_id == SavedPoster.id)
           .join(AIBatch, AIBatch.id == AIBatchItem.batch_id)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(AIBatch.collected_at.is_(None), AIBatch.stage == 1,
                   AIBatchItem.outcome.is_(None),
                   SavedPoster.deleted_at.is_(None), scope.titles))
    left = [(sp, mt, b) for sp, mt, b in q.all()
            if sp.claimed_by != f"batch:{b.id}"]
    rows = [Finding(scope.title_of(mt),
                    f"picture record {sp.id} is in open batch {b.id} but is now "
                    f"'{sp.pipeline_status}'", "/admin/pipeline",
                    project=scope.label(mt.project_id))
            for sp, mt, b in left[:MAX_ROWS]]
    return _result(
        "batch_pictures_stay_in_their_batch",
        f"{len(left)} picture(s) left a batch that OpenAI is still painting"
        if left else "Every picture in an open batch is still held by it",
        "These pictures were sent to OpenAI in a batch that has not come back "
        "yet, but something took them out of it. They may be painted a second "
        "time and paid for twice, and the batch's answer for them will be "
        "thrown away. Tell whoever maintains this which button or action you "
        "used on them.",
        "warn" if left else "ok", rows, len(left),
    )


def check_batches_are_answered_in_time(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: an open batch is collected within a few hours of OpenAI's own
    24-hour deadline. Past that, the site has stopped asking about it — the
    painting thread is down, or every check of it is failing — and its
    pictures wait with nothing on screen moving.
    """
    from .models import AIBatch
    cutoff = datetime.utcnow() - timedelta(hours=3)
    q = db.query(AIBatch).filter(AIBatch.collected_at.is_(None),
                                 AIBatch.expires_at.isnot(None),
                                 AIBatch.expires_at < cutoff)
    if scope.project_id:
        q = q.filter(AIBatch.project_id == scope.project_id)
    late = q.all()
    rows = [Finding(f"batch record {b.id} (step {b.stage})",
                    f"OpenAI's deadline was {b.expires_at:%Y-%m-%d %H:%M} UTC; "
                    f"last checked {b.last_checked_at:%Y-%m-%d %H:%M} UTC"
                    if b.last_checked_at else
                    f"OpenAI's deadline was {b.expires_at:%Y-%m-%d %H:%M} UTC; never checked",
                    "/admin/pipeline")
            for b in late[:MAX_ROWS]]
    return _result(
        "batches_answered_in_time",
        f"{len(late)} batch(es) are past their deadline and not collected"
        if late else "No batch is overdue",
        "OpenAI promises every batch within 24 hours, and the site collects it "
        "a few minutes after. These have gone well past that. The AI PAINTING "
        "panel on the Pipeline page shows the last problem met while checking.",
        "error" if late else "ok", rows, len(late),
    )


def check_usage_recorded(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: every collected batch has its token counts on the Usage tab
    (usage_recorded_at set). collect() copies them from the file it has just
    downloaded; ai_usage.sweep() fetches any it missed, one batch every two
    minutes. A batch still missing after 12 hours means the sweep is not
    running or every try fails, and the Usage tab is short by that batch.
    """
    from .models import AIBatch
    cutoff = datetime.utcnow() - timedelta(hours=12)
    q = db.query(AIBatch).filter(AIBatch.collected_at.isnot(None),
                                 AIBatch.collected_at < cutoff,
                                 AIBatch.usage_recorded_at.is_(None))
    if scope.project_id:
        q = q.filter(AIBatch.project_id == scope.project_id)
    late = q.order_by(AIBatch.id.asc()).all()
    rows = [Finding(f"batch record {b.id} (step {b.stage})",
                    f"collected {b.collected_at:%Y-%m-%d %H:%M} UTC, "
                    f"token counts not copied yet", "/admin/usage")
            for b in late[:MAX_ROWS]]
    return _result(
        "usage_recorded",
        f"{len(late)} batch(es) are missing from the Usage tab"
        if late else "Every collected batch is counted on the Usage tab",
        "The site copies each batch's token counts from OpenAI's answer file. "
        "Right after v292 is deployed, the older batches are filled in at about "
        "30 an hour, so a count that falls is fine. A count that stays means the "
        "painting thread is down or OpenAI refuses the file download.",
        "warn" if late else "ok", rows, len(late),
    )


def check_step2_work_can_move(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a painting waiting for step 2 is in a project where step 2 is
    switched on. Switched off, nothing will ever send it, it is not on
    Approve Artwork, and it is not in any upload queue — the quietest place
    in the system for a picture to be lost.
    """
    from .pipeline import step2_active
    rows, total = [], 0
    for proj in db.query(Project).filter(Project.is_active == 1).all():
        if scope.project_id and proj.id != scope.project_id:
            continue
        if step2_active(db, proj):
            continue
        n = (db.query(func.count(ProcessedImage.id))
               .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
               .filter(ProcessedImage.project_id == proj.id,
                       ProcessedImage.is_current == 1,
                       ProcessedImage.review_status.in_(("step2", "step2_failed")),
                       SavedPoster.deleted_at.is_(None)).scalar() or 0)
        if n:
            total += n
            rows.append(Finding(proj.name, f"{n} painting(s) wait for step 2, "
                                           f"which is switched off here",
                                "/admin/pipeline/settings#processing"))
    return _result(
        "step2_work_can_move",
        f"{total} painting(s) wait for a step 2 that is switched off"
        if total else "Every painting waiting for step 2 can get it",
        "Switch step 2 back on (Settings → Step 2), or ask for these to be "
        "put back on Approve Artwork as plain paintings.",
        "error" if total else "ok", rows, total,
    )


def check_queued_uploads_point_at_released_pictures(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: an upload waiting in the queue points at the CURRENT,
    released picture of its poster.

    Since v266 the uploader refuses any other row — step 2 can take an
    approved painting back to be flattened, and its queued row must not
    send the painting. A row the uploader refuses is a row that waits for
    ever, so this lists them: approving the new picture on Approve Artwork
    points each one at it (ensure_upload_rows).
    """
    q = (db.query(UploadTracking, ProcessedImage, MasterTitle)
           .join(ProcessedImage, UploadTracking.processed_image_id == ProcessedImage.id)
           .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(UploadTracking.status.in_(("pending", "failed")),
                   SavedPoster.deleted_at.is_(None),
                   or_(ProcessedImage.is_current != 1,
                       ~func.coalesce(ProcessedImage.review_status, "approved")
                        .in_(("approved",))),
                   scope.titles))
    total = q.count()
    rows = [Finding(scope.title_of(mt),
                    f"upload row {t.id} points at a picture that is "
                    f"{'not the current one' if pi.is_current != 1 else repr(pi.review_status)}",
                    "/admin/pipeline/review", project=scope.label(mt.project_id))
            for t, pi, mt in q.limit(MAX_ROWS).all()]
    return _result(
        "queued_uploads_point_at_released_pictures",
        f"{total} queued upload(s) point at a picture that is not released"
        if total else "Every queued upload points at its released picture",
        "The uploader will not send these, because the picture they point at "
        "is not the one you approved — usually because it went to step 2. "
        "They move again once the new picture is approved on Approve Artwork.",
        "warn" if total else "ok", rows, total,
    )


# Upload-row states that hold, or are on their way to, a listing on the
# marketplace. A 'relist' row (v289) is a deleted listing waiting to go back
# up, so it counts: it will become a listing.
_LISTING_STATES = ("uploaded", "uploading", "pending", "failed", "relist")


def check_one_listing_per_title_slot(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: one title slot — (account, title, letter) — holds at most
    ONE listing, live or on its way.

    RE-UPLOAD (v289) sends a deleted listing back up on the SAME row, and
    USE MY OWN PICTURE moves that row onto the new picture. If either ever
    made a second row instead — or a replaced picture's row stayed live
    beside its successor's — one title would go up twice on one account,
    and FineArtAmerica would list the second as "#2". This asks about the
    rows themselves, soft-deleted pictures included, so it holds whatever
    door wrote them.
    """
    slot = (db.query(UploadTracking.account_id, SavedPoster.master_title_id,
                     func.coalesce(UploadTracking.letter_index, 0).label("li"),
                     func.count(UploadTracking.id).label("n"),
                     func.group_concat(UploadTracking.id).label("ids"))
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(UploadTracking.status.in_(_LISTING_STATES), scope.titles)
              .group_by(UploadTracking.account_id, SavedPoster.master_title_id,
                        func.coalesce(UploadTracking.letter_index, 0))
              .having(func.count(UploadTracking.id) > 1))
    found = slot.all()
    total = len(found)
    names = _account_names(db)
    titles = {t.id: t for t in db.query(MasterTitle).filter(
        MasterTitle.id.in_([mid for _, mid, _, _, _ in found[:MAX_ROWS]] or [0]))}
    rows = []
    for acct, mid, li, n, ids in found[:MAX_ROWS]:
        t = titles.get(mid)
        rows.append(Finding(
            f"{scope.title_of(t) if t else f'title record {mid}'} · "
            f"{names.get(acct, f'account record {acct}')}",
            f"{n} upload rows (records {ids}) hold this one title slot",
            "/admin/listings", project=scope.label(t.project_id if t else None)))
    return _result(
        "one_listing_per_title_slot",
        f"{total} title(s) would go up more than once on one account"
        if total else "Every title goes up at most once per account",
        "One title has two upload rows on the same account, live or waiting. "
        "Both would reach the marketplace, and FineArtAmerica would rename the "
        "second one \"#2\". Pause uploads (daily limit 0) and tell me which "
        "title it is before anything else goes up.",
        "error" if total else "ok", rows, total,
    )


def check_relisted_rows_are_sound(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: a deleted listing sent back up (v289) is never counted as
    live until it has really gone up AGAIN.

    pipeline.relist_listing clears uploaded_at and stamps relisted_at, and
    only report_uploaded may set uploaded_at afterwards. So:
      * a 'relist' row always has relisted_at (it was sent back on purpose);
      * a relisted row that reads 'uploaded' went up AFTER it was sent back;
      * a 'relist' row sits on a picture that still exists — a withdrawn
        picture's row is either stood down or moved to its successor.
    """
    q = (db.query(UploadTracking, SavedPoster, MasterTitle)
           .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
           .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
           .filter(scope.titles,
                   or_((UploadTracking.status == "relist")
                       & UploadTracking.relisted_at.is_(None),
                       (UploadTracking.status == "relist")
                       & SavedPoster.deleted_at.isnot(None),
                       (UploadTracking.status == "uploaded")
                       & UploadTracking.relisted_at.isnot(None)
                       & (UploadTracking.uploaded_at.is_(None)
                          | (UploadTracking.uploaded_at < UploadTracking.relisted_at)))))
    total = q.count()
    rows = []
    for t, sp, mt in q.limit(MAX_ROWS).all():
        if t.status == "relist" and t.relisted_at is None:
            why = "waits to go back up but was never sent back"
        elif t.status == "relist":
            why = "waits to go back up on a picture that was taken down"
        else:
            why = "reads live, but has not gone up since it was sent back"
        rows.append(Finding(scope.title_of(mt), f"upload row {t.id} {why}",
                            "/admin/listings", project=scope.label(mt.project_id)))
    return _result(
        "relisted_rows_are_sound",
        f"{total} re-uploaded listing(s) are in a state that cannot happen"
        if total else "Every re-uploaded listing is where it should be",
        "These are listings you deleted and sent back up with RE-UPLOAD. "
        "Either one counts as live without having gone up again, or one "
        "waits on a picture that is gone, so it would never go up. Tell me "
        "which ones; do not press anything on them first.",
        "error" if total else "ok", rows, total,
    )


def check_own_picks_painted_while_step1_off(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: with Step 1 switched off, your own picture waiting to be
    painted carries the hand-named mark (paint_requested_at).

    Step 1 OFF paints ONLY pictures named by hand (gpt_worker.paint_queue).
    USE MY OWN PICTURE sends the pick to painting without payment, and until
    v289 it did not name it — so every pick made while Step 1 was off waited
    for ever with nothing on any screen saying why (found 2026-11-01: 444).
    Asked per project, because the switch is per project.
    """
    from .pipeline import step1_open
    projects = (db.query(Project).filter(Project.processor == "gpt").all())
    if scope.project_id:
        projects = [p for p in projects if p.id == scope.project.id]
    projects = [p for p in projects if not step1_open(db, p)]
    if not projects:
        return _skipped("own_picks_painted_while_step1_off",
                        "Own pictures waiting while Step 1 is off",
                        "Step 1 is switched on (or nothing here paints with "
                        "GPT), so every greenlit picture is painted.")
    from .pipeline import project_scope, _default_project_id
    total = 0
    rows: list = []
    for proj in projects:
        q = (db.query(SavedPoster, MasterTitle)
               .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
               .filter(SavedPoster.added_by.isnot(None),
                       SavedPoster.deleted_at.is_(None),
                       SavedPoster.pipeline_status.in_(("greenlit", "failed_processing")),
                       SavedPoster.paint_requested_at.is_(None),
                       project_scope(proj.id, default_project_id=_default_project_id(db)),
                       scope.titles))
        n = q.count()
        total += n
        rows += [Finding(scope.title_of(mt),
                         f"picture record {sp.id} is your own pick and waits to "
                         f"be painted, but Step 1 is off and it was not named",
                         "/admin/pipeline", project=scope.label(mt.project_id))
                 for sp, mt in q.limit(max(0, MAX_ROWS - len(rows))).all()]
    return _result(
        "own_picks_painted_while_step1_off",
        f"{total} of your own pictures wait for a painting that will not come"
        if total else "Every picture of your own waiting to be painted will be",
        "Step 1 is switched off, so only pictures named by hand are painted. "
        "These are your own pictures, sent to painting by USE MY OWN PICTURE "
        "before it named them. They wait until Step 1 is switched on or each "
        "one is named. Painting costs money, so nothing is done about them "
        "automatically — ask me first.",
        "warn" if total else "ok", rows, total,
    )


def check_reedit_old_files_untouched(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT: while a live poster is RE-EDITED (v306), the picture its live
    listing shows still has its files, and no other picture names them.

    The shop sells the old file until the owner swaps it by hand and ticks
    REPLACED ON FAA (app/reedit.py). An approval that deleted it ('discarded'),
    or a new print file built on the same path (`reedit.safe_print_path`
    exists to stop that), would leave the listing with nothing behind it,
    or overwrite it with a picture he never chose for it.
    """
    rows = []
    total = 0
    for sp, mt in (db.query(SavedPoster, MasterTitle)
                     .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                     .filter(SavedPoster.reedit_at.isnot(None),
                             SavedPoster.deleted_at.is_(None), scope.titles).all()):
        old = (db.query(ProcessedImage).filter_by(id=sp.reedit_old_pid).first()
               if sp.reedit_old_pid else None)
        problem = None
        if old is None:
            problem = "its old live picture record is missing"
        elif (old.review_status or "") == "discarded":
            problem = "its old live picture was deleted before REPLACED ON FAA"
        else:
            paths = {p for p in (old.storage_path, old.preview_path,
                                 old.master_path) if p}
            if paths:
                clash = (db.query(ProcessedImage.id)
                           .filter(ProcessedImage.id != old.id,
                                   ProcessedImage.review_status != "discarded",
                                   or_(ProcessedImage.storage_path.in_(paths),
                                       ProcessedImage.preview_path.in_(paths),
                                       ProcessedImage.master_path.in_(paths)))
                           .first())
                if clash:
                    problem = (f"picture {clash[0]} uses the same file as the "
                               f"old live picture")
        if problem:
            total += 1
            if len(rows) < MAX_ROWS:
                rows.append(Finding(scope.title_of(mt), f"re-edit of poster {sp.id}: {problem}",
                                    "/admin/pipeline", project=scope.label(mt.project_id)))
    return _result(
        "reedit_old_files_untouched",
        f"{total} re-edit(s) lost or share the old live file"
        if total else "Every re-edit still has its old live file, unshared",
        "A live poster being re-edited must keep the file the shop is selling "
        "until you tick REPLACED ON FAA. Tell me: do not tick it until this is "
        "looked at.",
        "error" if total else "ok", rows, total,
    )


def check_quote_pairs_are_whole(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT (quote posters, 2026-12-07): a quote is one White and one
    Black poster that move together, in their place in the upload queue.

    For every title holding posters with a colourway (SavedPoster.variant):
      * exactly one live W and one live B;
      * each poster's upload_seq is the one its quote number gives
        (app/quotes.upload_seq_for: Q1W Q2B ... Q50B, then Q2W ... Q1B), so
        no two posters of one colour go up back to back;
      * both current pictures carry the SAME review state — one approval,
        one re-render or one drop covers both (app/quotes.widen_to_pairs);
      * an approved pair has an upload row for each colour on every enabled
        account of its project (ensure_upload_rows).
    A broken pair uploads one colour alone, or breaks the W/B pattern on the
    shop, which no other check would notice.
    """
    from .pipeline import accounts_for_project
    from .quotes import upload_seq_for
    posters = (db.query(SavedPoster, MasterTitle)
                 .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                 .filter(SavedPoster.variant.isnot(None),
                         SavedPoster.deleted_at.is_(None), scope.titles).all())
    if not posters:
        return _skipped("quote_pairs_are_whole", "Quote posters move in whole W/B pairs",
                        "No poster here has a colourway (only quote posters do).")
    by_title: dict = {}
    for sp, mt in posters:
        by_title.setdefault(mt.id, (mt, []))[1].append(sp)
    ids = [sp.id for sp, _mt in posters]
    current = {}
    for pic in (db.query(ProcessedImage)
                  .filter(ProcessedImage.saved_poster_id.in_(ids),
                          ProcessedImage.is_current == 1).all()):
        current[pic.saved_poster_id] = pic
    queued = {(r.saved_poster_id, r.account_id) for r in
              db.query(UploadTracking.saved_poster_id, UploadTracking.account_id)
                .filter(UploadTracking.saved_poster_id.in_(ids)).all()}
    accounts: dict = {}
    found = []
    for mt, sps in by_title.values():
        problems = []
        kinds = sorted(sp.variant for sp in sps)
        if kinds != ["B", "W"]:
            problems.append(f"has posters {'/'.join(kinds)} instead of one W and one B")
        for sp in sps:
            want = upload_seq_for(mt.external_id or 0, sp.variant) if mt.external_id else None
            if sp.upload_seq != want:
                problems.append(f"{sp.variant} has queue place {sp.upload_seq}, its number gives {want}")
        states = {(current[sp.id].review_status if sp.id in current else "re-rendering")
                  for sp in sps}
        if len(states) > 1:
            problems.append("its two colours disagree: " + " / ".join(sorted(states)))
        if states == {"approved"}:
            if mt.project_id not in accounts:
                accounts[mt.project_id] = [a.id for a in accounts_for_project(db, mt.project_id)
                                           if a.is_enabled]
            for sp in sps:
                for acct in accounts[mt.project_id]:
                    if (sp.id, acct) not in queued:
                        problems.append(f"{sp.variant} is approved but has no upload row "
                                        f"for account {acct}")
        if problems:
            found.append(Finding(scope.title_of(mt), f"quote {mt.external_id}: " + "; ".join(problems),
                                 "/admin/pipeline/review", project=scope.label(mt.project_id)))
    total = len(found)
    return _result(
        "quote_pairs_are_whole",
        f"{total} quote(s) are not a whole W/B pair" if total
        else "Every quote is a whole W/B pair in its place in the queue",
        "A quote is a White and a Black poster that are approved, re-rendered "
        "and dropped together, and go up in the fixed W/B order. One of these "
        "is broken, so one colour could go up alone or two of one colour "
        "could go up back to back. Tell me which quote; do not fix it by hand.",
        "error" if total else "ok", found[:MAX_ROWS], total,
    )


# The longest healthy chunk took 16 minutes (MEASURED 2026-12-10, 123 runs)
# and a stuck one is stopped after 15 silent minutes, so an hour without a
# new report means the renderer itself is down or stuck.
RENDERER_QUIET_S = 3600


def check_quote_renderer_moves(db: Session, scope: Scope) -> CheckResult:
    """
    INVARIANT (2026-12-10): the quote renderer reports at least once an hour,
    and gives no quote up.

    On 2026-12-09 it stood still for 12 hours while every screen said
    "rendering", and 5 quotes had been given up without a word. The owner
    found the first; nobody could have found the second. The report's age
    is the FILE's clock: the renderer writes its time in its own zone.
    """
    import time
    from . import quotes as Q
    from .quotes_view import is_quotes
    key, name = "quote_renderer_moves", "The quote renderer is working"
    if scope.project is not None and not is_quotes(scope.project):
        return _skipped(key, name, "This project's posters do not come from the quote renderer.")
    try:
        age = time.time() - (Q.QUOTES_DIR / "runner_status.json").stat().st_mtime
    except OSError:
        return _skipped(key, name, "The quote renderer has never run here.")
    st = Q.runner_status()
    found = []
    if age > RENDERER_QUIET_S:
        found.append(Finding(f"The renderer last reported {age / 3600:.1f} hours ago",
                             f"it said: {st.get('state') or 'nothing'}", "/admin/pipeline"))
    stuck = len(found)
    given_up = st.get("given_up") or []
    found += [Finding(f"Given up after two tries: {pid}", "it will not render again by itself",
                      "/admin/pipeline") for pid in given_up[:MAX_ROWS]]
    return _result(
        key,
        "The quote renderer has stopped" if stuck
        else f"The quote renderer gave up {len(given_up)} quote(s)" if given_up else name,
        "The renderer reports every few minutes while it works and every minute "
        "while it has nothing to do. No report for an hour means nothing is being "
        "rendered. A quote it gave up failed twice and stays without a poster. "
        "Tell me; do not fix it by hand.",
        "error" if stuck else "warn" if given_up else "ok", found, stuck + len(given_up),
    )


CHECKS: list[Callable[[Session, "Scope"], CheckResult]] = [
    check_quote_renderer_moves,
    check_quote_pairs_are_whole,
    check_reedit_old_files_untouched,
    check_batch_claims_have_an_open_batch,
    check_batch_pictures_stay_in_their_batch,
    check_batches_are_answered_in_time,
    check_usage_recorded,
    check_step2_work_can_move,
    check_queued_uploads_point_at_released_pictures,
    check_healed_versions_are_sound,
    check_number_settings_hold_numbers,
    check_approved_without_a_print_file,
    check_print_files_have_todays_enlargement,
    check_current_image_was_discarded,
    check_left_for_photoshop_is_reachable,
    check_titles_hold_too_many_pictures,
    check_titles_are_paid_once,
    check_paid_ahead_pictures_settled,
    check_deductions_fit_their_payment,
    check_settled_pictures_were_paid,
    check_admin_picks_reach_painting,
    check_own_picks_painted_while_step1_off,
    check_kept_pictures_reach_painting,
    check_sales_page_is_saved,
    check_nothing_queued_without_a_look,
    check_withdrawn_pictures_hold_no_waiting_painting,
    check_pictures_have_a_measured_size,
    check_generations_share_a_file,
    check_live_titles_are_unique_per_account,
    check_one_listing_per_title_slot,
    check_relisted_rows_are_sound,
    check_needs_revision_matches_open_flags,
    check_finished_titles_hold_no_unseen_replacement,
    check_retired_titles_hold_nothing,
    check_backgrounds_are_readable,
    check_chosen_colour_was_painted,
    check_upload_gap_is_holding,
    check_quote_pairs_apart,
    check_quote_colours_spaced,
    check_quotes_no_highlight,
    check_failure_evidence_is_pruned,
    check_recalled_poster_still_painted,
    check_year_is_a_year_or_nothing,
    check_titles_collide_after_folding,
    check_titles_the_marketplace_would_reject,
    check_titles_that_share_a_folder,
    check_titles_with_invisible_characters,
    check_external_ids_are_sound,
    check_missing_files,
    check_posters_without_title,
    check_orphan_files,
    check_complete_without_posters,
    check_open_revisions_on_deleted,
    check_closed_flags_stay_closed,
    check_pending_titles_are_clean,
    check_style_picture_is_there,
    check_stale_claims,
    check_projects_match_registry,
    check_sheet_columns_all_or_nothing,
    check_approved_images_have_a_background,
    check_search_phrasings_name_a_place,
    check_prompt_matches_style_toggle,
    check_claims_by_inactive,
    check_greenlit_not_complete,
    check_uploaded_without_processed,
    check_upload_accounts,
    check_duplicate_accounts,
    check_account_never_read,
    check_upload_project_starved,
    check_unclassified_ledger_rows,
    check_earnings_retry_gave_up,
    check_orphaned_bans,
    # ── Listing-health invariants (the TeePublic store checks left with
    #    that mechanism, 2026-09-06 — these are FineArtAmerica's) ───────
    check_unpayable_but_counted,
    check_listing_sweep_believable,
    check_two_current_images,
    check_worker_agent_current,
    check_orphaned_upload_rows,
    check_unassigned_titles,
    check_duplicate_hashes,
]


def run_all(db: Session, only: Optional[list[str]] = None,
            project_id: Optional[int] = None) -> dict:
    """
    Run every check (or just the named ones) and return a serialisable report.

    `project_id` narrows the whole run to one niche. Without it every check
    looks across the install and each finding says which project it came
    from — which is the useful default, because the question this page
    answers is usually "is anything wrong anywhere".

    A check that raises is reported as a failed check rather than taking the
    whole page down — the diagnostic tool being unavailable is exactly the
    wrong outcome when something is already wrong.
    """
    _PROJECT_OF_CACHE.clear()
    scope = Scope(db, project_id)
    results = []
    for fn in CHECKS:
        try:
            res = fn(db, scope)
        except Exception as e:
            res = CheckResult(
                key=getattr(fn, "__name__", "check"),
                title=getattr(fn, "__name__", "check").replace("_", " ").title(),
                explain="This check could not run.",
                severity="warn", error=f"{type(e).__name__}: {e}",
            )
        if only and res.key not in only:
            continue
        results.append(res)

    return {
        "generated_at": datetime.utcnow().isoformat(timespec="seconds"),
        "project": {"id": scope.project_id, "name": scope.name,
                    "all": scope.all_projects},
        "totals": {
            "errors": sum(r.count for r in results if r.severity == "error"),
            "warnings": sum(r.count for r in results if r.severity == "warn"),
            "info": sum(r.count for r in results if r.severity == "info"),
        },
        "checks": [r.as_dict() for r in results],
    }
