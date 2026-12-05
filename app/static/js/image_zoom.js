/* Middle-click zoom for any picture marked `data-zoomable` (v309, owner
   2026-12-05): Worker Images' and Changes Requested's zoom box, and every
   picture on an Approve Artwork card.

     middle-click   zoom in at the mouse / end the zoom
     mouse wheel    zoom in and out at the mouse, 1x to 8x
     left drag      move the zoomed picture
     Esc            end the zoom (before the page's own Esc)

   HOW: the picture itself is scaled with a CSS transform and clipped back
   to its own box with clip-path, so nothing around it moves, no wrapper is
   needed and every page's layout rules keep working. Low-quality pictures
   zoom too: the owner uses it to make out a structure.

   The browser's own middle-button autoscroll is switched off over the
   pictures and inside any `data-zoom-area` (the zoom box, the review card),
   because it scrolled the page behind the box (owner, 2026-12-05).

   One picture is zoomed at a time. A page that redraws its pictures calls
   PDZoom.restore() after the redraw: the zoom follows `data-zoom-key`, so a
   mark or colour change on Approve Artwork does not throw it away. */
(function () {
  'use strict';

  const MAX = 8;
  const STEP = 1.25;          // one wheel notch
  let active = null;          // the zoomed <img>
  let key = null;             // its data-zoom-key, to find it after a redraw
  let z = null;               // { s, tx, ty } in the picture's own pixels
  let drag = null;            // { x, y, tx, ty, moved }

  const zoomable = (el) => (el && el.closest) ? el.closest('img[data-zoomable]') : null;

  function paint() {
    if (!active || !z) return;
    const w = active.offsetWidth, h = active.offsetHeight;
    // Not laid out yet (a redrawn card still loading): wait for its load
    // event rather than clamp the position against a zero-sized box.
    if (!w || !h) return;
    // Keep the picture covering its own box: no empty edge can be dragged in.
    z.tx = Math.min(0, Math.max(w - w * z.s, z.tx));
    z.ty = Math.min(0, Math.max(h - h * z.s, z.ty));
    active.style.transformOrigin = '0 0';
    active.style.transform = `translate(${z.tx}px, ${z.ty}px) scale(${z.s})`;
    // clip-path is in the picture's own (untransformed) pixels: the part
    // that lands back on the original box is what stays visible.
    const l = -z.tx / z.s, t = -z.ty / z.s;
    const r = w - (w - z.tx) / z.s, b = h - (h - z.ty) / z.s;
    active.style.clipPath = `inset(${t}px ${r}px ${b}px ${l}px)`;
    // `is-zoomed` also hides the signature preview over a zoomed poster
    // (style.css): it sits by percentages and would float in the wrong place.
    active.classList.add('is-zoomed');
  }

  function clear(img) {
    if (!img) return;
    img.style.transform = '';
    img.style.transformOrigin = '';
    img.style.clipPath = '';
    img.classList.remove('is-zoomed', 'is-dragging');
  }

  function reset() {
    clear(active);
    active = null; key = null; z = null; drag = null;
  }

  // The mouse in the picture's own box, whatever the zoom.
  function pointIn(img, e) {
    const r = img.getBoundingClientRect();     // the transformed box
    const tx = (img === active && z) ? z.tx : 0;
    const ty = (img === active && z) ? z.ty : 0;
    return { x: e.clientX - (r.left - tx), y: e.clientY - (r.top - ty) };
  }

  function zoomTo(s2, p) {
    s2 = Math.min(MAX, Math.max(1, s2));
    z.tx = p.x - (p.x - z.tx) * (s2 / z.s);
    z.ty = p.y - (p.y - z.ty) * (s2 / z.s);
    z.s = s2;
    paint();
  }

  function start(img, e) {
    reset();
    active = img; key = img.dataset.zoomKey || null;
    z = { s: 1, tx: 0, ty: 0 };
    // The first step is the picture's real size, like a browser tab — at
    // least 2x so a small picture still gets bigger, at most 4x so a huge
    // one does not jump past what the wheel can walk back.
    const w = img.offsetWidth || 1, h = img.offsetHeight || 1;
    const real = Math.max((img.naturalWidth || 0) / w, (img.naturalHeight || 0) / h);
    zoomTo(Math.min(4, Math.max(2, real || 2)), pointIn(img, e));
  }

  // ── Middle button: toggle, and never the browser's autoscroll ─────────
  window.addEventListener('mousedown', (e) => {
    if (e.button !== 1) return;
    const img = zoomable(e.target);
    if (!img && !(e.target.closest && e.target.closest('[data-zoom-area]'))) return;
    e.preventDefault();                       // no autoscroll
    if (!img) return;
    if (img === active) reset(); else start(img, e);
  }, true);
  // A middle click on a picture inside a link must not open a new tab.
  window.addEventListener('auxclick', (e) => {
    if (e.button === 1 && zoomable(e.target)) e.preventDefault();
  }, true);

  // ── Wheel: zoom in and out at the mouse, only on the zoomed picture ───
  window.addEventListener('wheel', (e) => {
    if (!active || zoomable(e.target) !== active) return;
    e.preventDefault();
    zoomTo(z.s * (e.deltaY < 0 ? STEP : 1 / STEP), pointIn(active, e));
  }, { passive: false, capture: true });

  // ── Left drag: move the zoomed picture ────────────────────────────────
  // Taken in the capture phase and stopped there, so the page's own drag
  // (the signature) and click handlers never see a drag meant for the zoom.
  window.addEventListener('pointerdown', (e) => {
    if (e.button !== 0 || !active || zoomable(e.target) !== active) return;
    drag = { x: e.clientX, y: e.clientY, tx: z.tx, ty: z.ty, moved: false };
    active.classList.add('is-dragging');
    e.preventDefault();
    e.stopPropagation();
  }, true);
  window.addEventListener('pointermove', (e) => {
    if (!drag || !active) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    z.tx = drag.tx + dx; z.ty = drag.ty + dy;
    paint();
  }, true);
  window.addEventListener('pointerup', () => {
    if (!drag) return;
    if (active) active.classList.remove('is-dragging');
    // A drag is not a click: swallow the one click that follows it.
    if (drag.moved) {
      const eat = (ev) => { ev.preventDefault(); ev.stopPropagation(); };
      window.addEventListener('click', eat, { capture: true, once: true });
      setTimeout(() => window.removeEventListener('click', eat, true), 0);
    }
    drag = null;
  }, true);

  // ── Esc ends the zoom first; the page's Esc only on the next press ────
  window.addEventListener('keydown', (e) => {
    if (e.key !== 'Escape' || !active) return;
    const ae = document.activeElement;
    if (ae && ['INPUT', 'SELECT', 'TEXTAREA'].includes(ae.tagName)) return;
    reset();
    e.preventDefault();
    e.stopImmediatePropagation();
  }, true);

  // A new picture in the same <img> (the zoom box stepping) starts unzoomed;
  // a redrawn card picks its zoom back up once the picture has a size.
  document.addEventListener('load', (e) => {
    const img = e.target;
    if (!img || img.tagName !== 'IMG') return;
    if (img === active && !key) { reset(); return; }
    if (img === active) paint();
  }, true);
  window.addEventListener('resize', reset);

  // After a page redraws its pictures: find the zoomed one by its key and
  // zoom it again. A picture that is gone (another title) ends the zoom.
  function restore() {
    if (!key || !z) { if (active && !active.isConnected) reset(); return; }
    if (active && active.isConnected) { paint(); return; }
    const img = document.querySelector(`img[data-zoomable][data-zoom-key="${CSS.escape(key)}"]`);
    if (!img) { active = null; key = null; z = null; drag = null; return; }
    active = img;
    paint();
  }

  window.PDZoom = { reset, restore, isZoomed: () => !!active };
})();
