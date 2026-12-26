# Decisions — newest first

One line per decision: date · what was decided · why · where the detail lives.
A replaced decision stays here, marked SUPERSEDED, never deleted.
Older decisions are tagged `DECIDED <date>` where they apply (in the docs and
in `AUDIT.md`); search for `DECIDED` to find them.

- 2026-12-26 · TRAVEL UPLOADS SPREAD OVER THE NIGHT (v351, node 1.42.0): the run starts at a random minute from 01:00 to
  03:00 and ends 5 to 6 hours later, never past 09:00, with a random wait after each design (100 designs: 0 to about 5
  minutes; never over 30, so a few designs finish early). Quotes unchanged. Why: a test of whether FineArtAmerica's button /
  form error follows short waits, so every try is kept with its real wait in `upload_attempts` · owner: "start anytime
  between 1 to 3 ... max is 6 hours from then", "it has to finish no less than 8 and no more than 9", "The random part is so
  I test faa error". The browser stays open through the waits: MEASURED, the node signs in every time it opens Chrome (all
  101 earnings reads), so one design per Chrome would be about 100 sign-ins a night. A queued job or PAUSE ends the batch
  early. Settings (travel only): `upload_run_at` 01:00, `upload_run_spread_min` 120, `upload_run_window_hours` 6,
  `upload_pace_enabled` on · `app/upload_pace.py`, `tools/test_upload_pace.py`. Replaces the 03:00 start of 2026-12-04 for travel.
  A new vintage account later: 19:00 to 00:30 fits beside both (talked over, not decided).
- 2026-12-26 · FineArtAmerica's recently sold prints are saved for 30 days, to choose the next niche (v349). The owner asked
  for 3 refreshes at midnight; built as 6 saves a day (every 4 hours, midnight included), because a refresh only shuffles
  the same sales (measured). Pictures follow one every 15 s. When the 30 days end, read `sales.jsonl` with him; anything
  owned by somebody (films, people, brands) is left out of the niche list · `app/market.py`, `docs/facts/FAA_BEHAVIOUR.md`.
- 2026-12-25 · Every quote poster not on the shop is scrapped and drawn again with the engine of 2026-12-25 (v347); what is on
  the shop keeps its design · owner: "The new engine is approved, do the restart" · `render/README.md`, "Start again"; the
  count he agrees to is recorded in `quote_engine/DECISIONS.md`.
- 2026-12-23 · Uploads of this repository use the older GitHub sign-in saved on this computer, not the `i11usination` one · owner: "Yes, use it" · `docs/FAILURES.md`.
- 2026-12-23 · Teaching round (v346): the owner checks 300 worker pictures by hand once. FINE then KEEP shows the picture
  to the worker as "Fine"; KEEP alone only counts; a replacement shows as "Changed", both pictures and the reason. The
  worker sees the Examples page only after SHOW, for 7 days. Brave's pictures of each place are saved for the later
  green-light / red-light check, which is NOT built: it learns on 200 and is tested blind on 100, after more talk with the
  owner · it should lighten the checking, now about 4,600 pictures behind · `app/teaching.py`, `tools/test_examples.py`.
- 2026-12-17 · Quote posters: no long quote has its first line in another font (v343). The 27 waiting ones are
  re-rendered; the two quotes on the shop stay · owner: "remove this type where the first line is a different font" ·
  `quote_engine/DECISIONS.md`.
- 2026-12-16 · Quote posters: new engine in (v341). Author signatures in four new faces, the two old script fonts gone
  everywhere, red back as rust on large type only. The parked quotes are re-rendered. SUPERSEDES the stop-gap in the
  next entry · the owner saw real posters and said ship it · `quote_engine/DECISIONS.md`.
- 2026-12-16 · Quote posters: no light red (salmon small text on black) and no script type until the next engine brings the
  new signature fonts (v340). Waiting posters showing the light red are re-rendered; the shop's stay. Detail:
  `quote_engine/DECISIONS.md`.
- 2026-12-16 · Quote posters: no plum and no green second colour (v339).
  Waiting posters that show one are re-rendered, most popular first, before
  new quotes; the shop's posters stay (his 2026-12-12 answer). Teal, red,
  blue and ochre stay · owner: "i dont like the pink color (i assume its
  plum?) remove it, together with the green color" ·
  `quote_engine/DECISIONS.md`, `quotes.retire_unwanted`
- 2026-12-12 · Quote posters: no key word set apart on any quote (v336).
  Waiting posters with a highlight are re-rendered plain, most popular
  first, before new quotes; the shop's posters stay. SUPERSEDES the
  2026-12-08 "per quote only, never site-wide" for the highlight · owner:
  "lets just get rid of keyword highlights", "i would rather i do popular
  ones not leave them for last" · `quote_engine/DECISIONS.md`
- 2026-12-10 · Quote posters: at least 20 posters between a quote's two
  colours, and never two of one colour in a row (v334, node 1.40.0). Hard
  rules: a poster that may not go waits, if need be until more quotes are
  approved. The quotes Pipeline page says how many more to approve before
  the next run to fill the day · owner: "Yes, build both" ·
  `quote_engine/DECISIONS.md`, `quotes.order_spaced`, `quotes.approve_more`
- 2026-12-09 · The daily upload limit counts from midnight Nairobi, not
  the last 24 hours (v331). Each account's run starts at its set time
  (Inner Eye Press 10:00) and uploads until 100 or an empty queue.
  SUPERSEDES the 2026-11-05 rolling 24 hours · owner: "Use nairobi time",
  "a new day typa reset"; by hand he could always upload 100 more the
  next morning. Risk he accepted: 9 Dec put about 195 within one day
  (FineArtAmerica logged an account out after 201 on 5 Nov) · `PIPELINE.md`
- 2026-12-07 · TOKEN-SAVER applies to this chat too. Where it differs, the
  project wins: open items stay in `OPEN_ISSUES.md`, `TO_TEST.md` and
  `tools/PENDING_DEPLOY.md` (no `docs/OPEN.md`); no first-run survey, since
  the map, playbook and decisions file exist · owner: "Keep the project's"

- 2026-12-07 · DEPLOY LOCK (v312): two chats now change this repo and
  `deploy_cli.py` commits every changed file, so a deploy may only carry
  files the deploying chat claimed (`tools/work_claims.py`); `*.md` and
  `app/config.py` are shared. It also refuses an APP_VERSION already in
  `DEPLOY_LOG.md`, and a good deploy releases that chat's claims · owner
  "GO" on the plan, after the quote chat was agreed · `tools/test_work_claims.py`
  (16 checks, 4 sabotages red). `deploy_gui.py` has no such check; the owner
  no longer deploys by hand.

- 2026-12-07 · The owner works on autopilot: chats don't disturb him for
  progress. When truly blocked on him, a chat launches `../notify_owner.py`,
  a full-screen alert on top of everything with three beeps, logged to
  `notify_log.txt` · owner: "hijack my screen if it really needs my input"

- 2026-12-07 · The quote-poster renderer may run on the shared server as a
  SECOND service, `render`, in the Compose project `poster` (folder
  `/opt/poster`), capped at about 1 core and 2 GB of memory (raised from 1.5 GB the same
  day, owner: "ok 2gb"; the renderer is set to be stopped first when memory
  runs short, because the server has no swap), at the lowest
  CPU priority, one worker, nonstop. No other machine (owner: "sticking to
  the hetzner server"). Full-size files go straight to the Storage Box;
  the server keeps only small previews. Measured that day: 3.7 GB total,
  poster web 446 MB, the study site about 150 MB · owner: "Yes, capped
  container" · `docs/SERVER.md`, `quote_engine/REQUESTS_TO_ENGINE.md`

- 2026-12-05 · The daily upload run's window is opened by the node's first
  "how much room" question of the period too, and outside the window that
  answer is 0 (v311). v308 opened it only on a request for uploads, which
  the node never sends with no room, so a full morning moved the run to
  the afternoon for good · found live, Sat 5 Dec · `pipeline_api.upload_quota`

- 2026-12-05 · A QUICK NOTE button types its note into the zoom's comment
  box only if that note is not already there (whole comma-separated part,
  any case) (v310) · owner: double clicks by mistake typed it twice "which
  happens alot" · `poster_lightbox.js` `loadQuickNotes`,
  `tools/test_quick_note_once.py`

- 2026-12-05 · ENDLESS SIGN-IN (built v310): the sign-in cookie lasts 400
  days (Chrome's longest) and every answer to a signed-in browser sets it
  again, so a browser used once in 400 days never signs out. It was 14 days
  from sign-in, never renewed. A switched-off or removed user is still
  refused on every request; changing SESSION_SECRET signs everyone out ·
  owner: "make it endless sign in" · `main.renew_sign_in`,
  `tools/test_endless_sign_in.py`

- 2026-12-05 · RENAME, ZOOM, NEW REVIEW ORDER (built v309):
  (1) a pencil beside the name in Worker Images' zoom renames the title.
  `title` and the FineArtAmerica name change (where the listing name is the
  title or contains it); the worker's search words and every folder and file
  keep their old names. Refused for a title already on FineArtAmerica, a
  name another title of the project has, one FAA would refuse or cut.
  (2) Middle-click zooms any picture in that zoom and on Approve Artwork at
  the mouse (middle-click only switches it on, owner 2026-12-05: the wheel
  zooms 1x-8x, left-drag moves, Esc or another
  middle-click ends); the browser's middle-button autoscroll is off there.
  (3) Approve Artwork's full-screen compare (Z, click on a picture) is gone;
  with step 2 the card reads STEP 1 | WORKER PHOTO | STEP 2 · owner's asks
  and answers 2026-12-05 ("and preserve would not look aesthetic", "i dont
  use it", "hold and drag") · `app/title_rename.py`,
  `app/static/js/image_zoom.js`, `tools/test_title_rename.py`

- 2026-12-04 · ONE DAILY UPLOAD RUN (built v308; travel's 03:00 start SUPERSEDED 2026-12-26, see the top): new uploads are handed out
  only in a window that opens at 03:00 Nairobi (`upload_run_at`) on the
  node's first ask and stays open 6 hours (`upload_run_window_hours`); if the
  node is off at 03:00 the window opens when it comes back. Inside it, runs
  of up to 40 go until the 100 is used. A failed upload waits 60 minutes
  (`upload_retry_after_min`) before its retry; a logged-out account still
  stops the run. The 100-in-24-hours rule stays underneath. The window opens
  on the first ask even with no room, so one late day costs the next morning
  instead of moving every later day. Switch: `upload_run_enabled`. 03:00
  keeps clear of the 22:00 earnings window · owner: "I would have preferred
  it just uploads 100 in one go", answers 1-3 · `pipeline.upload_run_state`,
  `tools/test_upload_daily_run.py`

- 2026-12-03 · RE-EDIT A LIVE POSTER (built v306; first called "pull back",
  renamed because PULL BACK SELECTED already means un-greenlight): a RE-EDIT
  button on the title search takes a live poster onto Approve Artwork's own
  RE-EDITS door; it is redone with REPAINT, a Photopea edit or USE MY OWN
  PICTURE, painted LIVE even with batches on, and approved WITHOUT queuing an
  upload. The owner DOWNLOADs the new print file and swaps it on
  FineArtAmerica by hand. The old Storage Box files are deleted only when he
  ticks REPLACED ON FAA; the listing record then moves to the new picture.
  Names never clash: a repaint is attempt MAX+1 (`_vN`), a step 2 redo
  `_step2-N`, and `reedit.safe_print_path` moves a print file that would land
  on the old name to `_reN` · owner's answers 2026-12-03 · `app/reedit.py`,
  `check_reedit_old_files_untouched`, `tools/test_reedit.py`
- 2026-12-01 · The live painting prompt is the round 20 "Towerfix" prompt (owner:
  "lets settle for round 20 prompt as default"); it replaces the 2026-11-04
  "$60 prompt". Round 20 adds a blur rule, a weaving fallback, "keep the
  photograph's own viewpoint" and drops "terminals like its parts against the
  sky" · pointy towers invented from blurry photos cost reruns · the owner
  turned down the revamp (round 22) · `prompts/README.md`, old text in
  `prompts/deprecated/painting_main_2026-11-04.txt`
- 2026-12-01 · Slow pages are caught two ways: Needs Attention lists any page
  that took 2 s or more since the restart, and every deploy times every page on
  a copy of the live data and prints the ones at 1 s or more · Peek worker
  (3.5 s) and Review (2.65 s) were slow for weeks and only the owner noticed;
  test databases are too small to show it · `tools/speed_sweep.py`,
  `main._SLOW`, `tools/test_slow_pages.py` (v305)
- 2026-12-01 · When a Junique upload run stops by itself (a failed design, Chrome
  closed, every shop full, an unexpected error), the uploader shows a red box on
  top of every window and beeps every 2 s until OK (10 minutes at most). Stop
  pressed by the owner gives no box · owner's request: long runs (20+) must not
  fail silently · `junique_upload.py` `App.alert`, `test_window.py` 3b (laptop
  tool, no deploy)
- 2026-12-01 · The Junique uploader leaves Shower Curtain, Fleece Blanket
  (1:1) and Beach towel (5:4) OFF on every new design (they were on); every
  other product keeps its state. Designs already on Junique are not changed ·
  owner's request; these are the three Junique's low-resolution box named
  (2026-11-26) · `junique_upload.py` `PRODUCT_RULES`, `test_window.py` 5a,
  `docs/facts/JUNIQUE.md` "The products screen" (laptop tool, no deploy)
- 2026-11-26 · Junique uploads fill one shop to 100, then the next
  (`tools/junique/shops.json`, in order; the owner adds a third later). The
  tool counts its own uploads per shop (older ones and Taj Mahal by hand =
  Shop 1, 95 on that day, matching Junique) and also reads Junique's counter;
  a shop Junique shows full is passed over · owner's request · `ledger.py`
  `current_shop`, `junique_upload.py` `open_shop` (laptop tool, no deploy)
- 2026-11-26 · The 5 hand uploads Junique's quality check deactivated (Christ
  the Redeemer, Mount Everest, Mount Rushmore, Tehran, Vatican City; pre-grain
  files) are marked "fetch again" in `MANUAL_UPLOADS.csv`; the owner deletes the
  old designs on Junique himself; the uploader's "Fetch re-uploads only" button
  fetches just the "fetch again" picks, never the queue · owner's request ·
  `tools/junique/ledger.py` `redo_list`, `fetch(only=)` (laptop tool, no deploy)
- 2026-11-17 · Worker pictures the owner turns down (any flagged one, and any
  he deletes himself) are moved to `data/rejected_originals/` with a line in
  `index.jsonl`, not deleted; the admin's own picks are still deleted · owner:
  "Yes, sharpen rules" (keep flagged originals for a fair re-test of the AI
  picture check) · costs about 175 KB a picture on disk · `app/rejected_originals.py` (v302)
- 2026-11-17 · After every deploy that changes a page, Claude looks at it in the
  desktop app's built-in browser pane, which is signed in as the owner, without
  asking. Claude only looks and never ticks, edits, pays or saves unless asked.
  The owner signs in there himself if it ever shows /login · owner: "look
  always you dont need to ask" · v300 took 21 s live but 0.3 s on test data
- 2026-11-17 · Usage's WORKER PAY table sorts both money columns by the
  month the pictures were SAVED (v300). Paid KES = pictures paid, each at its
  run's rate (taken-back advances excluded); Pay KES = that plus the pictures
  still to pay at today's rate; a new To pay column counts them. Replaces the
  v298 "Paid = runs ending that month" and "Pay = pictures × today's rate",
  which made fully paid months look over- or under-paid. Live check: 22,247
  KES sent = Sep 5,165 + Oct 12,217 + Nov 4,865 (`MEASURED 2026-11-17`) ·
  owner: "whats difference between pay and paid", then "Yes, change it"
- 2026-11-17 · Usage shows the two server bills (Hetzner $14.09, Contabo
  €24.50, editable, stored as app settings `server_cost_*`) and each worker's
  pictures and KES per month, small, under the charts and never in them; a
  top-bar pill reminds from the 24th until Paid is ticked
  (`server_bill_paid_month`), then returns next 24th. Pay KES = payable
  pictures × today's rate, so an older month at an older rate is shown at
  today's rate; Paid KES is what runs ending that month really sent (v298); October 2026 counts as paid before
  any tick, so the first pill is 24 Nov (v299)
  · owner: "just like a small thing for me to see", "I can remove it only by
  ticking Paid" · `tools/test_server_bill.py`
- 2026-11-17 · The Google place check is removed (v297): no more Google
  Vision call after each save, no place pill, no PLACE CHECK THIS DAY panel,
  no "Google Vision key" or on/off box, no Diagnostics row. The
  `place_check_*` columns stay, unused, so no migration is needed. It cost
  about $5.60 in October (2,592 checks, 808 called "wrong place";
  `MEASURED 2026-11-17`) · owner: "it has no use really when I have to
  manually check anyway ... its not always accurate" · `AUDIT.md` Worker
  Images rows; the deleted module is described in `docs/HISTORY.md`
- 2026-11-05 · The Junique uploader waits only for the page, never a fixed
  time: no 4 s wait for a switch on a card marked "--disabled", no 3 s after
  the picture, checks every 0.1 s, and "Seconds between steps" 0.3 (was 1.0)
  for the few settles left. A last read of every switch before Save catches a
  click that landed on the wrong product. Target: 1 minute per design before
  Publish (Istanbul took about 5) · owner: "Junique needs no moment after each
  click" · `tools/junique/junique_upload.py`; the log's "took:" line measures it
- 2026-11-05 · All 318 old print files are remade with sharpening 80 and
  grain 4 (v295, `app/print_remake.py`); FineArtAmerica uses the same files
  for everything not yet live. The 201 already live there are left as they
  are · owner's instruction ("no need to complicate and separate things") ·
  `docs/FAILURES.md`
- 2026-11-05 · Junique uploads run from the owner's laptop, by clicking in a
  visible Chrome he watches, never by sending requests; the record of what
  went up stays on the laptop until the tool is proven, then moves to the
  server · owner's instruction · `tools/junique/README.md`
- 2026-11-05 · The AI session does every deploy, with `tools/deploy_cli.py`
  (this computer's SSH key, the same proof checks as the deploy window); the
  owner is never told to deploy. The node is still copied by the owner ·
  owner's instruction · `CLAUDE.md`
- 2026-11-05 · Every print file gets sharpening 80 and a grey grain of 4
  after the Lanczos enlargement, instead of AI upscaling · Junique refused 4
  of the first 10 as "upscaled"; this passed for all 4, costs nothing and
  needs no graphics card (Real-ESRGAN also passed but needs Vulkan or ~30 s
  of processor per poster) (v294) · `docs/FAILURES.md`
- 2026-11-05 · The daily upload limit counts the last 24 hours, not a
  calendar day; the node stops a run on a log-out or after 3 failures in a
  row · owner's ask after 101 extra uploads just after midnight Nairobi got
  the account logged out and 117 more failed (v293) · `PIPELINE.md`,
  `docs/FAILURES.md`
- 2026-11-04 · The Usage tab counts spend from the site's own token counts
  only, not OpenAI's admin usage API · owner's choice: the admin key would
  mix in his test keys. Days are UTC days, to match OpenAI's usage page; a
  repaint is any picture for a design that already had one of the same step
  (v292) · `app/ai_usage.py`, `PIPELINE.md`, `AUDIT.md`
- 2026-11-04 · The short "$60" painting prompt with the reworded title is the
  main prompt; the long one is deprecated and kept as a backup · it halves a
  painting's cost (about $60 a month at December volume) and letters about as
  creatively (test round 017) · `prompts/README.md`,
  `prompts/deprecated/painting_long_2026-11-01_NOTE.md`
- 2026-11-02 · Replies are short and in whole plain sentences. Every reply
  still says, in one line, what was checked by running, by reading, and what
  was not checked · owner chose this when TOKEN-SAVER's short status format
  clashed with `docs/PLAIN_WORDS.md` · `docs/PLAIN_WORDS.md`
- 2026-11-02 · CLAUDE.md holds rules and pointers only (about 150 lines); the
  detail moved, word for word, into `docs/` · it was 3,778 lines, about
  38,000 tokens loaded at every session start · this file's history in git
- 2026-11-02 · Bigger jobs go to helper agents on cheaper models: the lead
  keeps judgement and design; building from an existing pattern and running
  tests go to agents, which report back short · owner's choice (TOKEN-SAVER)
- 2026-11-01 · A review batch keeps its designs until it is saved; repaints
  join the next batch (v291) · owner's ask · `AUDIT.md`, `PIPELINE.md`
