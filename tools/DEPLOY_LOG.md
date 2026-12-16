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

- **2026-12-16 19:15** · `[178.105.34.144]` · `4efd208e` · v341 · v341: new quote engine: author signatures in four new faces, old script fonts gone, red back as rust; the parked quotes are re-rendered
- **2026-12-16 16:00** · `[178.105.34.144]` · `3478731b` · v340 · v340: no light red on black quote posters (waiting ones are re-rendered), and no old script fonts on new quotes until the next engine
- **2026-12-16 14:50** · `[178.105.34.144]` · `26188567` · v339 · v339: no plum and no green on quote posters; waiting ones that show either are re-rendered, most popular first
- **2026-12-12 14:27** · `[178.105.34.144]` · `635df70d` · v338 · v338: approve page renderer line in plain words (which re-render, X of 9,752 quotes rendered so far)
- **2026-12-12 12:02** · `[178.105.34.144]` · `6bf16d35` · v337 · v337: quote posters: the status panels name the quote being re-rendered, say which kind, and count quotes waiting to re-render; two Diagnostics false alarms fixed
- **2026-12-12 11:49** · `[178.105.34.144]` · `ebc5ab48` · v336 · v336: quote posters: no key word set apart on any quote; waiting highlighted ones are re-rendered plain, most popular first, before new quotes
- **2026-12-10 21:05** · `[178.105.34.144]` · `b51b57c5` · v335 · v335: quote posters: the size slider is nudged one pixel at a time, so the round beach towel no longer fails posters like To Kill a Mockingbird (node 1.41.0)
- **2026-12-10 12:33** · `[178.105.34.144]` · `74e74b81` · v334 · v334: quote posters: at least 20 posters between a quote's two colours and never two of one colour in a row, kept after failed uploads too (node 1.40.0); Pipeline page says how many more quotes to approve before the next run
- **2026-12-10 09:26** · `[178.105.34.144]` · `44914349` · v333 · v333: quotes Pipeline page: every number recounted; finished-not-on-the-site, whole quotes waiting and today's uploads now say what they count
- **2026-12-10 07:59** · `[178.105.34.144]` · `5d42871d` · v332 · v332: quotes: a stuck render is stopped after 15 silent minutes and tried again; restarts no longer use up a quote's tries; Diagnostics says when the renderer stops. Junique: a fetch keeps each file as it lands
- **2026-12-09 10:53** · `[178.105.34.144]` · `d886bd31` · v331 · v331: daily upload limit counts from midnight Nairobi, not the last 24 hours
- **2026-12-09 08:54** · `[178.105.34.144]` · `73440976` · v330 · v330: quotes: the dislikes box names the poster's key word (for example Key word "watching": set apart ...)
- **2026-12-09 08:47** · `[178.105.34.144]` · `b907b300` · v329 · v329: quotes: MORE/LESS sits beside DONE, outside the scrolling list, so pressing it no longer makes the list jump away from the mouse
- **2026-12-09 08:40** · `[178.105.34.144]` · `048c795d` · v328 · v328: quotes: a double-click on MORE or DISLIKES no longer opens and shuts the dislikes list at once
- **2026-12-09 06:12** · `[178.105.34.144]` · `ebd81102` · v327 · v327: quotes: the DISLIKES box sits beside the poster, not over it; every part shows the engine's current wording (new key-word label)
- **2026-12-08 23:59** · `[178.105.34.144]` · `9561745e` · v326 · v326: quotes: DISLIKES on a re-render: tick what you dislike about a poster and that quote never gets it again (per quote); the renderer passes the list to the engine; no look left = the old poster comes back
- **2026-12-08 22:46** · `[178.105.34.144]` · `4087310f` · v325 · v325: no re-render limit on quotes: a quote can be re-rendered as often as the owner likes (the 3-times park rule is gone)
- **2026-12-08 17:45** · `[178.105.34.144]` · `a341f88b` · v324 · v324: a quote's two colours never go up side by side: the batch order keeps them apart (also from the account's last upload and last failure), the node re-checks before every upload after a failure (node 1.39.0), and Diagnostics watches for any pair
- **2026-12-08 16:52** · `[178.105.34.144]` · `14102144` · v323 · v323: approve page: F flips every poster on the page to its other colour in place; the other colours and the next page load in the background; middle-click a poster to see it large (wheel zooms, drag moves, Esc closes)
- **2026-12-08 16:27** · `[178.105.34.144]` · `b402cbbe` · v322 · v322: the 'is the upload machine still working' check now sees the uploader (a reported upload keeps the machine's name; failures count as work), so a running batch is not marked stale
- **2026-12-08 16:22** · `[178.105.34.144]` · `5216aea0` · v321 · v321: uploader signs in again when FAA signs it out mid-run (node 1.38.0); a working upload batch is no longer marked stale or released by RELEASE ALL STALE; a stopped run's leftover uploads go back to the queue at the node's next ask
- **2026-12-08 13:20** · `[178.105.34.144]` · `56fea192` · v320 · v320: one-click project buttons in the top bar (TR Travel Locations, QU Quote Posters), current one filled
- **2026-12-08 13:11** · `[178.105.34.144]` · `c4c4744a` · v319 · v319: sales start date per account (earnings); listing check for one account or all; listing check start count no longer doubled
- **2026-12-08 12:48** · `[178.105.34.144]` · `6414d7c2` · v318 · v318: daily upload run per project (start time, hours, new 'fixed hours'); quotes can run 10:00-22:00 with approved posters going out at once; two node tests repaired
- **2026-12-08 12:20** · `[178.105.34.144]` · `3a752257` · v317 · v317: Storage panel for quotes says it is the same Storage Box (green, not red); TEST WRITE writes into the project's own folder
- **2026-12-08 12:15** · `[178.105.34.144]` · `291bd103` · v316 · v316: Quote Posters shows no travel mechanisms (Needs Attention cards, USE MY OWN PICTURE, worker pages, bulk statuses, editor); 39 travel-only actions refuse for quotes; All Projects quotes card shows quote stages; 'Working on' shows titles
- **2026-12-08 11:41** · `[178.105.34.144]` · `387909df` · v315 · v315: quotes fully separate from travel (own Pipeline page, per-tab project, no Stats/Peek/Usage), sidebar live-status panel, charts no longer replay on refresh, Storage Box shows inherited sign-in, review batch size box, engine package changes (retitles, v3 descriptions, brand paragraph, take-downs), colour alternation, render pause fix, node 1.37.0 sizing fix
- **2026-12-08 00:13** · `[178.105.34.144]` · `5bd232ac` · v314 · v314: web image leaves out server test folders (render_test was baked in at v313: 370 MB -> 2.36 GB)
- **2026-12-07 23:56** · `[178.105.34.144]` · `afa36bf6` · v313 · v313: quote posters: render service, quotes project (importer, approve page, W/B upload order, release guard), node quote steps
- **2026-12-07 19:22** · `[178.105.34.144]` · `fb48c5d8` · v312 · v312: deploy lock: a deploy carries only files its chat claimed (tools/work_claims.py); refuses a version already deployed
