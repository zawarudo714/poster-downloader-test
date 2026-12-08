/* THE PAGE CARRIES ITS PROJECT (2026-12-08).

   The project you are in used to live only in a cookie, and a cookie is
   shared by every tab of the browser. With Travel Locations in one tab and
   Quote Posters in another, a click in one tab opened the project last
   chosen in the OTHER tab (owner's report, 2026-12-08).

   Now the page says which project it belongs to (<meta name="pd-project">,
   written by base.html) and everything that leaves the page carries it:

     * every same-origin fetch() and XMLHttpRequest gets the header
       X-Project: <slug>;
     * every same-origin link and form gets ?project=<slug> at the moment it
       is clicked or submitted (so a link opened in a new tab keeps it too);
     * the address bar gets ?project=<slug>, so a reload stays put.

   The server (projects.active_project) prefers the header, then the query
   parameter, then the cookie, and checks each against what the user may
   see. A redirect keeps the parameter (main.keep_project_on_redirect).
   Loaded in <head>, before any other script, so no early fetch is missed.
   tools/test_project_tabs.py proves two tabs on one cookie stay apart. */
(function () {
  'use strict';
  var meta = document.querySelector('meta[name="pd-project"]');
  var slug = meta ? (meta.getAttribute('content') || '') : '';
  if (!slug) return;

  var HEADER = 'X-Project';
  var PARAM = 'project';
  // Links that CHANGE the project on purpose, or leave it: never tagged.
  // The master dashboard (/admin) has no project either.
  var SKIP = /^\/(static\/|admin\/?$|admin\/project\/|admin\/projects\/exit|switch_project\/|logout|login)/;

  function sameOrigin(u) {
    try {
      var x = new URL(u, location.href);
      return x.origin === location.origin ? x : null;
    } catch (e) { return null; }
  }

  // A same-origin URL with ?project= added, or null when it must be left alone.
  function tagged(u) {
    var x = sameOrigin(u);
    if (!x || SKIP.test(x.pathname) || x.searchParams.has(PARAM)) return null;
    if (x.protocol !== 'http:' && x.protocol !== 'https:') return null;
    x.searchParams.set(PARAM, slug);
    return x;
  }

  window.PD_PROJECT = slug;
  // For a script that navigates by hand (location.href = ...).
  window.pdProjectUrl = function (u) {
    var x = tagged(u);
    return x ? (x.pathname + x.search + x.hash) : u;
  };

  // ── fetch ────────────────────────────────────────────────────────────
  var origFetch = window.fetch;
  if (origFetch) {
    window.fetch = function (input, init) {
      try {
        var isReq = (typeof Request !== 'undefined') && input instanceof Request;
        var url = isReq ? input.url : String(input);
        if (sameOrigin(url)) {
          var h = new Headers((init && init.headers) || (isReq ? input.headers : undefined));
          if (!h.has(HEADER)) {
            h.set(HEADER, slug);
            init = Object.assign({}, init || {}, { headers: h });
          }
        }
      } catch (e) { /* never break a request over a label */ }
      return origFetch.call(this, input, init);
    };
  }

  // ── XMLHttpRequest ───────────────────────────────────────────────────
  if (window.XMLHttpRequest) {
    var XP = XMLHttpRequest.prototype;
    var origOpen = XP.open, origSend = XP.send, origSet = XP.setRequestHeader;
    XP.open = function (method, url) {
      this.__pdSame = !!sameOrigin(url);
      this.__pdHas = false;
      return origOpen.apply(this, arguments);
    };
    XP.setRequestHeader = function (name) {
      if (String(name).toLowerCase() === HEADER.toLowerCase()) this.__pdHas = true;
      return origSet.apply(this, arguments);
    };
    XP.send = function () {
      if (this.__pdSame && !this.__pdHas) {
        try { origSet.call(this, HEADER, slug); } catch (e) { /* not opened */ }
      }
      return origSend.apply(this, arguments);
    };
  }

  // ── links (left, middle and right click: "open in new tab" keeps it) ─
  function onLink(e) {
    var a = e.target && e.target.closest ? e.target.closest('a[href]') : null;
    if (!a) return;
    var raw = a.getAttribute('href') || '';
    if (!raw || raw.charAt(0) === '#' || /^(javascript|mailto|tel|data|blob):/i.test(raw)) return;
    var x = tagged(a.href);
    if (x) a.setAttribute('href', x.pathname + x.search + x.hash);
  }
  document.addEventListener('click', onLink, true);
  document.addEventListener('auxclick', onLink, true);
  document.addEventListener('contextmenu', onLink, true);

  // ── forms ────────────────────────────────────────────────────────────
  document.addEventListener('submit', function (e) {
    var f = e.target;
    if (!f || f.tagName !== 'FORM') return;
    var action = f.getAttribute('action') || location.href;
    if (!sameOrigin(action)) return;
    if ((f.getAttribute('method') || 'get').toLowerCase() === 'get') {
      // A GET form replaces the action's query with its own fields.
      var x0 = sameOrigin(action);
      if (x0 && SKIP.test(x0.pathname)) return;
      if (!f.querySelector('input[name="' + PARAM + '"]')) {
        var inp = document.createElement('input');
        inp.type = 'hidden'; inp.name = PARAM; inp.value = slug;
        f.appendChild(inp);
      }
    } else {
      var x = tagged(action);
      if (x) f.setAttribute('action', x.pathname + x.search + x.hash);
    }
  }, true);

  // ── the address bar: a reload or a bookmark stays in this project ────
  try {
    var here = tagged(location.href);
    if (here) history.replaceState(history.state, '', here.pathname + here.search + here.hash);
  } catch (e) { /* not worth an error */ }
})();
