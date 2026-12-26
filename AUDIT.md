# Sitewide control audit

Every control on every screen, walked as each role in each project,
**including states only reachable by clicking** (tap a saved image, raise a
flag, open the catalogue). The question asked of each one is not "does it
work" but **"does it do anything in THIS project?"**

**This is a LIVING inventory. Extend it; do not start a new one.**

> First written 2026-08-17. Nothing referenced it, so on 2026-08-27 a fresh
> session re-did most of it from scratch and missed findings this file
> already had. That is the reason `CLAUDE.md` now carries a document index
> and `preflight.py` fails when a document is not linked from it.

---

## How to read a claim in this repo

Every claim carries its PROVENANCE, because the four contradictions found on
2026-08-27 were all the same shape: a guess written in the same voice as a
measurement, and later acted on as fact.

| Tag | Means | How to treat it |
|---|---|---|
| `MEASURED <date>` | Somebody ran it. Numbers are real. | Trust it. If you doubt it, re-run and update the date. |
| `DECIDED <date>` | A choice, not a fact. | Can be revisited — but say why it was decided before overturning it. |
| `LEAD` | A hypothesis nobody has tested. | **Do not act on it as a diagnosis.** Measure it first. |
| `RULE` | Timeless. Applies until the code changes. | No date needed. |

The worked example is `CLAUDE.md` planned item 9: it said the site was slow
because of 201,133 titles, in the same confident voice as the measured facts
around it. Measured, that query costs 0.16s and the real cause was the
network link. It had already been repeated to the owner as fact.

---

## Status of this audit

`MEASURED 2026-08-27` — every DEAD and WRONG row below was re-checked
against the code as it stands today.

**All three root causes from the 17 August pass are FIXED**, and both
entries it left open are now closed — one fixed, one verified as
deliberate. Checking the second turned up a fault the 17 August pass did
not look for, because it walked CONTROLS and this one is in what a control
does after you press it. See "Image downloading" below.

---

## Worker · active title panel

| Control | What it does | MUSIK (in-page) | Movie (external) |
|---|---|---|---|
| `↗ Open source` | Opens the source site | OK — hidden by `search_mode` | OK |
| Paste image URL + SAVE | Downloads from a pasted URL | OK — hidden by `search_mode` | OK |
| SEARCH / DEEP SEARCH | In-page Brave grid | OK | OK — hidden |
| CLEAR / SAVE SELECTED | Acts on grid selection | OK | OK — hidden |
| `↑ DONE PICKING` | Scrolls to the actions | OK | OK — no grid, never shows |
| DONE / SKIP / REOPEN | Title state | OK | OK |

## Worker · saved image, after tapping it

| Control | What it does | MUSIK | Movie |
|---|---|---|---|
| Thumbnail | Opens full size | OK | OK |
| Paste replacement URL | Replaces the file from a URL | **FIXED** — was DEAD, now removed for in-page projects | OK |
| REPLACE | Submits that URL | **FIXED** — same | OK |
| DELETE | Removes it | OK — this is how you re-pick | OK |

`MEASURED 2026-08-27` — `buildPosterCard()` removes both when the mode is
in-page, and now takes the mode as an argument rather than reading the
global, so it cannot drift if the caller ever changes.

## Worker · change-request (flag) card

| Control | What it does | MUSIK | Movie |
|---|---|---|---|
| `↗ Open source` | Links to `source_search_url` | **FIXED** — was WRONG (opened TMDB) | OK |
| VIEW ALL | Catalogue of the title | OK | OK |
| GO TO TITLE | Opens and scrolls to it | OK | OK |
| Paste replacement image URL | Replace the flagged file | **FIXED** — was DEAD | OK |
| REPLACE FILE | Submits it | **FIXED** | OK |
| DELETE FILE | Deletes it | OK | OK |
| SEND FOR APPROVAL | Marks the fix submitted | OK | OK |

`MEASURED 2026-08-27` — gated on `r.search_mode`, the TITLE's own mode.

`DECIDED 2026-08-27` — **the flag list stays scoped to one project.** A
worker standing in MUSIK does not see movie flags at all. The owner
confirmed this is wanted: mixing two niches' change requests in one list is
confusing. Consequence worth remembering: because the list is scoped, the
title's mode and the standing project's mode can never actually disagree
today. The per-title gating above is therefore correctness insurance, not a
live bug fix — it was reported as a live bug and that was wrong.

## Worker · Browse all titles

| Control | MUSIK | Movie |
|---|---|---|
| Year column | **FIXED** — was DEAD (always blank) | OK |
| Type column | **FIXED** — same cause | OK |
| Search / status filter / claim | OK | OK |

`MEASURED 2026-08-27` — `master_browse.html` now applies the same
`no-year` / `no-type` classes the admin Title List uses.

## Worker · Save history, Stats

| Control | Status |
|---|---|
| Project filter | OK — only shown when the worker covers more than one |
| Per-day rows, KES | OK — `DECIDED 2026-09-29` the buckets (paid · eligible · pending · not paid) come from `payments.unpayable_reasons`, the same answer the payment run uses. It used to carry its own copy of the flag rules, which counted admin-added pictures and hid retired-with-pay ones |

`MEASURED 2026-08-27` — Save history is deliberately CROSS-project and
shows a split when a day spans two. That is right: pay is cross-project,
one payment run covers all of a worker's work. Do not "fix" it to match the
queue's scoping.

## Admin · project screens

| Screen · control | Status |
|---|---|
| Review Images tab | OK — shown only when the gate exists and is on, or a backlog remains |
| Title List · type filter | OK — hidden when `has_content_type` is off |
| Title List · year column | OK — hidden via `no-year` |
| Pipeline · Photoshop settings, JSX editor | OK — gated on `processor` |
| Pipeline · GPT settings, prompt, style image | OK — gated on `processor` |
| Pipeline · Test download / process | OK — hidden for GPT projects |
| Pipeline · Test generation | OK — GPT only |
| Worker Images · place pill on each picture, PLACE CHECK THIS DAY panel, CHECKED, IT'S FINE (grid and zoom), order "place check: problems first"; Pipeline · "Check each image is the right place" and "Google Vision key"; Diagnostics · "The place check is answering" | **REMOVED v297** `DECIDED 2026-11-17` — the Google place check is gone: the owner checks every picture by eye and Google was often wrong. Lost: the automatic "maybe the wrong place" hint. The CHECK GOOGLE button in the zoom stays (it only opens Google Images) |
| Worker Images · "Paste URL to add one" (+ ADD) | **REMOVED v239** — replaced by USE MY OWN PICTURE, see below |
| USE MY OWN PICTURE (Worker Images title box and zoom · Changes Requested every card and zoom · Skipped every row · Needs Attention retired-artwork and retired-title rows) | OK `DECIDED 2026-09-27` — ONE dialog (`admin_pick.js`), ONE endpoint (`admin_pick_title`). Link, file, or a PASTED picture (v257: Ctrl+V anywhere in the dialog; on Worker Images also Ctrl+V in the zoom and a PASTE PICTURE button there — the button reads the clipboard only on an https page, so on today's plain-http site it asks for Ctrl+V), optional reason. The new picture arrives first; the worker's picture is withdrawn (worker still paid); the title is finished and a retired one comes back; the pick is saved under the admin's user_id, marked reviewed, and sent straight to painting. The same-picture check only warns here. A title you already flagged asks "use your own picture anyway?" first (v242), except on Changes Requested, where the flag is the card itself. Watched by `check_titles_hold_too_many_pictures`, `check_admin_picks_reach_painting`, `check_withdrawn_pictures_hold_no_waiting_painting` |
| Needs Attention SLOW PAGES (table: page, slowest, average when slow, times slow) | OK `DECIDED 2026-12-01` (v305) — read only. Lists every page the server took 2 s or more to answer since the last restart, Diagnostics excepted (slow on purpose). Fed by `main._SLOW`, not the 500-request ring, which forgets within minutes. Backed by `tools/speed_sweep.py` on every deploy. Watched by `tools/test_slow_pages.py` |
| Worker Images · day on open, NEXT DAY TO REVIEW, title order | OK `DECIDED 2026-09-27` — "unreviewed" means neither reviewed NOR flagged (v240). Titles sort untouched → flagged → reviewed in every order except "flagged first". The page opens on the remembered day only if it still has such pictures, otherwise on the oldest day that has; the button walks to the next such day. One definition: `pictureOwed()` in admin.js, and the same question in `browse_page` |
| Upload · title template help text | **FIXED 2026-08-27** — gated on capability |
| Pipeline · Greenlight · Title Browser | OK — three bulk actions on one selection: greenlight, pull back, send back to the start |
| Pipeline · Greenlight · MODE + MINUTES AFTER K | OK `DECIDED 2026-10-26` (v265) — Automatic now means "paid + kept (K) + unflagged + finished", released by payment and a minute loop (`pipeline.pictures_ready_to_paint`); the minutes box is `keep_wait_min` (default 5). Both are saved AND read per project — before v265 the payment hook read the mode globally, so MANUAL here did nothing |
| Payments · MARK PAID · PAY AHEAD tick | OK (v265) — ticked by default; CONFIRM waits for the server's pay-ahead count. Paying no longer starts painting by itself; the message says how many already-kept pictures went |
| Worker Images zoom · FINE (v346) | OK `DECIDED 2026-12-23` — shown only while the teaching round records. Arms the picture; nothing is saved until KEEP (Enter in the note box also keeps). Not shown for the owner's own pictures |
| USE MY OWN PICTURE · "Why?" with one-press reasons (v346) | OK `DECIDED 2026-12-23` — required while the round records, optional otherwise. Outside Worker Images a replacement adds no row |
| Examples · START / STOP RECORDING | OK (v346) — only decisions made while recording count, up to the target (300). Undo, flag, similar, delete and retire take the row away |
| Examples · SHOW THE WORKER FOR 7 DAYS / HIDE | OK (v346) — hidden by default; the worker's page, list, pictures and menu link all answer to the same check (`teaching.worker_can_see`) and close by themselves |
| Examples · GO TO THE NEWEST · press a picture (full screen, SHOW THE OTHER ONE, CLOSE) | OK (v346) — read only |
| What sells (Marketplace menu, v349) · SAVE FOR 30 DAYS / STOP SAVING | OK `DECIDED 2026-12-26` — starts a fresh 30 days, or stops (asks first). What is saved is always kept |
| What sells · SEE THE SALES, SHOW MORE, press a sale (opens it on FineArtAmerica) | OK (v349) — read only |
| Worker Images · K mark | OK (v265) — also starts painting for paid pictures after the wait; un-pressing takes a queued picture back out |
| Listing check · PUT YOUR DELETED LISTINGS BACK UP panel (RE-UPLOAD, per account) | OK `DECIDED 2026-11-01` (v289) — takes ONLY rows the Listing check read as 410 Page Removed (`pipeline.relistable`), never 404; refuses with 409 when there are none. Each goes back up on its SAME row, first in the queue, with a plain title (`relist_listing`); old address and live time logged. Nothing is sent until the account's daily limit allows. Watched by `check_one_listing_per_title_slot`, `check_relisted_rows_are_sound`; tested by `tools/test_relist.py` |
| Upload tab · account card "N / limit today" and Settings "today N/limit" (v331; "in 24 h" v293-v330) | OK `DECIDED 2026-12-09` — the daily limit counts uploads since midnight Nairobi (`pipeline.uploads_today`, midnight converted to UTC; v293-v330 the last 24 hours); the claim hands out at most what is left. The node stops a run on FineArtAmerica's logged-out page (Error Code 2404, account parked 4 h) and after 3 failures in a row. Tested by `tools/test_upload_limit_24h.py` (both sabotaged) |
| Approve Artwork · USE MY OWN PICTURE (v289) | OK `DECIDED 2026-11-01` — the same dialog and endpoint as the row above, from the picture on screen. Names the pick for painting, so Step 1 OFF still paints it; a deleted listing waiting to go back up moves onto the new picture. Since v290 it also works on a title still LIVE on FineArtAmerica: the live listing's row moves onto the new picture unchanged, and RE-UPLOAD sends the new picture after the listing is deleted (see PIPELINE.md). Refused only while painting or uploading, or with two listings on one account. Watched by `check_own_picks_painted_while_step1_off`, `check_one_listing_per_title_slot` |
| Approve Artwork · NEXT NOT MARKED (*) | OK `DECIDED 2026-11-01` (v290) — goes to the next design after the one on screen that still has a picture with no mark, round to the start once (it says so). LEAVE FOR PHOTOSHOP counts as a mark. Since v291 a repaint that comes back mid-sitting no longer enters the open batch (row below), so * never jumps to one. Key `*` (number pad, or Shift+8); checked after the dashboard's decision keys. Tested by `tools/test_next_unmarked.js` |
| Approve Artwork · A BATCH KEEPS ITS DESIGNS (CONTINUE THIS BATCH) | OK `DECIDED 2026-11-01` (v291) — in the "everything waiting" door the screen remembers the open batch's title ids (`pd_review_batch_v1`, this browser only) and sends them back as `batch` on every reload, so `/review/queue` returns the same designs instead of re-picking the first N. Before this a repaint, being an OLDER design, sorted to the front on reload and pushed a design out. A title decided elsewhere drops out; when none is left a fresh first N is picked. Forgotten only by a save from that door (SAVE & RELEASE or SAVE ONLY WHAT I MARKED); CLOSE keeps it. The date and reruns doors ignore it. The door button reads CONTINUE THIS BATCH (n) while one is open. Tested by `tools/test_review_batch.py` (sabotaged) |
| Approve Artwork · SAVE & RELEASE / SAVE ONLY WHAT I MARKED | OK `DECIDED 2026-09-28` (v244) — no approve-by-default any more. SAVE & RELEASE refuses while any picture in the batch has no mark and jumps to the first bare one; SAVE ONLY WHAT I MARKED (was RELEASE WITHOUT FINISHING THE SKIM) saves the marked ones and leaves bare ones waiting. Nothing unmarked is ever sent. The Photoshop door is unchanged: silence there means "leave it" |
| Zoom (Worker Images) · KEEP button | OK `DECIDED 2026-10-09` (v252) — the keep key as a button, for checking on a phone; same `toggleReviewed`. Reads "KEPT ✓ — UNDO" once kept. Hidden on Changes Requested (`reviewK: false`) |
| Zoom (Worker Images and Changes Requested) · QUICK NOTE buttons in the title bar | OK `DECIDED 2026-10-09` (v250) — one button per line of `flag_quick_notes` (default generic, camera angle); a click types the note into the comment box, after a comma if something is there. Never flags by itself |
| Approve Artwork · PROMPT TEST MODE panel — **REMOVED in v264 (2026-10-23)**, owner's decision: prompts are tested on the laptop (`../site_prompt_tester`). Row kept only as history; nothing below is on the screen any more. (switch, pile, prompt boxes, TEST THE PROMPT ON N, rounds table with REVIEW / TRY THIS ROUND AGAIN, DELETE ALL TEST DATA) | GONE — was OK `DECIDED 2026-09-29` (v249) — while on, every repaint waits in the pile; a round paints the N oldest with the prompt in the box (empty box = main prompt) and is judged KEEP or RERUN only; rounds are kept out of every other door. Off, reruns paint straight away; the pile waits for the button. DELETE removes test records only, never a painting, and only once the mode is off, the pile is empty and no round is painting. See `app/prompt_test.py`. Watched by `check_prompt_test_marks_are_sound` |
| Approve Artwork · background bar (TOP / BOTTOM swatches, two eyedroppers, RESET) | OK `DECIDED 2026-09-29` (v248) — the top colour blends evenly into the bottom one down the picture; both the same means one flat colour. E picks the top, Shift+E the bottom. RESET goes back to the Settings page's two colours (bottom #000000 by default). Stored as one value, "#top/#bottom" (`imagefetch.normalise_background`). Watched by `check_backgrounds_are_readable` and `check_chosen_colour_was_painted` |
| Approve Artwork · RERUN / LEAVE FOR PHOTOSHOP / KEEP keys | OK `DECIDED 2026-09-27` — keys come from `review_key_*` (7 / 8 / 9 by default) and also match the number-pad key with Num Lock off (`keys.js`). LEAVE FOR PHOTOSHOP is sent on save as `hold`: the picture becomes `review_status = 'held'`, leaves the normal queue and its batches, and waits behind JUST THE PHOTOSHOP ONES (v238). In that door silence keeps a picture waiting; only KEEP releases it. A Photopea edit of a held picture is itself held. Watched by `check_left_for_photoshop_is_reachable`. The KEEP key is also Worker Images' "looked at it" key |
| Pipeline · AI PAINTING panel (STEP 1 switch, step 2 counts, SEND N PAINTED PICTURES TO STEP 2, batch list with STOP) | OK `DECIDED 2026-10-28` (v266) — GPT projects only. Step 1 OFF paints only pictures named by hand (`paint_requested_at`, stamped by RETRY, RETRY ALL AFFECTED, RETURN TO PIPELINE, REPAINT and, since v289, USE MY OWN PICTURE). The catch-up is `pipeline.painted_before_step2`; SWAP N LIVE LISTINGS NOW was REMOVED in v289 (RE-UPLOAD replaces it); STOP is `ai_batches.cancel`. Watched by `check_batch_claims_have_an_open_batch`, `check_batches_are_answered_in_time`, `check_step2_work_can_move`, `check_queued_uploads_point_at_released_pictures` |
| Usage · range (7 DAYS / 14 DAYS / 30 DAYS / two dates), filters STEP, KIND, SENT, PROMPT | OK `DECIDED 2026-11-04` (v292) — read only, per project. Every number is from `ai_usage`, one row per paid answer with OpenAI's own token counts, priced at batch rates (live ×2). Days are UTC days, as on OpenAI's usage page. KIND: a repaint is an answer for a design that already had a picture of that step; Test is the dashboard's test generation. PROMPT splits by the time the painting prompt was changed, using the time a batch was SENT. API `/admin/api/usage`. Tested by `tools/test_ai_usage.py` (sabotaged) |
| Usage · tiles (TODAY, 7 DAYS, MONTH SO FAR, MONTH-END FORECAST, PER APPROVED DESIGN, REPAINT RATE) and charts (spend per day with 7-day average, repaint rate, cost per approved design, prompt tokens per painting, pictures per day), TABLE | OK `DECIDED 2026-11-04` (v292) — ▲ red / ▼ green against the period before. Dashed lines mark days a prompt, model, size, quality, style picture or the batch switch changed (`ai_usage.MARKED_KEYS`; group saves log only real changes in `changed`). Older batches are filled in by `ai_usage.sweep` in the GPT worker. Watched by `check_usage_recorded` (a batch collected over 12 h ago with no counts) |
| Usage · SERVERS · MONTHLY (Hetzner, Contabo, edit) | OK `DECIDED 2026-11-17` (v298) — a note, never in the charts; edit asks for a number and saves app setting `server_cost_hetzner_usd` / `server_cost_contabo_eur` (logged `server_price_set`). Nothing is paid. API `/admin/api/usage/costs`, `/admin/api/usage/server_prices`. Tested by `tools/test_server_bill.py` (sabotaged) |
| Usage · WORKER PAY · MONTH BY MONTH | OK `DECIDED 2026-11-17` (v298) — last 12 months, this project, every column by the month pictures were saved (v300): Paid KES = pictures in this worker's runs at each run's rate, minus taken-back advances; To pay = `payable_criteria` pictures not paid, minus 'title already paid'; Pay KES = Paid + To pay × today's rate. Tested by `tools/test_server_bill.py` (project scope and pay rule each sabotaged) |
| Top bar · "Pay servers" pill with Paid tick (admins) | OK `DECIDED 2026-11-17` (v298) — `server_bill.js`; shows from the 24th while `server_bill_paid_month` is older than the due month; ticking Paid stores the month (logged `server_bill_paid`) and hides it until the next 24th. API `/admin/api/server_bill`, `/admin/api/server_bill/paid`. Tested by `tools/test_server_bill.py` |
| (no button) Removing a worker picture: replace, swap, worker DELETE, SKIP, admin DELETE / retire / USE MY OWN PICTURE | OK `DECIDED 2026-11-17` (v302) — a flagged worker picture, or one the admin removes, is moved to `data/rejected_originals/` with a line in `index.jsonl` (title, source address, flag words); others and the admin's own picks are deleted as before; a failed move still deletes. Tested by `tools/test_rejected_originals.py` (sabotaged) |
| Pipeline · Title search · RE-EDIT (A/B per poster) · STAGE "Re-edits of live posters (N)" · per-poster line with CANCEL RE-EDIT, DOWNLOAD, REPLACED ON FAA; Approve Artwork · RE-EDITS (N) door | OK `DECIDED 2026-12-03` (v306) — `app/reedit.py`. RE-EDIT shows only on a poster with an 'uploaded' row; refused while painting, uploading or not approved. The poster leaves every other review door and appears only behind RE-EDITS, old picture included. REPAINT and step 2 of a re-edit are painted one at a time even with batches on (`gpt_worker._paint_one(reedit=True)` runs first). KEEP there queues no upload and never deletes the old live picture's files (it becomes 'superseded'). CANCEL only before anything is redone. DOWNLOAD only once the new picture is approved, named after the listing title. REPLACED ON FAA moves the 'uploaded' rows to the new picture, marks the old 'discarded' and deletes its files after the commit. USE MY OWN PICTURE carries the re-edit to the new poster. REDO STEP 2 usually fails on a live poster: its painting's files went at the first approval. Watched by `check_reedit_old_files_untouched`; tested by `tools/test_reedit.py` (5 guards sabotaged) |
| Worker Images zoom · ✎ beside the title (SAVE NAME / CANCEL, Enter / Esc) | OK `DECIDED 2026-12-05` (v309) — `app/title_rename.py`, route `POST /admin/title/{id}/rename`, logged as `title_rename` with the old names. Changes `title` and the FineArtAmerica name (only where it is the title or contains it); never the search words, folders or files. Refused: already on FineArtAmerica ('uploaded'/'uploading' row), a name another title of the project has (either column, any case), a name FAA refuses or over 100 characters, empty, unchanged. Queued uploads take the new name at claim. Tested by `tools/test_title_rename.py` (5 guards sabotaged) |
| Middle-click zoom · Worker Images and Changes Requested zoom box; every picture on an Approve Artwork card | OK `DECIDED 2026-12-05` (v309) — `app/static/js/image_zoom.js` on `img[data-zoomable]`: middle-click switches zoom on/off without zooming (v310), wheel 1x-8x at the mouse, left-drag moves (taken before the signature drag), Esc ends it before the page's Esc. Middle-button autoscroll off over the pictures and inside `data-zoom-area`. A zoomed card picture survives a redraw (`data-zoom-key`). The signature preview hides on a zoomed poster. Behaviour checked in headless Chrome, not by a stored test |
| Sign-in · how long it lasts | OK `DECIDED 2026-12-05` (v310) — cookie `poster_session`, 400 days, set again on every non-static answer to a browser that sends a cookie we signed (`main.renew_sign_in`); never on the sign-in or sign-out answer. `auth.get_current_user` still refuses a switched-off or removed user. Tested by `tools/test_endless_sign_in.py` |
| Worker Images zoom · QUICK NOTE buttons (GENERIC, CAMERA ANGLE, WRONG PLACE…) | OK (v310) — a note already in the comment box is not typed again, so a double click types it once. Tested by `tools/test_quick_note_once.py` (guard sabotaged) |
| Approve Artwork · compare overlay (Z, click on a picture) | REMOVED (v309, owner: "i dont use it"). With step 2 the card reads STEP 1 painting · worker photo · step 2; buttons stay under their picture |
| Settings · Upload · "Random start (minutes)", "Random waits between designs" | OK `DECIDED 2026-12-26` (v351) — per project, travel only. The server works out each wait (`app/upload_pace.py`); the node (1.42.0) waits with its browser open and asks `/upload/go` before each design. An older node ignores it and uploads one after another. Tested by `tools/test_upload_pace.py` (whole pretend nights, 3 guards sabotaged) |
| Settings · Upload · "Upload once a day", "Daily upload run starts at", "Run stays open (hours)", "Retry a failed upload after (min)"; Upload account rows · RUN OPEN TILL / RUN STARTING / NEXT RUN pill | OK `DECIDED 2026-12-04` (v308) — server-side, in `claim_upload_batch`, read by `pipeline.upload_run_state`. Site-wide (the limit belongs to the account). On by default at 03:00, window 6 h, retry 60 min. The node's own older "Schedule: daily" switch is a different thing (start hour, then until midnight) and stays on continuous. Tested by `tools/test_upload_daily_run.py` (4 guards sabotaged) v311: the node's room question (`/upload/quota`) also opens the window and answers 0 outside it, because the node never asks for uploads with no room |
| Settings · STEP 2 (THE FLATTEN) AND BATCHES | OK (v266) — step2_* settings plus `openai_batch_enabled`, batch timings. Global default step 2 OFF; travel turns it on in PROJECT_DEFS, with the owner's prompt |
| Approve Artwork · REPAINT (7) / REDO STEP 2 (6) · version labels "v2 step 2" | OK (v266) — on a step-2 project RERUN reads REPAINT (both steps, stamped so it paints with step 1 off); REDO STEP 2 flattens again from the painting on screen, or the one behind a step-2 picture. Step-2 pictures have no colour controls (`can_recolor` false) and their own print-file names (`X_step2.jpg`), and approval never deletes a file the kept picture uses |
| Pipeline · Greenlight · Send titles back to the start | OK — a TESTING tool, live in every project. It reads the Title Browser's ticked rows, scopes through `_title_scope()`, and needs no project gating because every project can be re-painted. `MEASURED 2026-09-09`: the first version called `P.project_scope()` with a query and 500'd on every press |

### FIXED · Upload title template help text

`MEASURED 2026-08-27` — it listed `{year}` and `{content_type}` for every
project, and both render EMPTY where `has_year` / `has_content_type` are
off. It was inviting the owner to build a listing template with a hole in
it. Now assembled from the project's declared capabilities, like every other
control on that screen.

### REMOVED v239 · the "+ ADD" box on Worker Images

`TRACED 2026-09-27` — it had four faults, all quiet. It added a SECOND
picture beside the worker's (one picture per title, so both would have been
painted and uploaded, the second listing as "#2"). Its picture never
reached painting on its own, because painting follows payment and the
admin's picture is never paid. On a skipped or untouched title it set the
status to in_progress under the admin's name, which nothing ever finishes.
And it saved under the worker's user_id, so the worker could delete it.
USE MY OWN PICTURE replaces it on every screen (row above).

**But checking it turned up something the 17 August pass did not** — see
the image-download section below.

## Admin · Quote Posters project (no workers, no painting)

`DECIDED 2026-12-08` — the owner: travel mechanisms such as USE MY OWN
PICTURE must not exist in the quotes project. The mode switch is
`quotes_view.is_quotes(project)`. Watched by `tools/test_quotes_screens.py`
(it scans every quotes page and API for travel words, pins the guarded
routes, and has positive controls on travel). Sabotage-tested 2026-12-08.

| Screen · control | Status |
|---|---|
| Needs Attention · retired-artwork, retired-title, painting, step 2, changes-requested and worker cards | **REMOVED for quotes** — `attention_for_quotes()` keeps only node offline, title held, upload failed, stalled and slow pages |
| Needs Attention · QUOTES TAKEN OUT — NEVER UPLOADED (#, quote, reason, by, when) | OK — read only, for your information. A quote taken down by the engine package shows here instead of travel's "Artwork retired by you — reversible" |
| Every travel-only POST (39 routes: USE MY OWN PICTURE, return to pipeline, mark unusable, greenlight, re-edit, GPT prompt and style, recall, worker statuses, flags, revisions, skips) | **REFUSED for quotes** with 409 by `quotes_view.travel_only`. It checks the tab's project AND the target title or poster, so a travel tab cannot act on a quote either |
| Run process, test process, retry processing | **REFUSED for quotes**. RUN UPLOAD NOW and TEST UPLOAD stay: uploads apply |
| Worker Images, Changes Requested, Skipped, Stats, Usage, Peek, Greenlight pages | **REDIRECT** to the quotes Home or Pipeline from a quotes tab. Travel keeps them |
| Approve Artwork · travel's one-title reviewer, Photopea editor | **REMOVED for quotes** (template `{% if not quotes %}`) |
| Title List · worker status filter and bulk status | **REMOVED for quotes**; empty hidden hooks keep `admin_master.js` working |
| Pipeline · register node · CAN RUN PHOTOSHOP | **HIDDEN for quotes**; the box stays ticked, so a node registered here equals one from travel |
| All Projects · Quote Posters card | OK — shows RENDERED (n / total), AWAITING YOU (equals the Approve Artwork badge), TO UPLOAD, LIVE. Travel's card unchanged |
| Pipeline · More quotes to approve before 10:00 tomorrow, to fill the day | OK (v334) — read only, opens the approve page. Counted by `quotes.approve_more`: the real queue, the rest of today, the next run, the 20-poster spacing, 10% for failures. "0, enough are ready" when none are needed |
| Pipeline · UPLOADS column | OK — released; held until N quotes wait; waiting for more approved quotes (the spacing, v334); paused; switched off |
| Pipeline · Working on | OK — "N quotes" plus each known title on its own line; never raw ids |
| Kept for quotes | PAUSE NEW WORK, RUN UPLOAD NOW, node status, Nodes, marketplace accounts, upload settings, page selectors, timings |

## Image downloading — what happens AFTER you press the button

`MEASURED 2026-08-27`. Four controls end in the server fetching a URL a
person typed: the worker's SAVE box, the worker's two REPLACE boxes, and
the admin's "+ ADD" (USE MY OWN PICTURE since v239). All four went through one validator, and it checked
the scheme, the host being non-empty, and the file extension.

**It did not check where the host pointed.** `http://127.0.0.1:8000/x.jpg`
or `http://169.254.169.254/meta.jpg` would make the server fetch its own
admin API, or the cloud provider's credentials endpoint, and write the
result into the workspace as a poster.

There WAS a control for this and it could never be switched on:

  * `RESTRICT_HOSTS` was an ENVIRONMENT VARIABLE, so invisible from the
    dashboard — against the standing rule that anything the owner might
    change lives on a screen.
  * It defaulted to off and `MEASURED 2026-08-27` had always been off.
  * Its allow-list held TMDB only, so switching it on would have blocked
    every MUSIK save — those images come from wherever Brave found them.

`CLAUDE.md` names "allowed hosts" explicitly in the list of things that must
resolve per project. This was a constant in `config.py`.

**Fixed two ways, because there are two different questions here:**

  * Internal, private, loopback and link-local addresses are refused
    ALWAYS, for every project, with no setting. This can never refuse a
    legitimate image, because none is served from such an address. The
    hostname is RESOLVED, not pattern-matched — `sneaky.example.com` can
    point at 127.0.0.1 and a string check waves it through.
  * The allow-list is now `allowed_image_hosts`, a per-project dashboard
    setting. **Blank by default, which is exactly today's behaviour**, so
    nothing changes until someone chooses to narrow it.

`RULE` — and the reason this was missed on 17 August: that pass walked
CONTROLS and asked "does this do anything in this project?". This fault is
not in a control, it is in what four controls share once pressed. **A
control audit and a path audit are different audits.** When a screen's
buttons all funnel into one function, that function needs its own look.

**Three answers, not two.** The first version of the fix treated "could not
resolve that name" the same as "that name is internal" — both refuse, so
the behaviour was right, but the message said "on this server's own
network", which is false for a DNS hiccup and would send someone hunting a
security problem. Same shape as FAA's 410 versus 404. Found because the
sandbox it was written in has no DNS, so the first test run rejected every
legitimate host.

## Shared / master

| Thing | Status |
|---|---|
| Node offline alarm | OK — master dashboard, counts processing *and* uploads |
| Diagnostics | OK — all projects by default, per-project filter, findings tagged |
| Payments, Users, Backups, Activity log, Chat | OK — genuinely account-wide |

---

## Root causes, not symptoms

`RULE` — three of the four faults found on 17 August shared one cause: **a
control was gated on the wrong question, or on nothing at all.**

1. `source_search_url` has no MUSIK override, so it silently inherited
   TMDB. The active-title button escaped this only because it asked
   `search_mode` first; the flag card asked nothing.
2. The replace-by-URL boxes were never gated on anything.
3. `master_browse.html` never received the `no-year` treatment its admin
   equivalent got.

The lesson matches the rule already in `CLAUDE.md`: ask what a mechanism
*serves*, and gate it on the project's declared capability rather than on
whether some value happens to be blank.

`RULE` — and the lesson from this file's own history: **an audit nobody
links to is an audit nobody reads.** All three causes above were correctly
identified on 17 August and two of them were then rediscovered from scratch
ten days later. The finding is worth less than the pointer to it.
