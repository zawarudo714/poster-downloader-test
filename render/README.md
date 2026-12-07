# `render`: the quote-poster renderer (Compose service, capped)

What it is: `quote_engine/BUILD_PLAN.md` Part 1. One container in Compose project `poster`, capped at 1 core,
2 GB, no swap, killed first, lowest CPU share (`docker-compose.yml`). It runs `quotes_runner.py` nonstop.
Everything lives in host `/opt/poster/data/quotes` (`/data/quotes` here, `/app/data/quotes` in `web`).
The runner's docstring lists every folder and file.

## Runbook
- **Start a batch:** copy the batch CSV to `/opt/poster/data/quotes/batches/` (for example
  `quote_engine/FAA-engine/quotes/parts/part-01-final.csv`). Batches render in name order, 5 quotes per chunk.
- **New engine package:** copy its `engine/` and `quotes/` to `/opt/poster/data/quotes/engine/`, then
  `docker compose restart render`. The runner renders nothing until `python -I engine/lock.py verify` passes there
  (status `waiting-for-engine`). Never edit the engine.
- **What is it doing:** `cat /opt/poster/data/quotes/runner_status.json` (state: rendering, re-rendering, idle,
  paused + reason, error + last_error, waiting-for-engine) or `docker compose logs --tail 50 render`.
- **Paused:** rendering waits when 200 finished quotes still hold full-size files on the server (the site importer
  pushes them to the Storage Box and deletes them) or when less than 15 GB is free. Re-render requests still run.
  Fix the importer, and the runner goes on by itself.
- **Never delete** `out/_work/` (the engine's look history) or `runner_state.json` (which done lines were handled).

## Tested
- MEASURED 2026-12-07 locally (`--scale 1`): 3 quotes rendered → ready folders with previews + `meta.json`,
  3 ready lines; a `.newlook` request → version 2 folder and line; an unknown id → `requests/bad/`; the pause
  guard both ways (backlog and disk).
- MEASURED 2026-12-07 on the server (this image, same caps, `--scale 8`, scratch folder `render_test/svc`): 2 quotes
  in about 3 minutes, posters 7.7-11.4 MB (under the limit, untouched), previews and ready lines as above.
