# Post-Production Pipeline

> **READ THE DATE ON EACH SECTION — 2026-09-09.** The DESIGN sections (2, 6,
> 8) are current. The DATA sections (4, 5.2, and the copy step in 5.3) 
> describe the MOVIE era: that catalogue was deleted from the marketplace,
> `scripts/migrate_pipeline.py` was deleted on 2026-09-01, and the database
> is being reset to zero. They are kept as history of what the mechanisms
> did, not as anything to run. A new box today needs only `SETUP_VPS.md`,
> `SETUP_WINDOWS_NODE.md` and `DEPLOY.md`.

Automates everything after a worker finishes a title: Photoshop processing,
permanent archiving, and marketplace uploading. Replaces the two local tools
(`FAA_Real_Paint_FX.jsx` run by hand, `FAA_MovieSeries_Uploader_v2.py` Tkinter
app) and their four sidecar JSON files.

**Read this file first if you are picking up this project.** It covers what
exists, why it's shaped this way, what state the data is in, and what's planned
next.

---

## 1. The whole flow, one image at a time

```
┌─ Linux VPS (178.105.34.144) ────────────────────────────────────────────┐
│  poster_downloader_web — the brain                                      │
│                                                                         │
│  Worker saves posters      → workspace/{user}/{date}/{N. Title (Year)}/  │
│  Admin reviews / flags     → revisions                                  │
│  Admin pays for the week   → PaymentRun  ──auto──►  GREENLIT            │
│                                                                         │
│  poster.db holds ALL pipeline state, settings, scripts and credentials   │
└───────────────────────┬─────────────────────────────────────────────────┘
                        │  HTTPS, bearer token
                        │  /api/pipeline/*
┌───────────────────────▼─────────────────────────────────────────────────┐
│  Windows VPS — the muscle (stateless, disposable)                        │
│                                                                         │
│  worker_service/agent.py loops:                                         │
│    1. jobs      (tests first, then batch runs)                          │
│    2. process   claim → download source → Photoshop → write to storage  │
│    3. upload    claim → read from storage → Selenium → report per image  │
└───────────────────────┬─────────────────────────────────────────────────┘
                        │  SMB mount (S:\)
┌───────────────────────▼─────────────────────────────────────────────────┐
│  Hetzner Storage Box — the archive                                      │
│  Every processed _Painted.jpg, permanently.                             │
│  This is what makes account-ban recovery free: no reprocessing.         │
└─────────────────────────────────────────────────────────────────────────┘
```

An image ends up in three places: the **source** stays on the Linux VPS, the
**derivative** lives on the Storage Box forever, and the **listing** is on the
marketplace. Lose the marketplace account and nothing else is affected.

### Stage detail

| Stage | Where | What happens |
|---|---|---|
| Save | Linux VPS | Worker saves an image the way the PROJECT declares (in-page Brave grid for travel; an external-site URL box for projects that search elsewhere); app downloads to the frozen folder path |
| Greenlight | Linux VPS | A picture that is PAID and KEPT (K) and unflagged → `greenlit`, by the payment or the minute loop (v265); manual click still works |
| Process | Windows VPS | Downloads source, runs the JSX on **one image**, writes `_Painted.jpg` to the Storage Box, reports dimensions/size/duration |
| Queue | Linux VPS | On a successful process, a `pending` upload row is created for **every enabled account** in the project |
| Upload | Windows VPS | Reads from the mount, one browser tab, one image at a time, reports **per image** |

### Step 1, step 2 and batches — GPT projects (v266, 2026-10-28)

For a GPT project the Process row above is two steps, both on the Linux VPS:

| Step | What | Lands as |
|---|---|---|
| Step 1 — painting | the worker's photo + the painting prompt (`openai_*`), see-through | a painting row; with step 2 on, `review_status='step2'` (never shown for review) |
| Step 2 — flatten | that painting + the step 2 prompt (`step2_*`), opaque | a new row with `stage=2`, `step2_from` = the painting; `pending` on Approve Artwork |

- **Step 1 can be switched off** (`step1_enabled`) while step 2 keeps going.
  Off, only pictures named by hand (RETRY, REPAINT — `paint_requested_at`)
  are painted.
- **Batch** (`openai_batch_enabled`) sends both steps as OpenAI Batch API
  jobs: half price, answered within 24 hours. `app/ai_batches.py` sends,
  polls and collects them inside the painting thread. A step-1 picture in a
  batch is `processing`, claimed by `batch:<id>` with NO claim time, so the
  stale-claim reaper never frees it; a step-2 painting stays `step2` and an
  open `AIBatchItem` says it is away.
- **Files.** A step-2 picture sits in the poster's own folder, named after
  the painting it came from: `X_v2_step2.png` (as OpenAI sent it), and the
  print file `X_v2_step2.jpg`, built when it is approved. A redo is
  `_step2-2`. Paintings keep their files until an approval settles the poster.
- **Live listings (the 417).** Approving a step-2 picture of a poster that
  is already live does not queue a new listing, and nothing changes the
  live listing. The v266 swap was REMOVED in v289 (owner, 2026-11-01). The
  owner deletes the listings on FineArtAmerica himself
  (`tools/faa_delete_all.js`), runs the Listing check (all should read 410),
  renames the shop, and presses RE-UPLOAD on the Listing check tab.
- **RE-UPLOAD (v289, `pipeline.relist_listing`).** Takes only rows the
  Listing check read as 410. Each goes back up on its SAME upload row, with
  `relisted_at` stamped (claimed first by `claim_upload_batch`) and
  `times_listed` back to 0 (plain title — see the title rules in
  CLAUDE.md). An approved current picture joins the queue now ('pending');
  one still on Approve Artwork waits as 'relist' and `ensure_upload_rows`
  releases it on approval. The old address and live time go to the
  activity log (`listing_relisted`). USE MY OWN PICTURE on such a title
  moves the row onto the new picture; retire stands it down; the step-2
  catch-up keeps it as 'relist'. Tested by `tools/test_relist.py`.
- **USE MY OWN PICTURE on a title still LIVE (v290).** So the owner can
  replace a poor worker photo BEFORE deleting the 417. The live listing's
  'uploaded' row moves onto the new picture unchanged: same address, same
  live time, and still the old `processed_image_id`, because that is the
  painting the listing really shows (and the Listing check needs one).
  Nothing changes on FineArtAmerica. The new picture inherits
  `times_listed`. Approving it sends nothing while the listing is live
  (`ensure_upload_rows` leaves an 'uploaded' row alone, and
  `restore_live_status` reads the poster back as 'uploaded'). Once the
  listing is deleted and reads 410, RE-UPLOAD sends the NEW picture.
  Refused (`_pick_cannot_replace` in `routes/admin.py`) only while a
  picture is being painted or uploaded, or when the title has two listings
  on one account. Retire and delete still refuse a live picture.
- **A review batch keeps its designs until it is saved (v291).** The
  "everything waiting" door shows the first `review_batch_size` titles.
  A repaint is an older design, so on any reload it sorted to the front
  and pushed a design out of the batch the owner was working through.
  The screen now sends the open batch's title ids back as `batch`, and
  `api_review_queue` returns those titles that are still waiting. A repaint
  joins the next batch, after a save from that door. Tested by
  `tools/test_review_batch.py`.
- **What the key costs is counted per answer (v292).** Every paid answer
  becomes one `ai_usage` row with OpenAI's own token counts: a batch in
  `ai_batches.collect` (from its output file, `ai_usage.record_file`), a
  live painting, step 2 or dashboard test in `gpt_images` (`record_live`).
  Priced at batch rates (text in $2.50, image in $4, image out $15 per
  million tokens), live twice that; it matched OpenAI's dashboard to the
  cent on UTC days of each answer's `created`. Rows are unique on
  (batch, answer), so counting a file twice adds nothing. A batch collected
  before v292 is counted later by `ai_usage.sweep` in the GPT worker, one
  every two minutes; `check_usage_recorded` warns when one is still not
  counted 12 h after collection. The workflow reset wipes `ai_usage`, since
  restarted batch ids would make new answers look already counted. Shown
  on the Usage tab (`routes/usage_admin.py`). Tested by
  `tools/test_ai_usage.py`.
- **The daily limit counts from midnight Nairobi (v331, DECIDED
  2026-12-09).** `account_quota` counts an account's uploads since midnight
  Nairobi (`uploads_today`); a run that starts at 10:00 uploads until 100
  or an empty queue. The owner: FineArtAmerica allowed his next 100 every
  morning, whenever the day before's went up. v293-v330 counted the last
  24 hours, which held Inner Eye Press's second day at 5. The older
  calendar-day count compared a Nairobi date with UTC
  upload times, so from 00:00 to 03:00 Nairobi it counted nothing:
  `MEASURED 2026-11-05`, 100 went up in the morning and 101 more just after
  midnight, and FineArtAmerica logged the account out (Error Code 2404).
  The node (1.35.0) now stops a run when the page says the account was
  logged out, and parks the account for 4 hours. It also stops after 3
  failures in a row of any kind. What it did not try goes back to the
  queue through the stale-claim reaper. Tested by
  `tools/test_upload_limit_24h.py`.

---

## 2. Design rules — do not break these

These are the properties that keep the system extensible. Each one exists
because of a specific problem in the original setup.

### 2.1 Nothing is hardcoded
Every runtime string lives in `app_settings` and is resolved through
`pipeline.get_setting()`. That includes the **Photoshop JSX source**, every
**CSS selector**, the **title/keyword/description templates**, all **Selenium
waits**, batch sizes and the schedule.

`pipeline.DEFAULTS` is the single place a literal belongs. Adding a knob means
adding a `DEFAULTS` entry — and then it appears in the dashboard automatically
(see `SETTINGS_GROUPS` in `admin_pipeline.js`).

Why: when FineArtAmerica changes its upload form, the fix is editing a text
field in the browser and re-running a one-image test. Not a code change, not a
redeploy, not an SSH session.

### 2.2 Settings resolve project-first, then global
```
pipeline.<project_slug>.<key>   ← per-niche override
pipeline.<key>                  ← shared default
DEFAULTS[<key>]                 ← code default
```
A new niche inherits everything and overrides only what differs. This is the
mechanism the celebrity workflow will use.

### 2.3 Multi-project and multi-target from day one
Every pipeline table carries `project_id`. Accounts and tracking rows carry
`target_site` (`'fineartamerica'`, …). There is exactly one project today
(`tell-a-vision`), but adding another is **inserting rows, never migrating
schema**.

Nothing in `pipeline.py` assumes movies, TMDB, or FineArtAmerica.

### 2.4 The database is the only source of truth
The legacy JSON files are imported once and then retired. Do not reintroduce
sidecar state files — that's what made the old setup impossible to reason about
across two machines.

| Legacy file | Now |
|---|---|
| `faa_upload_tracking.json` | `upload_tracking` table |
| `faa_config.json` | `upload_accounts` table (passwords Fernet-encrypted) |
| `faa_settings.json` | `app_settings` under `pipeline.*` |
| `faa_content_data.json` | Already in `master_titles` — same source CSV, same `external_id` |

### 2.5 Work is claimed, not just read
Claim endpoints flip status and set `claimed_at`/`claimed_by` in the same
transaction that returns the payload, so two nodes can't grab the same image.
`pipeline.reap_stale_claims()` runs before every dispatch and returns work
held by a node that stopped reporting (default 45 min). A hard crash costs one
cycle, not a queue.

### 2.6 Reporting is per item, never per batch
A node that dies on image 30 of 40 keeps credit for the first 29. This is why
`/upload/report` is called after **each** image.

### 2.7 Uploads are sequential, one tab
**Do not "optimise" this back to parallel tabs.** The legacy tool opened 35-50
tabs up front and lost 20-30% of every batch — worse as batch size grew.
Causes were structural: memory pressure crashing tabs, sessions expiring
before their tab was reached, stale element references, and many simultaneous
opens tripping rate heuristics.

Sequential is slower per image and that is irrelevant — the box is unattended
and only needs to land 100/day reliably.

### 2.8 Every stage is independently testable
`Pipeline → Test & Debug` runs one stage on one item and streams a per-phase
log. You never start a full run to check a small fix.

| Test | Proves |
|---|---|
| Test Download | Server URL, token, network path, file transfer |
| Test Process | The current JSX, on one image, output to `_tests/` |
| Test Upload | Login → form → each field → submit, phase by phase, nothing marked uploaded |

Failures capture a **screenshot and the page HTML**, stored server-side and
shown in the Failures list. That's how you see the marketplace changed its
markup instead of guessing.

---

## 3. Files

### Server (`app/`)
| File | Role |
|---|---|
| `pipeline.py` | **All policy.** Settings resolution, greenlight, dispatch, claiming, templates, status rollup, encryption, aggregates. Start here. |
| `models.py` | `Project`, `WorkerNode`, `UploadAccount`, `ProcessedImage`, `UploadTracking`, `PipelineJob` + new columns on `MasterTitle` / `SavedPoster` |
| `routes/pipeline_api.py` | Machine API at `/api/pipeline` — node bearer token only |
| `routes/pipeline_admin.py` | Dashboard API at `/admin/pipeline` — admin session only |
| `templates/admin_pipeline.html` | Seven-section control centre |
| `static/js/admin_pipeline.js` | `SETTINGS_GROUPS` drives every settings form — don't hand-write inputs |

The two routers are deliberately separate so a leaked node token can never
reach admin functionality.

### Worker node (`worker_service/`)
| File | Role |
|---|---|
| `agent.py` | The loop. `python -m worker_service.agent` |
| `client.py` | HTTP client. Retries connection errors only, never HTTP errors |
| `processor.py` | Photoshop, one image per invocation, with timeout + kill |
| `uploader.py` | Selenium, sequential, all selectors from config |
| `config.example.json` | The only local config: server URL, token, temp paths |

### Scripts
| File | Role |
|---|---|
| `scripts/migrate_pipeline.py` | Schema + legacy import + status backfill. Idempotent. |

---

## 4. Data state of the MOVIE era — history; today's state is ZERO (see CLAUDE.md)

Measured against the live `poster.db` (2026-07-30) and the local legacy files.

| | Count |
|---|---|
| Master titles | 101,605 |
| Completed titles | 3,467 → 7,972 live posters |
| Photoshopped locally (22 date folders, Apr 29 – May 24) | 4,811 matched images |
| Uploaded to FineArtAmerica | 4,811 (+4 marked removed) |
| Paid (12 runs, 5 KES/poster) | 7,975 posters ≈ 39,875 KES |
| **Backlog: complete, not processed** | **~3,161 posters** |
| In progress (worker idle since ~24 Jun) | 39 titles |
| Pending, untouched | 98,004 titles |

**Verified before shipping:**
- Legacy → DB matching runs at **98.9%** (4,811 of 4,865) on both the tracking
  JSON and the processed-file tree.
- The schema migration was applied to a copy of the real 101,605-row database
  twice: idempotent, non-destructive, and the dispatcher's queries work.
- Letter suffixes (A/B/C) were checked against what was actually uploaded:
  4,808 of 4,811 agree. Three differ (`The Shawshank Redemption 4`,
  `Blade II 2` and `3`) because those titles were re-worked after upload.

### The 54 unmatched entries — two distinct causes

Worth understanding, because one of them is a **data-loss bug in the old
Photoshop script** and it destroyed real work.

**A. The JSX dot bug — 44 files across 44 titles**

`FAA_Real_Paint_FX.jsx` named its output like this:

```javascript
var newName = currentFile.name.split('.')[0] + "_Painted.jpg";
```

`split('.')[0]` truncates at the **first** dot. Any title containing a dot
collapsed every one of its posters onto a single output filename:

| Source posters | Old output name | Result |
|---|---|---|
| `E.T. 1.jpg`, `E.T. 2.jpg`, `E.T. 3.jpg` | all → `E_Painted.jpg` | 2 of 3 destroyed |
| `Kill Bill Vol. 1 1/2/3.jpg` | all → `Kill Bill Vol_Painted.jpg` | 2 of 3 destroyed |
| `House M.D. 1/2/3.jpg` | all → `House M_Painted.jpg` | 2 of 3 destroyed |

Each ran through Photoshop, then overwrote the previous one. **62 processed
posters were silently lost** and only 44 images (one per affected title)
reached FineArtAmerica.

Those posters are genuinely unprocessed work, so not importing them is the
correct outcome — the pipeline will redo them properly. Two consequences:

- The affected titles will produce 2-3 new listings each, as they should have
  originally.
- FineArtAmerica already holds one listing per affected title. **Expect one
  near-duplicate per title** and consider deleting the old one. The affected
  `external_id`s are listed in the orphan report.

`app/pipeline.py` computes output names with `os.path.splitext()` (last dot)
and hands Photoshop an explicit `OUTPUT_FILE`, so the bug cannot recur. This
was verified against every punctuated title in the real data: 11/11 distinct
names, all round-tripping back to the exact source stem.

**B. Poster renumbering — 10 files across 6 titles**

The number in a poster filename is not stable: `save_image` derives it from the
live poster count, so deleting and re-saving shifts it. On the first six titles
worked (`Shawshank`, `Dark Knight`, `Inception`, `Fight Club`,
`Game of Thrones`, `Forrest Gump`) posters were swapped after being uploaded,
so the uploaded filenames point at numbers that no longer exist. No action
needed.

Both categories are written to `pipeline_migration_orphans.json` with their
cause, the live filenames that *do* exist, and the affected `external_id`s.

**Neither category is in the master sheet's way** — all 2,077 tracked titles
resolve to a `master_titles` row. The mismatch is at the filename level within
a title, never the title itself.

At 100 uploads/day the backlog is **~32 days** of uploading — the marketplace
cap is the binding constraint, not processing.

---

## 5. Deployment

### 5.1 Server (do this first — safe, no downtime consequences)

```bash
ssh root@178.105.34.144
cd /path/to/poster_downloader_web
git pull

# Snapshot before schema changes. Non-negotiable.
docker compose exec web python -c "
import shutil, datetime
shutil.copy('/app/poster.db', f'/app/backups/manual-{datetime.date.today()}__pre-pipeline.db')
print('backed up')"

docker compose up -d --build
# No migration command: the app adds and adjusts its own columns at startup.
```

`cryptography` is needed for account-password encryption — confirm it's in
`requirements.txt` before rebuilding.

### 5.2 Import the legacy history — DONE, AND THE TOOL IS GONE (history only)

Copy `faa_upload_tracking.json` and the `Outputs/Straight From Photoshop` tree
somewhere the container can read, then **dry run first**:

```bash
docker compose exec web python scripts/migrate_pipeline.py --dry-run \
  --tracking /data/faa_upload_tracking.json \
  --processed-root "/data/Straight From Photoshop"
```

Expect roughly: 4,811 processed registered, 4,811 tracking rows, 54 unmatched.
If those numbers look right, apply:

```bash
docker compose exec web python scripts/migrate_pipeline.py \
  --tracking /data/faa_upload_tracking.json \
  --processed-root "/data/Straight From Photoshop" \
  --account-name GR \
  --account-email darktitan72@gmail.com \
  --account-profile-url "https://fineartamerica.com/profiles/2-elton-odhiambo"
```

The account is created **disabled** until you set its password in the
dashboard — deliberate, so nothing can upload before you've reviewed the state.

### 5.3 Storage Box

Order a Hetzner Storage Box (BX10, 1 TB, ~€3.50/mo). Mount it on Windows and
copy your existing processed tree up — the migration already recorded paths in
this exact layout, so no renaming:

```cmd
net use S: \\uXXXXXX.your-storagebox.de\backup /user:uXXXXXX <password> /persistent:yes
robocopy "C:\Users\Administrator\Desktop\FineArtAmerica Tell-A-Vision\Outputs\Straight From Photoshop" S:\processed /E /Z /R:3 /LOG:C:\faa\copy.log
```

This copy is **not blocking**. The pipeline works without it; the archive only
matters for re-uploading to a replacement account later.

### 5.4 Windows VPS

Contabo VPS M or better (~€13/mo, 6 vCPU / 16 GB — Photoshop wants the RAM).

1. Install Photoshop + Real Paint FX, Chrome, matching chromedriver, Python 3.11+.
2. Mount the Storage Box as `S:` (persistent).
3. Copy `worker_service/` over; `pip install -r requirements.txt`.
4. Dashboard → **Pipeline → Nodes → Register Node**. Copy the token (shown once).
5. Create `worker_service/config.json` from the example.
6. Verify: `python -m worker_service.agent --once`
7. Install as a Task Scheduler task, run at startup, restart on failure.

### 5.5 First run, in order

1. **Pipeline → Upload** — set the real account password, enable the account.
2. **Pipeline → Processing** — fix `fx_script_path`, `photoshop_exe`,
   `storage_root` for the actual node paths.
3. **Test & Debug → Test Download** on any completed title.
4. **Test & Debug → Test Process** on one poster id.
5. **Test & Debug → Test Upload** on one processed image.
6. Only when all three pass: **Greenlight** one date, watch it run end to end.
7. Then greenlight the backlog.
8. Re-enable the worker (`humphrey` is currently `is_active=0`).

---

## 6. Operating it

### Greenlight — painting follows the K mark (v265, 2026-10-26)
`greenlight_mode` is `both` by default. Automatic means ONE per-picture rule,
`pipeline.pictures_ready_to_paint`: the picture is paid (or a replacement on a
paid title), the owner has pressed K on it at least `keep_wait_min` minutes
ago (default 5), it has no open flag or unseen replacement, and its title is
finished. The owner's own picks need neither payment nor K. The rule is run
by every payment and by a loop once a minute (`start_release_loop`), so a
picture goes the moment its last condition comes true. Un-pressing K, or
flagging, takes a picture that is only QUEUED back out; a picture painted but
not yet approved can still be swapped by the worker, and its painting leaves
Approve Artwork. `manual` turns the automatic part off; the buttons on the
Greenlight tab still work. Both settings are saved PER PROJECT and read per
project — before v265 the payment hook read the mode without the project, so
choosing MANUAL on the Greenlight tab had no effect on payment.

### Re-editing a poster already live (v306, 2026-12-03)
For a live poster with a bad painting. Title search → RE-EDIT on the poster.
It leaves every normal review door and waits behind Approve Artwork →
RE-EDITS, where the old picture is shown: REPAINT it, edit it in Photopea,
or USE MY OWN PICTURE. Re-edit paintings go one at a time, ahead of any
batch (the owner is waiting to swap the shop's picture). KEEP approves the
new picture but queues NO upload, and the old picture's files stay. On the
title search the poster's line then offers DOWNLOAD (the new print file,
named after the listing) and, once the owner has swapped it on
FineArtAmerica, REPLACED ON FAA: the 'uploaded' row moves to the new
picture and the old files are deleted. The state is two columns on the
poster, `reedit_at` and `reedit_old_pid`; the stage is read, never stored
(`app/reedit.py`). A paused intake also pauses re-edit painting. Re-approving
the old picture from the version picker ends the re-edit.

### One upload run a day (v308, 2026-12-04)
New uploads go out once a day. The run window opens at 03:00 Nairobi the
first time the node asks for the account, and stays open 6 hours; inside it,
runs of up to 40 go until the account's 100 in 24 hours is used. Anything
approved after the window waits for the next 03:00. If the node was off, the
window opens when it comes back; the next morning then has less room (the
24-hour rule) and the day after is back to a full 03:00 run. A failed upload
is retried 60 minutes later, inside the window. Settings: Upload tab, "Upload
once a day" (off = upload whenever there is room, as before). Each account
shows RUN OPEN TILL hh:mm or NEXT RUN 03:00.

### When uploads start failing
1. **Failures** tab → open the screenshot. It shows what the browser saw.
2. If the markup changed: **Upload → Page Selectors**, fix it.
3. **Test & Debug → Test Upload** on one image to confirm.
4. **Failures → Retry Selected**. Attempt counters reset.

Retries are automatic up to `upload_max_attempts`. `EXHAUSTED` means it needs
a human. A systemic problem (bot wall, bad credentials, missing selector)
pauses the whole account instead of burning the queue. A logged-out page
(FineArtAmerica's Error Code 2404) pauses it for 4 hours, and any 3 failures
in a row end the run (v293).

### When an account is banned
1. Add a replacement account.
2. **Requeue Back Catalogue** — optionally mirroring the dead account.
3. It uploads from the Storage Box. Nothing is reprocessed.

Delete the dead account only if you want to; its history is kept either way,
and that history is what makes mirroring possible.

### Changing the Photoshop effect
Edit the JSX in **Processing**, save, **Test Process** on one image. The script
hash changes, the node reloads it on the next batch. Previously-processed
images keep their old `script_version`, so you can find and reprocess just the
ones that predate a change.

---

## 7. Extending it

### A second niche (written when 'celebrity' was the plan — travel is what actually happened; the mechanics below still describe how any new niche is added)
1. **Pipeline → Nodes** section has project creation via
   `POST /admin/pipeline/api/projects`; slug e.g. `celebrity`.
2. Import that master list with its own columns → `master_titles` with
   `project_id = 2`.
3. Override only what differs, scoped to the project:
   `images_per_title = 2`, its own `keywords_static`, `title_template`, and its
   own `process_script` if the effect differs.
4. Add its FineArtAmerica account with `project_id = 2`.
5. Same nodes, same agent, no new code.

Source-site differences (Pinterest instead of TMDB) affect the **worker-facing**
save flow, not the pipeline. `Project.source_site` is already there to drive
that when you get to it.

### A second marketplace
(TeePublic itself is ruled out — it moved wholesale to the owner's laptop
tool on 2026-09-06. The recipe below is for whatever comes next, e.g.
Redbubble.)
1. New account row with its own `target_site`.
2. Settings block for its selectors — the map is per-project already; add a
   target-scoped key if two marketplaces need different maps in one project.
3. A worker-side upload module for its form. `uploader.py` is written against
   the selector map, so much of it is reusable.

No schema change either way.

### A master dashboard across niches
`funnel_counts()`, `upload_history()` and `api_stats` all already take
`project_id`. A cross-project view is an aggregate over those, not new
plumbing.

---

## 8. Traps

- **`Base.metadata.create_all()` does not ALTER existing tables.** New columns
  go in `app/schema_migrations.NEW_COLUMNS`, which the app applies itself at
  startup — there is no deploy step to remember and no ordering to get wrong.
  Only additive, idempotent changes belong there (plus `RELAX_NOT_NULL` for
  loosening a column); a data migration or backfill gets a one-off script a
  human runs deliberately — the last such script, `migrate_pipeline.py`, was
  deleted on 2026-09-01 when the data it carried left.
- **`get_setting()` raises `KeyError` for unknown keys.** Intentional — it
  stops a dashboard typo from silently resolving to `None` at runtime. Add to
  `DEFAULTS` first.
- **Dict settings merge over the default.** So adding a selector to
  `DEFAULT_FAA_SELECTORS` reaches installs that already saved the old map.
  Don't replace the merge with an overwrite.
- **`PIPELINE_SECRET`** (falls back to `SESSION_SECRET`) decrypts account
  passwords. Rotating it silently breaks logins — accounts pause with a clear
  reason rather than crashing, but you'll have to re-enter passwords.
- **Poster letter index** (A/B/C) comes from creation order over *live*
  posters. `ensure_upload_rows()` and the migration must agree on this;
  changing one without the other rewrites titles for existing listings.
- **`project_id` is nullable** on `master_titles` so the app boots before the
  backfill. Pipeline code treats `NULL` as project 1 via `resolve_project()`.
  Don't add a `NOT NULL` constraint without a full backfill.
- **Test output goes to `_tests/`** in storage. Keep it that way so
  experimenting can't overwrite a live derivative.
- **Real Paint FX depends on Photoshop application state.** Its pattern
  (`.pat`) and action (`.atn`) sets must be loaded into Photoshop itself; they
  live in Photoshop's preferences, not in any file the pipeline controls. If
  the processing stage starts failing with plugin errors on a node that
  previously worked, check these first — a preferences reset or a rebuilt VPS
  loses them silently, with the script and all paths unchanged. Copies are kept
  at `S:\installers\realpaintfx-presets\`, and the node's snapshot is what
  normally preserves them. See `SETUP_WINDOWS_NODE.md` §5c.
- **The FX Box panel installer is not used and does not work on Photoshop
  2026.** `Fx Tool\Real-Paint-FX_installer.jsx` only registers the effect in
  the interactive panel and throws `TypeError: undefined is not an object` on
  current Photoshop. The pipeline calls
  `Real Paint FX\Scripts (actions)\Real-Paint-FX.jsx` directly. Don't chase it.

---

## 9. Quick reference

### Machine API — `/api/pipeline` (node token)
```
POST /hello                     handshake + poll/schedule hints
GET  /process/settings          rendered JSX + Photoshop settings
POST /process/claim             claim a Photoshop batch
GET  /source/{poster_id}        download a source image
POST /process/report            report one image's outcome
POST /upload/claim              claim an upload batch (creds + selectors + quota)
GET  /upload/image/{id}         fallback fetch when the mount is unavailable
POST /upload/report             report one upload's outcome
POST /upload/quota              remaining daily allowance
POST /jobs/claim                take a queued job (tests prioritised)
POST /jobs/{id}/log             append to the Live Console
POST /jobs/{id}/finish          close out with result or error
POST /artifact                  upload a failure screenshot / page dump
```

### Admin API — `/admin/pipeline/api` (admin session)
```
GET  /overview                  funnel, quotas, nodes, jobs, failures
GET  /greenlight/queue          awaiting greenlight, grouped by save date
POST /greenlight                by title_ids | dates | start+end | all_paid
POST /ungreenlight              pull unprocessed work back out
GET  /titles                    paged drill-down by stage
GET  /settings                  effective values + defaults + override scope
POST /settings                  save (scope: global | project)
POST /settings/reset            drop an override
GET  /settings/script_preview   the JSX as the node will receive it
GET  /accounts                  accounts + quota + per-status counts
POST /accounts                  create
POST /accounts/{id}             update (blank password keeps existing)
POST /accounts/{id}/resume      clear a node-set pause
POST /accounts/{id}/requeue     ban recovery
GET  /failures                  kind=upload|processing
POST /failures/retry            reset attempts and requeue
POST /failures/skip             exclude permanently
POST /failures/mark_removed     record a marketplace takedown
GET  /artifact?path=            serve a screenshot
POST /test/{download|process|upload}   queue a single-stage diagnostic
GET  /jobs, /jobs/{id}          job list / detail incl. log
POST /run                       trigger a batch now
POST /nodes, /nodes/{id}/rotate register / rotate token
POST /projects                  create a niche
```

### Pipeline stages
```
SavedPoster.pipeline_status   (authoritative, per image)
  NULL → greenlit → processing → processed → uploading → uploaded
                  ↘ failed_processing      ↘ failed_upload
                                            skipped

MasterTitle.pipeline_status  (rollup, for cheap listing)
  NULL | greenlit | processing | processed | uploading | uploaded | partial | failed

UploadTracking.status        (per image per account)
  pending → uploading → uploaded
          ↘ failed (retryable)
            removed (takedown) | skipped
```

### `external_id` is the universal key
The `0` column from the original CSV. It is the folder prefix
(`50. Pulp Fiction (1994)`), `MasterTitle.external_id`, and the key in both
legacy JSON files. Everything joins on it — preserve it.
