/* The Examples page (v346, app/teaching.py): each picture the owner decided
   on in the teaching round, in the order he checked them. The owner's page
   and the worker's page both load this file, so they show the same list.
   The bar of buttons above the list exists only on the owner's page. */

(function () {
  'use strict';

  const root = document.getElementById('examples-root');
  if (!root) return;
  const isAdmin = root.dataset.side === 'admin';
  const API = isAdmin ? '/admin/api/examples' : '/api/examples';
  const POLL_MS = 5000;
  const $ = (id) => document.getElementById(id);

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  const src = (e, side) =>
    `${API}/image/${e.id}/${side}?v=${side === 'own' ? e.own.id : e.theirs.id}`;
  const YOURS = isAdmin ? "The worker's picture" : 'Your picture';
  const CHANGED = isAdmin ? 'What you changed it to' : 'What it was changed to';

  // ── One row ───────────────────────────────────────────────────────────
  function exFigure(e, side, caption) {
    const fig = el('figure', 'ex-fig');
    const b = el('button', 'ex-pic');
    b.type = 'button';
    b.title = 'Press to see it full screen';
    const img = el('img');
    const size = side === 'own' ? e.own : e.theirs;
    // The size up front, so the list does not jump while pictures load.
    if (size.w && size.h) { img.width = size.w; img.height = size.h; }
    img.loading = 'lazy';
    img.alt = `${e.title}: ${caption}`;
    img.addEventListener('error', () => {
      b.replaceWith(el('div', 'ex-missing muted', 'This picture is no longer on the site.'));
    });
    img.src = src(e, side);
    b.appendChild(img);
    b.addEventListener('click', () => openFull(e, side));
    fig.appendChild(b);
    fig.appendChild(el('figcaption', null, caption));
    return fig;
  }

  function row(e, number) {
    const changed = e.verdict === 'changed';
    const card = el('article', `ex-row ${changed ? 'ex-changed' : 'ex-fine'}`);
    card.dataset.entry = e.id;
    const head = el('header', 'ex-head');
    head.appendChild(el('span', 'ex-no', String(number)));
    head.appendChild(el('h3', null, (e.number != null ? `${e.number}. ` : '') + e.title));
    head.appendChild(el('span', 'ex-tag', changed ? 'CHANGED' : 'FINE'));
    card.appendChild(head);

    const pair = el('div', 'ex-pair');
    if (e.theirs) pair.appendChild(exFigure(e, 'theirs', YOURS));
    if (changed) {
      if (e.own) pair.appendChild(exFigure(e, 'own', CHANGED));
    } else {
      const ok = el('div', 'ex-ok');
      ok.appendChild(el('div', 'ex-tick', '✓'));
      ok.appendChild(el('div', 'ex-ok-word', 'Fine'));
      if (e.note) ok.appendChild(el('p', 'ex-note', e.note));
      pair.appendChild(ok);
    }
    card.appendChild(pair);
    if (changed && e.note) {
      const why = el('p', 'ex-why');
      why.appendChild(el('strong', null, 'Why: '));
      why.appendChild(document.createTextNode(e.note));
      card.appendChild(why);
    }
    return card;
  }

  // ── The list, updated in place ────────────────────────────────────────
  // Only rows that changed are redrawn, so the page never jumps while
  // someone is reading it and the owner keeps adding to it.
  const drawn = new Map();          // entry id -> { key, node }
  let list = [];

  function draw(entries) {
    list = entries;
    const alive = new Set(entries.map((e) => e.id));
    drawn.forEach((d, id) => { if (!alive.has(id)) { d.node.remove(); drawn.delete(id); } });
    entries.forEach((e, i) => {
      const key = JSON.stringify([i, e]);
      const had = drawn.get(e.id);
      if (had && had.key === key) return;
      const node = row(e, i + 1);
      if (had) had.node.replaceWith(node);
      else root.appendChild(node);
      drawn.set(e.id, { key, node });
    });
    $('ex-empty').hidden = entries.length > 0;
  }

  // ── Full screen: press a picture, then flip between the two ───────────
  const full = $('ex-full');
  let shown = null;                 // { e, side }

  function openFull(e, side) {
    shown = { e, side };
    $('ex-full-img').src = src(e, side);
    $('ex-full-img').alt = e.title;
    $('ex-full-cap').textContent = `${e.title} · ${side === 'own' ? CHANGED : YOURS}`;
    $('ex-full-flip').hidden = !e.own;
    full.hidden = false;
  }
  function flip() {
    if (shown && shown.e.own) openFull(shown.e, shown.side === 'own' ? 'theirs' : 'own');
  }
  function closeFull() {
    full.hidden = true;
    shown = null;
    $('ex-full-img').removeAttribute('src');
  }
  $('ex-full-close').addEventListener('click', closeFull);
  $('ex-full-flip').addEventListener('click', flip);
  $('ex-full-img').addEventListener('click', flip);
  let touchX = null;
  full.addEventListener('touchstart', (ev) => { touchX = ev.changedTouches[0].clientX; }, { passive: true });
  full.addEventListener('touchend', (ev) => {
    if (touchX != null && Math.abs(ev.changedTouches[0].clientX - touchX) > 50) flip();
    touchX = null;
  }, { passive: true });
  document.addEventListener('keydown', (ev) => {
    if (full.hidden) return;
    if (ev.key === 'Escape') closeFull();
    if (ev.key === 'ArrowLeft' || ev.key === 'ArrowRight') flip();
  });

  // ── The owner's bar ───────────────────────────────────────────────────
  function drawBar(r) {
    if (!isAdmin || !r) return;
    const full300 = r.count >= r.target;
    $('ex-count').textContent = `${r.count} / ${r.target}`;
    $('ex-split').textContent =
      `${r.changed} changed · ${r.fine} fine · ${r.kept} kept (not shown here)`;
    $('ex-rec-state').textContent = full300 ? `All ${r.target} are done. Nothing more is recorded.`
      : r.switched_on ? 'Recording: your next KEEP, FINE or replaced picture is added.'
      : 'Not recording. Press START before you check pictures.';
    const rec = $('ex-rec');
    rec.textContent = r.switched_on ? 'STOP RECORDING' : (r.count ? 'START AGAIN' : 'START');
    rec.dataset.on = r.switched_on ? '0' : '1';
    rec.hidden = full300 && !r.switched_on;
    rec.classList.toggle('btn-accent', !r.switched_on);
    rec.classList.toggle('btn-ghost', r.switched_on);
    $('ex-show-state').textContent = r.shown
      ? `The worker can see this page until ${new Date(r.shown_until).toLocaleString(undefined,
          { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })}.`
      : 'Hidden from the worker.';
    const show = $('ex-show');
    show.textContent = r.shown ? 'HIDE FROM THE WORKER' : 'SHOW THE WORKER FOR 7 DAYS';
    show.dataset.on = r.shown ? '0' : '1';
    $('ex-brave').textContent = r.count
      ? `Brave pictures saved for ${r.searched} of ${r.count} places`
        + (r.search_failed ? ` (${r.search_failed} could not be saved)` : '') + '.'
      : '';
  }

  async function press(btn, path) {
    btn.disabled = true;
    try {
      const fd = new FormData();
      fd.append('on', btn.dataset.on);
      const r = await fetch(path, { method: 'POST', body: fd });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) { alert('Not saved: ' + (d.detail || r.status)); return; }
      drawBar(d.round);
    } catch (e) {
      alert('Not saved: ' + e.message);
    } finally {
      btn.disabled = false;
    }
  }
  if (isAdmin) {
    $('ex-rec').addEventListener('click', () => press($('ex-rec'), '/admin/api/examples/recording'));
    $('ex-show').addEventListener('click', () => {
      if ($('ex-show').dataset.on === '1'
          && !confirm('Show this page to the worker for 7 days? It hides itself after that.')) return;
      press($('ex-show'), '/admin/api/examples/show');
    });
  }
  $('ex-newest').addEventListener('click', () => {
    const last = list.length && drawn.get(list[list.length - 1].id);
    if (last) last.node.scrollIntoView({ behavior: 'smooth', block: 'start' });
  });

  // ── Live ──────────────────────────────────────────────────────────────
  let loading = false;
  async function load() {
    if (loading || document.hidden) return;
    loading = true;
    try {
      const r = await fetch(API, { cache: 'no-store' });
      if (r.status === 404 && !isAdmin) { location.href = '/'; return; }
      if (!r.ok) return;            // tried again in a few seconds
      const d = await r.json();
      draw(d.entries || []);
      drawBar(d.round);
    } catch (e) { /* offline: tried again in a few seconds */
    } finally { loading = false; }
  }
  load();
  setInterval(load, POLL_MS);
  document.addEventListener('visibilitychange', load);
})();
