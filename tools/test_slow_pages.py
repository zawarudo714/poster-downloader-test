"""
Behaviour test: A SLOW PAGE SHOWS IN NEEDS ATTENTION.

Peek worker took 3.5 s a refresh and Review 2.65 s, and nobody saw it until
the owner did (2026-12-01). The server already timed every answer; nothing
put the slow ones in front of him. Now every answer of 2 s or more is kept
until the restart (main._SLOW) and Needs Attention lists it.

Checked here:
  * a 2.5 s page is listed, with its worst and its count;
  * a 0.5 s page is not; Diagnostics (slow on purpose) is not;
  * a slow page stays listed after 600 fast requests push it out of the
    500-request ring (the reason the record exists);
  * sabotage: reading the ring instead loses it, so the check can go red;
  * the Needs Attention route calls it, and the screen draws it.

    python tools/test_slow_pages.py
"""
import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="pd_slow_pages_test_")
os.environ["WORKSPACE_DIR"] = os.path.join(_TMP, "ws")
os.environ["DATABASE_URL"] = "sqlite:///" + os.path.join(_TMP, "t.db").replace("\\", "/")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import main as MAIN
from app.routes import pipeline_admin as PA

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))

MAIN._TIMINGS.clear(); MAIN._SLOW.clear()
ok(PA.slow_pages_now() == [], "nothing slow, nothing listed")
MAIN._record_timing("/admin/peek/humphrey", 2500)
MAIN._record_timing("/admin/peek/humphrey", 3100)
MAIN._record_timing("/admin/peek/humphrey", 300)
MAIN._record_timing("/api/state", 500)
MAIN._record_timing("/admin/api/diagnostics", 4300)
got = PA.slow_pages_now()
ok([p["path"] for p in got] == ["/admin/peek/humphrey"],
   f"only the slow page is listed, not the fast one or Diagnostics ({[p['path'] for p in got]})")
ok(got[0]["worst_s"] == 3.1 and got[0]["hits"] == 2 and got[0]["avg_s"] == 2.8,
   f"worst, count and average are right ({got[0]})")

for _ in range(600):
    MAIN._record_timing("/api/state", 120)
ok(all(p != "/admin/peek/humphrey" for _, p, _ms in MAIN._TIMINGS),
   "600 fast requests pushed the slow one out of the 500 ring")
ok([p["path"] for p in PA.slow_pages_now()] == ["/admin/peek/humphrey"],
   "the slow page is still listed after it left the ring")

ring_way = [p for p in MAIN.slowest_pages(limit=500) if p["worst_ms"] >= 2000]
ok(ring_way == [], "sabotage: reading the ring instead would have lost it")

src = (ROOT / "app" / "routes" / "pipeline_admin.py").read_text(encoding="utf-8")
ok("slow = slow_pages_now()" in src and '"slow_pages",' in src,
   "Needs Attention asks for the slow pages")
js = (ROOT / "app" / "static" / "js" / "admin_pipeline.js").read_text(encoding="utf-8")
ok("'slow_pages'" in js or '"slow_pages"' in js, "the Needs Attention screen draws the slow-page table")
print("ALL PASS")
