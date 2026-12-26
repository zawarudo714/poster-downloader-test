"""
Additive schema migrations, applied automatically at startup.

════════════════════════════════════════════════════════════════════════════
WHY THIS RUNS ITSELF
════════════════════════════════════════════════════════════════════════════
`Base.metadata.create_all()` creates new TABLES but never ALTERs existing
ones, so a release that adds a column needs an explicit migration. In a Docker
deployment that creates an ordering trap with no good answer:

  * Migrate BEFORE rebuilding and you run the OLD script — the whole repo is
    baked into the image at build time, so `docker compose exec` executes
    whatever the running container was built with. New columns are silently
    skipped and it cheerfully reports "nothing to add".
  * Migrate AFTER rebuilding and the app serves 500s in the window between the
    two commands, because the new code queries columns that don't exist yet.

Either way it depends on remembering the right order, and getting it wrong
produces an Internal Server Error with no obvious cause. So the app applies its
own additive schema changes on startup, before it accepts a request. Deploying
becomes `git pull && docker compose up -d --build` with nothing to remember.

════════════════════════════════════════════════════════════════════════════
WHAT BELONGS HERE — AND WHAT DOESN'T
════════════════════════════════════════════════════════════════════════════
ONLY changes that are safe to apply unattended, to any database, in any order:

    ADD COLUMN (nullable, or with a default)
    CREATE INDEX IF NOT EXISTS

Every entry must be idempotent and fast. SQLite's ADD COLUMN doesn't rewrite
the table, so this stays quick even on the 100k-row master list.

DO NOT put data migrations here — backfills, imports, anything that rewrites
rows or could take minutes. Those belong in a script under scripts/ that a
human runs deliberately, can dry-run first, and can take a backup before.
A destructive step that runs itself on every boot is a very bad day.
"""

from __future__ import annotations

import re

from sqlalchemy import inspect, text

from .db import engine


# (table, column, DDL). Append new entries; never edit or reorder existing ones.
NEW_COLUMNS: list[tuple[str, str, str]] = [
    # ── Post-production pipeline ────────────────────────────────────────
    ("master_titles", "project_id",       "INTEGER"),
    # The skip acknowledgement pair — see the comment on the columns in
    # models.py. Additive and nullable, so existing rows simply read as
    # "not yet acknowledged", which is the truthful state for them.
    ("master_titles", "skipped_at",       "DATETIME"),
    ("master_titles", "skip_acked_at",    "DATETIME"),
    ("master_titles", "greenlit_at",      "DATETIME"),
    ("master_titles", "greenlit_by",      "VARCHAR(64)"),
    ("master_titles", "pipeline_status",  "VARCHAR(24)"),
    ("saved_posters", "pipeline_status",  "VARCHAR(24)"),
    # Which search found the picture — see the comment in models.py.
    # Nullable: rows from before this column truthfully read as "unknown".
    ("saved_posters", "image_source",     "VARCHAR(16)"),
    # Edited derivatives (2026-09-14): a Photopea edit carries a letter
    # ('b', 'c') and points at the generation it was edited from. Nullable:
    # every ordinary generation truthfully has neither.
    ("processed_images", "variant",       "VARCHAR(4)"),
    ("processed_images", "healed_from",   "INTEGER"),
    ("saved_posters", "process_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("saved_posters", "process_error",    "TEXT"),
    ("saved_posters", "claimed_at",       "DATETIME"),
    ("saved_posters", "claimed_by",       "VARCHAR(64)"),
    # ── The two names a sheet can supply that no rule can rebuild ───────
    # See MasterTitle.search_query. Nullable on purpose: a sheet that does
    # not carry them leaves every caller on its existing path.
    ("master_titles", "search_query",      "TEXT"),
    ("master_titles", "marketplace_title", "VARCHAR(512)"),
    # Queue priority (2026-09-17): higher is handed out first, ties fall back
    # to external_id. Default 0 so every existing row keeps today's order; the
    # late-added famous landmarks are set above 0 so they are worked next
    # without renumbering. See MasterTitle.queue_priority and pull_next().
    ("master_titles", "queue_priority",    "INTEGER NOT NULL DEFAULT 0"),
    # The admin's K mark on Worker Images (2026-09-18). Nullable: every
    # existing picture truthfully reads "not yet reviewed".
    ("saved_posters", "reviewed_at",       "DATETIME"),
    ("saved_posters", "review_voided_at",  "DATETIME"),
    # RETIRE TITLE (2026-09-20): pay the worker although the picture was
    # withdrawn, and remember why the title is unusable. Defaults keep
    # every existing row exactly as it was.
    ("saved_posters", "pay_despite_delete", "INTEGER NOT NULL DEFAULT 0"),
    ("saved_posters", "added_note",        "TEXT"),
    ("master_titles", "unusable_reason",    "TEXT"),
    ("master_titles", "completion_rejected_at", "DATETIME"),
    # (saved_posters.rerun_hold_at and .prompt_round_id were added here for
    # PROMPT TEST MODE in v249 and are no longer added: the mode was removed
    # in v264. Databases that already have them keep them, unread.)
    # ── Fair sharing between projects / rotation between accounts ───────
    ("projects",        "process_weight", "INTEGER NOT NULL DEFAULT 1"),
    ("upload_accounts", "rotation_order", "INTEGER NOT NULL DEFAULT 100"),
    ("upload_accounts", "rotation_size",  "INTEGER"),
    # ── Master/project split, worker scoping, provenance ────────────────
    ("projects",      "target_site",     "VARCHAR(64) NOT NULL DEFAULT 'fineartamerica'"),
    ("users",         "last_project_id", "INTEGER"),
    ("master_titles", "greenlit_source", "VARCHAR(32)"),
    ("payment_runs",  "by_project_json", "TEXT"),
    # PAY AHEAD (2026-10-12) — see the columns in models.py.
    ("payment_runs",  "is_advance",           "INTEGER NOT NULL DEFAULT 0"),
    ("payment_runs",  "advance_settled_json", "TEXT"),
    # ── Per-project vocabulary, upload rotation, workspace split ────────
    ("projects",      "upload_turn_size",  "INTEGER"),
    ("projects",      "item_noun",         "VARCHAR(32) NOT NULL DEFAULT 'poster'"),
    ("projects",      "item_noun_plural",  "VARCHAR(32) NOT NULL DEFAULT 'posters'"),
    ("saved_posters", "project_folder",    "VARCHAR(64)"),
    # ── What a project HAS, so the UI can render per project ────────────
    ("projects",      "processor",         "VARCHAR(24) NOT NULL DEFAULT 'photoshop'"),
    ("projects",      "has_year",          "INTEGER NOT NULL DEFAULT 1"),
    ("projects",      "has_content_type",  "INTEGER NOT NULL DEFAULT 1"),
    ("projects",      "has_review_gate",   "INTEGER NOT NULL DEFAULT 0"),
    ("projects",      "search_mode",       "VARCHAR(16) NOT NULL DEFAULT 'external'"),
    ("projects",      "has_source_link",   "INTEGER NOT NULL DEFAULT 0"),
    # ── AI review gate + spend metering ─────────────────────────────────
    ("ledger_entries",   "raw_type",     "VARCHAR(64)"),
    ("processed_images", "review_status", "VARCHAR(16)"),
    ("processed_images", "reviewed_at",   "DATETIME"),
    ("processed_images", "reviewed_by",   "VARCHAR(64)"),
    ("processed_images", "preview_path",  "VARCHAR(768)"),
    ("processed_images", "attempt",       "INTEGER NOT NULL DEFAULT 1"),
    ("processed_images", "master_path",      "VARCHAR(768)"),
    ("processed_images", "background_color", "VARCHAR(16)"),
    ("saved_posters",    "unusable_reason", "TEXT"),
    ("saved_posters",    "unusable_at",     "DATETIME"),
    ("saved_posters",    "unusable_by",     "VARCHAR(64)"),
    # ── Ban recovery ────────────────────────────────────────────────────
    # A banned account is not a disabled one: its listings are gone from the
    # marketplace and have to be rebuilt elsewhere. `replaced_by_id` records
    # where they went.
    ("upload_accounts",  "banned_at",       "DATETIME"),
    ("upload_accounts",  "banned_reason",   "TEXT"),
    ("upload_accounts",  "replaced_by_id",  "INTEGER"),
    # ── Earnings ────────────────────────────────────────────────────────
    ("upload_accounts",  "last_earnings_read_at", "DATETIME"),
    ("upload_accounts",  "consecutive_failures",  "INTEGER NOT NULL DEFAULT 0"),
    ("upload_accounts",  "marketplace_balance",   "VARCHAR(24)"),
    # Reading money and uploading are two capabilities of one account, so they
    # get one pause each. Sharing `paused_until` meant a bot wall during a
    # read stopped uploading too — and vice versa.
    ("upload_accounts",  "earnings_paused_until", "DATETIME"),
    ("upload_accounts",  "earnings_pause_reason", "TEXT"),
    # The TeePublic store tables kept their rows here until 2026-09-06, when
    # that mechanism moved to the owner's laptop tool. The TABLES survive on
    # existing installs (they hold the switched-off-designs record) but are
    # no longer created or migrated.
    # ── Listing reconciliation ──────────────────────────────────────────
    # The name the marketplace prints on a listing. Not the account name and
    # not derivable from the profile URL, but the public address is built
    # from it, so it has to be typed in once per account.
    ("upload_accounts",  "artist_name",      "VARCHAR(128)"),
    # What the marketplace itself said, kept APART from `status` — which is
    # what we believe. The disagreement between the two is the finding.
    ("upload_tracking",  "listing_status",     "VARCHAR(16)"),
    ("upload_tracking",  "listing_http",       "INTEGER"),
    ("upload_tracking",  "listing_checked_at", "DATETIME"),
    # The owner's own verdict on a finding, and WHICH observation it
    # answered — see the model for why those are two columns.
    ("upload_tracking",  "listing_note",       "TEXT"),
    ("upload_tracking",  "listing_ack_status", "VARCHAR(16)"),
    ("upload_tracking",  "listing_ack_at",     "DATETIME"),
    ("upload_tracking",  "listing_ack_by",     "VARCHAR(64)"),
    # Liveness for long jobs. `started_at` cannot serve: a switching stage
    # legitimately runs for an hour and was being declared dead at 45
    # minutes while it was reporting every sixteen seconds.
    ("pipeline_jobs",    "last_report_at",   "DATETIME"),
    # The marketplace's OWN count of switched-off designs, and when it was
    # read. The only figure in the system that does not come from our own
    # records, which is exactly why it can catch us being wrong.
    ("upload_accounts",  "inactive_count",      "INTEGER"),
    ("upload_accounts",  "inactive_checked_at", "DATETIME"),
    # ── The owner's signature on the finished poster (2026-09-09) ───────
    # Where this one poster's mark sits, as JSON. NULL means "use the
    # project's defaults", which is the normal state for nearly every row.
    ("processed_images", "signature_json", "TEXT"),
    ("processed_images", "signature_applied", "TEXT"),
    ("processed_images", "background_chosen", "VARCHAR(16)"),
    # How the print file was enlarged (v295, Junique "upscaled" refusals).
    # NULL truthfully reads "made before the record", i.e. an old file.
    ("processed_images", "print_treatment", "TEXT"),
    # ── Re-listing a recalled title (2026-09-14) ────────────────────────
    # How many times this poster has gone fully live. The renderer reads it
    # to mark a re-sent title ("Kyoto B", "Kyoto C") so FAA does not silently
    # renumber it. Existing rows read 0, which is the truthful count for a
    # poster uploaded at most once under its bare name. See models.py.
    ("saved_posters", "times_listed", "INTEGER NOT NULL DEFAULT 0"),
    # ── The place check (2026-09-15) ────────────────────────────────────
    # Google web detection's answer per worker image, and the owner's ack.
    # All nullable: existing rows truthfully read "never checked".
    ("saved_posters", "place_check_status",   "VARCHAR(16)"),
    ("saved_posters", "place_check_guess",    "TEXT"),
    ("saved_posters", "place_check_at",       "DATETIME"),
    ("saved_posters", "place_check_error",    "TEXT"),
    ("saved_posters", "place_check_acked_at", "DATETIME"),
    # ── Images in chat (2026-09-15) ─────────────────────────────────────
    # A chat message can carry an uploaded image (image_path) or a pasted
    # link (image_url). Nullable: every existing message is text-only.
    ("chat_messages", "image_path", "VARCHAR(512)"),
    ("chat_messages", "image_url",  "VARCHAR(1024)"),
    # ── Step 2, the flatten, and batch painting (v266) ──────────────────
    # All nullable or defaulted: every existing row is a painting (stage
    # NULL) that has never been through step 2, which is the truth.
    ("processed_images", "stage",          "INTEGER"),
    ("processed_images", "step2_from",     "INTEGER"),
    ("processed_images", "step2_attempts", "INTEGER NOT NULL DEFAULT 0"),
    ("processed_images", "step2_error",    "TEXT"),
    ("saved_posters",    "paint_requested_at", "DATETIME"),
    # SKY GRADIENT on REDO STEP 2 (v288). 0 on every existing row is the
    # truth: nothing was ever sent the sky prompt before.
    ("processed_images", "step2_sky",      "INTEGER NOT NULL DEFAULT 0"),
    # RE-UPLOAD THE DELETED LISTINGS (v289). NULL on every existing row is
    # the truth: nothing was ever sent back up this way before.
    ("upload_tracking",  "relisted_at",    "DATETIME"),
    # THE USAGE TAB (v292). NULL on every existing batch is the truth: none
    # has had its token counts copied yet, so ai_usage.sweep fills them in.
    ("ai_batches",       "usage_recorded_at", "DATETIME"),
    ("ai_batches",       "usage_note",     "VARCHAR(255)"),
    # RE-EDIT A LIVE POSTER (v306). NULL on every existing row is the truth:
    # no live poster was ever being redone this way before.
    ("saved_posters",    "reedit_at",      "DATETIME"),
    ("saved_posters",    "reedit_old_pid", "INTEGER"),
    # v308: ONE DAILY UPLOAD RUN. When this account's run window opened, and
    # when an upload last failed (a failure waits an hour before its retry).
    ("upload_accounts",  "run_opened_at",  "DATETIME"),
    ("upload_tracking",  "failed_at",      "DATETIME"),
    # QUOTE POSTERS (2026-12-07, app/quotes.py). NULL on every existing row is
    # the truth: no travel poster has a colourway, a quote number place in the
    # upload queue, or a description of its own.
    ("saved_posters",    "variant",        "VARCHAR(4)"),
    ("saved_posters",    "upload_seq",     "INTEGER"),
    ("saved_posters",    "description",    "TEXT"),
    # SALES START PER ACCOUNT (2026-12-08). NULL on every existing account is
    # the truth: each one keeps using the site-wide earnings_start_date.
    ("upload_accounts",  "sales_start_on", "DATE"),
    # LISTING CHECK FOR ONE ACCOUNT (2026-12-08). NULL = every account, which
    # is what every sweep so far was.
    ("listing_sweeps",   "account_id",     "INTEGER"),
    # UPLOADS SPREAD OVER THE RUN (2026-12-26). NULL on every existing row is
    # the truth: nothing was waiting and no try was in hand.
    ("upload_accounts",  "upload_next_at", "DATETIME"),
    ("upload_tracking",  "attempt_started_at", "DATETIME"),
]

# ════════════════════════════════════════════════════════════════════════════
#  COLUMNS THAT MUST BECOME NULLABLE
# ════════════════════════════════════════════════════════════════════════════
# SQLite cannot ALTER a column's nullability. The table has to be rebuilt,
# which is a real migration rather than an additive one — so it is listed
# separately and run only when the current schema actually says NOT NULL.
#
# upload_accounts.project_id: an account may now belong to no project. The
# TeePublic accounts earn passively with nothing uploaded to them, and an
# account added from the Earnings tab has no project until you attach one.
RELAX_NOT_NULL: list[tuple[str, str]] = [
    ("upload_accounts", "project_id"),
    # `year` was NOT NULL with a client-side default of "N/A" until v174.
    # The model is nullable now, but `create_all` never ALTERs a table that
    # already exists, so every install built before v174 still has the old
    # NOT NULL column. The re-import writes `year=None` for a travel place,
    # which that column rejects — so the whole reset-and-reimport in ROADMAP
    # stage 6 would have died with "NOT NULL constraint failed". Relaxing it
    # here is what makes v174's model change real on an existing box.
    ("master_titles", "year"),
]

NEW_INDEXES: list[tuple[str, str, str]] = [
    ("ix_master_titles_project_id",      "master_titles", "project_id"),
    ("ix_master_titles_greenlit_at",     "master_titles", "greenlit_at"),
    ("ix_master_titles_pipeline_status", "master_titles", "pipeline_status"),
    ("ix_saved_posters_pipeline_status", "saved_posters", "pipeline_status"),
    ("ix_poster_pipeline",               "saved_posters", "pipeline_status, deleted_at"),
    ("ix_upload_rotation",               "upload_accounts", "last_run_at, rotation_order"),
    ("ix_master_greenlit_source",        "master_titles", "greenlit_source"),
    ("ix_poster_project_folder",         "saved_posters", "project_folder"),
    # The model declares index=True on upload_seq; create_all only makes it
    # on a fresh database, so an existing one gets it here (quotes, 2026-12-07).
    ("ix_saved_posters_upload_seq",      "saved_posters", "upload_seq"),
    ("ix_processed_review",              "processed_images", "review_status"),
    # The master dashboard groups every title by (project_id, status) on
    # each load. `ix_master_titles_project_id` covers only the first column,
    # so SQLite scanned that index and then built a TEMP B-TREE to do the
    # grouping — a scratch sort structure thrown away every time.
    #
    # MEASURED 2026-08-27 on 201,133 rows: 0.16s before, and the plan says
    # "SCAN master_titles USING INDEX ix_master_titles_project_id" plus
    # "USE TEMP B-TREE FOR GROUP BY". With both columns covered the grouping
    # is read straight off the index.
    #
    # Worth stating plainly: this is NOT why the site felt slow. That was
    # the network link, measured the same day at 12 KB/s to the owner while
    # the server itself pulled at 130 MB/s. A sixth of a second cannot be
    # felt. This is a tidy-up that was hiding behind a wrong diagnosis, and
    # it matters more as the table grows — celebrity portraits are coming.
    ("ix_master_project_status",         "master_titles", "project_id, status"),
    # Step 2 asks "which current paintings wait for step 2" on every pass.
    ("ix_processed_review_current",      "processed_images", "review_status, is_current"),
]


def _create_table_sql(conn, table: str) -> str:
    """The CREATE TABLE statement SQLite is currently using for this table."""
    row = conn.execute(text(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name=:t"
    ), {"t": table}).first()
    if not row or not row[0]:
        raise RuntimeError(f"Could not read the schema for {table}")
    return row[0]


def migrate_schema(*, dry_run: bool = False) -> dict:
    """
    Add any missing columns and indexes. Safe to call repeatedly.

    Existing columns are detected and skipped, so this is a no-op on an
    up-to-date database — which is the normal case on every restart.
    """
    inspector = inspect(engine)
    existing_tables = set(inspector.get_table_names())

    added: list[str] = []
    skipped: list[str] = []

    with engine.begin() as conn:
        for table, column, ddl in NEW_COLUMNS:
            if table not in existing_tables:
                # Table doesn't exist yet — create_all() will build it with
                # this column already present, so there's nothing to add.
                skipped.append(f"{table}.{column} (table not created yet)")
                continue

            columns = {c["name"] for c in inspector.get_columns(table)}
            if column in columns:
                skipped.append(f"{table}.{column}")
                continue

            if dry_run:
                added.append(f"{table}.{column} (would add)")
                continue

            conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
            added.append(f"{table}.{column}")

        # ── Relax NOT NULL where the model now allows NULL ──────────────
        # SQLite has no ALTER COLUMN, so this rebuilds the table: create a
        # copy with the corrected definition, move the rows, swap it in.
        # Guarded by an actual check of the current schema, so it runs once
        # and is a no-op every time afterwards.
        for table, column in RELAX_NOT_NULL:
            if table not in existing_tables:
                continue
            cols = {c["name"]: c for c in inspector.get_columns(table)}
            if column not in cols or cols[column]["nullable"]:
                skipped.append(f"{table}.{column} (already nullable)")
                continue
            if dry_run:
                added.append(f"{table}.{column} (would become nullable)")
                continue

            # PRAGMA writable_schema is the surgical option, but editing the
            # schema text by hand is exactly the kind of clever that breaks
            # quietly. Rebuilding is slower and obviously correct.
            #
            # The column's TYPE is whatever SQLAlchemy emitted — INTEGER for
            # `project_id`, VARCHAR(16) for `year`, and anything for the next
            # one. The first version of this only knew how to strip NOT NULL
            # from an INTEGER column, so adding `year` (a VARCHAR) to the list
            # above would have rebuilt the table into an IDENTICAL still-NOT-
            # NULL copy AND reported "(now nullable)" falsely, every boot. So
            # match the column's own type token, whatever it is, and strip the
            # NOT NULL that follows it.
            names = ", ".join(f'"{c}"' for c in cols)
            source_ddl = _create_table_sql(conn, table)
            pattern = re.compile(
                r'("?' + re.escape(column) + r'"?\s+[A-Za-z0-9_()]+)\s+NOT NULL'
            )
            relaxed = pattern.sub(r"\1", source_ddl, count=1)
            if relaxed == source_ddl:
                # Nothing changed — the column has a shape this cannot relax
                # (for example a DEFAULT clause sitting between type and NOT
                # NULL). Fail loudly rather than rebuild an identical table
                # for ever and lie that it became nullable.
                raise RuntimeError(
                    f"cannot relax NOT NULL on {table}.{column}: its column "
                    f"definition does not match the expected "
                    f"'<name> <type> NOT NULL' shape. Widen the pattern in "
                    f"migrate_schema before shipping this."
                )
            ddl = relaxed.replace(table, f"{table}__new", 1)

            conn.execute(text("PRAGMA foreign_keys=OFF"))
            conn.execute(text(ddl))
            conn.execute(text(
                f'INSERT INTO {table}__new ({names}) SELECT {names} FROM {table}'))
            conn.execute(text(f"DROP TABLE {table}"))
            conn.execute(text(f"ALTER TABLE {table}__new RENAME TO {table}"))
            conn.execute(text("PRAGMA foreign_keys=ON"))
            added.append(f"{table}.{column} (now nullable)")

        if not dry_run:
            for name, table, columns in NEW_INDEXES:
                if table not in existing_tables:
                    continue
                try:
                    conn.execute(text(
                        f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})"
                    ))
                except Exception:
                    # An index is an optimisation, never a correctness
                    # requirement. Never fail a boot over one.
                    pass

    return {"added": added, "skipped": skipped}
