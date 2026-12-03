# Not yet deployed

## v306 · RE-EDIT A LIVE POSTER

- Title search: RE-EDIT on a live poster, STAGE "Re-edits of live posters",
  CANCEL RE-EDIT, DOWNLOAD, REPLACED ON FAA. Approve Artwork: RE-EDITS door.
- Re-edit paintings go one at a time ahead of batches; approving one queues
  no upload and keeps the old files until REPLACED ON FAA.
- Two new columns on saved_posters (`reedit_at`, `reedit_old_pid`), added at
  startup. New Diagnostics check `check_reedit_old_files_untouched`.
- Node (`worker_service/`) unchanged.

Whoever changes code writes here what is waiting and why; the deploy tool
empties this file once the server is confirmed to be running it.
