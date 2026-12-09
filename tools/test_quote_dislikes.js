// Run: node tools/test_quote_dislikes.js
// The approve page's DISLIKES menu on a RE-RENDER mark (owner, 2026-12-08,
// v326). Lifts the functions out of the SHIPPED file (never a copy) and
// drives them with stand-ins: no browser needed.
//   * a new RE-RENDER mark opens the menu; unmarking closes it;
//   * the menu lists this poster's parts, what the quote already avoids
//     (ticked), and MORE: the engine's menu without what is already shown;
//   * a tick sets the list on BOTH colours' marks, and only on RE-RENDER marks;
//   * Esc / Enter close the menu before any other key acts;
//   * SAVE sends the list with a RE-RENDER (and nothing when none was loaded).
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

const env = `
  let avoidOpen = null, avoidMore = false, avoidMenu = null, renders = 0, saves = 0, opened = [];
  let tickMode = 'rerun', zoomAt = null, closed = 0;
  const lookCache = new Map();
  const decisions = new Map();
  const quoteKey = (t) => String(t.external_id);
  const esc = (s) => String(s);
  const PD = { noun: 'poster' };
  const saveDecisions = () => { saves += 1; };
  const renderQuotes = () => { renders += 1; };
  const openAvoid = (i) => { avoidOpen = i; opened.push(i); };
  const closeAvoid = () => { avoidOpen = null; closed += 1; };
  const refreshAvoid = () => {};
  const window = { PDKeys: { matches: (e, k) => e.key === k } };
  const titles = [{ external_id: 18, images: [{ poster_id: 1 }, { poster_id: 2 }] }];
  function quoteMark(t) { const d = decisions.get(t.images[0].poster_id); return d ? d.action : ''; }
  function setQuoteMark(t, a) { t.images.forEach((img) => (a ? decisions.set(img.poster_id, { action: a })
                                                             : decisions.delete(img.poster_id))); }
  ${['quoteDecision', 'avoidSet', 'avoidCount', 'setAvoid', 'menuName', 'tickRow', 'avoidPanelHtml', 'tickAvoid',
     'clickQuote', 'quotesKey', 'avoidClick'].map(lift).join('\n')}
  return { get avoidOpen() { return avoidOpen; }, set avoidOpen(v) { avoidOpen = v; },
           get avoidMore() { return avoidMore; },
           set avoidMore(v) { avoidMore = v; }, set avoidMenu(v) { avoidMenu = v; }, avoidClick,
           get saves() { return saves; }, get closed() { return closed; },
           lookCache, decisions, titles, avoidPanelHtml, tickAvoid, avoidSet, clickQuote, quotesKey,
           set tickMode(v) { tickMode = v; } };
`;
// quotesKey reads helpers it never reaches on Esc; stub them so the lift compiles.
const S = new Function(`
  const goPage = () => {}, pageOf = () => 0, keepPage = () => {}, flipColours = () => {},
        closeQuoteZoom = () => {}, reviewKeys = { keep: '9', rerun: '7' };
  let index = 0, perPage = 6;
  ${env}`)();

const t = S.titles[0];
// ── marking opens, unmarking closes ──────────────────────────────────────
S.clickQuote(0);
ok(S.avoidOpen === 0, 'a new RE-RENDER mark opens its dislikes menu');
S.clickQuote(0);
ok(S.avoidOpen === null, 'unmarking closes it');
S.tickMode = 'unusable';
S.clickQuote(0);
ok(S.avoidOpen === null, 'a DROP mark opens nothing');
S.decisions.clear();
S.tickMode = 'rerun';
S.clickQuote(0);

// ── the menu ─────────────────────────────────────────────────────────────
ok(S.avoidPanelHtml(t).includes('loading'), 'before the parts arrive: loading');
S.lookCache.set('18', { parts: [{ token: 'treatment:hero', part: 'Text style', name: 'Key word very large' },
                                { token: 'group:highlight', part: 'Key word', name: 'Highlighted key word' }],
                        avoided: ['frame:double'] });
S.avoidMenu = [{ token: 'group:highlight', part: 'Group', name: 'Highlighted' },
               { token: 'frame:double', part: 'Border', name: 'Double border' },
               { token: 'ink:red', part: 'Second colour', name: 'Red second colour' }];
let html = S.avoidPanelHtml(t);
ok(html.includes('data-avoid-token="treatment:hero"') && html.includes('Text style: Key word very large'),
   "this poster's parts are listed in plain words");
ok(/data-avoid-token="frame:double" checked/.test(html) && html.includes('Already avoided')
   && html.includes('Border: Double border'), 'what the quote already avoids is listed, ticked, by name');
ok(!html.includes('ink:red') && html.includes('MORE'), 'the full menu waits behind MORE');
const listEnd = html.indexOf('<div class="avoid-foot">');
ok(listEnd > 0 && html.indexOf('data-avoid-more') > listEnd,
   'MORE sits in the foot, outside the scrolling list (v329: a pressed button made the list overflow)');
S.avoidMore = true;
html = S.avoidPanelHtml(t);
ok(html.includes('data-avoid-token="ink:red"') && (html.match(/data-avoid-token="group:highlight"/g) || []).length === 1,
   'MORE lists the rest of the engine menu, nothing twice');

ok(html.includes('Key word: Highlighted<') || /Key word: Highlighted\s*<\/label>/.test(html),
   "a part's words come from the engine's current menu (v327: old posters keep old labels)");

S.lookCache.set('18', { ...S.lookCache.get('18'), keywords: ['watching'] });
ok(/Key word “watching”: Highlighted\s*<\/label>/.test(S.avoidPanelHtml(t))
   && !/Text style “watching”/.test(S.avoidPanelHtml(t)),
   'the key-word row names the word, and only that row (v330)');
S.lookCache.set('18', { ...S.lookCache.get('18'), keywords: [] });

// ── beside the poster, on the side with room (v327) ──────────────────────
function side(cardLeft, cardRight, pageWidth, gridLeft) {
  const panel = { offsetWidth: 320, dataset: {}, closest: () => card };
  const card = { getBoundingClientRect: () => ({ left: cardLeft, right: cardRight }),
                 parentElement: { getBoundingClientRect: () => ({ left: gridLeft }) } };
  const doc = { querySelector: () => panel, documentElement: { clientWidth: pageWidth } };
  new Function('document', `${lift('placeAvoid')}; placeAvoid();`)(doc);
  return panel.dataset.side;
}
ok(side(200, 460, 1400, 190) === 'right', 'room on the right: the box goes right of the poster');
ok(side(900, 1160, 1200, 190) === 'left', 'last column: the box goes left of the poster');
ok(side(200, 460, 600, 190) === 'over', 'no room either side: over the card, as before');

// ── ticks ────────────────────────────────────────────────────────────────
const before = S.saves;
S.tickAvoid(t, 'treatment:hero', true);
ok(S.decisions.get(1).avoid.includes('treatment:hero') && S.decisions.get(2).avoid.includes('treatment:hero')
   && S.decisions.get(1).avoid.includes('frame:double'), 'a tick lands on BOTH colours, on top of the old list');
ok(S.saves > before, 'and is remembered like any mark');
S.tickAvoid(t, 'frame:double', false);
ok(!S.decisions.get(2).avoid.includes('frame:double'), 'an untick takes it off the list');
S.decisions.set(2, { action: 'approve' });
S.tickAvoid(t, 'ink:red', true);
ok(!('avoid' in S.decisions.get(2)), 'only a RE-RENDER mark carries a list');

// ── keys ─────────────────────────────────────────────────────────────────
S.avoidOpen = 0;
let prevented = false;
S.quotesKey({ key: 'Escape', preventDefault() { prevented = true; } });
ok(S.avoidOpen === null && prevented, 'Esc closes the menu');
S.avoidOpen = 0;
S.quotesKey({ key: 'Enter', preventDefault() {} });
ok(S.avoidOpen === null, 'Enter closes it too');

// ── a double-click on a toggle counts once (v328: MORE opened and shut) ──
const press = (sels, detail) => ({ detail, target: { closest: (s) => (sels.includes(s) ? { dataset: { avoidOpen: '0' } } : null) } });
S.avoidMore = false;
S.avoidClick(press(['[data-avoid-panel]', '[data-avoid-more]'], 1));
S.avoidClick(press(['[data-avoid-panel]', '[data-avoid-more]'], 2));
ok(S.avoidMore === true, 'double-clicking MORE opens it and leaves it open');
S.avoidClick(press(['[data-avoid-panel]', '[data-avoid-more]'], 1));
ok(S.avoidMore === false, 'a later single click on LESS still closes it');
S.avoidOpen = null;
S.avoidClick(press(['[data-avoid-open]'], 1));
S.avoidClick(press(['[data-avoid-open]'], 2));
ok(S.avoidOpen === 0, 'double-clicking DISLIKES opens the box and leaves it open');
ok(S.avoidClick(press([], 1)) === false, 'a click outside the box is left to the poster');

// ── SAVE ─────────────────────────────────────────────────────────────────
ok(/avoid: d && d\.action === 'rerun' && fate !== 'left' && Array\.isArray\(d\.avoid\) \? d\.avoid : undefined/.test(src),
   'SAVE sends the list with a RE-RENDER, nothing when none was loaded');

// ── no function shadows another (v326: a new markOf silently replaced the
// page's own, which marks the travel cards) ─────────────────────────────
const seenAt = new Map();
const dups = [];
src.split('\n').forEach((line, n) => {
  const m = line.match(/^(\s*)(?:async )?function ([A-Za-z0-9_$]+)\(/);
  if (!m) return;
  const key = `${m[1].length}:${m[2]}`;
  if (seenAt.has(key)) dups.push(`${m[2]} (lines ${seenAt.get(key)} and ${n + 1})`);
  else seenAt.set(key, n + 1);
});
ok(!dups.length, `no two functions of the page share a name at the same level ${dups.join(', ')}`);

console.log(fails ? `${fails} FAILED` : 'ALL DISLIKES CHECKS PASSED');
process.exit(fails ? 1 : 0);
