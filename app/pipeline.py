"""
Post-production pipeline core.

This module is the single place that knows how the automated
Photoshop → marketplace-upload pipeline behaves. The FastAPI routes are thin
wrappers over the functions here; the remote worker node never contains
policy, only execution.

════════════════════════════════════════════════════════════════════════════
DESIGN CONTRACT — please keep these properties when extending
════════════════════════════════════════════════════════════════════════════

1.  NO HARDCODED BEHAVIOUR.
    Every string the pipeline needs at runtime — the Photoshop JSX source,
    every CSS selector, the title format, the keyword list, timings, the
    schedule, the storage layout — is a setting resolved through
    `get_setting()`. Defaults live in DEFAULTS below and are the *only*
    place a literal belongs. The dashboard edits settings; the worker node
    fetches them per run. Adding a knob = adding a DEFAULTS entry.

2.  SETTINGS RESOLVE PROJECT-FIRST, THEN GLOBAL.
        pipeline.<project_slug>.<key>   ← per-niche override
        pipeline.<key>                  ← shared default
        DEFAULTS[<key>]                 ← code default
    So the celebrity niche can have its own JSX and keyword list without
    duplicating anything else, and a brand-new project inherits sane values.

3.  STAGES ARE INDEPENDENT AND RESUMABLE.
    Per-image state lives on SavedPoster.pipeline_status; per-account upload
    state on UploadTracking.status. Work is *claimed* (claimed_at/claimed_by)
    before being done and released on completion, so a node dying mid-batch
    only strands its own claims, which `reap_stale_claims()` recovers. No
    stage ever needs another stage to be re-run.

4.  TITLE FORMAT / KEYWORDS ARE TEMPLATES, NOT CODE.
    See `render_remote_title()` / `render_keywords()`. Both take the same
    variable bag, so a new marketplace or niche is a template edit in the
    dashboard, not a code change.

5.  MULTI-TARGET READY. `target_site` is carried on accounts and tracking
    rows. Adding TeePublic = new settings block under
    `pipeline.<project>.targets.teepublic.*` + a worker-side module. Nothing
    in this file assumes FineArtAmerica.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import string
import unicodedata
from datetime import date, datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import and_, case, func, or_, true as sa_true
from sqlalchemy.orm import Session

from .models import (
    AccountProject, AppSetting, MasterTitle, PipelineJob, ProcessedImage,
    Project, SavedPoster, UploadAccount, UploadTracking, WorkerNode,
)
from .timeutil import local_today, to_local, utc_start_of_local_day


# ═════════════════════════════════════════════════════════════════════════
#  SETTINGS
# ═════════════════════════════════════════════════════════════════════════

SETTINGS_ROOT = "pipeline"

# The Photoshop JSX that runs on the worker node. This is the DEFAULT only —
# the live copy is editable from the dashboard (Pipeline → Processing) and
# stored in app_settings, so tweaking the effect never needs a deploy.
#
# Contract with the worker: the node writes the source image path into
# INPUT_FILE and the desired output path into OUTPUT_FILE by prepending two
# `var` lines, then runs Photoshop with this file. Everything else — sizes,
# quality, the FX plugin path — comes from placeholders substituted by
# `render_process_script()` so they stay dashboard-editable too.
DEFAULT_PROCESS_SCRIPT = r"""#target photoshop
// Single-image processor. The worker node prepends:
//     var INPUT_FILE  = "...";
//     var OUTPUT_FILE = "...";
// and then runs this file. Keep it single-image and idempotent — batching,
// retries and folder walking are the pipeline's job, not Photoshop's.

function run() {
    var srcFile = new File(INPUT_FILE);
    if (!srcFile.exists) throw new Error("Input file missing: " + INPUT_FILE);

    var originalRulerUnits = app.preferences.rulerUnits;
    var originalDialogMode = app.displayDialogs;
    app.preferences.rulerUnits = Units.PIXELS;
    // Suppress the "damaged Photoshop data" and similar warnings so an
    // unattended run never blocks on a modal.
    app.displayDialogs = DialogModes.NO;

    try {
        var doc = app.open(srcFile);

        // ── 1. Normalise to the working width, sharpening as appropriate ──
        var workWidth = {{WORK_WIDTH}};
        if (doc.width.value < workWidth) {
            doc.resizeImage(UnitValue(workWidth, "px"), null, null,
                            ResampleMethod.PRESERVEDETAILS);
            applySmartSharpen({{SHARPEN_AMOUNT}}, {{SHARPEN_RADIUS}}, {{SHARPEN_NOISE}});
        } else if (doc.width.value > workWidth) {
            doc.resizeImage(UnitValue(workWidth, "px"), null, null,
                            ResampleMethod.BICUBICSHARPER);
        }

        // ── 2. Apply the painterly effect plugin ──
        var fxFile = new File("{{FX_SCRIPT_PATH}}");
        if (!fxFile.exists) throw new Error("FX script missing: " + fxFile.fsName);
        $.evalFile(fxFile);

        // The plugin may switch the active document and leave helpers open.
        doc = app.activeDocument;
        closeExtraDocuments(doc);
        doc.flatten();

        // ── 3. Upscale to final delivery width and save ──
        doc.resizeImage(UnitValue({{OUTPUT_WIDTH}}, "px"), null, null,
                        ResampleMethod.BICUBICSMOOTHER);

        var opts = new JPEGSaveOptions();
        opts.quality = {{JPEG_QUALITY}};
        var outFile = new File(OUTPUT_FILE);
        doc.saveAs(outFile, opts, true, Extension.LOWERCASE);

        // Verify the save actually landed.
        //
        // app.displayDialogs = DialogModes.NO suppresses Photoshop's error
        // dialogs, and saveAs to an unreachable path can then fail SILENTLY —
        // the script carries on and reports success for a file that was never
        // written. The usual cause is the storage drive not being visible to
        // THIS Photoshop process (Windows maps drives per elevation context,
        // so a drive mapped in an admin console is invisible to a normal one).
        outFile = new File(OUTPUT_FILE);
        if (!outFile.exists) {
            throw new Error(
                "saveAs reported no error but produced no file at " + OUTPUT_FILE +
                ". The drive is most likely not mapped or not writable for the " +
                "user running Photoshop."
            );
        }

        var w = doc.width.value, h = doc.height.value;
        doc.close(SaveOptions.DONOTSAVECHANGES);

        // Release undo history, clipboard and cached tiles.
        //
        // Photoshop stays open across the whole batch, so without this it
        // accumulates state image after image — measurably slower each time,
        // and eventually unstable. Cheap to do, and the difference over a
        // hundred-image run is large.
        try { app.purge(PurgeTarget.ALLCACHES); } catch (e) {}

        writeResult({ ok: true, width: w, height: h });
    } catch (e) {
        writeResult({ ok: false, error: String(e) });
        throw e;
    } finally {
        app.preferences.rulerUnits = originalRulerUnits;
        app.displayDialogs = originalDialogMode;
    }
}

// Photoshop can't talk to the pipeline directly, so it drops a small JSON file
// that the worker node polls for. THIS IS THE COMPLETION SIGNAL — the node
// does not wait for Photoshop to exit (it never does), it waits for this file.
// Always write it, on both the success and failure paths, or the node will
// consider the run hung and kill Photoshop.
//
// RESULT_FILE is a local path supplied by the node. The fallback keeps older
// saved scripts working; it writes beside the output instead, which is on the
// network share and therefore slower to appear.
function writeResult(obj) {
    try {
        var target = (typeof RESULT_FILE !== "undefined" && RESULT_FILE)
                     ? RESULT_FILE
                     : (OUTPUT_FILE + ".result.json");
        var f = new File(target);
        f.open("w"); f.write(toJSON(obj)); f.close();
    } catch (e) {}
}

function toJSON(o) {
    var parts = [];
    for (var k in o) {
        var v = o[k];
        parts.push('"' + k + '":' + (typeof v === "number" ? v
                  : typeof v === "boolean" ? (v ? "true" : "false")
                  : '"' + String(v).replace(/"/g, '\\"') + '"'));
    }
    return "{" + parts.join(",") + "}";
}

function closeExtraDocuments(keepDoc) {
    for (var i = app.documents.length - 1; i >= 0; i--) {
        var d = app.documents[i];
        if (d !== keepDoc) {
            try { d.close(SaveOptions.DONOTSAVECHANGES); } catch (e) {}
        }
    }
}

function applySmartSharpen(amount, radius, noise) {
    try {
        var desc = new ActionDescriptor();
        desc.putEnumerated(stringIDToTypeID("presetKind"),
                           stringIDToTypeID("presetKindType"),
                           stringIDToTypeID("presetKindCustom"));
        desc.putUnitDouble(charIDToTypeID("Amnt"), charIDToTypeID("#Prc"), amount);
        desc.putUnitDouble(charIDToTypeID("Rds "), charIDToTypeID("#Pxl"), radius);
        desc.putUnitDouble(stringIDToTypeID("noiseReduction"), charIDToTypeID("#Prc"), noise);
        desc.putEnumerated(charIDToTypeID("blur"), stringIDToTypeID("blurType"),
                           stringIDToTypeID("lensBlur"));
        executeAction(stringIDToTypeID("smartSharpen"), desc, DialogModes.NO);
    } catch (e) {
        app.activeDocument.activeLayer.applyUnSharpMask(amount, radius, 0);
    }
}

run();
"""


# Marketplace DOM map. These are the strings that break when a site
# redesigns its upload form — which is exactly why they are settings and not
# code. Edit in the dashboard (Pipeline → Upload Settings → Selectors), hit
# Test Upload on one image, done.


DEFAULT_FAA_SELECTORS = {
    # FineArtAmerica has never objected to headless, so it stays: no window,
    # less memory, nothing on screen if you happen to be on that desktop.
    "headless":             "1",
    "login_url":            "https://fineartamerica.com/loginchoosetype.php",
    "artist_login_link":    "css:a.buttonlogin[href='/artists/index.php']",
    "username_field":       "name:username",
    "password_field":       "name:password",
    "login_submit":         "css:a.button[href='javascript: document.loginartist.submit();']",
    # Fallback landing page when an account has no profile_url set. Session
    # reuse is detected by the absence of the username field, not by a marker
    # element — that proved more reliable across the site's interstitials.
    "control_panel_url":    "https://fineartamerica.com/controlpanel/activity.html",
    "popup_close":          "css:div.popupContent a.popupClose, div.popupContent a.close",
    # BLANK BY DESIGN — do not put a URL here without good reason.
    #
    # The upload form's address carries a per-session id:
    #   …/controlpanel/updateartwork.html?newartwork=true&sessionid=a4bca890…
    # so it cannot be hardcoded. When this is blank the node loads the profile
    # page, reads the address out of the Upload Image link, and navigates to
    # it — which picks up the current session id automatically.
    #
    # Set it only as an emergency override if that flow ever breaks.
    "upload_url":           "",
    # The link whose address is read (and clicked, if it turns out to be a
    # script link rather than a real one).
    "upload_button":        "css:a.buttonEditProfile[href*='updateartwork.html?newartwork=true']",
    "file_input":           "css:input.uploadImageInput[type='file']",
    "upload_confirm":       "css:a.button[href*='uploadArtwork']",
    "title_field":          "name:artworkname",
    "keywords_field":       "name:artworkkeywords",
    "description_field":    "name:artworkdescription",
    # TWO candidates, tried together (the node polls every "||" alternative
    # until one exists — v158). The first is the old form's submit; the
    # second is MEASURED 2026-09-06 from the owner's saved copy of the NEW
    # updateartwork2026.html, where the submit is an anchor
    # <a class="buttonSubmit" href="javascript: submitartworkform('…')">
    # and no submittopdiv exists. Every other field name on the 2026 form
    # is identical to the old one — checked against the same page dump.
    "submit_button":        ("xpath://div[contains(@id, 'submittopdiv')]//a"
                             " || css:a.buttonSubmit"),
    # If the URL still matches this after submitting, the submit silently failed.
    "still_on_form_marker": "updateartwork",
}


# Selenium waits, previously the Tkinter "Settings" tab. Per-account
# overrides live in UploadAccount.timing_json.
DEFAULT_TIMINGS = {
    # How long to let a self-clearing security check finish before calling it
    # a wall. Cloudflare's managed challenge takes a few seconds; failing at
    # three meant never getting past a site that would have let us in.
    "bot_wall_wait_s":  30,
    "login_wait":       2.0,
    "page_load_wait":   2.0,
    "upload_wait":      5.0,
    "form_input_delay": 0.2,
    "submit_wait":      2.5,
    # 60 rather than 30 — the owner's running value, adopted as the default
    # 2026-09-11 with the rest of his dashboard settings. FAA's slower form
    # variants were timing out at 30.
    "element_timeout":  60.0,
    "popup_delay":      2.0,
    # Pause between consecutive images in a batch. Sequential uploading is
    # what fixed the old 20-30% failure rate. 0.5 is the owner's running
    # value (2026-09-11); the sequential single tab is the protection, and
    # a longer gap on top proved unnecessary.
    "between_images":   0.5,
}


DEFAULTS: dict[str, Any] = {
    # ── Greenlight policy ────────────────────────────────────────────────
    # 'manual'  — only the Pipeline tab's Greenlight button promotes work
    # 'payment' — marking a PaymentRun paid greenlights that date range
    # 'both'    — payment auto-greenlights, and manual still available
    "greenlight_mode": "both",
    # Minutes a K mark must stand before its picture goes to painting
    # (owner, 2026-10-26: "default is 5 mins"). Un-pressing K inside this
    # time costs nothing. Only worker pictures wait; his own picks go at once.
    "keep_wait_min": 5,

    # ── Photoshop stage ──────────────────────────────────────────────────
    "process_script":     DEFAULT_PROCESS_SCRIPT,
    "fx_script_path":     "C:/Program Files/Adobe/Adobe Photoshop 2023/Real Paint FX/Scripts (actions)/Real-Paint-FX.jsx",
    "work_width":         2000,
    "output_width":       4000,
    "jpeg_quality":       10,
    "sharpen_amount":     150,
    "sharpen_radius":     1.0,
    "sharpen_noise":      10,
    "output_suffix":      "_Painted",
    "photoshop_exe":      "C:/Program Files/Adobe/Adobe Photoshop 2023/Photoshop.exe",
    # Seconds before a single-image Photoshop run is considered hung.
    "process_timeout_s":  600,
    # How long to wait for a cold Photoshop to become ready before
    # dispatching the first script. Only paid once per batch.
    "photoshop_warmup_s": 60,
    # Restart Photoshop every N images. It stays open between images for
    # speed, but degrades over a long unattended run — memory creeps up and
    # throughput drops even with a purge after each image. A periodic clean
    # restart costs ~30s and prevents a slow slide into timeouts.
    # 0 disables it entirely.
    "photoshop_restart_every": 25,
    "process_batch_size": 20,
    "process_max_attempts": 3,

    # ── Storage ──────────────────────────────────────────────────────────
    # Root on the worker node where processed output is written. Kept as a
    # setting so remounting the Storage Box elsewhere is a dashboard edit.
    "storage_root":       "S:",
    # Layout template for the archive, relative to storage_root.
    #
    # The {site}/{project} prefix is what keeps ten pipelines from colliding
    # in one flat tree — and, more importantly, what makes recovery from a
    # marketplace ban a copy of one folder rather than a query. Read it as:
    #
    #     S:/Fineartamerica/MovieSeries/processed/2026-05-24/50. Pulp Fiction (1994)/50_1_Painted.jpg
    #
    # {site} is the project's target marketplace, {project} its name. Both are
    # slugified for the filesystem — see `_path_token()`.
    "storage_layout":     "{site}/{project}/processed/{date}/{title_folder}/{filename}",

    # ── Upload stage ─────────────────────────────────────────────────────
    "upload_batch_size":  40,
    "upload_max_attempts": 3,
    # Sequential single-tab uploading. The legacy tool opened N tabs at once
    # and lost 20-30% of a 35-image batch to stale tabs, memory pressure and
    # session timeouts. Do not reintroduce parallel tabs without a very good
    # reason — unattended reliability beats throughput here.
    "upload_sequential":  True,
    "selectors":          DEFAULT_FAA_SELECTORS,
    # Chosen by the account's marketplace, not by its project — an account
    # may serve no project at all, and the sign-in form belongs to the SITE.
    "timings":            DEFAULT_TIMINGS,

    # Title submitted to the marketplace. Variables: {title} {year}
    # {letter} {index} {content_type} {external_id}
    #
    # NICHE-NEUTRAL ON PURPOSE. This used to be "{title} - {year} {letter}",
    # which is only correct for a project whose sheet HAS a year — and
    # `has_year` exists precisely because most do not. A project declaring
    # has_year = 0 that inherited this default listed every item with an
    # empty gap where the year should be. A global default is what the NEXT
    # project gets before anyone has configured it, so it must be the thing
    # that is true of every project, not of the first one.
    "title_template":     "{title} {letter}",
    # Appended to the auto-derived keywords. Leading comma intentional.
    # Deliberately EMPTY at global level: keywords are the most niche-specific
    # value there is, and a wrong one is published on a real marketplace under
    # the owner's name. Blank produces no tags; a stale niche's tags would
    # produce confident, wrong ones.
    "keywords_static":    "",
    # Where the listing description comes from: 'master' uses
    # MasterTitle.description, 'template' renders description_template,
    # 'poster' sends the poster's own SavedPoster.description (quote posters:
    # the engine writes one per colourway).
    "description_source": "master",
    "description_template": "{description}",
    # QUOTE POSTERS' RELEASE GUARD (owner asked 2026-12-07; quote_engine/
    # DECISIONS.md "Upload"). A quote's two posters (W and B) are released
    # to the uploader only as a whole pair, and a project's uploads start
    # only when at least this many whole quotes are waiting, so the W/B
    # colour pattern on the shop never breaks. 1 turns the minimum off.
    # Only posters that have a colourway (SavedPoster.variant) are touched,
    # so a project without pairs is never held (claim_upload_batch).
    "quotes_min_release": 5,
    # The shop's brand name for the quote posters' fixed brand paragraph
    # (engine HANDOFF.md, 2026-12-08: description + blank line + the engine's
    # brand_line with {brand} replaced). Empty = the description alone.
    "quotes_brand": "",

    # ── Scheduling ───────────────────────────────────────────────────────
    # 'continuous' — the node processes/uploads whenever there is work
    # 'daily'      — only start a run after daily_start_hour (node local time)
    "schedule_mode":      "continuous",
    "daily_start_hour":   6,

    # ── Stopping the pipeline on purpose ─────────────────────────────────
    # 'run'   — normal
    # 'drain' — hand out NO new work, but let whatever is already claimed
    #           finish and report back. This is what you want before a
    #           reboot, a deploy or a settings change: the queue empties
    #           itself and nothing is left half-done.
    # 'halt'  — hand out nothing. Same as drain from the dispatcher's point
    #           of view; kept as a distinct word because "I am stopping for
    #           five minutes" and "I am stopping until further notice" are
    #           different intentions and the dashboard says which.
    #
    # There is deliberately no mode that kills work in flight. Both stages
    # cost real money or real minutes per item, and abandoning an image
    # mid-generation would pay for something nobody receives. Stopping the
    # INTAKE and waiting is always the cheaper stop.
    "run_mode":           "run",
    # Why it was stopped, shown wherever the paused state is displayed.
    "run_mode_reason":    "",
    # How long a claim may sit untouched before reap_stale_claims() frees it.
    "claim_timeout_min":  45,
    # ── Per-project behaviour that used to be hardcoded ──────────────────
    # Everything below was a constant in config.py or a literal in a route
    # until MUSIK made a second niche real. They live here so a THIRD project
    # needs one registry entry plus overrides — never another rewrite.
    #
    # THE RULE: if a screen shows a value that could differ between niches, it
    # must resolve through get_setting(project=...). A literal in a template
    # or a constant in config.py is a defect.

    # Worker pay, per item saved. Overridable per project: MUSIK may be worth
    # more or less per image than a movie poster.
    "pay_rate_kes":       "5",
    # Soft warning when a worker saves more than this for one title. Falls
    # back to the project's images_per_title when that is set.
    "soft_limit_per_title": 3,
    # Where the worker is sent to find source images. `{query}` and
    # `{content_type}` are substituted. Empty means the project searches
    # IN-PAGE instead of linking out.
    #
    # Blank is the right global default now that no project links out. A
    # leftover URL here is worse than none: a new project inherits it and
    # grows an "Open <somewhere>" button pointing at a site it has never
    # heard of — the exact defect that once put a live film-database link
    # on a project about places.
    "source_search_url":  "",
    # Below this width the admin gallery outlines an image in red, because a
    # print source under 800px prints badly. A project whose images are
    # REDRAWN and then upscaled sets this to 0 — otherwise the warning fires
    # on every single image and stops meaning anything.
    "review_min_width_px": 800,
    # THE THUMBNAIL GUARD, AND IT ASKS ABOUT THE PICTURE, NOT THE ADDRESS.
    #
    # A saved image is questioned only when it measures under this on BOTH
    # width and height, which is what a thumbnail looks like. A tall narrow
    # THE HARD SIZE FLOOR. A picture is REFUSED — on every door, with no
    # "save anyway" — when it is under this on ANY side. So a saved image is
    # at least this many pixels on both width and height (owner, 2026-09-15).
    #
    # This is stricter than the rule before it, which only refused a picture
    # small on BOTH sides (a thumbnail) and let a tall banner or wide
    # panorama through. The owner chose the strict floor knowing it turns
    # away the occasional genuine wide vista. Set to 0 to switch it off.
    #
    # (The even older test asked whether the address was on one image host
    # and called everything else low quality; travel workers paste Google
    # addresses, so it fired on every save until they stopped reading it.)
    "min_image_px": 350,

    # What happens when a worker saves the EXACT picture file that is already
    # saved under a different title in this project (compared by its bytes,
    # every worker, every day). 'warn' asks and lets them save anyway;
    # 'block' refuses with no way round; 'off' never asks. Warn by default,
    # because the only older guard compared ADDRESSES on the same day only,
    # so the duplicates found on 2026-09-27 most likely never saw a warning.
    "same_picture_mode": "warn",

    # ── Brave image search ───────────────────────────────────────────────
    # Two keys. Searches use the free key; the paid one is the FALLBACK for
    # when the free key is inside its one-per-second window or has spent its
    # monthly two thousand. It is not optional garnish — without it a busy
    # moment shows the worker a rate-limit error instead of pictures.
    #
    # ── THREE PLACEHOLDERS ───────────────────────────────────────────────
    #
    #   {title}  the sheet's own search_query, which already carries the
    #            country: "Chicago Illinois USA"
    #   {kind}   the sheet's description — city, island, mountain, beach
    #   {artist} a legacy spelling of {title}, still accepted
    #
    # {kind} exists because Brave answers a bare place name very differently
    # from a place name with its type on the end. Whether that helps is not
    # something anybody can reason out in advance, so it is a PLACEHOLDER
    # rather than something glued on automatically — the owner can put it in,
    # take it out and compare, which a rule baked into the code would take
    # away from him.
    "brave_api_key_free": "",
    "brave_api_key_paid": "",
    "brave_query_normal": "{title} {kind}",
    # Kinds whose {kind} word is LEFT OUT of every built search — the SEARCH
    # button, the extra phrasings and the GOOGLE button alike, because they
    # all render their words through build_queries(). Comma-separated,
    # compared case-blind against the sheet's description column.
    # Why it exists: "Mallorca Spain island" steers the search toward
    # anonymous landmass-from-the-air shots — the word describes geography,
    # not the place — while "Fribourg castle" genuinely needs its word
    # (owner's ask, 2026-09-20). Empty means every kind keeps its word.
    "search_kind_omit": "island",
    # ── EXTRA PHRASINGS THE WORKER CAN TRY, ONE PER LINE ─────────────────
    #
    # Each line becomes ONE MORE BUTTON on the worker screen, in this order.
    # A line is a whole sentence with the place dropped into it, so the words
    # can go before it, after it, or both:
    #
    #     places to visit in {title}
    #     {title} skyline
    #     aerial view of {title}
    #
    # Blank is the normal state and adds no buttons at all, so a project that
    # never wanted this looks exactly as it did before.
    #
    # WHY THESE EXIST AT ALL. Brave is a much smaller search engine than
    # Google, and the same place answers very differently to different
    # phrasing. Which words work is not something anybody can reason out in
    # advance — it has to be tried on real places. Putting the phrasings in a
    # settings box means the owner runs that experiment himself, in a
    # browser, without waiting for a deploy.
    #
    # EVERY LINE MUST CONTAIN {title}. set_setting() refuses one that does
    # not, and the reason is worth stating: a phrasing with no placeholder
    # searches the SAME literal words for every place in the catalogue. It
    # does not fail. It returns a full grid of plausible photographs of
    # somewhere else, for every title, while the screen looks completely
    # normal — and it charges for each one.
    "brave_search_phrasings": "",

    # ── THE GOOGLE FALLBACK ──────────────────────────────────────────────
    #
    # Brave's picture catalogue is thinner than Google's — MEASURED by the
    # owner 2026-09-06, by using both. When the grid inside the site offers
    # nothing usable, the worker opens Google Images in another tab, copies
    # an image address and pastes it back.
    #
    # ONE QUERY, NOT A LIST. The phrasing buttons exist so the owner can
    # compare wordings against Brave. Google is the backstop you reach for
    # when Brave has already failed, and a row of buttons there would be a
    # second thing to fiddle with at exactly the wrong moment.
    #
    # Same placeholders as the Brave query.
    "google_query": "{title} {kind}",
    # Extra words the PHONE ADD-ON turns into one-tap refine buttons on
    # Google, one per line. Each button re-runs the Google search with that
    # word added — for example "aerial" or "at night". Deliberately separate
    # from `brave_search_phrasings`: that drives the in-page Brave buttons and
    # its own default is "view", and the owner did not want the two tangled
    # (2026-09-11). Plain words, NOT a template, so no {title} is required.
    "google_refine_terms": "aerial\nlandscape\nphotography",
    # QUICK NOTE buttons in the zoom's title bar on Worker Images and
    # Changes Requested (owner, 2026-10-09). One note per line; each line is
    # a button that types itself into the zoom's comment box, so a common
    # reason for a flag is one click instead of typing it out every time.
    "flag_quick_notes": "generic\ncamera angle",
    "brave_min_dimension": 300,
    # ── WORDS THAT MEAN "THIS IS NOT A PHOTOGRAPH OF THE PLACE" ──────────
    #
    # MEASURED 2026-09-10 by the owner: Brave's image search IGNORES the
    # minus operator. He searched `caspian sea -map` and got a screen of
    # nothing but maps. So the exclusion has to be ours, applied to what
    # comes back — which costs nothing, because every result already
    # carries its own title and we were throwing that away.
    #
    # A SETTING RATHER THAN A CONSTANT, because the junk differs by niche:
    # a project about book covers would want "map" kept and "cover" gone.
    # Comma-separated. A word matches as a WHOLE word, so "mapping" is not
    # a map and "Flagstaff" is not a flag.
    #
    # NO BACKFILL, by the owner's decision the same day: "however many get
    # dropped then it is what it is. If the results are too small and the
    # worker doesnt see a repeating pattern of location, then they have the
    # Google image option, which is there for cases like this." Asking Brave
    # again to top the pool back up would have roughly tripled the search
    # bill across 88,112 titles to show pictures nobody looks at.
    "brave_exclude_words": "map, maps, flag, flags, clipart, vector, icon, "
                           "logo, stock photo, infographic, diagram, chart",
    "brave_results_per_query": 90,
    # `brave_daily_query_cap` lived here until v172 and was NEVER READ BY
    # ANYTHING. It had a box on the Settings page describing itself as a
    # safety net against a looping bug, and no code anywhere consulted it —
    # so a loop would have spent the Brave quota unchecked while the screen
    # said it was protected. Removed rather than wired up, because the owner
    # was removing the spend feature it belonged to. If a real guard against
    # a search loop is ever wanted, build it deliberately and TEST that it
    # fires; that is the whole lesson of a defence that never fired.

    # ── OpenAI image generation ──────────────────────────────────────────
    "openai_api_key":     "",
    "openai_model":       "gpt-image-2",
    # 1024x1536 is the owner's production choice (2026-09-11): portrait,
    # matching the poster shape, rather than letting the model pick.
    "openai_size":        "1024x1536",
    "openai_quality":     "low",
    # MEASURED 2026-09-05, and it is the owner's whole look: asking for a
    # transparent background changes HOW gpt-image-2 renders. The see-through
    # result is flattened onto gpt_background_color afterwards. "auto" means
    # the parameter is omitted — which is NOT the same as the playground's
    # transparent, the exact omitted-parameter trap the moderation note in
    # this file already describes.
    "openai_background":  "transparent",
    # THE PROMPT IS PER-PROJECT AND THE OWNER WRITES IT. What is here is the
    # niche-neutral skeleton — style transfer from the reference image, and
    # the aspect-ratio instruction, which are true of any generation project.
    #
    # The previous default carried "zoom in to the upper body areas", which
    # is correct for portraits and actively wrong for a landscape. That is
    # the shape of default worth avoiding: it does not fail, it quietly
    # produces the wrong picture and charges for it.
    "openai_prompt": (
        "Transform the style of the second image to style of the first image. "
        "Favor a clean, minimal treatment with broad shapes and restrained "
        "detail. Use second image color scheme.\n"
        "Ratio should either be 1:1, 2:3, 3:2 or 16:9 depending on second "
        "image overall structure and which it would look best in."
    ),
    # Style reference, uploaded from the dashboard. Stored relative to the
    # workspace. Changing it does NOT retroactively affect already-processed
    # images — each ProcessedImage records the script/style version it used.
    "openai_style_image": "",

    # ── The owner's signature on the finished poster ─────────────────────
    #
    # MEASURED 2026-09-09 from his own Photoshop placement: on a 4000 x 6000
    # canvas the mark was 672 wide, 20px from the right, 20px from the
    # bottom, at 35% opacity. Every one is stored as a PERCENTAGE of the
    # canvas, because `upscale_width_px` is a setting he can change and a
    # margin pinned in pixels would silently become a different-looking
    # margin the day he changes the output size.
    #
    #     672 / 4000 = 16.8   his original Photoshop width
    #      20 / 4000 =  0.5   the margin
    #
    # `signature_x_pct` is the CENTRE of the mark across the width, which is
    # what makes dragging it feel the same whatever size it is set to.
    #
    # The width, opacity and position defaults below are the values the
    # owner settled on after using the screen (adopted 2026-09-11): 11 wide
    # at 50 opacity, centred at 93.5 — slightly in from the hard-right
    # position, which is where he dragged it and left it.
    "signature_image":      "",
    "signature_enabled":    1,
    "signature_width_pct":  11,
    "signature_margin_pct": 0.5,
    "signature_opacity":    50,
    "signature_x_pct":      93.5,
    # `signature_y_pct` is the gap UP FROM THE BOTTOM, in percent of the
    # WIDTH — the same unit as the margin, so the two numbers are comparable.
    # See the note on KEYS in app/signature.py for why it is not height.
    "signature_y_pct":      0.5,
    # The two keys that throw the mark to one side or the other. The owner
    # asked for these to be editable (2026-09-09) because nearly every poster
    # wants the mark hard left or hard right, and neither of those is worth
    # aiming a slider at.
    "signature_key_left":   ",",
    "signature_key_right":  ".",

    # HOW MANY FAILURE SCREENSHOTS TO KEEP, per kind.
    #
    # Asked for by the owner 2026-09-09: "there should be a max amount of
    # reports before they start self deleting... by 30 errors i would have
    # fixed it surely." Before this, nothing anywhere deleted them and the
    # Failure Evidence panel grew for ever.
    #
    # 30 of EACH KIND, so 30 pictures and 30 page dumps — his "30 as in 60
    # when paired up". Counted per folder rather than per failure on purpose:
    # the two files of one failure are written by two separate requests and
    # can land a second apart, so pairing them would rest on their timestamps
    # matching, which is not guaranteed.
    "failure_evidence_keep": 30,

    # ── THE GAP BETWEEN UPLOAD BATCHES ───────────────────────────────────
    #
    # Asked for 2026-09-09. The owner: "the FAA upload limit is not exactly
    # 24 hours." The daily cap resets at local midnight, which is the wrong
    # shape if the marketplace's own allowance turns over some interval
    # after your last upload instead.
    #
    # OFF by default and it must stay that way. Twelve hours is his guess,
    # not a measurement, and he has said he will test it much later. A guess
    # that is switched on by default is a guess that ships as behaviour.
    #
    # GLOBAL rather than per project, because an account is shared across
    # projects and the marketplace's limit belongs to the ACCOUNT. A
    # per-project setting on an account-level fact is invisible to every
    # other project — the mistake `account_projects` exists to prevent.
    #
    # When a SECOND marketplace arrives this needs to become a CAPABILITIES
    # row rather than one global number, because "wait 12 hours" is a fact
    # about FineArtAmerica and not about marketplaces in general.
    "upload_gap_enabled": False,
    "upload_gap_hours":   12,

    # ── ONE DAILY UPLOAD RUN (v308, DECIDED 2026-12-04) ──────────────────
    # The owner: "I would have preferred it just uploads 100 in one go."
    # New uploads are handed out only inside a window that opens at
    # `upload_run_at` (APP_TZ, Nairobi) and lasts `upload_run_window_hours`;
    # a failed upload waits `upload_retry_after_min` before its retry. The
    # daily cap (since midnight Nairobi, v331) still sits underneath. `upload_run_enabled` off = uploads
    # go whenever there is room, as before v308 (a blank time cannot mean
    # off: an empty setting falls back to its default). See
    # `upload_run_state`. GLOBAL for the same reason as the gap above.
    "upload_run_enabled":      True,
    "upload_run_at":           "03:00",
    "upload_run_window_hours": 6,
    "upload_retry_after_min":  60,
    # PER PROJECT since 2026-12-08 (owner): travel runs at 03:00, quotes at
    # 10:00, so the one upload machine never mixes the two. `upload_run_at`
    # and `upload_run_window_hours` left SITE_WIDE for that. FIXED = the
    # window is exactly start..start+hours: anything approved inside it goes
    # at once, nothing after it, and a late start does not move the end
    # (quotes: 10:00-22:00). Off = travel's catch-up rule above.
    "upload_run_fixed":        False,
    # PER PROJECT (owner, 2026-12-26, travel): the run starts at a random
    # minute from `upload_run_at` to this many minutes later, a new one each
    # day. The run then also never lasts past the latest start plus the hours
    # above (01:00 + 120 min + 6 h = 09:00). 0 = exactly at `upload_run_at`.
    "upload_run_spread_min":   0,
    # PER PROJECT (same day): random waits between designs, so the run fills
    # its hours and ends about 30 minutes before it closes. app/upload_pace.py
    "upload_pace_enabled":     False,

    # WHERE OUR OWN TRADING STARTS on the marketplace, as YYYY-MM-DD.
    #
    # Asked for on 2026-09-09. The owner is reusing a FineArtAmerica account
    # that carried a different catalogue, rebranded for travel, and its sales
    # history cannot be deleted. Sales before this date are PREVIOUS
    # BUSINESS: still imported, still counted in every total, never shown on
    # the unmatched list and never matched to a design.
    #
    # THEY ARE NOT DROPPED, AND THAT IS THE WHOLE DESIGN. FineArtAmerica
    # prints a Current Balance which our gross minus our payouts has to land
    # on — it is the only outside number that can tell us we have missed a
    # row. Importing a SUBSET would break that checksum for ever, and would
    # also break `due_next`, which is their balance minus everything credited
    # since the last payout. Keeping every row and merely declining to NAME
    # the old ones costs nothing and keeps both.
    #
    # Blank means no cutoff, which is right for a fresh account.
    "earnings_start_date": "",
    # WHETHER THE REFERENCE IMAGE IS SENT AT ALL.
    #
    # Whether a style reference is wanted is a property of the PROMPT, not of
    # the project and not of the model. A prompt that says "transform the
    # style of the second image to the style of the first" needs two images.
    # A prompt that describes the look in words needs one. Both are ordinary
    # things to want, and the owner is expected to rewrite the prompt when a
    # new model appears — so this has to be a switch he can reach, next to
    # the prompt, rather than a fact baked into the code.
    #
    # Default ON, because that is what every existing project does. A default
    # that changes behaviour on upgrade is not a default, it is a bug.
    "openai_use_style_image": True,
    # ── The colour flattened behind a transparent generation ─────────────
    #
    # Only used when the model returns transparency, which for this niche is
    # deliberate: `background: transparent` makes gpt-image-2 render in a way
    # the owner wants, and the see-through parts are flattened away here.
    #
    # #0067c6 is the owner's running choice (2026-09-11): a sky blue,
    # because the pictures that come back semi-transparent are nearly always
    # skies, and they read correctly on blue where black goes muddy. The odd
    # image that needs something else gets its own colour on the Approve
    # Artwork screen with the eyedropper. This is only the starting point.
    "gpt_background_color": "#0067c6",
    # The BOTTOM of the background: the top colour above blends evenly into
    # this one down the picture (owner, 2026-09-29). A sky that comes back
    # see-through wants blue, while see-through trees at the bottom were
    # tinted blue by a single colour. Pure black at the owner's ask. Set it
    # to the same colour as the top to go back to one flat colour. Read
    # only through default_background(), never on its own.
    "gpt_background_color_bottom": "#000000",
    # ── Storage access from THIS server ──────────────────────────────────
    # The Windows node writes to the drive letter in `storage_root`. This
    # server has no such drive, so the GPT stage pushes over SFTP to the same
    # box — same relative storage_path, two ways in. See app/storage_remote.py.
    # Leave the host blank to write to a local folder instead, which is what
    # the dev setup does.
    "storage_sftp_host":     "",
    "storage_sftp_port":     22,
    "storage_sftp_user":     "",
    "storage_sftp_password": "",     # Fernet-encrypted, like account passwords
    "storage_sftp_root":     "",     # subfolder on the box, usually blank
    "storage_local_root":    "processed_local",

    # ── Upscaling to print size ──────────────────────────────────────────
    # GPT returns roughly 1024px. Print needs more, so the server resizes
    # after generation rather than paying for a larger generation — output
    # size drives the token bill directly, and Lanczos costs nothing.
    #
    # Height scales in proportion: 1000x2000 at width 4000 becomes 4000x8000.
    "upscale_width_px":   4000,
    # Applied AFTER the upscale, sharpen first, then grain. Both were 0 until
    # 2026-11-05, when Junique refused plain enlargements as "upscaled" and
    # sharpen 80 + grain 4 passed for every one it had refused
    # (DECIDED 2026-11-05 by the owner, docs/FAILURES.md).
    "upscale_sharpen":    80,
    "upscale_grain":      4,
    "upscale_jpeg_quality": 95,

    # The monthly spend cap and its warn/pause action lived here until v172.
    # Removed with the rest of the spend metering at the owner's instruction.
    # THIS IS THE ONE REAL PROTECTION THAT WENT WITH IT: the painting loop
    # used to consult the cap before claiming each image. Nothing on this
    # server now limits what a night of generation can cost, so the ceiling
    # is whatever spend limit his OpenAI account itself carries.

    # ── The optional GPT review gate ─────────────────────────────────────
    # On by default. When off, newly processed images go straight to upload —
    # but anything ALREADY waiting stays waiting, so turning it off can never
    # release work you hadn't looked at.
    "gpt_review_required": 1,

    # How many painted images the REVIEW EVERYTHING WAITING button loads at
    # once. The owner reviews in small batches so a forgotten RERUN cannot
    # ride along with a hundred others: inspect N, release N, then the next
    # N. 0 means load them all at once (batching off).
    "review_batch_size":  20,

    # The decision keys on Approve Artwork. 7-8-9 by default, owner's ask
    # 2026-09-27: he steps with the number pad's 4 and 6, so the row above
    # sits under the same hand. A digit also matches that number-pad key
    # when Num Lock is OFF (it then sends Home / Up / PgUp) — see
    # static/js/keys.js. The KEEP key is shared with Worker Images, where
    # it marks a picture as looked-at, so the hand learns one key for
    # "this one is fine" on both screens. PHOTOSHOP leaves an image
    # waiting (it is not released) for editing when Photopea is back.
    "review_key_rerun":     "7",
    "review_key_photoshop": "8",
    "review_key_keep":      "9",
    # Worker Images' zoom: paste a copied picture into USE MY OWN PICTURE
    # without leaving the number pad (owner, 2026-10-12 — his hand lives on
    # the number pad, and Ctrl+V meant reaching across the keyboard). A key
    # can only READ the clipboard on a secure page; see admin_pick.js.
    "review_key_paste":     "3",
    # REDO STEP 2 on Approve Artwork: flatten the painting on screen again
    # (or another painting version you picked) without repainting. 3 on the
    # number pad (owner, 2026-10-29, v284): 6 was the first choice (v266),
    # but number pad 6 is his MOVE RIGHT, so with Num Lock on it marked
    # redo instead of moving. Worker Images uses 3 for paste — another page.
    "review_key_step2":     "3",

    # ── STEP 1 / STEP 2 AND BATCH (v266, owner 2026-10-28) ───────────────
    #
    # STEP 1 is the painting made from the worker's photo — everything the
    # openai_* settings above describe. Switched OFF, nothing new is painted
    # EXCEPT pictures the owner named by hand (RETRY, REPAINT — see
    # SavedPoster.paint_requested_at), while step 2 keeps running on what is
    # already painted. That is the "only the 689 for now" lever: step 2 runs
    # on the backlog of paintings while 1,142 photos wait, and he opens the
    # tap when he has seen the flow work. Same shape as the daily limit of 0,
    # which stops uploads without stopping painting.
    "step1_enabled": True,
    # STEP 2 is the flatten: the owner's second prompt run over the painting,
    # making flat vector-style art with the text and skyline cleaned up. It
    # replaces reviewing the painting — a project with step 2 on sends every
    # new painting straight on, and Approve Artwork shows the step-2 result.
    # OFF globally: a project only gets it by saying so (travel does, in
    # PROJECT_DEFS), so the next niche does not inherit a second paid call.
    "step2_enabled": False,
    # The owner's step-2 prompt. {LOCATION} is replaced by the title, like
    # the painting prompt. Empty with step 2 on is REFUSED loudly rather than
    # sent — an empty prompt would still be charged for.
    "step2_prompt": "",
    # The same prompt with a gradient sky allowed (owner, 2026-10-30). Some
    # pictures come back from the solid-sky prompt with the sky in two hard
    # bands however often step 2 is redone; ticking SKY GRADIENT on Approve
    # Artwork before REDO STEP 2 sends that one picture this prompt instead.
    # Empty is refused at SAVE, never swapped for the normal prompt.
    "step2_prompt_sky": "",
    # His tested values (2026-10-28, measured in the laptop tester): this
    # snapshot, medium quality, opaque, the see-through painting as input.
    # The snapshot is pinned rather than the floating "gpt-image-2" name, so
    # the look cannot drift with no deploy on our side.
    "step2_model": "gpt-image-2-2026-04-21",
    "step2_quality": "medium",
    "step2_background": "opaque",
    # 'same' picks the OpenAI size closest to the painting's own shape —
    # what the tester's "same shape as the picture" did.
    "step2_size": "same",
    # Off in his tests: step 2 is sent the painting alone.
    "step2_send_style": False,
    # Tries before a painting's step 2 is parked on Needs Attention.
    "step2_max_attempts": 3,

    # BATCH: send paintings and flattens to OpenAI's Batch API — half the
    # price, answered within 24 hours instead of seconds. Off means one at a
    # time, at full price, as before. Both steps follow this one switch.
    "openai_batch_enabled": False,
    # How often a new batch may be sent, in minutes. Everything waiting goes
    # out together when it does, so a big catch-up is one send, not many.
    "batch_gather_min": 10,
    # How often an open batch is asked how it is doing, in minutes.
    "batch_poll_min": 3,
    # The most pictures one send puts in flight (across however many files
    # OpenAI's 200 MB file limit needs). A brake on a mistake, not a target.
    "batch_max_items": 800,

    # Node poll interval hint (seconds). The node honours this.
    "poll_interval_s":    30,
    # Idle back-off. After `poll_idle_after_min` minutes with nothing to do,
    # the node stretches its polling towards `poll_interval_idle_s`, snapping
    # straight back to `poll_interval_s` the moment work appears.
    #
    # This is purely about noise and pointless requests: 30s polling while a
    # box sits idle overnight is ~2,900 wasted round trips and a console you
    # can't read. Responsiveness when there IS work is unchanged, because the
    # first batch resets the interval.
    #
    # Set poll_interval_idle_s equal to poll_interval_s to disable back-off.
    "poll_interval_idle_s": 180,
    "poll_idle_after_min":  10,
    # Local agent logs on the node are deleted after this many days. 0 keeps
    # them forever. They are the only record when the node cannot reach the
    # server, so this is generous by default.
    "node_log_retention_days": 14,

    # ── Earnings ─────────────────────────────────────────────────────────
    # Bookkeeping for the nightly marketplace read, not knobs — they are
    # written by the scheduler and read by the Earnings page. They live here
    # because get_setting/set_setting REFUSE any key not declared in
    # DEFAULTS, which is what makes a typo impossible and is also why an
    # undeclared key is a 500 rather than a silent None.
    #
    # `_day` is the local date of the last attempt and is what stops the
    # read running sixty times an hour; `_at` is the timestamp shown on the
    # page. Two keys because "did we try today" and "when did we last get
    # something" are different questions, and after a failure they differ.
    "earnings_last_run_day": "",
    "earnings_last_run_at":  "",

    # ── Where the earnings reader looks ──────────────────────────────────
    # Settings, not constants, for the same reason every other marketplace
    # URL in this file is: when FineArtAmerica moves a page you change it in
    # the dashboard and press READ NOW, instead of waiting for a deploy.
    #
    # The SIGN-IN page is deliberately NOT here — it is `login_url` in the
    # selectors map above, the one the uploader already uses. One account has
    # one login page, and having two copies of it guarantees they drift.
    "earnings_balance_url": "https://fineartamerica.com/controlpanel/balance",
    "earnings_sales_url":   "https://fineartamerica.com/controlpanel/sales",
    # Ceiling on pages fetched per account per run. A nightly read touches
    # one or two; only a first-ever read walks a long history, and the cap
    # stops that one account eating the whole quiet window. It resumes the
    # next night on its own, because the stop rule is "the first row we
    # already have" and nothing needs remembering.
    "earnings_max_pages_per_run": 25,

    # ── The quiet window ─────────────────────────────────────────────────
    # HH:MM, node-local. `earnings_quiet_from` is when new batches stop being
    # handed out; `earnings_run_at` is when the reads are queued. Times
    # rather than plain hours so this can be tested at three minutes' notice
    # instead of only on the hour.
    #
    # Blank quiet_from disables the window entirely — earnings then simply
    # queue and take their turn like any other job.
    "earnings_quiet_from":  "22:00",
    "earnings_run_at":      "22:00",
    # How long after the scheduled read we keep re-queueing accounts that did
    # not get read. The GAP between tries is not set here — it is the account's
    # own cooldown (3h after a general failure, 12h after a signed-out one),
    # so a signed-out account waits for a person instead of being knocked on
    # repeatedly. 0 switches retrying off.
    # Which hosts a project's images may be downloaded from. BLANK = any
    # public host, which is what the app has always done — the old
    # RESTRICT_HOSTS env var was never switched on, and listed one niche's
    # source only, so
    # enabling it would have blocked every MUSIK save. Per project because
    # what counts as a legitimate source differs per niche. Internal and
    # private addresses are refused regardless of this setting.
    "allowed_image_hosts": "",
    "earnings_retry_window_hours": 8,
    # When the SCHEDULED read was dispatched, UTC ISO. The retry measures
    # from this rather than from the calendar day, so it behaves the same at
    # 23:50 and 00:10. Written only by run_daily_if_due().
    "earnings_daily_run_started_at": "",

    # ── Listing reconciliation (does the marketplace still show it?) ─────
    # How many addresses go out in one job. The worker machine runs ONE job
    # at a time, so this is really "how long may Photoshop be made to wait" —
    # 200 HEAD requests is two or three minutes. A single job covering all
    # 4,811 would block the pipeline for an hour, which a read-only check
    # has no right to do.
    "listing_check_chunk": 200,
    # Pause between requests, milliseconds. These are public pages we are
    # entitled to and nothing counts them, but several thousand in a burst
    # from one address is how a site that was indifferent becomes interested.
    "listing_check_gap_ms": 300,
    # ── The guard against a wrong artist name ───────────────────────────
    # The address is built from a name typed in by hand. One wrong character
    # makes EVERY listing on that account 404, and the screen would report
    # thousands of copyright takedowns. Above this fraction gone, the sweep
    # says the address is probably wrong instead of presenting findings.
    # 0.5 because a real account losing half its catalogue is already worth
    # stopping over, whichever of the two explanations is true.
    "listing_check_alarm_ratio": 0.5,
    # …but only once enough of that account has been seen for the fraction
    # to mean anything. Three gone out of three is not a pattern.
    "listing_check_min_sample": 20,
    # Give up on a sweep after this many chunks are dispatched and never
    # reported. Same reasoning as store_stage_max_attempts: retry the dull
    # causes, then stop rather than loop.
    "listing_check_max_attempts": 3,

    # ── How many failures in a row before an account is parked ───────────
    # Only applies to failures the node marks as "might be systemic" — a
    # missing form field. A bot wall or rejected credentials still parks the
    # account on the first one, because those are certain.
    #
    # 3 because FineArtAmerica serves two versions of its upload form at
    # random: one miss means we got the other page, three in a row means the
    # form really has changed. Raise it if FAA's split gets more even; set it
    # to 1 to restore the old pause-immediately behaviour.
    "upload_pause_after_failures": 3,
}


# ONE VALUE FOR THE WHOLE SITE (v270). These describe the worker machine,
# the server's own timers, the marketplace account or the earnings read —
# none of them belongs to a niche — and the code reads them with no project.
# The Settings page saves every group PER PROJECT, so before this a SAVE
# wrote a travel row that nothing ever read: the field kept its new value on
# screen while the site ran on the old one (found by the v267 audit).
# set_setting() writes these to the general row whatever it is handed, and
# get_setting()/all_settings() never look for a project row. Preflight's
# "settings read without a project are site-wide" keeps the list honest.
SITE_WIDE = frozenset({
    "claim_timeout_min",
    "poll_interval_s", "schedule_mode", "daily_start_hour",
    "poll_interval_idle_s", "poll_idle_after_min", "node_log_retention_days",
    "upload_gap_enabled", "upload_gap_hours", "upload_pause_after_failures",
    "upload_run_enabled",
    "upload_retry_after_min",
    "failure_evidence_keep",
    "earnings_daily_run_started_at", "earnings_last_run_at",
    "earnings_last_run_day", "earnings_max_pages_per_run",
    "earnings_quiet_from", "earnings_retry_window_hours", "earnings_run_at",
    "earnings_start_date",
    "listing_check_alarm_ratio", "listing_check_chunk", "listing_check_gap_ms",
    "listing_check_max_attempts", "listing_check_min_sample",
})


def _setting_row(db: Session, key: str) -> Optional[AppSetting]:
    return db.query(AppSetting).filter_by(key=key).first()


def _coerce(value: str, like: Any) -> Any:
    """Cast a stored string back to the type implied by its DEFAULTS entry."""
    if isinstance(like, bool):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(like, int) and not isinstance(like, bool):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return like
    if isinstance(like, float):
        try:
            return float(value)
        except (TypeError, ValueError):
            return like
    if isinstance(like, (dict, list)):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return like
        # Merge over the default so a partial override doesn't drop keys —
        # this is what lets us add a new selector in DEFAULTS later without
        # breaking installs that saved the old map.
        if isinstance(like, dict) and isinstance(parsed, dict):
            merged = dict(like)
            merged.update(parsed)
            return merged
        return parsed
    return value



def default_background(db: Session, project=None) -> str:
    """
    The background a see-through picture gets unless the admin chooses
    another: the dashboard's top colour blending into its bottom colour, in
    the one spelling imagefetch.normalise_background uses. EVERY caller that
    needs "the default background" asks this — the painter, the Approve
    Artwork screen, approval and the Photopea edit — so the top and bottom
    settings cannot be read in one place and forgotten in another.
    """
    from .imagefetch import background_spec
    return background_spec(
        str(get_setting(db, "gpt_background_color", project=project) or ""),
        str(get_setting(db, "gpt_background_color_bottom", project=project) or ""))


def get_setting(db: Session, key: str, *, project: Optional[Project | str] = None) -> Any:
    """
    Resolve a pipeline setting, most specific first:
        pipeline.<project_slug>.<key>  →  pipeline.<key>  →  DEFAULTS[key]

    `key` must exist in DEFAULTS. That's deliberate: it keeps the set of
    knobs discoverable in one place and stops silent typos from resolving
    to None at runtime.
    """
    if key not in DEFAULTS:
        raise KeyError(f"Unknown pipeline setting {key!r}. Add it to DEFAULTS.")
    default = DEFAULTS[key]

    slug = project.slug if isinstance(project, Project) else project
    if key in SITE_WIDE:
        slug = None     # one value for the whole site (v270)
    if slug:
        row = _setting_row(db, f"{SETTINGS_ROOT}.{slug}.{key}")
        if row is not None and row.value != "":
            return _coerce(row.value, default)

    row = _setting_row(db, f"{SETTINGS_ROOT}.{key}")
    if row is not None and row.value != "":
        return _coerce(row.value, default)

    return default


def set_setting(
    db: Session,
    key: str,
    value: Any,
    *,
    project: Optional[Project | str] = None,
    by: Optional[str] = None,
) -> None:
    """Persist a setting. Pass project to scope it to one niche."""
    if key not in DEFAULTS:
        raise KeyError(f"Unknown pipeline setting {key!r}. Add it to DEFAULTS.")
    _reject_a_search_line_with_no_place_in_it(key, value)
    _reject_a_value_the_key_cannot_hold(key, value)

    slug = project.slug if isinstance(project, Project) else project
    if key in SITE_WIDE:
        slug = None     # one value for the whole site (v270)
    full = f"{SETTINGS_ROOT}.{slug}.{key}" if slug else f"{SETTINGS_ROOT}.{key}"

    if isinstance(value, (dict, list)):
        raw = json.dumps(value, indent=2)
    elif isinstance(value, bool):
        raw = "1" if value else "0"
    else:
        raw = str(value)

    row = _setting_row(db, full)
    if row is None:
        db.add(AppSetting(key=full, value=raw, updated_by=by))
    else:
        row.value = raw
        row.updated_by = by
        row.updated_at = datetime.utcnow()


# The keys that share one screen, and that screen's FIXED keys (v287).
# A dashboard key equal to another key on its screen takes that key's press
# — the decision keys are read first — so the other action can no longer be
# reached from the keyboard, and nothing says so. 4 and 6 are the number
# pad's MOVE keys on Approve Artwork, read before everything else.
KEY_SCREENS = (
    ("Approve Artwork",
     ("review_key_rerun", "review_key_photoshop", "review_key_keep",
      "review_key_step2", "signature_key_left", "signature_key_right"),
     {"u": "UNUSABLE", "c": "clear the marks", "v": "next generation",
      "z": "zoom", "b": "signature colour", "e": "eyedropper",
      "4": "move left (number pad)", "6": "move right (number pad)"}),
    ("the Worker Images zoom", ("review_key_keep", "review_key_paste"), {}),
)
# What the Settings page calls each key, so the refusal names the box.
KEY_NAMES = {
    "review_key_rerun": "RERUN", "review_key_photoshop": "LEAVE FOR PHOTOSHOP",
    "review_key_keep": "KEEP", "review_key_step2": "REDO STEP 2",
    "review_key_paste": "PASTE PICTURE", "signature_key_left": "signature to the left",
    "signature_key_right": "signature to the right",
}


def key_clash(db: Session, changed: Iterable[str], *,
              project: Optional[Project] = None) -> Optional[str]:
    """
    The first clash among the keys a save just CHANGED, as a sentence for
    the owner — or None.

    Asked AFTER the save's rows are written (and flushed), never key by key
    while saving: the Settings page sends a whole group at once, so a check
    on each key against the others' OLD values would refuse a swap of two
    keys, and would refuse every save of a group that already clashes —
    including the save that fixes it.
    """
    changed = set(changed)
    for screen, keys, fixed in KEY_SCREENS:
        if not changed & set(keys):
            continue
        seen: dict[str, str] = {}
        for key in keys:
            value = str(get_setting(db, key, project=project) or "").strip().lower()
            if not value:
                continue
            if value in fixed:
                return (f"{value!r} is already the {fixed[value]} key on {screen}. "
                        f"Pick another key for {KEY_NAMES[key]}.")
            if value in seen:
                return (f"The {KEY_NAMES[seen[value]]} key and the {KEY_NAMES[key]} "
                        f"key are both {value!r} on {screen}. One of them could "
                        f"never be pressed, so pick another key for one of them.")
            seen[value] = key
    return None


def _reject_a_value_the_key_cannot_hold(key: str, value) -> None:
    """
    Refuse a non-number being saved into a number setting.

    ════════════════════════════════════════════════════════════════════════
    WHY THE DOOR, AND NOT THE TWENTY READERS
    ════════════════════════════════════════════════════════════════════════
    Roughly twenty places read a number setting as `int(get_setting(...))`,
    and most of them are bare — a stored value of "abc" or "" would 500
    whatever page happens to read it next, including the WORKER's whole
    state call (`min_image_px`) and the review start screen
    (`review_batch_size`). Found in the 2026-09-11 audit, not by a crash.

    The key's own DEFAULT says what type it must hold, so the door can
    refuse the wrong shape once, loudly, at the moment the admin is looking
    at the box — instead of a mystery error later on an unrelated screen.
    Same reasoning as the phrasing guard above, and the same rung: an
    impossible state beats twenty defensive readers. `check_number_settings_
    hold_numbers` in diagnostics.py watches for garbage that predates this
    door, because a guard at the door cannot clean what is already inside.
    """
    default = DEFAULTS.get(key)
    if not isinstance(default, (int, float)) or isinstance(default, bool):
        return
    # A real true/false from a checkbox IS a valid 0/1 — set_setting turns it
    # into "1"/"0" two functions down. The guard must let it through, and the
    # test for that is the VALUE being a bool, not the DEFAULT. The first
    # version checked the default, but every 0/1 default is written as an int
    # (`1`), never a Python bool, so that exemption never fired — and
    # `int(str(True))` is `int("True")`, which raised. So untucking ANY on/off
    # box (signature, review, this place check) was refused with "needs a
    # whole number, not 'False'" (owner hit it on the place-check box,
    # 2026-09-15). The bool value is the thing that is genuinely fine.
    if isinstance(value, bool):
        return
    text = str(value).strip()
    try:
        float(text) if isinstance(default, float) else int(text)
    except (TypeError, ValueError):
        kind = "number" if isinstance(default, float) else "whole number"
        raise ValueError(
            f"{key} needs a {kind}, not {str(value)!r}. "
            f"Use 0 if you mean 'off'.")


# The three settings that hold search phrasings. Named once, here, because a
# second list of them somewhere else is a list somebody forgets to extend.
SEARCH_QUERY_KEYS = ("brave_query_normal", "brave_search_phrasings",
                     "google_query")


def _reject_a_search_line_with_no_place_in_it(key: str, value) -> None:
    """
    Refuse a search phrasing that does not say WHICH place to look for.

    ════════════════════════════════════════════════════════════════════════
    WHY THIS IS A REFUSAL AND NOT A WARNING
    ════════════════════════════════════════════════════════════════════════
    A phrasing is a sentence with `{title}` standing in for the place, such
    as "places to visit in {title}". Leave the placeholder out and the line
    still works perfectly: it searches those exact words, for every title in
    the catalogue, and returns a full grid of real photographs.

    Nothing on any screen would look wrong. The worker sees results, picks
    one, and saves a photograph of somewhere else under a place name. Every
    query is paid for. The first sign would be a customer complaint.

    That is the shape rule 5 calls "make it impossible rather than
    detectable", so the value is refused on the way in. It sits in
    set_setting() rather than in the settings route because a guard only one
    of several paths calls is a guard that has already been walked around —
    the import scripts and sync_projects() write settings too.
    """
    if key not in SEARCH_QUERY_KEYS:
        return
    bad = [line.strip() for line in str(value or "").splitlines()
           if line.strip() and "{title}" not in line and "{artist}" not in line]
    if bad:
        raise KeyError(
            f"This search phrasing does not say which place to look for: "
            f"{bad[0]!r}. Every line has to contain {{title}} — for example "
            f"'places to visit in {{title}}'. Without it, every title in the "
            f"catalogue would search for the same words and bring back "
            f"photographs of somewhere else."
        )


def phrasing_cache_key(phrasing: str) -> str:
    """
    The search-cache name for one phrasing — a hash of the WORDS.

    Not the button's position. The phrasings exist to be edited constantly,
    and a cache keyed on "button 2" would serve yesterday's results under
    today's wording: the grid fills, nothing errors, and the comparison the
    owner is running is quietly against the phrasing he just replaced.

    Hashing the sentence makes an edit miss the cache by itself. There is no
    stale entry to clear and nothing to remember, which is the same reason
    the quiet window is a window rather than a switch.

    14 characters. SearchCache.variant holds 16, so lengthening this needs
    that column widened first — said in both places on purpose.
    """
    import hashlib
    return "p:" + hashlib.sha1(phrasing.encode("utf-8")).hexdigest()[:12]


def search_phrasings(db: Session, *, project=None) -> list[str]:
    """
    The extra phrasing buttons for this project, in the order they appear.

    Derived from the settings text every time it is asked for, never stored
    as a count. The owner types three lines and gets three buttons; he
    deletes one and gets two. There is no separate "how many" field that
    could disagree with the list, which is the same reason the quiet window
    is a window rather than a switch.
    """
    raw = str(get_setting(db, "brave_search_phrasings", project=project) or "")
    return [line.strip() for line in raw.splitlines() if line.strip()]


def clear_setting(db: Session, key: str, *, project: Optional[Project | str] = None) -> None:
    """Remove an override so the next tier down applies again."""
    slug = project.slug if isinstance(project, Project) else project
    if key in SITE_WIDE:
        slug = None     # one value for the whole site (v270)
    full = f"{SETTINGS_ROOT}.{slug}.{key}" if slug else f"{SETTINGS_ROOT}.{key}"
    row = _setting_row(db, full)
    if row is not None:
        db.delete(row)


def all_settings(db: Session, *, project: Optional[Project | str] = None) -> dict[str, Any]:
    """
    Every knob with its effective value — what the dashboard renders.

    ONE query, not two per key. The naive version called get_setting() per
    key — with ~100 keys in DEFAULTS that was ~200 round trips to SQLite
    every time the Settings screen loaded. Loading every stored override
    once and resolving in memory is the same answer, measured differently.
    The resolution ORDER is get_setting's own and must stay identical:
    project override → global override → default, and an EMPTY stored value
    means "not set", never "set to empty".
    """
    slug = project.slug if isinstance(project, Project) else project
    stored = {
        row.key: row.value
        for row in db.query(AppSetting)
                     .filter(AppSetting.key.like(f"{SETTINGS_ROOT}.%"))
                     .all()
        if row.value != ""
    }
    out: dict[str, Any] = {}
    for key, default in DEFAULTS.items():
        raw = None
        if slug is not None and key not in SITE_WIDE:
            raw = stored.get(f"{SETTINGS_ROOT}.{slug}.{key}")
        if raw is None:
            raw = stored.get(f"{SETTINGS_ROOT}.{key}")
        out[key] = _coerce(raw, default) if raw is not None else default
    return out


# ═════════════════════════════════════════════════════════════════════════
#  PROJECTS
# ═════════════════════════════════════════════════════════════════════════

DEFAULT_PROJECT_SLUG = "travel"

# WHICH PROCESSORS RUN ON THE WINDOWS NODE.
#
# A project declares how its images are made — 'photoshop' or 'gpt' — and the
# stage that performs it must claim ONLY its own kind. Photoshop needs a
# machine with Photoshop on it; generation runs in the web process and needs
# nothing but an API key.
#
# This existed only as an assumption until MUSIK arrived, at which point the
# node happily claimed its images, ran the movie project's painterly effect
# over them, and filed the results under the movie project's folder. The
# GPT worker was claiming the same rows from the other side at the same time.
#
# Add the new value here when a processor is added that the node performs.
# A processor missing from this tuple is simply never handed to a node, which
# is the safe direction to fail.
NODE_PROCESSORS = ("photoshop",)


# ═══════════════════════════════════════════════════════════════════════════
#  THE MARKETPLACES AN ACCOUNT CAN BELONG TO
# ═══════════════════════════════════════════════════════════════════════════
# One canonical spelling each, and the ONLY values `target_site` may take.
#
# It has to be a closed list because the name is load-bearing: it selects the
# reader, the sign-in selectors, the capability row that decides which panels
# the Earnings page shows, and it is copied onto every stored row. A typo
# produces an account that is silently inert — never read, absent from every
# total, and showing up in the site filter as a marketplace that does not
# exist. Nothing would say why.
#
# Adding one means adding it here, plus a reader and a capability row.
# One entry today, and the tuple stays: rendering the account form,
# the site filter and the capability checks all iterate it, and
# marketplace number two is one line here. (TeePublic left 2026-09-06 —
# the owner runs it from a tool on his laptop now.)
MARKETPLACES = ("fineartamerica",)

# ════════════════════════════════════════════════════════════════════════════
#  HUMAN LABELS FOR THE THINGS A PROJECT PLUGS INTO
# ════════════════════════════════════════════════════════════════════════════
# A project stores machine keys — 'brave', 'fineartamerica' — because
# those are stable and safe in a path. Screens need words. Keeping the mapping
# HERE means adding a marketplace is one line, and no template ever hardcodes
# the name of a site it happens to know about today.
#
# An unknown key falls back to itself rather than to a movie-project default,
# so a missing entry reads as an odd label rather than as a confident lie.
SITE_LABELS = {
    "brave":          "Brave image search",
    "pinterest":      "Pinterest",
    "fineartamerica": "FineArtAmerica",
    "redbubble":      "Redbubble",
    "quote_engine":   "the quote engine",
}

PROCESSOR_LABELS = {
    "photoshop": "Photoshop",
    "gpt":       "AI image generation",
    "prerendered": "the quote renderer",
}

# PROCESSORS WITH NO WORKERS AND NO GREENLIGHT. Their pictures arrive
# finished from outside the site (the quote renderer, `render` service,
# app/quotes.py imports them), so nobody searches, saves, greenlights or
# paints. The nav hides those screens for such a project (projects.py
# `has_sourcing`). Claimed by neither the node (NODE_PROCESSORS) nor the GPT
# worker (processor == 'gpt').
PRERENDERED_PROCESSORS = ("prerendered",)


def project_has_sourcing(project) -> bool:
    """Do workers find pictures for this project (worker screens, Greenlight)?"""
    return bool(project) and (project.processor or "") not in PRERENDERED_PROCESSORS


# ═════════════════════════════════════════════════════════════════════════
#  PROJECT REGISTRY
# ═════════════════════════════════════════════════════════════════════════
#
# Projects are declared HERE, in code, and reconciled into the database on
# every startup. There is deliberately no screen for creating or renaming one.
#
# WHY NOT A FORM
# --------------
# Everything the operator tweaks day to day lives in the dashboard, and that
# rule stands. A project is not a tweak — it is a new pipeline. Standing one up
# means a source site, a Photoshop script, a keyword strategy, a title
# template, marketplace accounts and worker assignments, and those arrive as a
# code change anyway. A form that creates the row but none of the rest produces
# a half-built project that looks finished, which is worse than no form.
#
# The name is here for the same reason its folder name is derived from it:
# renaming a project renames its storage directory, and that should be a
# deliberate, reviewed, deployed act rather than a text box someone edits.
#
# ADDING OR RENAMING A PROJECT
# ----------------------------
# Add or edit an entry below, deploy. `sync_projects()` creates what's missing
# and updates the display fields of what exists. The SLUG is the identity and
# must never change once live — every per-project setting is stored under
# `pipeline.<slug>.<key>`, so changing it silently orphans them all and the
# project falls back to global defaults with no error.

PROJECT_DEFS: list[dict] = [
    {
        "slug":             DEFAULT_PROJECT_SLUG,     # 'travel' — frozen, it is the identity
        "name":             "Travel Locations",
        "source_site":      "brave",
        "target_site":      "fineartamerica",
        # ONE. Stated by the owner 2026-09-03: the worker picks a single
        # image per location. Was 2, inherited from MUSIK as a placeholder.
        #
        # This is not only a count. At two-plus, a listing needs a suffix to
        # tell the images apart — "Santorini #A", "#B" — and the whole
        # 100-character budget dance in render_remote_title() exists to stop
        # FAA truncating that suffix away. At ONE there is no suffix, so the
        # listing title is simply the name. See title_template below.
        "images_per_title": 1,
        "notes":            "Travel locations: Brave image search -> GPT Image 2 -> FineArtAmerica.",
        "item_noun":        "image",
        "item_noun_plural": "images",
        "processor":        "gpt",
        # Searches inside the site — the Brave grid.
        "search_mode":      "inpage",
        # AND ALSO sends the worker to Google when that grid comes up short.
        #
        # These are TWO SEPARATE FACTS and it took a change to see it. The
        # code used to derive "has an outside link" from "does not search
        # in-page", which made them one switch — fine while every project was
        # one or the other, wrong the moment travel needed both. Brave's
        # picture catalogue is thinner than Google's, so the grid is the
        # first try and Google is the backstop.
        "has_source_link":  1,
        # A location has no year and no movie/tv distinction. If the sheet
        # later carries a CATEGORY (park / city / lake / mountain), that is a
        # new field rather than a reuse of has_content_type — one column that
        # means two things is the mistake this codebase keeps paying for.
        "has_year":         0,
        "has_content_type": 0,
        # GPT output varies in a way a deterministic effect does not, so it
        # gets an approval step before anything is listed.
        "has_review_gate":  1,
        "settings":         {
            # Source resolution is irrelevant: GPT redraws the image and the
            # result is upscaled to print size, so a red "640px wide" warning
            # on every location would be pure noise.
            "review_min_width_px": 0,
            # WHERE THE GOOGLE BUTTON GOES. A setting, not a constant,
            # because it is somebody else's address and they can move it —
            # and because it was one of eighteen settings that existed with
            # no box on any screen. {query} is filled in already encoded.
            "source_search_url":
                "https://www.google.com/search?q={query}&tbm=isch",
            # JUST THE NAME. No suffix, because images_per_title is 1 and a
            # suffix only exists to tell several images of one place apart.
            # It was "{title} #{letter}", which at one image per title would
            # have listed every location as "Santorini #A".
            #
            # This matters more than it looks. FAA renumbers a title the
            # account already holds — "Los Angeles" twice becomes "Los
            # Angeles #2" — so the title is half of the key that finds a
            # listing again, and the catalogue was made unique on exactly
            # this string. Adding anything to it here would break that
            # uniqueness after the fact.
            "title_template": "{title}",
            # Seven tags, APPENDED to whatever FAA generates from the title
            # rather than replacing it — same rule as the old niche. Stated
            # by the owner 2026-09-03. Leading comma on purpose: the form is
            # pre-filled and this is added to the end of it.
            #
            # DESCRIPTIVE, NOT COMMERCIAL. "wall art", "home decor" and
            # "gift for traveler" were here and are gone: they describe the
            # PRODUCT, which FAA already knows it is selling, and say nothing
            # about the picture.
            #
            # EVERY WORD HERE MUST BE TRUE OF ALL 88,970 PLACES, because the
            # same seven go on every listing. That rules out the obvious
            # ones: "town" is wrong on a mountain, "city" wrong on a lake,
            # "nature" wrong on a cathedral. The per-place word already
            # exists — the sheet's `description` column carries the kind —
            # but this setting is static by design, so it cannot reach it.
            # See render_keywords() if that becomes worth doing.
            "keywords_static": (", travel, destination, tourism, landscape, "
                                "scenery, landmark, world"),
            # The listing description is the bare place name. 'master' would
            # print the sheet's description column, which for travel is the
            # KIND ("city", "town") — a one-word description no buyer needs.
            # Stated by the owner's running settings, adopted 2026-09-11.
            "description_source":   "template",
            "description_template": "{title}",
            # ── The search wordings, stated by the owner (2026-09-11) ────
            # These were placeholders awaiting his say-so; they are now his
            # tested values, adopted from the running dashboard. `{title}`
            # substitutes the sheet's search_query column, which already
            # carries the country; `{kind}` is the sheet's description.
            # (brave_query_normal itself needs no override any more — his
            # value equals the global default, "{title} {kind}".)
            #
            # Each phrasing line is one more button on the worker screen.
            "brave_search_phrasings": ("{title} {kind} view\n"
                                       "{title} {kind} landscape\n"
                                       "{title} {kind} aerial\n"
                                       "{title} {kind} photography"),
            # What the GOOGLE button opens with. One query, not a list —
            # the refine buttons on the phone add-on handle variations.
            "google_query": "{title} {kind} view",
            # Still the owner's to state and not guessable: openai_prompt,
            # the wording that turns the photo into artwork. His real prompt
            # lives in the dashboard; the global default is only a skeleton.
            #
            # ── STEP 2 AND BATCH, stated by the owner 2026-10-28 ─────────
            # His final flatten prompt, word for word as he tested it in the
            # laptop tester (gpt-image-2-2026-04-21, medium, opaque — those
            # are the global defaults above, so they need no override here).
            "step2_enabled": True,
            "step2_prompt": (
                "Maintain somewhat the same composition and image elements. "
                "Transform the existing scene into a minimalist mid-century "
                "travel poster using flat vector graphics, stark silhouettes, "
                "and a limited retro color palette with zero gradients:\n\n"
                "Text: Render all letters with sharp, crisp vector edges while "
                "strictly preserving any original architectural flourishes or "
                "custom illustrative shapes embedded in the typography. Remove "
                "only the grunge textures and gradients to match the stark, "
                "flat aesthetic. Can revamp or change the text colors "
                "intelligently to strong vivid solid colors to best compliment "
                "the main image subject\n\n"
                "Water: Water needs to be detailed. \n\n"
                "Sky: Sky need strong vivid solid color (use original sky hues)\n\n"
                "Structures: Merge small shapes into larger ones. Always retain "
                "distant background landmasses as is, plus its occupying "
                "elements in a detailed manner. Never add new buildings, "
                "skylines, or landmarks.\n\n"
                "Details: Replace tiny windows and street clutter with minimal "
                "flat color blocks. Remove all clouds, country flags, and "
                "flagpoles."),
            # His sky-gradient prompt, word for word (owner, 2026-10-30): his
            # current step 2 prompt with only the sky line changed from solid
            # to gradient. Seeded once; the Settings page owns it after that.
            "step2_prompt_sky": (
                "Keep the same composition, layout and image elements. "
                "Transform the existing scene into a minimalist mid-century "
                "travel poster using flat vector graphics, stark silhouettes, "
                "and a limited retro color palette with zero gradients.\n\n"
                "Text: Keep the exact same words, spelling and position of all "
                "text. Render all letters with sharp, crisp vector edges while "
                "strictly preserving any original architectural flourishes or "
                "custom illustrative shapes embedded in the typography. Remove "
                "only the grunge textures and gradients to match the stark, "
                "flat aesthetic. You may change the text colors to a strong, "
                "vivid, solid color palette taken from the image, to best "
                "complement the main subject.\n\n"
                "Water: Keep the water detailed, drawn as flat shapes in two or "
                "three solid colors.\n\n"
                "Sky: The sky needs a strong, vivid, gradient color, using the "
                "original sky hues.\n\n"
                "Structures: In the foreground and middle ground, merge small "
                "shapes into larger ones. Always keep distant background "
                "landmasses as they are, with the things on them drawn in "
                "detail. Never add new buildings, skylines, or landmarks.\n\n"
                "Details: Replace tiny windows and street clutter with minimal "
                "flat color blocks. Remove all clouds, country flags, and "
                "flagpoles."),
            "openai_batch_enabled": True,
            # OFF on the first deploy, on purpose: step 2 runs over the
            # paintings already made while the 1,142 photos wait, and he
            # switches this on once he has seen the flow (2026-10-28). Only
            # written when absent, so it never switches itself back off.
            "step1_enabled": False,
        },
    },
    # ── QUOTE POSTERS (owner, 2026-12-07; quote_engine/BUILD_PLAN.md Part 2,
    #    DECISIONS.md). No workers: the locked engine renders every quote in
    #    the capped `render` service, and app/quotes.py imports each finished
    #    quote as one title with TWO posters, White and Black. Dead here, and
    #    hidden (MULTIPROJECT.md): worker search and saving, the Brave grid,
    #    Greenlight, GPT painting and step 2, Photoshop, prompts, spend caps.
    {
        "slug":             "quotes",
        "name":             "Quote Posters",
        "source_site":      "quote_engine",
        "target_site":      "fineartamerica",
        # A White and a Black poster per quote.
        "images_per_title": 2,
        "notes":            "Quote posters: quote engine (render service) -> approve -> FineArtAmerica.",
        "item_noun":        "poster",
        "item_noun_plural": "posters",
        "processor":        "prerendered",
        "search_mode":      "external",
        "has_source_link":  0,
        "has_year":         0,
        "has_content_type": 0,
        # The owner looks at every quote before it goes up (DECISIONS.md
        # "Review").
        "has_review_gate":  1,
        "settings": {
            "gpt_review_required": 1,
            # Step 2 and painting never apply; written so an old global value
            # can never switch them on here.
            "step1_enabled": False,
            "step2_enabled": False,
            "signature_enabled": 0,
            # The engine's unique faa_title plus " #W" / " #B" (DECISIONS.md
            # "Upload"). render_remote_title keeps the suffix inside 100.
            "title_template": "{title} #{variant}",
            # Appended to FineArtAmerica's own keywords, like travel's.
            "keywords_static": ", quote, words, typography, text, minimal",
            # The engine's description for each colourway.
            "description_source": "poster",
            "review_min_width_px": 0,
            # The shop folder tree the engine's export.py made by hand:
            # fineartamerica/Quotes/processed/<date>/<N>. <title>/<N>-white.jpg
            # (app/quotes.py import_one renders it like storage_path_for).
            "storage_layout": "{site}/Quotes/processed/{date}/{title_folder}/{filename}",
        },
    },
]

# Fields sync_projects() will overwrite on an existing row. Deliberately
# excludes `slug` (identity), `process_weight` and `is_active` — those are
# operational levers the dashboard owns, and a deploy must not silently reset
# a project you turned off or re-weighted.
_SYNCED_FIELDS = ("name", "source_site", "target_site", "images_per_title", "notes",
                  "item_noun", "item_noun_plural", "processor",
                  "has_year", "has_content_type", "has_review_gate",
                  "search_mode", "has_source_link")


def sync_projects(db: Session) -> list[str]:
    """
    Reconcile PROJECT_DEFS into the projects table. Idempotent.

    Returns a list of human-readable changes, which main.py logs on startup so
    a rename is visible in `docker compose logs` rather than being invisible.
    """
    changes: list[str] = []

    for spec in PROJECT_DEFS:
        proj = db.query(Project).filter_by(slug=spec["slug"]).first()

        if proj is None:
            proj = Project(**{k: spec.get(k) for k in ("slug", *_SYNCED_FIELDS)})
            db.add(proj)
            db.flush()
            changes.append(f"created project '{spec['slug']}' ({spec['name']})")
            # NOTE: no `continue` here. An earlier version skipped straight to
            # the next spec, so a project created on one deploy never received
            # the setting overrides declared alongside it — they only landed on
            # the SECOND deploy, if at all.

        # Per-project setting overrides declared alongside the project. Only
        # written when absent, so a value you later change in the dashboard is
        # never stamped back over on the next deploy.
        for key, value in (spec.get("settings") or {}).items():
            existing = _setting_row(db, f"{SETTINGS_ROOT}.{spec['slug']}.{key}")
            if existing is None:
                set_setting(db, key, value, project=proj, by="registry")
                changes.append(f"{spec['slug']}.{key} set to {value!r}")

        for field in _SYNCED_FIELDS:
            if field not in spec:
                continue
            current = getattr(proj, field)
            if current != spec[field]:
                setattr(proj, field, spec[field])
                if field == "name":
                    changes.append(
                        f"renamed '{spec['slug']}': {current!r} -> {spec[field]!r}"
                    )
                else:
                    changes.append(f"{spec['slug']}.{field} -> {spec[field]!r}")

    # ── A PROJECT REMOVED FROM THE REGISTRY IS SWITCHED OFF ──────────────
    #
    # Until 2026-09-01 this loop only ever CREATED and UPDATED. Deleting a
    # project from PROJECT_DEFS therefore did nothing at all to a database
    # that already had it: the row kept `is_active = 1`, so the card stayed
    # on the dashboard, the switcher still offered it, and workers could
    # still stand in it. The owner found it by running the app after the
    # niche was removed and seeing the deleted project still listed.
    #
    # THE ASYMMETRY IS DELIBERATE AND IS THE WHOLE DESIGN. This only ever
    # turns a project OFF, never on. The standing rule that a deploy must
    # not silently re-enable a project you switched off by hand still holds
    # — `is_active` stays out of _SYNCED_FIELDS for exactly that reason.
    # What changes is that removing a project from the code now means
    # something, instead of meaning nothing.
    #
    # Switched off rather than DELETED, because the row is pointed at by
    # titles, posters, upload records and payment history. Deleting it would
    # orphan real data — and an audit trail that outlives the thing it
    # describes is the point of keeping it. Put the spec back and it returns
    # with its data intact.
    declared = {spec["slug"] for spec in PROJECT_DEFS}
    for proj in db.query(Project).filter(Project.is_active == 1).all():
        if proj.slug not in declared:
            proj.is_active = 0
            changes.append(
                f"switched OFF project '{proj.slug}' ({proj.name}) — it is no "
                f"longer declared in PROJECT_DEFS. Its rows are untouched; "
                f"restore the spec to bring it back.")

    return changes


def ensure_default_project(db: Session) -> Project:
    """
    Guarantee the primary project exists, and return it.

    Kept as its own function because it is called from query-scoping paths
    that must not depend on startup having run — a fresh database, a restored
    backup, or the dev setup tool all reach here first.
    """
    proj = db.query(Project).filter_by(slug=DEFAULT_PROJECT_SLUG).first()
    if proj is None:
        spec = next(s for s in PROJECT_DEFS if s["slug"] == DEFAULT_PROJECT_SLUG)
        proj = Project(**{k: spec.get(k) for k in ("slug", *_SYNCED_FIELDS)})
        db.add(proj)
        db.flush()
    return proj


def resolve_project(db: Session, project_id: Optional[int]) -> Project:
    """
    Map an optional project_id to a Project, defaulting to the primary one.
    Pipeline code calls this instead of assuming project 1, so the day a
    second niche appears nothing silently operates on the wrong data.
    """
    if project_id:
        proj = db.query(Project).filter_by(id=project_id).first()
        if proj is not None:
            return proj
    return ensure_default_project(db)


def project_for_title(db: Session, title: MasterTitle) -> Project:
    return resolve_project(db, title.project_id)


def review_gate_enabled(db: Session, project: Optional[Project]) -> bool:
    """
    Is the image review gate active for this project right now?

    Two separate questions, deliberately kept apart:

      Project.has_review_gate  — CAN this project have one. A structural fact
                                 about the pipeline: Photoshop is
                                 deterministic and has nothing to judge, so
                                 the movie project has no gate to switch on.

      gpt_review_required      — is it currently ON. A dashboard setting, so
                                 you can stop reviewing once you trust the
                                 output and start again if it drifts.

    Anything asking "should this image wait for approval" must come through
    here rather than reading either half on its own — a check that consults
    only the column ignores the switch, and one that consults only the
    setting would invent a review queue for a project that has no reviewer.
    """
    if project is None or not project.has_review_gate:
        return False
    return bool(int(get_setting(db, "gpt_review_required", project=project) or 0))


# ═════════════════════════════════════════════════════════════════════════
#  TEXT RENDERING (title / keywords / description templates)
# ═════════════════════════════════════════════════════════════════════════

_LETTERS = list(string.ascii_uppercase)

# Transliteration map carried over from the legacy uploader. Marketplaces
# reject most non-ASCII in titles, so we fold accents rather than strip them
# (which would turn "Amélie" into "Amlie").
_ACCENT_MAP = {
    "Æ": "AE", "æ": "ae", "Œ": "OE", "œ": "oe", "ß": "ss",
    "Ø": "O", "ø": "o", "Ð": "D", "ð": "d", "Þ": "T", "þ": "t",
    "Ł": "L", "ł": "l", "İ": "I", "ı": "i",
}


def letter_for_index(index: int) -> str:
    """0→A … 25→Z, then Z1, Z2 … so a title with >26 images can't collide."""
    if index < 26:
        return _LETTERS[index]
    return f"Z{index - 25}"


# ═════════════════════════════════════════════════════════════════════════
#  MARKETPLACE TITLE NORMALISATION
# ═════════════════════════════════════════════════════════════════════════
#
# FineArtAmerica SILENTLY rewrites artwork titles. It does not warn, it does
# not error — it just saves something different from what you sent. Measured
# on 2026-08-13 by submitting all 165 distinct non-ASCII characters in the
# celebrity database and reading back what saved.
#
# WHY THIS RUNS HERE AND NOT IN THE UPLOADER
# The stored `remote_title` must equal what the listing actually shows. If we
# store "blink-182" while FAA shows "Blink182", the reconciliation scanner
# compares the two and reports a mismatch on every single listing. Normalise
# at render time and the database records reality.
#
# THE RULES, AS MEASURED
#   · Latin-1 letters and s/z carons fold to ASCII        é -> e   ß -> Ss
#   · Almost everything else is deleted: apostrophes, quotes, UNICODE hyphens
#     and dashes, Eastern European diacritics (ł ć š ż), Turkish dotless i,
#     macrons, symbols, arrows, superscripts
#   · The exceptions are the ASCII hyphen '-' and '#', both of which survive.
#     Neither appeared in the original test — it used the 165 non-ASCII
#     characters found in the database, so no ASCII punctuation was covered.
#     Both were confirmed separately by submitting them.
#   · Max 100 characters, truncated silently
#   · The first character is upper-cased
#   · A title that comes out EMPTY is rejected with an HTML error page
#     reading "Please use only A-Z in your artwork title"
#
# Case is NOT reliably preserved: Á->A but Ë->e, È->e, Ì->i, Õ->o. There is no
# rule to derive, so the table below is the observed behaviour, not an
# inference. Do not "tidy" it.

_FAA_FOLD = {
    "Á": "A", "Â": "A", "Ä": "A", "Å": "A", "Æ": "A", "Ç": "C",
    "È": "e", "É": "E", "Ë": "e", "Ì": "i", "Í": "I", "Ï": "I",
    "Ñ": "N", "Ó": "O", "Ô": "O", "Õ": "o", "Ö": "O", "Ø": "O",
    "Ú": "U", "Ü": "U", "ß": "Ss", "à": "a", "á": "a", "â": "a",
    "ã": "a", "ä": "a", "å": "a", "æ": "a", "ç": "c", "è": "e",
    "é": "e", "ê": "e", "ë": "e", "ì": "i", "í": "i", "î": "i",
    "ï": "i", "ð": "o", "ñ": "n", "ò": "o", "ó": "o", "ô": "o",
    "õ": "o", "ö": "o", "ø": "o", "ù": "u", "ú": "u", "û": "u",
    "ü": "u", "ý": "y", "þ": "b", "ÿ": "y", "Š": "S", "š": "s",
    "Ž": "Z", "ž": "z",}

# Characters FAA keeps as-is. Everything not here and not in _FAA_FOLD is
# deleted — including the apostrophe, which is the surprising part.
#
# The ORDINARY hyphen-minus (U+002D) survives — confirmed by submitting one.
# Note that the unicode hyphens and dashes do NOT: U+2010 in "blink‐182" is
# deleted, so that name lists as "Blink182". Only this exact byte is safe,
# which is why the MUSIK title template uses a typed "-" and nothing else.
_MARKETPLACE_KEEP = set(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789 -#,"
)

# THE COMMA SURVIVES — stated by the owner 2026-09-06 from his own listings,
# and it matters now that the listing title IS the rich display title
# ("Kyoto, Japan"). Stripping it would have made every stored title differ
# from the live one and shown the reconciliation scanner thousands of false
# mismatches. Re-read one saved listing after the next upload to confirm;
# if FAA turns out to drop it, remove the comma here and nowhere else.

# The ordinary hyphen and '#' both SURVIVE — confirmed by submitting them,
# 2026-08-13. Neither was in the original character test, which covered the
# 165 non-ASCII characters in the database and no ASCII punctuation at all.
#
# So the rule is not "all punctuation is deleted", as the first pass through
# the test data suggested. It is closer to "most punctuation is deleted, and
# these two are not". Anything else stays out of this set until it has been
# submitted and read back — the cost of guessing wrong is that stored titles
# stop matching live listings, and the reconciliation scanner reports
# thousands of false mismatches.

MARKETPLACE_TITLE_MAX = 100

# OUR substitution, not FAA's behaviour — kept in a separate table for exactly
# that reason. FAA DELETES every one of these, so "blink‐182" (U+2010 HYPHEN,
# not an ordinary one) would list as "Blink182". 259 artist names carry a
# unicode dash of some kind; swapping it for the plain hyphen that FAA does
# keep gives "Blink-182", which is how the band spells it anyway.
#
# This is safe only because the swap happens BEFORE we send: what we store as
# remote_title is still exactly what the listing shows, so the reconciliation
# scanner has nothing to disagree about.
_DASH_FOLD = {
    "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "―": "-",
    "−": "-",   # MINUS SIGN, which turns up in a handful of names
}


def clean_for_marketplace(text: str, *, max_length: int = MARKETPLACE_TITLE_MAX) -> str:
    """
    Render a title exactly as the marketplace will store it.

    Truncation is at a WORD boundary rather than mid-word as FAA does — the
    result still fits, and "Bulgarian State Radio And Television Female Vocal"
    reads better than "...Female Voc".
    """
    text = (text or "").replace("&", "AND")
    for bad, good in _DASH_FOLD.items():
        text = text.replace(bad, good)
    out = []
    for ch in text:
        if ch in _MARKETPLACE_KEEP:
            out.append(ch)
        elif ch in _FAA_FOLD:
            out.append(_FAA_FOLD[ch])
        # else: deleted, exactly as the marketplace would
    cleaned = re.sub(r"\s+", " ", "".join(out)).strip()

    if len(cleaned) > max_length:
        cut = cleaned[:max_length]
        if " " in cut:
            cut = cut[:cut.rfind(" ")]
        cleaned = cut.strip()

    return (cleaned[:1].upper() + cleaned[1:]) if cleaned else ""


def tidy_separators(text: str) -> str:
    """
    Clean up hyphens left stranded by the stripping above.

    "!!! - 1" loses its whole name and would list as "- 1"; "AC/DC -- 2" can
    collapse two separators together. Neither is wrong enough for FAA to
    reject, which is precisely why it has to be caught here — it would list
    quietly and look sloppy on the storefront.

    Deliberately NOT part of clean_for_marketplace(): that function is also
    used to MEASURE the suffix budget, and stripping the leading "- " off a
    measurement would understate the suffix and let truncation eat it.
    """
    # Spacing is left EXACTLY as written. An earlier version normalised every
    # hyphen to " - " and turned "Jay-Z" into "Jay - Z"; a hyphen inside a name
    # is part of the name, and only the separator we added is ours to tidy.
    out = re.sub(r"-{2,}", "-", text or "")             # "--" from an empty field
    out = re.sub(r"(\s-\s)(?:\s*-\s*)+", r"\1", out)    # repeated separators
    out = out.strip(" -")
    out = re.sub(r"\s+", " ", out).strip()
    return (out[:1].upper() + out[1:]) if out else ""


def validate_marketplace_title(original: str, rendered: str) -> Optional[str]:
    """
    Is this title safe to send? Returns a reason to hold it, or None.

    Checked BEFORE dispatch, because a title that normalises to nothing is
    rejected by FAA with an HTML page rather than an HTTP error — the node
    would count it as a failure, retry it, and fail identically. Better to
    never send it and put it in front of the admin with an editable field.
    """
    if not rendered:
        return "The title contains no characters FineArtAmerica accepts."

    # Judge the NAME, not the assembled title. The template contributes an
    # index, so "1" always survives and the title is never empty — checking
    # the whole string would pass a name that vanished completely.
    original = (original or "").strip()
    name_kept = clean_for_marketplace(original)

    if not name_kept:
        return (f"Nothing of {original!r} survives what FineArtAmerica accepts, "
                f"so the listing would be named after its number alone.")

    # NOT a letters test. 104 artists in the database are digits only — 311,
    # 112, 702, 54-40 — and those are their actual names, not damage.
    if len(name_kept) < 2:
        return f"{original!r} reduces to {name_kept!r}, which is too short to list."

    # More than half lost usually means an abbreviated name collapsing —
    # "M.I.A." to "MIA" is fine, "MØ" to "M" is not.
    if len(name_kept) < len(original) * 0.5 and len(name_kept) < 6:
        return (f"{original!r} becomes {name_kept!r} — most of the name is lost. "
                f"Edit it before listing.")
    return None


def listing_name(title: MasterTitle) -> str:
    """
    The name to put on the marketplace listing.

    ONE function, because the fallback is the whole point. A sheet that
    supplies `marketplace_title` gets it; one that does not gets the plain
    title and behaves exactly as before. Inlining `x.marketplace_title or
    x.title` at each use is how two callers end up disagreeing — which has
    happened here before, with the Chrome profile folder that one function
    defaulted and another did not, so the cleanup never ran for any account
    for months.
    """
    return (title.marketplace_title or title.title or "").strip()


def search_text(title: MasterTitle) -> str:
    """
    The words to search for. Same shape and same reason as listing_name().

    This is what the query TEMPLATE substitutes into, not the finished
    query — so a stored "Niagara Falls USA" under a template of
    "{title} at sunset" searches for "Niagara Falls USA at sunset". The
    stored text is the subject; the template is the styling.
    """
    return (title.search_query or title.title or "").strip()


def _title_vars(title: MasterTitle, poster: SavedPoster, index: int) -> dict[str, Any]:
    return {
        # the LISTING name, which is not always the name the worker reads
        "title":        listing_name(title),
        "year":         title.year or "",
        "letter":       letter_for_index(index),
        "index":        index + 1,
        "content_type": title.content_type or "",
        "external_id":  title.external_id if title.external_id is not None else "",
        "description":  title.description or "",
        "filename":     poster.filename or "",
        # A quote poster's colourway, 'W' or 'B' (SavedPoster.variant).
        "variant":      getattr(poster, "variant", None) or "",
    }


def _render(template: str, variables: dict[str, Any]) -> str:
    """
    Substitute {placeholders}. Unknown placeholders are left intact rather
    than raising, so a typo in a dashboard-edited template degrades to
    visible text instead of breaking an unattended run.
    """
    out = template or ""
    for key, value in variables.items():
        out = out.replace("{" + key + "}", str(value))
    return out


def render_remote_title(
    db: Session, title: MasterTitle, poster: SavedPoster, index: int,
    *, project: Optional[Project] = None,
) -> str:
    project = project or project_for_title(db, title)
    template = get_setting(db, "title_template", project=project)
    vars_ = _title_vars(title, poster, index)

    # ── Mark a title that is being sent AGAIN so the marketplace can't ──────
    # FAA spends a title name for the life of the account the first time it is
    # used. If a recalled title is re-sent under the SAME name, FAA silently
    # renames it "Kyoto #2", which lives at an address we never computed and
    # reads as missing for ever. So on the second send we pick the new name
    # ourselves: a plain letter, no "#", because FAA keeps the letter but the
    # marker still reads cleanly. The first send is the bare name; the second
    # is "<name> B"; the third "<name> C". poster.times_listed counts the
    # go-lives so far, so the letter is letter_for_index(times_listed).
    #
    # A plain letter is used rather than "#N" on purpose: we control the name
    # this way and never depend on FAA's own numbering, which we cannot see.
    #
    # NOTE: this appends after the template renders, so it sits OUTSIDE any
    # per-image {letter} suffix. Travel is one image per title, so the two
    # never meet. A future multi-image project would need the re-send letter
    # woven into the per-image letters instead — see the column comment.
    resend = ""
    gen = int(getattr(poster, "times_listed", 0) or 0)
    if gen >= 1:
        resend = " " + letter_for_index(gen)   # 1 → " B", 2 → " C", …

    # ── The 100-character budget belongs to the NAME, not the suffix ────────
    # FAA truncates at 100 silently. Letting it cut wherever it lands can eat
    # the " - 1994 A" that distinguishes one image from another — two listings
    # would end up with the same title and nothing to tell them apart. The
    # re-send letter is part of the suffix for the same reason: it must never
    # be the thing that gets truncated away.
    #
    # So: render the template with an empty title to measure what the suffix
    # costs, give the name whatever is left, and assemble.
    suffix_only = clean_for_marketplace(
        _render(template, {**vars_, "title": ""}) + resend,
        max_length=MARKETPLACE_TITLE_MAX)
    budget = max(8, MARKETPLACE_TITLE_MAX - len(suffix_only))

    trimmed = clean_for_marketplace(str(vars_.get("title") or ""), max_length=budget)
    return tidy_separators(
        clean_for_marketplace(_render(template, {**vars_, "title": trimmed}) + resend))


def render_keywords(
    db: Session, title: MasterTitle,
    *, project: Optional[Project] = None,
) -> str:
    """
    Marketplace keyword string. The site itself derives keywords from the
    title, so we only supply the static niche tail — matching the legacy
    behaviour of appending to whatever the form pre-filled.
    """
    project = project or project_for_title(db, title)
    return get_setting(db, "keywords_static", project=project)


# Description characters FineArtAmerica DELETES on save, swapped for plain
# ones it keeps. MEASURED 2026-12-07 (quote_engine/FAA_UPLOAD_PAGE.md "Text on
# save", artworks 72274944 and 72275025): curly quotes and the long dash were
# deleted; the straight quote and "-" survived. The node's read-back
# (worker_service/quote_products.text_fields_are_ours) compares the page with
# exactly what is sent, so the fold is done HERE, once, before sending.
_DESCRIPTION_FOLD = str.maketrans({"\u201c": '"', "\u201d": '"', "\u201e": '"',
                                   "\u2018": "'", "\u2019": "'", "\u2014": "-",
                                   "\u2013": "-", "\u2026": "..."})


def clean_description_for_marketplace(text: str) -> str:
    return (text or "").translate(_DESCRIPTION_FOLD).strip()


def render_description(
    db: Session, title: MasterTitle,
    *, project: Optional[Project] = None,
    poster: Optional[SavedPoster] = None,
) -> str:
    project = project or project_for_title(db, title)
    source = get_setting(db, "description_source", project=project)
    if source == "poster":
        # Quote posters: each colourway carries the engine's own text, then
        # the fixed brand paragraph when a brand name is set (quotes.py).
        from .quotes import brand_paragraph
        text = (getattr(poster, "description", None) or "").strip()
        brand = brand_paragraph(db, project)
        return clean_description_for_marketplace(text + ("\n\n" + brand if text and brand else ""))
    if source == "master":
        return (title.description or "").strip()
    template = get_setting(db, "description_template", project=project)
    return _render(template, {
        "title": title.title or "",
        "year": title.year or "",
        "description": title.description or "",
        "content_type": title.content_type or "",
    }).strip()


def render_process_script(db: Session, *, project: Optional[Project] = None) -> str:
    """
    The JSX the worker will run, with the dashboard's numeric settings
    substituted into the {{PLACEHOLDER}} slots. Returned to the node via the
    API so Photoshop settings stay editable without redeploying anything.
    """
    script = get_setting(db, "process_script", project=project)
    substitutions = {
        "WORK_WIDTH":      get_setting(db, "work_width", project=project),
        "OUTPUT_WIDTH":    get_setting(db, "output_width", project=project),
        "JPEG_QUALITY":    get_setting(db, "jpeg_quality", project=project),
        "SHARPEN_AMOUNT":  get_setting(db, "sharpen_amount", project=project),
        "SHARPEN_RADIUS":  get_setting(db, "sharpen_radius", project=project),
        "SHARPEN_NOISE":   get_setting(db, "sharpen_noise", project=project),
        # JSX string literal — normalise separators so a Windows-style path
        # pasted into the dashboard doesn't produce escape sequences.
        "FX_SCRIPT_PATH":  str(get_setting(db, "fx_script_path", project=project)).replace("\\", "/"),
    }
    for name, value in substitutions.items():
        script = script.replace("{{" + name + "}}", str(value))
    return script


def script_version(db: Session, *, project: Optional[Project] = None) -> str:
    """
    Short hash of the effective script. Stored on each ProcessedImage so you
    can tell which images predate an effect change and reprocess just those.
    """
    rendered = render_process_script(db, project=project)
    return hashlib.sha256(rendered.encode("utf-8")).hexdigest()[:16]


# Characters Windows refuses in a path component. Slashes are excluded too:
# a project named "Movies/TV" must not silently become two directory levels.
_PATH_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _path_token(value: str) -> str:
    """
    Make one path component out of a name the admin typed in a text box.

    Project and marketplace names go straight into a filesystem path on a
    Windows node, and the admin can name a project anything. Without this,
    a colon or a slash produces either a crash mid-batch or — worse — a file
    written somewhere nobody looks for it.

    Spaces are kept (Windows is fine with them and the folders are read by a
    human); everything Windows rejects is collapsed to a single dash.
    """
    cleaned = _PATH_UNSAFE.sub("-", (value or "").strip())
    # Trailing dots and spaces are legal to write but unopenable on Windows.
    cleaned = cleaned.rstrip(". ")
    return cleaned or "unnamed"


def storage_path_for(
    db: Session, title: MasterTitle, poster: SavedPoster,
    *, project: Optional[Project] = None, attempt: int = 1,
) -> tuple[str, str]:
    """
    Return (relative_path, filename) for a poster's processed derivative.

    Relative to the configured storage root — never absolute — so the archive
    can be remounted or moved between providers without rewriting the DB.

    ════════════════════════════════════════════════════════════════════════
    `attempt` IS IN THE FILENAME, AND THAT IS WHAT MAKES A RERUN NON-DESTRUCTIVE
    ════════════════════════════════════════════════════════════════════════
    Until 2026-09-09 this name was the same for every generation of a poster.
    The database kept the old ProcessedImage row and set `is_current = 0`,
    with a comment saying the rejected picture was "superseded, never
    deleted" — but the row's `storage_path` pointed at a file the rerun had
    just overwritten. So the ROW survived and the PICTURE did not, and the
    only reason nobody noticed is that nothing ever tried to show an old one.
    (It is also the whole reason `review_cache.clear()` had to exist.)

    The owner asked to keep every generation and pick between them, which
    that name cannot express. So attempt 2 onwards get `_v2`, `_v3` and so
    on. Attempt 1 keeps the plain name deliberately: every image already in
    the archive is an attempt 1, so nothing has to be renamed or migrated.
    """
    project = project or project_for_title(db, title)
    suffix = get_setting(db, "output_suffix", project=project)
    layout = get_setting(db, "storage_layout", project=project)

    stem, _ext = os.path.splitext(poster.filename or "image.jpg")
    version = "" if (attempt or 1) <= 1 else f"_v{int(attempt)}"
    filename = f"{stem}{suffix}{version}.jpg"

    rel = _render(layout, {
        "date":         (poster.original_save_date or local_today()).isoformat(),
        "title_folder": poster.title_folder_path or "",
        "filename":     filename,
        # {project} is the human name, not the slug — these folders are opened
        # by hand on a Windows box, and "MovieSeries" beats "tell-a-vision"
        # when you're looking for something at 1am. {project_slug} is still
        # available for anyone who wants the stable identifier.
        "project":      _path_token(project.name or project.slug),
        "project_slug": project.slug,
        "site":         _path_token(project.target_site or "unknown"),
        "username":     poster.username or "",
        "external_id":  title.external_id if title.external_id is not None else "",
    })
    return rel.replace("\\", "/"), filename


# ═════════════════════════════════════════════════════════════════════════
#  GREENLIGHT
# ═════════════════════════════════════════════════════════════════════════

# Poster states that mean "already in the pipeline". Greenlighting must never
# touch these: re-promoting a poster that is processed or uploaded would queue
# duplicate Photoshop work and duplicate marketplace listings.
IN_PIPELINE_STATES = frozenset({
    "greenlit", "processing", "processed", "uploading", "uploaded",
    "failed_processing", "failed_upload",
    # 'unusable' is terminal by admin decision. Greenlighting a date range
    # again must never drag it back in — that would silently undo a call the
    # admin made deliberately, and re-spend money to produce the same bad
    # image. Only the admin's own "return to pipeline" action reverses it.
    "unusable",
})


def greenlight_titles(
    db: Session, title_ids: Iterable[int], *, by: str, reason: str = "manual",
) -> dict[str, int]:
    """
    Promote completed titles into the pipeline.

    Decided PER POSTER, not per title. A poster is promoted only from a
    not-yet-in-pipeline state (NULL / "" / skipped); anything already greenlit,
    processing, processed, uploading or uploaded is left exactly as it is.

    Two consequences that both matter:

      * Re-running this is genuinely safe. Greenlighting a date range twice,
        or the payment hook firing on an overlapping range, cannot re-queue
        work that is already moving — so no duplicate Photoshop runs and no
        duplicate listings.

      * A title that gained a NEW poster after being greenlit still gets that
        poster picked up. An earlier version short-circuited on
        `title.greenlit_at is not None` and silently stranded those posters
        forever.

    `reason` is recorded on the title as `greenlit_source`. It used to be
    accepted and thrown away, which made "was this released because it was
    paid for, or because someone clicked the button?" unanswerable — and that
    is the one question worth asking, since a manual release can put unpaid
    work onto the marketplace.

    Returns counts of titles that had at least one poster promoted, titles
    where there was nothing left to do, and the number of posters promoted.
    """
    ids = [int(i) for i in title_ids]
    if not ids:
        return {"greenlit": 0, "skipped": 0, "posters": 0}

    # ── THE CALLER'S UNSAVED CHANGES MUST BE VISIBLE TO THE QUERY BELOW ──
    # SessionLocal runs with autoflush=False, so a title the caller has just
    # set to "complete" in memory is still "in_progress" in the database,
    # and the status filter below silently skipped it. USE MY OWN PICTURE
    # does exactly that — finish the title, then greenlight it — so every
    # pick on a title that was not already finished was never sent to
    # painting (16 of 38 on 2026-10-09; Diagnostics'
    # admin_picks_reach_painting found them). Flushing here protects every
    # caller, not only the one that was caught.
    db.flush()

    titles = (
        db.query(MasterTitle)
          .filter(MasterTitle.id.in_(ids), MasterTitle.status == "complete")
          .all()
    )

    now = datetime.utcnow()
    greenlit = skipped = poster_count = 0
    default_project_id: Optional[int] = None

    for title in titles:
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.master_title_id == title.id,
                      SavedPoster.deleted_at.is_(None))
              .all()
        )
        if not posters:
            skipped += 1
            continue

        promoted = 0
        for poster in posters:
            if poster.pipeline_status in IN_PIPELINE_STATES:
                continue          # already moving — leave it alone
            poster.pipeline_status = "greenlit"
            poster.process_attempts = 0
            poster.process_error = None
            promoted += 1

        if promoted == 0:
            # Every poster is already in the pipeline. Nothing to do, but make
            # sure the title carries a greenlight stamp so the UI is honest
            # about how it got there.
            if title.greenlit_at is None:
                title.greenlit_at = now
                title.greenlit_by = by
                title.greenlit_source = reason
            skipped += 1
            continue

        # First promotion on this title stamps it; later top-ups keep the
        # original stamp so "when was this approved" stays meaningful.
        if title.greenlit_at is None:
            title.greenlit_at = now
            title.greenlit_by = by
            title.greenlit_source = reason
        if title.project_id is None:
            if default_project_id is None:
                default_project_id = ensure_default_project(db).id
            title.project_id = default_project_id

        recompute_title_status(db, title)
        greenlit += 1
        poster_count += promoted

    return {"greenlit": greenlit, "skipped": skipped, "posters": poster_count}


def greenlight_date_range(
    db: Session, start: date, end: date, *, by: str,
    worker_id: Optional[int] = None, reason: str = "manual",
) -> dict[str, int]:
    """
    Greenlight every completed title whose save date falls in [start, end].

    Note this does NOT pre-filter on `greenlit_at IS NULL`. Deciding what to
    promote is greenlight_titles' job and it does so per poster, so passing
    already-greenlit titles through is both safe and necessary — that's how a
    title which gained a new poster gets topped up.
    """
    query = (
        db.query(MasterTitle.id)
          .filter(MasterTitle.status == "complete",
                  MasterTitle.original_save_date >= start,
                  MasterTitle.original_save_date <= end)
    )
    if worker_id:
        query = query.filter(MasterTitle.claimed_by_id == worker_id)
    return greenlight_titles(db, [r[0] for r in query.all()], by=by, reason=reason)


def awaiting_greenlight_poster_filter():
    """
    The canonical "not yet in the pipeline" predicate for live posters.

    Shared by the funnel, the greenlight queue and the title browser so all
    three agree. Poster-based rather than keyed off MasterTitle.greenlit_at,
    because a title can be greenlit and still hold a poster added afterwards.
    """
    return or_(SavedPoster.pipeline_status.is_(None),
               SavedPoster.pipeline_status == "")


# ═════════════════════════════════════════════════════════════════════════
#  PAINTING FOLLOWS YOUR K MARK (owner, 2026-10-26, v265)
# ═════════════════════════════════════════════════════════════════════════
#
# Until v265 PAYING started painting: every unflagged picture in a payment
# went to the painter at once. The owner pays every Monday for work he has
# not looked at yet (PAY AHEAD), so "not flagged" was standing in for
# "checked" — the gate asked about the mechanism instead of the fact
# (CLAUDE.md rule 8). And a picture already on its way to painting could no
# longer be swapped by the worker, so a flag raised days later was stuck.
#
# Now ONE rule, asked per picture, decides when painting starts:
#
#   * the owner has looked at THESE bytes — `reviewed_at`, the K mark on
#     Worker Images (approving a fix in Changes Requested sets it too) — at
#     least `keep_wait_min` minutes ago, so a K pressed by mistake can be
#     undone for free;
#   * it is PAID: in a payment run, or a replacement on a title that was
#     already paid ("title_paid"). Work kept mid-week waits for Monday;
#   * no open flag on it, and no unseen replacement (payments.held_for_check);
#   * its title is finished, and it is not in the pipeline already.
#
# The owner's own picks (USE MY OWN PICTURE) are never paid and need no K:
# he chose them, so they go at once — their own door greenlights them, and
# this rule catches any that door missed.
#
# Nothing here is a switch with a second edge: the rule is a QUERY, run by
# the payment and by a small loop every minute (start_release_loop), so a
# picture becomes ready the moment its last condition comes true, whatever
# made it true. `greenlight_mode` = 'manual' turns the automatic part off;
# the manual buttons on the Greenlight tab still work as an override.

RELEASE_EVERY_S = 60


def keep_wait_minutes(db: Session, project=None) -> int:
    """How long a K mark must stand before its picture is painted."""
    try:
        return max(0, int(get_setting(db, "keep_wait_min", project=project) or 0))
    except (TypeError, ValueError):
        return int(DEFAULTS["keep_wait_min"])


def greenlight_posters(db: Session, poster_ids: Iterable[int], *, by: str,
                       reason: str) -> dict[str, int]:
    """
    Promote exactly these pictures into the pipeline — per PICTURE, unlike
    greenlight_titles, which promotes every live picture on a title. A
    picture is promoted only from not-in-the-pipeline-yet, and only while
    its title is finished; the title gets the same stamp greenlight_titles
    gives it.
    """
    ids = sorted({int(i) for i in (poster_ids or [])})
    if not ids:
        return {"greenlit": 0, "skipped": 0, "posters": 0}
    db.flush()          # see greenlight_titles: autoflush is off
    posters: list = []
    for at in range(0, len(ids), 500):
        posters += (db.query(SavedPoster)
                      .filter(SavedPoster.id.in_(ids[at:at + 500]),
                              SavedPoster.deleted_at.is_(None))
                      .all())
    titles = {t.id: t for t in db.query(MasterTitle).filter(
        MasterTitle.id.in_(sorted({p.master_title_id for p in posters})),
        MasterTitle.status == "complete").all()} if posters else {}
    now = datetime.utcnow()
    promoted = skipped = 0
    touched: dict = {}
    default_project_id: Optional[int] = None
    for poster in posters:
        title = titles.get(poster.master_title_id)
        if title is None or (poster.pipeline_status or "") != "":
            skipped += 1
            continue
        poster.pipeline_status = "greenlit"
        poster.process_attempts = 0
        poster.process_error = None
        poster.claimed_at = None
        poster.claimed_by = None
        promoted += 1
        touched[title.id] = title
    for title in touched.values():
        if title.greenlit_at is None:
            title.greenlit_at = now
            title.greenlit_by = by
            title.greenlit_source = reason
        if title.project_id is None:
            if default_project_id is None:
                default_project_id = ensure_default_project(db).id
            title.project_id = default_project_id
        recompute_title_status(db, title)
    return {"greenlit": len(touched), "skipped": skipped, "posters": promoted}


def pictures_ready_to_paint(db: Session, *, as_of: Optional[datetime] = None) -> list[int]:
    """
    THE rule above, as a list of picture ids, across every project — each
    project's own `greenlight_mode` and `keep_wait_min` decide for its
    pictures (both are saved per project by the Greenlight tab). `as_of`
    lets Diagnostics ask "what was already ready an hour ago?".
    """
    from .payments import held_for_check, unpayable_reasons

    now = as_of or datetime.utcnow()
    default_pid = _default_project_id(db)
    ready: set = set()
    for project in db.query(Project).all():
        mode = get_setting(db, "greenlight_mode", project=project)
        if mode not in ("payment", "both"):
            continue
        cutoff = now - timedelta(minutes=keep_wait_minutes(db, project))
        rows = (db.query(SavedPoster.id, SavedPoster.user_id,
                         SavedPoster.added_by, SavedPoster.reviewed_at)
                  .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                  .filter(SavedPoster.deleted_at.is_(None),
                          awaiting_greenlight_poster_filter(),
                          MasterTitle.status == "complete",
                          or_(SavedPoster.reviewed_at.isnot(None),
                              SavedPoster.added_by.isnot(None)),
                          project_scope(project.id, default_project_id=default_pid))
                  .all())
        by_worker: dict = {}
        for pid, uid, added_by, seen in rows:
            if added_by:
                ready.add(pid)               # his own pick: no pay, no wait
            elif seen is not None and seen <= cutoff:
                by_worker.setdefault(uid, []).append(pid)
        for uid, ids in by_worker.items():
            why = unpayable_reasons(db, uid, ids)
            paid = {i for i in ids if why.get(i) in ("paid", "title_paid")}
            paid -= set(held_for_check(db, paid))
            ready |= paid
    return sorted(ready)


def release_kept_pictures(db: Session, *, by: str = "auto") -> dict[str, int]:
    """Send every picture the rule says is ready to painting. Commits
    nothing; the caller does."""
    ids = pictures_ready_to_paint(db)
    if not ids:
        return {"greenlit": 0, "skipped": 0, "posters": 0}
    result = greenlight_posters(db, ids, by=by, reason="kept")
    if result["posters"]:
        from .audit import log as _log
        _log(db, user=None, action="pipeline_greenlight",
             target_type="pipeline",
             details={"via": "kept", "by": by, **result, "poster_ids": ids[:200]})
    return result


_release_state: dict = {"thread": None, "last_run": None, "last_error": None,
                        "released": 0}


def release_loop_health() -> dict:
    """What the minute loop last did — read by Diagnostics."""
    t = _release_state["thread"]
    return {"alive": bool(t and t.is_alive()),
            "last_run": _release_state["last_run"],
            "last_error": _release_state["last_error"],
            "released": _release_state["released"]}


def start_release_loop() -> None:
    """Run release_kept_pictures once a minute, for ever (idempotent)."""
    import logging
    import threading
    import time

    t = _release_state["thread"]
    if t is not None and t.is_alive():
        return
    log = logging.getLogger("uvicorn.error")

    def _loop():
        from .db import SessionLocal
        while True:
            db = SessionLocal()
            try:
                result = release_kept_pictures(db)
                db.commit()
                _release_state["last_error"] = None
                if result["posters"]:
                    _release_state["released"] += result["posters"]
                    log.info("Sent %d kept picture(s) to painting", result["posters"])
            except Exception as e:                       # noqa: BLE001
                db.rollback()
                # Kept, not only logged: an error written to a log on the
                # server does not exist for the owner (CLAUDE.md rule 8).
                _release_state["last_error"] = f"{type(e).__name__}: {e}"
                log.error("Releasing kept pictures failed: %s", e)
            finally:
                db.close()
                _release_state["last_run"] = datetime.utcnow()
            time.sleep(RELEASE_EVERY_S)

    t = threading.Thread(target=_loop, name="kept-picture-release", daemon=True)
    t.start()
    _release_state["thread"] = t


# ── Taking a picture back out, when it changes before it is painted ──────
#
# A picture QUEUED for painting is pulled back when the owner un-presses K
# or flags it, so nothing is spent on a picture about to change. And a
# picture PAINTED but not yet approved may still be swapped by the worker:
# the painting leaves Approve Artwork and the new picture waits for a K.
# Anything being painted this minute, approved, uploading or listed stays
# put — a node holds it, or a listing points at it (RECALL first).

_CHANGEABLE_STATES = ("", "skipped", "greenlit", "failed_processing",
                      "failed_upload", "unusable")


def picture_can_change(db: Session, sp) -> bool:
    """May this picture still be swapped, replaced or deleted by the worker?"""
    # The STATE decides, never times_listed: a RECALLED picture has its
    # state reset on purpose so the worker can redo it.
    status = sp.pipeline_status or ""
    # A PICTURE THAT IS LIVE ON THE MARKETPLACE NEVER CHANGES FROM HERE
    # (v266). Since step 2, a live poster can be repainted (REPAINT on one
    # of the 417 being swapped), which puts it back to 'greenlit' for a
    # while — and the state alone would then let the worker delete the
    # picture behind a real listing. A RECALL deletes the upload rows, so a
    # recalled picture is still free to change, as before.
    if has_live_listing(db, sp.id):
        return False
    if status in _CHANGEABLE_STATES:
        return True
    if status == "processed":
        approved = (db.query(ProcessedImage.id)
                      .filter(ProcessedImage.saved_poster_id == sp.id,
                              ProcessedImage.review_status == "approved")
                      .first())
        return approved is None
    return False


def take_out_of_pipeline(db: Session, sp) -> bool:
    """
    Undo a picture's place in the pipeline before it changes: queued or
    painted-not-approved goes back to not-greenlit, and its paintings leave
    Approve Artwork. The update is CONDITIONAL on the state just read, so a
    painter claiming the picture in the same instant wins and this returns
    False rather than yanking work out from under it. Commits nothing.
    """
    status = sp.pipeline_status or ""
    if status in ("", "skipped", "unusable"):
        return True
    if not picture_can_change(db, sp):
        return False
    changed = (db.query(SavedPoster)
                 .filter(SavedPoster.id == sp.id,
                         SavedPoster.pipeline_status == sp.pipeline_status)
                 .update({SavedPoster.pipeline_status: None,
                          SavedPoster.process_attempts: 0,
                          SavedPoster.process_error: None,
                          SavedPoster.claimed_at: None,
                          SavedPoster.claimed_by: None},
                         synchronize_session=False))
    if changed != 1:
        return False
    db.expire(sp, ["pipeline_status", "process_attempts", "process_error",
                   "claimed_at", "claimed_by"])
    for pi in (db.query(ProcessedImage)
                 .filter(ProcessedImage.saved_poster_id == sp.id,
                         ProcessedImage.is_current == 1).all()):
        pi.is_current = 0
        if (pi.review_status or "") in WAITING_REVIEW_STATES:
            pi.review_status = "superseded"
    title = db.query(MasterTitle).filter_by(id=sp.master_title_id).first()
    if title is not None:
        recompute_title_status(db, title)
    return True


# The review words that mean "somebody is still waiting on this row": the
# admin ('pending', 'held') or step 2 ('step2', and 'step2_failed' — parked on
# Needs Attention for a RETRY). Every door that takes a
# picture away sets these aside — ONE tuple, so the step-2 word added in
# v266 cannot be forgotten by a door that only knew the first two.
WAITING_REVIEW_STATES = ("pending", "held", "step2", "step2_failed")


def has_live_listing(db: Session, poster_id: int) -> bool:
    """Has this picture gone live on a marketplace (an 'uploaded' row)?"""
    return db.query(UploadTracking.id).filter(
        UploadTracking.saved_poster_id == poster_id,
        UploadTracking.status == "uploaded").first() is not None


# ═════════════════════════════════════════════════════════════════════════
#  STEP 1 / STEP 2 (v266)
# ═════════════════════════════════════════════════════════════════════════

def step2_active(db: Session, project: Optional[Project]) -> bool:
    """
    Does a new painting in this project go on to step 2 instead of to the
    owner? Needs the review gate too: step 2's result is what he approves,
    and with no gate there is nobody to approve it.
    """
    if project is None or not project.has_review_gate:
        return False
    return bool(get_setting(db, "step2_enabled", project=project)) \
        and review_gate_enabled(db, project)


def step1_open(db: Session, project: Optional[Project]) -> bool:
    """Is Step 1 painting switched on? Off = only pictures named by hand."""
    return bool(get_setting(db, "step1_enabled", project=project))


def batch_enabled(db: Session, project: Optional[Project]) -> bool:
    return bool(get_setting(db, "openai_batch_enabled", project=project))


def waiting_for_step2(db: Session, project: Project):
    """
    Query: the current PAINTINGS waiting for step 2 in this project — the
    step-2 queue. In flight at OpenAI or not; ai_batches tells those apart.
    One spelling, read by the sender, the counts and Diagnostics.
    """
    return (db.query(ProcessedImage)
              .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.project_id == project.id,
                      ProcessedImage.is_current == 1,
                      ProcessedImage.review_status == "step2",
                      SavedPoster.deleted_at.is_(None),
                      SavedPoster.pipeline_status.in_(("processed", "uploaded"))))


def painted_before_step2(db: Session, project: Project):
    """
    Query: current PAINTINGS made before step 2 existed (or before it was
    switched on) that have never been through it — the catch-up pile the
    owner sends on with one button. Waiting for him ('pending'), left for
    Photoshop ('held'), or already approved — waiting to upload, or LIVE
    (the 417, which the owner deletes and re-uploads — see relist_listing).
    """
    return (db.query(ProcessedImage)
              .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
              .filter(ProcessedImage.project_id == project.id,
                      ProcessedImage.is_current == 1,
                      or_(ProcessedImage.stage.is_(None), ProcessedImage.stage == 1),
                      ProcessedImage.review_status.in_(("pending", "held", "approved")),
                      SavedPoster.deleted_at.is_(None),
                      SavedPoster.pipeline_status.in_(("processed", "uploaded"))))


def send_painted_to_step2(db: Session, project: Project, *, by: str) -> int:
    """
    The one-click catch-up: every painting in `painted_before_step2` is
    marked 'step2', so the next pass sends it to the flatten. Commits nothing.

    An APPROVED painting may already have an upload row waiting. That row is
    DELETED: it never went anywhere, approving the step-2 result creates a
    fresh one (ensure_upload_rows), and a row left behind would sit in every
    "N to upload" count on the site as a queue that cannot move. (The
    uploader also refuses any row whose picture is not the approved current
    one — see claim_upload_batch — so even a missed row could not send the
    painting.) A LIVE one keeps its 'uploaded' row untouched; the live
    listing keeps its old picture until the owner deletes it on the
    marketplace and presses RE-UPLOAD (relist_listing, v289).
    """
    n = 0
    for pi in painted_before_step2(db, project).all():
        pi.review_status = "step2"
        pi.step2_attempts = 0
        pi.step2_error = None
        # A RE-UPLOAD of a deleted listing (v289) is not deleted: it waits
        # for the step-2 picture as 'relist', keeping its place at the front.
        (db.query(UploadTracking)
           .filter(UploadTracking.saved_poster_id == pi.saved_poster_id,
                   UploadTracking.status.in_(("pending", "failed")),
                   UploadTracking.relisted_at.isnot(None))
           .update({UploadTracking.status: RELIST_WAITING},
                   synchronize_session=False))
        (db.query(UploadTracking)
           .filter(UploadTracking.saved_poster_id == pi.saved_poster_id,
                   UploadTracking.status.in_(("pending", "failed")),
                   UploadTracking.relisted_at.is_(None))
           .delete(synchronize_session=False))
        n += 1
    return n


def restore_live_status(db: Session, poster: SavedPoster) -> None:
    """
    A LIVE poster that went round again (a repaint of one of the 417) comes
    back as 'processed' from the painter. Once its new picture is approved
    it is still live on the marketplace (with its OLD picture — the swap was
    given up in v289), so its state says so again.
    """
    if (poster.pipeline_status or "") in ("processed", "greenlit") \
            and has_live_listing(db, poster.id):
        rows = db.query(UploadTracking.status).filter(
            UploadTracking.saved_poster_id == poster.id).all()
        if rows and all(s in ("uploaded", "skipped", "removed") for (s,) in rows):
            poster.pipeline_status = "uploaded"


def pull_back_pictures(db: Session, posters) -> int:
    """Take back pictures that are only QUEUED for painting (greenlit, not
    yet claimed). Used when the owner un-presses K or flags a picture.
    Returns how many came back. Commits nothing."""
    back = 0
    for sp in posters or []:
        if sp is not None and (sp.pipeline_status or "") == "greenlit":
            if take_out_of_pipeline(db, sp):
                back += 1
    return back


def ungreenlight_titles(db: Session, title_ids: Iterable[int]) -> int:
    """
    Pull titles back out of the pipeline. Only affects images that haven't
    been processed yet — anything already in storage or uploaded stays put,
    because un-greenlighting is a scheduling decision, not a retraction.
    """
    ids = [int(i) for i in title_ids]
    if not ids:
        return 0

    titles = db.query(MasterTitle).filter(MasterTitle.id.in_(ids)).all()
    affected = 0
    for title in titles:
        posters = (
            db.query(SavedPoster)
              .filter(SavedPoster.master_title_id == title.id,
                      SavedPoster.pipeline_status.in_(("greenlit", "failed_processing")))
              .all()
        )
        for poster in posters:
            poster.pipeline_status = None
            poster.claimed_at = None
            poster.claimed_by = None
        title.greenlit_at = None
        title.greenlit_by = None
        recompute_title_status(db, title)
        affected += 1
    return affected


# ═════════════════════════════════════════════════════════════════════════
#  STATUS ROLLUP
# ═════════════════════════════════════════════════════════════════════════

# Order matters: the rollup reports the least-advanced meaningful stage so
# the dashboard shows work as "processing" until every image is past it.
_STAGE_ORDER = [
    "failed_processing", "failed_upload", "greenlit", "processing",
    "processed", "uploading", "uploaded",
    # Last: a title only reads "unusable" when nothing else is left on it.
    # Missing, a title whose picture was retired read "partial" (v287).
    "unusable",
]


def recompute_title_status(db: Session, title: MasterTitle) -> Optional[str]:
    """
    Refresh MasterTitle.pipeline_status from its live posters.

    This is a denormalized convenience for listing thousands of titles; the
    per-poster rows remain authoritative. Call it after any mutation that
    changes a poster's stage.

    The flush is REQUIRED, not defensive. SessionLocal is configured with
    `autoflush=False`, so the query below would otherwise read the pre-change
    values still in the database and compute a status from stale data. Callers
    normally invoke this immediately after assigning poster.pipeline_status in
    memory — without the flush, greenlighting a title left every poster
    correctly marked but the title's rollup reset to NULL, which made the
    Pipeline tab show freshly-greenlit work as "not greenlit".
    """
    db.flush()

    statuses = [
        s for (s,) in
        db.query(SavedPoster.pipeline_status)
          .filter(SavedPoster.master_title_id == title.id,
                  SavedPoster.deleted_at.is_(None))
          .all()
    ]
    active = [s for s in statuses if s and s != "skipped"]

    if not active:
        title.pipeline_status = None
        return None

    if all(s == "uploaded" for s in active):
        title.pipeline_status = "uploaded"
    elif any(s and s.startswith("failed") for s in active):
        title.pipeline_status = "failed"
    else:
        for stage in _STAGE_ORDER:
            if stage in active:
                title.pipeline_status = stage
                break
        else:
            title.pipeline_status = "partial"

    return title.pipeline_status


# ═════════════════════════════════════════════════════════════════════════
#  WORK DISPATCH — Photoshop stage
# ═════════════════════════════════════════════════════════════════════════

def release_claims_for_node(db: Session, node_name: str) -> dict[str, int]:
    """
    Release EVERY batch claim held by one named node, right now.

    For the node's first hello after starting: a process that has just begun
    cannot still be running a batch it claimed before, so its posters go back
    to 'greenlit' and its upload rows back to 'pending' immediately instead
    of waiting out the reaper's timeout.

    The v1.27.0 handshake fix did exactly this for PIPELINE JOBS and left the
    batch claims to the reaper — the same one-of-two-siblings gap as the
    reaper's own liveness check. Reviewed 2026-08-27. With `claim_timeout_min`
    at 45, every one of the 65 restarts in the August logs left up to 45
    minutes of claimed work sitting still; jobs were freed in seconds while
    batches waited.

    Same resets as the reaper, in one place, so the two paths cannot drift.
    """
    posters = (
        db.query(SavedPoster)
          .filter(SavedPoster.pipeline_status == "processing",
                  SavedPoster.claimed_by == node_name)
          .all()
    )
    for poster in posters:
        poster.pipeline_status = "greenlit"
        poster.claimed_at = None
        poster.claimed_by = None

    rows = (
        db.query(UploadTracking)
          .filter(UploadTracking.status == "uploading",
                  UploadTracking.claimed_by == node_name)
          .all()
    )
    for row in rows:
        row.status = "pending"
        row.claimed_at = None
        row.claimed_by = None

    return {"posters": len(posters), "uploads": len(rows)}


def live_claim_nodes(db: Session, cutoff: datetime) -> set[str]:
    """
    The nodes that finished something since `cutoff`: an upload stamped
    `uploaded_at`, or a picture it painted (`ProcessedImage.created_at`).
    Why both signals, and why liveness rather than claim age: see the long
    comment in `reap_stale_claims`. ONE definition, shared by the reaper and
    by every screen that calls a claim "stale", so a screen can never call
    work abandoned that the reaper (rightly) leaves alone. MEASURED
    2026-12-08: the "Claimed but not finished" list showed a whole upload
    batch as stale while the node was listing a quote every ~3½ minutes,
    and the owner released 26 working rows from it.
    """
    # An upload or a failed upload the node reported: both are work, and a
    # run failing three in a row is alive. The node's name is kept on the
    # row by report_uploaded / report_upload_failure for exactly this.
    return {
        name for (name,) in
        db.query(UploadTracking.claimed_by)
          .filter(UploadTracking.claimed_by.isnot(None),
                  or_(UploadTracking.uploaded_at >= cutoff,
                      UploadTracking.failed_at >= cutoff))
          .distinct().all()
        if name
    } | {
        name for (name,) in
        db.query(ProcessedImage.processed_by)
          .filter(ProcessedImage.processed_by.isnot(None),
                  ProcessedImage.created_at >= cutoff)
          .distinct().all()
        if name
    }


def claim_is_stale(claimed_at: Optional[datetime], claimed_by: Optional[str],
                   cutoff: datetime, live: set[str]) -> bool:
    """A claim older than the timeout whose node has gone quiet: the exact
    test `reap_stale_claims` applies before it frees a row."""
    return bool(claimed_at and claimed_at < cutoff and claimed_by not in live)


def release_node_leftovers(db: Session, node: str) -> int:
    """
    Put back in the queue the uploads this node still holds as "uploading"
    when it asks for a NEW batch.

    Safe because of two facts about the node (worker_service), both RULE
    while that code stays the same: it runs one upload batch at a time
    (`agent.run_upload_stage` is a plain loop, no threads), and `run_batch`
    sends every unsent receipt BEFORE it claims and refuses to claim while
    any is left. So at claim time everything the node listed is reported,
    and a row still "uploading" under its name is one its last run never
    reached.

    Why it is needed: a run that stops early (3 failures in a row, a
    sign-out) leaves the rest of its batch "uploading". The node stays
    alive, so `reap_stale_claims` rightly never frees them, and they sat
    until somebody pressed RELEASE (MEASURED 2026-12-08, quotes: 26 rows).
    Attempts are untouched, like every other release.
    """
    rows = (db.query(UploadTracking)
              .filter(UploadTracking.status == "uploading",
                      UploadTracking.claimed_by == node).all())
    for row in rows:
        row.status = "pending"
        row.claimed_at = None
        row.claimed_by = None
        poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
        if poster is not None and poster.pipeline_status == "uploading":
            poster.pipeline_status = "processed"
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                recompute_title_status(db, title)
    if rows:
        from .audit import log as log_activity
        log_activity(db, user=None, action="upload_leftovers_returned",
                     target_type="pipeline",
                     details={"node": node, "uploads": len(rows),
                              "tracking_ids": [r.id for r in rows]})
    return len(rows)


def reap_stale_claims(db: Session) -> dict[str, int]:
    """
    Release work claimed by a node that never reported back (crash, reboot,
    network drop). Without this a dead node's claims would block the queue
    forever. Runs before every dispatch, so recovery needs no intervention.
    """
    timeout = int(get_setting(db, "claim_timeout_min"))
    cutoff = datetime.utcnow() - timedelta(minutes=timeout)

    # ── A LONG BATCH IS NOT AN ABANDONED ONE, EITHER ────────────────────
    #
    # The same mistake the jobs section below already documents, on the two
    # tables above it. `claimed_at` is when the batch STARTED. A batch that
    # takes longer than the timeout gets its remaining items released while
    # the node is actively working on them, and the next claim can hand the
    # same rows out again — which for an upload means a duplicate listing
    # on a real marketplace.
    #
    # MEASURED 2026-08-27 from 13 days of node logs: an upload takes a
    # median of 16-22 seconds, a p90 of 55-59 seconds, and outliers of five
    # to nine minutes appear on every single day. `upload_batch_size` is 40.
    # At p90 that is 37 minutes of a 45-minute timeout, and one outlier
    # tips it over.
    #
    # Liveness is the last thing the NODE said, not when it started. Every
    # item it finishes leaves a stamped, node-attributed row — `uploaded_at`
    # on the tracking row for uploads, and a ProcessedImage carrying
    # `processed_by` and `created_at` for Photoshop work — so a node working
    # steadily through a long batch is visibly alive even though the item in
    # its hand is not.
    #
    # BOTH signals, deliberately. The first version of this fix read only
    # `uploaded_at`, while its own comment claimed processing counted too —
    # so a node mid-Photoshop-batch, having uploaded nothing for 45 minutes
    # because it was busy PAINTING, was invisible to the very check meant to
    # protect it, and its remaining posters were released mid-stride. The
    # same half-fix shape as the jobs reaper before it: reviewed 2026-08-27,
    # one day after shipping, by asking what evidence each work type leaves.
    live_nodes = live_claim_nodes(db, cutoff)

    posters = [
        p for p in db.query(SavedPoster)
                     .filter(SavedPoster.pipeline_status == "processing",
                             SavedPoster.claimed_at.isnot(None),
                             SavedPoster.claimed_at < cutoff).all()
        if p.claimed_by not in live_nodes
    ]
    for poster in posters:
        poster.pipeline_status = "greenlit"
        poster.claimed_at = None
        poster.claimed_by = None

    rows = [
        r for r in db.query(UploadTracking)
                     .filter(UploadTracking.status == "uploading",
                             UploadTracking.claimed_at.isnot(None),
                             UploadTracking.claimed_at < cutoff).all()
        if r.claimed_by not in live_nodes
    ]
    for row in rows:
        row.status = "pending"
        row.claimed_at = None
        row.claimed_by = None

    # ── A LONG JOB IS NOT AN ABANDONED ONE ──────────────────────────────
    #
    # This compared `started_at` against the timeout, so any job running
    # longer than 45 minutes was declared abandoned no matter how healthily
    # it was working. Switching a TeePublic account's designs off takes
    # about an hour — measured — and reports once per design, so at minute
    # 45 a job with 8 designs left was killed mid-stride. Those 8 were then
    # handed out again and came back "already inactive".
    #
    # Liveness is now the last thing the job SAID. `started_at` is only the
    # fallback for a job that has not managed to say anything at all, which
    # is the case this check was actually written for: a node that died
    # between claiming and starting.
    jobs = [
        j for j in db.query(PipelineJob)
                     .filter(PipelineJob.status == "running").all()
        if (j.last_report_at or j.started_at or datetime.utcnow()) < cutoff
    ]
    for job in jobs:
        job.status = "error"
        job.error = ("Abandoned — the worker node stopped reporting for "
                     f"{timeout} minutes.")
        job.finished_at = datetime.utcnow()

    return {"posters": len(posters), "uploads": len(rows), "jobs": len(jobs)}


def claim_process_batch(
    db: Session, *, node: str, limit: Optional[int] = None,
    project_id: Optional[int] = None,
) -> list[dict[str, Any]]:
    """
    Hand a worker node its next Photoshop batch and mark those posters
    claimed in the same transaction.

    Ordering is oldest-save-date-first so the backlog drains chronologically
    and a title's images stay together.
    """
    reap_stale_claims(db)
    project = resolve_project(db, project_id)

    # Drained or halted: hand out nothing. Work already claimed is NOT
    # recalled — the node finishes what it holds and reports back, which is
    # the whole point of draining rather than stopping.
    if not intake_open(db, project):
        return []

    limit = limit or int(get_setting(db, "process_batch_size", project=project))
    max_attempts = int(get_setting(db, "process_max_attempts", project=project))

    # ── The node only does Photoshop ────────────────────────────────────
    #
    # This filter is not an optimisation, it is a correctness fix. Without
    # it the Windows node claimed GREENLIT work from EVERY active project,
    # including ones whose processor is 'gpt' — so MUSIK images were opened
    # in Photoshop, run through the movie project's JSX, and filed under
    # fineartamerica/GR(Movie&Series)/processed/.
    #
    # Worse, gpt_worker was claiming the same rows from the other side, so
    # the two stages raced for them.
    #
    # Asking the PROJECT what its processor is keeps this correct for
    # project three without another edit here.
    if project_id and project.processor not in NODE_PROCESSORS:
        return []

    def pending_query(only_project: Optional[int]):
        q = (
            db.query(SavedPoster, MasterTitle)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .filter(SavedPoster.deleted_at.is_(None),
                      SavedPoster.process_attempts < max_attempts,
                      or_(SavedPoster.pipeline_status == "greenlit",
                          SavedPoster.pipeline_status == "failed_processing"))
        )
        if only_project:
            # NULL project_id belongs to the default project only. Without
            # the second argument every project's dispatcher would pick up
            # the 101,605 unassigned movie rows — a celebrity node would be
            # handed movie posters and upload them to the wrong account.
            q = q.filter(project_scope(only_project,
                                       default_project_id=_default_project_id(db)))
        return q.order_by(SavedPoster.original_save_date.asc(),
                          MasterTitle.external_id.asc().nullslast(),
                          SavedPoster.id.asc())

    if project_id:
        # Node pinned to one project — no sharing to do.
        rows = pending_query(project_id).limit(limit).all()
    else:
        # ── Share the batch between projects that have work ─────────────
        #
        # Taking the globally oldest images looks fair but isn't: a large older
        # backlog in one niche blocks every newer niche entirely until it
        # drains. Instead each project with pending work gets a slice of the
        # batch, sized by its process_weight, and stays oldest-first within its
        # own slice.
        #
        # With a single project this is identical to the simple query above.
        active = [
            p for p in db.query(Project)
                         .filter(Project.is_active == 1,
                                 Project.processor.in_(NODE_PROCESSORS))
                         .all()
            if pending_query(p.id).limit(1).first() is not None
        ]

        # ── A batch may only mix projects that run the SAME script ──────
        #
        # The node fetches one script per batch and rewrites its local .jsx
        # when the version changes. Handing it images from two projects with
        # different scripts would silently process half of them with the
        # wrong effect — and the output would look plausible, which is the
        # worst kind of wrong.
        #
        # Today every Photoshop project shares one script, so this changes
        # nothing. It becomes load-bearing the moment a second one has its
        # own effect, which is exactly when nobody would think to check.
        if len(active) > 1:
            # Compared as RENDERED, not as the stored template. Two projects
            # can share one script and still differ in output width or
            # sharpening, and those are substituted in at render time — so
            # the template being equal proves nothing.
            lead_script = render_process_script(db, project=active[0])
            active = [
                p for p in active
                if render_process_script(db, project=p) == lead_script
            ]

        if not active:
            # NOTHING for a node to do. Returned explicitly, because the
            # obvious-looking `pending_query(None)` means "do not filter by
            # project at all" — so an empty list of eligible projects became
            # a query over EVERY project, and the node was handed the GPT
            # project's queue the moment Photoshop ran out of work.
            #
            # "No projects match" and "no project specified" are opposite
            # instructions that looked identical at the call site.
            rows = []
        elif len(active) == 1:
            rows = pending_query(active[0].id).limit(limit).all()
        else:
            total_weight = sum(max(1, p.process_weight or 1) for p in active)
            rows = []
            for index, proj in enumerate(active):
                weight = max(1, proj.process_weight or 1)
                # Everyone with work gets at least one slot, so a low-weight
                # project can never be starved outright.
                share = max(1, round(limit * weight / total_weight))
                # Last project mops up the remainder, so rounding never leaves
                # the batch short.
                if index == len(active) - 1:
                    share = max(1, limit - len(rows))
                if len(rows) >= limit:
                    break
                share = min(share, limit - len(rows))
                rows.extend(pending_query(proj.id).limit(share).all())

    now = datetime.utcnow()
    batch: list[dict[str, Any]] = []

    for poster, title in rows:
        poster.pipeline_status = "processing"
        poster.claimed_at = now
        poster.claimed_by = node
        # The path must come from the project THIS TITLE belongs to, not from
        # the batch-level `project`. That one is resolve_project(None) when a
        # node asks for shared work, which is the DEFAULT project — so every
        # image in a mixed batch was filed under the movie project's folder
        # regardless of where it came from.
        row_project = project_for_title(db, title)
        rel_path, filename = storage_path_for(db, title, poster, project=row_project)
        batch.append({
            "poster_id":     poster.id,
            "master_id":     title.id,
            "external_id":   title.external_id,
            "title":         title.title,
            "year":          title.year,
            "source_url":    f"/api/pipeline/source/{poster.id}",
            "source_filename": poster.filename,
            "storage_path":  rel_path,
            "output_filename": filename,
            "attempt":       poster.process_attempts + 1,
        })
        recompute_title_status(db, title)

    return batch


def report_processed(
    db: Session, *, poster_id: int, node: str, storage_path: str,
    filename: str, file_size: Optional[int] = None,
    width: Optional[int] = None, height: Optional[int] = None,
    duration_ms: Optional[int] = None, version: Optional[str] = None,
) -> ProcessedImage:
    """
    Record a successful Photoshop run and advance the poster to `processed`.

    Supersedes any previous derivative (is_current=0) rather than deleting
    it, so a reprocess keeps the audit trail and you can tell what changed.
    Also seeds pending upload rows for every enabled account in the project,
    which is what makes a new marketplace account automatically pick up the
    whole back catalogue.
    """
    poster = db.query(SavedPoster).filter_by(id=poster_id).first()
    if poster is None:
        raise ValueError(f"Poster {poster_id} not found")

    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    project = project_for_title(db, title) if title else ensure_default_project(db)

    db.query(ProcessedImage).filter(
        ProcessedImage.saved_poster_id == poster_id,
        ProcessedImage.is_current == 1,
    ).update({"is_current": 0}, synchronize_session=False)

    processed = ProcessedImage(
        saved_poster_id=poster_id,
        project_id=project.id,
        storage_path=storage_path,
        filename=filename,
        file_size=file_size,
        output_width=width,
        output_height=height,
        script_version=version or script_version(db, project=project),
        processed_by=node,
        duration_ms=duration_ms,
        is_current=1,
    )
    db.add(processed)
    db.flush()

    poster.pipeline_status = "processed"
    poster.process_error = None
    poster.claimed_at = None
    poster.claimed_by = None

    if title:
        ensure_upload_rows(db, poster=poster, title=title,
                           processed=processed, project=project)
        recompute_title_status(db, title)

    return processed


def report_process_failure(
    db: Session, *, poster_id: int, node: str, error: str,
) -> None:
    """
    Record a Photoshop failure. The poster goes to `failed_processing`, which
    the dispatcher retries until `process_max_attempts`; past that it stays
    put and surfaces in the dashboard's failure list for a human look.
    """
    poster = db.query(SavedPoster).filter_by(id=poster_id).first()
    if poster is None:
        return

    poster.process_attempts = (poster.process_attempts or 0) + 1
    poster.process_error = (error or "")[:4000]
    poster.pipeline_status = "failed_processing"
    poster.claimed_at = None
    poster.claimed_by = None

    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    if title:
        recompute_title_status(db, title)


# ═════════════════════════════════════════════════════════════════════════
#  WORK DISPATCH — Upload stage
# ═════════════════════════════════════════════════════════════════════════

def ensure_upload_rows(
    db: Session, *, poster: SavedPoster, title: MasterTitle,
    processed: Optional[ProcessedImage] = None,
    project: Optional[Project] = None,
) -> list[UploadTracking]:
    """
    Make sure a pending UploadTracking row exists for each enabled account in
    the project.

    This is the account-recovery mechanism: add a fresh account after a ban
    and every processed image gains a pending row for it, with no
    reprocessing and no manual reconciliation.
    """
    project = project or project_for_title(db, title)
    accounts = [a for a in accounts_for_project(db, project.id) if a.is_enabled]
    if not accounts:
        return []

    if processed is None:
        processed = (
            db.query(ProcessedImage)
              .filter(ProcessedImage.saved_poster_id == poster.id,
                      ProcessedImage.is_current == 1)
              .first()
        )

    # Index of this poster within its title decides the A/B/C suffix. Derived
    # from creation order over live posters so it is stable across reruns.
    siblings = [
        pid for (pid,) in
        db.query(SavedPoster.id)
          .filter(SavedPoster.master_title_id == title.id,
                  SavedPoster.deleted_at.is_(None))
          .order_by(SavedPoster.created_at.asc(), SavedPoster.id.asc())
          .all()
    ]
    index = siblings.index(poster.id) if poster.id in siblings else 0

    created: list[UploadTracking] = []
    for account in accounts:
        existing = (
            db.query(UploadTracking)
              .filter_by(saved_poster_id=poster.id, account_id=account.id)
              .first()
        )
        if existing is not None:
            # Keep the derivative pointer fresh after a reprocess, but never
            # resurrect a row that already succeeded or was deliberately skipped.
            if processed is not None and existing.status in ("pending", "failed"):
                existing.processed_image_id = processed.id
            # A deleted listing waiting for its new picture (v289,
            # relist_listing): this release IS that picture, so it joins the
            # upload queue now — at the front, by its relisted_at.
            if existing.status == RELIST_WAITING:
                existing.status = "pending"
                existing.attempts = 0
                if processed is not None:
                    existing.processed_image_id = processed.id
            continue

        row = UploadTracking(
            saved_poster_id=poster.id,
            processed_image_id=processed.id if processed else None,
            account_id=account.id,
            project_id=project.id,
            target_site=account.target_site,
            remote_title=render_remote_title(db, title, poster, index, project=project),
            letter_index=index,
            status="pending",
        )
        db.add(row)
        created.append(row)

    return created


def uploads_today(db: Session, account_id: int, *,
                  now: Optional[datetime] = None) -> int:
    """
    Confirmed uploads for an account since midnight Nairobi (APP_TZ) — the
    number the daily limit applies to. `now` is naive UTC, like every
    stored time.

    DECIDED 2026-12-09 (v331), the owner: "Use nairobi time", "a new day
    typa reset". From uploading by hand he knows FineArtAmerica allows the
    next 100 the next morning, whatever time the day before's went up. The
    rolling 24 hours (v293-v330) held Inner Eye Press's second day at 5,
    because the first day's 95 went up in the afternoon.

    v293 left a calendar day because the old one compared the Nairobi date
    with UTC times, so 00:00-03:00 Nairobi counted nothing (`MEASURED
    2026-11-05`). `utc_start_of_local_day` is the converted midnight, so
    that cannot recur; `tools/test_upload_limit_24h.py` guards it.
    """
    now = now or datetime.utcnow()
    since = utc_start_of_local_day(to_local(now).date())
    return (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.account_id == account_id,
                  UploadTracking.status == "uploaded",
                  UploadTracking.uploaded_at >= since)
          .scalar() or 0
    )


def upload_gap_state(db: Session, account: UploadAccount) -> dict:
    """
    Must this account WAIT before it may start uploading again?

    ════════════════════════════════════════════════════════════════════════
    WHY THIS EXISTS — the owner, 2026-09-09
    ════════════════════════════════════════════════════════════════════════
    His words: *"I am finding out that the FAA upload limit is not exactly 24
    hours."* The daily cap in `account_quota` counted uploads on a CALENDAR
    day and reset at local midnight. If FineArtAmerica's own allowance
    resets some interval after your last upload instead, then a midnight
    reset is the wrong shape entirely: it can let a second batch go at
    00:01 when their clock has not turned over yet. (v293-v330 the cap
    counted the last 24 hours; since v331 it counts from midnight Nairobi again, converted properly. This gap still adds a wait on top.)

    So this is a plain gap. An account may not begin a new batch until N
    hours have passed since the last design it got onto the marketplace.
    OFF by default, because the interval is a guess until he measures it.

    ════════════════════════════════════════════════════════════════════════
    IT GATES THE CLAIM, NOT EACH DESIGN, AND THAT IS THE WHOLE DESIGN
    ════════════════════════════════════════════════════════════════════════
    Read literally, "wait N hours after the last design" would mean ONE
    design every twelve hours, because each upload restarts the clock. What
    is wanted is a gap between BATCHES, so this is asked once, in
    `claim_upload_batch`, when a batch is handed out. A batch already
    claimed runs to the end.

    ════════════════════════════════════════════════════════════════════════
    IT SITS BESIDE THE DAILY CAP, IT DOES NOT REPLACE IT
    ════════════════════════════════════════════════════════════════════════
    Both must pass. That means switching this on can only ever make the
    account upload LESS, never more — wrong in the cheap direction, which
    matters because the expensive direction is a marketplace account being
    closed. If it should REPLACE the cap instead, that is a one-line change
    in `claim_upload_batch` and a deliberate decision, not a default.

    ════════════════════════════════════════════════════════════════════════
    DERIVED, NEVER STORED
    ════════════════════════════════════════════════════════════════════════
    Nothing is written down and nothing is toggled. This reads the clock and
    the last upload and answers fresh every time, exactly like the quiet
    window. A stored "waiting until" would be a second edge somebody has to
    clear, and a lost edge leaves uploading dead while everything looks
    fine.

    Returns, always the same shape so the screen never has to guess:
        on           the gap is switched on at all
        hours        the configured gap
        last_at      last confirmed upload (UTC), or None
        ready_at     when it may go again (UTC), or None
        waiting      True only when it is on AND not yet ready
        minutes_left whole minutes still to wait, 0 when not waiting
    """
    out = {"on": False, "hours": 0.0, "last_at": None, "ready_at": None,
           "waiting": False, "minutes_left": 0}

    # `upload_gap_enabled` is declared as a real bool in DEFAULTS, so
    # `_coerce` hands one back and no parsing is needed here.
    if not get_setting(db, "upload_gap_enabled"):
        return out
    try:
        hours = float(get_setting(db, "upload_gap_hours") or 0)
    except (TypeError, ValueError):
        hours = 0.0
    # A gap of zero is the same as off. Refusing to treat it as "wait for
    # ever" is the `daily_limit` lesson: a zero somebody typed must mean the
    # harmless thing, not the catastrophic one.
    if hours <= 0:
        return out

    out["on"] = True
    out["hours"] = hours

    last_at = (
        db.query(func.max(UploadTracking.uploaded_at))
          .filter(UploadTracking.account_id == account.id,
                  UploadTracking.status == "uploaded",
                  UploadTracking.uploaded_at.isnot(None))
          .scalar()
    )
    # An account that has never uploaded has nothing to wait for. Treating a
    # missing timestamp as "wait" would park a brand new account for ever on
    # its very first batch, with the screen unable to say why.
    if last_at is None:
        return out

    ready_at = last_at + timedelta(hours=hours)
    now = datetime.utcnow()
    out["last_at"] = last_at
    out["ready_at"] = ready_at
    if now < ready_at:
        out["waiting"] = True
        out["minutes_left"] = int((ready_at - now).total_seconds() // 60)
    return out


def upload_run_state(db: Session, account: UploadAccount, *,
                     now: Optional[datetime] = None) -> dict:
    """
    ONE DAILY UPLOAD RUN (v308, DECIDED 2026-12-04): may this account be
    handed NEW uploads right now?

    The owner: "I would have preferred it just uploads 100 in one go", at a
    set time, with failures retried an hour later. Before v308 an account
    uploaded whenever the last 24 hours had room, so the day came in rolls
    that copied the day before.

    THE RULE. Each day's period starts at `upload_run_at` (APP_TZ). The run
    window OPENS the first time the node asks for this account in the
    period: at 03:00 when the node is on, later when it was off or the
    account was parked (the catch-up, owner's answer 2). It stays open
    `upload_run_window_hours`, long enough for a run of 100 and its retries
    an hour apart; then nothing new is handed out until the next period.

    WHY IT OPENS ON THE NODE'S FIRST ASK, EVEN WITH NO ROOM. After a late
    catch-up (say 15:00), the next 03:00 has no room until 15:00. Opening
    the window at 03:00 anyway lets that day pass with nothing sent, and the
    day after starts at 03:00 with the full 100 again. Opening only when
    room appears would move every later day to 15:00 for good.

    The daily cap (`account_quota`) still applies underneath: this can
    only hold uploads back, never add any. `upload_run_enabled` off, an
    unreadable time, or a window of 0 hours means off — uploads go whenever
    there is room.

    Returns, always the same shape:
        on          the daily run is switched on
        at          "HH:MM", the daily start
        open        new uploads may be handed out now
        opens_now   the window is not open yet this period; a claim opens it
        opened_at   when this period's window opened (UTC), or None
        closes_at   when it closes (UTC), or None
        next_at     the next period's start (UTC)

    A RANDOM START (`upload_run_spread_min`, 2026-12-26): the day's start
    moves to its own random minute, and the run never lasts past the latest
    possible start plus its hours, however late the node came back.
    """
    from .timeutil import fmt_local, to_local, utc_start_of_local_day
    from .upload_pace import start_offset_min

    now = now or datetime.utcnow()
    out = {"on": False, "at": "", "open": True, "opens_now": False,
           "opened_at": None, "closes_at": None, "next_at": None}
    if not get_setting(db, "upload_run_enabled"):
        return out
    # The account's project decides the time (per project since 2026-12-08).
    # An account carrying several projects has no single answer: it keeps
    # the general value, as every account did before.
    pids = project_ids_for_account(db, account.id) if account.id is not None else []
    proj = db.get(Project, pids[0]) if len(pids) == 1 else None
    at = _parse_hhmm(get_setting(db, "upload_run_at", project=proj))
    try:
        hours = float(get_setting(db, "upload_run_window_hours", project=proj) or 0)
    except (TypeError, ValueError):
        hours = 0.0
    fixed = bool(get_setting(db, "upload_run_fixed", project=proj))
    # A zero or a typo must mean the harmless thing (uploads carry on), not
    # "never upload again" — the `daily_limit` lesson.
    if not at or hours <= 0:
        return out

    local = to_local(now).replace(tzinfo=None)
    day = local.date()
    if (local.hour, local.minute) < at:
        day = day - timedelta(days=1)
    try:
        spread = max(0.0, float(get_setting(db, "upload_run_spread_min", project=proj) or 0))
    except (TypeError, ValueError):
        spread = 0.0

    def start_on(d) -> datetime:
        return (utc_start_of_local_day(d) + timedelta(hours=at[0], minutes=at[1])
                + timedelta(minutes=start_offset_min(account.id, d, spread)))

    period_start = start_on(day)
    next_start = period_start if now < period_start else start_on(day + timedelta(days=1))
    out.update(on=True, next_at=next_start,
               at=fmt_local(next_start, "%H:%M") if spread else f"{at[0]:02d}:{at[1]:02d}")
    if now < period_start:              # today's random minute has not come yet
        out["open"] = False
        return out
    latest_end = None
    if spread:
        latest_end = (utc_start_of_local_day(day)
                      + timedelta(hours=at[0] + hours, minutes=at[1] + spread))
        if now >= latest_end:
            out.update(open=False, closes_at=latest_end)
            return out
    opened = account.run_opened_at
    if fixed:
        # Exactly start..start+hours, whenever the node first asks. opens_now
        # only records the opening for the screens; it never extends the end.
        closes = period_start + timedelta(hours=hours)
        is_open = now < closes
        out.update(opened_at=period_start, closes_at=closes, open=is_open,
                   opens_now=is_open and (opened is None or opened < period_start))
        return out
    if opened is None or opened < period_start:
        out.update(open=True, opens_now=True)
        return out
    closes = opened + timedelta(hours=hours)
    if latest_end is not None:
        closes = min(closes, latest_end)
    out.update(opened_at=opened, closes_at=closes, open=now < closes)
    return out


def account_quota(db: Session, account: UploadAccount, *,
                  now: Optional[datetime] = None) -> dict[str, int]:
    used = uploads_today(db, account.id, now=now)
    # `or 100` here turned a deliberate ZERO into a hundred. Setting an
    # account's daily limit to 0 is the obvious way to say "do not upload to
    # this one today", and it did the exact opposite — silently, on a real
    # marketplace. The column is NOT NULL with a default of 100, so None can
    # only mean a row that predates it.
    limit = 100 if account.daily_limit is None else int(account.daily_limit)
    return {"used": used, "limit": limit, "remaining": max(0, limit - used)}


def intake_open(db: Session, project: Optional[Project] = None) -> bool:
    """
    May the dispatcher hand out NEW work right now?

    One question asked in one place, by every stage — the node's process
    claim, the node's upload claim, and the generation worker. A stop that
    only some stages honoured would be worse than none, because the queue
    would look stopped while something quietly kept spending. (The jobs
    queue — earnings reads, listing sweeps — was exactly such a stage until
    v192: it is gated by machine_paused_on_purpose() below, not by this
    function, because the quiet window closes THIS gate in order to let the
    earnings read run, and that read arrives through the jobs queue.)

    Per-project, so one niche can be paused while another keeps running.
    """
    if str(get_setting(db, "run_mode", project=project) or "run") != "run":
        return False
    return not quiet_window_state(db)["blocking"]


def machine_paused_on_purpose(db: Session) -> bool:
    """
    Has the owner pressed PAUSE NEW WORK for EVERY active project?

    This is the "I am about to reboot the worker machine" question, and it
    is deliberately NOT intake_open(): the quiet window also closes intake,
    every night, precisely so the nightly earnings read can run — and that
    read arrives through the jobs queue this answer gates. Using intake_open
    here would block the one job the quiet window exists to make room for.

    So only the run_mode switch counts, and only when ALL active projects
    are stopped: while any project still runs, the machine is busy with its
    work anyway, and account-wide jobs like earnings reads have no reason
    to wait for a niche that is not theirs.
    """
    projects = db.query(Project).filter(Project.is_active.is_(True)).all()
    if not projects:
        return False
    return all(
        str(get_setting(db, "run_mode", project=p) or "run") != "run"
        for p in projects
    )


def _parse_hhmm(text: Any) -> Optional[tuple[int, int]]:
    """"22:00" -> (22, 0). Anything unreadable means "no window"."""
    raw = str(text or "").strip()
    if not raw:
        return None
    try:
        hh, _, mm = raw.partition(":")
        h, m = int(hh), int(mm or 0)
    except ValueError:
        return None
    return (h, m) if 0 <= h <= 23 and 0 <= m <= 59 else None


def quiet_window_state(db: Session) -> dict:
    """
    Is the nightly earnings read holding new work back right now?

    ════════════════════════════════════════════════════════════════════════
    A WINDOW, NOT A SWITCH
    ════════════════════════════════════════════════════════════════════════
    Nothing is stored and nothing is toggled. This looks at the clock and at
    whether tonight's read has been dealt with, and answers fresh every time
    it is asked.

    That is the whole design. A switch has two edges — turn work off, turn it
    back on — and the second one can be lost, which leaves uploading dead
    while everything looks healthy. There is no second edge here:

      · the read finishes      -> the day is marked done -> work resumes
      · the read fails         -> the day is still marked -> work resumes
      · the node was off all night -> midnight arrives, new day -> resumes

    There is no state that can be left in the wrong position, because there
    is no state.

    Returns everything the screen needs to EXPLAIN itself, because work
    stopping with no visible reason looks exactly like a fault.
    """
    from .timeutil import local_now, local_today

    start = _parse_hhmm(get_setting(db, "earnings_quiet_from"))
    now = local_now()
    today = local_today().isoformat()
    done_day = str(get_setting(db, "earnings_last_run_day") or "")
    done_today = done_day == today

    after_start = bool(start) and (now.hour, now.minute) >= start
    blocking = bool(start) and after_start and not done_today

    return {
        "enabled": bool(start),
        "blocking": blocking,
        "starts_at": f"{start[0]:02d}:{start[1]:02d}" if start else "",
        "now": now.strftime("%H:%M"),
        "done_today": done_today,
        "reason": (
            "Paused for the nightly earnings check — new work resumes as soon "
            "as it finishes." if blocking else ""
        ),
    }


def run_mode_state(db: Session, project: Optional[Project] = None) -> dict:
    mode = str(get_setting(db, "run_mode", project=project) or "run")
    quiet = quiet_window_state(db)
    return {
        "mode": mode,
        # "running" must reflect what the dispatcher will ACTUALLY do, not
        # just the switch, or the page says running while nothing moves.
        "running": mode == "run" and not quiet["blocking"],
        "reason": (quiet["reason"] if quiet["blocking"]
                   else str(get_setting(db, "run_mode_reason", project=project) or "")),
        "quiet": quiet,
    }


# ════════════════════════════════════════════════════════════════════════════
#  WHICH ACCOUNTS SERVE WHICH PROJECTS
# ════════════════════════════════════════════════════════════════════════════
# An account exists ONCE and may serve several projects, none, or one. Every
# query that needs "the accounts for this project" or "the projects for this
# account" goes through here — the same rule as scope_titles(): nothing
# filters on the legacy `project_id` column by hand.

def project_ids_for_account(db: Session, account_id: int) -> list[int]:
    """Projects this account uploads for. Empty means it is earn-only."""
    return [
        pid for (pid,) in db.query(AccountProject.project_id)
                            .filter(AccountProject.account_id == account_id).all()
    ]


def accounts_for_project(db: Session, project_id: int) -> list[UploadAccount]:
    """
    Every account attached to one project.

    Note there is deliberately NO "or project_id IS NULL" here. An
    unattached account is not a wildcard, it is an account nothing is
    uploaded to. Three endpoints once made that mistake with titles and
    MUSIK inherited 101,605 movie rows; the same shape here would upload a
    celebrity portrait into a movie account.
    """
    return (
        db.query(UploadAccount)
          .join(AccountProject, AccountProject.account_id == UploadAccount.id)
          .filter(AccountProject.project_id == project_id)
          .order_by(UploadAccount.rotation_order.asc(), UploadAccount.id.asc())
          .all()
    )


def attach_account(db: Session, *, account_id: int, project_id: int,
                   by: Optional[str] = None) -> bool:
    """Let a project upload through an existing account. Idempotent."""
    existing = (
        db.query(AccountProject)
          .filter(AccountProject.account_id == account_id,
                  AccountProject.project_id == project_id).first()
    )
    if existing:
        return False
    db.add(AccountProject(account_id=account_id, project_id=project_id,
                          attached_by=by))
    return True


def detach_account(db: Session, *, account_id: int, project_id: int) -> bool:
    """
    Stop uploading this project's work through this account.

    The account and its whole upload history survive — this only says "no
    more of THIS project's work goes here". Anything already queued for that
    pair is left alone rather than deleted, because a half-uploaded set that
    silently vanished would be unexplainable later.
    """
    rows = (
        db.query(AccountProject)
          .filter(AccountProject.account_id == account_id,
                  AccountProject.project_id == project_id).delete()
    )
    return bool(rows)


# The marketplace used to be stored as "faa" on accounts while projects called
# the same site "fineartamerica". Nothing compared the two, so it never broke —
# but the moment anything did, every earnings total would have split in half.
MARKETPLACE_RENAMES = {"faa": "fineartamerica"}


def backfill_marketplace_names(db: Session) -> int:
    """
    One-off: settle on one spelling per marketplace.

    ════════════════════════════════════════════════════════════════════════
    THE NAME IS COPIED, SO RENAMING IS A MIGRATION
    ════════════════════════════════════════════════════════════════════════
    `LedgerEntry.marketplace` and `TitleAlias.marketplace` are DENORMALISED
    copies of the account's `target_site` — deliberately, so a filter needs no
    join. That makes a rename a data migration rather than a spelling change:
    change the account alone and its existing rows keep the old name, so the
    account reads $0 while its money sits under a marketplace nothing points
    at any more.

    All three move together, here, in one transaction.
    """
    from .models import LedgerEntry, TitleAlias

    changed = 0
    for old, new in MARKETPLACE_RENAMES.items():
        for model, field in ((UploadAccount, "target_site"),
                             (LedgerEntry, "marketplace"),
                             (TitleAlias, "marketplace")):
            column = getattr(model, field)
            changed += (
                db.query(model).filter(column == old)
                  .update({field: new}, synchronize_session=False)
            )
    if changed:
        db.commit()
    return changed


def backfill_account_projects(db: Session) -> int:
    """
    One-off: turn the old single `project_id` column into link rows.

    Idempotent and cheap, so it runs at startup like the workspace move.
    Without it, every existing account would come back from the upgrade
    serving NO projects — which reads as "uploading is broken" and would be
    the worst possible first impression of this change.
    """
    made = 0
    for account in db.query(UploadAccount).filter(
            UploadAccount.project_id.isnot(None)).all():
        if attach_account(db, account_id=account.id,
                          project_id=account.project_id, by="upgrade"):
            made += 1
    if made:
        db.commit()
    return made


def account_is_available(account: UploadAccount) -> bool:
    """False while an account is paused (bot-check, bad credentials, etc.)."""
    if not account.is_enabled:
        return False
    # A ban is permanent. Checked separately from is_enabled so that
    # re-enabling a banned account by mistake cannot start uploading into an
    # account the marketplace has closed.
    if account.banned_at is not None:
        return False
    if account.paused_until and account.paused_until > datetime.utcnow():
        return False
    return True


# ════════════════════════════════════════════════════════════════════════════
#  BAN RECOVERY
# ════════════════════════════════════════════════════════════════════════════
# When a marketplace closes an account, two things are true at once:
#
#   1. Nothing can be uploaded there again. Ever. Not after a cooling-off
#      period, which is what separates this from `paused_until`.
#   2. Everything it had already listed is GONE from the marketplace. The
#      files still exist in our archive and the database still knows what
#      they were — but the public listings vanished with the account.
#
# Point 2 is the one that matters and the one that is easy to miss. Marking
# the account disabled and moving on would leave the database asserting that
# several thousand images are live on a site where they no longer are, and
# every one of them would be skipped by future dispatch because their
# tracking rows still say 'uploaded'.
#
# So a ban does three things, and the middle one is the point:
#
#   · the account is marked banned and can never be handed work again
#   · its 'uploaded' rows become 'removed', with the reason recorded —
#     the same state a copyright takedown produces, because the outcome is
#     identical: it was listed, and now it is not
#   · its pending/failed rows are dropped, since they describe intent to
#     upload somewhere that no longer exists
#
# Nothing is deleted. `removed` rows keep their remote_id and their history,
# which is what lets you answer "where did this listing used to live".


def ban_account(
    db: Session, account: UploadAccount, *, reason: str, by: str = "",
) -> dict[str, int]:
    """
    Mark an account destroyed and retire everything it had listed.

    Returns counts so the caller can say what actually happened rather than
    "done" — the number of listings written off is the fact worth seeing.
    """
    now = datetime.utcnow()
    account.banned_at = now
    account.banned_reason = (reason or "")[:1000]
    account.is_enabled = 0

    uploaded = (
        db.query(UploadTracking)
          .filter(UploadTracking.account_id == account.id,
                  UploadTracking.status == "uploaded")
          .all()
    )
    for row in uploaded:
        row.status = "removed"
        row.removed_at = now
        row.removed_reason = (f"account banned: {reason}" if reason
                              else "account banned")[:1000]

    dropped = (
        db.query(UploadTracking)
          .filter(UploadTracking.account_id == account.id,
                  UploadTracking.status.in_(("pending", "failed", "uploading",
                                             RELIST_WAITING)))
          .delete(synchronize_session=False)
    )

    # Posters that were only ever live on this account are no longer live
    # anywhere, so they go back to 'processed' — ready to be queued onto a
    # replacement. One that is still uploaded elsewhere is left alone.
    restored = 0
    for row in uploaded:
        still_live = (
            db.query(func.count(UploadTracking.id))
              .filter(UploadTracking.saved_poster_id == row.saved_poster_id,
                      UploadTracking.status == "uploaded")
              .scalar() or 0
        )
        if still_live:
            continue
        poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
        if poster is not None and poster.pipeline_status == "uploaded":
            poster.pipeline_status = "processed"
            title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
            if title:
                recompute_title_status(db, title)
            restored += 1

    return {"listings_lost": len(uploaded), "queued_work_dropped": int(dropped or 0),
            "images_needing_relisting": restored}


def hand_over_account(
    db: Session, *, dead_id: int, replacement_id: int,
) -> dict[str, int]:
    """
    Rebuild a banned account's catalogue on a replacement.

    Deliberately a SEPARATE step from the ban. Banning is urgent and factual —
    it happened, record it. Choosing where the work goes is a decision, and
    may not even be possible yet: the replacement account often does not
    exist at the moment the ban is discovered.

    Both accounts must be in the same project. Rebuilding a movie catalogue
    on the celebrity account would be a very public mistake, and the check
    costs nothing.
    """
    dead = db.query(UploadAccount).filter_by(id=dead_id).first()
    new = db.query(UploadAccount).filter_by(id=replacement_id).first()
    if dead is None or new is None:
        raise ValueError("Account not found")
    if dead.id == new.id:
        raise ValueError("An account cannot replace itself.")
    if set(project_ids_for_account(db, dead.id)) != set(
            project_ids_for_account(db, new.id)):
        raise ValueError(
            f"{dead.name} belongs to a different project than {new.name}. "
            f"Listings cannot move between projects."
        )
    if new.banned_at is not None:
        raise ValueError(f"{new.name} is itself banned.")

    # requeue_for_account already does exactly this: seed pending rows on the
    # target for every processed image the source had listed. Reused rather
    # than reimplemented so the review-gate rules it enforces apply here too.
    created = requeue_for_account(db, account_id=new.id, source_account_id=dead.id)
    dead.replaced_by_id = new.id
    return {"queued": created}


def pause_account(db: Session, account: UploadAccount, *, minutes: int, reason: str) -> None:
    account.paused_until = datetime.utcnow() + timedelta(minutes=minutes)
    account.pause_reason = (reason or "")[:1000]


def _oldest_upload_wait(db: Session, account_id: int,
                        project_id: Optional[int]) -> Optional[datetime]:
    """
    When the LONGEST-WAITING queued upload for this pair was created.
    None when there is nothing queued.

    ════════════════════════════════════════════════════════════════════════
    THIS IS WHAT MAKES "WHICHEVER WAITED LONGEST" TRUE
    ════════════════════════════════════════════════════════════════════════
    `claim_upload_batch` said in a comment that an account's turn goes to
    whichever of its projects has waited longest. It did not. It asked
    `project_ids_for_account()`, which runs a query with NO `ORDER BY`, and
    took the first one that had any work at all — so in practice the project
    ATTACHED FIRST won every turn.

    MEASURED 2026-08-27, traced from producer to consumer: the query has no
    ordering, SQLite returns rows in rowid order, and the loop breaks on the
    first match. The consequence is not subtle — an account serving two
    projects where the first one always has work means the SECOND NEVER
    UPLOADS AT ALL. The movie project carries a backlog of roughly three
    thousand posters, so "always has work" is its normal state, and one FAA
    account is meant to serve both niches after migration.

    Derived from the WORK rather than stored in a counter, which is the same
    choice the quiet window and `scan_incomplete` make: there is no
    per-project "last served" column to keep correct, nothing to forget to
    update, and nothing that can be left wrong by a path nobody listed.
    """
    q = db.query(func.min(UploadTracking.created_at)).filter(
        UploadTracking.account_id == account_id,
        UploadTracking.status.in_(("pending", "failed")),
    )
    if project_id:
        q = q.filter(UploadTracking.project_id == project_id)
    return q.scalar()


def _pair_released():
    """
    SQL condition: this upload row's poster has no colourway (every travel
    poster), or the OTHER poster of its quote is approved too.

    Approval covers both colours (app/quotes.py), but each decision is saved
    on its own, and a re-render puts both back to pending — so for a moment
    one colour can be approved alone. This keeps that moment from becoming a
    lone upload that breaks the W/B pattern.
    """
    from sqlalchemy import exists
    from sqlalchemy.orm import aliased
    partner = aliased(SavedPoster)
    partner_pic = aliased(ProcessedImage)
    return or_(
        SavedPoster.variant.is_(None),
        exists().where(and_(partner.master_title_id == SavedPoster.master_title_id,
                            partner.id != SavedPoster.id,
                            partner.deleted_at.is_(None),
                            partner.variant.isnot(None),
                            partner_pic.saved_poster_id == partner.id,
                            partner_pic.is_current == 1,
                            partner_pic.review_status == "approved")))


def _paired_project(db: Session, project: Project) -> bool:
    """True when the project's posters come in colour pairs (SavedPoster.variant set: the quote posters)."""
    return db.query(SavedPoster.id).join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id).filter(
        MasterTitle.project_id == project.id, SavedPoster.variant.isnot(None)).first() is not None


def quotes_queue(db: Session, account_id: int, project: Project) -> list[tuple]:
    """Every approved quote poster still to go live on this account, in upload
    order: (quote's title id, variant, upload status). The claim's own rules."""
    return [tuple(r) for r in
            db.query(SavedPoster.master_title_id, SavedPoster.variant, UploadTracking.status)
              .select_from(UploadTracking)
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .join(ProcessedImage, UploadTracking.processed_image_id == ProcessedImage.id)
              .filter(UploadTracking.account_id == account_id,
                      UploadTracking.project_id == project.id,
                      UploadTracking.status.in_(("pending", "failed", "uploading")),
                      SavedPoster.deleted_at.is_(None),
                      SavedPoster.variant.isnot(None),
                      or_(SavedPoster.pipeline_status.is_(None),
                          SavedPoster.pipeline_status != "unusable"),
                      ProcessedImage.is_current == 1,
                      ProcessedImage.review_status == "approved",
                      or_(UploadTracking.status == "uploading",
                          UploadTracking.attempts < int(get_setting(
                              db, "upload_max_attempts", project=project))),
                      _pair_released())
              .order_by(SavedPoster.upload_seq.asc().nullslast(), UploadTracking.id.asc())]


def quotes_waiting_by_colours(db: Session, account_id: int, project: Project) -> dict:
    """
    Approved quotes with an upload row waiting on this account: `both` =
    both colours wait, `one` = the other colour is uploading or live. The
    Pipeline page showed the sum as "whole quotes waiting" (41, of which
    7 were half gone; owner, 2026-12-10).
    """
    rows = (db.query(func.count(func.distinct(SavedPoster.variant)))
              .select_from(UploadTracking)
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .join(ProcessedImage, UploadTracking.processed_image_id == ProcessedImage.id)
              .filter(UploadTracking.account_id == account_id,
                      UploadTracking.project_id == project.id,
                      UploadTracking.status.in_(("pending", "failed")),
                      SavedPoster.deleted_at.is_(None),
                      SavedPoster.variant.isnot(None),
                      or_(SavedPoster.pipeline_status.is_(None),
                          SavedPoster.pipeline_status != "unusable"),
                      ProcessedImage.is_current == 1,
                      ProcessedImage.review_status == "approved",
                      _pair_released())
              .group_by(SavedPoster.master_title_id).all())
    both = sum(1 for (n,) in rows if n >= 2)
    return {"both": both, "one": len(rows) - both}


def quotes_waiting_to_release(db: Session, account_id: int, project: Project) -> int:
    """How many approved quotes have an upload row waiting on this account,
    one colour or both. The number the release guard compares."""
    return sum(quotes_waiting_by_colours(db, account_id, project).values())


def release_guard_open(db: Session, account_id: int, project: Project) -> bool:
    """
    THE ONE CONDITION WHERE QUOTE UPLOADS ARE RELEASED (owner, 2026-12-07).

    A project with W/B pairs starts uploading only when at least
    `quotes_min_release` whole quotes are waiting (default 5 = 10 uploads),
    so the colour pattern never breaks at the end of a batch or when a
    re-render slots back in. 1 = off. A project with no paired posters has
    nothing waiting here (0) and is never held — that is travel.
    """
    try:
        minimum = int(get_setting(db, "quotes_min_release", project=project) or 1)
    except (TypeError, ValueError):
        minimum = 1
    if minimum <= 1:
        return True
    waiting = quotes_waiting_to_release(db, account_id, project)
    return waiting == 0 or waiting >= minimum


def _uploadable(account_id: int, project_id: int, max_attempts: int,
                statuses: tuple[str, ...]) -> list:
    """
    The conditions an upload row must meet to go up, for a query that joins
    SavedPoster and ProcessedImage. ONE definition: the claim hands these out
    and `uploads_left_in_run` counts them.
    """
    return [
        UploadTracking.account_id == account_id,
        # The project chosen for THIS turn — not the account's old single
        # project_id, which no longer means anything now that one account
        # serves several.
        #
        # This filter is what keeps a batch single-project, and it must stay:
        # the settings sent with the batch are this project's, so a row from
        # another project would be listed under the wrong title template.
        UploadTracking.project_id == project_id,
        UploadTracking.status.in_(statuses),
        UploadTracking.attempts < max_attempts,
        SavedPoster.deleted_at.is_(None),
        # UNUSABLE MEANS NOT LISTED (v287). Marking a poster unusable changes
        # the poster, not its approved picture, so a row already queued still
        # uploaded — and the claim then overwrote "unusable" with "uploading".
        or_(SavedPoster.pipeline_status.is_(None),
            SavedPoster.pipeline_status != "unusable"),
        # ONLY THE PICTURE THE OWNER LET GO (v266). A row is created when a
        # picture is approved, and it used to be trusted from then on — so
        # when step 2 took an approved painting back to be flattened, its
        # queued row would still have uploaded the painting. The picture a
        # row points at must be the CURRENT one and must not be waiting on
        # anybody: approved, or made with no review gate at all (NULL).
        ProcessedImage.is_current == 1,
        or_(ProcessedImage.review_status.is_(None),
            ProcessedImage.review_status == "approved"),
        # A QUOTE GOES UP AS A WHOLE W/B PAIR (release guard, 2026-12-07):
        # its other colour must be approved too. Travel posters have no
        # variant and pass unchanged.
        _pair_released(),
    ]


def uploads_left_in_run(db: Session, account: UploadAccount, project: Project,
                        closes_at: datetime) -> int:
    """
    How many designs still want to go up before this run closes: queued, in
    the node's hands, and failed ones whose retry still fits.
    """
    max_attempts = int(get_setting(db, "upload_max_attempts", project=project))
    wait_min = float(get_setting(db, "upload_retry_after_min") or 0)
    return (db.query(func.count(UploadTracking.id))
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .join(ProcessedImage, UploadTracking.processed_image_id == ProcessedImage.id)
              .filter(*_uploadable(account.id, project.id, max_attempts,
                                   ("pending", "failed", "uploading")),
                      or_(UploadTracking.status != "failed",
                          UploadTracking.failed_at.is_(None),
                          UploadTracking.failed_at
                              <= closes_at - timedelta(minutes=wait_min)))
              .scalar() or 0)


def claim_upload_batch(
    db: Session, *, node: str, account_id: Optional[int] = None,
    limit: Optional[int] = None, project_id: Optional[int] = None,
) -> dict[str, Any]:
    """
    Hand a node its next upload batch for one account, capped by whatever the
    account has left of its limit for today (since midnight Nairobi, v331).

    Returns the account's credentials and effective settings alongside the
    items, so the node needs exactly one round trip to start working and
    holds no local config of its own.
    """
    from .quotes import PAIR_GAP, alternate_colours, recent_on_account
    from . import upload_pace
    reap_stale_claims(db)
    # Before anything else, and whether or not a batch is handed out: the
    # node is asking, so its last run is over (see release_node_leftovers).
    release_node_leftovers(db, node)

    accounts_q = db.query(UploadAccount).filter(UploadAccount.is_enabled == 1)
    if account_id:
        accounts_q = accounts_q.filter(UploadAccount.id == account_id)
    if project_id:
        # Through the link table, never the legacy column. An account serving
        # both projects must be reachable from both.
        accounts_q = accounts_q.join(
            AccountProject, AccountProject.account_id == UploadAccount.id
        ).filter(AccountProject.project_id == project_id)

    # ── Take turns between accounts ─────────────────────────────────────
    #
    # Ordering by last_run_at means whichever account was served longest ago
    # goes next, which produces a rotation without storing any cursor. On the
    # first pass every account has last_run_at NULL, so rotation_order decides
    # the sequence; afterwards it only breaks ties.
    #
    # Self-correcting by construction: an account that's paused, out of quota
    # or out of work simply keeps its old timestamp and jumps to the front the
    # moment it can run again.
    accounts = accounts_q.order_by(
        UploadAccount.last_run_at.asc().nullsfirst(),
        UploadAccount.rotation_order.asc(),
        UploadAccount.id.asc(),
    ).all()

    for account in accounts:
        if not account_is_available(account):
            continue

        # ── ONE DAILY RUN (v308) ─────────────────────────────────────────
        # BEFORE the quota check on purpose: the window must open on the
        # node's first ask even when the account has no room yet, or one
        # late catch-up would move every later day's run (see
        # `upload_run_state`).
        run = upload_run_state(db, account)
        if run["on"]:
            if run["opens_now"]:
                account.run_opened_at = datetime.utcnow()
                account.upload_next_at = None
            elif not run["open"]:
                continue
        # The random wait after the last design (2026-12-26). It is kept on
        # the account so that a new batch cannot skip it.
        if upload_pace.is_waiting(db, account):
            continue

        quota = account_quota(db, account)
        if quota["remaining"] <= 0:
            continue

        # ── THE GAP SINCE THIS ACCOUNT'S LAST UPLOAD ─────────────────────
        #
        # Checked HERE, where a batch is handed out, and nowhere else. That
        # is what makes it a gap between batches rather than between
        # designs — a batch already claimed runs to the end, because
        # re-asking between designs would mean one design every N hours.
        #
        # It sits BESIDE the quota above rather than replacing it, so both
        # have to pass. Switching it on can therefore only slow an account
        # down, never speed it up. See `upload_gap_state` for why that
        # direction was chosen.
        if upload_gap_state(db, account)["waiting"]:
            continue

        # ── ONE PROJECT PER TURN ─────────────────────────────────────────
        #
        # An account can now serve several projects, but a batch cannot: the
        # node gets ONE settings blob, and the title template, keywords and
        # description all differ per project. A mixed batch would upload
        # MUSIK artwork under the movie project's title template — a public
        # mistake on a real marketplace.
        #
        # So the account's turn goes to whichever of its projects has waited
        # longest, and the whole batch is that project's work.
        candidates = ([project_id] if project_id
                      else project_ids_for_account(db, account.id))

        # Genuinely oldest-first, not first-attached-first. `candidates`
        # comes back unordered, and taking the first with work meant the
        # project attached first won every turn — see _oldest_upload_wait().
        # An account serving two projects where one always has work would
        # never upload the other's work at all.
        ranked: list[tuple[datetime, Any]] = []
        for pid in candidates:
            candidate_project = resolve_project(db, pid)
            # run_mode is per project: one may be paused while another runs.
            if not intake_open(db, candidate_project):
                continue
            # The quote posters' release guard: too few whole quotes waiting
            # and this project's run does not start (quotes_min_release).
            if not release_guard_open(db, account.id, candidate_project):
                continue
            waited = _oldest_upload_wait(db, account.id, pid)
            if waited is None:
                continue
            ranked.append((waited, candidate_project))
        if not ranked:
            continue
        # Oldest queued item wins. Ties break on project id so the choice is
        # deterministic rather than dependent on dictionary order.
        ranked.sort(key=lambda pair: (pair[0], pair[1].id))
        chosen = ranked[0][1]

        project = chosen
        # How many this account gets per turn. Its own rotation_size wins;
        # otherwise the project's batch size. Always capped by whatever is
        # left of today's marketplace allowance.
        per_turn = account.rotation_size or int(
            get_setting(db, "upload_batch_size", project=project))
        batch_size = limit or per_turn
        take = min(batch_size, quota["remaining"])
        max_attempts = int(get_setting(db, "upload_max_attempts", project=project))
        retry_ready = sa_true()
        if run["on"]:
            wait_min = float(get_setting(db, "upload_retry_after_min") or 0)
            if wait_min > 0:
                retry_ready = or_(
                    UploadTracking.status == "pending",
                    UploadTracking.failed_at.is_(None),
                    UploadTracking.failed_at
                        <= datetime.utcnow() - timedelta(minutes=wait_min))

        rows = (
            db.query(UploadTracking, SavedPoster, MasterTitle, ProcessedImage)
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
              .join(ProcessedImage, UploadTracking.processed_image_id == ProcessedImage.id)
              .filter(*_uploadable(account.id, project.id, max_attempts,
                                   ("pending", "failed")),
                      # With the daily run on, a failure waits before its
                      # retry (owner: "wait an hour then retry those").
                      retry_ready)
              # THE DELETED LISTINGS GO BACK UP FIRST (owner, 2026-11-01):
              # a relisted row (relist_listing) before everything else, then
              # the usual oldest-saved order within each group. Without it
              # the 417 (saved 12–26 Sep) would interleave with pictures
              # saved on 13 Sep.
              # QUOTE POSTERS' W/B ORDER (2026-12-07): upload_seq, from the
              # quote's number (app/quotes.upload_seq_for), comes next when
              # set. Travel rows are NULL there, so their order is unchanged.
              .order_by(case((UploadTracking.relisted_at.isnot(None), 0), else_=1),
                        SavedPoster.upload_seq.asc().nullslast(),
                        SavedPoster.original_save_date.asc(),
                        MasterTitle.external_id.asc().nullslast(),
                        UploadTracking.letter_index.asc())
              # A colour-paired project (quotes) reads more than it takes:
              # the oldest rows can all be second colours held back by the
              # spacing (about PAIR_GAP of them), and a window holding only
              # those would hand out nothing while others could go.
              .limit(take * 4 + 10 * PAIR_GAP if _paired_project(db, project) else take)
              .all()
        )
        recent = []
        if rows and rows[0][1].variant:
            recent = recent_on_account(db, account.id)
            rows = alternate_colours(db, rows, account.id, project, recent)[:take]
        if not rows:
            continue

        now = datetime.utcnow()
        items: list[dict[str, Any]] = []
        for tracking, poster, title, processed in rows:
            tracking.status = "uploading"
            tracking.claimed_at = now
            tracking.claimed_by = node
            poster.pipeline_status = "uploading"

            # Re-render rather than trusting the stored value: the admin may
            # have edited the title template since this row was seeded.
            tracking.remote_title = render_remote_title(
                db, title, poster, tracking.letter_index or 0, project=project
            )

            # ── Never dispatch a title the marketplace will refuse ──────────
            # FAA rejects an unrenderable title with an HTML error PAGE, not
            # an HTTP error. The node would read that as a generic failure,
            # retry it to the attempt cap, and burn the account's daily quota
            # discovering something we can see from here in one comparison.
            #
            # Held rather than failed: the fix is an admin editing the title,
            # not a retry.
            problem = validate_marketplace_title(title.title or "", tracking.remote_title)
            if problem:
                tracking.status = "failed"
                tracking.last_error = f"title held: {problem}"
                tracking.claimed_at = None
                tracking.claimed_by = None
                poster.pipeline_status = "processed"   # stays ready, not sent
                recompute_title_status(db, title)
                continue

            items.append({
                "tracking_id":  tracking.id,
                "poster_id":    poster.id,
                "master_id":    title.id,
                "storage_path": processed.storage_path,
                "filename":     processed.filename,
                "remote_title": tracking.remote_title,
                "keywords":     render_keywords(db, title, project=project),
                "description":  render_description(db, title, project=project,
                                                   poster=poster),
                "letter_index": tracking.letter_index,
                # W / B for a quote poster, None for travel: the node keeps
                # a quote's two colours apart (uploader.pick_next).
                "variant":      poster.variant,
                "attempt":      (tracking.attempts or 0) + 1,
            })
            recompute_title_status(db, title)

        account.last_run_at = now
        paced = upload_pace.paced_run(db, account) is not None
        if paced and items:
            # The first design goes up at once; the node asks before each of
            # the others (upload_pace.may_go), which starts their clock.
            first = items[0]["tracking_id"]
            next(r[0] for r in rows if r[0].id == first).attempt_started_at = now

        return {
            # True: the node asks before each design and waits as told.
            "pace": paced,
            "account": account_payload(db, account, include_secret=True,
                                       project=project),
            "settings": upload_settings_payload(db, project=project),
            "quota": account_quota(db, account),
            "items": items,
            # The spacing of a quote's two colours, for the node to keep
            # when uploads fail (uploader.pick_next). Travel: empty list.
            "recent": recent,
            "pair_gap": PAIR_GAP,
        }

    return {"account": None, "items": [], "quota": None, "settings": None}


def report_uploaded(
    db: Session, *, tracking_id: int, node: str,
    remote_id: Optional[str] = None,
) -> None:
    """Mark one image confirmed live. Called per-image, never per-batch, so a
    crash mid-run never loses credit for what already succeeded."""
    tracking = db.query(UploadTracking).filter_by(id=tracking_id).first()
    if tracking is None:
        return

    # Was this row ALREADY uploaded? Captured before we overwrite the status,
    # so a node that reports the same success twice cannot advance the re-send
    # counter twice. See the counter increment near the end of this function.
    was_uploaded = tracking.status == "uploaded"

    if not was_uploaded:
        from .upload_pace import record_attempt
        record_attempt(db, tracking, ok=True)

    tracking.status = "uploaded"
    tracking.uploaded_at = datetime.utcnow()
    tracking.attempts = (tracking.attempts or 0) + 1
    tracking.last_error = None
    tracking.claimed_at = None
    # The reporting node's name STAYS on the row: it is the evidence
    # `live_claim_nodes` reads to tell a working node from a dead one. It
    # was cleared here, so liveness never saw an uploading node at all
    # (MEASURED 2026-12-08: live = {'render'} while win-vps-1 had listed a
    # quote 3 minutes earlier). Every reader of `claimed_by` as a claim also
    # filters status "uploading", so a name on a finished row claims nothing.
    tracking.claimed_by = node

    # A successful upload proves whatever paused this account is over, so the
    # explanation goes with it. Every other error field in the app already
    # self-clears on success (process_error, last_error); pause_reason was the
    # exception, which is why a selector failure from weeks ago sat on the
    # dashboard in red with no button to remove it. Stale alarms train you to
    # ignore real ones.
    account = db.query(UploadAccount).filter_by(id=tracking.account_id).first()
    if account is not None:
        if account.pause_reason or account.paused_until:
            account.pause_reason = None
            account.paused_until = None
        # This is what makes the counter mean "in a ROW". Without it, three
        # selector misses spread across a week of successful uploads would
        # eventually park a perfectly healthy account.
        account.consecutive_failures = 0
    if remote_id:
        tracking.remote_id = remote_id[:128]

    poster = db.query(SavedPoster).filter_by(id=tracking.saved_poster_id).first()
    if poster is None:
        return

    # REQUIRED, not defensive. SessionLocal is autoflush=False, so the count
    # below reads what is on DISK — and on disk this very row is still
    # 'uploading', because the assignment above lives only in the session.
    # Every poster therefore counted itself as outstanding, never reached
    # zero, and stayed 'uploading' forever: uploads succeeded, the account
    # quota went up, and the funnel's UPLOADED column sat at 0.
    #
    # recompute_title_status() carries the same flush for the same reason.
    db.flush()

    # A poster is 'uploaded' once it is live on every account that still
    # wants it; otherwise it stays in flight for the remaining accounts.
    outstanding = (
        db.query(func.count(UploadTracking.id))
          .filter(UploadTracking.saved_poster_id == poster.id,
                  UploadTracking.status.in_(("pending", "uploading", "failed",
                                             RELIST_WAITING)))
          .scalar() or 0
    )
    fully_live = outstanding == 0
    poster.pipeline_status = "uploaded" if fully_live else "uploading"

    # One name has now been spent on the marketplace. Count it exactly once
    # per FULL go-live, so the NEXT send after a recall carries the next
    # letter ("Kyoto" → "Kyoto B" → "Kyoto C"). `was_uploaded` stops a
    # repeated success report from advancing it, and recall deliberately
    # leaves this number alone — that is what makes the mark survive. See
    # render_remote_title() and the column comment in models.py.
    if fully_live and not was_uploaded:
        poster.times_listed = (poster.times_listed or 0) + 1

    title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
    if title:
        recompute_title_status(db, title)


def report_upload_failure(
    db: Session, *, tracking_id: int, node: str, error: str,
    screenshot: Optional[str] = None, pause_minutes: int = 0,
    pause_reason: Optional[str] = None, pause_immediate: bool = True,
) -> None:
    """
    Record an upload failure and let the row be retried on a later run.

    `pause_minutes` is how the node reports a problem it believes affects the
    whole account rather than this one image.

    ════════════════════════════════════════════════════════════════════════
    CERTAIN vs SUSPECTED, AND WHY THAT DISTINCTION EXISTS
    ════════════════════════════════════════════════════════════════════════
    Two very different things used to be treated identically:

      · A bot wall, or credentials the marketplace rejected. CERTAIN. Every
        remaining image will fail the same way, so the account is parked on
        the first one. `pause_immediate=True`.

      · A form field that could not be found. SUSPECTED — and, as it turns
        out, usually wrong. FineArtAmerica serves TWO versions of its upload
        form (updateartwork.html and updateartwork2025.html) and picks one
        per request, so a missing field normally means "this request got the
        other page", not "the form has changed".

    Parking the account on the first selector miss cost forty-five minutes of
    a hundred-image day to punish ninety-nine images that would have landed
    on the good page. So a suspected-systemic failure now increments a
    counter and only parks the account once `upload_pause_after_failures` of
    them happen IN A ROW. A genuine redesign trips that within a few images;
    an intermittent variant costs one image and the run continues.

    The counter is reset by any success (see `report_uploaded`), which is
    what makes it mean "a run of failures" rather than "failures ever".
    """
    tracking = db.query(UploadTracking).filter_by(id=tracking_id).first()
    if tracking is None:
        return
    # A LISTING THAT IS LIVE IS NEVER MARKED FAILED. Until v287 the node's
    # catch-all sent a failure when only its "done" message had failed (a
    # 500, a locked database), and this line turned an uploaded row back
    # into a retry — the next run listed the same picture a second time.
    # The node no longer does that; this refuses it whoever asks.
    if tracking.status == "uploaded":
        return

    from .upload_pace import record_attempt
    record_attempt(db, tracking, ok=False, error=error)

    tracking.status = "failed"
    tracking.attempts = (tracking.attempts or 0) + 1
    tracking.failed_at = datetime.utcnow()       # the retry waits from here (v308)
    tracking.last_error = (error or "")[:4000]
    tracking.claimed_at = None
    tracking.claimed_by = node      # evidence of life too: see report_uploaded
    if screenshot:
        tracking.last_screenshot = screenshot[:768]

    poster = db.query(SavedPoster).filter_by(id=tracking.saved_poster_id).first()
    if poster is not None:
        # The project's own cap, the same one the node is sent in
        # upload_settings_payload() — read without it, a cap saved on the
        # Settings page was ignored here (v270).
        max_attempts = int(get_setting(db, "upload_max_attempts",
                                       project=resolve_project(db, tracking.project_id)))
        # Only mark the image itself failed once retries are exhausted —
        # otherwise a transient blip would light up the dashboard in red.
        if tracking.attempts >= max_attempts:
            poster.pipeline_status = "failed_upload"
        else:
            poster.pipeline_status = "processed"
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title:
            recompute_title_status(db, title)

    account = db.query(UploadAccount).filter_by(id=tracking.account_id).first()
    if account is None:
        return

    if pause_minutes <= 0:
        # An ordinary one-image failure. It says nothing about the account,
        # so the run of suspected-systemic failures is untouched.
        return

    if pause_immediate:
        account.consecutive_failures = 0
        pause_account(db, account, minutes=pause_minutes,
                      reason=pause_reason or error)
        return

    # ── Suspected systemic: pause only on a RUN of them ──────────────────
    threshold = max(1, int(get_setting(db, "upload_pause_after_failures")))
    account.consecutive_failures = (account.consecutive_failures or 0) + 1

    if account.consecutive_failures >= threshold:
        pause_account(
            db, account, minutes=pause_minutes,
            reason=f"{pause_reason or error} "
                   f"({account.consecutive_failures} in a row)",
        )
        account.consecutive_failures = 0
    else:
        # Deliberately NOT a pause, and deliberately still recorded: the
        # admin should be able to see that something intermittent is
        # happening before it becomes a stoppage.
        account.pause_reason = (
            f"{pause_reason or error} — {account.consecutive_failures} of "
            f"{threshold} in a row; still uploading"
        )[:1000]


def retry_uploads(db: Session, tracking_ids: Iterable[int]) -> int:
    """Reset failed rows so the next run picks them up, clearing the attempt
    count so an exhausted row gets a genuine fresh start."""
    ids = [int(i) for i in tracking_ids]
    if not ids:
        return 0

    # Only a row that is NOT live and NOT on the machine right now. RETRY on
    # an uploaded row listed the picture twice; on an uploading one it was
    # handed out again while the first upload was still in the browser.
    rows = (db.query(UploadTracking)
              .filter(UploadTracking.id.in_(ids),
                      UploadTracking.status.notin_(("uploaded", "uploading")))
              .all())
    for row in rows:
        row.status = "pending"
        row.attempts = 0
        row.last_error = None
        row.claimed_at = None
        row.claimed_by = None
        poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
        if poster is not None and poster.pipeline_status == "failed_upload":
            poster.pipeline_status = "processed"
    return len(rows)


def mark_removed(
    db: Session, tracking_ids: Iterable[int], *, reason: str = "",
) -> int:
    """
    Flag listings taken down by the marketplace (copyright/DMCA). Kept
    distinct from 'failed' because a removal is a permanent outcome for that
    account, not something to retry — but the processed file stays in storage
    so the image can be re-listed elsewhere.
    """
    ids = [int(i) for i in tracking_ids]
    if not ids:
        return 0

    rows = db.query(UploadTracking).filter(UploadTracking.id.in_(ids)).all()
    for row in rows:
        row.status = "removed"
        row.removed_at = datetime.utcnow()
        row.removed_reason = (reason or "")[:1000]
    return len(rows)


# ── RE-UPLOAD A LISTING THE OWNER DELETED (v289) ─────────────────────────────
#
# The 417 went live with pictures he later replaced. Swapping the picture on
# a live listing (v266) was given up and REMOVED in v289 (owner, 2026-11-01,
# worker_service/listing_swap.py and the listing_swap job): he deletes them on
# FineArtAmerica, renames the shop, and they go up again as new listings.
#
# THE TITLE GOES OUT PLAIN, NOT "B". times_listed is set back to 0, which
# render_remote_title reads as "never sent". That is ONLY safe because the
# shop was renamed: FAA's "#2" renumbering follows the listing ADDRESS, and
# the address carries the artist name. MEASURED by the owner on 2026-11-01:
# "…-illusination-travel-posters.html" (the old name) reads Page Removed
# while "…-illusination-travel-posterz.html" is live under the plain name.
# Under an unchanged shop name the same title would come back as "#2".
#
# THE ROW IS REUSED, not replaced: (saved_poster_id, account_id) is unique,
# so a second row cannot exist. What it said before is written to the
# activity log by the caller (the old address and when it went live).

RELIST_WAITING = "relist"


def relist_listing(db: Session, row: UploadTracking, *, now: datetime) -> dict:
    """
    Send one deleted listing back up. Returns what the row said before, for
    the activity log. Commits nothing.

    Its picture decides where it goes: an APPROVED current picture joins the
    upload queue now ('pending'); one still waiting on Approve Artwork waits
    as 'relist' and joins the queue the moment it is approved
    (ensure_upload_rows). Either way `relisted_at` puts it at the FRONT of
    the queue (claim_upload_batch).
    """
    before = {
        "status": row.status,
        "uploaded_at": row.uploaded_at.isoformat() if row.uploaded_at else None,
        "remote_title": row.remote_title,
        "remote_id": row.remote_id,
        "processed_image_id": row.processed_image_id,
        "listing_status": row.listing_status,
        "listing_http": row.listing_http,
        "listing_checked_at": (row.listing_checked_at.isoformat()
                               if row.listing_checked_at else None),
    }
    poster = db.query(SavedPoster).filter_by(id=row.saved_poster_id).first()
    current = (db.query(ProcessedImage)
                 .filter(ProcessedImage.saved_poster_id == row.saved_poster_id,
                         ProcessedImage.is_current == 1)
                 .order_by(ProcessedImage.id.desc()).first())
    released = (current is not None and bool(current.storage_path)
                and (current.review_status or "approved") == "approved")

    row.status = "pending" if released else RELIST_WAITING
    if current is not None:
        row.processed_image_id = current.id
    row.relisted_at = now
    row.attempts = 0
    row.last_error = None
    row.last_screenshot = None
    row.claimed_at = None
    row.claimed_by = None
    row.uploaded_at = None
    row.remote_id = None
    row.removed_at = None
    row.removed_reason = None
    # The marketplace's last word was about the OLD listing. Left here, the
    # new listing would read "taken down" on the Listing check until the
    # next sweep reached it.
    row.listing_status = None
    row.listing_http = None
    row.listing_checked_at = None
    row.listing_note = None
    row.listing_ack_status = None
    row.listing_ack_at = None
    row.listing_ack_by = None

    if poster is not None:
        poster.times_listed = 0
        # Not live any more: it waits to upload like any approved picture.
        if (poster.pipeline_status or "") == "uploaded":
            poster.pipeline_status = "processed"
        title = db.query(MasterTitle).filter_by(id=poster.master_title_id).first()
        if title is not None:
            recompute_title_status(db, title)
    before["now"] = row.status
    return before


def relistable(db: Session, account_id: int):
    """
    Query: the rows RE-UPLOAD may take on this account — believed live, and
    the Listing check's last word on them was 410 Page Removed. A 404 (no
    page at that address) is NOT enough: that is usually our address being
    wrong, and the listing may still be up.
    """
    return (db.query(UploadTracking)
              .filter(UploadTracking.account_id == account_id,
                      UploadTracking.status == "uploaded",
                      UploadTracking.listing_status == "gone"))


def requeue_for_account(
    db: Session, *, account_id: int, source_account_id: Optional[int] = None,
    project_id: Optional[int] = None,
) -> int:
    """
    Seed pending rows on `account_id` for every processed image — the
    ban-recovery path. Optionally mirror only what a specific dead account
    had uploaded, so a replacement account rebuilds exactly that catalogue.

    `project_id` says WHICH catalogue. An account serving both niches has two,
    and requeueing "the account" without saying which would queue the movie
    back catalogue into a MUSIK rebuild. Omitted is only safe when the account
    serves exactly one project, which is checked rather than assumed.
    """
    account = db.query(UploadAccount).filter_by(id=account_id).first()
    if account is None:
        raise ValueError("Account not found")

    attached = project_ids_for_account(db, account_id)
    if project_id is None:
        if len(attached) > 1:
            raise ValueError(
                f"{account.name} serves {len(attached)} projects — say which "
                f"one to requeue.")
        project_id = attached[0] if attached else None
    elif project_id not in attached:
        raise ValueError(f"{account.name} is not attached to that project.")
    project = resolve_project(db, project_id)

    query = (
        db.query(ProcessedImage, SavedPoster, MasterTitle)
          .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(ProcessedImage.is_current == 1,
                  ProcessedImage.project_id == project.id,
                  SavedPoster.deleted_at.is_(None))
    )
    if project.has_review_gate:
        # A gated project's derivatives are NOT all releasable. Without this,
        # requeueing an account would hand the marketplace every generated
        # image including the ones still waiting to be looked at and the ones
        # judged unusable — quietly undoing the gate from a button labelled
        # "requeue back catalogue".
        #
        # Excluded by verdict rather than required to equal 'approved',
        # because an image generated while the gate was OFF has review_status
        # NULL — it was legitimately released without review, and demanding
        # 'approved' would strand it forever. Keyed on has_review_gate, not
        # on whether the gate is on TODAY: images from both eras coexist.
        query = query.filter(
            or_(ProcessedImage.review_status.is_(None),
                ProcessedImage.review_status == "approved")
        )
    if source_account_id:
        query = query.join(
            UploadTracking,
            (UploadTracking.saved_poster_id == SavedPoster.id) &
            (UploadTracking.account_id == source_account_id),
        ).filter(UploadTracking.status.in_(("uploaded", "removed")))

    created = 0
    for processed, poster, title in query.all():
        existing = (
            db.query(UploadTracking)
              .filter_by(saved_poster_id=poster.id, account_id=account.id)
              .first()
        )
        if existing is not None:
            continue
        rows = ensure_upload_rows(db, poster=poster, title=title,
                                  processed=processed, project=project)
        created += len(rows)
    return created


# ═════════════════════════════════════════════════════════════════════════
#  PAYLOAD BUILDERS (shared by admin UI and worker API)
# ═════════════════════════════════════════════════════════════════════════

def _fernet():
    """
    Lazily build the Fernet cipher for account passwords.

    The key derives from PIPELINE_SECRET (falling back to SESSION_SECRET) so
    a standard deploy needs no extra setup, while a dedicated secret can be
    rotated independently. Import is local because cryptography is only
    needed when accounts are actually in play.
    """
    import base64
    from cryptography.fernet import Fernet
    from .config import SESSION_SECRET

    secret = os.environ.get("PIPELINE_SECRET") or SESSION_SECRET
    key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
    return Fernet(key)


def encrypt_secret(raw: str) -> str:
    return _fernet().encrypt((raw or "").encode()).decode()


def decrypt_secret(token: str) -> str:
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode()).decode()
    except Exception:
        # A rotated/mismatched secret must not crash a run — the account will
        # simply fail to log in and get paused with a clear reason.
        return ""


def account_payload(
    db: Session, account: UploadAccount, *, include_secret: bool = False,
    project: Optional[Project] = None,
) -> dict[str, Any]:
    """
    Serialize an account. `include_secret` is only ever true for an
    authenticated worker node — the browser never receives the password.

    `project` decides which settings the payload carries (timings, selectors,
    title template). It must be passed by anything that is about to DO
    something project-specific, because one account now serves several and
    the account itself no longer knows which one you mean. Omitting it falls
    back to the account's first project, then to the default — fine for a
    read-only listing, wrong for a batch.
    """
    if project is None:
        attached = project_ids_for_account(db, account.id)
        project = resolve_project(db, attached[0] if attached else None)
    timings = dict(get_setting(db, "timings", project=project))
    if account.timing_json:
        try:
            timings.update(json.loads(account.timing_json))
        except (TypeError, ValueError):
            pass

    # ── Selectors belong to the SITE, not the project ────────────────────
    # A TeePublic account may serve no project at all, so resolving its
    # sign-in form through a project would hand it FineArtAmerica's — which
    # is how it would end up looking for an "artist login" link that does not
    # exist on TeePublic.
    site = (account.target_site or "").lower()
    base_key = f"selectors_{site}" if f"selectors_{site}" in DEFAULTS else "selectors"
    selectors = dict(get_setting(db, base_key, project=project))
    if account.selectors_json:
        try:
            selectors.update(json.loads(account.selectors_json))
        except (TypeError, ValueError):
            pass

    data: dict[str, Any] = {
        "id":                 account.id,
        "project_id":         project.id,
        "project_slug":       project.slug,
        # Every project this account serves, so a screen can say "shared with
        # MUSIK" instead of implying it belongs to whichever one you are
        # standing in.
        "project_ids":        project_ids_for_account(db, account.id),
        "name":               account.name,
        "target_site":        account.target_site,
        "email":              account.email,
        "profile_url":        account.profile_url,
        "chrome_profile_dir": account.chrome_profile_dir,
        "daily_limit":        account.daily_limit,
        "rotation_order":     account.rotation_order,
        "rotation_size":      account.rotation_size,
        "is_enabled":         bool(account.is_enabled),
        "paused_until":       account.paused_until.isoformat() if account.paused_until else None,
        "pause_reason":       account.pause_reason,
        # Distinguishes "paused right now" from "was paused, and here's what
        # happened". The UI shows the first in red and the second in grey with
        # a dismiss button — they are very different messages to wake up to.
        "pause_active":       bool(account.paused_until
                                   and account.paused_until > datetime.utcnow()),
        "last_run_at":        account.last_run_at.isoformat() if account.last_run_at else None,
        # Banned is a separate, permanent state — never inferred from
        # is_enabled, because "switched off" and "closed by the marketplace,
        # its listings gone" need very different actions.
        "banned":             bool(account.banned_at),
        "banned_at":          account.banned_at.isoformat() if account.banned_at else None,
        "banned_reason":      account.banned_reason,
        "replaced_by_id":     account.replaced_by_id,
        "timings":            timings,
        "selectors":          selectors,
    }
    if include_secret:
        data["password"] = decrypt_secret(account.password_enc)
    return data


def upload_settings_payload(
    db: Session, *, project: Optional[Project] = None,
) -> dict[str, Any]:
    """The subset of settings a node needs for an upload run."""
    return {
        "sequential":      get_setting(db, "upload_sequential", project=project),
        "max_attempts":    get_setting(db, "upload_max_attempts", project=project),
        "title_template":  get_setting(db, "title_template", project=project),
        "keywords_static": get_setting(db, "keywords_static", project=project),
        "storage_root":    get_setting(db, "storage_root", project=project),
        "poll_interval_s": get_setting(db, "poll_interval_s", project=project),
        "schedule_mode":   get_setting(db, "schedule_mode", project=project),
        "daily_start_hour": get_setting(db, "daily_start_hour", project=project),
        "poll_interval_idle_s":    get_setting(db, "poll_interval_idle_s", project=project),
        "poll_idle_after_min":     get_setting(db, "poll_idle_after_min", project=project),
        "node_log_retention_days": get_setting(db, "node_log_retention_days", project=project),
    }


def process_settings_payload(
    db: Session, *, project: Optional[Project] = None,
) -> dict[str, Any]:
    """Everything a node needs for a Photoshop run, script included."""
    return {
        "script":           render_process_script(db, project=project),
        "script_version":   script_version(db, project=project),
        "photoshop_exe":    get_setting(db, "photoshop_exe", project=project),
        "storage_root":     get_setting(db, "storage_root", project=project),
        "timeout_s":        get_setting(db, "process_timeout_s", project=project),
        "warmup_s":         get_setting(db, "photoshop_warmup_s", project=project),
        "restart_every":    get_setting(db, "photoshop_restart_every", project=project),
        # Echoed back so the node's own log can state what it is applying —
        # the test log printed "work ?px -> out ?px" without these.
        "work_width":       get_setting(db, "work_width", project=project),
        "output_width":     get_setting(db, "output_width", project=project),
        "batch_size":       get_setting(db, "process_batch_size", project=project),
        "output_suffix":    get_setting(db, "output_suffix", project=project),
        "poll_interval_s":  get_setting(db, "poll_interval_s", project=project),
        "schedule_mode":    get_setting(db, "schedule_mode", project=project),
        "daily_start_hour": get_setting(db, "daily_start_hour", project=project),
        "poll_interval_idle_s":    get_setting(db, "poll_interval_idle_s", project=project),
        "poll_idle_after_min":     get_setting(db, "poll_idle_after_min", project=project),
        "node_log_retention_days": get_setting(db, "node_log_retention_days", project=project),
    }


# ═════════════════════════════════════════════════════════════════════════
#  WORKER NODE AUTH
# ═════════════════════════════════════════════════════════════════════════

def hash_token(token: str) -> str:
    return hashlib.sha256((token or "").encode()).hexdigest()


def create_node(db: Session, *, name: str, capabilities: str = "process,upload") -> tuple[WorkerNode, str]:
    """
    Register a node and return it with its plaintext token. The token is
    shown once at creation and only its hash is stored — same contract as
    any API key.
    """
    token = secrets.token_urlsafe(32)
    node = WorkerNode(
        name=name.strip(),
        token_hash=hash_token(token),
        capabilities=capabilities,
    )
    db.add(node)
    db.flush()
    return node, token


def authenticate_node(db: Session, token: str) -> Optional[WorkerNode]:
    if not token:
        return None
    node = (
        db.query(WorkerNode)
          .filter(WorkerNode.token_hash == hash_token(token),
                  WorkerNode.is_enabled == 1)
          .first()
    )
    if node is not None:
        node.last_seen_at = datetime.utcnow()
    return node


def rotate_node_token(db: Session, node: WorkerNode) -> str:
    token = secrets.token_urlsafe(32)
    node.token_hash = hash_token(token)
    return token


# ═════════════════════════════════════════════════════════════════════════
#  JOBS (batch runs + Test & Debug)
# ═════════════════════════════════════════════════════════════════════════

def create_job(
    db: Session, *, kind: str, payload: Optional[dict] = None,
    project_id: Optional[int] = None, requested_by: Optional[str] = None,
) -> PipelineJob:
    job = PipelineJob(
        project_id=project_id,
        kind=kind,
        status="queued",
        payload_json=json.dumps(payload or {}),
        requested_by=requested_by,
    )
    db.add(job)
    db.flush()
    return job


def claim_job(
    db: Session, *, node: str, kinds: Optional[list[str]] = None,
) -> Optional[PipelineJob]:
    """
    Take the oldest queued job the node can handle.

    Test jobs are prioritised over batch work: when you're debugging you want
    your one-image test to run now, not behind a 40-image batch.
    """
    query = db.query(PipelineJob).filter(PipelineJob.status == "queued")
    if kinds:
        query = query.filter(PipelineJob.kind.in_(kinds))

    jobs = query.order_by(PipelineJob.created_at.asc()).limit(25).all()
    if not jobs:
        return None

    jobs.sort(key=lambda j: (0 if j.kind.startswith("test_") else 1, j.created_at))
    job = jobs[0]
    job.status = "running"
    job.claimed_by = node
    job.started_at = datetime.utcnow()
    return job


def append_job_log(db: Session, job: PipelineJob, message: str, *, level: str = "info") -> None:
    """
    Append one line to a job's log. This is what the dashboard's Live Console
    tails, so the node calls it as it goes rather than dumping at the end —
    that's the difference between watching a failure happen and guessing.
    """
    now = datetime.utcnow()
    stamp = now.strftime("%H:%M:%S")
    prefix = {"error": "ERROR", "warn": "WARN", "ok": "OK"}.get(level, "")
    line = f"[{stamp}] {prefix + ' ' if prefix else ''}{message}"
    job.log_text = ((job.log_text or "") + line + "\n")[-200_000:]
    # ── THE HEARTBEAT ───────────────────────────────────────────────────
    # Every log line the node writes lands here, so this is the one place
    # that knows a job is still alive. Stamped here rather than at each
    # caller for the same reason the log itself is: one definition, and no
    # path that reports progress without also proving it is breathing.
    job.last_report_at = now


def finish_job(
    db: Session, job: PipelineJob, *, ok: bool,
    result: Optional[dict] = None, error: Optional[str] = None,
) -> None:
    job.status = "done" if ok else "error"
    job.finished_at = datetime.utcnow()
    job.progress = 100 if ok else job.progress
    if result is not None:
        job.result_json = json.dumps(result)
    if error:
        job.error = error[:4000]


# ═════════════════════════════════════════════════════════════════════════
#  DASHBOARD AGGREGATES
# ═════════════════════════════════════════════════════════════════════════

def get_secret(db: Session, key: str, *, project=None) -> str:
    """
    Read a stored credential, decrypting it.

    Tolerates a plaintext value: settings written before encryption existed,
    or pasted straight into the database during a debugging session, would
    otherwise fail to decrypt and look like "no key configured" — which sends
    you hunting in the wrong place entirely.
    """
    raw = str(get_setting(db, key, project=project) or "").strip()
    if not raw:
        return ""
    try:
        return decrypt_secret(raw)
    except Exception:
        return raw


def _default_project_id(db: Session) -> Optional[int]:
    """
    The default project's id, read (never created) by slug.

    A plain lookup rather than ensure_default_project() so that scoping a
    query can't insert a row as a side effect.
    """
    row = db.query(Project.id).filter_by(slug=DEFAULT_PROJECT_SLUG).first()
    return row[0] if row else None


def project_scope(project_id: Optional[int], *, default_project_id: Optional[int] = None):
    """
    Scope a MasterTitle query to a project, treating NULL as the DEFAULT one.

    Titles imported through the admin CSV/XLSX importer are created without a
    project_id, and the 100k rows that predate multi-project support are NULL
    too. Matching on equality alone would make all of them invisible.

    ════════════════════════════════════════════════════════════════════════
    WHY default_project_id IS NOT OPTIONAL IN PRACTICE
    ════════════════════════════════════════════════════════════════════════
    This used to fold NULL into EVERY project's scope. That was harmless while
    there was one project and quietly catastrophic the moment there were two:
    the celebrity project's Title List would show all 101,605 movie rows, its
    worker queue would hand them out, and its pipeline would send movie
    posters to the celebrity marketplace account.

    NULL means "the default project" and nothing else. Callers that know the
    default pass it; the two-argument form is the one to use.

    Passing `default_project_id=None` keeps the old behaviour of folding NULL
    in, which is still correct when the caller has already established that
    the project IS the default one.
    """
    if not project_id:
        return sa_true()
    if default_project_id is None or project_id == default_project_id:
        return or_(MasterTitle.project_id == project_id,
                   MasterTitle.project_id.is_(None))
    return MasterTitle.project_id == project_id


def funnel_counts(db: Session, *, project_id: Optional[int] = None) -> dict[str, int]:
    """
    The Pipeline tab's headline numbers: how many live posters sit at each
    stage, plus what is complete-but-not-yet-greenlit (the actionable
    backlog).
    """
    query = (
        db.query(SavedPoster.pipeline_status, func.count(SavedPoster.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.deleted_at.is_(None))
          .filter(project_scope(project_id,
                                default_project_id=_default_project_id(db)))
    )

    counts = {
        "awaiting_greenlight": 0, "greenlit": 0, "processing": 0,
        "processed": 0, "uploading": 0, "uploaded": 0,
        "failed_processing": 0, "failed_upload": 0, "skipped": 0,
        # Retired by the owner. Without its own key these pictures were in
        # no box at all, so the boxes did not add up (v287).
        "unusable": 0,
    }
    for status, count in query.group_by(SavedPoster.pipeline_status).all():
        if status is None:
            continue
        if status in counts:
            counts[status] = count

    # Poster-based, matching greenlight_titles' own decision rule — so the
    # number here is exactly what clicking Greenlight would promote.
    backlog_q = (
        db.query(func.count(SavedPoster.id))
          .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
          .filter(SavedPoster.deleted_at.is_(None),
                  MasterTitle.status == "complete",
                  awaiting_greenlight_poster_filter())
          .filter(project_scope(project_id,
                                default_project_id=_default_project_id(db)))
    )
    counts["awaiting_greenlight"] = backlog_q.scalar() or 0

    return counts


def attention_count(db: Session, project: Project) -> int:
    """
    The NEEDS ATTENTION number, for the Pipeline tab and the home page.

    ONE question asked by both badges (v287). Before, the Pipeline tab
    counted failures and stalled claims, the home page counted failures
    only, and NEITHER counted step 2 giving up or OpenAI refusing a batch —
    so both read 0 while the Needs Attention page listed work that only the
    owner can unstick. Each line below matches a list on that page.
    """
    from .models import AIBatch

    scope = project_scope(project.id, default_project_id=_default_project_id(db))
    now = datetime.utcnow()
    stale_cutoff = now - timedelta(
        minutes=int(get_setting(db, "claim_timeout_min", project=project) or 30))
    # The same rule as the list it counts: not a node still at work
    # (live_claim_nodes). Claim age alone counted a healthy batch.
    live = live_claim_nodes(db, stale_cutoff)

    def posters(*conds):
        return (db.query(func.count(SavedPoster.id))
                  .join(MasterTitle, SavedPoster.master_title_id == MasterTitle.id)
                  .filter(SavedPoster.deleted_at.is_(None), scope, *conds)
                  .scalar() or 0)

    failed_painting = posters(SavedPoster.pipeline_status == "failed_processing")
    # A claim that stopped reporting: nothing is marked failed and nothing
    # moves, which is the stoppage a failure count misses.
    stalled_painting = posters(SavedPoster.pipeline_status == "processing",
                               SavedPoster.claimed_at.isnot(None),
                               SavedPoster.claimed_at < stale_cutoff,
                               or_(SavedPoster.claimed_by.is_(None),
                                   SavedPoster.claimed_by.notin_(live or [""])))
    failed_upload = (db.query(func.count(UploadTracking.id))
                       .filter(UploadTracking.status == "failed",
                               UploadTracking.project_id == project.id)
                       .scalar() or 0)
    stalled_upload = (db.query(func.count(UploadTracking.id))
                        .filter(UploadTracking.status == "uploading",
                                UploadTracking.claimed_at.isnot(None),
                                UploadTracking.claimed_at < stale_cutoff,
                                or_(UploadTracking.claimed_by.is_(None),
                                    UploadTracking.claimed_by.notin_(live or [""])),
                                UploadTracking.project_id == project.id)
                        .scalar() or 0)
    step2_gave_up = (db.query(func.count(ProcessedImage.id))
                       .join(SavedPoster, ProcessedImage.saved_poster_id == SavedPoster.id)
                       .filter(ProcessedImage.project_id == project.id,
                               ProcessedImage.is_current == 1,
                               ProcessedImage.review_status == "step2_failed",
                               SavedPoster.deleted_at.is_(None))
                       .scalar() or 0)
    # One line on that page however many pictures it held, so one here.
    from .ai_batches import open_refusal
    batch_refused = 1 if open_refusal(db, project) is not None else 0
    return (failed_painting + stalled_painting + failed_upload + stalled_upload
            + step2_gave_up + batch_refused)


def waiting_to_upload_count(db: Session, project: Project) -> int:
    """
    Pictures with an upload queued or under way — the home page's "waiting
    to upload". It used to add the funnel's processed and uploading boxes,
    and "processed" also holds every picture still waiting for review or
    for step 2, which are not waiting to upload at all (v287).
    """
    return (db.query(func.count(func.distinct(UploadTracking.saved_poster_id)))
              .join(SavedPoster, UploadTracking.saved_poster_id == SavedPoster.id)
              .filter(UploadTracking.project_id == project.id,
                      UploadTracking.status.in_(("pending", "uploading")),
                      SavedPoster.deleted_at.is_(None))
              .scalar() or 0)


def upload_history(db: Session, *, days: int = 30, account_id: Optional[int] = None) -> list[dict]:
    """Per-day upload counts for the dashboard chart, zero-filled so the
    chart shows gaps as gaps rather than compressing them away."""
    today = local_today()
    start = today - timedelta(days=days - 1)

    query = (
        db.query(func.date(UploadTracking.uploaded_at), func.count(UploadTracking.id))
          .filter(UploadTracking.status == "uploaded",
                  UploadTracking.uploaded_at.isnot(None),
                  func.date(UploadTracking.uploaded_at) >= start.isoformat())
    )
    if account_id:
        query = query.filter(UploadTracking.account_id == account_id)

    raw = {str(day): count for day, count in query.group_by(func.date(UploadTracking.uploaded_at)).all()}
    return [
        {"date": (start + timedelta(days=i)).isoformat(),
         "count": raw.get((start + timedelta(days=i)).isoformat(), 0)}
        for i in range(days)
    ]
