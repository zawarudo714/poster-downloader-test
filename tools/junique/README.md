# Junique — pictures uploaded by hand

`MANUAL_UPLOADS.csv` lists every picture the owner put on Junique by hand
(shop "Illusination Travel Prints"). **Any future Junique upload
automation must skip every `saved_poster_id` in that file**, or it will
list the same design twice. (DECIDED 2026-11-05: the owner asked for this
record before learning the site.) The one exception: a row whose
`junique_status` contains "fetch again" is a pick Junique refused as
"upscaled" before v294's grain; the fetch tool takes those first (the
owner's wish, 2026-11-05: Jakarta, Kilimanjaro, Istanbul, Cortina).

The first 10 were picked on 2026-11-05 so the shop can be sent for approval
(Junique asks for 5–20 strong designs first). Each row is the current,
approved step 2 picture (4000×6000), looked up read-only in the server
database by its FineArtAmerica title.

## Get the files

```
powershell -ExecutionPolicy Bypass -File tools\junique\fetch_manual_uploads.ps1
```

It copies each file from the Storage Box (`S:`) to
`Downloads\Junique first designs`, named by title, and opens that folder.

## The tools (v296, on the laptop)

| File | What it does |
|---|---|
| `junique_upload.py` | The window: Fetch, Open Chrome, Upload. Clicks through Junique in its own Chrome (`local/chrome_profile`, signed in once by hand). Stops before Publish unless "Publish by itself" is ticked. One job at a time: buttons grey out and a busy line with a timer says what runs. Reopens Chrome if it was closed; Stop or a closed Chrome is not counted as a failure. Adds the "#1 (2:3)" artboard ("+" beside "Front") to products that open without one. Waits only for the page (no fixed waits), reads every switch once more before Save, and logs how long each step took ("took:"). If the products step fails, it asks you to finish that draft by hand and waits for your Publish; any other failure stops the run, because every new design uses one of Junique's 20 slots. When a run stops by itself (a failed design, Chrome closed, every shop full, an unexpected error), a red box comes up on top of every window and beeps every 2 s until you press OK (at most 10 minutes; the owner, 2026-12-01). Stop pressed by you gives no box |
| "Fetch re-uploads only" button | Fetches only the CSV's "fetch again" picks that the tool has not uploaded yet, and none of the queue; then "Upload the fetched designs" uploads just those (2026-11-26: the 5 deactivated by Junique's quality check). The next plain Fetch takes the queue as before |
| `shops.json` | The owner's shops in fill order (2026-11-26). Each upload goes to the first shop under its cap (100) and is recorded with that shop; uploads from before shops existed count to Shop 1, plus `by_hand` (Shop 1: Taj Mahal). Before each design the tool opens that shop's page and reads Junique's counter: if Junique shows it full, it moves on to the next shop; a different count is only noted in the log. All full: it stops and says so. To add a shop, add its `active-shop-id` here. The window's top line shows "Shop 1 95/100 · Shop 2 0/100" |
| `fetch.py` | The same Fetch from the command line: `python tools/junique/fetch.py 20` |
| `ledger.py` | The record (`local/ledger.json`) and the queue rule: unfinished or failed first, then the CSV's "fetch again" picks, then new in approval order; skips the rest of this CSV; gives up on a design after 3 failures. A fetch records each file as it lands, so one that dies halfway keeps what it has; press Fetch again and only the missing files are copied (2026-12-10) |
| `test_ledger.py` | Behaviour test of the queue, with the owner's 50/48/20 example |
| `test_window.py` | Window test: buttons grey out, a double click starts one job, a closed Chrome reopens (throw-away profile) |

The list of ready designs comes from the server over SSH
(`app/junique_list.py`): approved, current, and made with today's sharpen and
grain. A design counts as uploaded only when Junique answers Publish.
Everything in `local/` stays on the laptop (git-ignored). The page facts the
tool relies on are in `docs/facts/JUNIQUE.md`.

## Adding more

Add a row per picture with the same columns. `storage_path` is
`processed_images.storage_path` (relative to `S:`).
