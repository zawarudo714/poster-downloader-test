"""
Behaviour test: THE SIZE SLIDER on FineArtAmerica's products, as the node
drives it for quote posters (worker_service/quote_products.py).

To Kill a Mockingbird (2026-12-10) failed 3 uploads in a row: on the round
beach towel the slider went too small, too big, too small for all 10 tries,
with the right size in between. One slider pixel is up to 3.3 units there and
the node never nudged by less than 3 pixels.

The page here is a stand-in: FineArtAmerica's own arithmetic, copied from
/js/controlpanel/updateArtworkProduct2026.js (mousemove, updateimage), with
the geometry of the 17 products read from the form saved by the failed upload
of 2026-12-10. Part 1 checks the stand-in against the sizes that upload really
saved. The node's real code runs on it: size_product, drag_bar, plan_size,
judge. No browser, no internet, no marketplace.

    python tools/test_quote_sizing.py
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from worker_service import quote_products as Q

BAD = []


def check(name, ok, detail=""):
    print(("  ok    " if ok else "  FAIL  ") + name + ("" if ok else f"   {detail}"))
    if not ok:
        BAD.append(name)


# box w, box h, mask w, x offset, y offset, start w, start h, slider max, chest line
#   + the slider position (in half pixels of 266) and x, y, w, h the real upload of 2026-12-10 saved
PRODUCTS = {
    "greetingcard":     (700, 500, 700, 0, 0, 391, 333, 1.75, None, 425, (56, 0, 587, 499)),
    "throwpillow":      (479, 479, 500, 7, 11, 319, 272, 1.75, None, 385, (26, 57, 426, 363)),
    "duvetcover":       (844, 844, 645, -102.7, 79.6, 562, 479, 1.75, None, 385, (47, 100, 750, 639)),
    "showercurtain":    (787, 819, 1000, 116, 46, 524, 447, 1.75, None, 385, (42, 109, 700, 597)),
    "totebag":          (763, 763, 1000, 108.8, 173.8, 508, 433, 1.75, None, 385, (41, 89, 677, 577)),
    "clothingtshirt":   (430, 575, 1000, 285, 240, 286, 244, 1.75, .15, 441, (-2, -2, 430, 366)),
    "beachtowelround":  (788, 788, 850, 31, 29, 591, 503, 1.75, None, 303, (65, 115, 651, 554)),
    "towel":            (952, 476, 967, 9, 6, 372, 317, 1.75, None, 385, (227, 26, 496, 424)),
    "yogamat":          (1320, 440, 1171, 20, 28, 344, 293, 1.75, None, 385, (428, 24, 458, 390)),
    "spiralnotebook":   (680, 961, 770, 51, 14, 453, 386, 1.75, None, 385, (34, 219, 604, 515)),
    "blanket":          (952, 800, 1000, 22, 30, 625, 533, 1.75, None, 385, (58, 42, 833, 711)),
    "battery":          (864, 410, 993, 65, 64, 320, 273, 1.75, None, 441, (191, -1, 479, 410)),
    "pouch":            (777, 474, 800, 0, 67, 370, 316, 1.75, None, 367, (148, 33, 475, 406)),
    "totebagweekender": (779, 506, 800, 8, 311, 329, 281, 1.75, None, 505, (92, -3, 593, 506)),
    "mug":              (800, 333, 639, -40, 200, 260, 222, 3.38, None, 319, (203, -2, 390, 333)),
    "tapestry":         (930, 794, 1000, 32, 28, 620, 528, 1.75, None, 383, (51, 44, 825, 702)),
    "puzzle":           (1000, 750, 1000, 0, 0, 586, 500, 1.75, None, 383, (108, 41, 780, 663)),
}
RUNNER = 266                    # the slider's inner width; its outer width (what the node reads) is 2 more
PREVIEW = {"spiralnotebook": 260}   # the product picture's width on screen (1920 wide window); the others 360


class Page:
    """One product on the form: FineArtAmerica's arithmetic, nothing of ours."""

    def __init__(self, name, ratio=None, turned=False, graze=1.5):
        W, H, mask, ox, oy, fw, fh, smax, chest, _, _ = PRODUCTS[name]
        start = fw / min(W, H * fw / fh)         # the start size as a share of the size that touches the box
        if turned:
            W, H, ox, oy = H, W, oy, ox
        if ratio:
            touch = min(W, H * ratio)
            fw, fh = round(touch * start), round(touch * start / ratio)
        self.name, self.W, self.H, self.ox, self.oy, self.fw, self.fh = name, W, H, ox, oy, fw, fh
        self.smax, self.chest, self.z = smax, chest, PREVIEW.get(name, 360) / mask
        self.graze = graze                       # borders FAA's position sum leaves out (1.5 px on the real form)
        self.pct, self.drags = 50.0, []
        self.x, self.y, self.w, self.h = (W - fw) / 2, (H - fh) / 2, fw, fh

    def put(self, pct):
        self.pct = min(95.0, max(0.0, pct))
        p, z = self.pct, self.z
        s = .1 + p / 50 * .9 if p <= 50 else 1 + (p - 50) / 50 * (self.smax - 1)
        if .9 < self.fw * s / self.W < 1.1:
            s = self.W / self.fw
        elif .9 < self.fh * s / self.H < 1.1:
            s = self.H / self.fh
        nw, nh = self.fw * s * z, self.fh * s * z
        X = int((self.ox + (self.W - nw / z) / 2) * z)
        top = max(0, self.H * self.chest - nh / z / 2) if self.chest else (self.H - nh / z) / 2
        Y = int((self.oy + top) * z)
        self.w, self.h = int(round(nw) / z), int(round(nh) / z)
        self.x, self.y = int(int(X / z) - self.ox), int(int(Y / z) - self.oy)

    def drag(self, dx):
        self.drags.append(dx)
        self.put((round(self.pct / 100 * (RUNNER + 2)) - self.graze + dx) / RUNNER * 100)

    def state(self):
        return dict(name=self.name, pW=self.W, pH=self.H, fW=self.fw, fH=self.fh, smin=.1, smax=self.smax, x=self.x,
                    y=self.y, w=self.w, h=self.h, mw=self.W, mh=self.H, barPct=self.pct, runW=RUNNER + 2)

    def find_element(self, *_):
        return self


class Mouse:
    """Selenium's ActionChains: every move is cut to a whole pixel (int), as selenium 4 does."""

    def __init__(self, page):
        self.page, self.n = page, 0

    def move_to_element(self, _):
        return self

    click_and_hold = release = lambda self: self

    def move_by_offset(self, x, _y):
        self.n += int(x)
        return self

    def perform(self):
        self.page.drag(self.n)


Q.pstate = lambda d, key: d.state()
Q.center = Q.settle = lambda *a: None
Q.ActionChains = Mouse


def instant(d, fn, timeout, what):
    if not fn():
        raise RuntimeError(what)


Q.wait_for = instant


def text(half_w, half_h, rounding=0.0):
    """Ink as ink_of gives it: a block of text reaching half_w x half_h from the middle; `rounding` cuts the corners."""
    pts = []
    for i in range(-20, 21):
        v = i / 20
        u = half_w * (1 - rounding * v * v)
        pts += [(-u, v * half_h), (u, v * half_h)]
    return {"pts": pts, "l": -half_w, "r": half_w, "t": -half_h, "b": half_h}


print("\n1. The stand-in page gives the sizes the real upload saved (2026-12-10)")
for name, row in PRODUCTS.items():
    p = Page(name)
    p.put(row[9] / 2 / RUNNER * 100)
    check(f"{name}: {row[10]}", (p.x, p.y, p.w, p.h) == row[10], f"got {(p.x, p.y, p.w, p.h)}")

print("\n2. To Kill a Mockingbird on the round towel")
# its text's reach, as one block: the same aim (649 wide) as the real text gave
half = .5 * 788 * .49 * 2 * .99 / 649.03 / (1 + (503 / 591) ** 2) ** .5
INK = text(half, half)
p = Page("beachtowelround")
aim = Q.plan_size(p.state(), INK)["goal"]
check("the aim is the real one, 649 units", abs(aim - 649.03) < .5, aim)
seen = []
for px in (297, 299, 301, 303):
    p.put(px / 2 / RUNNER * 100)
    seen.append(Q.judge(p.state(), Q.plan_size(p.state(), INK))[0])
check("control: 297 is too small, 299 and 301 fit, 303 is too big", seen == ["small", "ok", "ok", "over"], seen)
for start in (None, 297, 303, 289, 311, 133, 480):
    p = Page("beachtowelround")
    if start:
        p.put(start / 2 / RUNNER * 100)
    r = Q.size_product(p, "beachtowelround-x", INK)
    check(f"sized right starting from {start or 'the form as it opens'}", r["pair"] == "INK", (r["pair"], p.drags))

print("\n3. A drag moves exactly as far as asked, in whole pixels")
off = [dx / 10 for dx in range(-2500, 2501) if sum(Q.whole_steps(dx / 10)) != round(dx / 10)
       or any(not isinstance(s, int) for s in Q.whole_steps(dx / 10))]
check("5,001 distances", not off, off[:5])

print("\n4. Every product, poster shape and text: sized right, or no slider position is right at all")
INKS = [text(.5 - m, .5 - n, r) for m in (.005, .05, .12, .25) for n in (.005, .05, .12, .25) for r in (0, .6)]
cases = failed = impossible = most = 0
examples, hopeless = [], []
for name in PRODUCTS:
    for turned in (False, True):
        if turned and PRODUCTS[name][0] == PRODUCTS[name][1]:
            continue
        for i in range(60):
            ratio = .45 * 1.027 ** i              # 0.45 (tall) to 2.2 (wide)
            for n, ink in enumerate(INKS):
                graze = (1.5, 1.0, .5, 0, 2.0)[(i + n) % 5]
                p = Page(name, ratio, turned, graze)
                cases += 1
                r = Q.size_product(p, name + "-x", ink)
                most = max(most, len(p.drags))
                if r["pair"] != "FAILED":
                    continue
                plan, fits = Q._USED_PLAN[name + "-x"], False
                for half_px in range(0, 2 * RUNNER):
                    p.put(half_px / 2 / RUNNER * 100)
                    fits = fits or Q.judge(p.state(), plan)[0] == "ok"
                if fits:
                    failed += 1
                    examples.append((name, turned, round(ratio, 3), n, graze, p.drags))
                else:
                    impossible += 1
                    hopeless.append((name, turned, round(ratio, 3), n))
check(f"{cases:,} cases: none missed a size that exists", failed == 0, f"{failed} missed, e.g. {examples[:4]}")
check("a size exists in every case", impossible == 0, f"{impossible} have none, e.g. {hopeless[:6]}")
check("never near the limit of 10 drags", most <= 8, most)
print(f"        most drags for one product: {most}")

print("\n" + (f"FAILED: {len(BAD)}" if BAD else "ALL PASS"))
sys.exit(1 if BAD else 0)
