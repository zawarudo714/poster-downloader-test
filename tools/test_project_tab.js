// Smoke test of app/static/js/project_tab.js in Node with a fake page (fetch, XHR, links,
// address bar). Run by tools/test_project_tabs.py: node tools/test_project_tab.js app/static/js/project_tab.js
const fs = require('fs');
const src = fs.readFileSync(process.argv[2], 'utf8');
const seen = [];
const listeners = {};
global.location = new URL('http://site.test/admin/pipeline#upload');
global.history = { state: null, replaceState: (s, t, u) => { global.location = new URL(u, global.location.href); } };
global.document = {
  querySelector: (sel) => sel === 'meta[name="pd-project"]' ? { getAttribute: () => 'quotes' } : null,
  addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
  createElement: () => ({}),
};
global.window = global;
global.fetch = (input, init) => { seen.push({ url: String(input && input.url || input), h: new Headers(init && init.headers) }); return Promise.resolve(); };
class FakeXHR { open(m, u) { this.h = {}; } setRequestHeader(k, v) { this.h[k] = v; } send() { seen.push({ xhr: this.h }); } }
global.XMLHttpRequest = FakeXHR;
eval(src);
let fail = 0;
const t = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fail = 1; };
t(location.pathname + location.search + location.hash === '/admin/pipeline?project=quotes#upload', 'address bar tagged, hash kept: ' + location.href);
fetch('/admin/api/pulse', { cache: 'no-store' });
t(seen[0].h.get('X-Project') === 'quotes', 'same-origin fetch gets X-Project');
fetch('https://other.example/x');
t(!seen[1].h.get('X-Project'), 'another site gets no header');
fetch('/a', { headers: { 'Content-Type': 'application/json' } });
t(seen[2].h.get('X-Project') === 'quotes' && seen[2].h.get('Content-Type') === 'application/json', 'existing headers kept');
const x = new XMLHttpRequest(); x.open('GET', '/admin/x'); x.send();
t(seen[3].xhr['X-Project'] === 'quotes', 'XHR gets X-Project');
function link(href) {
  const a = { href: new URL(href, location.href).href, attrs: { href }, getAttribute(k) { return this.attrs[k]; }, setAttribute(k, v) { this.attrs[k] = v; } };
  listeners.click[0]({ target: { closest: () => a } });
  return a.attrs.href;
}
t(link('/admin/pipeline/review') === '/admin/pipeline/review?project=quotes', 'a link is tagged');
t(link('/admin/master?status=x#y') === '/admin/master?status=x&project=quotes#y', 'query and hash kept');
t(link('/admin/project/travel') === '/admin/project/travel', 'a project switch is not tagged');
t(link('/admin') === '/admin', 'the master dashboard is not tagged');
t(link('#top') === '#top', 'an in-page anchor is left alone');
t(link('https://fineartamerica.com/x') === 'https://fineartamerica.com/x', 'an outside link is left alone');
t(window.pdProjectUrl('/admin/pipeline/settings') === '/admin/pipeline/settings?project=quotes', 'pdProjectUrl');
process.exit(fail);
