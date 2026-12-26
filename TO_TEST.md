# TO TEST — built, deployed, never actually clicked

This is the owner's list, not a developer's list. Everything here is code
that is live on the test box and has passed its automatic checks, but that
**no human being has ever used**. A passing test proves the wiring is
connected. It does not prove the screen does what he wants.

---

## HOW THIS FILE WORKS — read this before adding to it

**The owner asked for this on `2026-09-06`.** His instruction: keep the
things he has to test in their own separate list, away from the build notes,
and leave each one there until he says he has done it.

Three rules, and the third one is the whole point:

1. **A new item goes in the moment something is built that only a person can
   judge.** If the only way to know it works is to look at it, it belongs
   here.
2. **Each item says what to click, what should happen, and what it means if
   it does not.** "Test the Google button" is useless to him. He should never
   have to guess what a correct result looks like.
3. **DELETE an item when he says he has done it. Never tick it and leave it
   sitting there.** A list that only grows stops being read, which is the same
   defect as a Diagnostics count that never goes down.

**Why a file and not a message in the chat.** A future session starts with no
memory of this one. If this list lives only in a reply, it is gone, and the
next session either re-tests things he already tested or, far worse, treats
untested code as proven.

---

## 38. THE SUBJECT DRAWING ON YOUR REVIEW SCREENS — v179

The kind icons from the worker page — City, Castle, Waterfall and the rest —
now appear where you judge the images too, so you know what the title asked
for while looking at what the worker found.

**What to click**

- Open **Worker Images**. Beside each title's name there should be a small
  round chip: the drawing plus the word, for example a castle drawing and
  the word "Castle". Hovering it explains what it is.
- Click an image to open it large. The same chip should be in the header
  there, and the title should now show its NUMBER in front of the name —
  that number was silently missing before, which was a small bug found
  while building this.
- Open **Approve Artwork**. The same chip should sit beside the place name
  above the two pictures, and it should change as you arrow through titles.

**What failure looks like**

- A chip showing a map pin instead of a proper drawing. The pin is the
  fallback for a word I have no drawing for — tell me the word.
- No chip at all on a title. That means the sheet's description column is
  empty for that row, which is allowed — only worry if it is missing on
  EVERY title, which would mean the kind is not reaching the screen.

**Also worth a glance while you are there:** a handful of leftover
"poster" sentences were found and fixed — the Worker Images count line, the
two payment pop-ups, and two messages on the pipeline test panel. Everything
should say "image" now.

---

## 39. CAPTIONS ON THE SEARCH RESULTS — v180

Every tile in the worker's search grid now has a strip under the picture
saying what the picture's own page calls it, with the pixel size in small
beneath.

**What to click**

- Search a place as the worker. Under each picture there should be up to two
  lines of text in the normal site font. A very long page title should end
  in "…" rather than stretch its tile.
- A result with no title at all should show just the size, with no empty gap
  where the words would be.
- Clicking the text should select the picture, exactly like clicking the
  picture itself.
- The captions should make stray results explain themselves — a tile
  captioned "Physical map of China" now says why it slipped past the filter.

**What failure looks like**

- Captions that read like web addresses. The words come from each page's own
  title, and a few sites use their address as their title — tell me if that
  is common enough to be ugly and I will trim those.
- Words sitting ON TOP of a photograph. The strip is below the image on
  purpose; overlap means the old styling is cached — force-refresh once
  before reporting it.

---

## 40. THE WRONG NEWCASTLE IS HIDDEN — v181

Your Newcastle, South Africa example. A result whose caption names the place
AND a different region — "Newcastle Beach Australia" — is now folded away
with the hidden ones.

**Press CLEAR SEARCH CACHE first** (Settings → Image Search). A search you
have already run replays its saved answer, old ranking included, so without
the clear you would be testing yesterday's code.

**What to click**

- Open Newcastle, South Africa as the worker and search. The Australian
  beach pictures from your screenshot should be gone from the top. The line
  under the grid should say how many were hidden and that some of them
  "name a different place". SHOW THEM still shows everything.
- Captions naming South Africa should sit first. Captions saying just
  "Newcastle" with no country stay visible — those words carry no evidence
  either way, so hiding them would be guessing.
- What this cannot catch, so you are not surprised: an Australian photo
  captioned only "Newcastle beach" shows no evidence in its words, so it
  stays visible. The caption under each tile is what lets you catch those.

## 41. THE GOOGLE BUTTON'S {kind} — v181

- Keep the GOOGLE BUTTON phrasing as `{title} {kind}`. Open a title and
  press OPEN GOOGLE IMAGE SEARCH. The Google tab should now have the kind
  word in its search box — for example "... South Africa town" — where
  before the kind was silently missing.
- The button also uses the search-words column now, like the in-page search
  always did, so the two searches finally ask for the same thing.

---

## 42. THE SKIP QUESTION — v182

- As the worker, press SKIP. The dialog should say "Type the reason in your
  own words", the typing box should already be open with the cursor in it,
  and there should be no TYPE OWN REASON button. One less click on every
  skip.

---

## 43. SKIPS STOP WAITING ON YOU — v183

Your question from the home page: does a skip sit in WAITING ON YOU for
ever? It did. Now it waits only until you have read it.

**What to click**

- Open **Skipped**. Your two skips should be in a WAITING ON YOU section,
  each with three buttons: SEND BACK, and I'VE READ IT — LEAVE IT SKIPPED.
- Press I'VE READ IT on one. The row should move to an ALREADY READ section
  below, and the home page's "titles a worker could not do" card should
  drop from 2 to 1 (the strip's WAITING ON YOU total drops too).
- Press ASK ME AGAIN on it. It should come back to the waiting section and
  the card should go back up.
- The real test of the design: mark one as read, then as the worker send
  that title back to yourself... actually simpler — leave one marked as
  read, and if a worker ever skips that same title again later, it should
  reappear in the waiting section on its own. Nothing to clear.

---

## 44. THE PASTE BOX CATCHES A BAD LINK — v184

- As the worker, open a title and paste a Google preview link into the
  paste box — one starting with `encrypted-tbn` or `gstatic.com/images`.
  The box should turn red and tell you to open the picture full-size first,
  with a SEND IT ANYWAY button beside it.
- Paste a normal photo link. It should save as always, no message.
- Paste a Google page link (a search or results address). It should say it
  is a page, not a picture.

---

## 45. THE ONE-ROW ACTION BAR + GOOGLE-TERM BUTTONS — v186

**On the site, as the worker:**

- Open a title. The bottom controls should be ONE row: the "(optional)
  reason" box, then SKIP, a small gap, then DONE on the far right. SKIP and
  DONE should look the same size as the SEARCH button.
- There should be NO "note for the admin" box any more. Press DONE on a
  title with its image saved — it should just complete, no note asked.
- Press DONE on a title with NOTHING saved — it should still ask for a
  reason (that prompt is kept).
- On your phone, check the row stays side by side and does not stack, and
  that opening a title now leaves the OPEN GOOGLE button easier to reach.
  If it is still too high, tell me and I will lower where the scroll lands.

**On the dashboard + phone add-on (v1.6):**

- Pipeline -> Settings -> Image Search: a new box "Google extra-term
  buttons (phone add-on)". It should hold aerial / skyline / street / at
  night / old town. Change it and save.
- On the phone add-on, open a title, press OPEN GOOGLE. Above SEND there
  should be a green "+ aerial", "+ skyline" button for each word. Tapping
  one re-runs the Google search with that word added. It is a normal search,
  one per tap.

---

## 46. APPROVE ARTWORK WON'T SKIP A LOADING POSTER — v188

- Open Approve Artwork on a range. Step through titles fast with the arrow
  keys or NEXT, double-pressing on purpose. You should NOT be able to jump
  past a title before its poster shows — the extra press is ignored while
  a small amber "waiting for the poster to load..." note is up, and the step
  lands the moment the poster appears.
- KEEP / RERUN / UNUSABLE should still work instantly, even while a poster
  is loading — only stepping waits.
- If a poster is genuinely broken and never loads, stepping should free
  itself within about 4 seconds so you are never stuck.

---

## 47. REVIEW PAINTED IMAGES IN BATCHES — v189

- Pipeline -> Settings -> Processing: set "Review batch size" to 20 and save.
- On Approve Artwork with more than 20 painted images waiting, the big
  button should read "REVIEW NEXT 20 · N waiting". Press it — only 20
  should load, and the header should say "batch of 20 · N more waiting".
- Inspect them, mark a couple RERUN, press SAVE & RELEASE. Only those 20
  should be released/queued; you land back at the start screen.
- The button should now show the reduced count and say "REVIEW NEXT 20"
  again. Press it for the next 20.
- Set the size to 0 and confirm it goes back to loading everything at once.
- Reviewing a single DATE, or JUST THE RERUNS, should still load the whole
  set (batching is only on the "everything waiting" button).

---

## 48. THE AUDIT'S TWO GUARDS — v191

- On Pipeline -> Settings, try saving a number box with text in it — for
  example put "abc" into "Review batch size" (you may need to paste it,
  since the box itself resists letters). The save should REFUSE with a
  plain sentence naming the box, and nothing should be stored.
- Run a Diagnostics scan. A new check called "number settings hold numbers"
  should exist and report nothing.
- The review screen, the worker page and the Skipped page should all look
  and behave exactly as before — everything else in v191 was cleaning,
  not behaviour change.

---

## 49. PAUSE NEW WORK NOW ALSO HOLDS BACK SIDE JOBS — v192

Before this, the pause stopped image batches but the machine could still
pick up an earnings read or a listing sweep while "paused" — so a reboot
around 22:00 could kill an earnings read halfway.

- Press PAUSE NEW WORK on the Pipeline page, then press "READ EARNINGS NOW"
  on the Earnings page (or queue a listing sweep). The job should appear in
  RECENT JOBS as queued and just SIT there — the machine must not start it.
- Press RESUME. The waiting job should start within a minute, on its own.
  Nothing should need re-queuing.
- While paused, a TEST job (test upload, test process) should still run —
  tests are you debugging and go through on purpose.
- The button's help bubble now says all of this, including "once RECENT
  JOBS shows nothing running, the machine is safe to reboot".

---

## 50. THE REVIEW SCREEN RESUMES WHERE YOU LEFT, AND THE COUNTER JUMPS — v193

- Open a review, step to some design in the middle, press CLOSE (or leave
  the page). Open the same review again — it should land on that same
  design, with a small message saying it picked up where you left off.
- The "23 / 25" counter at the top right: the first number is now a box.
  Type a number, press Enter, and you should land on that design. A number
  too big just takes you to the last one.
- Release a batch fully, then reopen — it should start at design 1 with no
  message, because the design it remembered is gone. That is correct, not
  a fault.
- The arrow keys and every decision key should behave exactly as before,
  including while the counter box is NOT focused. While you are typing in
  the box, letters and arrows only affect the box.

---

## 51. RERUNS OPEN ON THE NEW VERSION, CHOICES SURVIVE LEAVING, AND A
## CUT-SHORT SAVE EXPLAINS ITSELF — v193

- Open any poster that has more than one version. It should open on the
  NEWEST version, not v1 — in every door: whole date, reruns, everything
  waiting. (This was a real bug: the screen always started at v1.)
- Pick an older version on purpose (press 1, or the v1 button), leave the
  page, come back. It should still show the version you picked.
- Mark a poster RERUN and release it. When the new painting arrives and
  you review it, it must open on the NEW version even though you had an
  older one picked before — a fresh painting always outranks the memory.
- Press SAVE AND RELEASE and try to close the tab mid-save. The browser
  should ask if you really want to leave. Stay, and it finishes normally.
- Leave anyway mid-save. Reopen the review page: an amber note at the top
  should say the save was cut short, how many were released, and that the
  rest are waiting below with your marks. Press SAVE AND RELEASE to finish
  — the note disappears on its own. GOT IT also dismisses it.

---

## 52. THE SCREENS SAY WHICH SEARCH FOUND EACH IMAGE — v195

Do one save each way, then look for the word in four places:

- Save one image from the in-page grid (SAVE SELECTED), one from the phone
  add-on (SEND TO SITE on Google), and one by pasting a link.
- Activity Log: the three "saved" lines should read "found on Brave",
  "found on Google" and "pasted link" beside the filename.
- Review Posters gallery: each card should carry a small blue pill —
  Brave, Google or pasted. Click a card: the lightbox line at the bottom
  should say the same.
- Approve Artwork (after the three are painted): the caption under "what
  the worker found" should carry the word, on the card AND in the zoom
  compare view.
- Images saved BEFORE this deploy show no word anywhere. That is correct —
  the record simply does not exist for them, and a blank is honest where a
  guess is not.

---

## 53. DELETING A FLAGGED IMAGE LEAVES A RECORD, NOT A QUESTION — v196

- First, clear the leftover: the Troy, Turkey flag still says "awaiting
  approval" from the old flow. Approve it once on Changes Requested.
- Flag any image with a comment. As the worker, DELETE that image. The
  worker should see a toast saying the flag is closed and they can carry
  on — no "awaiting admin approval" anywhere, and the title returns to
  the pool immediately.
- On Changes Requested, the deletion should appear under RECENT
  DELETIONS with the worker's reason. ACKNOWLEDGE makes it disappear;
  SEND BACK (with a note) re-flags the title and pins your note to it.
- The dashboard's "needs your attention" digest should count it under
  pending deletions until you acknowledge it.
- Flag an image and have the worker REPLACE it instead — that must still
  wait for your approval exactly as before. Only deletion changed.

Also in v196, the full back-and-forth on Changes Requested:

- Flag an image, then as the worker SWAP it from the search grid (tap a
  new picture, confirm the replace). The worker should see a toast that
  the new image went to the admin. On Changes Requested the card must
  show the NEW image — not a deleted-file placeholder — with a REPLACED
  pill. Approve and reject both act on that new image.
- Every PENDING COMPLETIONS card now has a "THE TITLE NOW HOLDS" strip
  with the live images, clickable to full size. Approving should never
  require opening Worker Images to cross-check.
- RECENT DELETIONS cards show the same "title now holds" line — images
  if the worker re-did the title, or "nothing yet" if it went back to
  the pool untouched.
- Run a Diagnostics scan after playing through the above: "change
  requests on deleted work" must report nothing (once the old Troy row
  is approved away).
- The thumbnails on Changes Requested: a LANDSCAPE photo must show whole
  (letterboxed, not cropped to a portrait sliver), and clicking any
  thumbnail — change cards, awaiting cards, open flags, "title now
  holds" — opens the full-size image in a new tab.

---

## 54. REVIEW ORDER IS YOURS TO PICK, AND COMING BACK WALKS BACK IN — v197

- On Approve Artwork's start screen there is now an "order" dropdown:
  oldest saved first / freshest painted first / by sheet number. Pick
  one, open a review, and the designs should come in that order. Reload
  the page — the dropdown must still show your pick.
- Open a review, step to a design, open the ZOOM compare view, then
  leave the page entirely (close the tab or click another screen). Click
  Approve Artwork again: it should walk straight back in — same door,
  same design, zoom already open.
- Now press CLOSE inside a review, then reopen Approve Artwork: this
  time it must show the normal start screen, not jump back in. Same
  after SAVE AND RELEASE finishes — next visit starts at the picker.
- "Freshest painted first" should put a rerun that just came back at the
  front of the queue.

---

## 55. WORKER IMAGES: ORDER PICKER, WALK-BACK-IN, AND NO MORE CROPPED
## THUMBNAILS — v198

- Worker Images now has an "order" dropdown: by sheet number / newest
  saved first / flagged first. The numbers must come in real numeric
  order (2 before 10 — before this fix the text sort put 10 first).
  Reload: the dropdown keeps your pick.
- Click an image so the enlarged view opens, then leave the page. Coming
  back to Worker Images must reopen that same image enlarged. Close the
  enlarged view with ✕ first instead, and coming back shows the plain
  gallery.
- Thumbnails across the app now show the WHOLE photo instead of a
  portrait crop: the worker's flag card, the Peek page flags, the
  worker's own catalogue list, and the style-reference preview on the
  Pipeline page. A landscape photo must be letterboxed, never cropped.

---

## 56. A REFUSED PAINTING CAN BE SENT BACK TO PAINTING — v199

- Open Pipeline → NEEDS ATTENTION. The San Francisco row should now
  carry a "refused at output" pill (hover it for the explanation), say
  "refused" instead of "999" under TRIES, and offer SEND BACK TO
  PAINTING next to MARK UNUSABLE.
- Tick it and press SEND BACK TO PAINTING. After the confirm, the row
  leaves the list and the painter picks it up on its next pass — watch
  it arrive in Approve Artwork if the repaint passes, or return to this
  panel if the filter refuses again. Repeat as many times as you deem
  worth the cost; MARK UNUSABLE when done trying.
- The Activity Log should show a "pipeline retry" line for the send-back
  (this was silently unlogged before).

---

## 58. PHOTOPEA EVERYWHERE, AND DELETING LETTERED VERSIONS — v201/v202

(The v200 heal brush was REMOVED in v202 before anyone tested it —
Photopea does its whole job better. Its old test item is gone with it;
the lettered-version machinery it introduced lives on underneath
Photopea and is tested here.)

- The 🖌 EDIT IN PHOTOPEA button must appear BOTH on the normal review
  card and in the zoom view. There is no HEAL SMUDGES button anywhere
  any more — gone on purpose, not broken.
- Press it. The editor should open over the page with your picture
  already loaded a moment later (it needs the internet in your browser;
  expect their ad panel). Fix a smear with your usual tools — pen
  selection, spot heal, clone stamp.
- Press SAVE BACK AS NEW VERSION. The overlay closes, the screen lands
  back on the same title, and the generations bar shows the new letter
  (v1b, or v1c if v1b existed). The colour and signature controls must
  still work on it, and approving it must build the print file as usual.
- If you flattened the image in Photopea, saving must still work and
  the print must come out full size — say if anything looks small.
- Pick a lettered version and press 🗑 DELETE. It should vanish from the
  bar, the parent version takes its place, and Diagnostics stays clean.
  Trying to delete v1b while a v1c made from it exists must refuse with
  a sentence naming v1c. There is no delete on paid generations —
  correct, not missing.
- Close the editor WITHOUT saving: it must ask first, and nothing
  changes on the site.
- Numbering after an edit: with v1 and v1b on a poster, press RERUN —
  the new paid generation must arrive as v2, not v3. (An edit is a row
  but not a generation; the counter was fixed to know the difference.)

Added in v203:

- The Approve Artwork badge in the sidebar must NOT go up when you make
  an edit — it counts decisions waiting, and an edit does not add one.
  (Before the fix each edit added one; your current inflated number
  corrects itself the moment the page reloads after deploy.)
- Double-click EDIT IN PHOTOPEA fast: exactly one editor must open.
- In the generations bar, v1b/v1c must be GREEN while v1/v2 keep the
  normal colour — paid and free telling apart at a glance.

---

## 59. RELEASE ONLY APPROVES WHAT YOU SAW — v204

- Open a review batch, look at a few designs, then (as the worker or by
  waiting for a rerun) let a new image become pending. Trigger a reload
  mid-sitting — save a Photopea edit, or refresh the page and let it
  walk back in. The tally at the bottom should now say "… · N arrived
  unseen, staying".
- Press SAVE AND RELEASE: the confirmation must repeat that the unseen
  ones stay waiting. After the save, they must still be pending — check
  the WAITING ON YOU count and the next batch.
- Step through every design in a batch and release: nothing should be
  held — "arrived unseen" only ever names images that were never on
  your screen.
- The cleanup from the incident: recall or accept today's uploads whose
  filename carries _v2 or higher (they are the repaints released before
  this fix).

---

## 60. A RE-SENT TITLE GETS THE NEXT LETTER — v205

- Take a title that is already live on FineArtAmerica. Send it back with the
  recall panel, let the machine repaint it, and let it upload again. The new
  listing should go up as "<name> B", not "<name>". For example, "Kyoto"
  becomes "Kyoto B".
- Send that same title back a second time and let it upload again. It should
  now go up as "<name> C".
- Check the address matches: the listing check should find "<name> B" live
  and should NOT report the title as missing. If it reports missing, the name
  we stored and the name FAA shows have drifted apart — that is the whole
  thing this was built to stop.
- The clean case: a title that was painted but NEVER uploaded, then sent
  back, should still go up under its plain name with no letter. The letter
  only appears for a place that has actually been live before.
- Panel wording: open the SEND TITLES BACK panel and read the note. It should
  now say a live title is safe to send back, and that the old listing stays
  live on FineArtAmerica until you delete it there.

---

## 62. IMAGES IN CHAT — v210

- On the admin chat, open a worker thread, press the image button (🖼) by the
  message box, press CHOOSE FILE, pick a screenshot, and send. It should show
  inline in the thread, and clicking it should open the full image in a new
  tab.
- Send one with a typed message too — both the text and the image should
  appear together.
- Paste an image link into the "…or paste an image link" box and send — it
  should render inline the same way.
- As a worker (log in as a worker, or have one do it), send you an image back.
  It should appear on your admin side.
- The privacy check that matters: a worker must only see images from their
  OWN thread. This is enforced in code, but worth one look — nothing in a
  worker's chat should ever show another worker's picture.
- Bad input: try sending a non-image file (a PDF) — it should refuse with a
  plain message, not break. Try a very large image (over 12 MB) — it should
  refuse for size.

---

## 63. HARD 350px SIZE FLOOR ON EVERY SIDE — v211

- First, if you ever set the size box on the Pipeline page by hand, open it
  and confirm it reads 350 (the label now says "Reject below this size"). A
  stored value wins over the new default.
- Save a small image (under 350 on a side) from the in-page grid — it should
  be refused outright, no "save anyway".
- Do the same from the phone add-on (Google) — also refused, and the add-on
  should show the refusal, not save it. The extension itself needs no update.
- Paste a small image link — refused, with a plain message and NO "save
  anyway" button or prompt.
- Replace an existing image with a small one — refused the same way, and the
  original image should stay untouched.
- The deliberate strict case: try a genuine wide, short picture (for example
  1600 wide but 320 tall). It WILL be refused now, because one side is under
  350. Confirm that is what you want; if it is too strict, the number is on
  the dashboard.
- A normal full-size photo (well over 350 both ways) should save exactly as
  before.

---

## 64. FLAGGING NO LONGER RELOADS OR CLOSES THE ZOOM — v212

- On Review Images, scroll well down a day, open an image in the zoom, and
  press FLAG FOR CHANGES. The page should NOT reload and should NOT jump to
  the top. The zoom should stay open on the same image, now showing CLEAR
  FLAG.
- Press → (or the next arrow) straight after flagging — you should move to
  the next image with no reload, whether the next one is flagged or not.
- Close the zoom. The image you flagged should show its red flag border and
  "flagged" pill, and the page should still be where you left it.
- Press CLEAR FLAG on an already-flagged image — it should clear in place,
  the pill and border should go, and again no reload.
- Flag several in a row and confirm you never have to scroll back down.

---

## 65. CHAT FILLS THE PHONE SCREEN — v212

- Open the chat on your phone. The message area should reach down near the
  bottom of the screen, with the SEND box just above the bottom edge — no
  large band of empty black space below it.
- Check it with only one worker in the list (a short list) and with the
  keyboard open — the chat should still fill the space, not stop short.
- Check the worker's own chat page on a phone too (log in as a worker).
- On a desktop, the chat should look exactly as before.

---

## 66. THE SLIMMED FLAG CARD AND THE LAST-WORKER-ACTION CHIP — v213

- As a worker, open Changes Requested. Each card should show the thumb, the
  paste box and REPLACE FILE side by side — no DELETE FILE, no big SEND FOR
  APPROVAL. Under the card is a small underlined line: "Nothing to change?
  Send it back to admin with a note." Clicking it asks for a note and sends
  the flag back to you unchanged.
- On a phone, REPLACE FILE should sit beside the paste box on the same row,
  not below it. FIND A REPLACEMENT sits on its own full row below the pair
  (fixed in v215 — in v214 all three crowded one row and the paste box had
  almost no space).
- Delete a flagged image from the saved-images panel (via FIND A REPLACEMENT
  or GO TO TITLE) — the flag should resolve with a record, same as before.
- The fixed defect: after a worker deletes a flagged image, their card
  should show the dashed placeholder picture AND the line "You deleted this
  image. Admin will review the deletion…" — before this it showed a bare
  card with nothing.
- On any admin screen, the status strip should show "last worker action"
  with the newest thing a worker did, like "humphrey saved Cortina 1.jpg ·
  09-15 09:16" — never your own admin actions. Clicking it opens the
  Activity Log. Have a worker save something and watch it update within ~15
  seconds.
- The two audit fixes, same version:
  · Try adding a small image (under 350 on a side) through YOUR own + ADD
    box on Worker Images. It should refuse with the size message — the
    admin door now has the same floor as every worker door.

---

## 67. THE CHIP NAMES THE TITLE AND LINES UP — v214

- On any admin screen, look at the "last worker action" chip after a worker
  completes a title. It should now name the place, like "humphrey completed
  Cortina d'Ampezzo, Italy · 09-15 09:16" — before this it just said
  "humphrey completed" with nothing after it. Claiming and skipping should
  name the place too.
- The chip should sit neatly in line with its neighbours. A very long title
  is cut off with "…" — hover over the chip to read the whole sentence.
- The date and time part should look smaller and greyer than the action
  itself.

---

## 68. FLAG TAGS CLEAR, AND SUBMIT-AS-IS ASKS FIRST — v216

- On Worker Images, open a flagged title's image in the zoom and clear the
  flag. The image's own red border goes, AND the title's red left-outline
  should go too if that was its last flag — with no page reload. If the title
  has another flagged image, the outline should stay. Flagging the first image
  of a clean title should add the outline live as well.
- As a worker, on a Changes Requested card, click "Nothing to change? Send it
  back to admin". It should now ask you to confirm before it sends, so a stray
  tap cannot fire it. The note is still optional.
- Was the "still flagged after I approve" problem really the Worker Images
  outline lingering? If you ever approve a flag and STILL see the red tag on a
  FRESHLY loaded Title List or Worker Images page, tell me — that would point
  at a different cause, and the new Diagnostics check below is there to catch it.
- Open Diagnostics. There is a new check, "Every title's flag tag matches its
  open flags". It should read green. If it ever lists a title, that title's
  stored flag is out of step with its real flags.

---

## 69. "EDIT IN PHOTOPEA" RESPONDS AT ONCE — v217

- On Review Images, click EDIT IN PHOTOPEA. The editor overlay should appear
  straight away with a spinner reading "Loading the picture into the editor…",
  even before the picture has finished downloading. It should not sit there
  looking dead.
- Because the overlay covers the screen, you cannot step to another image
  while it loads. The picture that opens should always be the one you clicked
  — the old "it opens the previous image I clicked" behaviour should be gone.
- The SAVE button should be greyed out until the picture is actually in the
  editor, then become clickable.
- It should feel a bit quicker to open, because the editor now boots while the
  picture is still downloading. On a slow connection the download itself is
  still the floor — but now you can see it is working.

---

## 70. AFTER THE FAMOUS BATCH, THE QUEUE FALLS BACK TO NORMAL — v218

You already tested the first half on 2026-09-17: GET as the worker brought
the famous landmarks (Great Wall #87836, Eiffel Tower #87837…) ahead of
Almaty #251. The half nobody has seen yet only becomes testable later:

- **When**: once the worker has finished (or you have returned) all 146
  famous titles.
- **What to click**: log in as the worker and press GET.
- **What should happen**: the queue goes back to plain number order — the
  next titles are the ordinary ones from #251 upward (Almaty, Omaha…), with
  no gap and no repeat of a famous one.
- **If it does not**: a famous title reappearing means its priority or status
  did not clear on completion; ordinary titles being skipped past means the
  ordering clause is wrong — say which you saw.

---

## 71. A MISSING PICTURE FILE NOW SAYS SO — v219

- **Where**: Changes Requested (as admin) and the flag panel (as the worker).
  Atlanta, Georgia (#36) is the live case.
- **What to click**: open Changes Requested. The Atlanta card should no
  longer show a broken thumbnail — it should say the picture file is
  missing and offer a DELETE THIS RECORD button.
- **Then**: press the button. The card disappears, the flag closes, and
  Atlanta returns to the worker queue as an ordinary pending title. The
  worker then saves a fresh picture for it like any other.
- **If it does not**: a still-broken thumbnail means the detection failed —
  say which screen you were on.

## 72. A FAILED DOWNLOAD LEAVES NOTHING BEHIND — v219

- **Hard to trigger on purpose** (it needs a download to die part-way), so
  treat this as a watch-item: if Diagnostics ever again shows a 0-byte file
  under "files on disk with no database record", that is this fix failing —
  say so. The Ostankino leftover from 2026-09-18 predates the fix and is
  cleaned separately.

## 73. THE K MARK ON WORKER IMAGES — v219

- **What to click**: open Worker Images on a day with pictures. Zoom into
  one and press **K** — the picture gets a green outline, a REVIEWED ✓
  pill, and its box in the grid and its title box turn green too. Press K
  again — it all clears. In the plain grid (no zoom), K marks the
  highlighted title, the one the ‹ › arrows stand on.
- **The count**: the line at the top ("N titles · M images total") now ends
  with "X NOT YET REVIEWED", falling as you press K, and "all reviewed ✓"
  when you finish.
- **The sort**: reviewed titles do NOT jump around as you press K. They
  sink to the bottom the next time the day loads or you touch the order
  dropdown — unreviewed ones then sit on top in your chosen order.
- **What it must NOT do**: nothing else changes — no flag, no approval, no
  pipeline movement. A worker replacing a marked picture clears its mark
  (you have not seen the new one).
- **If it does not**: say which of the three places (grid box, title box,
  zoom) missed the green, or whether the count disagreed with your eyes.

---

## 74. THE CHAT NOTIFIER, THIRD AND FINAL FORM — v222

The v220 badge failed again on 2026-09-20, and the real cause turned out
to be neither the badge nor the endpoint: **a chat tab left open in the
background was marking messages read the moment they arrived**, so the
unread count was honestly zero everywhere. v222 fixes the cause and adds
a second display.

- **The live test**: leave the chat page open in a background tab (that is
  the killer case), go work on any other screen, and have a worker send a
  message. Within ~15 seconds you should now see BOTH: a red beating
  **chat — 1 new message** chip in the top strip beside WORKER MACHINE,
  and the red count on the sidebar's Chat row and People ▾ heading, plus
  the sticky pop-up.
- **They clear only when a human reads** — opening the chat with the tab
  actually in front. A background tab no longer counts as reading.
- **If a worker message ever again sits invisible**, say so — but this
  time the cause had a reproduction, not a theory.

## 75. "SEEN" UNDER YOUR CHAT MESSAGES — v220

- **What to look for**: open Chat, pick the worker, look under the LAST
  message of yours that they have read — a small right-aligned "Seen HH:MM".
- **What it means**: the worker had the chat open after that message
  arrived. Messages below it, they have not seen yet.
- **It moves on its own** while the page is open: when the worker reads,
  the line jumps down to your newest message within a few seconds.
- **If it sits under the wrong message** or never appears although the
  worker clearly replied, say so.

---

## 76. ISLANDS SEARCH WITHOUT THE WORD "ISLAND" — v221

- **Where the lever is**: Settings page, "Kinds searched WITHOUT their
  word" — it ships saying "island". Add or remove kind words there any
  time; comma-separated.
- **What to click**: open an island title as the worker (for example
  Mallorca) and press SEARCH. The query line above the grid should read
  "Mallorca Spain" with NO "island" on the end, and the results should be
  the place rather than anonymous landmass-from-the-air shots. The GOOGLE
  button's tab should search the same words.
- **Mind the cache**: search results are remembered for up to a day, so an
  island searched recently shows OLD results until you press the re-search.
  The query line is the truth — read it, not the pictures.
- **A castle or city should still carry its word** — only the kinds listed
  in the box lose theirs.
- **If it does not**: say which button (SEARCH, a phrasing, or GOOGLE) and
  what the query line showed.

---

## 77. RETIRE TITLE — PAY THE WORKER, BIN THE PICTURE — v222

- **Where**: Worker Images, zoom into any picture — a quiet RETIRE TITLE
  button sits at the end of the row (it turns red when you hover).
- **What to click**: press it on a hopeless title (the Rouen maritime
  museum is the live specimen). The dialog demands a reason AND the typed
  word Confirm before its button arms — a stray click can do nothing.
- **What should happen**: the title vanishes from the day's gallery; on
  the Title List it now shows under the new "Unusable (retired)" filter,
  grey pill, and your reason appears when the mouse rests on the pill.
  The worker's picture file is gone from the workspace.
- **The money check — the important half**: open Payments. The retired
  picture must STILL be counted in the worker's unpaid total, exactly as
  if it were live. If retiring a picture makes the payable count DROP,
  say so immediately — that is the one wrong outcome this design exists
  to prevent.
- **It must refuse**: a picture that is processing, uploading or already
  listed on the marketplace cannot be retired — expect a plain refusal
  naming the state.
- This is also the intended tool for the both-worked duplicate pairs
  (Giza, Winter Palace/Hermitage…): retire the loser, keep the pay.

---

## 78. THE AUDIT'S SMALL SEALS — v224

Three quiet things from the 2026-09-20 audit; one glance covers them all:

- **Diagnostics** gains a new row, "Retired titles hold nothing" — it
  should read green/clean. If it ever lists a row, a door around the
  retire flow leaked; tell me which row.
- **ADD on a retired title refuses**: on Worker Images, a retired title no
  longer appears at all, but if one ever does, its + ADD box must answer
  "retired as unusable — cannot take new images" rather than accept.
- Nothing to click for the upload-queue stand-down — it matters only once
  uploads run; the strip's "waiting: N to upload" simply must never carry
  a phantom from a retired title.

---

## 79. CHANGES REQUESTED GETS THE REAL ZOOM — v225

Open Changes Requested while anything is waiting (any section):

- **Click a thumbnail.** The same zoom as Worker Images should open in
  place — title with its number, the kind drawing, the size line, the
  source pill, CHECK GOOGLE — instead of a bare file in a new browser tab.
- **Arrow keys** step through every picture on the page; Escape closes;
  **K** marks one as looked-at (green ring on the thumbnail too).
- The zoom here deliberately has NO flag or retire
  buttons — decisions stay on the card (APPROVE / REJECT with your typed
  verdict).
- **Approve = reviewed:** APPROVE (single fix) or APPROVE COMPLETION
  should leave those pictures wearing the green K ring afterwards on
  Worker Images, without you pressing K.
- A card whose picture file is MISSING keeps its plain card and the
  DELETE THIS RECORD button — no zoom for a picture that has no file.

---

## 80. DECIDE FROM INSIDE THE ZOOM — v226

On Changes Requested, click a thumbnail to zoom:

- The zoom now shows the same buttons as that picture's card — for
  example APPROVE and REJECT & SEND BACK — plus a verdict text box.
  Type the verdict in the zoom and press the button there; it must behave
  exactly like pressing the card's button (same confirm question, same
  result). A verdict typed in the zoom must reach the worker on a reject.
- The K shortcut does nothing on this page any more — approving is what
  marks a picture as seen here.
- On Worker Images: flag a picture and IMMEDIATELY arrow to the next one.
  The zoom must stay on the picture you moved to — it must not jump back
  to the one you just flagged, and the old comment must not appear under
  the new picture. That was the long-standing mix-up; refresh no longer
  needed.
- Re-test the thing I could not reproduce: open a zoom, close it, click
  another image. If clicks ever go dead again, press F12, open Console,
  and send me the red text plus which page you were on.

---

## 81. ONE LIST, ONE NUMBER + THE TWO CONSOLE ERRORS — v227

- **Changes Requested is now two bands.** Everything with your buttons
  (completions, replaced pictures, deletions) sits in one "WAITING ON
  YOU" list, newest first, action word on each card. Untouched flags sit
  in "WAITING ON THE WORKER" below. Check nothing you expect is missing.
- **The sidebar badge must equal the WAITING ON YOU count** — same
  number, always. That badge used to ignore completions and deletions.
- **No more double image:** a completion card only shows "THE TITLE ALSO
  HOLDS" when that picture differs from the one above, or when the title
  is empty.
- **Zoom, second click:** open a picture, close, open again — must work
  every time now, on both pages.
- **The sidebar chat badge — first time it can ever work:** have the
  worker message you while you are NOT on the chat page. The red number
  must appear on the sidebar's Chat entry. Broken since it was built, so
  this is a first real test.

---

## 82. NO RED FLAG ON AN EMPTY TITLE — v228

- Log in as the worker (or look over his shoulder). Atlanta and
  Yellowstone should no longer carry the red FLAG tag. Atlanta keeps its
  ADMIN NOTE pill, and clicking it still shows your note.
- Any title with 0 saved must never show FLAG. A title whose live
  picture still has an open flag must still show FLAG as before.

---

## 83. DECIDE WITHOUT LEAVING THE ZOOM — v229

- On Changes Requested, open a picture in the zoom and press APPROVE (or
  REJECT with a verdict typed in the zoom box). The zoom must stay open
  and show the NEXT waiting picture, with no page reload.
- The count in the WAITING ON YOU heading must go down by one each time.
- After the very last card, the zoom closes and the band reads
  "All done here".

---

## 84. NEWEST INSTRUCTION FIRST ON EVERY CARD — v230

- Find (or make) a title you REJECTED as a completion, which the worker
  has since fixed. Its card must now show "Your latest: <your reject
  note>" highlighted at the top, and "First flag: …" in grey beneath.
- A single picture you rejected once shows the same two lines, newest on
  top — no more one run-on sentence.
- A flag you never rejected just shows "Your flag: …".

---

## 85. NEWEST INSTRUCTION IN THE ZOOM TOO — v231

- Open the zoom on a picture you sent back with a note. The flag panel in
  the zoom must read "Your latest: <note>" on top, "First flag: …" below —
  the same as its card. Check once on Changes Requested and once on
  Worker Images.
- If a picture shows on two cards at once (a DELETED card's "now holds"
  strip and its own REPLACED card), clicking it inside each card must show
  THAT card's buttons in the zoom.
- Press SEND BACK on a DELETED card. On the worker's screen the title must
  show your ADMIN NOTE, with no red FLAG. Then run Diagnostics: it must
  NOT list that title under "flag marker is stale".

## 86. NO RED OUTLINE WITHOUT A FLAG — v232

- Open Worker Images on Beirut's day. The title must have no red outline.
- Run Diagnostics. The "flag marker" check must show no titles.
- Flag any picture, then clear the flag inside the zoom. The red outline
  must appear, then disappear, without reloading the page.

## 87. OPEN BUTTONS AND THE PAID BAND — v233

- Run Diagnostics. The identical-pictures line should read "2 identical
  pictures: <title> and <title>", with one OPEN button for each picture.
  Each button should land on the right day with that picture zoomed in.
  Reload that page, and the zoom should NOT open again by itself.
- Open Worker Images on a day you have fully paid. A gold PAID band should
  sit at the top with the pay date.
- Open a day where part was held back, for example because a flag was open
  on pay day. The band should read "N of M" and list the unpaid ones, and
  clicking one should open it.
- Open a day you have not paid yet. There should be a small grey
  "NOT PAID YET" line only.
- (v234) In the "still to pay" list, a "flag still open" item should be
  red, and a "waiting for the next payment" item should be amber.

## 88. SAME PICTURE ON TWO TITLES, AND THE GOOGLE ADD-ON — v235

- As a worker, save a picture for one title. Then open another title and
  paste the SAME picture link. With the switch on "warn", a question should
  name the first title and let you go ahead. Press Cancel, and nothing
  should be saved.
- Set the switch to "block" (Settings, "Same picture on two titles") and
  try again. It should refuse, with no way round it. Also try it from the
  search grid and from REPLACE.
- Swap a picture from the search grid, but pick one that gets refused (for
  example a tiny one). The old picture must still be there and still open.
- Install poster_admin_extension (see its README_INSTALL.md). Press CHECK
  GOOGLE once, put the Google tab beside the site in split view, then arrow
  through pictures. Google should follow in the SAME tab. Close the Google
  tab and arrow: nothing new should open.
- Workers with the phone add-on: after updating it to 1.9, sending an
  already-used picture should say which title already has it.

## 89. LEAVE FOR PHOTOSHOP, AND THE 7 / 8 / 9 KEYS — v236

- On Approve Artwork, press 8 on a title. It should get a blue outline and
  read "left for Photoshop". Press 7 on another (rerun) and 9 on a third
  (keep).
- Try the keys with Num Lock both on and off. The number-pad 7, 8 and 9 must
  work either way, and 4 / 6 must still step.
- (Changed in v238 — see item 91 for how saving a blue one now behaves.)
- Change a key in Settings (the Approve Artwork keys box). The buttons and
  the key list on the screen should show the new key.
- On Worker Images, press 9 on a title. It should get the green "looked at"
  mark. K should no longer do anything there.

## 90. A NEW PICTURE AFTER A DELETION COMES BACK TO YOU — v237

- Flag a picture. As the worker, delete it. As admin, press ACKNOWLEDGE on
  the deleted card. As the worker, save a new picture and press DONE. The
  title must appear in Changes Requested with "NEW PICTURE YOU HAVE NOT
  SEEN". Approve it, and it completes.
- Same again, but press SEND BACK instead of ACKNOWLEDGE. DONE must again
  wait for you.
- On a title you marked with the keep key, reopen it as the worker, swap the
  picture, and press DONE. It must wait for you.
- On a title whose picture is greenlit or already painted, try delete,
  REPLACE and SKIP as the worker. All three must refuse with a message.
- Run Diagnostics and read "finished titles hold a replacement picture you
  never saw". Each link should open the picture on Worker Images.

## 91. THE PHOTOSHOP QUEUE — v238

- If some pictures are still blue from before v238, open the normal review
  and press SAVE & RELEASE once. They should move to the new queue.
- Press 8 on two titles, pick v1 on one of them first, then SAVE & RELEASE.
  The save line should say "2 moved to the Photoshop queue". The button
  JUST THE PHOTOSHOP ONES should now read 2.
- Press REVIEW NEXT 20. Neither of the two should be in the batch. The big
  button's "waiting" number should have dropped by two.
- Press JUST THE PHOTOSHOP ONES. Both should show with a blue outline, and
  the one where you picked v1 should open on v1.
- Edit one in Photopea and save the edit. It must stay in this door. Press 9
  on it, leave the other one alone, and SAVE & RELEASE. Only the kept one is
  released. The other must still be in the door afterwards.
- In the door, press 7 on a picture and save. It should go to regenerate and
  leave the door.
- Run Diagnostics and read "left for Photoshop". It should be green.

## 92. USE MY OWN PICTURE, AND UNREVIEWED DAYS FIRST — v239

- Worker Images: open a title that has a worker picture. The + ADD box is
  gone; press USE MY OWN PICTURE. Paste a link, type a reason, and press
  USE THIS PICTURE. The worker's picture should disappear, yours should show
  a gold ADMIN PICK label and a green "reviewed" outline, and the title
  should appear on the Pipeline page as sent to painting.
- Do it again from the zoom on another title, this time with a file from
  your computer instead of a link.
- (v242) On Worker Images, flag a title, then press USE MY OWN PICTURE on
  it. You should be asked whether to go ahead, with your flag note quoted.
  On Changes Requested the same button should NOT ask.
- (v242) On a day with a picture saved after the day was paid, that name
  in the PAID band should be blue, not amber.
- (v241) Try the Inglewood file again. If it is an AVIF picture, the message
  should say so and tell you how to turn it into a JPEG. Try a link from a
  site that blocks downloads: the message should tell you to use Choose File.
- Try a picture already used on another title. You should get a warning
  naming that title, and OK should save it anyway.
- Changes Requested: press USE MY OWN PICTURE on a flag card, on a
  completion card and on a DELETED card. Each card for that title should
  leave the page.
- Skipped: press it on a skipped row. The row should leave the page.
- Needs Attention: press it on a retired title. The title should come back
  (Title List shows it complete), and your picture goes to painting.
- As the worker, try to reopen or open that title. It should refuse and say
  the admin chose the picture.
- Payments: the worker's replaced picture should still be payable, and
  yours should never appear there.
- When the painting arrives on Approve Artwork, it should carry the ADMIN
  PICK label.
- Worker Images with no date in the address: it should open on the oldest
  day that still has pictures that are neither reviewed nor flagged. NEXT
  DAY TO REVIEW should walk through the rest, and disappear when there are
  none left.
- (v240) On a day with a mix, the order should be: untouched titles first,
  then flagged (red) ones, then reviewed (green) ones. With the order box
  set to "flagged first", the flagged ones come first instead.
- Run Diagnostics: "more pictures than they take", "your own pictures ...
  painting" and "painting(s) of removed pictures" should all be green.

## 93. EVERYTHING BEFORE THIS WEEK ON PAYMENTS — v243

- Press EVERYTHING BEFORE THIS WEEK. FROM should be the first day any
  picture was saved, and TO should be the day before this week started.
- Each worker's number should include an unpaid picture from two or more
  weeks ago, and should not include anything you have already paid.

## 94. EVERY PICTURE NEEDS A MARK ON APPROVE ARTWORK — v244

- Open a batch, mark all but one picture, and press SAVE & RELEASE. It
  should NOT save. It should jump to the unmarked picture and say how many
  have no mark.
- Mark that one too and press SAVE & RELEASE. It should save.
- In another batch, mark a few and press SAVE ONLY WHAT I MARKED. Only the
  marked ones go; the rest are still there next time.
- The line under the pictures should say "N NOT MARKED YET" while any are
  bare.
- In JUST THE PHOTOSHOP ONES, SAVE & RELEASE should still save with pictures
  left unmarked — they simply stay in that queue.

## 95. PHOTOPEA SLIDING SIDEWAYS — v245

- Open a few pictures in Photopea. If the editor opens pushed to the left,
  within a few seconds it should slide back by itself and a message should
  say how many pixels it had slid. Tell me that number.
- If it is ever cut off and NO message appears, press FIX EDITOR VIEW in the
  top bar. If that does not fix it either, the cause is something else —
  send a screenshot.

## 96. A REDO AFTER YOU REJECTED OR DELETED COMES BACK TO YOU — v246

- Run Diagnostics and read "finished titles hold a replacement picture you
  never saw". Atlanta, Georgia should now be listed. Open it and look.
- Reject a title's completion on Changes Requested. As the worker, swap its
  picture and press DONE. It must come back to Changes Requested.
- Flag a picture, delete it yourself (DELETE THIS RECORD or the delete
  button), then as the worker save a new one and press DONE. It must come
  back to Changes Requested.

## 97. A TITLE IS PAID ONCE, AND A REDO WAITS FOR YOUR LOOK — v247

- Open Payments and press EVERYTHING BEFORE THIS WEEK for the worker. The
  four pictures found on 2026-09-29 (picture records 970, 971, 1011 and
  1018) should be gone from the total. All four are redos you have not
  looked at yet. Their old pictures were never paid, so each one becomes
  payable once you approve it.
- Open Worker Images on one of those days. The PAID band should list the
  picture in red with "a replacement you have not looked at yet".
- Approve one of the three waiting titles on Changes Requested. Its
  picture should then appear on Payments, unless its title was already
  paid.
- As the worker, open My History. A redo on an already-paid title should
  show as "not paid", not as "eligible".
- Run Diagnostics and read "titles paid more than once". It should be
  green.

## 98. A TOP-INTO-BOTTOM BACKGROUND ON APPROVE ARTWORK — v248

- Open Approve Artwork. Each picture's colour bar should show a TOP and a
  BOTTOM swatch. A picture you never touched should show blue at the top
  fading to black at the bottom.
- Change the bottom swatch to a green. The picture should change at once,
  with the green only near the bottom.
- Press Shift+E and click some trees. That colour should become the
  BOTTOM colour. Press E and click the sky. That colour should become the
  TOP colour.
- Keep the picture and save. When its print file is built, open it. The
  blend in the file should match what the screen showed.
- Set both swatches to the same colour. The picture should show one flat
  colour, as before.
- On the Settings page, the new box "BOTTOM colour" should read #000000.

## 100. NO RELOAD AFTER USE MY OWN PICTURE, AND QUICK NOTES — v250

- On Worker Images, open a title in the zoom and use USE MY OWN PICTURE.
  The page should not go blank or jump to the top. The zoom should stay
  open on the same title, now showing your picture.
- In the zoom, two small buttons should sit at the top right: "generic"
  and "camera angle". Clicking one should type it into the comment box.
  Clicking the other should add it after a comma. Nothing should be
  flagged until you press FLAG FOR CHANGES.
- On the Settings page, the SEARCH group should have a box called "Quick
  note buttons in the zoom". Add a line, save, and reload Worker Images.
  The new button should appear.
- Open a picture's zoom on Changes Requested. The same buttons should be
  there.

## 101. "LEFT" COUNTS, FOLDED PAID LIST — v251

- The counter under the gallery should read like "2 / 100 (61 left)", and
  the zoom like "2 / 102 (31 left)". Keeping or flagging one should lower
  the number left.
- The PAID band should show one line, such as "98 still to pay", with small
  coloured counts. The arrow should open the full list.
- USE MY OWN PICTURE: the dialog should count seconds while it fetches.

## 102. KEEP BUTTON IN THE ZOOM, FOR THE PHONE — v252

- On your phone, open Worker Images and tap a picture. A green KEEP button
  should sit beside FLAG FOR CHANGES.
- Tap KEEP. The button should change to "KEPT ✓ — UNDO", the REVIEWED pill
  should appear, and the "(x left)" number should drop by one.
- Tap it again. Everything should go back.
- On Changes Requested, the zoom should NOT show a KEEP button.

## 103. DOWNLOAD THE GOOGLE ADD-ON FROM THE SITE — v253

- On Worker Images, press ⬇ GOOGLE ADD-ON in the top bar. A file called
  poster_admin_extension.zip should download.
- Unzip it. You should get one folder, poster_admin_extension. In Chrome
  open chrome://extensions, switch on Developer mode, press Load unpacked
  and pick that folder. CHECK GOOGLE should then keep one Google tab.
- Signed in as a worker, the address /admin/extension/google-addon.zip
  should refuse.

## 104. THE PASTE BOX SWAPS INSTEAD OF ADDING A SECOND PICTURE — v255

- As a worker, open a title that already has its picture. Paste a link to a
  different picture into the paste box and press save.
- A question should appear: "This title already has 1 of 1 image. Replace
  it with this one?" Press Cancel. The title should keep its old picture and
  still show 1 saved.
- Paste again and press OK this time. The new picture should replace the
  old one, and the title should still show 1 saved, not 2.
- Optional: flag a picture, then replace it through the paste box as the
  worker. The flag should arrive back with you on Changes Requested,
  showing the new picture.
- Diagnostics: "Titles holding more pictures than they take" should list
  the titles that already hold two pictures, including unfinished ones.

## 105. YOUR OWN PICKS REACH PAINTING — v256

- After deploying, open Diagnostics. "Your own pictures are not on their
  way to painting" should be clean, or show only titles that also hold a
  worker's picture.
- Use USE MY OWN PICTURE on a title the worker has NOT finished. The
  title should finish and the pick should appear in "waiting to paint".

## 106. PASTE A COPIED PICTURE — v257

- In Google Images, right-click a full-size picture and choose Copy image.
- On Worker Images, open a picture in the zoom and press Ctrl+V. USE MY OWN
  PICTURE should open with your picture in it and its size underneath.
  Press Enter or USE THIS PICTURE. The title should change in place.
- Press PASTE PICTURE in the zoom instead: it should ask you to press
  Ctrl+V, and the picture should appear when you do.
- Click in the zoom's comment box and paste some words: they should go
  into the box as normal, with no dialog.
- On a phone, try press-and-hold in the paste box, then Paste. Tell me
  whether the picture arrives; I could not test that here.

---

## 108. PAY AHEAD — v261

- After the repair (run #6 converted), Payments with 09/12 → 10/11 should
  show 2492, not 2499.
- Open MARK PAID on a range with flagged pictures and tick PAY AHEAD. The
  box should say how many pictures, and how many are not checked yet, and
  the amount should go up to include them. Untick: it should go back.
- Payment history: run #6 should read 130 × 5 = 650, run #5 215 × 5 = 1075.

---

## 109. "SAVED LATER" LABELS — v262

- Worker Images, 11 Oct: Fatehpur Sikri should show a green "saved 13 Oct"
  label, in the gallery and in the zoom.
- Payments, EVERYTHING BEFORE THIS WEEK: the 11 Oct line should read
  "(1 saved later, on 13 Oct)". If the yellow chip shows 11 Oct, it should
  add "(saved after your last payment)".

---

## 110. CHAT CANNOT BE DOUBLE-SENT — v263

- Type a message and press SEND several times quickly. One message should
  arrive, and a faded "Sending…" bubble should show while it travels.
- Send the same short message again straight away: it should not appear a
  second time. Wait 30 seconds and send it again: now it should.

## 111. PROMPT TEST MODE IS GONE, RERUNS PAINT AGAIN — v264

- Open Approve Artwork. The PROMPT TEST MODE panel should no longer be
  there. Everything else on the screen should look the same.
- Mark a picture RERUN and save, with the pipeline set to RUN. The picture
  should go back to painting with the main prompt, as before test mode
  existed. It should not wait anywhere.
- Any pictures that were waiting in the old test pile now count as
  "waiting to paint" and will paint once the pipeline runs.

## 112. PAINTING FOLLOWS YOUR K — v265

- On Pipeline, open the GREENLIGHT tab. MODE should read "Automatic — paid
  and kept (K)…" and a box "MINUTES AFTER K BEFORE PAINTING" should show 5.
  If you set MANUAL earlier, set it back to Automatic and press SAVE.
- On Payments, press MARK PAID. The PAY AHEAD box should already be ticked,
  and CONFIRM should stay greyed for a moment while the count arrives.
- After paying, the message should say how many already-checked pictures
  went to painting. Pictures you have not pressed K on should NOT start
  painting.
- On Worker Images, press K on a paid picture. Within about 6 minutes it
  should go to painting (the status strip's "to paint" number goes up).
- Press K on another paid picture and press K again within a minute. It
  should never go to painting.
- Flag a paid picture you had already pressed K on, before it is painted.
  The worker should be able to swap it.
- Press K on a picture saved this week (not paid yet). It should wait until
  next Monday's payment.

## 113. STEP 2, BATCHES AND THE 417 SWAP — v266

Deploy with the pipeline still PAUSED. Then:

- On Pipeline, the new **AI PAINTING** panel should say **STEP 1 — OFF**,
  STEP 2 on, and "Sending: as BATCHES".
- On Settings → Processing, a new **STEP 2 (THE FLATTEN) AND BATCHES** panel
  should show your step 2 prompt word for word, gpt-image-2-2026-04-21,
  medium, opaque.
- Top up OpenAI. On Needs Attention press **RETRY ALL AFFECTED** on the 95.
  The AI PAINTING panel should then say about 95 "named by hand".
- On the AI PAINTING panel press **SEND 689 PAINTED PICTURES TO STEP 2** (the
  number may differ a little). Then press **RESUME**.
- Within about 10 minutes the panel should list two batches: one "step 2
  (flatten)" with about 689 pictures and one "step 1 (painting)" with about
  95. If OpenAI refuses, Needs Attention shows "OpenAI refused a batch" with
  its reason, and nothing is charged.
- Within 24 hours the step 2 batch should read "finished", and the pictures
  should be on **Approve Artwork**. Each should show its version as "v1 step
  2" and have **no colour controls**. The buttons should read REPAINT (7),
  **REDO STEP 2 (6)**, LEAVE FOR PHOTOSHOP (8), KEEP (9).
- Pick an older painting version in the version bar (for example v1) and
  press REDO STEP 2. After SAVE it should go back into a step 2 batch, and
  no new painting should be made.
- KEEP one and save. Its print file should carry your signature.
- Once some of the 417 are kept, the panel should show **SWAP N LIVE
  LISTINGS NOW**. Make sure the artist name on the Listing check tab reads
  exactly "Illusination Travel Posterz". Copy the worker machine folder
  first (see the deploy note), then press the button and watch RECENT JOBS.
  Check one listing on FineArtAmerica the next day: same title and address,
  new picture.
- Press STOP on a batch you do not mind losing. The panel should say
  "stopping", then "stopped", and the unfinished pictures should go back in
  the queue.
- When you are happy, switch **STEP 1 ON** on the AI PAINTING panel, and set
  the account's daily limit back to 100.

---

## 114. SKY GRADIENT ON REDO STEP 2 — v288

**Where:** Approve Artwork, on a picture whose sky came out as flat bands
(for example Dubai or Moscow). Step 2 must be on.

**What to click:**

1. Press SKY GRADIENT beside REDO STEP 2. It should turn magenta and read
   ☑ SKY GRADIENT.
2. Press REDO STEP 2. The picture's status line should end "· sky gradient".
3. Press SAVE.
4. When the new step 2 picture comes back, its version button should end
   "· sky".
5. Open Settings, Step 2. The box "Step 2 prompt, sky gradient version"
   should hold your prompt with "gradient" in the sky line.

**What it means if it does not:** if step 4's label has no "· sky", the
picture was sent the normal prompt. Tell me which picture it was.

## 115. DELETE THE 417, RENAME, RE-UPLOAD — v289

**Where:** Approve Artwork, then FineArtAmerica in your own browser, then
the Listing check tab. Do these in this order.

**What to click:**

1. Set the account's daily limit to 0 on the Upload tab, so nothing goes
   up while you work. Finish approving on Approve Artwork.
2. On Approve Artwork, try USE MY OWN PICTURE on one picture. The new
   picture should replace the old one on that title, and it should appear
   to be painted even though Step 1 is off.
3. Open your FineArtAmerica shop page, signed in. Press F12, open Console,
   and paste all of `tools/faa_delete_all.js`. It deletes nothing yet. The
   table should list your listings and the total should be about 417.
4. Change `MODE = 'PREVIEW'` to `MODE = 'DELETE'` and paste it again. Say
   OK to the question. It deletes one listing every 1.2 seconds and stops
   by itself.
5. On the Listing check tab, run the check. Every listing should read Page
   Removed (410). Do this BEFORE the rename.
6. Rename the shop on FineArtAmerica to "Illusination Travel Prints". Type
   the new name, exactly as FineArtAmerica shows it, as the account's artist
   name on the Listing check tab.
7. Press RE-UPLOAD in the "PUT YOUR DELETED LISTINGS BACK UP" panel. It
   should say how many joined the queue and how many wait for approval.
8. Set the daily limit back to 100. The first uploads should be the old
   listings, with plain titles (no "B", no "#2").

**What it means if it does not:** if step 3 shows 0, the script cannot read
the delete numbers on the page — stop and tell me. If step 5 shows some 404
instead of 410, those addresses are wrong and RE-UPLOAD will leave them
alone — tell me which. If a title goes up with "#2" in step 8, pause
uploads at once and tell me which title.

## 116. YOUR OWN PICTURE ON A LIVE TITLE, AND NEXT NOT MARKED — v290

**Where:** Approve Artwork.

**What to click:**

1. Find a design whose worker photo is poor and which is still live on
   FineArtAmerica, for example Hamburg. Press USE MY OWN PICTURE and paste
   your picture. It should now be accepted. The message should say the
   FineArtAmerica listing now belongs to your picture, which goes up when
   you RE-UPLOAD.
2. Your picture should be painted even though Step 1 is off. When it comes
   back, approve it. Nothing should be uploaded yet, because the old
   listing is still live.
3. After you delete the 417 and press RE-UPLOAD (item 115), Hamburg should
   go up with YOUR picture, with a plain title.
4. In a batch, mark a few designs. Type 1 in the number box and press
   Enter. Press * (on the number pad, or Shift+8). It should skip every
   design that is already marked and stop at the first one that is not.
   The NEXT NOT MARKED button does the same.
5. When every other design is marked, * should stay put and say no other
   design is waiting.

**What it means if it does not:** if step 1 still refuses, read me the
message. If step 3 sends the worker's old picture, or the title has a "B"
or "#2", pause uploads and tell me which title.

## 117. A BATCH KEEPS ITS DESIGNS UNTIL YOU SAVE IT — v291

**Where:** Approve Artwork, the "everything waiting" button.

**What to click:**

1. Open a batch and mark a few designs, but do not save.
2. Wait until a repaint comes back, or press RERUN on a design in another
   batch earlier and let it finish. Then reload the page (F5).
3. The same designs should come back, in the same order. The repaint
   should not be among them. The button on the start screen should read
   CONTINUE THIS BATCH, with the number of designs in it.
4. Press * (NEXT NOT MARKED). It should only stop on designs of this batch.
5. Save the batch. The next batch should now include the repaint.

**What it means if it does not:** if the repaint shows up in the open
batch, tell me which design and whether you reloaded or used another
device. The batch is remembered by this browser only, so a phone or a
second browser picks its own batch.

## 118. THE USAGE TAB — v292

**Where:** the Usage tab, in the JUST LOOKING band, next to Stats.

**What to click:**

1. Open the tab a few hours after the deploy. The server fills in the older
   days one batch every two minutes, so the first hours look short.
2. Press 7 DAYS, 14 DAYS and 30 DAYS, then pick two dates by hand. The
   tiles and every chart should change with them.
3. Change STEP, KIND, SENT and PROMPT one at a time. For example, KIND =
   Repaint should show only the repaint part of the spend bars.
4. Hover a bar in SPEND PER DAY. The box should show each part in dollars.
5. Pick one finished day. Compare its spend with OpenAI's usage page for
   the Travel Poster key on the same day. OpenAI counts days in UTC, and so
   does this tab. The two should match within a few cents.
6. Open TABLE at the bottom. Its numbers should match the charts.

**What it means if it does not:** if a day is much lower than OpenAI's
page, tell me the day. The footer says how many batches are still waiting
to be counted; a day with a waiting batch is short until it is counted.

## 119. THE DAILY LIMIT COUNTS 24 HOURS — v293

**Before you start:** copy the new `worker_service/` folder to win-vps-1.
The Nodes panel should then show agent 1.35.0.

**What to click:**

1. Open the Upload tab. Each account card should say "N / 100 in 24 h"
   instead of a count for today.
2. Set the daily limit back to 100. Nothing should upload until about
   23:00 your time on 5 Nov. The card shows about 201 used until about
   10:45 your time, when the morning's 100 drop out, and about 101 after
   that. From about 23:00 the 101 from just after midnight Nairobi drop
   out one by one, and uploads start again.
3. After that, press RETRY on the Failures tab for the 117 that failed
   because FineArtAmerica had logged the account out.
4. The next day, check that no more than 100 went up in any 24 hours.

**What it means if it does not:** if more than 100 go up in 24 hours, or a
run keeps going after "logged out of your account", tell me the time.

## 120. THE JUNIQUE FETCH AND UPLOAD TOOLS — v296 (on this laptop)

**What it is:** two tools in `tools/junique`. Fetch copies the next N print
files from S: to `Downloads\Junique uploads` and remembers them; unfinished or
failed ones come first. The upload window puts them on Junique by clicking in
its own Chrome, and stops before Publish so you can check each one.

**What to click:**

1. Run `python tools\junique\junique_upload.py`. Press "Open Chrome (sign in
   once)" and sign in to Junique in that Chrome.
2. Type 1 in "How many" and press Fetch. One file should appear in
   `Downloads\Junique uploads`.
3. Press "Upload the fetched designs" and watch. When the log says READY,
   check the products, the artboards, the black colour and the shower
   curtain, then click Publish yourself. The log should then say PUBLISHED.
4. If that looks right, do 3 more the same way, then try "Publish by itself".

**What it means if it does not:** the log says FAILED with the reason and a
screenshot path. Send me both. A draft it left on Junique is named in the log;
delete it there by hand.

## 121. THE GOOGLE PLACE CHECK IS GONE — v297

- Open Worker Images on a day with pictures. No round "place ✓" or "CHECK
  PLACE" dot should show on any picture, and there should be no PLACE CHECK
  THIS DAY button.
- Open a picture in the zoom. There should be no CHECKED, IT'S FINE button.
  CHECK GOOGLE should still open Google Images. Press the keep key: the
  picture should be marked kept as before, and pressing it again unmarks it.
- The order menu should offer three choices: sheet number, newest, flagged.
- The Pipeline settings page should have no "Check each image is the right
  place" box and no "Google Vision key" box.
- Diagnostics should have no row about the place check.
- You can now delete the Vision API key in Google Cloud (or switch the
  Vision API off) so nothing can ever be charged there.

## 122. USAGE STAYS IN THE PROJECT; SERVER BILLS; PAY BY MONTH; DATES — v298

- Open your project, then click Usage in the left menu. The left menu should
  stay on the project (Home, Worker Images ... Usage, Peek), not jump back to
  All Projects.
- Scroll to the bottom of Usage. A small SERVERS · MONTHLY line should show
  Hetzner $14.09 and Contabo €24.50. Click "edit" next to one, type a new
  price, and the line should show it. Nothing is paid from here.
- Under it, WORKER PAY · MONTH BY MONTH should list Humphrey's pictures and
  KES per month for this project, with "(so far)" on this month. Since v300
  every column is by the month the pictures were saved: September and
  October should show Pay KES equal to Paid KES (5,165 and 12,217), and
  November should show To pay for the pictures not paid yet.
- From 24 Nov a small "Pay servers: ..." pill should show in the top bar on
  every admin page. Tick Paid: the pill should go and stay gone after a
  reload. It should come back on 24 Dec.
- Look at the date boxes on Usage, Payments, Earnings, Pipeline and Review
  Images, in dark and in light mode. The date text and the calendar icon
  should be easy to read.

## 123. JUNIQUE: RE-UPLOADS AND THE NEXT SHOP — 2026-11-26 (on this laptop)

- Upload the 5 fetched re-uploads with "Publish by itself" off. The top line
  should read "Shop 1 100/100 · Shop 2 0/100" after the fifth.
- The next upload should log "→ Shop 2". Watch it: the design should appear
  in the Shop 2 tab on Junique, not Shop 1 (not yet proven; the empty-shop
  "Create a new design" button is used there).

## 124. RE-EDIT A POSTER ALREADY LIVE — v306

- Pipeline → title search, find Marrakech. The live poster should show a
  RE-EDIT button in the TITLE cell. Press it and confirm. A line under the
  title should read that it is waiting to be redone, with CANCEL RE-EDIT.
- STAGE → "Re-edits of live posters (1)" should list only that title.
- Approve Artwork should show RE-EDITS (1). Open it: the old picture is
  there. Press REPAINT and save. The new painting should come back within a
  few minutes even though batches are on, behind RE-EDITS again.
- KEEP it and save. Nothing new should appear on the Upload tab.
- Back on the title search the line should offer DOWNLOAD. The file should
  save under the listing's title. Swap it on FineArtAmerica yourself.
- Press REPLACED ON FAA. The line should disappear. If it does not, or the
  message says no files were removed, tell me.

## 125. ONE UPLOAD RUN A DAY — v308

- Pipeline → Overview, UPLOAD ACCOUNTS: the account should show a green
  RUN OPEN TILL hh:mm pill today (the window opened when the new version
  first asked). Between that time and 03:00 it should read NEXT RUN 03:00.
- Tomorrow morning, look after 04:00: the uploads should have gone out in
  one stretch from about 03:00, not spread through the day.
- Approve something in the afternoon: it should wait in the queue until the
  next 03:00 run.
- Settings → Upload: the four new boxes should be there, "Upload once a day"
  ticked, 03:00, 6 hours, 60 minutes.

## 126. RENAME A TITLE, MIDDLE-CLICK ZOOM, NEW REVIEW ORDER — v309

- Worker Images → open a picture: a ✎ sits beside the name. Press it, type
  "New River Gorge National Park", press Enter. The name should change in
  the zoom and on the grid behind it.
- Middle-click the picture: zoom switches on but the picture stays the same
  size (v310). The wheel then zooms in and out at the mouse; holding the left button drags it; Esc or another middle-click
  ends it. The page behind should not scroll.
- Approve Artwork: the order is STEP 1 | worker photo | STEP 2. Clicking a
  picture opens nothing; middle-click zooms it. Pressing KEEP while zoomed
  keeps the zoom.

## 127. ENDLESS SIGN-IN, QUICK NOTES ONCE — v310

- Stay signed in: you should not see the sign-in page again on this
  computer or in the browser pane, as long as you use the site.
- In the Worker Images zoom, double-click GENERIC: the comment box should
  read "GENERIC" once.

## 128. QUOTE POSTERS: APPROVE PAGE AND UPLOADS — v313

- All Projects → Quote Posters → Approve Artwork: the line "Renderer: …" says what the renderer is doing.
  REVIEW EVERYTHING WAITING shows one poster per quote, White and Black taking turns down the page.
- Posters per page (2 to 10) changes the page size. 9 keeps the page; 7 picks RE-RENDER (yellow), U picks
  DROP (red), then click posters. SAVE & RELEASE says how many pages are not kept yet.
- Approving a quote approves BOTH colours; RE-RENDER sends both back to the renderer (about 2 minutes later
  the new version is back on this page).
- Settings (Quote Posters): "Quotes: start uploading at" (default 5; 1 = off).
- After the node copy and the quote account: the first real upload puts the text picture on every product.

## 129. TWO PROJECTS KEPT APART, SIDEBAR STATUS — v315

- Open Travel Locations in one Chrome tab and Quote Posters in another. Click Approve Artwork and Pipeline in
  each tab: each tab stays in its own project. The tab's title ends with the project's name.
- Quote Posters: no Stats, Usage or Peek in the menu; Pipeline shows the renderer, review, upload and accounts.
- Bottom of the sidebar, LIVE STATUS: the Windows machine and what it does per project (TR / QU tags), the
  renderer "N of 9,752", one card per project. Red alarms show first.
- Pipeline: the "Uploads — last 30 days" bars no longer grow from zero every few seconds.
- Settings (Quote Posters): storage says it uses Travel Locations's Storage Box; "Quotes: brand name";
  "Quotes per review batch" (also on Approve Artwork's start screen).
- Title List (Quote Posters): "200 of 9,752 rendered", no day count.

## 130. PER-PROJECT UPLOAD RUN, PER-ACCOUNT DATES AND CHECKS — v318, v319

- Settings (Quote Posters) → Upload: run starts 10:00, stays open 12 hours, "Fixed hours" ticked. Travel: 03:00, 6, not ticked.
- Earnings → MY SALES START ON: one date per account (Inner Eye Press 2026-12-08, Illusination 2026-09-01).
- Listing Check: pick "Inner Eye Press" (or All accounts) next to CHECK; the result line starts with the account's name.

## 131. APPROVE PAGE: F FLIPS COLOURS, MIDDLE-CLICK ZOOMS — v323

- Open a review batch. Press **F**: every poster on the page changes to its other colour at once, with no loading, and the captions say "Black" / "White". Press F again: back.
- Press **9** (keep page) and look at the next page: it opens in its normal colours and appears at once.
- **Middle-click** a poster: it opens large. The wheel zooms at the mouse; hold the left button and drag to move. **F** flips the colour and keeps the zoom. **Esc**, the middle button or a click beside the poster closes it.
- If the screen reloads, or a press of 9 while the box is open keeps the page behind it, that is a fault.

## 132. APPROVE PAGE: DISLIKES ON A RE-RENDER — v326

Clicked live by Claude on 2026-12-09, without saving: the box opens on a new mark, it lists 8 parts that match the poster, a tick reaches both colours, MORE and LESS work, Esc, Enter and DONE all close it, DISLIKES (1) reopens it with the tick kept, and unmarking clears it. No console errors and no save was sent. **What is left for the owner:** the SAVE step, and the two after it (the new version and the no-look-left case).

- In RE-RENDER mode, click a poster. A box opens beside it (since v327; on the side with room): "What don't you like?", listing what this poster is made of in plain words (for example "Key word: Highlighted or enlarged key word").
- Tick what you dislike and press DONE (or Esc / Enter). The card's button now says DISLIKES (1). It reopens the box.
- MORE lists everything else the engine can avoid. Ticking nothing is fine: it is a normal re-render.
- SAVE. When the new version arrives, it has none of the ticked things. Re-render it again: the box shows the old ticks already ticked under "Already avoided on this quote".
- If the engine finds no look left, the start screen says so in red, the old poster is back on the approve page, and that re-render's ticks are taken off.

## 133. QUOTE POSTERS: SPACING AND "MORE QUOTES TO APPROVE" — v334, node 1.40.0

- Copy the node first (not while it is uploading). The Nodes tab then says 1.40.0.
- After the next run, open the shop page: White and Black take turns, and a quote's two colours have at least 20 posters between them. Posters that were already up before do not move.
- Quotes Pipeline page, ON THE SITE: "More quotes to approve before 10:00 tomorrow, to fill the day". Approve some quotes and press REFRESH: the number goes down.
- If UPLOADS says "waiting for more approved quotes", posters are waiting only for the spacing. Approving more quotes lets them go.

## 134. QUOTE POSTERS: THE ROUND TOWEL'S SIZE — v335, node 1.41.0

Needs the node copied. In the next run, To Kill a Mockingbird #W and #B go up
and leave Needs Attention. If #B used its third try on the old node first, press
RETRY on it once.

## 135. QUOTE POSTERS: NO HIGHLIGHTED KEY WORD — v336
- Approve Artwork: new quote posters have no word set apart (no big word, script word, colour word or bolder line).
- About 1,940 waiting quotes that had a highlight show as re-rendering and come back plain, most popular first,
  about 25 an hour, before any new quote. Your own RE-RENDER marks still go first.
- Posters already on the shop are not touched.
- Approve Artwork start screen (v338): the renderer line reads, for example, "re-rendering, no highlight · 2,173 of 9,752
  quotes rendered so far". The 2,173 does not move while quotes are re-rendered.

## 136. QUOTE POSTERS: NO PLUM, NO GREEN — v339
- Approve Artwork: no poster prints anything in plum (pink on black) or green. About 309 quotes that did show as
  re-rendering and come back in another colour, most popular first, before any new quote.
- Teal (a blue-green) is still used.

**137. No light red, no George font on new quotes (v340)**
- Approve page: no black quote poster has pale red (salmon) text, and no poster has the old script font.
- (Replaced by 138: signatures and red are back with the new engine.)

## 138. QUOTE POSTERS: NEW SIGNATURES — v341
- Approve Artwork: some posters carry the author's name as a bold signature, clear of the text around it. No poster has
  the old script font, in the quote or the name.
- Red on black is rust, and only on large type; small type is cream.
- About 440 parked quotes show as re-rendering ("new signature") and come back, most popular first.
- RE-RENDER menu: lists the four signature faces; the old script parts, plum and green are gone from it.

## 139. QUOTE POSTERS: FIRST LINE IN THE SAME FONT — v343
- Approve Artwork: no long quote has its first line in a different font from the rest. A big first letter is still used.
- 27 quotes show as re-rendering ("first line in the same font") and come back.

## 140. QUOTE POSTERS: NO COLOUR NAMED THAT IS NOT THERE — v344
- New quote listings on the shop: if the description says "the author's name in plum" (or gold, navy blue ...), the name
  is in that colour. 37 listings from before keep the old text.

## 141. QUOTE POSTERS: A REMOVED LOOK NEVER COMES BACK TO THE APPROVE PAGE — v345
- Tolkien "Roads Go Ever On" and Sarah J. Maas "Thorns and All" are gone from the approve page and listed as dropped.
  No poster with a highlighted phrase, plum, green, light red, the old script or a first line in another font shows up.

## 142. THE TEACHING ROUND AND THE EXAMPLES PAGE — v346
- Open **Examples** (left menu, under Finding Pictures) and press **START**. The count says 0 / 300.
- Worker Images, zoom: press **FINE**, type a note if you want one, then **KEEP**. The count goes up by one, and the
  picture is on Examples with a green tick and your note. If you press only KEEP, the count goes up and nothing is added
  to the page.
- Replace a picture (PASTE PICTURE or USE MY OWN PICTURE). It asks why; press a reason or type one. Examples shows the
  worker's picture beside yours, with the reason.
- Look at Examples on the PC and on the phone. Press a picture to see it full screen.
- When it looks right, press **SHOW THE WORKER FOR 7 DAYS**. Until then the worker has no Examples link at all.
- Phone: the top bar fits the screen again. The "Pay servers" label made every page too wide.

## 143. WHAT SELLS ON FINEARTAMERICA — v349
- Marketplace menu, **What sells**. It says "Saving since 26 Dec 2026" and lists each day with "6 of 6" saves.
- Press SEE THE SALES on a day: the sales show as pictures with title, product, town and time.
- "Pictures still to come" goes down to nothing within a few hours of each save. If it never does, tell me.

## NOT ON THIS LIST, ON PURPOSE

**Re-importing the catalogue.** No longer needed at all — corrected
2026-09-17, when this note had gone stale. The database and
`IMPORT_titles.csv` now both hold exactly 83,882 places and are kept in
step directly: the Israel-area cut (369), the low-view and memorial cut
(3,743) and the 146 famous additions were each applied to the DATABASE by a
guarded script and to the CSV in the same sitting. Re-importing would
renumber everything and is the one move that must never happen.
