/* Approve Artwork — the admin's quality gate on AI output.
 *
 * DESIGN NOTES
 *
 * APPROVAL IS THE DEFAULT. Roughly 10 images in 500 come out badly, so the
 * screen is built around finding those ten — you skim, mark the exceptions,
 * and everything you did not touch is released. An earlier version made you
 * approve each title explicitly, which is 490 confirmations of "yes, fine".
 *
 * Decisions are held in memory and committed in ONE request at the end.
 * A round trip per keypress would make arrow-keying feel broken, and holding
 * them locally means you can go back three titles and change your mind — which
 * you will, once you've seen what "good" looks like across a batch.
 *
 * ══════════════════════════════════════════════════════════════════════════
 * A DECISION BELONGS TO THE POSTER, NOT TO ONE GENERATION OF IT
 * ══════════════════════════════════════════════════════════════════════════
 * Reworked 2026-09-09 at the owner's request. A rerun no longer replaces the
 * picture — every generation is kept, with its own file, and this screen lets
 * you flip between them and settle on whichever one is best. So "keep",
 * "rerun" and "unusable" are recorded against the POSTER, and the chosen
 * version travels with the decision. Keying them on the generation instead
 * would mean marking v3 and then switching to v2 silently kept the mark on a
 * picture you had stopped looking at.
 *
 * ══════════════════════════════════════════════════════════════════════════
 * EVERYTHING HAS A KEY
 * ══════════════════════════════════════════════════════════════════════════
 * The owner called the old screen unintuitive: the colour could only be
 * judged in the zoom view, and RERUN was mouse-only. So every decision has
 * a single key. The full-screen compare view was removed in v309 (owner:
 * "i dont use it"); any picture on the card zooms in place with the middle
 * button instead (image_zoom.js).
 *
 * Previews are 1200px, not the 4000px print files. Two of the latter per
 * screen is ~6 MB; nobody arrow-keys through 250 of those.
 */
(function () {
  'use strict';

  const API = '/admin/pipeline/api';
  const $ = (s) => document.querySelector(s);

  const picker  = $('[data-review-picker]');
  const stage   = $('[data-review-stage]');
  if (!picker || !stage) return;

  const datesBody = $('[data-review-dates]');
  const summary   = $('[data-review-summary]');
  const startEl   = $('[data-review-start]');
  const endEl     = $('[data-review-end]');

  let titles   = [];        // the range being reviewed
  let index    = 0;
  let decisions = new Map(); // poster_id -> {action, reason}
  let chosen    = new Map(); // poster_id -> processed_id being looked at
  // poster_id -> the painting shown in the MIDDLE once step 2 exists, which
  // is also the painting REDO STEP 2 starts from. Unset = the painting
  // behind the step-2 picture on the right.
  let chosenPainting = new Map();
  let mode     = 'pending';
  let batchSize = 0;        // 0 = review all at once; N = load N at a time
  // Whether this project has STEP 2 (v266). On: RERUN repaints both steps
  // and is labelled REPAINT, and REDO STEP 2 flattens again without a new
  // painting — from the painting in the middle (see shownPainting), or the
  // painting on screen for a title that has no step-2 picture yet.
  let step2On = false;
  // SKY GRADIENT (v288): pictures whose next REDO STEP 2 is sent the sky
  // gradient prompt. Ticked before or after pressing REDO STEP 2; once the
  // mark exists the choice rides on it ({action: 'step2', sky: true}), so it
  // is saved with the other marks and survives a reload. Off by default.
  let skyWanted = new Set();

  // ══════════════════════════════════════════════════════════════════════
  //  QUOTE POSTERS (2026-12-07, quote_engine/DECISIONS.md "Review")
  // ══════════════════════════════════════════════════════════════════════
  // The template draws [data-quotes-grid-wrap] only for a project whose
  // pictures arrive finished (the quote renderer). Then this same screen —
  // the same doors, batches, saved marks, chunked SAVE & RELEASE and resume
  // memory — shows PAGES of quotes instead of one title at a time:
  //   * one colour per quote, alternating White / Black down the batch,
  //     so both colours get looked at;
  //   * the KEEP key (9) keeps the whole page and moves on;
  //   * tick modes RE-RENDER (7, yellow) and DROP (U, red): pick a mode,
  //     then click posters;
  //   * a mark covers BOTH colours (the server widens it, app/quotes.py).
  const quotesWrap = $('[data-quotes-grid-wrap]');
  const quotesMode = !!quotesWrap;
  let tickMode = 'rerun';
  // F: this page shows the OTHER colour of every quote (owner, 2026-12-08).
  // A look only: marks and what SAVE sends never read it (see commit).
  // Back to normal on every page change and every new batch.
  let flipped = false;
  const PER_PAGE_KEY = 'pd_review_quotes_per_page_v1';
  function readPerPage() {
    try {
      const v = Number(localStorage.getItem(PER_PAGE_KEY) || 6);
      return v >= 2 && v <= 10 ? v : 6;
    } catch (e) { return 6; }
  }
  let perPage = readPerPage();

  const esc = (v) => String(v == null ? '' : v)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');

  // ── Picker ───────────────────────────────────────────────────────────────

  async function loadDates() {
    try {
      const r = await fetch(`${API}/review/dates`);
      const d = await r.json();
      const rows = d.dates || [];
      // The reruns door is not drawn for quote posters (RE-RENDER asks the
      // renderer instead), so its count may be absent.
      const rerunEl = $('[data-rerun-count]');
      if (rerunEl) rerunEl.textContent = d.reruns || 0;
      if (quotesMode) showQuotesRunner(d.quotes || {});
      // Pictures LEFT FOR PHOTOSHOP wait in their own door, outside the
      // counts above, so the number on that button is the only place
      // they show (v238).
      const heldEl = $('[data-held-count]');
      if (heldEl) heldEl.textContent = d.held || 0;
      const reEl = $('[data-reedit-count]');
      if (reEl) reEl.textContent = d.reedits || 0;
      const totalImgs = (d.dates || []).reduce((n, r2) => n + (r2.images || 0), 0);
      batchSize = Number(d.batch_size || 0);
      // The quotes start screen's own batch-size box (2026-12-08).
      const bsEl = $('[data-review-batch-size]');
      if (bsEl && document.activeElement !== bsEl) bsEl.value = batchSize;
      // Relabel the big button to say what pressing it will actually load.
      // (This REPLACES the button's contents, so the template's count span
      // only exists for the instant before this first runs — do not also
      // write to it, that was a second copy of the same label.)
      // With batching on it reads "REVIEW NEXT 20 · 137 waiting"; with it off
      // it stays "REVIEW EVERYTHING WAITING (137)".
      const allBtn = $('[data-action="review-all"]');
      if (allBtn) {
        // A batch opened and not yet saved reopens as it was (v291), so
        // the button says so rather than promising a fresh "next N".
        const open = batchSize > 0 ? readBatch().length : 0;
        if (open) {
          allBtn.innerHTML = `CONTINUE&nbsp;THIS&nbsp;BATCH&nbsp;(${open})` +
            ` <span class="mono">· ${totalImgs} waiting</span>`;
        } else if (batchSize > 0 && totalImgs > batchSize) {
          allBtn.innerHTML = `REVIEW&nbsp;NEXT&nbsp;${Math.min(batchSize, totalImgs)}` +
            ` <span class="mono">· ${totalImgs} waiting</span>`;
        } else {
          allBtn.innerHTML = `REVIEW&nbsp;EVERYTHING&nbsp;WAITING <span class="mono">(${totalImgs})</span>`;
        }
      }

      if (!rows.length) {
        datesBody.innerHTML =
          '<tr><td colspan="4" class="muted">Nothing is waiting for review.</td></tr>';
        summary.textContent = '';
        return;
      }
      const totalTitles = rows.reduce((a, r2) => a + r2.titles, 0);
      const totalImages = rows.reduce((a, r2) => a + r2.images, 0);
      summary.textContent = `${totalTitles} titles · ${totalImages} images`;

      datesBody.innerHTML = rows.map((r2) => `
        <tr>
          <td class="mono">${esc(r2.date)}</td>
          <td class="mono">${r2.titles}</td>
          <td class="mono">${r2.images}</td>
          <td><button class="btn btn-ghost btn-tiny"
                      data-action="review-day" data-date="${esc(r2.date)}">REVIEW</button></td>
        </tr>`).join('');

      // Default the range to everything waiting — the common case is "clear
      // the backlog", and narrowing is easier than widening.
      if (!startEl.value) startEl.value = rows[rows.length - 1].date;
      if (!endEl.value)   endEl.value   = rows[0].date;
    } catch (e) {
      datesBody.innerHTML = `<tr><td colspan="4" class="error">Could not load: ${esc(e.message)}</td></tr>`;
    }
  }

  async function openRange(start, end, status, opts) {
    mode = status || 'pending';
    const qs = new URLSearchParams({ status: mode });
    if (start) qs.set('start', start);
    if (end)   qs.set('end', end);
    // The remembered queue order rides on every door.
    qs.set('sort', currentSort());
    const batchDoor = mode === 'pending' && !start && !end;
    if (batchDoor && readBatch().length) qs.set('batch', readBatch().join(','));

    const r = await fetch(`${API}/review/queue?${qs}`);
    const d = await r.json();
    titles = d.titles || [];
    flipped = false;
    if (batchDoor) writeBatch(d.batch_title_ids || []);
    // The dashboard's colour, so RESET goes back to what the
    // project is set to rather than to a number hardcoded here.
    defaultBackground = d.default_background || '#000000';
    // From the settings, not written in here, so changing which key throws
    // the mark left is a box on a screen rather than a deploy.
    if (d.sig_keys) {
      sigKeys.left = d.sig_keys.left || ',';
      sigKeys.right = d.sig_keys.right || '.';
    }
    if (d.review_keys) {
      reviewKeys.rerun = d.review_keys.rerun || '7';
      reviewKeys.photoshop = d.review_keys.photoshop || '8';
      reviewKeys.keep = d.review_keys.keep || '9';
      reviewKeys.step2 = d.review_keys.step2 || '3';
    }
    step2On = !!d.step2;
    refreshKeyLabels();
    colors.clear();
    // Decisions come back from the last sitting rather than being wiped.
    // Pruned to the range just loaded, so the store cannot grow for ever
    // with posters that were released weeks ago.
    const kept = loadDecisions();
    const inRange = new Set();
    titles.forEach((t) => t.images.forEach((img) => inRange.add(img.poster_id)));
    decisions = new Map();
    kept.forEach((d, posterId) => {
      if (!inRange.has(posterId)) return;
      decisions.set(posterId, d);
    });
    saveDecisions();
    chosen = new Map();
    chosenPainting = new Map();
    restoreChosen();
    if (!titles.length) {
      // The quiet path is the auto-resume at page load: an empty door
      // there just leaves the picker showing, with nothing to dismiss.
      if (!(opts && opts.quiet)) alert('Nothing to review in that range.');
      return false;
    }

    // Which door this review came through, for the resume memory.
    lastDoor = { start: start || '', end: end || '', status: mode };

    // Come back in where you left, if that design is in what just loaded.
    index = lastSeenIndex();
    showPicker(false);
    if (index > 0) {
      toast(`Picking up where you left off — design ${index + 1} of `
            + `${titles.length}. Type a number in the top-right counter `
            + `to jump anywhere.`);
    }
    // Say plainly whether this is a batch and how much is still behind it,
    // so releasing feels like clearing a slice, not the whole pile.
    const waiting = Number(d.total_waiting || titles.length);
    if (mode === 'rerun') {
      $('[data-review-range]').textContent = 'reruns';
    } else if (mode === 'held') {
      $('[data-review-range]').textContent =
        'left for Photoshop — only what you KEEP (9) is released';
    } else if (mode === 'reedit') {
      $('[data-review-range]').textContent =
        `re-edits of live ${PD.nouns} — KEEP uploads nothing; download it on the title search`;
    } else if (start || end) {
      $('[data-review-range]').textContent = `${start || 'start'} → ${end || 'today'}`;
    } else if (Number(d.batch_size) > 0 && waiting > titles.length) {
      $('[data-review-range]').textContent =
        `batch of ${titles.length} · ${waiting - titles.length} more waiting after this`;
    } else {
      $('[data-review-range]').textContent = 'everything waiting';
    }
    render();
    return true;
  }

  // The picker is "choose what to review"; the stage is "review it". One
  // function flips both, so no way of opening or closing the stage can
  // leave the two showing at once.
  function showPicker(show) {
    picker.hidden = !show;
    stage.hidden = show;
  }

  // ── The reviewer ─────────────────────────────────────────────────────────

  function current() { return titles[index]; }

  // WHICH GENERATION IS ON SCREEN for a poster. Defaults to the NEWEST.
  // Everything else on the screen — the colour, the decision, the zoom —
  // reads through here, so there is one answer to "what am I looking at"
  // rather than one per widget.
  //
  // The default was list[0] until v193 — and the versions list arrives
  // OLDEST first, so every poster with a rerun opened on v1 while the
  // comment here claimed it showed the newest (owner's find, 2026-09-11:
  // "they all start at v1"). The queue's own pick (img.processed_id, the
  // is_current row) is the honest default; the last list entry is the
  // fallback for an image payload without one.
  function shownVersion(img) {
    const pid = chosen.get(img.poster_id);
    const list = deciderVersions(img);
    return list.find((v) => v.processed_id === pid)
        || list.find((v) => v.processed_id === img.processed_id)
        || list[list.length - 1];
  }

  function versionsOf(img) {
    return (img.versions && img.versions.length) ? img.versions : [img];
  }

  // STEP 2 SPLITS THE VERSIONS IN TWO (owner, 2026-10-29). Once a picture
  // has a step-2 version, the right-hand picture — the one KEEP releases —
  // is always a step-2 one, and the paintings get their own bar under the
  // middle picture. A painting never goes live while step 2 is on, so the
  // decided picture cannot be one.
  function step2Versions(img) {
    return versionsOf(img).filter((v) => v.stage === 2);
  }
  function paintingVersions(img) {
    return versionsOf(img).filter((v) => v.stage !== 2);
  }
  function hasStep2(img) {
    return step2Versions(img).length > 0;
  }
  // The versions the right-hand picture, the 1-9 keys and V choose from.
  function deciderVersions(img) {
    return hasStep2(img) ? step2Versions(img) : versionsOf(img);
  }

  // The painting in the MIDDLE: the one picked in its bar, else the one
  // behind the step-2 picture on the right. Shown so photo → painting →
  // step 2 read left to right. Null without step 2, or when its file is gone.
  function shownPainting(img) {
    if (!hasStep2(img)) return null;
    const list = paintingVersions(img);
    const pid = chosenPainting.get(img.poster_id);
    return list.find((p) => p.processed_id === pid)
        || list.find((p) => p.processed_id === shownVersion(img).step2_from)
        || null;
  }

  // The human word for where the worker found the photograph. Empty in,
  // empty out — an old save with no record must show nothing, not a guess.
  function sourceWord(src) {
    return { brave: 'found on Brave', google: 'found on Google',
             pasted: 'pasted link', uploaded: 'uploaded file' }[src] || '';
  }

  // ══════════════════════════════════════════════════════════════════════
  //  KEEPING WHAT YOU DID — asked for on 2026-09-09
  // ══════════════════════════════════════════════════════════════════════
  //
  // Every tweak used to live only in this file's memory until SAVE & RELEASE.
  // Closing the tab, following a link, or a reload threw away everything
  // adjusted since. The owner will be doing hundreds of images in a sitting,
  // so one mis-click costing an afternoon of nudging is not acceptable.
  //
  // TWO KINDS OF THING, KEPT IN TWO PLACES, AND THE SPLIT IS DELIBERATE:
  //
  //   · A TWEAK — the colour, and where the signature sits — belongs to the
  //     POSTER. It goes to the server, onto the row, where it survives a
  //     different browser and a different day. The row already has columns
  //     for exactly this.
  //   · A DECISION — keep, rerun, unusable — is unsent INTENT. Storing it on
  //     the server would invent a "decided but not released" state that the
  //     greenlight query, the funnel counts and the worker machine all know
  //     nothing about. It stays in this browser instead.
  //
  // The tweak save is DEBOUNCED, because dragging a slider fires on every
  // pixel and each one would otherwise be a request.

  const REMEMBER_AFTER_MS = 400;
  const rememberTimers = new Map();

  function rememberSoon(pid) {
    clearTimeout(rememberTimers.get(pid));
    rememberTimers.set(pid, setTimeout(() => rememberNow(pid), REMEMBER_AFTER_MS));
  }

  async function rememberNow(pid) {
    rememberTimers.delete(pid);
    const t = current();
    if (!t) return;
    let v = null;
    t.images.forEach((img) => versionsOf(img).forEach((cand) => {
      if (cand.processed_id === pid) v = cand;
    }));
    if (!v) return;
    const body = { processed_id: pid };
    if (v.signature) body.signature = sigFor(v);
    if (colors.has(pid)) body.background_color = colors.get(pid);
    try {
      const r = await fetch(API + '/review/remember', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      // SAY SO WHEN IT FAILS. A silent autosave that has stopped working
      // looks exactly like one that is working, and he would only find out
      // by losing an afternoon of tweaks.
      if (!r.ok) {
        toast('Could not save that adjustment — it will be lost if you '
              + 'leave this page. ' + (await r.text()).slice(0, 120), 'error');
      }
    } catch (err) {
      toast('Could not save that adjustment: ' + err.message, 'error');
    }
  }

  // The decisions, kept in this browser so a stray click cannot wipe an
  // afternoon. Written on every change and read back when the screen loads.
  const DECISIONS_KEY = 'pd_review_decisions_v1';

  function saveDecisions() {
    try {
      const flat = [];
      decisions.forEach((d, posterId) => flat.push([posterId, d]));
      localStorage.setItem(DECISIONS_KEY, JSON.stringify(flat));
    } catch (e) { /* a full or blocked store must never break the screen */ }
  }

  function loadDecisions() {
    try {
      const flat = JSON.parse(localStorage.getItem(DECISIONS_KEY) || '[]');
      const out = new Map();
      flat.forEach(([posterId, d]) => out.set(posterId, d));
      return out;
    } catch (e) { return new Map(); }
  }

  // WHERE HE LEFT OFF — the title's ID, never its position number. The list
  // shifts as work is released, so "design 23" names a different poster
  // tomorrow while the id still names the same one. If the remembered title
  // is not in the loaded list (already released, or outside this batch),
  // the screen starts at the beginning — the memory can only return you
  // somewhere real, never trap you somewhere stale. That is what separates
  // this from the removed "reopen the last Pipeline section" memory: this
  // is only ever written by a design the owner was actually looking at.
  const LAST_SEEN_KEY = 'pd_review_last_title_v1';

  // Which DOOR the current review came through — everything waiting, a
  // date range, or the reruns. Remembered so an interrupted session can
  // walk back in through the same one.
  let lastDoor = null;

  function rememberSeen(t) {
    try {
      localStorage.setItem(LAST_SEEN_KEY, JSON.stringify({
        id: Number(t.title_id) || 0,
        door: lastDoor,
      }));
    } catch (e) { /* a blocked store must never break the screen */ }
  }

  function readSeen() {
    try {
      const raw = localStorage.getItem(LAST_SEEN_KEY) || '';
      if (!raw) return null;
      const v = JSON.parse(raw);
      // v193 stored a bare title id; read it as one with no door memory.
      if (typeof v === 'number') return { id: v, door: null };
      return (v && v.id) ? v : null;
    } catch (e) { return null; }
  }

  function lastSeenIndex() {
    const seen = readSeen();
    if (!seen || !seen.id) return 0;
    const at = titles.findIndex((t) => Number(t.title_id) === seen.id);
    return at >= 0 ? at : 0;
  }

  // The queue order the admin chose — oldest saved, freshest painted, or
  // by sheet number. His explicit pick, so it is remembered like the
  // decisions are; an unknown stored word falls back to the default.
  const SORT_KEY = 'pd_review_sort_v1';

  function currentSort() {
    try {
      const v = localStorage.getItem(SORT_KEY) || 'saved';
      return ['saved', 'modified', 'number'].includes(v) ? v : 'saved';
    } catch (e) { return 'saved'; }
  }

  // WHICH GENERATION HE CHOSE, kept like the decisions so leaving does not
  // forget it. Each entry also records the highest attempt number that was
  // on screen when the choice was made — because a generation that arrives
  // AFTER the choice outranks it. A remembered "show me v1" must never hide
  // the fresh v3 he explicitly asked to be painted; that would defeat the
  // rerun it belongs to.
  const CHOSEN_KEY = 'pd_review_chosen_v1';

  function topAttempt(img) {
    return Math.max(...versionsOf(img).map((v) => v.attempt || 1));
  }

  function saveChosen() {
    try {
      const flat = [];
      titles.forEach((t) => t.images.forEach((img) => {
        const pid = chosen.get(img.poster_id);
        const painting = chosenPainting.get(img.poster_id);
        if (pid || painting) {
          flat.push([img.poster_id, { pid, painting, top: topAttempt(img) }]);
        }
      }));
      localStorage.setItem(CHOSEN_KEY, JSON.stringify(flat));
    } catch (e) { /* a blocked store must never break the screen */ }
  }

  function restoreChosen() {
    let kept = new Map();
    try {
      JSON.parse(localStorage.getItem(CHOSEN_KEY) || '[]')
        .forEach(([posterId, c]) => kept.set(posterId, c));
    } catch (e) { kept = new Map(); }
    titles.forEach((t) => t.images.forEach((img) => {
      const c = kept.get(img.poster_id);
      if (!c) return;
      // Something newer than he ever saw has arrived: the memory loses.
      if (topAttempt(img) > (c.top || 0)) return;
      if (versionsOf(img).some((v) => v.processed_id === c.pid)) {
        chosen.set(img.poster_id, c.pid);
      }
      if (paintingVersions(img).some((v) => v.processed_id === c.painting)) {
        chosenPainting.set(img.poster_id, c.painting);
      }
    }));
  }

  // THE RECORD OF A SAVE CUT SHORT. Written while SAVE AND RELEASE runs,
  // wiped the moment one finishes — so it only ever survives an interrupted
  // save, and the banner it feeds can never nag about a resolved one. Lives
  // in this browser because the server never learned about the unsent
  // decisions: from its side the leftovers are simply still waiting.
  const CUT_KEY = 'pd_review_cut_v1';

  function writeCut(sent, total) {
    try { localStorage.setItem(CUT_KEY, JSON.stringify({ sent, total })); }
    catch (e) { /* never break the save over a blocked store */ }
  }

  function clearCut() {
    try { localStorage.removeItem(CUT_KEY); } catch (e) { /* as above */ }
  }

  // The titles of the batch open in the "everything waiting" door (v291).
  // Sent with every reload of that door, so a repaint that comes back
  // mid-batch waits for the NEXT batch instead of taking a place in this
  // one (owner, 2026-11-01). Forgotten only by a save from that door —
  // CLOSE keeps it, because the batch is still not saved.
  const BATCH_KEY = 'pd_review_batch_v1';

  function readBatch() {
    try {
      const v = JSON.parse(localStorage.getItem(BATCH_KEY) || '[]');
      return Array.isArray(v) ? v.filter((x) => Number(x) > 0) : [];
    } catch (e) { return []; }
  }

  function writeBatch(ids) {
    try {
      if (ids && ids.length) localStorage.setItem(BATCH_KEY, JSON.stringify(ids));
      else localStorage.removeItem(BATCH_KEY);
    } catch (e) { /* a blocked store must never break the screen */ }
  }

  function showCutNoteIfAny() {
    const box = $('[data-review-cutnote]');
    if (!box) return;
    let cut = null;
    try { cut = JSON.parse(localStorage.getItem(CUT_KEY) || 'null'); }
    catch (e) { cut = null; }
    if (!cut || !cut.total) { box.hidden = true; return; }
    box.innerHTML =
      `Your last SAVE AND RELEASE was cut short — <b>${cut.sent} of `
      + `${cut.total}</b> images were saved and released before it stopped. `
      + `The rest are simply still waiting below, with your marks kept. `
      + `Open the review and press SAVE AND RELEASE to finish. `
      + `<button class="btn btn-ghost btn-tiny" data-action="cutnote-dismiss">GOT IT</button>`;
    box.hidden = false;
    box.querySelector('[data-action="cutnote-dismiss"]')
       .addEventListener('click', () => { clearCut(); box.hidden = true; });
  }

  // ══════════════════════════════════════════════════════════════════════
  //  THE SIGNATURE
  // ══════════════════════════════════════════════════════════════════════
  //
  // Held in memory like the colour, and for the same reason: dragging it
  // must cost no requests, and you must be able to change your mind about a
  // poster three titles back. Nothing is sent until SAVE.
  //
  // THE PREVIEW IS THE REAL ARITHMETIC, not a picture of it. The mark is an
  // ordinary <img> positioned by percentage over the poster, at the same
  // opacity and the same colour the server will use — so what you drag is
  // what gets painted. Drawing it any other way would be a second copy of
  // the placement rule, and the two would drift.
  const sigs = new Map();          // processed_id -> {x_pct, w_pct, opacity, dark}

  function sigFor(v) {
    if (!v.signature) return null;
    return sigs.get(v.processed_id) || {
      x_pct: v.signature.x_pct,
      y_pct: v.signature.y_pct,
      w_pct: v.signature.w_pct,
      opacity: v.signature.opacity,
      dark: !!v.signature.dark,
    };
  }

  // How tall the mark is, as a percentage of the poster's WIDTH. Read off the
  // loaded mark rather than assumed, because it depends on the file the owner
  // uploaded. Needed to clamp the vertical slider: the mark's TOP must stay
  // inside the margin too, and the top is the bottom plus this.
  function markHeightPct(pid, wPct) {
    const el = document.querySelector(`[data-sig-mark][data-pid="${pid}"]`);
    if (!el || !el.naturalWidth) return 0;
    return wPct * (el.naturalHeight / el.naturalWidth);
  }

  function setSig(pid, patch) {
    const t = current();
    if (!t) return;
    let v = null;
    t.images.forEach((img) => versionsOf(img).forEach((cand) => {
      if (cand.processed_id === pid) v = cand;
    }));
    if (!v || !v.signature) return;
    const now = Object.assign({}, sigFor(v), patch);
    // The margin is a promise, not a suggestion — the same clamp the server
    // applies, so the preview can never show a position the file will not
    // have. Written once here and once there is unavoidable (one is
    // JavaScript and one is Python); keeping the numbers identical is what
    // the shared `margin_pct` is for.
    const m = v.signature.margin_pct;
    now.w_pct = Math.max(2, Math.min(60, now.w_pct));
    const half = now.w_pct / 2;
    now.x_pct = Math.max(m + half, Math.min(100 - m - half, now.x_pct));
    now.opacity = Math.max(0, Math.min(100, now.opacity));

    // THE VERTICAL LIMIT NEEDS THE POSTER'S SHAPE, which the mark alone does
    // not know. `y_pct` is a gap in percent-of-WIDTH, so the tallest it can
    // be is the poster's height in those same units, less the margin and the
    // mark's own height. On a 4000x6000 poster the height is 150% of the
    // width, which is why this cannot be a plain 100.
    const shape = posterShape(pid);       // height ÷ width, or 0 if unknown
    const hPct = markHeightPct(pid, now.w_pct);
    const ceiling = shape ? (shape * 100) - m - hPct : 100;
    now.y_pct = Math.max(m, Math.min(Math.max(m, ceiling), now.y_pct));

    sigs.set(pid, now);
    paintSig(pid);
    rememberSoon(pid);
  }

  // The poster's height divided by its width, from the picture on screen.
  // Read from the loaded image rather than from the stored width and height,
  // for the same reason the signature layer is measured rather than assumed:
  // the picture is the thing the server measures too.
  function posterShape(pid) {
    const el = document.querySelector(`[data-poster-img][data-pid="${pid}"]`);
    if (!el || !el.naturalWidth) return 0;
    return el.naturalHeight / el.naturalWidth;
  }

  // FULLY LEFT and FULLY RIGHT. Asked for on 2026-09-09: nearly every poster
  // wants the mark hard against one side or the other, and neither is worth
  // aiming a slider at.
  //
  // These pass 0 and 100 and let the clamp above decide where that lands.
  // Working out the limit here as well would be a second copy of the margin
  // rule, and the two would drift the first time the margin changed.
  function throwSignature(pid, side) {
    setSig(pid, { x_pct: side === 'left' ? 0 : 100 });
  }

  // ── THE BOX A PERCENTAGE IS MEASURED AGAINST ────────────────────────────
  //
  // The server places the mark against the PICTURE — `W, H = img.size` in
  // app/signature.py. The preview used to place it against the PLATE, which
  // is wider than the picture on a card and taller than it in the zoom. So
  // the mark sat outside the artwork, and came out a different size in the
  // two views (owner, 2026-09-09).
  //
  // `.sig-layer` is pinned to the poster's rendered box so a percentage here
  // means what it means on the server. It is absolutely positioned, so it
  // adds nothing to layout and cannot feed back into the size it measures.
  function fitSigLayer(imgEl) {
    if (!imgEl) return;
    const plate = imgEl.closest('[data-canvas]');
    if (!plate) return;
    const layer = plate.querySelector('[data-sig-layer]');
    if (!layer) return;
    const pr = plate.getBoundingClientRect();
    const ir = imgEl.getBoundingClientRect();
    if (!ir.width || !ir.height) return;   // not laid out yet; a load or a
                                           // resize will call this again
    layer.style.left = (ir.left - pr.left) + 'px';
    layer.style.top = (ir.top - pr.top) + 'px';
    layer.style.width = ir.width + 'px';
    layer.style.height = ir.height + 'px';
    const pid = Number(imgEl.dataset.pid);
    if (pid) paintSig(pid);      // the bottom margin is in pixels of THIS box
  }

  // Every poster on screen, in both views. Called after a render, after the
  // overlay syncs, when a picture finishes loading, and on resize — a box
  // measured once is a box that is wrong the moment the window moves.
  function fitAllSigLayers() {
    document.querySelectorAll('[data-poster-img]').forEach((imgEl) => {
      if (imgEl.complete && imgEl.naturalWidth) fitSigLayer(imgEl);
      else imgEl.addEventListener('load', () => fitSigLayer(imgEl), { once: true });
    });
  }

  window.addEventListener('resize', fitAllSigLayers);

  // Repaint in place rather than re-render, so dragging stays smooth and
  // the poster image is not refetched on every mouse move.
  function paintSig(pid) {
    const t = current();
    if (!t) return;
    let v = null;
    t.images.forEach((img) => versionsOf(img).forEach((cand) => {
      if (cand.processed_id === pid) v = cand;
    }));
    if (!v || !v.signature) return;
    const s = sigFor(v);
    document.querySelectorAll(`[data-sig-mark][data-pid="${pid}"]`).forEach((el) => {
      el.style.width = s.w_pct + '%';
      el.style.left = s.x_pct + '%';
      // THE GAP UP FROM THE BOTTOM IS A PERCENTAGE OF THE *WIDTH*, because
      // that is what the server does: `gap = W * y_pct` and then
      // `top = H - gap - mark_height`, in app/signature.py. A CSS percentage
      // on `bottom` resolves against the container's HEIGHT instead, so on a
      // 4000x6000 poster the preview showed the mark 30 pixels up where the
      // file puts it at 20 — half again too far, and wrong by a different
      // amount for every shape of poster.
      const layer = el.closest('[data-sig-layer]');
      const w = layer ? layer.getBoundingClientRect().width : 0;
      el.style.bottom = w
        ? (w * s.y_pct / 100) + 'px'
        : s.y_pct + '%';                  // pre-layout; fitSigLayer redoes it
      el.style.opacity = String(s.opacity / 100);
      // The file is white strokes. `invert` is how the same file becomes the
      // black version, which is exactly what the server does by rebuilding
      // the colour from the file's transparency.
      el.style.filter = s.dark ? 'invert(1)' : 'none';
    });
    document.querySelectorAll(`[data-sig-x][data-pid="${pid}"]`).forEach(
      (el) => { el.value = String(Math.round(s.x_pct * 10) / 10); });
    document.querySelectorAll(`[data-sig-y][data-pid="${pid}"]`).forEach(
      (el) => { el.value = String(Math.round(s.y_pct * 10) / 10); });
    document.querySelectorAll(`[data-sig-w][data-pid="${pid}"]`).forEach(
      (el) => { el.value = String(Math.round(s.w_pct * 10) / 10); });
    document.querySelectorAll(`[data-sig-o][data-pid="${pid}"]`).forEach(
      (el) => { el.value = String(Math.round(s.opacity)); });
    document.querySelectorAll(`[data-sig-readout][data-pid="${pid}"]`).forEach(
      (el) => {
        el.textContent = `${Math.round(s.w_pct * 10) / 10}% wide · `
          + `${Math.round(s.opacity)}% solid · ${s.dark ? 'black' : 'white'}`;
      });
  }

  function flipSignature(pid) {
    const t = current();
    if (!t) return;
    let v = null;
    t.images.forEach((img) => versionsOf(img).forEach((cand) => {
      if (cand.processed_id === pid) v = cand;
    }));
    if (!v || !v.signature) return;
    setSig(pid, { dark: !sigFor(v).dark });
    render();                    // the button's own word has to change too
  }

  // Back to the project's defaults for THIS poster. Read from what the
  // server sent rather than from numbers repeated here, so changing the
  // default on the Settings page changes what RESET means.
  function resetSignature(pid) {
    const t = current();
    if (!t) return;
    let v = null;
    t.images.forEach((img) => versionsOf(img).forEach((cand) => {
      if (cand.processed_id === pid) v = cand;
    }));
    if (!v || !v.signature) return;
    sigs.delete(pid);
    render();
  }

  function sigMarkHtml(v) {
    if (!v.signature) return '';
    const s = sigFor(v);
    return `<img class="sig-mark" data-sig-mark data-pid="${v.processed_id}"
                 src="${esc(v.signature.url)}" alt="" draggable="false"
                 style="width:${s.w_pct}%;left:${s.x_pct}%;`
         + `bottom:${v.signature.margin_pct}%;opacity:${s.opacity / 100};`
         + `filter:${s.dark ? 'invert(1)' : 'none'}">`;
  }

  function sigBarHtml(v, where) {
    if (!v.signature) return '';
    const s = sigFor(v);
    return `
      <div class="review-sig" data-pid="${v.processed_id}" data-where="${where}">
        <span class="muted mono">signature</span>
        <button class="btn btn-ghost btn-tiny" data-img-action="sig-left"
                data-pid="${v.processed_id}"
                title="Throw the mark as far left as the gap allows">
          ◀ FAR LEFT <span class="mono">(${esc(sigKeys.left)})</span></button>
        <label class="sig-field">across
          <input type="range" min="0" max="100" step="0.1"
                 data-sig-x data-pid="${v.processed_id}" value="${s.x_pct}"></label>
        <button class="btn btn-ghost btn-tiny" data-img-action="sig-right"
                data-pid="${v.processed_id}"
                title="Throw the mark as far right as the gap allows">
          FAR RIGHT ▶ <span class="mono">(${esc(sigKeys.right)})</span></button>
        <label class="sig-field">height
          <input type="range" min="0" max="100" step="0.1"
                 data-sig-y data-pid="${v.processed_id}" value="${s.y_pct}"
                 title="How far up from the bottom of the picture the mark sits"></label>
        <label class="sig-field">size
          <input type="range" min="2" max="60" step="0.1"
                 data-sig-w data-pid="${v.processed_id}" value="${s.w_pct}"></label>
        <label class="sig-field">solid
          <input type="range" min="0" max="100" step="1"
                 data-sig-o data-pid="${v.processed_id}" value="${s.opacity}"></label>
        <button class="btn btn-ghost btn-tiny" data-img-action="sig-flip"
                data-pid="${v.processed_id}"
                title="White reads on a dark picture, black on a pale one">
          ${s.dark ? 'BLACK' : 'WHITE'} <span class="mono">(B)</span></button>
        <button class="btn btn-ghost btn-tiny" data-img-action="sig-reset"
                data-pid="${v.processed_id}">RESET</button>
        <span class="mono muted" data-sig-readout data-pid="${v.processed_id}"></span>
      </div>`;
  }

  // DRAG ALONG THE X AXIS ONLY. The owner asked for exactly that: the bottom
  // margin is a fixed promise and the only thing that ever needs moving is
  // which side of the poster the mark sits on.
  (function wireDrag() {
    let dragging = null;
    function xPctFrom(ev, plate) {
      const r = plate.getBoundingClientRect();
      const clientX = ev.touches ? ev.touches[0].clientX : ev.clientX;
      return ((clientX - r.left) / r.width) * 100;
    }
    function start(e) {
      const mark = e.target.closest('[data-sig-mark]');
      if (!mark) return;
      // Measured against the SIGNATURE LAYER, which is the picture's box.
      // Dragging against the plate meant the pointer and the mark moved at
      // different rates, because the plate is wider than the artwork.
      const plate = mark.closest('[data-sig-layer]');
      if (!plate) return;
      dragging = { pid: Number(mark.dataset.pid), plate: plate };
      mark.classList.add('is-dragging');
      e.preventDefault();
    }
    function move(e) {
      if (!dragging) return;
      setSig(dragging.pid, { x_pct: xPctFrom(e, dragging.plate) });
      e.preventDefault();
    }
    function end() {
      if (!dragging) return;
      document.querySelectorAll('.sig-mark.is-dragging').forEach(
        (el) => el.classList.remove('is-dragging'));
      dragging = null;
    }
    document.addEventListener('mousedown', start);
    document.addEventListener('mousemove', move);
    document.addEventListener('mouseup', end);
    document.addEventListener('touchstart', start, { passive: false });
    document.addEventListener('touchmove', move, { passive: false });
    document.addEventListener('touchend', end);
  })();

  document.addEventListener('input', (e) => {
    const t = e.target;
    if (!t.dataset || !t.dataset.pid) return;
    const pid = Number(t.dataset.pid);
    if (t.hasAttribute('data-sig-x')) setSig(pid, { x_pct: Number(t.value) });
    else if (t.hasAttribute('data-sig-y')) setSig(pid, { y_pct: Number(t.value) });
    else if (t.hasAttribute('data-sig-w')) setSig(pid, { w_pct: Number(t.value) });
    else if (t.hasAttribute('data-sig-o')) setSig(pid, { opacity: Number(t.value) });
  });

  // ── The colour chosen per generation, held here until you commit ────────
  //
  // Keyed on processed_id, because each generation has its own picture and
  // its own transparent master. Nothing is sent until SAVE, so dragging a
  // colour picker costs no requests.
  const colors = new Map();
  let defaultBackground = '#000000';
  // Overwritten from the server on every load. The values here are only what
  // the buttons say in the instant before the first reply arrives.
  const sigKeys = { left: ',', right: '.' };
  // The three decision keys, from the dashboard (review_key_*). 7 / 8 / 9 by
  // default at the owner's ask (2026-09-27): he steps with the number pad's
  // 4 and 6, so the row above sits under the same hand. PDKeys.matches (in
  // keys.js) also accepts the number-pad key with Num Lock off.
  const reviewKeys = { rerun: '7', photoshop: '8', keep: '9', step2: '3' };
  const keyLabel = (name) => String(reviewKeys[name] || '').toUpperCase();
  // The words a mark is SHOWN with. 'approve' is stored for KEEP; the word
  // on screen is the one on the button.
  const MARK_WORD = { approve: 'keep', rerun: 'rerun', unusable: 'unusable',
                      photoshop: 'left for Photoshop', step2: 'redo step 2' };
  const markWord = (action) => MARK_WORD[action] || action;

  // THE MARK A PICTURE WEARS ON SCREEN — one answer for the card and the
  // zoom. In the Photoshop door an unmarked picture is still left for
  // Photoshop, so it shows the blue outline and the word it was left with.
  function markOf(img) {
    const d = decisions.get(img.poster_id);
    if (d) return d.action;
    return mode === 'held' ? 'photoshop' : '';
  }
  function refreshKeyLabels() {
    document.querySelectorAll('[data-key-label]').forEach((el) => {
      el.textContent = keyLabel(el.dataset.keyLabel);
    });
  }

  function colorFor(v) {
    return colors.get(v.processed_id)
        || v.background_color
        || defaultBackground;
  }

  // ── A BACKGROUND IS ONE COLOUR OR A TOP COLOUR BLENDING INTO A BOTTOM ──
  //
  // Spelled exactly as the server spells it (imagefetch.normalise_
  // background): "#0067c6" or "#0067c6/#000000". The owner's ask
  // (2026-09-29): a see-through sky wants blue behind it while see-through
  // trees at the bottom want black, and one colour tinted the trees.
  function bgParts(spec) {
    const parts = String(spec || '#000000').toLowerCase().split('/');
    return { top: parts[0], bottom: parts[parts.length - 1] };
  }
  function bgSpec(top, bottom) {
    const t = String(top).toLowerCase();
    const b = String(bottom).toLowerCase();
    return t === b ? t : `${t}/${b}`;
  }
  // The same blend the server paints: top row the top colour, bottom row
  // the bottom colour, even in between. It goes on the PICTURE's own box
  // (see setColor), which is the picture's exact shape, so the blend lines
  // up with the file's first and last rows.
  function paintBg(el, spec) {
    const { top, bottom } = bgParts(spec);
    el.style.backgroundColor = bottom;
    el.style.backgroundImage = top === bottom
      ? 'none' : `linear-gradient(to bottom, ${top}, ${bottom})`;
  }
  function bgStyle(spec) {
    const { top, bottom } = bgParts(spec);
    return top === bottom ? `background-color:${top}`
      : `background-color:${bottom};background-image:linear-gradient(to bottom, ${top}, ${bottom})`;
  }

  document.addEventListener('input', (e) => {
    if (e.target.matches('[data-color-input]')) {
      const pid = Number(e.target.dataset.pid);
      const cur = bgParts(colors.get(pid) || currentSpecOf(pid));
      cur[e.target.dataset.stop === 'bottom' ? 'bottom' : 'top'] = e.target.value;
      setColor(pid, bgSpec(cur.top, cur.bottom));
    }
  });

  // The background a generation shows right now, found by its id (the
  // colour inputs only know the id).
  function currentSpecOf(pid) {
    for (const t of titles) {
      for (const img of t.images || []) {
        const v = (versionsOf(img) || []).find((x) => x.processed_id === pid);
        if (v) return colorFor(v);
      }
    }
    return defaultBackground;
  }

  // The eyedropper click. Capture phase, because the poster sits inside a
  // link to the full-size file — without this the browser opens that file
  // instead of sampling the pixel. Works on the inline card AND in the zoom
  // overlay: both mark their picture with data-poster-img and sit inside a
  // plate marked data-canvas, so one handler serves both.
  document.addEventListener('click', (e) => {
    if (eyedropFor === null) return;
    const img = e.target.closest('[data-poster-img]');
    if (!img || Number(img.dataset.pid) !== eyedropFor) return;
    e.preventDefault();
    e.stopPropagation();
    const hex = sampleAt(img, e);
    if (hex) {
      const cur = bgParts(colors.get(eyedropFor) || currentSpecOf(eyedropFor));
      cur[eyedropStop] = hex;
      setColor(eyedropFor, bgSpec(cur.top, cur.bottom));
    }
    document.querySelectorAll('.is-picking').forEach(
      (el) => el.classList.remove('is-picking'));
    eyedropFor = null;
  }, true);

  // ── The colour bar, built once and used in both places ─────────────────
  function colorBarHtml(v, where) {
    if (!v.can_recolor) return '';
    const bg = colorFor(v);
    const { top, bottom } = bgParts(bg);
    // Two colours: TOP blends into BOTTOM down the picture. Set both the
    // same for one flat colour.
    return `
      <div class="review-color" data-pid="${v.processed_id}" data-where="${where}">
        <span class="muted mono">background</span>
        <span class="review-color-stop">
          <span class="muted mono">top</span>
          <input type="color" value="${esc(top)}" data-color-input data-stop="top"
                 data-pid="${v.processed_id}" title="The colour at the top of the picture">
          <button class="btn btn-ghost btn-tiny" data-img-action="eyedrop"
                  data-stop="top" data-pid="${v.processed_id}"
                  title="Press E, then click a colour in the picture — sets the TOP colour">
            EYEDROPPER <span class="mono">(E)</span></button>
        </span>
        <span class="review-color-stop">
          <span class="muted mono">bottom</span>
          <input type="color" value="${esc(bottom)}" data-color-input data-stop="bottom"
                 data-pid="${v.processed_id}" title="The colour at the bottom of the picture">
          <button class="btn btn-ghost btn-tiny" data-img-action="eyedrop"
                  data-stop="bottom" data-pid="${v.processed_id}"
                  title="Press Shift+E, then click a colour in the picture — sets the BOTTOM colour">
            EYEDROPPER <span class="mono">(⇧E)</span></button>
        </span>
        <button class="btn btn-ghost btn-tiny" data-img-action="color-reset"
                data-pid="${v.processed_id}"
                title="Back to the colours set on the Settings page">RESET</button>
        <span class="mono review-color-value">${esc(bgLabel(bg))}</span>
      </div>`;
  }
  function bgLabel(spec) {
    const { top, bottom } = bgParts(spec);
    return top === bottom ? top : `${top} → ${bottom}`;
  }

  // ── The version picker ─────────────────────────────────────────────────
  // Only drawn when there is actually a choice to make. One generation is
  // the normal case and a row of buttons reading "v1" would be furniture.
  // "v2" for a painting, "v2 step 2" for the flatten made from it (v266).
  // The server names it; older payloads fall back to the plain number.
  function versionLabel(v) {
    return v.label || `v${v.attempt || 1}${v.variant || ''}`;
  }

  function versionBarHtml(img) {
    const list = deciderVersions(img);
    if (list.length < 2) return '';
    const showing = shownVersion(img);
    return `
      <div class="review-versions" data-versions="${img.poster_id}">
        <span class="muted mono">${hasStep2(img) ? 'step 2 versions' : 'generations'}</span>
        ${list.map((v, i) => `
          <button class="btn btn-tiny ${v.processed_id === showing.processed_id
                    ? 'btn-accent' : 'btn-ghost'}${v.variant ? ' btn-lettered' : ''}"
                  data-pick-version="${v.processed_id}"
                  data-poster="${img.poster_id}"
                  title="${esc(v.filename)}${v.variant ? ' · edited — no generation spent' : ''}${v.is_current ? ' · newest' : ''}">
            ${esc(versionLabel(v))}${i < 9 ? ` <span class="mono">(${i + 1})</span>` : ''}
          </button>`).join('')}
        <span class="muted">press 1-9, or V to step through</span>
        ${showing.variant ? `
          <button class="btn btn-ghost btn-tiny" data-action="variant-delete"
                  data-pid="${showing.processed_id}"
                  title="Delete this edited version and its files — paid generations are never deletable">
            🗑 DELETE ${esc(versionLabel(showing))}</button>` : ''}
      </div>`;
  }

  // The paintings, under the middle picture. Picking one changes which
  // painting REDO STEP 2 starts from; it never changes what KEEP releases.
  // Clicks only — 1-9 and V stay on the step-2 bar.
  function paintingBarHtml(img) {
    const list = paintingVersions(img);
    if (list.length < 2) return '';
    const showing = shownPainting(img);
    return `
      <div class="review-versions">
        <span class="muted mono">paintings</span>
        ${list.map((p) => `
          <button class="btn btn-tiny ${showing && p.processed_id === showing.processed_id
                    ? 'btn-accent' : 'btn-ghost'}${p.variant ? ' btn-lettered' : ''}"
                  data-pick-painting="${p.processed_id}"
                  data-poster="${img.poster_id}"
                  title="${esc(p.filename)} · REDO STEP 2 starts from the painting shown here">
            ${esc(versionLabel(p))}</button>`).join('')}
      </div>`;
  }

  function render() {
    if (quotesMode) { renderQuotes(); return; }
    const t = current();
    if (!t) return;

    $('[data-review-title]').textContent = `${t.external_id ?? '–'}. ${t.title}`;
    // The subject drawing and word — the same strip the worker saw while
    // choosing the photograph, so the judge has the same context.
    $('[data-review-kind]').innerHTML = window.SubjectKind ? window.SubjectKind.chip(t.kind) : '';
    $('[data-review-meta]').textContent = `saved ${t.date}`;
    const jumpBox = $('[data-review-jump]');
    if (jumpBox) { jumpBox.value = index + 1; jumpBox.max = titles.length; }
    $('[data-review-total]').textContent = titles.length;
    // Every design shown is remembered, so leaving and coming back reopens
    // on this one rather than at the start.
    rememberSeen(t);

    // Three across when a step-2 picture is on screen: painting, photo,
    // step 2. Every image gets three slots then, so the rows line up.
    const three = t.images.some(hasStep2);
    $('[data-review-pair]').classList.toggle('is-three', three);

    $('[data-review-pair]').innerHTML = t.images.map((img) => {
      const state = markOf(img);
      const v = shownVersion(img);
      const bg = colorFor(v);

      // THE SOURCE PHOTOGRAPH, BESIDE THE POSTER.
      //
      // The one question this screen exists to answer is whether the model
      // painted the place the worker actually found, or wandered off and
      // invented a grander building of the same type. That cannot be judged
      // from the poster alone — you have to see what it was given.
      // Where the worker found it — 'found on Google', 'found on Brave',
      // 'pasted link'. Empty for saves made before this was recorded, and
      // then the caption reads exactly as it always did.
      const foundVia = sourceWord(img.image_source);

      // THE BUTTONS SIT UNDER THE PICTURE THEY REDO (owner, 2026-10-29):
      // UNUSABLE under the photo, REPAINT under the painting, the rest
      // under step 2. Every one still sets the ONE mark this picture has,
      // so the keys and the outline on the step-2 picture are unchanged.
      // Without a step-2 version all of them stay under the poster.
      const split = hasStep2(img);
      const repaintBtn = `
            <button class="btn btn-skip btn-tiny"    data-img-action="rerun"     data-poster="${img.poster_id}"
                    title="${step2On ? 'Paint it again from the worker’s photo — both steps, so a new painting is paid for' : 'Paint it again'}">${step2On ? 'REPAINT' : 'RERUN'} <span class="mono">(${esc(keyLabel('rerun'))})</span></button>`;
      const unusableBtn = `
            <button class="btn btn-error btn-tiny"   data-img-action="unusable"  data-poster="${img.poster_id}">UNUSABLE <span class="mono">(U)</span></button>`;
      // USE MY OWN PICTURE (owner, 2026-11-01): a photo the painter cannot
      // do well is swapped for his own rather than retired. The shared
      // dialog (admin_pick.js) does the asking; the server takes the
      // worker's picture down (still paid) and paints the new one.
      const pickBtn = `
            <button class="btn btn-info btn-tiny" data-review-pick="${t.title_id}"
                    title="Put your own photo on this title instead — it is painted again from yours">USE MY OWN PICTURE</button>`;
      const source = `
        <figure class="review-img review-img-source">
          <img loading="lazy" src="${img.source_url}" alt=""
               data-zoomable data-zoom-key="src-${img.poster_id}">
          <figcaption>${img.admin_pick
              ? `<span class="status-pill status-admin-pick" title="Your own picture, used in place of the worker’s${img.admin_pick_note ? ' — ' + esc(img.admin_pick_note) : ''}">ADMIN PICK</span> `
              : ''}<span class="muted mono">${img.admin_pick ? 'your own picture' : 'what the worker found'}${foundVia ? ' · ' : ''}${foundVia ? `<span class="img-source-word">${foundVia}</span>` : ''} · middle-click to zoom</span></figcaption>
          <div class="review-img-actions">${split ? unusableBtn : ''}${pickBtn}</div>
        </figure>`;

      // THE POSTER, SITTING ON ITS COLOUR.
      //
      // When there is a transparent original we show THAT, on a coloured
      // box, and let the browser composite the two. The browser does exactly
      // the arithmetic the server does when flattening, so this preview is
      // the finished poster rather than an approximation of it — and it
      // updates the instant you change the colour, with no round trip.
      const shown = v.can_recolor ? v.master_url : v.preview_url;

      // THE PAINTING STEP 2 WAS MADE FROM — never released itself. Its own
      // bar picks which painting REDO STEP 2 starts from, and REPAINT sits
      // here because a new painting is what it makes.
      const parent = three ? shownPainting(img) : null;
      const behind = parent && parent.processed_id === v.step2_from;
      const painting = !three ? '' : `
        <figure class="review-img review-img-painting">${parent ? `
          <a href="${parent.preview_url}?full=1" target="_blank" rel="noopener"
             title="Open the painting full size in a new tab">
            <img loading="lazy" src="${parent.preview_url}" alt=""
                 data-zoomable data-zoom-key="paint-${img.poster_id}"></a>
          <figcaption>
            <span class="mono">${esc(parent.filename)}</span>
            <span class="muted mono">${esc(versionLabel(parent))} · ${behind
              ? 'step 1 painting' : 'REDO STEP 2 starts from this one'} · click to open</span>
          </figcaption>` : `
          <figcaption><span class="muted">No painting to show for this picture.</span></figcaption>`}
          ${split ? paintingBarHtml(img) : ''}
          ${split ? `<div class="review-img-actions">${repaintBtn}</div>` : ''}
        </figure>`;

      // STEP 1 | WORKER'S PHOTO | STEP 2 when there are three (owner,
      // 2026-12-05, v309): the photo sits beside step 2, the picture it is
      // judged against. Buttons travel with their picture.
      return `
        ${three ? painting + source : source}
        <figure class="review-img ${state ? 'is-' + state : ''}" data-pid="${v.processed_id}">
            <span class="review-canvas" data-canvas data-pid="${v.processed_id}">
              <img loading="lazy" src="${shown}" alt="" data-poster-img
                   data-zoomable data-zoom-key="art-${img.poster_id}"
                   data-pid="${v.processed_id}" crossorigin="anonymous"
                   style="${esc(bgStyle(bg))}">
              <span class="sig-layer" data-sig-layer data-pid="${v.processed_id}"
                    >${sigMarkHtml(v)}</span>
            </span>
          <figcaption>
            <span class="mono">${esc(v.filename)}</span>
            <span class="muted mono">${v.width || '?'}×${v.height || '?'}${
              versionsOf(img).length > 1 || v.stage === 2 ? ' · ' + esc(versionLabel(v)) : ''}</span>
          </figcaption>
          ${versionBarHtml(img)}
          ${colorBarHtml(v, 'card')}
          ${sigBarHtml(v, 'card')}
          ${editBarHtml()}
          <div class="review-img-actions">${split ? '' : repaintBtn}
            ${step2On ? `<button class="btn btn-tiny ${skyTicked(img.poster_id) ? 'btn-step2' : 'btn-ghost'}" data-img-action="sky"
                    data-poster="${img.poster_id}" aria-pressed="${skyTicked(img.poster_id)}"
                    title="Ticked, REDO STEP 2 sends this picture the sky gradient version of the step 2 prompt (Settings, Step 2). Only this picture, only this redo.">${skyTicked(img.poster_id) ? '☑' : '☐'} SKY GRADIENT</button>` : ''}
            ${step2On ? `<button class="btn btn-step2 btn-tiny" data-img-action="step2" data-poster="${img.poster_id}"
                    title="${split
                      ? 'Make step 2 again WITHOUT a new painting — from the painting in the middle (pick v1, v2… under it)'
                      : 'Flatten again WITHOUT a new painting — from the painting on screen (pick v1, v2… in the version bar)'}">REDO STEP 2 <span class="mono">(${esc(keyLabel('step2'))})</span></button>` : ''}
            <button class="btn btn-info btn-tiny"    data-img-action="photoshop" data-poster="${img.poster_id}"
                    title="Leave this one for editing: when you save it moves to its own Photoshop queue (JUST THE PHOTOSHOP ONES) and is not released">LEAVE FOR PHOTOSHOP <span class="mono">(${esc(keyLabel('photoshop'))})</span></button>
            <button class="btn btn-success btn-tiny" data-img-action="approve"   data-poster="${img.poster_id}">KEEP <span class="mono">(${esc(keyLabel('keep'))})</span></button>${split ? '' : unusableBtn}
          </div>
          ${state ? `<span class="review-img-state">${esc(markWord(state))}${
            state === 'step2' && skyTicked(img.poster_id) ? ' · sky gradient' : ''}</span>` : ''}
        </figure>`;
    }).join('');

    probeTransparency();
    fitAllSigLayers();
    // ONE place, so a new way of changing a decision cannot forget to save.
    // Every path that changes `decisions` already ends in render(); making
    // this the hook derives the save rather than asking each caller to
    // remember it — the same preference as the quiet window being a window.
    saveDecisions();
    // The sliders and the readout are filled in AFTER the markup exists.
    // Setting them from the template string would mean writing the same
    // numbers twice, and one of the two copies always goes stale.
    t.images.forEach((img) => {
      const v = shownVersion(img);
      if (v.signature) paintSig(v.processed_id);
    });
    updateTally();
    // A picture zoomed with the middle button stays zoomed through the
    // redraw a mark or a colour change makes (image_zoom.js).
    if (window.PDZoom) window.PDZoom.restore();
    // Lock stepping until this title's poster is on screen — see move().
    armAdvanceGate();
  }

  // ── Changing the colour ────────────────────────────────────────────────
  //
  // Repainted in place rather than by re-rendering the whole title. A full
  // render would reload both images from the server on every nudge of the
  // colour picker, which makes dragging it feel broken. Every plate showing
  // this generation is repainted, so the card and the zoom can never drift.
  function setColor(pid, value) {
    colors.set(pid, value);
    rememberSoon(pid);          // kept on the row, not just in this tab
    // ON THE PICTURE, NOT ON THE PLATE. The plate is wider than the artwork
    // on the card and taller than it in the zoom, so a colour painted there
    // showed as bars beside the poster that are not in the finished file
    // (owner, 2026-09-09). An image's background paints its own box and sits
    // behind its see-through pixels, which is both the right composite and
    // the right shape.
    document.querySelectorAll(`[data-poster-img][data-pid="${pid}"]`).forEach((el) => {
      paintBg(el, value);
    });
    const parts = bgParts(value);
    document.querySelectorAll(`[data-color-input][data-pid="${pid}"]`).forEach((input) => {
      const want = input.dataset.stop === 'bottom' ? parts.bottom : parts.top;
      if (input.value !== want) input.value = want;
    });
    document.querySelectorAll(`.review-color[data-pid="${pid}"] .review-color-value`)
      .forEach((label) => { label.textContent = bgLabel(value); });
  }

  // ── The eyedropper ─────────────────────────────────────────────────────
  //
  // Samples the COMPOSITED poster, not the raw transparent file. Click the
  // Bangkok sky and you want the blue you can see — which is a
  // half-transparent pixel already sitting on the current background — not
  // the raw value hiding underneath, which is not what anybody is looking at.
  let eyedropFor = null;
  let eyedropStop = 'top';     // which of the two colours the click sets

  function startEyedrop(pid, stop) {
    eyedropFor = pid;
    eyedropStop = stop === 'bottom' ? 'bottom' : 'top';
    document.querySelectorAll(`[data-canvas][data-pid="${pid}"]`).forEach(
      (box) => box.classList.add('is-picking'));
    toast(`Click a colour in the picture for the ${eyedropStop.toUpperCase()} colour.`);
  }

  // `box` (the plate) used to be passed in for its background colour and is
  // gone rather than left as an ignored argument — a parameter nothing reads
  // is a false clue about where the colour lives.
  function sampleAt(imgEl, ev) {
    const rect = imgEl.getBoundingClientRect();
    const c = document.createElement('canvas');
    c.width = imgEl.naturalWidth || rect.width;
    c.height = imgEl.naturalHeight || rect.height;
    const ctx = c.getContext('2d', { willReadFrequently: true });
    // Paint the background first, then the picture on top — the same order
    // the server flattens in, so the sampled pixel is the finished one.
    // The colour is read off the PICTURE, because that is where it is
    // painted. `box` is still the plate and is no longer the thing carrying
    // the colour, so reading it here would have sampled a transparent
    // background and every eyedropper pick would have come back black.
    // The background is read from the SAME value the picture is painted
    // with, top-into-bottom, so a pick near the bottom samples the pixel as
    // it really sits on the bottom colour.
    const { top, bottom } = bgParts(currentSpecOf(Number(imgEl.dataset.pid)));
    if (top === bottom) {
      ctx.fillStyle = top;
    } else {
      const grad = ctx.createLinearGradient(0, 0, 0, c.height);
      grad.addColorStop(0, top);
      grad.addColorStop(1, bottom);
      ctx.fillStyle = grad;
    }
    ctx.fillRect(0, 0, c.width, c.height);
    try {
      ctx.drawImage(imgEl, 0, 0, c.width, c.height);
      const x = Math.floor((ev.clientX - rect.left) / rect.width * c.width);
      const y = Math.floor((ev.clientY - rect.top) / rect.height * c.height);
      const [r, g, b] = ctx.getImageData(x, y, 1, 1).data;
      const hex = '#' + [r, g, b].map(
          (v) => v.toString(16).padStart(2, '0')).join('');
      return hex;
    } catch (e) {
      // Reading pixels back needs the image to be same-origin. It is — both
      // come from this server — so this should not happen; if it ever does,
      // say so rather than silently doing nothing.
      toast('Could not read that pixel: ' + e.message, 'error');
      return null;
    }
  }

  // HOW MANY WILL ACTUALLY BE RELEASED. Not `total - decisions.size`,
  // which is what it used to be: KEEP records a decision of 'approve', so
  // every KEEP was being subtracted from the number about to be released.
  // Press KEEP on three and RERUN on one and the button said four fewer when
  // the true answer was one. Counted from what the decisions SAY rather than
  // from how many there are.
  // ── EVERY PICTURE NEEDS A MARK; SILENCE NEVER RELEASES ANYTHING ──────
  //
  // Until v244 an unmarked picture was KEPT on save — approve-by-default.
  // That had already bitten once (2026-09-14: repaints that slipped into
  // the batch mid-sitting were released unseen, patched then by tracking
  // which titles had been rendered). The owner then asked for the whole
  // rule to go (2026-09-28): working in batches, one forgotten picture
  // went straight to the marketplace. Now nothing leaves this screen
  // without KEEP, RERUN, UNUSABLE or LEAVE FOR PHOTOSHOP on it, and
  // SAVE & RELEASE will not save while any picture in the batch is bare —
  // it jumps to the first one instead. The rendered-titles set is gone
  // with the rule it patched: silence now means "not decided" everywhere.
  //
  // The split of one image, used by the count, the tally and the commit —
  // ONE spelling, so the number on the button is always what happens:
  //   'send'     — marked KEEP, RERUN or UNUSABLE
  //   'left'     — marked LEAVE FOR PHOTOSHOP (sent as a hold from the
  //                normal doors; already where it belongs in the
  //                Photoshop door, where silence also means "leave it")
  //   'unmarked' — no mark; never sent, stays waiting
  function imageFate(t, img) {
    const d = decisions.get(img.poster_id);
    if (d && d.action === 'photoshop') return 'left';
    if (d) return 'send';
    // In the Photoshop door silence means "not done yet", never "keep":
    // these are pictures he already said need work (v238).
    if (mode === 'held') return 'left';
    return 'unmarked';
  }

  // The pictures still owed a mark, in batch order — what SAVE & RELEASE
  // refuses on, and where it jumps.
  function unmarkedCount() {
    let out = 0;
    titles.forEach((t) => t.images.forEach((img) => {
      if (imageFate(t, img) === 'unmarked') out += 1;
    }));
    return out;
  }
  function firstUnmarkedIndex() {
    return titles.findIndex((t) => t.images.some(
      (img) => imageFate(t, img) === 'unmarked'));
  }
  // The next design AFTER `from` with a bare picture, going round to the
  // start once; -1 when every other design is marked. NEXT NOT MARKED (*)
  // uses it, so reruns that arrive mid-sitting are walked one by one and
  // the next press lands where he left off (owner, 2026-11-01).
  function nextUnmarkedIndex(from) {
    for (let step = 1; step < titles.length; step += 1) {
      const i = (from + step) % titles.length;
      if (titles[i].images.some((img) => imageFate(titles[i], img) === 'unmarked')) return i;
    }
    return -1;
  }

  function leftCount() {
    let out = 0;
    titles.forEach((t) => t.images.forEach((img) => {
      if (imageFate(t, img) === 'left') out += 1;
    }));
    return out;
  }

  function releasedCount() {
    let out = 0;
    titles.forEach((t) => t.images.forEach((img) => {
      const d = decisions.get(img.poster_id);
      if (d && (d.action === 'rerun' || d.action === 'unusable'
                || d.action === 'step2')) return;
      if (imageFate(t, img) === 'send') out += 1;
    }));
    return out;
  }

  function updateTally() {
    const marked = { rerun: 0, unusable: 0, approve: 0, photoshop: 0, step2: 0 };
    decisions.forEach((d) => { marked[d.action] = (marked[d.action] || 0) + 1; });
    // What SAVE would do, and how many pictures still have no mark — the
    // second number is the one that stops SAVE & RELEASE (v244).
    const approving = releasedCount();
    const bare = unmarkedCount();
    // Numbers and fixed words only, so innerHTML is safe here. The unmarked
    // count is RED and on the top line (v285) — the owner reads it to see
    // whether one was missed; zero says so in green.
    $('[data-review-tally]').innerHTML =
      `${approving} will be released · ${marked.rerun} ${step2On ? 'repaint' : 'rerun'}`
      + (marked.step2 ? ` · ${marked.step2} redo step 2` : '')
      + ` · ${marked.unusable} retired`
      + (leftCount()
          ? (mode === 'held'
              ? ` · ${leftCount()} still left for Photoshop`
              : ` · ${leftCount()} go to the Photoshop queue`)
          : '')
      + (bare
          ? ` · <span class="review-tally-bare">${bare} NOT MARKED YET</span>`
          : ' · <span class="review-tally-done">every picture marked</span>');
  }

  // A PAINTING NEVER GOES LIVE WHILE STEP 2 IS ON (owner's rule). A picture
  // with no step-2 version yet has only paintings to show, so KEEP on it would
  // release one. Refused here so the mark is never shown; the server refuses
  // it too (v287), because a page loaded before the catch-up still has these.
  function keepRefused(posterId, action) {
    if (action !== 'approve' || !step2On) return false;
    const img = titles.flatMap((t) => t.images).find((i) => i.poster_id === posterId);
    if (!img || hasStep2(img)) return false;
    const status = $('[data-review-commit-status]');
    if (status) status.textContent =
      'KEEP needs a step 2 picture — this one has only its painting. Press REDO STEP 2.';
    return true;
  }

  function markFor(posterId, action, reason) {
    const d = { action, reason: reason || '' };
    if (action === 'step2' && skyWanted.has(posterId)) d.sky = true;
    return d;
  }

  // USE MY OWN PICTURE from this screen. Once the server has taken the
  // worker's picture down, its painting is no longer one to judge: the
  // title leaves this sitting (and any mark on it is forgotten), and comes
  // back here as a new painting of YOUR picture.
  function openOwnPicture(titleId) {
    const t = titles.find((x) => Number(x.title_id) === titleId);
    if (!t || !window.AdminPick) return;
    window.AdminPick.open({
      masterId: titleId,
      title: t.title,
      onDone: (d, msg) => {
        t.images.forEach((img) => decisions.delete(img.poster_id));
        saveDecisions();
        const at = titles.indexOf(t);
        if (at >= 0) titles.splice(at, 1);
        if (index >= titles.length) index = Math.max(0, titles.length - 1);
        toast(msg);
        if (titles.length) {
          render();
        } else {
          showPicker(true);
          loadDates();
        }
      },
    });
  }

  function decide(posterId, action, reason) {
    if (keepRefused(posterId, action)) return;
    decisions.set(posterId, markFor(posterId, action, reason));
    render();
  }

  // Is SKY GRADIENT ticked for this picture? The mark wins once it exists,
  // because the set is empty again after a reload and the mark is not.
  function skyTicked(posterId) {
    const d = decisions.get(posterId);
    if (d && d.action === 'step2') return !!d.sky;
    return skyWanted.has(posterId);
  }

  function toggleSky(posterId) {
    const on = !skyTicked(posterId);
    if (on) skyWanted.add(posterId); else skyWanted.delete(posterId);
    const d = decisions.get(posterId);
    if (d && d.action === 'step2') {
      if (on) d.sky = true; else delete d.sky;
    }
    render();
  }

  // Pressing the same decision again clears it, which leaves the poster
  // with no mark (and so NOT released until it gets one). Without this, an
  // accidental tap could only be undone by discarding the whole session.
  function toggleDecision(posterId, action) {
    const existing = decisions.get(posterId);
    if (existing && existing.action === action) {
      decisions.delete(posterId);
      render();
      return;
    }
    if (action === 'unusable') {
      // The reason is mandatory server-side too. It is the only record of
      // why this image is out of the pipeline, read by someone (probably
      // you) years from now with no memory of the decision.
      const reason = prompt(
        'Why can this image never be used?\n\n' +
        'e.g. "AI merges her with the background every time"\n\n' +
        'This is kept permanently — the file and the worker\'s pay are not affected.');
      if (!reason || !reason.trim()) return;
      decide(posterId, 'unusable', reason.trim());
      return;
    }
    decide(posterId, action);
  }

  // Apply a decision to every poster of the title on screen. There is
  // normally one, but a title with a pair must not need two keystrokes when
  // one key is what the legend promises.
  // It SETS the mark on every picture, and clears only when all of them
  // already wear it — toggling each one flipped a KEEP the owner had already
  // made back off on a pair (site audit, 2026-10-29, v275).
  function decideThisTitle(action) {
    const t = current();
    if (!t) return;
    const missing = t.images.filter((img) => {
      const d = decisions.get(img.poster_id);
      return !(d && d.action === action);
    });
    if (!missing.length) {
      t.images.forEach((img) => decisions.delete(img.poster_id));
      render();
      return;
    }
    if (missing.length === 1) { toggleDecision(missing[0].poster_id, action); return; }
    if (action === 'unusable') {
      const reason = prompt(
        'Why can these images never be used?\n\n' +
        'e.g. "AI merges her with the background every time"\n\n' +
        'This is kept permanently — the files and the worker\'s pay are not affected.');
      if (!reason || !reason.trim()) return;
      missing.forEach((img) => decisions.set(img.poster_id, markFor(img.poster_id, action, reason.trim())));
    } else {
      missing.filter((img) => !keepRefused(img.poster_id, action))
             .forEach((img) => decisions.set(img.poster_id, markFor(img.poster_id, action)));
    }
    render();
  }

  function clearTitleMarks() {
    const t = current();
    if (!t) return;
    t.images.forEach((img) => decisions.delete(img.poster_id));
    render();
  }

  // ── Choosing a generation ──────────────────────────────────────────────
  function pickVersion(posterId, processedId) {
    chosen.set(posterId, processedId);
    // A different step-2 picture brings its own painting into the middle.
    chosenPainting.delete(posterId);
    saveChosen();     // survives leaving, like the decisions do
    render();
  }

  function pickPainting(posterId, processedId) {
    chosenPainting.set(posterId, processedId);
    saveChosen();
    render();
  }

  function pickVersionByNumber(n) {
    const t = current();
    if (!t || !t.images.length) return;
    const img = t.images[0];
    const list = deciderVersions(img);
    if (n < 1 || n > list.length) return;
    pickVersion(img.poster_id, list[n - 1].processed_id);
  }

  function stepVersion() {
    const t = current();
    if (!t || !t.images.length) return;
    const img = t.images[0];
    const list = deciderVersions(img);
    if (list.length < 2) return;
    const at = list.findIndex(
      (v) => v.processed_id === shownVersion(img).processed_id);
    pickVersion(img.poster_id, list[(at + 1) % list.length].processed_id);
  }

  // ── HOLD THE STEP UNTIL THE POSTER IS ON SCREEN ──────────────────────
  // The worker photograph loads in a blink; the painted poster is heavier
  // and lags. A fast second NEXT would swap the fast half and carry you past
  // a title whose poster you never actually saw (owner's find, 2026-09-11).
  // So stepping is locked from the moment you move until the NEW title's
  // poster has loaded. The lock ALWAYS clears — on load, on a broken image,
  // or after a safety timeout — so a poster that never arrives can never
  // trap the reviewer (rule 8: every busy state needs every exit).
  let advanceLock = false;
  let advanceTimer = null;

  function armAdvanceGate() {
    const img = document.querySelector('[data-review-pair] [data-poster-img]');
    const hint = $('[data-poster-loading]');
    clearTimeout(advanceTimer);
    // Already there (cached), or nothing to wait for: no lock.
    if (!img || (img.complete && img.naturalWidth)) {
      advanceLock = false;
      if (hint) hint.hidden = true;
      return;
    }
    advanceLock = true;
    if (hint) hint.hidden = false;
    const release = () => {
      advanceLock = false;
      clearTimeout(advanceTimer);
      if (hint) hint.hidden = true;
    };
    img.addEventListener('load', release, { once: true });
    img.addEventListener('error', release, { once: true });
    advanceTimer = setTimeout(release, 4000);   // never trap the reviewer
  }

  function move(step) {
    // A second press while the poster is still loading is ignored, so you
    // cannot skip a title you have not seen. Deciding (KEEP/RERUN) is not
    // affected — only stepping between titles waits.
    if (advanceLock) return;
    const next = index + step;
    if (next < 0 || next >= titles.length) return;
    index = next;
    render();
  }

  // NEXT NOT MARKED (*): skips the designs that already have every mark.
  // Held while a poster loads, like move().
  function moveToNextUnmarked() {
    if (advanceLock) return;
    const at = nextUnmarkedIndex(index);
    if (at < 0) {
      if (window.toast) window.toast('No other design is waiting for a mark.');
      return;
    }
    if (at < index && window.toast) window.toast('Back to the start of the batch.');
    index = at;
    render();
  }

  // The counter is editable: type a design number, press Enter (or click
  // away), and land on that design. This is deliberate navigation, so it
  // does not wait for the advance gate the way a double-pressed arrow does
  // — render() arms the gate for the new poster the moment it lands.
  const jumpBox = document.querySelector('[data-review-jump]');
  if (jumpBox) {
    jumpBox.addEventListener('change', () => {
      const n = Number(jumpBox.value);
      if (!Number.isFinite(n) || !titles.length) { render(); return; }
      index = Math.min(Math.max(1, Math.round(n)), titles.length) - 1;
      render();
    });
    jumpBox.addEventListener('keydown', (e) => {
      // Enter commits; blurring fires the change handler above once.
      if (e.key === 'Enter') { e.preventDefault(); jumpBox.blur(); }
    });
  }

  // ══════════════════════════════════════════════════════════════════════
  //  THE PHOTOPEA OVERLAY — the full editor, for what a brush cannot fix
  // ══════════════════════════════════════════════════════════════════════
  //
  // A third-party editor in an iframe. The picture goes IN as bytes and
  // comes BACK as bytes over postMessage — no URL, no cookie and no CORS
  // ever crosses the boundary, and Photopea's editing runs inside this
  // browser. The save lands as a lettered version (/api/review/edited):
  // v1 edited becomes v1b, same letter rules, same cleanup at approval,
  // same Diagnostics watchdog on the provenance chain.
  const PEA_ORIGIN = 'https://www.photopea.com';
  const pea = { open: false, loading: false, pid: 0,
                waitingSave: false, saveBtn: null };

  function peaFrame() { return document.querySelector('[data-pea-frame]'); }

  // ── PHOTOPEA SLIDING SIDEWAYS ─────────────────────────────────────────
  // Since Photopea's outage on 2026-09-28 the editor often opened pushed
  // about 300 pixels to the left: the tool column and the File/Edit menus
  // were off screen, so no tool could be picked (owner's screenshots,
  // Trevi Fountain). 300 pixels is the width of the advert column
  // photopea.com shows on its own site, and the picture fits "the page
  // inside the frame has scrolled sideways". MEASURED 2026-09-28 in a test
  // frame: Photopea runs a script we send it, `window.scrollTo` inside
  // that script puts a sideways-scrolled editor back, and `echoToOE`
  // reports how far it had moved. (Its script engine is its own: no
  // `document`, no try/catch, no callbacks — so this is a one-shot check
  // we repeat, not a listener we install.)
  //
  // The report is the evidence: the toast says how far it had slid, so the
  // next time it happens the cause is confirmed rather than guessed. If the
  // editor is ever wrong WITHOUT that toast, the cause is something else.
  const PEA_UNSLIDE =
    'var pdX = window.scrollX; if (pdX > 0) { window.scrollTo(0, window.scrollY); '
    + 'app.echoToOE("pd-pea-shift:" + pdX); }';
  let peaShiftTimers = [];
  function peaUnslide() {
    const f = peaFrame();
    if (!pea.open || !f || !f.contentWindow) return;
    f.contentWindow.postMessage(PEA_UNSLIDE, PEA_ORIGIN);
  }
  function peaWatchSlide() {
    peaShiftTimers.forEach(clearTimeout);
    // A few looks over the first seconds, when the advert column loads;
    // then only on demand (FIX EDITOR VIEW), so nothing runs while he edits.
    peaShiftTimers = [500, 2000, 5000, 10000, 20000].map((ms) => setTimeout(peaUnslide, ms));
  }

  // Show or hide the loading veil, and keep SAVE unclickable until the
  // picture is actually in the editor — saving an empty document would just
  // overwrite the version with nothing.
  function setPeaBusy(on, msg) {
    const el = $('[data-pea-busy]');
    if (el) {
      if (msg) {
        const tx = el.querySelector('[data-pea-busy-text]');
        if (tx) tx.textContent = msg;
      }
      el.hidden = !on;
    }
    const saveBtn = $('[data-action="pea-save"]');
    if (saveBtn) saveBtn.disabled = on;
  }

  async function peaOpen() {
    // One editor, once. A double-click used to start two fetches and two
    // boots of the iframe racing each other (owner's find, 2026-09-14).
    if (pea.open || pea.loading) return;
    const t = current();
    if (!t || !t.images.length) return;
    const v = shownVersion(t.images[0]);

    // ── OPEN THE OVERLAY FIRST, DOWNLOAD SECOND ─────────────────────────
    // The full-size picture can be several megabytes, and the old order
    // downloaded it BEFORE showing anything — so on a slow link the button
    // looked dead for seconds, and while it looked dead the owner stepped to
    // the next image and clicked again. When the first download finally
    // finished, the editor opened the image he had ORIGINALLY clicked, not
    // the one now on screen (2026-09-17). The overlay now appears at once
    // with a spinner, and it covers the whole screen, so the picture that
    // opens is always the one under the click and there is nothing to step
    // to while it loads. The image is captured here in `v` and never re-read.
    pea.loading = true;
    pea.open = true;
    pea.slideTold = false;
    pea.pid = v.processed_id;
    $('[data-pea-title]').textContent =
      `editing ${versionLabel(v)} — SAVE files it as a new lettered version`;
    $('[data-pea]').hidden = false;
    setPeaBusy(true, 'Loading the picture into the editor…');

    // ── BOOT THE EDITOR AND DOWNLOAD THE PICTURE AT THE SAME TIME ────────
    // These used to run one after the other. Booting Photopea takes about a
    // second; overlapping it with the download makes the wait the LONGER of
    // the two rather than their sum. The picture is handed in only once BOTH
    // are ready, and only while the overlay is still open. The FULL-SIZE
    // picture, never the web preview: the transparent master when there is
    // one, else the full opaque file — editing the preview would quietly
    // downgrade the print.
    // edit_url (v266) names the full-size picture for every kind of
    // version — a step-2 picture has no print file until it is approved, so
    // it edits its master. The old rule stays as the fallback.
    const url = v.edit_url || (v.master_url ? `${v.master_url}?full=1`
                             : `/admin/pipeline/review/full/${v.processed_id}`);
    let bytes = null, booted = false;
    const handToEditor = () => {
      if (!bytes || !booted || !pea.open) return;
      setPeaBusy(false);
      try { peaFrame().contentWindow.postMessage(bytes, PEA_ORIGIN); }
      catch (err) { toast('Could not hand the picture to the editor: ' + err.message, 'error'); }
      peaWatchSlide();
    };

    const frame = peaFrame();
    // A fresh load every time, so an earlier sitting's document cannot
    // leak into this one.
    frame.src = `${PEA_ORIGIN}/#${encodeURIComponent(JSON.stringify({ environment: {} }))}`;
    frame.addEventListener('load', () => {
      // The small delay lets Photopea finish booting after its page loads.
      setTimeout(() => { booted = true; handToEditor(); }, 1200);
    }, { once: true });

    try {
      const r = await fetch(url);
      if (!r.ok) throw new Error('the server refused the picture');
      bytes = await r.arrayBuffer();
    } catch (e) {
      toast('Could not load the picture for editing: ' + e.message, 'error');
      peaClose();
      return;
    } finally {
      pea.loading = false;
    }
    handToEditor();
  }

  function peaClose() {
    peaShiftTimers.forEach(clearTimeout);
    peaShiftTimers = [];
    setPeaBusy(false);
    const overlay = $('[data-pea]');
    if (overlay) overlay.hidden = true;
    const frame = peaFrame();
    if (frame) frame.src = 'about:blank';
    pea.open = false;
    pea.waitingSave = false;
    pea.saveBtn = null;
  }

  function peaSave(btn) {
    if (!pea.open) return;
    pea.waitingSave = true;
    pea.saveBtn = btn;
    if (btn) { btn.disabled = true; btn.textContent = 'SAVING…'; }
    // Ask Photopea to export the current document as a PNG; the bytes
    // arrive in the message listener below.
    peaFrame().contentWindow.postMessage(
      'app.activeDocument.saveToOE("png");', PEA_ORIGIN);
  }

  window.addEventListener('message', async (e) => {
    // Only Photopea's own messages, only while the overlay is open, and
    // only the binary reply to a save we asked for — its "done" strings
    // and progress notes fall through harmlessly.
    if (e.origin !== PEA_ORIGIN || !pea.open) return;
    // The sideways-slide report (see PEA_UNSLIDE): say it, once per open.
    if (typeof e.data === 'string' && e.data.startsWith('pd-pea-shift:')) {
      const px = e.data.slice('pd-pea-shift:'.length);
      console.info('Photopea had slid sideways by', px, 'px — put back');
      if (!pea.slideTold) {
        pea.slideTold = true;
        toast(`Photopea's screen had slid ${px} pixels to the left. It has been put back.`);
      }
      return;
    }
    if (!(e.data instanceof ArrayBuffer) || !pea.waitingSave) return;
    pea.waitingSave = false;
    const btn = pea.saveBtn;
    try {
      const fd = new FormData();
      fd.append('processed_id', String(pea.pid));
      fd.append('file', new Blob([e.data], { type: 'image/png' }), 'edited.png');
      const r = await fetch(`${API}/review/edited`, { method: 'POST', body: fd });
      const d = await r.json();
      if (!r.ok) { toast(d.detail || 'Could not save the edit.', 'error'); return; }
      toast(`Saved as ${d.label}. No generation was spent; the original `
            + `is still there as its own version.`);
      peaClose();
      if (lastDoor) {
        await openRange(lastDoor.start, lastDoor.end, lastDoor.status,
                        { quiet: true });
      }
    } catch (err) {
      toast('Could not save the edit: ' + err.message, 'error');
    } finally {
      // Every busy state leaves on every path.
      if (btn) { btn.disabled = false; btn.textContent = 'SAVE BACK AS NEW VERSION'; }
    }
  });

  // The edit bar — on the card AND in the zoom. Photopea replaced the
  // home-made heal brush entirely (owner's word, 2026-09-14: no second
  // tool he will not use when the better one is right there).
  function editBarHtml() {
    return `
      <div class="review-edit-bar">
        <button class="btn btn-ghost btn-tiny" data-action="pea-open"
                title="Open this version in Photopea — the full editor, in an overlay. Saving files it as a new lettered version.">
          🖌 EDIT IN PHOTOPEA</button>
        <span class="muted">free — no generation</span>
      </div>`;
  }

  // ── The honest colour bar ────────────────────────────────────────────
  // A master can be RGBA and still fully opaque — gpt-image-2 sometimes
  // paints its own background. Offering a colour then is a dead knob (the
  // owner set red and nothing happened). After the master loads, its
  // pixels are probed; a fully opaque one swaps the bar for one plain
  // sentence. Server-side the same probe now runs at generation time, so
  // this mostly matters for images made before that fix.
  function probeTransparency() {
    document.querySelectorAll('[data-poster-img]').forEach((imgEl) => {
      if (imgEl.dataset.alphaProbed) return;
      const pid = parseInt(imgEl.dataset.pid, 10);
      const t = current();
      if (!t) return;
      let v = null;
      t.images.forEach((img) => {
        versionsOf(img).forEach((cand) => {
          if (cand.processed_id === pid) v = cand;
        });
      });
      if (!v || !v.can_recolor) return;
      const run = () => {
        imgEl.dataset.alphaProbed = '1';
        try {
          const c = document.createElement('canvas');
          const w = Math.min(imgEl.naturalWidth || 64, 256);
          const h = Math.min(imgEl.naturalHeight || 64, 256);
          c.width = w; c.height = h;
          const ctx = c.getContext('2d');
          ctx.drawImage(imgEl, 0, 0, w, h);
          const data = ctx.getImageData(0, 0, w, h).data;
          let transparent = false;
          for (let i2 = 3; i2 < data.length; i2 += 4) {
            if (data[i2] < 255) { transparent = true; break; }
          }
          if (!transparent) {
            document.querySelectorAll(
              `.review-color[data-pid="${pid}"]`).forEach((bar) => {
              bar.innerHTML = '<span class="review-color-dead">This artwork '
                + 'has no see-through areas, so a background colour cannot '
                + 'change it. New generations made with Background = '
                + 'transparent will.</span>';
            });
          }
        } catch (e2) { /* a probe must never break the review */ }
      };
      if (imgEl.complete && imgEl.naturalWidth) run();
      else imgEl.addEventListener('load', run, { once: true });
    });
  }

  // ══════════════════════════════════════════════════════════════════════
  //  QUOTE POSTERS: pages of quotes (see the note at the top)
  // ══════════════════════════════════════════════════════════════════════

  // The renderer's own report, on the start screen: what it is doing, how
  // many it has finished, and the last error it hit.
  function showQuotesRunner(q) {
    const box = $('[data-quotes-runner]');
    if (!box) return;
    const r = q.runner || {};
    const parts = [];
    // The renderer's states in the owner's words, as on the Pipeline page
    // (admin_quotes_pipeline.js), and which kind of re-render it is (v338).
    const STATE = {
      'rendering': 'rendering new quotes',
      're-rendering': r.why === 'plain' ? 're-rendering, no highlight'
        : r.why === 'colour' ? 're-rendering, no plum or green'
        : r.why === 'red' ? 're-rendering, no light red'
        : r.why === 'signature' ? 're-rendering, new signature'
        : r.why === 'firstline' ? 're-rendering, first line in the same font' : 're-rendering one you sent back',
      'idle': 'finished everything it was given',
      'paused': 'paused',
      'error': 'stopped with an error',
      'waiting-for-engine': 'waiting for the engine to be copied in',
      'applying-package': 'reading a new quote package',
    };
    const fmt = (x) => (Number(x) || 0).toLocaleString('en-US');
    parts.push(r.state ? `Renderer: <b>${esc(STATE[r.state] || r.state)}</b>` : 'Renderer: no report yet');
    if (r.at) parts.push(`at ${esc(String(r.at).replace('T', ' '))}`);
    // Quotes of the list rendered at least once, ever; a re-render does not add to it.
    if (r.done != null) parts.push(r.total ? `${fmt(r.done)} of ${fmt(r.total)} quotes rendered so far` : `${fmt(r.done)} quotes rendered so far`);
    if (q.waiting_import != null) parts.push(`${Number(q.waiting_import) || 0} finished, not on the site yet`);
    if (r.needs_look) parts.push(`${Number(r.needs_look)} set aside by the engine (never shown)`);
    if (r.failed) parts.push(`${Number(r.failed)} failed in the engine`);
    parts.push(`${fmt(q.rerendering)} quote(s) being re-rendered (yours first, then the most popular)`);
    if (Number(q.parked)) parts.push(`${Number(q.parked)} set aside (old re-render limit)`);
    (q.no_look_left || []).forEach((f) => {
      parts.push(`<span class="error">No look left for quote ${esc(f.number)} (${esc(f.title)}) without `
        + `your ticks: its old ${PD.noun} is back, and the ticks of that re-render were taken off</span>`);
    });
    box.innerHTML = parts.join(' · ')
      + (q.storage_problem ? `<div class="error">${esc(q.storage_problem)}</div>` : '')
      + (r.state === 'error' && r.last_error
        ? `<pre class="quotes-runner-error">${esc(r.last_error)}</pre>` : '');
  }

  // White on the even places of the batch, Black on the odd ones; the other
  // way round while F has flipped the page. `flip` false = the normal
  // choice, whatever is on screen (SAVE, the warm-up of the next page).
  function quoteShown(i, flip = flipped) {
    const t = titles[i];
    const want = (i % 2 === 0) !== flip ? 'W' : 'B';
    return t.images.find((img) => img.variant === want) || t.images[0];
  }
  function colourLabel(img, v) {
    return `· ${img.variant === 'B' ? 'Black' : 'White'} · v${Number(v.attempt) || 1}`;
  }
  function quoteMark(t) {
    const d = t.images.map((img) => decisions.get(img.poster_id)).find(Boolean);
    return d ? d.action : '';
  }
  // A mark always sits on BOTH colours, so every count of this screen
  // that walks the pictures sees the quote as one decided thing.
  function setQuoteMark(t, action) {
    t.images.forEach((img) => {
      if (action) {
        decisions.set(img.poster_id, markFor(img.poster_id, action,
          action === 'unusable' ? 'dropped on the approve page' : ''));
      } else {
        decisions.delete(img.poster_id);
      }
    });
    saveDecisions();
  }
  function pageOf(i) { return Math.floor(i / perPage); }
  function pageCount() { return Math.max(1, Math.ceil(titles.length / perPage)); }
  function pagesNotKept() {
    const out = new Set();
    titles.forEach((t, i) => { if (!quoteMark(t)) out.add(pageOf(i)); });
    return out;
  }
  function goPage(p) {
    flipped = false;
    avoidOpen = null;
    const last = pageCount() - 1;
    index = Math.min(Math.max(0, p), last) * perPage;
    renderQuotes();
  }

  function renderQuotes() {
    if (!titles.length) return;
    const page = pageOf(Math.min(index, titles.length - 1));
    const from = page * perPage;
    index = from;
    rememberSeen(titles[from]);
    const jump = $('[data-review-jump]');
    if (jump) { jump.value = from + 1; jump.max = titles.length; }
    $('[data-review-total]').textContent = titles.length;
    const grid = $('[data-quotes-grid]');
    grid.innerHTML = titles.slice(from, from + perPage).map((t, k) => {
      const i = from + k;
      const img = quoteShown(i);
      const v = shownVersion(img);
      const m = quoteMark(t);
      const cls = m === 'approve' ? 'is-keep' : m === 'rerun' ? 'is-rerender'
        : m === 'unusable' ? 'is-drop' : '';
      const word = m === 'approve' ? 'KEEP' : m === 'rerun' ? 'RE-RENDER'
        : m === 'unusable' ? 'DROP' : 'not marked';
      const ticks = m === 'rerun' ? avoidCount(t) : 0;
      return `
        <figure class="quote-card ${cls}" data-quote-card="${i}">
          <img src="${esc(v.preview_url)}" alt="" loading="eager" data-quote-img>
          <figcaption>
            <span class="mono">${esc(t.external_id)}.</span> ${esc(t.title)}
            <span class="muted mono" data-quote-colour>${colourLabel(img, v)}</span>
            <span class="quote-mark mono">${word}</span>
            ${m === 'rerun' ? `<button type="button" class="btn btn-tiny avoid-open" data-avoid-open="${i}"
              title="What you dislike about this ${PD.noun}: this quote never gets it again">DISLIKES${ticks ? ` (${ticks})` : ''}</button>` : ''}
          </figcaption>
          ${m === 'rerun' && avoidOpen === i ? avoidPanelHtml(t) : ''}
        </figure>`;
    }).join('');
    placeAvoid();
    $('[data-quotes-page]').textContent = `page ${page + 1} of ${pageCount()}`;
    document.querySelectorAll('[data-action="quotes-mode"]').forEach((b) => {
      b.setAttribute('aria-pressed', String(b.dataset.mode === tickMode));
      b.classList.toggle('is-on', b.dataset.mode === tickMode);
    });
    const flipBtn = $('[data-action="quotes-flip"]');
    if (flipBtn) {
      flipBtn.setAttribute('aria-pressed', String(flipped));
      flipBtn.classList.toggle('is-on', flipped);
    }
    updateQuotesTally();
    warmPage(page);
  }

  // ── FLIP AND WARM-UP (owner, 2026-12-08) ─────────────────────────────
  // F swaps each card's picture IN PLACE: no redraw, no reload. It is
  // instant because warmPage() has already fetched the other colours of
  // this page, and the next page's pictures so a page turn is instant too.
  // Previews only (1200px); the browser keeps them (Cache-Control).
  const warmed = new Set();
  const warmHeld = [];               // keeps each request alive until done
  function warm(url) {
    if (!url || warmed.has(url)) return;
    warmed.add(url);
    const im = new Image();
    im.decoding = 'async';
    im.src = url;
    warmHeld.push(im);
    if (warmHeld.length > 60) warmHeld.shift();
  }
  function otherColour(i, flip) {
    const shown = quoteShown(i, flip);
    return titles[i].images.find((img) => img !== shown && img.variant !== shown.variant);
  }
  function warmUrls(page) {
    const urls = [];
    const from = page * perPage;
    for (let i = from; i < Math.min(from + perPage, titles.length); i += 1) {
      const other = otherColour(i, flipped);
      if (other) urls.push(shownVersion(other).preview_url);
    }
    // The next page opens unflipped (goPage), so its normal colours.
    const next = from + perPage;
    for (let i = next; i < Math.min(next + perPage, titles.length); i += 1) {
      urls.push(shownVersion(quoteShown(i, false)).preview_url);
    }
    return urls;
  }
  function warmPage(page) { warmUrls(page).forEach(warm); }

  function flipColours() {
    flipped = !flipped;
    document.querySelectorAll('[data-quote-card]').forEach((card) => {
      const i = Number(card.dataset.quoteCard);
      if (!titles[i]) return;
      const img = quoteShown(i);
      const v = shownVersion(img);
      const pic = card.querySelector('[data-quote-img]');
      if (pic && pic.getAttribute('src') !== v.preview_url) pic.src = v.preview_url;
      const label = card.querySelector('[data-quote-colour]');
      if (label) label.textContent = colourLabel(img, v);
    });
    const flipBtn = $('[data-action="quotes-flip"]');
    if (flipBtn) {
      flipBtn.setAttribute('aria-pressed', String(flipped));
      flipBtn.classList.toggle('is-on', flipped);
    }
    if (zoomAt !== null) showInZoom(zoomAt);
    warmPage(pageOf(index));
  }

  // ── THE ZOOM BOX (owner, 2026-12-08) ─────────────────────────────────
  // Middle-click a poster: it opens large, and the shared zoom
  // (image_zoom.js) is switched on at once, so the wheel zooms at the mouse
  // and a drag moves it. Esc, the middle button or a click beside it
  // closes the box. F flips the colour inside it and keeps the zoom.
  let zoomAt = null;                  // the quote's place in the batch
  const zoomBox = () => $('[data-quote-zoom]');
  const zoomImg = () => $('[data-quote-zoom-img]');
  function showInZoom(i) {
    const t = titles[i];
    const img = quoteShown(i);
    const v = shownVersion(img);
    const pic = zoomImg();
    if (pic.getAttribute('src') !== v.preview_url) pic.src = v.preview_url;
    $('[data-quote-zoom-caption]').textContent =
      `${t.external_id}. ${t.title} ${colourLabel(img, v)}`
      + '  ·  wheel zooms · drag moves · F flips · Esc closes';
  }
  function zoomOn() {
    if (zoomAt !== null && window.PDZoom && window.PDZoom.start) {
      window.PDZoom.start(zoomImg(), { onEnd: closeQuoteZoom });
    }
  }
  function openQuoteZoom(i) {
    if (!titles[i] || !zoomBox()) return;
    zoomAt = i;
    showInZoom(i);
    zoomBox().hidden = false;
    zoomOn();
  }
  function closeQuoteZoom() {
    if (zoomAt === null) return;
    zoomAt = null;
    zoomBox().hidden = true;
    if (window.PDZoom && window.PDZoom.isZoomed()) window.PDZoom.reset();
  }

  function updateQuotesTally() {
    const n = { approve: 0, rerun: 0, unusable: 0 };
    titles.forEach((t) => { const m = quoteMark(t); if (m) n[m] = (n[m] || 0) + 1; });
    const notKept = pagesNotKept().size;
    $('[data-review-tally]').innerHTML =
      `${n.approve} quotes kept (both colours) · ${n.rerun} re-render · ${n.unusable} drop · `
      + (notKept
        ? `<span class="review-tally-bare">${notKept} PAGE${notKept === 1 ? '' : 'S'} NOT KEPT YET</span>`
        : '<span class="review-tally-done">every page kept</span>');
    const save = $('[data-action="review-commit"]');
    if (save) {
      save.innerHTML = 'SAVE&nbsp;&amp;&nbsp;RELEASE'
        + (notKept ? ` <span class="mono">· ${notKept} page${notKept === 1 ? '' : 's'} not kept</span>` : '');
    }
  }

  // KEEP THIS PAGE: every quote on it with no mark is kept; RE-RENDER and
  // DROP marks stay. Then the next page. A kept page can be reopened and
  // changed until SAVE AND RELEASE.
  function keepPage() {
    const from = pageOf(index) * perPage;
    titles.slice(from, from + perPage).forEach((t) => {
      if (!quoteMark(t)) setQuoteMark(t, 'approve');
    });
    if (pageOf(index) < pageCount() - 1) {
      goPage(pageOf(index) + 1);
    } else {
      renderQuotes();
      if (window.toast) window.toast('Last page. Press SAVE & RELEASE when you are done.');
    }
  }

  function clickQuote(i) {
    const t = titles[i];
    if (!t) return;
    setQuoteMark(t, quoteMark(t) === tickMode ? '' : tickMode);
    // A new RE-RENDER mark opens its tick menu at once (ticking is
    // optional); unmarking closes it.
    if (quoteMark(t) === 'rerun') openAvoid(i);
    else if (avoidOpen === i) avoidOpen = null;
    renderQuotes();
  }

  // ── DISLIKES: AVOID PER QUOTE (owner, 2026-12-08) ───────────────────
  // On a RE-RENDER mark he ticks what he dislikes about that poster; that
  // quote never gets it again (per quote only, never site-wide). The menu
  // is the poster's own parts (the engine's plain names), what the quote
  // already avoids, and MORE: everything the engine can avoid. The whole
  // list rides on the mark (`avoid`) to SAVE; the server keeps it for the
  // renderer. A mark whose menu never loaded sends no list: it stays as is.
  let avoidOpen = null;                 // the quote's place in the batch
  let avoidMore = false;
  let avoidMenu = null;                 // the engine's menu, once a page
  const lookCache = new Map();          // quote number -> {parts, avoided} | 'loading' | 'error'
  const quoteKey = (t) => String(t.external_id);
  function quoteDecision(t) { return decisions.get(t.images[0].poster_id); }
  function avoidSet(t) {
    const d = quoteDecision(t);
    if (d && Array.isArray(d.avoid)) return new Set(d.avoid);
    const look = lookCache.get(quoteKey(t));
    return new Set(look && look.avoided ? look.avoided : []);
  }
  function avoidCount(t) { return avoidSet(t).size; }
  function setAvoid(t, set) {
    t.images.forEach((img) => {
      const d = decisions.get(img.poster_id);
      if (d && d.action === 'rerun') d.avoid = [...set];
    });
    saveDecisions();
  }
  function menuName(token) {
    const m = (avoidMenu || []).find((x) => x.token === token);
    return m ? `${m.part}: ${m.name}` : token;
  }
  function tickRow(token, label, on) {
    return `<label class="avoid-row"><input type="checkbox" data-avoid-token="${esc(token)}"${on ? ' checked' : ''}>
      ${esc(label)}</label>`;
  }
  function avoidPanelHtml(t) {
    const look = lookCache.get(quoteKey(t));
    const head = '<div class="avoid-head">What don’t you like? <span class="muted">(optional · this quote only)</span></div>';
    // MORE / LESS lives in the foot, never in the scrolling list: a pressed
    // .btn moves down 1px, which made the list overflow, a scrollbar squeeze
    // the rows onto two lines, and MORE slide out from under the mouse
    // before the click (owner 2026-12-09, v329: "it refuses to show more").
    const foot = (more) => '<div class="avoid-foot"><button type="button" class="btn btn-tiny" data-avoid-done>DONE</button>'
      + (more ? ` <button type="button" class="btn btn-tiny avoid-more" data-avoid-more>${avoidMore ? 'LESS' : 'MORE…'}</button>` : '')
      + ' <span class="muted">Esc or Enter closes</span></div>';
    if (!look || look === 'loading') {
      return `<div class="avoid-panel" data-avoid-panel>${head}<div class="muted">loading…</div>${foot(false)}</div>`;
    }
    if (look === 'error') {
      return `<div class="avoid-panel" data-avoid-panel>${head}<div class="error">Could not load this ${PD.noun}’s
        parts. It will still be re-rendered, with no new dislikes.</div>${foot(false)}</div>`;
    }
    const on = avoidSet(t);
    const shown = new Set();
    let html = '';
    if (look.parts.length) {
      html += `<div class="avoid-sec">This ${PD.noun} uses</div>`;
      look.parts.forEach((p) => {
        shown.add(p.token);
        // The menu's wording wins: a poster made before a label changed keeps
        // the old words in its stored look_parts (engine note, 2026-12-09).
        const now = (avoidMenu || []).find((x) => x.token === p.token);
        // The key-word row names the word, so it can be found by looking
        // at the poster (owner 2026-12-09: "how am I supposed to find it").
        const kw = p.token === 'group:highlight' && (look.keywords || []).length
          ? ` ${look.keywords.map((w) => `“${w}”`).join(' and ')}` : '';
        html += tickRow(p.token, `${p.part}${kw}: ${now ? now.name : p.name}`, on.has(p.token));
      });
    }
    const older = [...on].filter((tok) => !shown.has(tok));
    if (older.length) {
      html += '<div class="avoid-sec">Already avoided on this quote</div>';
      older.forEach((tok) => { shown.add(tok); html += tickRow(tok, menuName(tok), true); });
    }
    const menu = (avoidMenu || []).filter((m) => !shown.has(m.token));
    if (menu.length) {
      if (avoidMore) {
        let part = '';
        menu.forEach((m) => {
          if (m.part !== part) { part = m.part; html += `<div class="avoid-sec">${esc(part)}</div>`; }
          html += tickRow(m.token, m.name, on.has(m.token));
        });
      }
    }
    return `<div class="avoid-panel" data-avoid-panel>${head}<div class="avoid-list">${html}</div>${foot(menu.length > 0)}</div>`;
  }
  // Beside the poster, not over it (owner, 2026-12-09), on the side with room;
  // over the card only when neither side has room.
  function placeAvoid() {
    const panel = document.querySelector('[data-avoid-panel]');
    const card = panel && panel.closest('[data-quote-card]');
    if (!card) return;
    const r = card.getBoundingClientRect();
    const grid = card.parentElement.getBoundingClientRect();
    const need = panel.offsetWidth + 10;
    const right = document.documentElement.clientWidth - r.right;
    const left = r.left - grid.left;
    panel.dataset.side = right >= need ? 'right' : left >= need ? 'left' : 'over';
  }
  function refreshAvoid() {
    const i = avoidOpen;
    const card = i === null ? null : document.querySelector(`[data-quote-card="${i}"]`);
    const panel = card && card.querySelector('[data-avoid-panel]');
    if (panel && titles[i]) {
      const keep = (panel.querySelector('.avoid-list') || {}).scrollTop || 0;
      panel.outerHTML = avoidPanelHtml(titles[i]);
      const list = card.querySelector('.avoid-list');
      if (list) list.scrollTop = keep;
      placeAvoid();
    }
  }
  async function openAvoid(i) {
    const t = titles[i];
    if (!t) return;
    avoidOpen = i;
    avoidMore = false;
    const k = quoteKey(t);
    if (lookCache.has(k) && lookCache.get(k) !== 'error') return;
    lookCache.set(k, 'loading');
    try {
      const ids = t.images.map((img) => shownVersion(img).processed_id).join(',');
      const r = await fetch(`${API}/quotes/look?ids=${encodeURIComponent(ids)}`);
      if (!r.ok) throw new Error(String(r.status));
      const d = await r.json();
      lookCache.set(k, { parts: d.parts || [], avoided: d.avoided || [], keywords: d.keywords || [] });
      if (!avoidMenu && Array.isArray(d.menu)) avoidMenu = d.menu;
      // The list starts as the quote's own, so SAVE sends it whole.
      if (quoteMark(t) === 'rerun' && !Array.isArray((quoteDecision(t) || {}).avoid)) {
        setAvoid(t, new Set(d.avoided || []));
      }
    } catch (e) {
      lookCache.set(k, 'error');
    }
    refreshAvoid();
  }
  function closeAvoid() {
    if (avoidOpen === null) return;
    avoidOpen = null;
    renderQuotes();
  }
  // The dislikes menu and its button never mark or unmark the poster.
  function avoidClick(e) {
    const opener = e.target.closest('[data-avoid-open]');
    if (!opener && !e.target.closest('[data-avoid-panel]')) return false;
    // A double-click is two clicks, and on a toggle the second undoes the
    // first: MORE opened and shut at once (owner 2026-12-09, "it refuses to
    // show more"). Only the first click of a burst counts.
    if (e.detail > 1) return true;
    if (opener) {
      const i = Number(opener.dataset.avoidOpen);
      if (avoidOpen === i) closeAvoid();
      else { openAvoid(i); renderQuotes(); }
    } else if (e.target.closest('[data-avoid-done]')) closeAvoid();
    else if (e.target.closest('[data-avoid-more]')) { avoidMore = !avoidMore; refreshAvoid(); }
    return true;
  }
  function tickAvoid(t, token, on) {
    const set = avoidSet(t);
    if (on) set.add(token); else set.delete(token);
    setAvoid(t, set);
  }

  function quotesKey(e) {
    const K = window.PDKeys.matches;
    // The zoom box has the keyboard: only F and Esc, so a 9 pressed while
    // looking closely cannot keep a page behind it.
    if (zoomAt !== null) {
      if (e.key === 'Escape') closeQuoteZoom();
      else if (e.key.toLowerCase() === 'f') flipColours();
      e.preventDefault();
      return;
    }
    if (avoidOpen !== null && (e.key === 'Escape' || e.key === 'Enter')) {
      closeAvoid();
      e.preventDefault();
      return;
    }
    if (e.key === 'ArrowRight' || e.code === 'Numpad6') { goPage(pageOf(index) + 1); e.preventDefault(); return; }
    if (e.key === 'ArrowLeft' || e.code === 'Numpad4') { goPage(pageOf(index) - 1); e.preventDefault(); return; }
    if (K(e, reviewKeys.keep)) { keepPage(); e.preventDefault(); return; }
    if (K(e, reviewKeys.rerun)) { tickMode = 'rerun'; renderQuotes(); e.preventDefault(); return; }
    if (e.key.toLowerCase() === 'u') { tickMode = 'unusable'; renderQuotes(); e.preventDefault(); return; }
    // After the dashboard's keys: a decision key he sets to F wins.
    if (e.key.toLowerCase() === 'f') { flipColours(); e.preventDefault(); return; }
    if (e.key.toLowerCase() === 'c') {
      const from = pageOf(index) * perPage;
      titles.slice(from, from + perPage).forEach((t) => setQuoteMark(t, ''));
      renderQuotes();
      e.preventDefault();
    }
  }

  if (quotesMode) {
    // The single-title parts of the stage have nothing to show here.
    document.querySelectorAll('.review-head, [data-review-pair], .review-actions, .review-keys:not(.quotes-keys)')
      .forEach((el) => { el.hidden = true; });
    const pp = $('[data-quotes-per-page]');
    if (pp) {
      pp.value = String(perPage);
      pp.addEventListener('change', () => {
        const first = pageOf(index) * perPage;
        perPage = Number(pp.value) || 6;
        flipped = false;
        avoidOpen = null;
        try { localStorage.setItem(PER_PAGE_KEY, String(perPage)); } catch (e) { /* convenience only */ }
        index = first;
        renderQuotes();
      });
    }
    document.addEventListener('click', (e) => {
      if (e.target.closest('[data-quote-zoom-close]')) { closeQuoteZoom(); return; }
      if (avoidClick(e)) return;
      const card = e.target.closest('[data-quote-card]');
      if (card) clickQuote(Number(card.dataset.quoteCard));
    });
    document.addEventListener('change', (e) => {
      const box = e.target.closest('[data-avoid-token]');
      if (!box || avoidOpen === null || !titles[avoidOpen]) return;
      const t = titles[avoidOpen];
      tickAvoid(t, box.dataset.avoidToken, box.checked);
      const btn = document.querySelector(`[data-avoid-open="${avoidOpen}"]`);
      const n = avoidCount(t);
      if (btn) btn.textContent = `DISLIKES${n ? ` (${n})` : ''}`;
    });
    // The middle button: on a poster it opens the zoom box (and never the
    // browser's autoscroll); while the box is open it closes it. In the
    // box, image_zoom.js sees the press first and ends its zoom.
    document.addEventListener('mousedown', (e) => {
      if (e.button !== 1) return;
      if (zoomAt !== null) { e.preventDefault(); closeQuoteZoom(); return; }
      const card = e.target.closest('[data-quote-card]');
      if (!card) return;
      e.preventDefault();
      openQuoteZoom(Number(card.dataset.quoteCard));
    });
    // image_zoom.js ends its zoom on a resize; the box stays, so start it
    // again (that listener runs first: image_zoom.js loads first).
    window.addEventListener('resize', () => { if (zoomAt !== null) zoomOn(); });
  }

  // ── Events ───────────────────────────────────────────────────────────────

  document.addEventListener('click', async (e) => {
    const pick = e.target.closest('[data-pick-version]');
    if (pick) {
      pickVersion(parseInt(pick.dataset.poster, 10),
                  parseInt(pick.dataset.pickVersion, 10));
      return;
    }
    const pickP = e.target.closest('[data-pick-painting]');
    if (pickP) {
      pickPainting(parseInt(pickP.dataset.poster, 10),
                   parseInt(pickP.dataset.pickPainting, 10));
      return;
    }

    const pickOwn = e.target.closest('[data-review-pick]');
    if (pickOwn) {
      openOwnPicture(Number(pickOwn.dataset.reviewPick));
      return;
    }

    const el = e.target.closest('[data-action], [data-img-action]');
    // A click on a picture no longer opens anything: the full-screen
    // compare was removed in v309 (owner: "i dont use it"). Pictures zoom
    // in place with the middle button instead (image_zoom.js).
    if (!el) return;

    const imgAction = el.dataset.imgAction;
    if (imgAction) {
      if (imgAction === 'eyedrop') {
        startEyedrop(parseInt(el.dataset.pid, 10), el.dataset.stop);
        return;
      }
      if (imgAction === 'color-reset') {
        setColor(parseInt(el.dataset.pid, 10), defaultBackground);
        return;
      }
      if (imgAction === 'sig-left' || imgAction === 'sig-right') {
        throwSignature(parseInt(el.dataset.pid, 10),
                       imgAction === 'sig-left' ? 'left' : 'right');
        return;
      }
      if (imgAction === 'sig-flip') {
        flipSignature(parseInt(el.dataset.pid, 10));
        return;
      }
      if (imgAction === 'sig-reset') {
        resetSignature(parseInt(el.dataset.pid, 10));
        return;
      }
      if (imgAction === 'sky') {
        toggleSky(parseInt(el.dataset.poster, 10));
        return;
      }
      toggleDecision(parseInt(el.dataset.poster, 10), imgAction);
      return;
    }

    switch (el.dataset.action) {
      case 'quotes-mode':
        tickMode = el.dataset.mode === 'unusable' ? 'unusable' : 'rerun';
        renderQuotes();
        break;
      case 'quotes-prev-page': goPage(pageOf(index) - 1); break;
      case 'quotes-next-page': goPage(pageOf(index) + 1); break;
      case 'quotes-keep-page': keepPage(); break;
      case 'quotes-flip': flipColours(); break;
      case 'review-day':
        await openRange(el.dataset.date, el.dataset.date, 'pending');
        break;
      case 'review-all':
        await openRange('', '', 'pending');
        break;
      case 'review-batch-save': {
        // Saved for THIS project only, the same scope the Settings page
        // saves at (admin_pipeline.js saveGroup).
        const bsEl = $('[data-review-batch-size]');
        const st = $('[data-review-batch-status]');
        const v = Math.max(0, Math.floor(Number(bsEl && bsEl.value)));
        if (!Number.isFinite(v)) { if (st) st.textContent = 'Type a whole number.'; break; }
        try {
          const r = await fetch('/admin/pipeline/api/settings', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ settings: { review_batch_size: v }, scope: 'project' }),
          });
          const d = await r.json().catch(() => ({}));
          if (!r.ok) throw new Error(d.detail || r.status);
          if (st) st.textContent = v ? `Saved: ${v} quotes per batch.` : 'Saved: every quote waiting at once.';
          await loadDates();
        } catch (e) {
          if (st) st.textContent = 'Not saved: ' + e.message;
        }
        break;
      }
      case 'review-start':
        await openRange(startEl.value, endEl.value, 'pending');
        break;
      case 'variant-delete': {
        if (!confirm('Delete this edited version and its files?\n\n'
                   + 'The paid generations are untouched — this only '
                   + 'removes the lettered edit.')) return;
        try {
          const r = await fetch(`${API}/review/variant/delete`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ processed_id: Number(el.dataset.pid) }),
          });
          const d = await r.json();
          if (!r.ok) { toast(d.detail || 'Could not delete.', 'error'); break; }
          toast(`Deleted ${d.label}.`);
          if (lastDoor) {
            await openRange(lastDoor.start, lastDoor.end, lastDoor.status,
                            { quiet: true });
          }
        } catch (err) {
          toast('Could not delete: ' + err.message, 'error');
        }
        break;
      }
      case 'pea-open':  await peaOpen(); break;
      case 'pea-save':  peaSave(el); break;
      case 'pea-unslide': peaUnslide(); break;
      case 'pea-close':
        if (!confirm('Close the editor? Anything not saved back is lost.')) return;
        peaClose();
        break;
      case 'review-reruns':
        await openRange('', '', 'rerun');
        break;
      case 'review-held':
        if (!(await openRange('', '', 'held'))) await loadDates();
        break;
      case 'review-reedit':
        if (!(await openRange('', '', 'reedit'))) await loadDates();
        break;
      case 'review-prev':    move(-1); break;
      case 'review-next':    move(1);  break;
      case 'review-next-unmarked': moveToNextUnmarked(); break;
      case 'review-clear-marks': clearTitleMarks(); break;
      // SAVE ONLY WHAT I MARKED — for stopping part-way through a batch.
      // Pictures with no mark are NOT released; they stay waiting.
      case 'review-save-marked': {
        if (quotesMode) {
          const notKept = pagesNotKept().size;
          if (!confirm('Save only what you have marked?'
              + (notKept ? `\n\n${notKept} page(s) are not kept. Quotes with no mark are NOT released; they wait for the next batch.` : ''))) return;
          await commit();
          break;
        }
        const bare = unmarkedCount();
        if (!confirm(
            `Save only what you have marked?\n\n`
            + (mode === 'reedit'
                ? `${releasedCount()} images you kept are NOT uploaded: download them on the title search.`
                : `${releasedCount()} images you kept will go to the upload queue.`)
            + (leftCount()
                ? (mode === 'held'
                    ? `\n${leftCount()} stay in the Photoshop queue.`
                    : `\n${leftCount()} go to the Photoshop queue.`)
                : '')
            + (bare ? `\n${bare} image(s) have no mark. They are NOT released `
                    + `and stay waiting for the next batch.` : ''))) return;
        await commit();
        break;
      }
      case 'review-exit':
        if (!confirm('Leave without saving? Nothing in this range will be released.')) return;
        showPicker(true);
        // A deliberate CLOSE means "show me the picker next time". Only an
        // INTERRUPTED session auto-resumes — that is what lets the memory
        // tell "I chose to leave" from "I was pulled away". The position
        // itself stays remembered for when a door is opened by hand.
        lastDoor = null;
        try {
          const seen = readSeen();
          if (seen) {
            seen.door = null;
            localStorage.setItem(LAST_SEEN_KEY, JSON.stringify(seen));
          }
        } catch (e) { /* a blocked store must never break the screen */ }
        await loadDates();
        break;
      case 'review-commit': {
        if (quotesMode) {
          // The same rule as below, counted in PAGES: every page kept
          // (or every quote on it marked) before the batch is saved.
          const notKept = [...pagesNotKept()].sort((a, b) => a - b);
          if (notKept.length) {
            goPage(notKept[0]);
            $('[data-review-commit-status]').textContent =
              `not saved — ${notKept.length} page${notKept.length === 1 ? ' is' : 's are'} not kept yet. `
              + `Showing the first one. Press KEEP THIS PAGE (9), or use SAVE ONLY WHAT I MARKED.`;
            break;
          }
          await commit();
          break;
        }
        // SAVE & RELEASE only saves a batch where every picture has a
        // mark (owner, 2026-09-28). Otherwise it says how many are bare and
        // shows the first one, so nothing can slip through by being missed.
        const bare = unmarkedCount();
        if (bare) {
          const at = firstUnmarkedIndex();
          if (at >= 0) { index = at; render(); }
          $('[data-review-commit-status]').textContent =
            `not saved — ${bare} picture${bare === 1 ? ' has' : 's have'} no mark yet. `
            + `Showing the first one. Mark each with KEEP, RERUN, UNUSABLE or `
            + `LEAVE FOR PHOTOSHOP, or use SAVE ONLY WHAT I MARKED.`;
          if (window.toast) window.toast(`${bare} not marked yet — showing the first one.`);
          break;
        }
        await commit();
        break;
      }
    }
  });

  // ── THE KEYS ─────────────────────────────────────────────────────────
  // One key per decision, and they work whether or not the zoom is open.
  // The owner asked for a RERUN shortcut; giving only that one would have
  // left the screen half keyboard-driven, which is worse than neither.
  document.addEventListener('keydown', (e) => {
    if (stage.hidden) return;
    // The USE MY OWN PICTURE dialog has the keyboard: a U or a 9 typed
    // while it is open must not mark the picture behind it.
    if (window.AdminPick && window.AdminPick.isOpen()) return;
    if (e.target.matches('input, textarea, select')) return;
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    if (quotesMode) { quotesKey(e); return; }

    if (e.key === 'Escape') {
      if (eyedropFor !== null) {
        document.querySelectorAll('.is-picking').forEach(
          (el) => el.classList.remove('is-picking'));
        eyedropFor = null;
        e.preventDefault();
        return;
      }
      return;
    }
    if (e.key === 'ArrowRight') { move(1);  e.preventDefault(); return; }
    if (e.key === 'ArrowLeft')  { move(-1); e.preventDefault(); return; }
    // Number pad 6 and 4 MOVE, with Num Lock on or off (owner, 2026-10-29).
    // With Num Lock on they send "6" and "4", which a decision key or a
    // version digit would otherwise take — REDO STEP 2 sat on 6 until
    // v284. The top-row 4 and 6 still pick versions.
    if (e.code === 'Numpad6') { move(1);  e.preventDefault(); return; }
    if (e.code === 'Numpad4') { move(-1); e.preventDefault(); return; }

    // THE DECISION KEYS, from the dashboard. Checked BEFORE the version
    // digits below, because the defaults ARE digits (7 / 8 / 9): handled
    // after, 7 would pick "generation 7" instead of rerunning. Generations
    // are still one digit or V away for every other number.
    const K = window.PDKeys.matches;
    if (K(e, reviewKeys.rerun))     { decideThisTitle('rerun');     e.preventDefault(); return; }
    if (K(e, reviewKeys.photoshop)) { decideThisTitle('photoshop'); e.preventDefault(); return; }
    if (K(e, reviewKeys.keep))      { decideThisTitle('approve');   e.preventDefault(); return; }
    // REDO STEP 2 sits on 3 (v284), where version 3 lives. A digit key for
    // it answers on the NUMBER PAD only, so the top-row digit still picks
    // that version — the same split as 4 and 6 above (v287).
    const topRowDigit = /^[0-9]$/.test(String(reviewKeys.step2).trim())
      && /^Digit/.test(e.code || '');
    if (step2On && !topRowDigit && K(e, reviewKeys.step2)) {
      decideThisTitle('step2'); e.preventDefault(); return;
    }
    // * (number pad, or Shift+8) jumps to the next design not marked yet.
    // After the decision keys, so a key he sets to * on the dashboard wins.
    if (e.key === '*') { moveToNextUnmarked(); e.preventDefault(); return; }

    if (e.key >= '1' && e.key <= '9') {
      pickVersionByNumber(Number(e.key));
      e.preventDefault();
      return;
    }

    // THROW THE MARK TO ONE SIDE. Checked BEFORE the fixed letter keys
    // below, because these two are editable and he may well set one of them
    // to a letter. Handled first, the setting always wins; handled after,
    // setting the left key to "k" would silently keep approving instead.
    if (e.key === sigKeys.left || e.key === sigKeys.right) {
      const cur = current();
      if (cur) {
        cur.images.forEach((img) => {
          const v = shownVersion(img);
          if (v && v.signature) {
            throwSignature(v.processed_id,
                           e.key === sigKeys.left ? 'left' : 'right');
          }
        });
        e.preventDefault();
        return;
      }
    }

    const t = current();
    switch (e.key.toLowerCase()) {
      // RERUN, KEEP and LEAVE FOR PHOTOSHOP are the dashboard's keys, above.
      case 'u': decideThisTitle('unusable'); e.preventDefault(); break;
      case 'c': clearTitleMarks();           e.preventDefault(); break;
      case 'v': stepVersion();               e.preventDefault(); break;
      case 'b':
        if (t && t.images.length) flipSignature(shownVersion(t.images[0]).processed_id);
        e.preventDefault();
        break;
      case 'e':
        if (t && t.images.length) {
          const v = shownVersion(t.images[0]);
          // E sets the TOP colour (the sky, the usual one); Shift+E the BOTTOM.
          if (v.can_recolor) startEyedrop(v.processed_id, e.shiftKey ? 'bottom' : 'top');
        }
        e.preventDefault();
        break;
      default: break;
    }
  });

  async function commit() {
    const status = $('[data-review-commit-status]');
    // A second SAVE (a double click, or Enter while saving) would send every
    // decision again from the top while the first is still going (site
    // audit, 2026-10-29). One save at a time; commitBusy is the same flag
    // that arms the leave-page prompt, and every exit below clears it.
    if (commitBusy) return;
    if (!titles.length) { status.textContent = 'nothing loaded'; return; }
    status.textContent = 'saving…';

    // Send a decision for every poster the admin MARKED, and nothing else.
    // The server never infers "approved" from absence, and since v244
    // neither does this screen (see the note above imageFate). Unmarked
    // images are simply not sent and keep waiting.
    //
    // `processed_id` is the generation ON SCREEN, which is what makes
    // choosing v2 mean anything. The server moves is_current to whichever
    // one arrives here.
    const payload = { decisions: [] };
    const sentPosters = new Set();
    titles.forEach((t, ti) => t.images.forEach((img) => {
      // QUOTE POSTERS: the colour on screen carries the mark; the server
      // gives the other colour the same decision (app/quotes.py).
      // Always the NORMAL colour (false), never what F shows: a flip is a
      // look and must not change what is sent.
      if (quotesMode && img !== quoteShown(ti, false)) return;
      // 'unmarked' is not sent and stays waiting. 'left' (marked
      // LEAVE FOR PHOTOSHOP) IS sent from the normal doors, as a 'hold'
      // decision: the server moves it into its own queue, so it stops
      // taking up a place in the next batch (owner, 2026-09-27). In the
      // Photoshop door itself 'left' is already where it belongs, so
      // nothing is sent for it.
      const fate = imageFate(t, img);
      if (fate === 'unmarked') return;
      if (fate === 'left' && mode === 'held') return;
      const d = decisions.get(img.poster_id);
      const v = shownVersion(img);
      // REDO STEP 2 is sent on the painting in the middle, which the server
      // flattens as it is — so picking v2 under it redoes step 2 from v2.
      const base = (fate !== 'left' && d && d.action === 'step2')
        ? shownPainting(img) : null;
      sentPosters.add(img.poster_id);
      payload.decisions.push({
        processed_id: (base || v).processed_id,
        action: fate === 'left' ? 'hold' : d.action,
        reason: d ? d.reason : '',
        // SKY GRADIENT (v288): which prompt this REDO STEP 2 is sent.
        sky: !!(d && d.action === 'step2' && fate !== 'left' && d.sky),
        // Sent with every decision. A poster whose colour you never touched
        // still needs one recorded, and "the one showing on screen" is what
        // you approved by pressing KEEP without changing it.
        background_color: v.can_recolor ? colorFor(v) : '',
        // Where this poster's signature goes. Sent with every decision for
        // the same reason the colour is: a signature you never moved still
        // needs a placement recorded.
        signature: v.signature ? sigFor(v) : null,
        // QUOTES (v326): the quote's whole dislikes list on a RE-RENDER;
        // left out when its menu never loaded (the list stays as it is).
        avoid: d && d.action === 'rerun' && fate !== 'left' && Array.isArray(d.avoid) ? d.avoid : undefined,
      });
    }));

    // ── SENT IN CHUNKS, SO THE PROGRESS IS REAL ────────────────────────
    //
    // Approving is not instant and now it is honest about why: for a gated
    // project this is where the 4000-pixel print file is BUILT, with the
    // colour and the signature in one encode, and then uploaded to the
    // Storage Box. That is a second or two of work plus an upload, per
    // poster (MEASURED 2026-09-09: 1.5s of image work on this machine).
    //
    // The counter is the browser's own — it knows how many it has sent and
    // had answered — rather than a guess at a percentage. A progress bar
    // that is not counting anything real is the thing the owner explicitly
    // did not want.
    const CHUNK = 5;
    const all = payload.decisions;
    const tally = { approved: 0, held: 0, rerun: 0, unusable: 0, withdrawn: 0,
                    files_removed: 0, step2: 0, painting_kept_back: 0,
                    step2_off: 0, other_project: 0, parked: 0 };
    // From here until the save ends, leaving the page costs unsent work —
    // so the browser's own "leave site?" prompt is armed (commitBusy), and
    // a running tally is written down so a cut-short save can explain
    // itself the next time the screen opens.
    commitBusy = true;
    writeCut(0, all.length);
    try {
      for (let i = 0; i < all.length; i += CHUNK) {
        const part = all.slice(i, i + CHUNK);
        status.textContent =
          `saving ${Math.min(i + part.length, all.length)} of ${all.length}…`;
        const r = await fetch(`${API}/review/decide`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ decisions: part }),
        });
        const d = await r.json();
        if (!r.ok) {
          // STOPS HERE, AND SAYS WHERE. Everything before this chunk is
          // already saved on the server, so telling you how far it got is
          // the difference between "try again" and "try again from where".
          // The cut record keeps the same numbers, so the banner tells the
          // same story if he only comes back tomorrow.
          status.textContent =
            `stopped after ${i} of ${all.length} — ${d.detail || 'failed'}`;
          writeCut(i, all.length);
          await loadDates();
          return;
        }
        writeCut(Math.min(i + part.length, all.length), all.length);
        tally.approved += d.approved || 0;
        tally.held += d.held || 0;
        tally.withdrawn += d.withdrawn || 0;
        tally.rerun += d.rerun || 0;
        tally.unusable += d.unusable || 0;
        tally.step2 += d.step2 || 0;
        tally.painting_kept_back += d.painting_kept_back || 0;
        tally.step2_off += d.step2_off || 0;
        tally.other_project += d.other_project || 0;
        tally.files_removed += d.files_removed || 0;
        tally.parked += d.parked || 0;
      }
      const d = tally;
      const stillHeld = mode === 'held' ? leftCount() : 0;
      if (quotesMode) {
        status.textContent =
          `saved — ${d.approved} ${PD.nouns} released (both colours of each kept quote), `
          + `${d.rerun} quote(s) sent back for a new look, ${d.unusable} ${PD.nouns} dropped`
          + (d.withdrawn ? ` · ${d.withdrawn} skipped (gone meanwhile)` : '')
          + (d.other_project ? ` · ${d.other_project} skipped: another project` : '');
      } else
      status.textContent =
        `saved — ${d.approved} released, ${d.rerun} queued to ${step2On ? 'repaint' : 'regenerate'}, ${d.unusable} retired`
        + (d.step2 ? ` · ${d.step2} sent back to step 2` : '')
        + (d.held ? ` · ${d.held} moved to the Photoshop queue` : '')
        // A picture taken off its title while this screen was open (USE MY
        // OWN PICTURE or RETIRE elsewhere): its painting is never decided.
        + (d.withdrawn ? ` · ${d.withdrawn} skipped because the picture was replaced or retired meanwhile` : '')
        // Refused by the server (v287): a painting is never released while
        // step 2 is on, and REDO STEP 2 means nothing while it is off.
        + (d.painting_kept_back ? ` · ${d.painting_kept_back} NOT released: only a painting, and step 2 is on` : '')
        + (d.step2_off ? ` · ${d.step2_off} not sent to step 2: step 2 is off` : '')
        + (d.other_project ? ` · ${d.other_project} skipped: they belong to another project` : '')
        + (stillHeld ? ` · ${stillHeld} still in the Photoshop queue` : '')
        + (d.files_removed
            ? ` · ${d.files_removed} old file(s) deleted from the archive` : '');
      // Every mark is forgotten, LEAVE FOR PHOTOSHOP included. Until v238
      // that one mark was kept in this browser, because the browser was the
      // only thing that knew the image had been left. The server records it
      // now ('held'), with the version it was on as the current one, so a
      // copy here would be a second record of the same fact.
      decisions = new Map();
      saveDecisions();
      // A tick is for ONE redo. The picture comes back with its new step 2
      // version and the box empty, as every other picture starts.
      skyWanted = new Set();
      // A version picked on a picture that was NOT sent (still waiting in
      // the Photoshop door) is remembered, as it always was.
      chosen = new Map([...chosen].filter(([pid]) => !sentPosters.has(pid)));
      chosenPainting = new Map(
        [...chosenPainting].filter(([pid]) => !sentPosters.has(pid)));
      saveChosen();
      clearCut();           // finished cleanly: nothing to explain later
      // A save from the batched door ends that batch, so the next one is
      // picked afresh — that is where waiting repaints join. A save from
      // the Photoshop or reruns door leaves it alone.
      if (mode === 'pending' && lastDoor && !lastDoor.start && !lastDoor.end) {
        writeBatch([]);
      }
      // A finished save ends the sitting, so there is no "where I was" to
      // walk back into — the next visit opens on the picker.
      lastDoor = null;
      try {
        const seen = readSeen();
        if (seen) {
          seen.door = null;
          localStorage.setItem(LAST_SEEN_KEY, JSON.stringify(seen));
        }
      } catch (e) { /* a blocked store must never break the screen */ }
      showPicker(true);
      await loadDates();
      showCutNoteIfAny();   // hides the banner now that the save completed
    } catch (err) {
      status.textContent = 'failed: ' + err.message;
    } finally {
      commitBusy = false;   // every exit disarms the leave-page prompt
    }
  }

  // ── Leaving mid-save gets a hold-on prompt ───────────────────────────
  // Armed ONLY while SAVE AND RELEASE is running. Everything already sent
  // is safe on the server; the prompt exists for the part that is not yet.
  let commitBusy = false;
  window.addEventListener('beforeunload', (e) => {
    if (!commitBusy) return;
    e.preventDefault();
    e.returnValue = '';   // what makes the browser actually ask
  });

  // ── The queue-order picker, remembered across visits ─────────────────
  const sortSel = document.querySelector('[data-review-sort]');
  if (sortSel) {
    sortSel.value = currentSort();
    sortSel.addEventListener('change', () => {
      try { localStorage.setItem(SORT_KEY, sortSel.value); }
      catch (e) { /* a blocked store must never break the screen */ }
    });
  }

  // ── COMING BACK WALKS STRAIGHT BACK IN ───────────────────────────────
  // If the last visit ended mid-review — the page was left without
  // pressing CLOSE — opening this screen returns through the same door,
  // and lands on the remembered design.
  // A deliberate CLOSE (or a finished save) cleared the door, so after
  // either of those the picker opens normally. That split is what lets
  // remembered state tell "I chose the picker" from "I was pulled away".
  (async () => {
    await loadDates();
    showCutNoteIfAny();
    const seen = readSeen();
    if (!seen || !seen.door) return;
    const door = seen.door;
    await openRange(door.start, door.end, door.status, { quiet: true });
  })();
})();
