/* The shared image zoom — ONE mechanism for every admin screen that shows
   a worker's picture (Worker Images and Changes Requested today).

   Why shared: the zoom used to live inside admin.js, so Changes Requested
   could only open pictures in a new browser tab — no details, no Google
   button, no K mark (owner, 2026-09-23). Copying the zoom there would have
   been a second copy that drifts; lifting it out gives both pages the same
   one, and a fix lands on both at once.

   Division of labour, on purpose:
     - THIS FILE owns what is the same everywhere: opening, closing,
       stepping with the arrows, the title/meta lines, the source pill,
       the reviewed (K) pill and its save, the flag-info panel, the
       CHECK GOOGLE button, and the keyboard (Esc / arrows / K).
     - THE PAGE owns its decisions. Flagging, clearing a flag and RETIRE
       TITLE are Worker Images actions and stay bound in admin.js; Changes Requested decides with
       APPROVE / REJECT on its cards instead — a second door to "send
       back" inside the zoom would be two paths to one action.
   The `features` switches below only show or hide those page-owned
   controls; they never bind them.

   Markup contract: the ids this file queries live in
   templates/_poster_lightbox.html, included by every page that loads
   this script. */

(function () {
  'use strict';

  const $id = (id) => document.getElementById(id);

  let opts = null;          // what the page told init()
  let current = null;       // { master, poster } while open, else null
  let fineOn = false;       // FINE pressed on this picture, KEEP not yet

  // ── FINE (v346, the teaching round) ───────────────────────────────────
  // The page hands over the round (opts.round): recording or not, the
  // count, and what each picture was marked as. FINE only gets the picture
  // ready and turns the text box into its note; KEEP is what saves both.
  function round() {
    return (opts && opts.round && opts.round()) || null;
  }

  function renderFine(p) {
    const rd = round();
    const btn = $id('ib-lb-fine');
    const countEl = $id('ib-lb-round');
    const f = (opts && opts.features) || {};
    const live = !!(rd && rd.recording && f.reviewK !== false && !p.added_by);
    if (countEl) {
      countEl.hidden = !(rd && rd.switched_on);
      countEl.textContent = rd ? `Examples: ${rd.count} / ${rd.target}` : '';
    }
    if (btn) {
      btn.hidden = !live;
      btn.disabled = !!p.reviewed;
      const was = p.reviewed && rd && rd.marks && rd.marks[p.poster_id] === 'fine';
      btn.textContent = was ? 'FINE ✓' : (fineOn ? 'FINE ✓ NOW KEEP' : 'FINE');
      btn.classList.toggle('lb-fine-on', fineOn || !!was);
      btn.title = p.reviewed ? 'Already kept. Undo the KEEP first to change this.'
        : fineOn ? 'Press again to take FINE back.'
        : 'A good example for the worker. Press KEEP after it to save.';
    }
    const box = $id('ib-lb-comment');
    if (box) {
      box.placeholder = fineOn ? 'Note for the worker (optional), then Enter or KEEP'
        : (f.commentPlaceholder || '(optional) comment for the user');
    }
  }

  function fileUrl(p) {
    if (opts && opts.fileUrl) return opts.fileUrl(p);
    return `/admin/file/${p.poster_id}?v=${encodeURIComponent(p.size || p.filename || 0)}`;
  }

  // One spelling of the source pill (Brave / Google / pasted), so every
  // screen names the worker's source with the same word and tooltip.
  function sourcePill(p) {
    if (!p.image_source) return null;
    const s = document.createElement('span');
    s.className = 'status-pill status-img-source';
    s.textContent = { brave: 'Brave', google: 'Google', pasted: 'pasted',
                      uploaded: 'uploaded' }[p.image_source] || p.image_source;
    s.title = { brave: 'Found with the in-page Brave search',
                google: 'Sent from Google by the phone add-on',
                pasted: 'Pasted as a link by hand',
                uploaded: 'A file you chose from your computer' }[p.image_source] || '';
    return s;
  }

  // "saved 13 Oct" — the picture was saved on a LATER day than its title's
  // day. A title stays filed under the day it was started (and is paid on
  // that day), so without this a redo days later looked like a mystery
  // entry on an old day (owner, 2026-10-13). Server: utils.saved_later_on.
  function savedLaterPill(p) {
    if (!p || !p.saved_later_on) return null;
    const d = new Date(p.saved_later_on + 'T00:00:00');
    const label = isNaN(d) ? p.saved_later_on
      : d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
    const s = document.createElement('span');
    s.className = 'status-pill status-saved-later';
    s.textContent = `saved ${label}`;
    s.title = `Saved on ${p.saved_later_on}, after the day this title was `
      + 'started. Titles stay under their first day, and are paid on it.';
    return s;
  }

  // One spelling of the ADMIN PICK label — the owner's own picture, put on
  // the title with USE MY OWN PICTURE. Shared by the zoom and the grids.
  function adminPickPill(p) {
    if (!p || !p.added_by) return null;
    const s = document.createElement('span');
    s.className = 'status-pill status-admin-pick';
    s.textContent = 'ADMIN PICK';
    s.title = `Your own picture (${p.added_by}), used in place of the worker\u2019s`
      + (p.added_note ? ` — ${p.added_note}` : '');
    return s;
  }

  // A flag's history, NEWEST FIRST, drawn from the server's flag_history —
  // the same reader (templating._flag_history) and the same words as the
  // Changes Requested cards. Printing p.comment raw here showed the FIRST
  // flag in the zoom while the card beside it showed the latest send-back
  // (owner, 2026-09-24). A picture flagged in this very sitting has no
  // server history yet, so its own comment stands as the single step.
  const FLAG_LABEL = { latest: 'Your latest:', earlier: 'Earlier:' };
  function renderFlagHistory(host, p) {
    if (!host) return;
    host.innerHTML = '';
    const steps = (p.flag_history && p.flag_history.length)
      ? p.flag_history
      : [{ who: 'first', text: p.comment || '(no comment)' }];
    steps.forEach((s) => {
      const row = document.createElement('div');
      row.className = 'flag-step flag-step-' + s.who;
      const b = document.createElement('strong');
      b.textContent = FLAG_LABEL[s.who]
        || (steps.length > 1 ? 'First flag:' : 'Your flag:');
      row.appendChild(b);
      row.appendChild(document.createTextNode(' ' + s.text));
      host.appendChild(row);
    });
  }

  function list() {
    return (opts && opts.list) ? (opts.list() || []) : [];
  }

  function step(delta) {
    const l = list();
    if (!l.length || !current) return;
    const at = l.findIndex((e) => e.p.poster_id === current.poster.poster_id);
    const next = l[at + delta];
    if (next) open(next.t, next.p);
  }

  function renderReviewed(p) {
    const lightbox = $id('ib-lightbox');
    if (!lightbox) return;
    lightbox.classList.toggle('lb-reviewed', !!p.reviewed);
    // The KEEP button says what pressing it will do next.
    const keepBtn = $id('ib-lb-keep');
    // Drawn whether or not it is shown yet: open() draws this before it
    // decides the button's visibility for the page.
    if (keepBtn) {
      keepBtn.textContent = p.reviewed ? 'KEPT ✓ — UNDO' : 'KEEP';
      keepBtn.classList.toggle('btn-success', !p.reviewed);
      keepBtn.classList.toggle('btn-ghost', !!p.reviewed);
    }
    const host = $id('ib-lb-pills');
    if (!host) return;
    let pill = host.querySelector('.status-reviewed');
    if (p.reviewed && !pill) {
      pill = document.createElement('span');
      pill.className = 'status-pill status-reviewed';
      pill.textContent = 'REVIEWED ✓';
      const f = (opts && opts.features) || {};
      const rk = String((typeof f.reviewKey === 'function' ? f.reviewKey() : f.reviewKey) || 'K').toUpperCase();
      pill.title = `You marked this one as looked-at (${rk}). Press ${rk} again to undo.`;
      host.appendChild(pill);
    } else if (!p.reviewed && pill) {
      pill.remove();
    }
  }

  // "2 / 102 (31 left)". The page says what "left" means (opts.leftCount);
  // a page that does not is shown the position alone. Redrawn after a K
  // press too, because the mark changes the number left.
  function renderPos(p) {
    const posEl = $id('ib-lb-pos');
    if (!posEl) return;
    const l = list();
    const at = l.findIndex((e) => e.p.poster_id === p.poster_id);
    // Named, because the gallery's counter beside it counts TITLES and a
    // title can hold more than one picture (owner, 2026-10-09).
    const word = (window.PD && window.PD.noun) || 'image';
    let txt = at >= 0 ? `${word} ${at + 1} / ${l.length}` : '';
    if (txt && opts && typeof opts.leftCount === 'function') {
      const n = opts.leftCount();
      if (typeof n === 'number') txt += ` (${n} left)`;
    }
    posEl.textContent = txt;
  }

  // The K mark — "I have looked at this one". Saves, updates the object in
  // place, then hands the page a turn so everything DERIVED from the mark
  // (grid cell, title outline, day count) is redone by the code that owns it.
  async function toggleReviewed(t, p) {
    const fd = new FormData();
    const here = !!(current && current.poster.poster_id === p.poster_id);
    const withFine = here && fineOn && !p.reviewed;
    if (withFine) {
      fd.append('fine', '1');
      fd.append('note', ($id('ib-lb-comment') || {}).value || '');
    } else {
      fd.append('fine', '0');
    }
    const r = await fetch(`/admin/poster/${p.poster_id}/reviewed`, { method: 'POST', body: fd });
    if (!r.ok) { alert('Could not save the mark: ' + r.status); return; }
    const d = await r.json();
    p.reviewed = !!d.reviewed;
    if (opts && opts.onRound && d.round) opts.onRound(d.round, p, d.example);
    // Only if the zoom still shows this picture: the answer can arrive after
    // the owner has moved on and pressed FINE on the next one.
    if (withFine && current && current.poster.poster_id === p.poster_id) {
      fineOn = false;
      if ($id('ib-lb-comment')) $id('ib-lb-comment').value = '';
    }
    if (opts && opts.onReviewed) opts.onReviewed(t, p);
    if (current && current.poster.poster_id === p.poster_id) {
      renderReviewed(p); renderPos(p); renderFine(p);
    }
  }

  // ── The Google companion tab ────────────────────────────────────────────
  // ONE Google tab that follows the zoom from picture to picture, so the
  // owner checks the place side by side instead of flipping tabs.
  //
  // A web page cannot do this on its own, and v234 proved it: the page
  // opened the tab and kept a handle on it, but Google's pages cut the link
  // back to their opener the moment they load (LEAD: its
  // Cross-Origin-Opener-Policy header), so the handle went dead and every
  // press opened another tab (owner, 2026-09-27). A Chrome extension CAN
  // steer a tab, so the admin add-on (poster_admin_extension/) does the
  // steering. This page only says "show this search" — with a window
  // message the add-on's script on this site passes on.
  //
  // The add-on announces itself by setting data-pd-google-helper on <html>.
  // Without it, CHECK GOOGLE opens a plain new tab, exactly as it did
  // before v234, and moving between pictures does nothing to Google.
  let googleUrlShown = '';     // what the Google tab was last asked to show

  function googleHelperPresent() {
    return document.documentElement.getAttribute('data-pd-google-helper') === '1';
  }

  function askHelper(mode, url) {
    // Same-origin only: the add-on's script checks the sender is this page.
    window.postMessage({ type: 'PD_GOOGLE', mode, url }, location.origin);
  }

  // CHECK GOOGLE was pressed: show this search, opening the tab if needed.
  function showInGoogleTab(url) {
    if (googleHelperPresent()) {
      askHelper('open', url);
      googleUrlShown = url;
      return;
    }
    window.open(url, '_blank', 'noopener');
  }

  // Called on every picture the zoom shows. The add-on only acts if its
  // Google tab is already open (it never opens one from here), and the same
  // search is never sent twice in a row — a late repaint of the same
  // picture, or the next picture of the same place, costs nothing.
  function followInGoogleTab(url) {
    if (!url || url === googleUrlShown || !googleHelperPresent()) return;
    askHelper('follow', url);
    googleUrlShown = url;
  }

  function open(t, p) {
    const lightbox = $id('ib-lightbox');
    if (!lightbox) return;
    current = { master: t, poster: p };
    fineOn = false;

    // The PLACE, named first and large — a bare image of somewhere you
    // cannot name is exactly what the owner asked to never see again.
    const nameEl = $id('ib-lb-title');
    if (nameEl) {
      nameEl.textContent = (t.external_id != null ? t.external_id + '. ' : '')
        + t.title + (t.year ? ` (${t.year})` : '');
    }
    const kindEl = $id('ib-lb-kind');
    if (kindEl) kindEl.innerHTML = window.SubjectKind ? window.SubjectKind.chip(t.kind) : '';
    renderPos(p);

    // RENAME: the pencil where the page allows it; a half-typed name is
    // dropped when the zoom moves to another picture.
    endRename();

    const lbImg = $id('ib-lb-img');
    if (window.PDZoom) window.PDZoom.reset();
    lbImg.src = fileUrl(p);
    lbImg.alt = p.filename || '';
    const dims = (p.image_width && p.image_height) ? ` · ${p.image_width}×${p.image_height}` : '';
    const lq   = p.low_quality_url ? ' · ⚠ LQ-URL bypassed' : '';
    const from = { brave: ' · found on Brave', google: ' · found on Google',
                   pasted: ' · pasted link',
                   uploaded: ' · uploaded file' }[p.image_source] || '';
    $id('ib-lb-meta').textContent =
      `${t.title}${t.year ? ` (${t.year})` : ''} — ${p.filename}${dims}${lq}${from}`;

    // Pills: the source pill is universal; a page may add its own after it
    // (opts.extraPills). The reviewed pill is
    // re-rendered last so it always sits at the end.
    const pillsHost = $id('ib-lb-pills');
    if (pillsHost) {
      pillsHost.innerHTML = '';
      const src = sourcePill(p);
      if (src) pillsHost.appendChild(src);
      const pick = adminPickPill(p);
      if (pick) pillsHost.appendChild(pick);
      const later = savedLaterPill(p);
      if (later) pillsHost.appendChild(later);
      if (opts && opts.extraPills) {
        (opts.extraPills(t, p) || []).forEach((n) => { if (n) pillsHost.appendChild(n); });
      }
    }
    renderReviewed(p);

    // Page-owned controls: shown only where the page said it binds them.
    const f = (opts && opts.features) || {};
    const commentEl = $id('ib-lb-comment');
    if (commentEl) {
      // The text box serves the page's own purpose: a flag comment on
      // Worker Images, the verdict on Changes Requested.
      commentEl.hidden = !(f.flag || f.commentPlaceholder);
      commentEl.placeholder = f.commentPlaceholder
        || '(optional) comment for the user';
      commentEl.value = '';
    }
    const flagBtn = $id('ib-lb-flag-btn');
    if (flagBtn) flagBtn.hidden = !f.flag;
    // KEEP, as a button — only where the keep key works (reviewK not off).
    const keepBtn = $id('ib-lb-keep');
    if (keepBtn) {
      keepBtn.hidden = f.reviewK === false;
      const rk = String((typeof f.reviewKey === 'function' ? f.reviewKey() : f.reviewKey) || 'K').toUpperCase();
      keepBtn.title = `Mark this picture as looked at — the same as pressing ${rk}. Press again to undo.`;
    }

    renderFine(p);

    // The page's own decision buttons (APPROVE / REJECT on Changes
    // Requested). The zoom only DRAWS them; what they do belongs to the
    // page, so closing the zoom to press a card button is never needed.
    const actionsHost = $id('ib-lb-actions');
    if (actionsHost) {
      actionsHost.innerHTML = '';
      if (opts && opts.actions) {
        (opts.actions(t, p) || []).forEach((a) => {
          const b = document.createElement('button');
          b.className = a.className || 'btn btn-ghost';
          b.textContent = a.label;
          b.addEventListener('click', a.onClick);
          actionsHost.appendChild(b);
        });
      }
    }
    const retireBtn = $id('ib-lb-retire');
    if (retireBtn) retireBtn.hidden = !f.retire;

    // CHECK GOOGLE — shows Google Images for this place in the companion
    // tab, so the scenic view can be confirmed without leaving the zoom.
    // "" means the project has no source link, so the button stays hidden.
    const gBtn = $id('ib-lb-google');
    if (gBtn) gBtn.hidden = !(t && t.google_url);
    // If the Google tab is open beside us, it follows to this picture.
    followInGoogleTab(t && t.google_url);

    // The flag-info panel is universal DISPLAY: what is flagged and why.
    const lbFlag = $id('ib-lb-flag');
    const unflagBtn = $id('ib-lb-unflag-btn');
    if (p.flagged) {
      lbFlag.hidden = false;
      const pill = lbFlag.querySelector('.lb-status-pill');
      // Keep 'lb-status-pill': it is how the line above FINDS this element.
      // Writing className without it worked exactly once — the second open
      // found null and the whole zoom died silently (owner, 2026-09-23).
      pill.className = 'lb-status-pill status-pill';
      if (p.revision_status === 'awaiting_approval') {
        pill.classList.add('status-awaiting');
        pill.textContent = 'awaiting approval';
      } else {
        pill.classList.add('status-flag');
        pill.textContent = 'open';
      }
      renderFlagHistory(lbFlag.querySelector('.lb-flag-comment'), p);
      lbFlag.querySelector('.lb-worker-note').textContent =
        p.worker_note ? `User note: ${p.worker_note}` : '';
      if (unflagBtn) unflagBtn.hidden = !f.flag;
    } else {
      lbFlag.hidden = true;
      if (unflagBtn) unflagBtn.hidden = true;
    }

    lightbox.hidden = false;
    if (opts && opts.onOpen) opts.onOpen(t, p);
  }

  // ── RENAME A TITLE (v309) ─────────────────────────────────────────────
  // The pencil beside the name turns it into a box. The server decides
  // what changes and what is refused (app/title_rename.py) and answers
  // with the title half of the zoom's data, which replaces ours in place,
  // so the grid behind the zoom shows the new name too (opts.onRenamed).
  function endRename() {
    const box = $id('ib-lb-rename-box');
    if (!box) return;
    box.hidden = true;
    const nameEl = $id('ib-lb-title');
    if (nameEl) nameEl.hidden = false;
    const btn = $id('ib-lb-rename');
    const f = (opts && opts.features) || {};
    if (btn) btn.hidden = !(f.rename && current && current.master.master_id);
  }

  function startRename() {
    if (!current) return;
    const box = $id('ib-lb-rename-box'), input = $id('ib-lb-rename-input');
    if (!box || !input) return;
    $id('ib-lb-title').hidden = true;
    $id('ib-lb-rename').hidden = true;
    box.hidden = false;
    input.value = current.master.title || '';
    input.focus();
    input.select();
  }

  async function saveRename() {
    if (!current) return;
    const t = current.master, p = current.poster;
    const input = $id('ib-lb-rename-input'), save = $id('ib-lb-rename-save');
    const name = (input.value || '').replace(/\s+/g, ' ').trim();
    if (!name || name === t.title) { endRename(); return; }
    save.disabled = true;
    try {
      const r = await fetch(`/admin/title/${t.master_id}/rename`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: name }),
      });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        alert(d.detail || ('The name was not changed: ' + r.status));
        input.focus();
        return;
      }
      Object.assign(t, d.master || { title: d.title });
      if (current && current.poster.poster_id === p.poster_id) open(t, p);
      if (opts && opts.onRenamed) opts.onRenamed(t);
      if (window.toast) {
        window.toast(`Renamed to "${d.title}".`
          + (d.marketplace_title && d.marketplace_title !== d.title
            ? ` FineArtAmerica name: "${d.marketplace_title}".` : ''));
      }
    } finally {
      save.disabled = false;
    }
  }

  function close() {
    endRename();
    if (window.PDZoom) window.PDZoom.reset();
    const lightbox = $id('ib-lightbox');
    if (lightbox) lightbox.hidden = true;
    current = null;
    if (opts && opts.onClose) opts.onClose();
  }

  function isOpen() {
    const lightbox = $id('ib-lightbox');
    return !!(lightbox && !lightbox.hidden);
  }

  function init(o) {
    const lightbox = $id('ib-lightbox');
    if (!lightbox) return false;
    opts = o || {};

    // Close controls — scoped to the zoom itself, so another dialog that
    // happens to reuse the class is not grabbed by accident.
    lightbox.querySelectorAll('[data-lightbox-close]').forEach((el) => {
      el.addEventListener('click', close);
    });
    const prev = $id('ib-lb-prev'), next = $id('ib-lb-next');
    if (prev) prev.addEventListener('click', () => step(-1));
    if (next) next.addEventListener('click', () => step(1));

    // KEEP — the keep key as a button, for a phone (owner, 2026-10-09).
    // Goes through the very same toggleReviewed, so the
    // counts and the grid all follow exactly as they do for the key.
    const keepBtn = $id('ib-lb-keep');
    if (keepBtn) {
      keepBtn.addEventListener('click', async () => {
        if (!current) return;
        keepBtn.disabled = true;
        try { await toggleReviewed(current.master, current.poster); }
        finally { keepBtn.disabled = false; }
      });
    }

    const fineBtn = $id('ib-lb-fine');
    if (fineBtn) {
      fineBtn.addEventListener('click', () => {
        if (!current || current.poster.reviewed) return;
        fineOn = !fineOn;
        renderFine(current.poster);
        if (fineOn && $id('ib-lb-comment')) $id('ib-lb-comment').focus();
      });
    }
    // The keep key types a 9 while the note box has the cursor, so Enter
    // is the keep key there, and only after FINE.
    const noteBox = $id('ib-lb-comment');
    if (noteBox) {
      noteBox.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter' || !fineOn || !current || current.poster.reviewed) return;
        e.preventDefault();
        noteBox.blur();
        if (keepBtn) keepBtn.click();
      });
    }

    loadQuickNotes();

    const renameBtn = $id('ib-lb-rename');
    if (renameBtn) renameBtn.addEventListener('click', startRename);
    const renameSave = $id('ib-lb-rename-save');
    if (renameSave) renameSave.addEventListener('click', saveRename);
    const renameCancel = $id('ib-lb-rename-cancel');
    if (renameCancel) renameCancel.addEventListener('click', endRename);
    const renameInput = $id('ib-lb-rename-input');
    if (renameInput) {
      // Enter saves, Esc cancels. Stopped here so the zoom's own Esc
      // (close) and arrow keys never act on a key typed into the name.
      renameInput.addEventListener('keydown', (e) => {
        e.stopPropagation();
        if (e.key === 'Enter') { e.preventDefault(); saveRename(); }
        if (e.key === 'Escape') { e.preventDefault(); endRename(); }
      });
    }

    // CHECK GOOGLE — through the admin add-on when it is installed (one tab
    // that then follows the zoom), otherwise a plain new tab. See above.
    const gBtn = $id('ib-lb-google');
    if (gBtn) {
      gBtn.addEventListener('click', () => {
        if (!current || !current.master.google_url) return;
        showInGoogleTab(current.master.google_url);
      });
    }

    // Keyboard, only while the zoom is open — the page keeps its own keys
    // for the plain view and steps aside by asking isOpen().
    document.addEventListener('keydown', (e) => {
      const ae = document.activeElement;
      if (ae && ['INPUT', 'SELECT', 'TEXTAREA'].includes(ae.tagName)) return;
      if (!isOpen()) return;
      if (e.key === 'Escape') close();
      if (e.key === 'ArrowLeft')  step(-1);
      if (e.key === 'ArrowRight') step(1);
      // The keep key = "I have looked at this one", pressed again undoes —
      // the SAME setting Approve Artwork uses for KEEP (9 by default), so
      // the hand already knows it. The page supplies it as a function,
      // because it arrives after this zoom is set up. Switched off where
      // approving already carries the mark (Changes Requested), so one
      // screen never has two ways to say "seen".
      const f = (opts && opts.features) || {};
      const rk = typeof f.reviewKey === 'function' ? f.reviewKey() : (f.reviewKey || 'k');
      if (window.PDKeys.matches(e, rk) && current && f.reviewK !== false) {
        e.preventDefault();
        toggleReviewed(current.master, current.poster);
      }
    });
    return true;
  }

  // ── QUICK NOTE buttons (owner, 2026-10-09) ────────────────────────────
  // A common flag reason is one click: the button types its note into the
  // zoom's comment box, after anything already there, and leaves the
  // cursor in the box. It does NOT flag by itself — the note is often the
  // start of a longer comment, and a flag sent by accident is a message to
  // the worker that cannot be taken back. The notes come from the
  // dashboard setting `flag_quick_notes`, one per line.
  async function loadQuickNotes() {
    const box = $id('ib-lb-quick');
    if (!box) return;
    let notes = [];
    try {
      const r = await fetch('/admin/api/quick_notes', { cache: 'no-store' });
      if (r.ok) notes = (await r.json()).notes || [];
    } catch (e) { notes = []; }
    box.innerHTML = '';
    notes.forEach((note) => {
      const b = document.createElement('button');
      b.type = 'button';
      b.className = 'btn btn-ghost btn-tiny lb-quick-note';
      b.textContent = note;
      b.title = 'Type "' + note + '" into the comment box';
      b.addEventListener('click', () => {
        const input = $id('ib-lb-comment');
        if (!input) return;
        const cur = input.value.trim();
        // Once per note: a double click by mistake used to type it twice
        // (owner, 2026-12-05). Compared as whole comma-separated parts,
        // ignoring case, so "generic" is found in "Wrong place, Generic".
        const has = cur.split(',').some(
          (part) => part.trim().toLowerCase() === note.trim().toLowerCase());
        if (!has) input.value = cur ? `${cur}, ${note}` : note;
        input.focus();
      });
      box.appendChild(b);
    });
  }

  window.PosterLightbox = {
    init, open, close, step, isOpen, toggleReviewed, sourcePill,
    adminPickPill, savedLaterPill,
    current: () => current,
    refreshRound: () => { if (current && isOpen()) renderFine(current.poster); },
  };
})();
