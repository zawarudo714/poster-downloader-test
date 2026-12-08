// Run: node tools/test_quote_flip_zoom.js
// The approve page's F (flip colours) and middle-click zoom box (owner,
// 2026-12-08). Lifts the functions out of the SHIPPED files (never a copy)
// and drives them with a stand-in page: no browser needed.
//   * F swaps each card's picture IN PLACE (no redraw) and back again;
//   * SAVE never reads the flip (the normal colour carries the mark);
//   * the warm-up fetches this page's other colours and the next page;
//   * the zoom box opens the poster, F flips inside it and keeps the zoom,
//     every other key is held, Esc / the zoom's own end closes it;
//   * image_zoom.js calls the page back only when HE ends the zoom.
const fs = require('fs');
const path = require('path');
const root = path.resolve(__dirname, '..');
const src = fs.readFileSync(path.join(root, 'app/static/js/admin_review_images.js'), 'utf8');
function lift(name) {
  const at = src.indexOf('function ' + name + '(');
  if (at < 0) throw new Error('missing ' + name);
  let i = src.indexOf('{', at), depth = 0;
  for (; i < src.length; i++) {
    if (src[i] === '{') depth++;
    if (src[i] === '}' && --depth === 0) break;
  }
  return src.slice(at, i + 1);
}
let fails = 0;
const ok = (c, m) => { console.log((c ? 'PASS ' : 'FAIL ') + m); if (!c) fails++; };

// ── a stand-in page ──────────────────────────────────────────────────────
function el(attrs = {}) {
  return { dataset: {}, hidden: false, textContent: '', classList: { toggle() {} },
           setAttribute() {}, _src: attrs.src || '', srcSets: 0,
           getAttribute(n) { return n === 'src' ? this._src : null; },
           set src(v) { this._src = v; this.srcSets += 1; }, get src() { return this._src; },
           ...attrs };
}
const env = `
  let titles = [], flipped = false, perPage = 3, index = 0, zoomAt = null;
  let renders = 0, kept = 0, images = [];
  const reviewKeys = { keep: '9', rerun: '7' };
  const PD = { started: 0, resets: 0, zoomed: false, onEnd: null };
  const window = {
    PDKeys: { matches: (e, k) => e.key === k },
    PDZoom: { start: (img, o) => { PD.started++; PD.zoomed = true; PD.onEnd = o.onEnd; },
              reset: () => { PD.resets++; PD.zoomed = false; },
              isZoomed: () => PD.zoomed },
  };
  const page = { cards: [], zoom: el({ hidden: true }), zimg: el(), cap: el(), flip: el() };
  const $ = (sel) => ({ '[data-quote-zoom]': page.zoom, '[data-quote-zoom-img]': page.zimg,
                        '[data-quote-zoom-caption]': page.cap,
                        '[data-action="quotes-flip"]': page.flip })[sel] || null;
  const document = { querySelectorAll: () => page.cards };
  class Image { set src(v) { images.push(v); } }
  const warmed = new Set();
  const warmHeld = [];
  const zoomBox = () => $('[data-quote-zoom]');
  const zoomImg = () => $('[data-quote-zoom-img]');
  function shownVersion(img) { return { preview_url: '/p/' + img.poster_id, attempt: 1 }; }
  function renderQuotes() { renders++; }
  function keepPage() { kept++; }
  function pageCount() { return Math.max(1, Math.ceil(titles.length / perPage)); }
  ${lift('quoteShown')}
  ${lift('colourLabel')}
  ${lift('pageOf')}
  ${lift('goPage')}
  ${lift('warm')}
  ${lift('otherColour')}
  ${lift('warmUrls')}
  ${lift('warmPage')}
  ${lift('flipColours')}
  ${lift('showInZoom')}
  ${lift('zoomOn')}
  ${lift('openQuoteZoom')}
  ${lift('closeQuoteZoom')}
  ${lift('quotesKey')}
  return {
    set: (o) => { titles = o.titles; flipped = false; index = o.index || 0; page.cards = o.cards; },
    shown: quoteShown, flip: flipColours, warmUrls, warmPage, goPage, open: openQuoteZoom,
    key: (k) => { const e = { key: k, code: '', preventDefault() {} }; quotesKey(e); },
    st: () => ({ flipped, renders, kept, zoomAt, images, PD, page }),
  };`;
const S = new Function('el', env)(el);

// Quote n has White poster n*10+1 and Black poster n*10+2.
const Q = (n) => ({ external_id: n, title: 'Quote ' + n,
                    images: [{ poster_id: n * 10 + 1, variant: 'W' },
                             { poster_id: n * 10 + 2, variant: 'B' }] });
const titles = [Q(1), Q(2), Q(3), Q(4), Q(5), Q(6), Q(7)];
const card = (i) => {
  const pic = el(), label = el();
  return { dataset: { quoteCard: String(i) }, pic, label,
           querySelector: (s) => (s === '[data-quote-img]' ? pic : label) };
};
const cards = [card(0), card(1), card(2)];
cards.forEach((c, i) => { c.pic._src = '/p/' + (i % 2 === 0 ? (i + 1) * 10 + 1 : (i + 1) * 10 + 2); });
S.set({ titles, cards });

// ── the normal colours ───────────────────────────────────────────────────
ok(S.shown(0).variant === 'W' && S.shown(1).variant === 'B', 'normal page: White, Black, White ...');

// ── F flips in place ─────────────────────────────────────────────────────
const r0 = S.st().renders;
S.flip();
ok(cards[0].pic.src === '/p/12' && cards[1].pic.src === '/p/21' && cards[2].pic.src === '/p/32',
   `F shows the other colour of every card (${cards.map((c) => c.pic.src)})`);
ok(/Black/.test(cards[0].label.textContent) && /White/.test(cards[1].label.textContent),
   'the caption says the colour now shown');
ok(S.st().renders === r0, 'no redraw: the same picture elements are changed in place');
ok(S.shown(0, false).variant === 'W', 'the normal choice (what SAVE uses) ignores the flip');
S.flip();
ok(cards[0].pic.src === '/p/11' && cards[1].pic.src === '/p/22', 'F again: back to normal');

// ── SAVE sends the normal colour, never the flipped one ─────────────────
ok(/quotesMode && img !== quoteShown\(ti, false\)\) return;/.test(src),
   'SAVE picks the colour with quoteShown(ti, false), so a flip cannot change what is sent');

// ── the warm-up ──────────────────────────────────────────────────────────
const urls = S.warmUrls(0);
ok(JSON.stringify(urls) === JSON.stringify(['/p/12', '/p/21', '/p/32', '/p/42', '/p/51', '/p/62']),
   `warm-up: this page's other colours, then the next page's normal ones (${urls})`);
S.warmPage(0); S.warmPage(0); S.warmPage(0);
const got = S.st().images;
ok(urls.every((u) => got.includes(u)) && new Set(got).size === got.length,
   `each picture is fetched once, however often the page is drawn (${got.length} fetches)`);
S.flip();
const urlsF = S.warmUrls(0);
ok(urlsF.slice(0, 3).join() === '/p/11,/p/22,/p/31', 'while flipped, the other colours are the normal ones');
S.flip();

// ── a page change ends the flip ─────────────────────────────────────────
S.flip(); S.goPage(1);
ok(S.st().flipped === false, 'turning the page shows the next page in its normal colours');
S.goPage(0);

// ── the zoom box ─────────────────────────────────────────────────────────
const st = S.st();
S.open(2);
ok(!st.page.zoom.hidden && st.page.zimg.src === '/p/31' && S.st().zoomAt === 2,
   'middle-click opens the box on that poster, in the colour on the card');
ok(st.PD.started === 1 && typeof st.PD.onEnd === 'function',
   'the shared zoom is switched on at once, with a callback for when he ends it');
ok(/Quote 3/.test(st.page.cap.textContent), 'the box says which quote it is');
S.key('f');
ok(st.page.zimg.src === '/p/32' && S.st().flipped, 'F inside the box flips that poster');
ok(st.PD.started === 1 && st.PD.resets === 0, 'and keeps the zoom where it was (not restarted)');
S.key('9');
ok(S.st().kept === 0 && S.st().zoomAt === 2, 'keep (9) is held while the box is open');
S.key('Escape');
ok(st.page.zoom.hidden && S.st().zoomAt === null, 'Esc closes the box');
S.flip();
S.open(1);
st.PD.onEnd();
ok(st.page.zoom.hidden && S.st().zoomAt === null, "the zoom's own end (middle button) closes the box");
S.key('9');
ok(S.st().kept === 1, 'control: with the box closed, 9 keeps the page again');

// ── image_zoom.js calls back only when HE ends the zoom ──────────────────
const zsrc = fs.readFileSync(path.join(root, 'app/static/js/image_zoom.js'), 'utf8');
const H = { win: {}, doc: {} };
const addTo = (where) => (type, fn) => { (where[type] = where[type] || []).push(fn); };
const fire = (where, type, e) => (where[type] || []).forEach((fn) => fn(e));
const zwin = { addEventListener: addTo(H.win) };
const zdoc = { addEventListener: addTo(H.doc), activeElement: null };
new Function('window', 'document', 'CSS', zsrc)(zwin, zdoc, { escape: (s) => s });
const img = { dataset: { zoomKey: 'quote-zoom' }, offsetWidth: 100, offsetHeight: 150, style: {},
              classList: { add() {}, remove() {}, toggle() {} }, isConnected: true };
img.closest = (s) => (s === 'img[data-zoomable]' ? img : null);
let ended = 0;
const Z = zwin.PDZoom;
Z.start(img, { onEnd: () => { ended += 1; } });
ok(Z.isZoomed(), 'PDZoom.start switches the zoom on for the page');
Z.reset();
ok(ended === 0 && !Z.isZoomed(), "a reset the page asks for does not call the page back");
Z.start(img, { onEnd: () => { ended += 1; } });
const keyEv = { key: 'Escape', preventDefault() {}, stopImmediatePropagation() {} };
fire(H.win, 'keydown', keyEv);
ok(ended === 1 && !Z.isZoomed(), 'Esc ends the zoom and calls the page back (one press closes the box)');
Z.start(img, { onEnd: () => { ended += 1; } });
fire(H.win, 'mousedown', { button: 1, target: img, preventDefault() {} });
ok(ended === 2 && !Z.isZoomed(), 'the middle button on the zoomed picture does the same');
Z.start(img, {});
fire(H.win, 'keydown', keyEv);
ok(ended === 2, 'a zoom started without a callback ends as before (Worker Images, cards)');

console.log(fails ? `\n${fails} FAILED` : '\nALL FLIP AND ZOOM CHECKS PASSED');
process.exit(fails ? 1 : 0);
