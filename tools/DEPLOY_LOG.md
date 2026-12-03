# Deploy log

What is actually live on the server, newest first. Written automatically by
the deploy tool, and only when the server was confirmed to be running the
commit that was just pushed.

**THIS FILE IS REWRITTEN BY THE DEPLOY TOOL. Do not hand-write anything
here — it will be destroyed on the next deploy. What is WAITING to be
deployed belongs in `PENDING_DEPLOY.md`, which the tool only ever empties.**

**For a future session: read this file and `PENDING_DEPLOY.md` before
anything else.** Between them they answer "what is live" and "what is
waiting". Do not run `git log`, `git diff` or `git status` instead: they
cost far more to read, answer a different question, and on a mounted working
copy `git status` cannot refresh its index — it reports stale answers with
no warning.

- **2026-12-01 12:52** · `[178.105.34.144]` · `2a55977b` · v305 · v305: slow pages show in Needs Attention; every deploy times every page
- **2026-12-01 12:39** · `[178.105.34.144]` · `e37baae6` · v304 · v304: Review list reads signature settings once (2.65 s to 0.2 s)
- **2026-12-01 12:34** · `[178.105.34.144]` · `269a9caf` · v303 · v303: worker queue and Peek worker built in one batch (3.5 s to 0.14 s)
- **2026-11-17 12:06** · `[178.105.34.144]` · `31c32595` · v302 · v302: keep turned-down worker pictures in data/rejected_originals instead of deleting them
- **2026-11-17 11:33** · `[178.105.34.144]` · `1c387916` · v301 · v301: Usage pay table loads in 0.07 s instead of 21 s; panels report a slow answer
- **2026-11-17 11:27** · `[178.105.34.144]` · `b153b9f9` · v300 · v300: Usage worker pay counts Pay and Paid by save month at each run's rate; To pay column
- **2026-11-17 11:19** · `[178.105.34.144]` · `91e09695` · v299 · v299: server-bill pill starts with October paid, first shows 24 Nov
- **2026-11-17 11:17** · `[178.105.34.144]` · `e2470d2d` · v298 · v298: Usage keeps the project menu; server prices and worker pay by month on Usage; 24th server-bill pill with Paid tick; readable date boxes
- **2026-11-17 10:55** · `[178.105.34.144]` · `7f38cb8a` · v297 · v297: remove the Google place check (version number)
- **2026-11-17 10:53** · `[178.105.34.144]` · `c167a08c` · v296 · v297: remove the Google place check
- **2026-11-05 19:18** · `[178.105.34.144]` · `9b50404e` · v296 · v296: Junique list for the laptop fetch tool; fetch and upload tools
- **2026-11-05 18:46** · `[178.105.34.144]` · `11ef0262` · v295 · v295: record each print file's enlargement settings; remake old print files with sharpen 80 + grain 4 (app/print_remake.py); Diagnostics counts old ones
- **2026-11-05 18:19** · `[178.105.34.144]` · `011951bb` · v294 · v294: print files get sharpening 80 and grain 4 so Junique accepts them; deploy_cli.py lets the session deploy
- **2026-11-05 03:17** · `[178.105.34.144]` · `232c814e` · v293 · the daily upload limit counts the last 24 hours; the node stops on a log-out or 3 failures in a row (node 1.35.0 to copy)
- **2026-11-04 07:30** · `[178.105.34.144]` · `b7824680` · v292 · the Usage tab: what the OpenAI key costs, from its own token counts (tiles, spend and trend charts, filters); older batches filled in by a sweep
- **2026-11-01 14:07** · `[178.105.34.144]` · `dc25adc6` · v291 · A review batch keeps its designs until it is saved: repaints wait for the next batch (CONTINUE THIS BATCH)
- **2026-11-01 12:20** · `[178.105.34.144]` · `3e8e7c6e` · v290 · USE MY OWN PICTURE on a title still live (row moves, new picture goes up on RE-UPLOAD); NEXT NOT MARKED (*) on Approve Artwork
- **2026-11-01 10:10** · `[178.105.34.144]` · `98d788d3` · v289 · RE-UPLOAD for the deleted 417, USE MY OWN PICTURE on Approve Artwork, swap removed (node 1.34.0 to copy)
- **2026-10-30 09:16** · `[178.105.34.144]` · `6a155322` · v288 · SKY GRADIENT tick on REDO STEP 2: one picture, one redo, sent the sky gradient prompt (new Settings box)
- **2026-10-29 19:30** · `[178.105.34.144]` · `818e286b` · v287 · fixes from the 29 October audit: upload receipts, step 2 rules checked by the site, paid pictures kept, zero means zero, counters agree, keys, tests that can fail
- **2026-10-29 16:59** · `[178.105.34.144]` · `fbf2fe16` · v286 · a batch cut short is looked up at OpenAI, never resent (batch #52's 4 collected); SAVE commits per decision
- **2026-10-29 12:47** · `[178.105.34.144]` · `902363d2` · v285 · review tally at the top in big letters; REDO STEP 2 outlined in magenta
- **2026-10-29 12:41** · `[178.105.34.144]` · `bba073aa` · v284 · REDO STEP 2 on 3; number pad 6 and 4 always move
- **2026-10-29 12:10** · `[178.105.34.144]` · `5dd40a00` · v283 · review buttons sit under the picture they redo; KEEP only releases step 2
- **2026-10-29 11:52** · `[178.105.34.144]` · `51c9edcf` · v282 · Approve Artwork shows photo, step 1 painting and step 2 side by side
- **2026-10-29 11:39** · `[178.105.34.144]` · `c158734f` · v281 · a daily upload limit of 0 is saved as 0
- **2026-10-29 02:01** · `[178.105.34.144]` · `e557dda2` · v280 · v274–v280: swap count, title keys, payment delete guard, closed titles, last-picture reset, style picture, claim race
- **2026-10-29 01:19** · `[178.105.34.144]` · `03d2e795` · v273 · v271-v273: redirects checked on picture downloads; deductions settle only what fits; honest Pipeline buttons
- **2026-10-29 00:52** · `[178.105.34.144]` · `952bc44` · v270 · v269-v270: batch pictures safe from RELEASE/RETRY; prompt RESET names its tier; site-wide settings
- **2026-10-29 00:35** · `[178.105.34.144]` · `8db47f68` · v268 · deploy v268 (with v267): dead TeePublic timer jobs removed; hand-named pictures keep their mark until painted
