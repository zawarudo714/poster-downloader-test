"""
Configuration for the Poster Downloader web app.

Reads from environment variables when present; falls back to sane local
development defaults so `uvicorn app.main:app --reload` works out of the box.
"""

import os
import secrets
from pathlib import Path


# ── Cache busting ────────────────────────────────────────────────────────────
# Bumped on every deploy. Templates append `?v={APP_VERSION}` to every
# <script> and <link rel="stylesheet"> URL, so deploys force browsers to
# refetch JS/CSS automatically — no Ctrl+Shift+R needed by users.
APP_VERSION = "351"


# ── Paths ────────────────────────────────────────────────────────────────────
BASE_DIR = Path(__file__).resolve().parent.parent
APP_DIR = Path(__file__).resolve().parent

# Workspace lives at <project_root>/workspace by default. Override with WORKSPACE_DIR
# in production to put it on a larger volume.
WORKSPACE_DIR = Path(os.environ.get("WORKSPACE_DIR", BASE_DIR / "workspace")).resolve()
WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)

# Worker pictures the owner turned down, kept instead of deleted (v302), so
# a picture check can later be measured against his real decisions. It sits
# BESIDE the workspace, never inside it: every folder in the workspace is
# read as a worker or a project (utils.list_workers, workspace_migration).
REJECTED_DIR = Path(os.environ.get("REJECTED_DIR",
                                   WORKSPACE_DIR.parent / "rejected_originals")).resolve()

# Brave's pictures of each place decided in the teaching round (v346,
# app/teaching.py). Beside the workspace for the same reason.
EXAMPLES_DIR = Path(os.environ.get("EXAMPLES_DIR",
                                   WORKSPACE_DIR.parent / "example_searches")).resolve()

# FineArtAmerica's recently sold prints, saved several times a day (v349,
# app/market.py). Beside the workspace for the same reason.
MARKET_DIR = Path(os.environ.get("MARKET_DIR",
                                 WORKSPACE_DIR.parent / "market_sales")).resolve()

# Database
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{BASE_DIR / 'poster.db'}")


def _sqlite_file_from_url(url: str, fallback: Path) -> Path:
    """
    Extract the on-disk path from a sqlite:/// URL.

    DB_PATH must track DATABASE_URL. It's used by the backup/restore code
    (app/backups.py) to copy and replace the actual file, so if someone
    relocates the database with the DATABASE_URL env var — which the Docker
    deployment does, to keep it on a mounted volume — a hardcoded DB_PATH
    would silently back up a file that isn't the live database, and restore
    would write over the wrong path. Deriving it removes that whole class of
    mistake.
    """
    prefix = "sqlite:///"
    if url.startswith(prefix):
        raw = url[len(prefix):]
        if raw:
            return Path(raw).resolve()
    # Non-SQLite backend (or malformed URL): backups are SQLite-specific and
    # will report the file as missing rather than doing something surprising.
    return fallback


# Where the SQLite file lives on disk. Only meaningful for sqlite:/// URLs.
DB_PATH = _sqlite_file_from_url(DATABASE_URL, BASE_DIR / "poster.db")

# Backups + snapshots live under <project_root>/backups/. Daily auto-backups are
# written here at midnight; admin-triggered manual snapshots also go here.
BACKUPS_DIR = Path(os.environ.get("BACKUPS_DIR", BASE_DIR / "backups")).resolve()
BACKUPS_DIR.mkdir(parents=True, exist_ok=True)
# Auto-backups older than this are pruned (manual snapshots are never pruned).
AUTO_BACKUP_RETENTION_DAYS = int(os.environ.get("AUTO_BACKUP_RETENTION_DAYS", "14"))

# ── Secrets ──────────────────────────────────────────────────────────────────
# In production set SESSION_SECRET to a long random string (e.g. `openssl rand -hex 32`).
# A randomly-generated fallback is used if missing — but it changes on every restart,
# which would log everyone out, so DO set this in production.
SESSION_SECRET = os.environ.get("SESSION_SECRET") or secrets.token_hex(32)

# Cookie name + max-age (seconds). 400 days, the longest Chrome keeps a
# cookie; main.renew_sign_in sets it again on every signed-in answer, so a
# browser used at least once in 400 days never signs out (v310, owner:
# "make it endless sign in"). It was 14 days from sign-in, never renewed.
SESSION_COOKIE_NAME = "poster_session"
SESSION_MAX_AGE = 60 * 60 * 24 * 400

# ── Palette (matches original main.py exactly) ───────────────────────────────
# Reworked 2026-09-06 for UI Revamp Part 2: deep ink with an iris-violet
# accent, from the owner's reference screenshot. ACCENT is the readable
# lavender used on text and outlines; ACCENT2 the deeper violet used on
# filled controls.
# Lifted from near-black to graphite 2026-09-06 at the owner's request:
# "dark but not too dark, easy on the eyes". Text sits at least three shades
# above its background everywhere; nothing may be black-on-black.
PALETTE = {
    "BG":      "#16171d",
    "CARD":    "#1d1f28",
    "BORDER":  "#31344a",
    "ACCENT":  "#a89bfa",
    "ACCENT2": "#7263e8",
    "TEXT":    "#e9eaf2",
    "SUBTEXT": "#a3a7bc",
    "SUCCESS": "#4fdda1",
    "SKIP":    "#f0b45e",
    "ERROR":   "#f2726d",
}

# ── Image constraints ────────────────────────────────────────────────────────
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif"}
# Where images may be downloaded from is now a PER-PROJECT dashboard
# setting, `allowed_image_hosts` (blank = any public host). It used to be
# this pair of constants plus a RESTRICT_HOSTS environment variable, which
# was never switched on, could not be seen or changed from the dashboard,
# and listed one niche's source only — so enabling it would have blocked
# every other project's saves.
# A protection that cannot be switched on is the same as no protection.
#
# Internal, private and loopback addresses are refused ALWAYS, by
# `_host_check()` in routes/worker.py. That needs no configuration because
# no legitimate image is ever served from one.

MAX_DOWNLOAD_BYTES = 25 * 1024 * 1024  # 25 MB safety cap per image
DOWNLOAD_TIMEOUT_S = 20

# Soft warning threshold per title (matches spec: "soft warning at 3, not a hard block")
SOFT_LIMIT_PER_TITLE = 3

# ── Pull-from-master defaults ────────────────────────────────────────────────
# Default size of "pull next N" batch. User can override via the input.
DEFAULT_PULL_SIZE = 50
# Hard cap on a single pull to avoid a runaway claim of the entire master.
MAX_PULL_SIZE = 500

# Default per-page size for the master sheet listing (admin + user browse views).
MASTER_PAGE_SIZE = 100
