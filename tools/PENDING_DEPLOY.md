# Not yet deployed

- **Quote posters, site side (quotes chat, 2026-12-07; quote_engine/BUILD_PLAN.md Part 2).** New project
  `quotes` ("Quote Posters", processor `prerendered`); importer tick (`app/quotes.py`) from
  /app/data/quotes/ready.csv to the Storage Box and Approve Artwork; quotes mode of Approve Artwork (pages,
  W/B, KEEP page = 9, RE-RENDER = 7, DROP = U); W/B upload order (`SavedPoster.upload_seq`), pair rule and
  release guard (`quotes_min_release`, default 5) in the upload claim; `/upload/image/{id}?part=text`;
  Diagnostics `quote_pairs_are_whole`; worker screens hidden for quotes. New columns (auto-migrated at
  start): saved_posters.variant, upload_seq, description. A project with no Storage Box host of its own uses
  travel's sign-in (one box; `storage_remote._settings`). After deploy: give the quotes project its own
  upload account (Accounts). Tests: `python tools/test_quotes_site.py`. Travel unchanged.
- **Quote renderer (Part 1):** Compose service `render` (`render/`, capped 1 core / 2 GB / no swap / killed
  first). Renders nothing until a batch CSV is placed in /opt/poster/data/quotes/batches/ (runbook
  `render/README.md`). Engine already copied to /opt/poster/data/quotes/engine (lock ok).
- **Node (Part 3), AGENT_VERSION 1.36.0:** quote product steps in `upload_one` for the quotes account only;
  needs Pillow. The owner copies `worker_service` to the node and runs `pip install -r requirements.txt`.

Whoever changes code writes here what is waiting and why; the deploy tool
empties this file once the server is confirmed to be running it.
