/* The pulse: ONE poll feeding every live element on every admin screen.
   ─ the status panel at the foot of the sidebar (machines · projects · workers)
   ─ the red alarm lines, whatever screen you are on
   ─ the nav badges on Worker Images / Approve Artwork / Changes Requested
   ─ the project home page (listens for the 'pulse' event; never polls)

   One request every 15 seconds per open tab. Five widgets polling five
   endpoints is how a dashboard quietly becomes a load problem, so anything
   new that wants live data should ride in /admin/api/pulse and read the
   event, not add a timer.

   2026-12-08: the panel replaced a bar of words across the top of every
   page. The owner: "I can't really tell what's going on", and with two
   projects on one machine, "which one is doing which work". So every line
   that belongs to a project wears that project's tag (the same two letters
   as the top bar), the machines come first with a coloured dot each, and
   the renderer's progress is a bar. */

(function () {
  'use strict';

  var panel = document.getElementById('pulse-panel');
  if (!panel) return;                    // not an admin page

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function num(n) { return (Number(n) || 0).toLocaleString('en-US'); }

  function setBadge(name, n) {
    document.querySelectorAll('[data-nav-badge="' + name + '"]').forEach(function (el) {
      if (n > 0) { el.textContent = n > 99 ? '99+' : String(n); el.hidden = false; }
      else { el.hidden = true; }
    });
  }

  // "3 min ago" from a number of seconds. Said in the largest whole unit,
  // because "184 s ago" makes you do sums.
  function ago(s) {
    if (s == null) return '';
    if (s < 60) return 'just now';
    if (s < 3600) return Math.round(s / 60) + ' min ago';
    if (s < 86400) return Math.round(s / 3600) + ' h ago';
    return Math.round(s / 86400) + ' days ago';
  }

  // ── THE PROJECT'S TAG ────────────────────────────────────────────────
  // One colour per project, by its place in the list (projects come
  // ordered by id), so a project keeps its colour from page to page and a
  // third project gets a third colour without anybody writing it down.
  // None of these is green, amber or red: those mean "on", "stopped" and
  // "wrong" on the dots, and a project must never read as a state.
  var TINTS = ['64 196 214', '208 128 236', '120 150 250', '232 140 180', '150 200 120'];
  function tag(p, title) {
    if (!p) return '';
    return '<span class="pp-tag" style="--ptint:' + p.tint + '" title="'
      + esc(title || p.name) + '">' + esc(p.tag) + '</span>';
  }

  // One row: a dot (or a tag), words, and the figure at the far end.
  function row(cls, left, right, opts) {
    opts = opts || {};
    var inner = '<span class="pp-left">' + left + '</span>'
      + (right != null && right !== '' ? '<span class="pp-num">' + right + '</span>' : '');
    var attrs = ' class="pp-row ' + (cls || '') + '" title="' + esc(opts.title || '') + '"';
    return opts.href
      ? '<a' + attrs + ' href="' + esc(opts.href) + '">' + inner + '</a>'
      : '<div' + attrs + '>' + inner + '</div>';
  }
  function dot(tone) { return '<span class="pp-dot pp-' + tone + '"></span>'; }
  function bar(done, total, tone) {
    var pct = total > 0 ? Math.max(0, Math.min(100, done / total * 100)) : 0;
    return '<div class="pp-bar"><div class="pp-bar-fill pp-' + tone + '" style="width:'
      + pct.toFixed(1) + '%"></div></div>';
  }
  function section(head, body) {
    return body ? '<div class="pp-sec"><div class="pp-head">' + head + '</div>' + body + '</div>' : '';
  }

  // ── THE WINDOWS MACHINE ─────────────────────────────────────────────
  function machineBlock(d, P, projects) {
    var n = d.node || {};
    var out = '';
    var seen = {};
    (P.machines || []).forEach(function (m) { seen[m.name] = m.seen_s; });

    // Three states, not two. No machine registered at all is a SETUP
    // state, not a fault, so it reads as plain words in grey — an alarm
    // colour on a box nobody has plugged in yet teaches you to ignore it.
    if (!n.total) {
      out += row('', dot('idle') + 'Windows machine', 'not set up',
        { href: '/admin/pipeline', title: 'No Windows machine has ever checked in.' });
    } else {
      (P.machines || []).forEach(function (m) {
        var off = (n.offline || []).indexOf(m.name) >= 0;
        out += row(off ? 'pp-alarm' : '',
          dot(off ? 'bad' : 'ok') + 'Windows machine'
            + (P.machines.length > 1 ? ' <span class="pp-sub">' + esc(m.name) + '</span>' : ''),
          off ? 'OFF' : 'on',
          { href: '/admin/pipeline',
            title: m.name + (off
              ? ' has not been seen for over 5 minutes. Processing and uploads are stopped.'
              : ' checked in ' + ago(m.seen_s) + '.') });
      });
    }

    // WHAT IT IS DOING RIGHT NOW, one line per project it is working for.
    // Uploads are counted in PICTURES; every other job (the listing check,
    // reading the money, a test) is named in words.
    var doing = '';
    projects.forEach(function (p) {
      var w = p.node || {};
      var bits = [];
      if (w.uploading) bits.push('uploading ' + num(w.uploading));
      if (w.painting) bits.push('painting ' + num(w.painting));
      (w.jobs || []).forEach(function (j) { bits.push(esc(j)); });
      if (bits.length) {
        doing += row('pp-indent', tag(p, 'Working for ' + p.name) + bits.join(' · '), '',
          { title: 'What the Windows machine is doing for ' + p.name + ' right now.' });
      }
    });
    (P.shared_jobs || []).forEach(function (j) {
      doing += row('pp-indent', '<span class="pp-tag pp-tag-all">ALL</span>' + esc(j), '',
        { title: 'A job for every project at once.' });
    });
    if (!doing && n.total) {
      doing = row('pp-indent pp-quiet', 'resting: nothing to do right now', '',
        { title: 'Nothing is uploading and no other job is running. If a project '
                 + 'below shows pictures waiting to upload, they wait for the '
                 + 'daily upload run.' });
    }
    out += doing;

    // The nightly money read holds new work back; it clears itself.
    if (d.quiet && d.quiet.blocking) {
      out += row('pp-indent pp-warn-row', dot('warn') + 'quiet window: reading the money', '',
        { href: '/admin/earnings',
          title: 'Each night the machine finishes what it holds and reads the '
                 + 'money before taking new work. This clears itself.' });
    }
    return out;
  }

  // ── THE SERVER RENDERER (quote posters) ─────────────────────────────
  var R_TONE = { 'rendering': 'busy', 're-rendering': 'busy', 'idle': 'idle',
                 'paused': 'warn', 'waiting-for-engine': 'warn', 'error': 'bad' };
  var R_SAY = { 'rendering': 'rendering', 're-rendering': 're-rendering one',
                'idle': 'idle', 'paused': 'paused', 'waiting-for-engine': 'no engine yet',
                'error': 'error' };
  function rendererBlock(r, byslug) {
    if (!r) return '';
    var p = byslug[r.project];
    var state = r.state || '';
    var tone = R_TONE[state] || 'idle';
    // Which re-render (v337): one the owner sent back, or the site's own
    // re-render without a highlighted key word (2026-12-12).
    var say = state === 're-rendering' && r.why === 'plain' ? 're-rendering, no highlight'
      : state === 're-rendering' && r.why === 'colour' ? 're-rendering, no plum or green'
      : state === 're-rendering' && r.why === 'red' ? 're-rendering, no light red'
      : state === 're-rendering' && r.why === 'signature' ? 're-rendering, new signature'
      : state === 're-rendering' && r.why === 'firstline' ? 're-rendering, first line in the same font'
      : state === 're-rendering' && r.why === 'yours' ? 're-rendering one you sent back'
      : (R_SAY[state] || state);
    var out = row(tone === 'bad' ? 'pp-alarm' : '',
      dot(tone) + 'Renderer ' + tag(p, 'Renders ' + (p ? p.name : 'its project')),
      esc(state ? say : 'no report yet'),
      // Approve Artwork of the RENDERER's project: from inside another
      // project that link would open that project's queue instead.
      { href: p && !p.active ? '/admin/project/' + p.slug : '/admin/pipeline/review',
        title: 'The server renders ' + (p ? p.name : 'this project') + ' itself. Last report '
               + (r.age_s != null ? ago(r.age_s) : 'never') + '.' });
    var done = Number(r.done) || 0, total = Number(r.total) || 0;
    if (total) {
      out += '<div class="pp-indent pp-progress" title="' + esc(num(done) + ' of ' + num(total)
        + ' quotes rendered') + '">' + bar(done, total, tone === 'bad' ? 'bad' : 'busy')
        + '<span class="pp-progress-text">' + num(done) + ' of ' + num(total) + '</span></div>';
    } else if (r.done != null) {
      out += row('pp-indent pp-quiet', num(done) + ' rendered so far', '');
    }
    if (state === 'paused' && r.reason) {
      out += row('pp-indent pp-warn-row', esc(r.reason), '');
    }
    if (state === 'error' && r.last_error) {
      var last = String(r.last_error).trim().split('\n').pop();
      out += row('pp-indent pp-bad-row', esc(last), '', { title: r.last_error });
    }
    // The quote's title, never the engine's id (owner, 2026-12-08).
    if (state === 're-rendering' && r.titles && r.titles.length) {
      out += row('pp-indent pp-quiet', 'on ' + esc(r.titles.join(', ')), '');
    }
    var extra = [];
    if (r.failed) extra.push(num(r.failed) + ' failed');
    if (r.needs_look) extra.push(num(r.needs_look) + ' set aside');
    // How old the report is, always: a renderer that stopped writing looks
    // exactly like one still busy on the same chunk.
    if (r.age_s != null) extra.push('reported ' + ago(r.age_s));
    if (extra.length) {
      out += row('pp-indent pp-quiet pp-tiny', extra.join(' · '), '',
        { title: 'Failed: the engine could not make them. Set aside: the engine '
                 + 'judged them not good enough to show you.' });
    }
    return out;
  }

  // ── ONE PROJECT ─────────────────────────────────────────────────────
  // Only the lines that mean something for that project: a project with
  // no workers never says "0 to paint", and a zero is left out rather than
  // printed, so what IS there stands out.
  function projectBlock(p, d, renderer) {
    var here = function (path) { return p.active ? path : '/admin/project/' + p.slug; };
    var lines = '';
    if (p.active && d.needs_you) {
      lines += row('pp-you', dot('you') + 'waiting on you', num(d.needs_you),
        { href: '/admin/home',
          title: 'Things in this project that need a decision from you — the '
                 + 'same total as the numbers beside the menu.' });
    }
    if (p.prerendered && renderer && Number(renderer.total)) {
      lines += row('', 'rendered', num(renderer.done) + ' / ' + num(renderer.total),
        { title: 'Quotes the server has made, of all quotes in the batches.' });
    }
    if (p.painting) lines += row('', dot('busy') + 'painting now', num(p.painting),
      { href: here('/admin/pipeline'), title: 'Pictures the AI is painting this minute.' });
    if (p.at_openai) lines += row('', dot('busy') + 'at OpenAI (batch)', num(p.at_openai),
      { href: here('/admin/pipeline'),
        title: 'Sent in a batch and paid for; OpenAI answers within 24 hours.' });
    if (p.to_paint) {
      // Step 1 switched off (v266): the number waits on purpose, and says
      // so in amber, rather than reading as a jam.
      lines += row('', dot(p.step1_off ? 'warn' : 'queue') + 'waiting to paint', num(p.to_paint),
        { href: here('/admin/pipeline'),
          title: p.step1_off
            ? 'Step 1 painting is switched off, so these wait on purpose.'
            : 'Approved and queued for painting.' });
      if (p.step1_off) lines += row('pp-indent pp-warn-row pp-tiny', 'step 1 is switched off', '');
    }
    if (p.to_step2) lines += row('', dot('queue') + 'waiting for step 2', num(p.to_step2),
      { href: here('/admin/pipeline') });
    // Counted the same way as the project's nav badge: pictures, or for a
    // project with no workers, titles (one decision covers a quote's two colours).
    if (p.to_approve) lines += row('', dot('you') + 'to approve',
      num(p.to_approve),
      { href: here('/admin/pipeline/review'),
        title: p.sourcing ? 'Pictures waiting for you on Approve Artwork.'
          : 'Titles waiting for you on Approve Artwork (one decision covers all of a title\'s pictures).' });
    if (p.rerendering) lines += row('', dot('busy') + 're-rendering', num(p.rerendering),
      { href: here('/admin/pipeline'),
        title: 'Quotes back at the renderer. The ones you sent back go first, then the '
               + 'rest, most popular first. Each comes back to Approve Artwork.' });
    if (p.to_upload) lines += row('', dot('queue') + 'waiting to upload', num(p.to_upload),
      { href: here('/admin/pipeline') });
    if (p.active && d.run && !d.run.running) {
      lines += row('pp-warn-row', dot('warn') + 'pipeline: ' + esc(d.run.reason || 'not running'), '',
        { href: '/admin/pipeline',
          title: 'New work is not being handed out. Nothing is lost — anything '
                 + 'already in flight finishes.' });
    }
    if (!lines) lines = row('pp-quiet', 'nothing waiting', '');
    return '<div class="pp-proj' + (p.active ? ' is-active' : '') + '" style="--ptint:' + p.tint + '">'
      + '<a class="pp-proj-head" href="/admin/project/' + esc(p.slug) + '" title="Open '
      + esc(p.name) + '">' + tag(p) + '<span class="pp-proj-name">' + esc(p.name) + '</span>'
      + (p.active ? '<span class="pp-here">you are here</span>' : '') + '</a>'
      + lines + '</div>';
  }

  // ── THE WORKERS (people who find pictures) ──────────────────────────
  function workersBlock(d, projects) {
    var src = projects.filter(function (p) { return p.sourcing; });
    if (!src.length) return '';
    var tags = src.map(function (p) { return tag(p, 'Workers find pictures for ' + p.name); }).join('');
    var out = row('', dot(d.workers_online ? 'ok' : 'idle') + 'online now ' + tags,
      num(d.workers_online),
      { title: 'Paid workers whose screen has spoken to the site in the last 5 minutes.' });
    var a = d.last_worker_action;
    if (a) {
      out += '<a class="pp-row pp-action" href="/admin/audit" title="' + esc(a.text + ' · ' + a.when
        + ' — the newest activity-log entry made by a worker. Click to open the full log.')
        + '"><span class="pp-action-text">' + esc(a.text) + '</span>'
        + '<span class="pp-when">' + esc(a.when) + '</span></a>';
    }
    return out;
  }

  var lastBody = '';
  function render(d) {
    var P = d.panel || {};
    var projects = (P.projects || []).map(function (p, i) {
      return Object.assign({}, p, { tint: TINTS[i % TINTS.length] });
    });
    var byslug = {};
    projects.forEach(function (p) { byslug[p.slug] = p; });

    // ALARMS FIRST: red things from anywhere, in words with a link.
    var top = (d.alarms || []).map(function (a) {
      return '<a class="pp-alarm-line" href="' + esc(a.href) + '"><span class="pp-mark">!</span>'
        + esc(a.text) + '</a>';
    }).join('');
    // A worker wrote to you: a human is waiting on a human.
    if (d.chat_unread) {
      top += '<a class="pp-alarm-line" href="/admin/chat"><span class="pp-mark">✉</span>'
        + (d.chat_unread === 1 ? '1 new chat message' : num(d.chat_unread) + ' new chat messages')
        + '</a>';
    }

    var body = top
      + section('Machines', machineBlock(d, P, projects) + rendererBlock(P.renderer, byslug))
      + section('Projects', projects.map(function (p) {
          return projectBlock(p, d, P.renderer);
        }).join('') + (P.error ? row('pp-bad-row', esc(P.error), '') : ''))
      + section('Workers', workersBlock(d, projects));

    // REBUILT ONLY WHEN SOMETHING CHANGED. Replacing the same markup every
    // 15 seconds made hover flicker and would restart any animation; the
    // clock lives outside the rebuilt part so it never forces a rebuild.
    if (!panel.firstChild) {
      panel.innerHTML = '<div class="pp-title"><span>Live status</span>'
        + '<span class="pp-stamp mono" data-pp-stamp></span></div><div data-pp-body></div>';
    }
    if (body !== lastBody) {
      panel.querySelector('[data-pp-body]').innerHTML = body;
      lastBody = body;
    }
    panel.querySelector('[data-pp-stamp]').textContent =
      new Date().toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
    panel.hidden = false;

    // On a phone the panel lives in the closed menu, so the menu button
    // itself turns red when something is wrong.
    var toggle = document.getElementById('nav-toggle');
    if (toggle) toggle.classList.toggle('has-alarm', !!top);

    // On a short window the panel is below the fold of the sidebar, so an
    // alarm also gets a red pill that sticks to the sidebar's foot and
    // jumps down to the panel. Placed just before the panel, it rests
    // above it once you have scrolled there.
    var nAlarms = (d.alarms || []).length + (d.chat_unread ? 1 : 0);
    var pill = document.getElementById('pulse-alarm-pill');
    if (nAlarms && !pill) {
      pill = document.createElement('a');
      pill.id = 'pulse-alarm-pill';
      pill.className = 'pp-alarm-pill';
      pill.href = '#pulse-panel';
      pill.addEventListener('click', function (e) {
        e.preventDefault();
        panel.scrollIntoView({ behavior: 'smooth', block: 'end' });
      });
      panel.parentNode.insertBefore(pill, panel);
    }
    if (pill) {
      pill.hidden = !nAlarms;
      pill.textContent = '! ' + (nAlarms === 1 ? '1 thing needs you' : nAlarms + ' things need you')
        + ' — see below';
    }

    var b = d.badges || {};
    setBadge('browse', b.browse || 0);
    setBadge('revisions', b.revisions || 0);
    setBadge('skipped', b.skipped || 0);
    setBadge('review', b.review || 0);
    setBadge('greenlight', b.greenlight || 0);
    setBadge('attention', b.attention || 0);

    // Anyone else who wants this answer (the home page) hears it here.
    document.dispatchEvent(new CustomEvent('pulse', { detail: d }));
  }

  function tick() {
    fetch('/admin/api/pulse', { cache: 'no-store' })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (d) { if (d) render(d); })
      .catch(function () { /* a network blip must not blank the panel */ });
  }

  tick();
  setInterval(tick, 15000);
})();
