/* The quote posters' Pipeline panel (2026-12-08).

   Drawn only on the Pipeline page of a project with no workers (the
   template loads this file in quotes mode). Everything comes from
   /admin/pipeline/api/quotes: the renderer's own runner_status.json, every
   stage of a quote counted by app/quotes_view.py, the upload account(s) and
   the release guard. Travel's funnel, greenlight and painting blocks are
   hidden on this page because none of them exist for quotes. */
(function () {
  'use strict';
  var box = document.querySelector('[data-quotes-state]');
  if (!box) return;

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function n(x) { return Number(x || 0).toLocaleString('en-US'); }

  // The renderer's states in the owner's words (render/quotes_runner.py).
  var STATE = {
    'rendering': 'rendering',
    're-rendering': 're-rendering a quote you sent back',
    'idle': 'finished everything it was given',
    'paused': 'paused',
    'error': 'stopped with an error',
    'waiting-for-engine': 'waiting for the engine to be copied in',
    'applying-package': 'reading a new quote package'
  };

  function row(label, value, href) {
    var v = href ? '<a href="' + esc(href) + '">' + value + '</a>' : value;
    return '<tr><td>' + esc(label) + '</td><td class="mono">' + v + '</td></tr>';
  }

  function render(d) {
    var r = d.runner || {}, s = d.stages || {};
    var state = r.state ? (STATE[r.state] || r.state) : 'has not reported yet';
    // Which re-render (v337): the owner's own, or the site's re-render without a highlighted key word.
    if (r.state === 're-rendering' && r.why === 'plain') state = 're-rendering a quote without its highlighted key word';
    if (r.state === 're-rendering' && r.why === 'colour') state = 're-rendering a quote without its plum or green';
    if (r.state === 're-rendering' && r.why === 'red') state = 're-rendering a quote without its light red';
    if (r.state === 're-rendering' && r.why === 'signature') state = 're-rendering a quote without the old script font';
    if (r.state === 're-rendering' && r.why === 'firstline') state = 're-rendering a quote with its first line in the same font';
    var progress = s.total ? (n(s.rendered) + ' of ' + n(s.total) + ' rendered') : (n(s.rendered) + ' rendered');
    var html = '';
    if (d.storage_problem) {
      html += '<p class="quota-note"><span class="quota-note-tag">STORAGE</span>' + esc(d.storage_problem) + '</p>';
    }
    html += '<div class="settings-grid">';

    // ── The renderer ────────────────────────────────────────────────────
    html += '<div><h4>THE RENDERER</h4><table class="data-table"><tbody>'
      + row('State', esc(state) + (r.reason ? ' — ' + esc(r.reason) : ''))
      + row('Progress', esc(progress))
      // Never the raw engine ids (owner, 2026-12-08): a count, and the
      // titles the site already knows, one per line (quotes_view.working_on).
      + (d.working_on && d.working_on.count
          ? row('Working on', n(d.working_on.count) + (d.working_on.count === 1 ? ' quote' : ' quotes')
              + (d.working_on.titles || []).map(function (t) { return '<br>' + esc(t); }).join(''))
          : '')
      + row('Finished, not on the site yet', n(d.waiting_import))
      + row('Needs a look (engine says)', n(r.needs_look))
      + row('Failed to render', n(r.failed))
      + (r.at ? row('Last report', esc(r.at)) : '')
      + '</tbody></table>'
      + (r.last_error ? '<pre class="quotes-runner-error" style="white-space:pre-wrap;max-height:160px;overflow:auto;font-size:12px">' + esc(r.last_error) + '</pre>' : '')
      + '</div>';

    // How many more quotes to approve so the next daily run is full. One line
    // per upload account (named only when there are several).
    var accts = d.accounts || [];
    var need = accts.filter(function (a) { return a.approve; }).map(function (a) {
      var p = a.approve;
      return row('More quotes to approve before ' + p.before + ', to fill the day ('
        + n(p.limit) + ' uploads' + (accts.length > 1 ? ', ' + a.name : '') + ')',
        p.more ? n(p.more) : '0, enough are ready', p.more ? '/admin/pipeline/review' : '');
    }).join('');

    // ── On the site ─────────────────────────────────────────────────────
    html += '<div><h4>ON THE SITE</h4><table class="data-table"><tbody>'
      + row('Quotes imported', n(s.imported), '/admin/master')
      + row('Quotes waiting for your review', n(s.waiting_review), '/admin/pipeline/review')
      + need
      + (s.parked ? row('Quotes set aside (old re-render limit)', n(s.parked)) : '')
      + row('Quotes approved (uploaded ones included)', n(s.approved))
      + row('Quotes being re-rendered (yours first, then the most popular)', n(d.rerendering))
      + row('Quotes dropped', n(s.dropped))
      + '</tbody></table></div>';

    // ── Upload ──────────────────────────────────────────────────────────
    var up = s.uploads || {};
    html += '<div><h4>UPLOAD</h4><table class="data-table"><tbody>'
      + row(PD.Nouns + ' approved, waiting to upload', n(s.to_upload))
      + row(PD.Nouns + ' uploading now', n(s.uploading))
      + row(PD.Nouns + ' live on the marketplace', n(s.live))
      + row(PD.Nouns + ' whose upload failed (see the NEEDS ATTENTION tab)', n(up.failed))
      + '</tbody></table>';

    html += '<p class="muted" style="margin-top:8px">Quotes: start uploading at <strong>'
      + n(d.release_min) + '</strong> whole quotes'
      + (Number(d.release_min) <= 1 ? ' (the minimum is off)' : '')
      + ' · <a href="/admin/pipeline/settings#upload">change it in Settings, UPLOAD</a></p>';
    if (!accts.length) {
      html += '<p class="muted">No upload account is attached to the quote posters yet. '
        + 'Add one in <a href="/admin/pipeline/settings#upload">Settings, UPLOAD</a>.</p>';
    } else {
      html += '<table class="data-table"><thead><tr><th>ACCOUNT</th><th>UPLOADED TODAY</th>'
        + '<th>QUOTES WAITING TO UPLOAD</th><th>UPLOADS</th></tr></thead><tbody>'
        + accts.map(function (a) {
          var w = a.quotes_waiting || {};
          var st = !a.enabled ? 'switched off'
            : !a.available ? 'paused'
            : !a.released ? 'held until ' + n(d.release_min) + ' quotes wait'
            : a.approve && a.approve.spacing ? 'waiting for more approved quotes (keeps the two colours of a quote apart)'
            : 'released';
          return '<tr><td>' + esc(a.name) + '</td><td class="mono">' + n(a.used) + ' / ' + n(a.limit)
            + '</td><td class="mono">' + n(w.both) + ' whole'
            + (w.one ? '<br>' + n(w.one) + ' with one colour left' : '') + '</td><td>' + esc(st) + '</td></tr>';
        }).join('') + '</tbody></table>';
    }
    html += '</div></div>';
    box.innerHTML = html;
  }

  function load() {
    fetch('/admin/pipeline/api/quotes', { cache: 'no-store' })
      .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
      .then(render)
      .catch(function (e) {
        box.innerHTML = '<p class="muted">Could not load the quote numbers (' + esc(e.message)
          + '). Press REFRESH; if it keeps failing, tell the developer /admin/pipeline/api/quotes is failing.</p>';
      });
  }

  var btn = document.querySelector('[data-action="quotes-refresh"]');
  if (btn) btn.addEventListener('click', load);
  load();
  setInterval(load, 30000);
})();
