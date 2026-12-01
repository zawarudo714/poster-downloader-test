# Not yet deployed

v305: slow pages are caught without the owner.
- Needs Attention lists every page that took 2 s or more since the last restart
  (`main._SLOW`, `pipeline_admin.slow_pages_now`), Diagnostics excepted.
- Every deploy times every page as admin and each worker on a copy of the live
  data (`tools/speed_sweep.py`, called by `deploy_cli.py`) and prints !! lines
  for any at 1 s or more.
- Tests: `tools/test_slow_pages.py`, `tools/test_queue_batched.py`.

Whoever changes code writes here what is waiting and why; the deploy tool
empties this file once the server is confirmed to be running it.
