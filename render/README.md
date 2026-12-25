# `render`: the quote-poster renderer (Compose service, capped)

What it is: `quote_engine/BUILD_PLAN.md` Part 1. One container in Compose project `poster`, capped at 1 core,
2 GB, no swap, killed first, lowest CPU share (`docker-compose.yml`). It runs `quotes_runner.py` nonstop.
Everything lives in host `/opt/poster/data/quotes` (`/data/quotes` here, `/app/data/quotes` in `web`).
The runner's docstring lists every folder and file.

## Runbook
- **New engine package** (it arrives as `FAA-engine.zip`): `docker compose stop render`; replace
  `/opt/poster/data/quotes/engine/engine` and `.../engine/quotes` with the package's; check
  `python -I engine/lock.py verify` there (a file the package no longer has, such as an old font, makes it fail:
  replace the folders, never copy over them); `docker compose start render`. Then the runner, once per package (its
  LOCK changes), does what the package's HANDOFF.md asks: rebuilds every description (`describe.py`), turns each
  "re-render" row of `quotes/handoff-changes.csv` for a finished quote into a newlook request, writes the "take
  down" rows to `takedown.csv`, and writes `listing.csv` (titles + descriptions). The site applies both files.
  Never edit the engine.
- **Batches:** the package's `quotes/parts/part-NN-final.csv`; the runner copies them to `batches/` and renders
  them in name order. A new part renders by itself. Never copy batch files by hand.
- **What is it doing:** `cat /opt/poster/data/quotes/runner_status.json` (state: rendering, re-rendering, idle,
  paused + reason, error + last_error, waiting-for-engine) or `docker compose logs --tail 50 render`.
- **Paused:** rendering waits when 200 finished quotes still hold full-size files on the server (the site importer
  pushes them to the Storage Box and deletes them) or when less than 15 GB is free. Re-render requests still run.
  Fix the importer, and the runner goes on by itself.
- **Stuck (v332):** an engine run that prints nothing for 15 minutes (`STALL_S`) is stopped with its browsers and its
  quotes are tried once more. The log says "engine silent for 15 min". Usual reason: the 2 GB cap killed a browser
  (`dmesg -T | grep "Killed process"`). A quote that fails twice is listed as `given_up` in `runner_status.json`
  and on Diagnostics. A restart never counts as a try, so `docker compose -p poster restart render` is always safe.
  Test: `tools/test_quotes_runner_stall.py`.
- **Dislikes (v326):** `avoid.json` holds each quote's avoid list (the site writes it on RE-RENDER); every render and
  newlook of that quote gets it as the CSV's `avoid` column. `avoid_menu.json` is the package's `avoid.py menu`,
  rewritten once per package. A newlook that gives no new version writes `rerender_failed.csv`; the site then puts the
  old poster back and undoes that re-render's ticks. Test: `tools/test_quotes_runner_avoid.py`.
- **Start again with a new engine (v347, `app/quotes_restart.py`):** scraps every quote no upload was ever tried for, so it is
  drawn again; what is on the shop, half on the shop, failed, removed or set aside as unusable stays. In this order:
  `stop render` · install the package · in `web`: `quotes_restart.plan(db, proj)` counts and changes nothing · the owner's
  yes to that number · `quotes_restart.run(db, proj, expect=<number>, day="YYYY-MM-DD")` · `start render`. It copies the
  database and the renderer's lists to `scrapped-<day>/` first and moves old previews and requests there. Interrupted: run
  it again with the same `day`. Test: `tools/test_quotes_restart.py`.
- **Never delete** `out/_work/` (the engine's look history) or `runner_state.json` (which done lines were handled).

## Tested
- MEASURED 2026-12-07 locally (`--scale 1`): 3 quotes rendered → ready folders with previews + `meta.json`,
  3 ready lines; a `.newlook` request → version 2 folder and line; an unknown id → `requests/bad/`; the pause
  guard both ways (backlog and disk).
- MEASURED 2026-12-07 on the server (this image, same caps, `--scale 8`, scratch folder `render_test/svc`): 2 quotes
  in about 3 minutes, posters 7.7-11.4 MB (under the limit, untouched), previews and ready lines as above.
- MEASURED 2026-12-08 (scratchpad `test_runner_pkg.py`, the 2026-12-08 package on a 3-quote copy): a "re-render"
  row for a finished quote → one newlook request; 222 take-downs → `takedown.csv` with numbers; `listing.csv`
  with new titles, two-part descriptions and the `{brand}` paragraph; the same package twice → nothing repeated;
  the guard counts a pushed folder (previews only) as pushed (the pause-at-200 bug); status "3 of 9752".
