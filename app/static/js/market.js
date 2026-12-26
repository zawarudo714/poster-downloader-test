/* The "What sells" page (v349): the days saved from FineArtAmerica's
   recently sold prints, and one day's sales as pictures. Text is always set
   with textContent: titles and names come from another website. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const AT_ONCE = 120;
  let running = false, day = null, waiting = [];

  function make(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text !== undefined) n.textContent = text;
    return n;
  }

  function drawState(d) {
    running = d.running;
    $('mk-state').textContent = d.running ? `Saving since ${d.started}, until ${d.until}.`
      : d.finished ? `Finished: ${d.started} to ${d.until}. Ready to read.`
      : d.started ? 'Stopped. What was saved is kept.' : 'Not started.';
    $('mk-totals').textContent = `${d.sales.toLocaleString()} sales saved, of `
      + `${d.artworks.toLocaleString()} different artworks.` + (d.busy ? ' Saving right now…' : '')
      + (d.pictures_waiting ? ` ${d.pictures_waiting.toLocaleString()} pictures still to come`
        + (d.pictures_paused ? ': FineArtAmerica asked for a pause, so the next try is within the hour.' : ', one every 15 seconds.') : '');
    $('mk-hours').textContent = d.hours.join(', ') + ' (Nairobi)';
    const b = $('mk-switch');
    b.hidden = false;
    b.className = 'btn ' + (d.running ? 'btn-ghost' : 'btn-accent');
    b.textContent = d.running ? 'STOP SAVING' : 'SAVE FOR 30 DAYS';
    const body = $('mk-days');
    body.replaceChildren(...d.days.map(x => {
      const tr = make('tr');
      tr.appendChild(make('td', 'mono', x.day));
      const good = make('td', '', `${x.good} of ${d.hours.length}`);
      if (x.error) good.appendChild(make('div', 'muted small', x.error));
      tr.appendChild(good);
      tr.appendChild(make('td', 'mono', x.sales.toLocaleString()));
      const td = make('td');
      const open = make('button', 'btn btn-ghost btn-tiny', 'SEE THE SALES');
      open.type = 'button';
      open.addEventListener('click', () => openDay(x.day));
      td.appendChild(open);
      tr.appendChild(td);
      return tr;
    }));
    if (!d.days.length) {
      const tr = make('tr'), td = make('td', 'muted', 'Nothing saved yet.');
      td.colSpan = 4;
      tr.appendChild(td);
      body.appendChild(tr);
    }
  }

  function saleCard(s) {
    const a = make('a', 'mk-sale');
    a.href = s.url; a.target = '_blank'; a.rel = 'noopener noreferrer';
    if (s.picture) {
      const img = make('img');
      img.loading = 'lazy'; img.alt = '';
      img.src = '/admin/api/market/image/' + encodeURIComponent(s.picture);
      a.appendChild(img);
    } else a.appendChild(make('div', 'mk-none', 'No picture yet'));
    a.appendChild(make('strong', '', s.title));
    a.appendChild(make('span', 'muted small', s.artist));
    a.appendChild(make('span', 'muted small', `${s.product} · ${s.place} · ${s.sold}`));
    return a;
  }

  function showMore() {
    $('mk-sales').append(...waiting.splice(0, AT_ONCE).map(saleCard));
    $('mk-more').hidden = !waiting.length;
    $('mk-more').textContent = `SHOW MORE (${waiting.length} left)`;
  }

  async function openDay(d) {
    day = d;
    $('mk-day').hidden = false;
    $('mk-day-title').textContent = `SALES SAVED ON ${d}…`;
    $('mk-sales').replaceChildren();
    $('mk-more').hidden = true;
    try {
      const r = await fetch('/admin/api/market/day/' + d, { credentials: 'same-origin' });
      if (!r.ok) throw new Error(r.status);
      const data = await r.json();
      if (day !== d) return;                     // another day was pressed meanwhile
      waiting = data.sales;
      $('mk-day-title').textContent = `SALES SAVED ON ${d}: ${waiting.length}`;
      showMore();
      $('mk-day').scrollIntoView({ behavior: 'smooth' });
    } catch (e) { $('mk-day-title').textContent = 'That day could not be opened. Try again.'; }
  }

  async function load() {
    try {
      const r = await fetch('/admin/api/market', { credentials: 'same-origin', cache: 'no-store' });
      if (r.ok) drawState(await r.json());
    } catch (e) { /* offline: tried again in a minute */ }
  }

  $('mk-more').addEventListener('click', showMore);
  $('mk-switch').addEventListener('click', async () => {
    if (running && !confirm('Stop saving the sales page? What is saved is kept.')) return;
    const f = new FormData();
    f.append('on', running ? '0' : '1');
    $('mk-switch').disabled = true;
    try {
      const r = await fetch('/admin/api/market/saving', { method: 'POST', body: f, credentials: 'same-origin' });
      if (!r.ok) throw new Error(r.status);
      drawState(await r.json());
      $('mk-msg').textContent = '';
    } catch (e) { $('mk-msg').textContent = 'That did not work. Try again.'; }
    $('mk-switch').disabled = false;
  });
  load();
  setInterval(load, 60000);
})();
