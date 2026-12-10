"""Quote posters on FineArtAmerica: the per-product steps (text PNG on each product, orientation, background colour,
size with the ink inside the visible line, some products off). Runs inside `MarketplaceUploader.upload_one` as its
`before_submit` step, after the travel steps typed title/keywords/description and before Submit.

Source of every number and selector: quote_engine/FAA_UPLOAD_PAGE.md and quote_engine/DECISIONS.md (MEASURED and
owner-decided 2026-12-07). Only quotes need this; travel never calls it. The test harness
quote_engine/uploader/faa_quote_upload.py imports this same module, so the node and the tests share one copy.
"""
from __future__ import annotations

import time
from pathlib import Path

from selenium.webdriver import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait

from .uploader import UploadError

# Products that keep the poster (owner): Prints has no product image; Stickers keep the poster.
KEEP_POSTER = {"sticker"}
# owner: Phone Cases odd sizing; Ornaments (2026-12-07) because the buyer picks a cut-out shape (oval, star, heart,
# bell, tree, stocking) that cuts the text whatever the size. Neither can be turned off in the account defaults.
SWITCH_OFF = {"phonecase", "ornament"}
PAPER = {"white": "efece6", "black": "21201f"}   # engine-measured paper colours (HANDOFF.md)
TOUCH_TOL = 5                                    # units of the green box; screen rounding measured 0-5 (3 failed 2 of 18)
SNAP_LOW = 0.9                                   # FineArtAmerica snaps a side to the box within +-10%
# Visible area (owner 2026-12-07, "ink inside"): the editor's dashed green box is the PRINT box incl. bleed; FAA's
# public page draws a solid green line inside it (#borderDiv in /css/productConfigurator/<product>.css) and past it
# is seam or bleed. Margin per side as a share of the box, the LARGEST over every size of the product, read from that
# CSS 2026-12-07. Missing = FAA draws no line. Detector: check_visible_area.py (re-reads FAA's CSS, flags changes).
VISIBLE_MARGIN = {"throwpillow": .052, "puzzle": .05, "pouch": .07, "totebag": .051, "showercurtain": .02,
                  "towel": .025, "yogamat": .02, "spiralnotebook": .022, "blanket": .025, "tapestry": .025,
                  "duvetcover": .0145}
ROUND = {"beachtowelround"}                      # printed area is the circle inside the box (FAA hides its line)
NO_SNAP = 0.89                                   # FAA's snap window is (0.90, 1.10) of a side (updateArtworkProduct2026
                                                 # .js); the slider lands within ~1%, so a shrunk size aims below it
# Safety gap (owner 2026-12-07, "Keep 1% gap"): the ink stays at least GAP of the box side INSIDE the visible
# line (Jefferson v3 pillow cleared it by 1 unit = 0.2%, too tight for a sewn seam). Checked on the SAVED values,
# with no slack: a product whose saved size breaks it is never submitted.
GAP = 0.01


_log = print


def set_logger(fn) -> None:
    """The node passes its own logger (one line per step lands in the node log); the test harness prints."""
    global _log
    _log = fn


def log(msg: str) -> None:
    _log(msg)


# ---------------------------------------------------------------- page helpers
def js(d, script: str, *args):
    return d.execute_script(script, *args)


def wait_for(d, fn, timeout: float, what: str):
    try:
        return WebDriverWait(d, timeout, poll_frequency=0.1).until(lambda _d: fn())
    except Exception:
        raise RuntimeError(f"timed out after {timeout:.0f}s waiting for: {what}")


def product_keys(d) -> list[str]:
    return js(d, "return typeof products==='undefined' ? [] : Object.keys(products);")


def pstate(d, key: str) -> dict:
    """The product's own numbers: geometry from the page script, saved values from the hidden fields."""
    return js(d, """
      const k=arguments[0], p=products[k], g=n=>{const e=document.getElementById(p.uniqueId+'-'+n+'-'+p.productId);
        return e? e.value : null;};
      const o=document.getElementById('productOptionContainerDiv-'+k);
      const bar=o && o.querySelector('.sliderbar'), run=o && o.querySelector('.sliderRunner');
      const sel=o && o.querySelector('select[name=orientationSelect]');
      const fs=document.getElementById('inputProductActive-'+k);
      return {pW:p.productWidth, pH:p.productHeight, fW:p.fullSizeImageWidth, fH:p.fullSizeImageHeight,
        smin:p.slideBarMinimumScalePercentage, smax:p.slideBarMaximumScalePercentage,
        x:+g('targetx'), y:+g('targety'), w:+g('imagewidth'), h:+g('imageheight'), mw:+g('modelwidth'),
        mh:+g('modelheight'), bg:g('backgroundcolor'), img:g('imageid'), orient:g('orientation'),
        orientOpts: sel? [...sel.options].map(x=>x.value) : [], forSale: fs? fs.checked : null,
        barPct: bar? parseFloat(bar.style.left) : null, runW: run? run.getBoundingClientRect().width : null,
        hasColour: !!(o && o.querySelector('.farbColor'))};""", key) | {"name": key.split("-")[0]}


def center(d, el):
    js(d, "arguments[0].scrollIntoView({block:'center'});", el)   # instant (no smooth scroll), no pause needed


# Speed (owner 2026-12-07: "less time between actions"): instead of fixed pauses, wait until the page has no
# request of its own still running. A hook counts the page's XMLHttpRequests; installed once per form.
_XHR_HOOK = """if(!window.__qp){window.__qp=0;const s=XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.send=function(){window.__qp++;this.addEventListener('loadend',()=>{window.__qp--;});
  return s.apply(this,arguments);};} return window.__qp;"""


def settle(d, most: float = 8.0):
    """Wait until the page's requests are done, at most `most` seconds (a hung request must not stall the run;
    the checks before Submit read every saved value anyway)."""
    end = time.time() + most
    while time.time() < end:
        if js(d, _XHR_HOOK) <= 0:
            return
        time.sleep(0.1)


def click(d, el):
    """Script click, as the travel uploader's js_click: FineArtAmerica's banners swallow coordinate clicks
    (2026-12-07: a real click on Upload Image did nothing). Only the size slider needs the real mouse."""
    center(d, el)
    d.execute_script("arguments[0].click();", el)


def open_product(d, key: str):
    """Open the row and its customize view (Size / Image tabs)."""
    box = d.find_element(By.ID, f"productDiv-{key}")
    if not box.is_displayed():
        click(d, d.find_element(By.CSS_SELECTOR, f"button.buttonAdditionalDetails[data-target-id='{key}']"))
        wait_for(d, box.is_displayed, 15, f"{key} row to open")
    # Visibility from the page itself: Selenium's size read a closed panel as open (2026-12-07, colour step failed).
    shown = lambda: js(d, "const e=document.getElementById('customizeContainerDiv-'+arguments[0]);"
                          "return !!(e && e.offsetParent && e.getBoundingClientRect().height > 50);", key)
    if not shown():
        click(d, d.find_element(By.CSS_SELECTOR, f"#{key}Container a.buttonCustomizeShow"))   # a toggle
        wait_for(d, shown, 15, f"{key} customize view")


def tab(d, key: str, name: str):
    t = d.find_element(By.ID, f"productConfigurationTab-{key}-{name}")
    if "productConfigurationTabSelected" not in (t.get_attribute("class") or ""):
        click(d, t)
        time.sleep(0.1)


# ---------------------------------------------------------------- the quote-only product steps
def upload_text_png(d, uid: str, text_png: Path):
    key = f"greetingcard-{uid}"
    open_product(d, key)
    tab(d, key, "image")
    d.find_element(By.ID, f"uploadArtworkImage-{key}").send_keys(str(text_png))
    click(d, d.find_element(By.CSS_SELECTOR, f"#productDiv-{key} a[href*='uploadArtworkImage2026']"))
    t0 = time.time()
    wait_for(d, lambda: js(d, """return Object.keys(products).every(k =>
               document.querySelectorAll('#artworkImageDiv-'+k+' img.artworkImage').length >= 2);"""),
             600, "the text PNG to appear in every product's Image tab")
    log(f"text PNG uploaded in {time.time() - t0:.0f}s; offered to all products")


def best_orientation(st: dict, ratio: float) -> str | None:
    """Owner: pick the orientation that prints the larger image. Other orientation = the box turned (measured)."""
    if len(st["orientOpts"]) != 2:
        return None
    def area(W, H):
        s = min(W / ratio, H)                    # contain-fit height for width/height = ratio
        return s * ratio * s
    here, turned = area(st["pW"], st["pH"]), area(st["pH"], st["pW"])
    if turned > here * 1.001:
        return [v for v in st["orientOpts"] if v != st["orient"]][0]
    return None


def set_orientation(d, key: str, ratio: float):
    st = pstate(d, key)
    want = best_orientation(st, ratio)
    if want is None:
        return
    before = (st["mw"], st["mh"])
    sel = d.find_element(By.CSS_SELECTOR, f"#productOptionContainerDiv-{key} select[name=orientationSelect]")
    center(d, sel)
    Select(sel).select_by_value(want)
    wait_for(d, lambda: (pstate(d, key)["mw"], pstate(d, key)["mh"]) != before, 30, f"{key} orientation change")
    settle(d)


def select_text_image(d, key: str):
    """Image '1' = the text PNG ('0' = the poster). Calls the page's own selectArtworkImage2026, which is what the
    thumbnail link runs. Measured 2026-12-07: its request (queryArtworkImages2026.php) can hang with the spinner
    forever (Shower Curtain), and reloaded thumbnails link to a `...2025` function the page does not define."""
    tab(d, key, "image")
    uid, product = key.rsplit("-", 1)[1], key.rsplit("-", 1)[0]
    for attempt in range(3):
        js(d, "selectArtworkImage2026(arguments[0], arguments[1], '1');", uid, product)
        try:
            wait_for(d, lambda: pstate(d, key)["img"] == "1", 40, f"{key} to switch to the text PNG")
            break
        except RuntimeError:
            log(f"{product}: image switch hung (attempt {attempt + 1}), asking again")
    else:
        raise UploadError(f"{product}: FineArtAmerica did not switch to the text PNG after 3 tries")
    settle(d)                                    # the switch also reloads the product (refreshProductDiv2026)
    tab(d, key, "size")


def set_colour(d, key: str, hexcol: str):
    st = pstate(d, key)
    if not st["hasColour"] or (st["bg"] or "").lower() == hexcol:
        return
    tab(d, key, "size")                          # the colour box lives on Size / Position / Color (2026-12-07)
    f = d.find_element(By.CSS_SELECTOR, f"#{key}Container .farbColor")
    if not f.is_displayed():
        click(d, d.find_element(By.CSS_SELECTOR, f"#{key}Container .optionBox"))   # opens .pickersBox
        try:
            wait_for(d, f.is_displayed, 1.5, "colour field")
        except RuntimeError:
            pass
    if not f.is_displayed():
        more = [e for e in d.find_elements(By.XPATH, f"//*[@id='{key}Container']//*[normalize-space(text())='Show More Colors']")
                if e.is_displayed()]
        if more:
            click(d, more[0])
    wait_for(d, f.is_displayed, 10, f"{key} colour code field to show")
    center(d, f)
    f.click()
    js(d, "arguments[0].value='';", f)          # Ctrl+A did not select here: typing landed mid-text (2026-12-07)
    f.send_keys("#" + hexcol)
    f.send_keys(Keys.END)                        # the colour applies on a key release (measured)
    wait_for(d, lambda: (pstate(d, key)["bg"] or "").lower() == hexcol, 20, f"{key} background colour")
    js(d, "document.querySelector('#'+arguments[0]+'Container .pickersBox').style.display='none';", key)
    settle(d)                                    # the colour change re-saves the size (updateimage)


def ink_of(text_png: Path) -> dict:
    """Where the text PNG has ink (text and frame), as offsets from the canvas centre in shares of the canvas.

    Pillow only (the node has no numpy). Ink is marked at FULL size first, then the mask is shrunk to 1/8 keeping any
    cell that holds one ink pixel (averaging first lost faint 1-pixel lines). Per row only the outer corners of the
    leftmost and rightmost ink cell are kept: for a centred circle or rectangle those decide whether the row is inside."""
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(text_png) as im:
        W0, H0 = im.size
        a = im.getchannel("A").point(lambda v: 255 if v > 20 else 0).reduce(8).point(lambda v: 255 if v else 0)
    box = a.getbbox()
    if box is None:
        raise UploadError(f"{text_png.name} has no ink")
    # Cell n covers original pixels [8n, 8n+8), cut at the image edge. Measured against the ORIGINAL size: a side that
    # is not a multiple of 8 made the 1/8 map slightly stretched (test 2026-12-07: 111 false passes on such shapes).
    fx = lambda n: min(8 * n, W0) / W0 - .5      # noqa: E731
    fy = lambda n: min(8 * n, H0) / H0 - .5      # noqa: E731
    px = a.load()
    pts = []
    for yy in range(box[1], box[3]):
        xs = [xx for xx in range(box[0], box[2]) if px[xx, yy]]
        if xs:                                   # the cells' OUTER corners: the test found centres half a cell short
            lu, ru = fx(xs[0]), fx(xs[-1] + 1)
            for v in (fy(yy), fy(yy + 1)):
                pts += [(lu, v), (ru, v)]
    return {"pts": pts, "l": fx(box[0]), "r": fx(box[2]), "t": fy(box[1]), "b": fy(box[3])}


def _round_q(ink: dict, dx: float, dy: float, w: float, h: float, rx: float, ry: float) -> float:
    """Largest normalised radius of any ink cell (1 = on the circle/ellipse)."""
    return max(((dx + u * w) / rx) ** 2 + ((dy + v * h) / ry) ** 2 for u, v in ink["pts"])


def ink_room(name: str, W: float, H: float, w: float, h: float, ink: dict, tol: float = 0) -> float:
    """Largest factor k for an image of w x h centred in the W x H box with its ink inside the visible area."""
    if name in ROUND:
        return 1 / _round_q(ink, 0, 0, w, h, W * (.5 - GAP) + tol, H * (.5 - GAP) + tol) ** .5
    m = VISIBLE_MARGIN.get(name, 0)
    if not m:
        return float("inf")
    hw, hh = W * (.5 - m - GAP) + tol, H * (.5 - m - GAP) + tol
    return min(hw / (max(-ink["l"], ink["r"]) * w), hh / (max(-ink["t"], ink["b"]) * h))


def ink_inside(st: dict, ink: dict) -> bool:
    """The saved size and position, checked: is all ink at least GAP inside the visible line? (no slack)"""
    W, H, x, y, w, h = st["mw"], st["mh"], st["x"], st["y"], st["w"], st["h"]
    dx, dy = x + w / 2 - W / 2, y + h / 2 - H / 2          # the image centre's offset from the box centre
    if st["name"] in ROUND:
        return _round_q(ink, dx, dy, w, h, W * (.5 - GAP), H * (.5 - GAP)) <= 1
    m = VISIBLE_MARGIN.get(st["name"], 0)
    if not m:
        return True
    hw, hh = W * (.5 - m - GAP), H * (.5 - m - GAP)
    return (dx + ink["l"] * w >= -hw and dx + ink["r"] * w <= hw and dy + ink["t"] * h >= -hh
            and dy + ink["b"] * h <= hh)


LINE_TOL = 1                                     # units the saved box may sit past the solid line (screen rounding)


def plan_size(st: dict, ink: dict | None, force_shrink: bool = False) -> dict | None:
    """How big the image should be on this product (owner 2026-12-07):
    - a product with a solid visible line (VISIBLE_MARGIN): the whole image inside that line, touching one pair of it
      ({'goal', 'inner'}); FAA's slider cannot stop between 90% and 110% of the print box, so a line further out
      than 89% is met at 89% (NO_SNAP), a little inside it;
    - the round towel: the text inside the circle, GAP clear ({'goal'} from the ink);
    - no line: one pair of print-box lines, FAA's snap ({'touch'}).
    Every plan also carries the ink, so the text is checked GAP clear in all three. None = ink unknown (`check`)."""
    if ink is None:
        return None
    W, H, fW, fH = st["mw"], st["mh"], st["fW"], st["fH"]
    s0 = min(W / fW, H / fH)                     # the touch size: fW*s0 x fH*s0
    cap = NO_SNAP / max(fW * s0 / W, fH * s0 / H)
    m = VISIBLE_MARGIN.get(st["name"], 0)
    if m:
        iW, iH = W * (1 - 2 * m), H * (1 - 2 * m)
        k = min(iW / (fW * s0), iH / (fH * s0))   # contain-fit inside the solid line
        k = min(k, ink_room(st["name"], W, H, fW * s0, fH * s0, ink) * 0.99, cap)
        return {"goal": fW * s0 * k, "inner": (W * m, H * m, W - W * m, H - H * m), "ink": ink}
    if st["name"] in ROUND or force_shrink:
        k = min(1.0, ink_room(st["name"], W, H, fW * s0, fH * s0, ink)) * 0.99   # aim 1% inside: saves land 0-5 off
        return {"goal": fW * s0 * min(k, cap), "ink": ink}
    if ink_room(st["name"], W, H, fW * s0, fH * s0, ink, tol=-TOUCH_TOL) >= 1:
        aim = touch_aim(W, H, fW, fH)
        if aim is None:                          # no slider position touches a pair: the 89% cap, as on lined products
            return {"goal": fW * s0 * cap, "ink": ink}
        return {"touch": True, "ink": ink, "aim": aim}
    return plan_size(st, ink, force_shrink=True)


SNAP_SLACK = 0.015  # the slider lands within +-1% of its aim (measured dry runs): a snap window must hold +-1.5%


def touch_aim(W: float, H: float, fW: float, fH: float) -> float | None:
    """The slider scale that makes FAA's snap touch one pair of print-box lines, or None when no position can.
    FAA (updateArtworkProduct2026.js): width within 90-110% of the box snaps to the box width; otherwise height
    within 90-110% snaps to the box height. rw/rh = the scale at which the width/height touches.
    - width binds (rw <= rh): aim at rw; the width snap touches left/right, height stays inside.
    - height binds, and the width snap would overshoot top/bottom by at most TOUCH_TOL (poster shape ~ box shape):
      aim at rw too; the snap touches both pairs.
    - height binds, overshoot bigger: only a size with width <= 90% and height > 90% snaps the height alone; aim at
      the middle of that window (s in 0.9*rh .. 0.9*rw) when it holds the aim +-SNAP_SLACK.
    - otherwise unreachable (2026-12-08: a 1.54 poster on the 1.54 weekender tote stopped at 88% and was judged
      "small" forever by the old fixed 88% stop)."""
    rw, rh = W / fW, H / fH
    if rw <= rh or rw * fH - H <= TOUCH_TOL:
        return rw
    lo, hi = 0.9 * rh, min(0.9 * rw, 1.1 * rh)  # height in the snap window, width below it
    mid = (lo + hi) / 2
    if hi - lo >= 2 * SNAP_SLACK * mid:
        return mid
    return None


def judge(st: dict, plan: dict | None = None) -> tuple[str, str]:
    """('ok'|'small'|'over'|'inkcut', how it sits: LR/TB = touches a print-box pair, LINE = fits the solid line,
    INK = shrunk for the text)."""
    W, H, x, y, w, h = st["mw"], st["mh"], st["x"], st["y"], st["w"], st["h"]
    over = x < -TOUCH_TOL or y < -TOUCH_TOL or x + w > W + TOUCH_TOL or y + h > H + TOUCH_TOL
    if plan and "goal" in plan:
        if "inner" in plan:
            L, T, R, B = plan["inner"]
            over = over or x < L - LINE_TOL or y < T - LINE_TOL or x + w > R + LINE_TOL or y + h > B + LINE_TOL
        if over or not ink_inside(st, plan["ink"]):
            return "over", ""
        # Short by at most TOUCH_TOL on BOTH sides (as the touch rule): a width-only allowance let tall posters stop
        # 13 units under the line on the pillow (live dry run 2026-12-07, Jefferson 416 vs 429).
        gw, gh = plan["goal"], plan["goal"] * st["fH"] / st["fW"]
        close = w >= gw - TOUCH_TOL and h >= gh - TOUCH_TOL
        return ("ok", "LINE" if "inner" in plan else "INK") if close else ("small", "")
    lr = abs(w - W) <= TOUCH_TOL
    tb = abs(h - H) <= TOUCH_TOL
    if over:
        return "over", ""
    if plan and not ink_inside(st, plan["ink"]):
        return "inkcut", ""                      # touching, but the ink is too close: size_product shrinks it
    if lr or tb:
        return "ok", "LR" if lr else "TB"
    return "small", ""


def target_pct(st: dict, plan: dict | None = None) -> float:
    fW, fH, pW, pH = st["fW"], st["fH"], st["pW"], st["pH"]
    s = min(pW / fW, pH / fH)
    if plan and "goal" in plan:
        s = plan["goal"] / fW
    elif plan and "aim" in plan:
        s = plan["aim"]                          # touch_aim: where FAA's snap touches a pair
    elif pH / fH < pW / fW and fW * s / pW >= SNAP_LOW:
        # No plan (ink unknown, `check`): the old near-square stop.
        s = 0.88 * pW / fW
    smin, smax = st["smin"], st["smax"]
    pct = 50 * (s - smin) / (1 - smin) if s <= 1 else 50 + 50 * (s - 1) / (smax - 1)
    return min(pct, 95.0)


def whole_steps(dx: float) -> list[int]:
    """The drag in whole pixels that add up to exactly round(dx). Selenium cuts every move to a whole number: 17.54
    in two moves of 8.77 became 16."""
    n = round(dx)
    parts = max(1, abs(n) // 8)
    return [n * (i + 1) // parts - n * i // parts for i in range(parts)]


def drag_bar(d, key: str, dx: float):
    bar = d.find_element(By.CSS_SELECTOR, f"#productOptionContainerDiv-{key} .sliderbar")
    center(d, bar)
    before = (pstate(d, key)["w"], pstate(d, key)["h"])
    a = ActionChains(d).move_to_element(bar).click_and_hold()
    for step in whole_steps(dx):
        a.move_by_offset(step, 0)
    a.release().perform()
    # The size is saved on release: wait for the stored size to change, then for the save request to finish.
    try:
        wait_for(d, lambda: (pstate(d, key)["w"], pstate(d, key)["h"]) != before, 3, f"{key} size to change")
    except RuntimeError:
        pass                                     # unchanged is possible (snap); the read-back loop judges it
    settle(d)


_USED_PLAN: dict = {}                            # product key -> the plan its size was made with (for report)


def next_drag(verdict: str, cur: float, want: float, seen: dict) -> int:
    """How many whole pixels to drag the slider next, from `cur` to `want`: at least one, always towards the right size.

    One pixel is up to 3.3 units of the round towel, so the sizes that pass can be only 1-2 pixels wide. The old loop
    never nudged by less than 3 pixels: To Kill a Mockingbird (2026-12-10) went too small, too big, too small for all
    10 tries, with the right size in between. `seen` remembers the last position and how often a drag moved nothing:
    the page can land a pixel short of the mouse, so such a drag is asked for one further."""
    side = 1 if verdict == "small" else -1
    dx = round(want - cur)
    if dx * side < 1:
        dx = side
    seen["stuck"] = seen.get("stuck", 0) + 1 if seen.get("cur") == cur else 0
    seen["cur"] = cur
    return dx + side * seen["stuck"]


def size_product(d, key: str, ink: dict | None = None) -> dict:
    st = pstate(d, key)
    plan = plan_size(st, ink)                    # the box no longer changes: orientation and colour are done
    seen: dict = {}
    for attempt in range(10):
        verdict, pair = judge(st, plan)
        if verdict == "inkcut":
            plan = plan_size(st, ink, force_shrink=True)
            verdict, pair = judge(st, plan)
        _USED_PLAN[key] = plan
        if verdict == "ok":
            st["pair"], st["tries"] = pair, attempt
            return st
        px = st["runW"] / 100
        drag_bar(d, key, next_drag(verdict, st["barPct"] * px, target_pct(st, plan) * px, seen))
        st = pstate(d, key)
    st["pair"], st["tries"] = "FAILED", 10
    return st


def switch_off(d, key: str):
    st = pstate(d, key)
    if st["forSale"]:
        click(d, d.find_element(By.CSS_SELECTOR, f"label[for='inputProductActive-{key}']"))
        wait_for(d, lambda: pstate(d, key)["forSale"] is False, 15, f"{key} For Sale off")


def report(d, keys: list[str], ink: dict | None = None) -> list[str]:
    rows = []
    for k in keys:
        st = pstate(d, k)
        v, pair = judge(st, _USED_PLAN.get(k) or plan_size(st, ink))
        rows.append(f"{k.split('-')[0]:17} sale={'on ' if st['forSale'] else 'OFF'} img={st['img']:>9} "
                    f"box {st['mw']}x{st['mh']} img {st['w']}x{st['h']} @{st['x']},{st['y']} bg={st['bg']} "
                    f"or={st['orient']} -> {v} {pair}")
    return rows


# Description: FAA deleted the curly quotes and the long dash on save (MEASURED 2026-12-07, artwork 72274944:
# "“Earth Breathes in Us.” — Matthew…" saved as "Earth Breathes in Us.  Matthew…"). Our substitution to the plain
# characters; MEASURED 2026-12-07 on artwork 72275025: the straight quote and "-" survive.
_DESC_FOLD = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'", "—": "-", "–": "-", "…": "..."})


def faa_description(text: str) -> str:
    return text.translate(_DESC_FOLD)


def text_fields_are_ours(d, item: dict) -> None:
    """Read back what upload_one typed. FAA's own AI text stayed in the fields when typing did not reach the page
    (hidden window, 2026-12-07); FAA's AI Writing could also overwrite late. Either way: never publish its words."""
    got_t = js(d, "return document.getElementsByName('artworkname')[0].value")
    got_d = js(d, "return document.getElementsByName('artworkdescription')[0].value")
    if got_t != item["remote_title"] or got_d != item["description"]:
        raise UploadError(f"NOT submitting: the text fields are not ours (title on page: {got_t!r}).")


def product_steps(d, text_png: Path, ratio: float, colour: str, submit: bool, item: dict):
    """upload_one's `before_submit`: everything quotes add. Raises UploadError to stop before Submit."""
    wait_for(d, lambda: len(product_keys(d)) > 5, 120, "the product list on the form")
    js(d, _XHR_HOOK)                             # start counting the page's requests (see settle)
    _USED_PLAN.clear()
    uid = js(d, "return Object.values(products)[0].uniqueId;")
    upload_text_png(d, uid, text_png)
    ink = ink_of(text_png)
    keys = product_keys(d)
    hexcol = PAPER[colour]
    for k in keys:
        name = k.split("-")[0]
        if name in SWITCH_OFF:
            switch_off(d, k); log(f"{name}: switched off"); continue
        if name in KEEP_POSTER:
            continue
        open_product(d, k)
        if name != "greetingcard":               # Greeting Cards switched itself when the PNG went up
            select_text_image(d, k)              # BEFORE orientation: the image switch reloads the product and
        set_orientation(d, k, ratio)             # put the orientation back to default (2026-12-07 test run)
        set_colour(d, k, hexcol)                 # colour before size: a colour change re-saves the size
        st = size_product(d, k, ink)
        log(f"{name}: {st['pair']} after {st['tries']} drag(s), {st['w']}x{st['h']} in {st['mw']}x{st['mh']}")
    rows = report(d, keys, ink)
    for r in rows:                               # the node's log on the node; print in the test harness
        log(r)
    bad = [r for r in rows if ("-> over" in r or "-> small" in r or "-> inkcut" in r) and not r.startswith(tuple(SWITCH_OFF | KEEP_POSTER))]
    if bad:
        raise UploadError(f"NOT submitting: {len(bad)} product(s) not sized right (see above).")
    wrong_way = [k.split("-")[0] for k in keys if k.split("-")[0] not in SWITCH_OFF | KEEP_POSTER
                 and best_orientation(pstate(d, k), ratio) is not None]
    if wrong_way:
        raise UploadError(f"NOT submitting: orientation does not print the larger image on {', '.join(wrong_way)}.")
    still = [r.split()[0] for r in rows if r.split()[0] in SWITCH_OFF and "sale=on" in r]
    if still:
        raise UploadError(f"NOT submitting: still for sale but must be off: {', '.join(still)}.")
    text_fields_are_ours(d, item)
    if not submit:
        raise UploadError("dry run: everything set, stopped before Submit; the form stays open in the window")
