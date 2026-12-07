"""Bring a poster JPG under FineArtAmerica's real 50 MB upload limit (owner's rule, quote_engine/DECISIONS.md 2026-12-07).

1. Lossless re-pack with jpegtran (optimised, progressive): same pixels, checked.
2. Only if still over: re-save at quality 92, then 91, 90 ... until it fits (subsampling off, as the engine saves).
Replaces the file in place only when a smaller version is made; prints one line saying what was done.

  python fit_size.py POSTER.jpg [POSTER.jpg ...]

LIMIT is 50,000,000 bytes: the box says 25 MB, but 50,000,000 was accepted and sellers report over 50 MB hangs
(DECISIONS.md 2026-12-07). The quality step stays as the fallback for anything bigger.
Meant to run in the render container (needs jpegtran from libjpeg-turbo-progs).
"""
import os
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageChops

Image.MAX_IMAGE_PIXELS = None
LIMIT = 50_000_000
LOWEST = 80          # never below this: a file that still does not fit is reported, not shipped


def same_pixels(a: Path, b: Path) -> bool:
    with Image.open(a) as x, Image.open(b) as y:
        x.load(); y.load()
        for top in range(0, x.height, 512):                 # strips: whole-image difference passed 2 GB
            box = (0, top, x.width, min(top + 512, x.height))
            if ImageChops.difference(x.crop(box), y.crop(box)).getbbox() is not None:
                return False
    return True


def fit(path: Path) -> str:
    size = path.stat().st_size
    if size <= LIMIT:
        return f"ok {path.name} {size / 1e6:.1f} MB"
    tmp = path.with_suffix(".fit.jpg")
    subprocess.run(["jpegtran", "-copy", "all", "-optimize", "-progressive", "-outfile", str(tmp), str(path)],
                   check=True)
    if tmp.stat().st_size <= LIMIT and same_pixels(path, tmp):
        os.replace(tmp, path)
        return f"lossless {path.name} {size / 1e6:.1f} -> {path.stat().st_size / 1e6:.1f} MB"
    with Image.open(path) as im:
        im.load()
        for q in range(92, LOWEST - 1, -1):
            im.save(tmp, "JPEG", quality=q, subsampling=0, optimize=True, progressive=True)
            if tmp.stat().st_size <= LIMIT:
                os.replace(tmp, path)
                return f"quality{q} {path.name} {size / 1e6:.1f} -> {path.stat().st_size / 1e6:.1f} MB"
    tmp.unlink(missing_ok=True)
    return f"TOO-BIG {path.name} {size / 1e6:.1f} MB even at quality {LOWEST}"


if __name__ == "__main__":
    bad = 0
    for p in sys.argv[1:]:
        line = fit(Path(p))
        bad += line.startswith("TOO-BIG")
        print(line, flush=True)
    sys.exit(1 if bad else 0)
