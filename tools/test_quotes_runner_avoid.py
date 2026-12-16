"""
Behaviour test: the renderer's side of "avoid what I don't like, per quote"
(owner 2026-12-08, quote_engine/DECISIONS.md; render/quotes_runner.py).

  * with_avoid: the quote's list from avoid.json becomes the engine CSV's
    `avoid` column, added to any the batch row has; with no list the rows
    and header are exactly as before (the engine then picks the same looks);
  * a newlook request hands the engine a CSV that carries the list;
  * a newlook that gives no new version writes rerender_failed.csv with the
    engine's reason; one that gives a version writes nothing;
  * write_menu: avoid_menu.json from the real package's `avoid.py menu`.

The engine itself is faked (a function that writes done.csv / failed.csv),
except for the menu, which runs the real locked package beside the repo.
Run: python tools/test_quotes_runner_avoid.py
"""
import csv
import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="runner_avoid_"))
os.environ["QUOTES_DIR"] = str(TMP)
sys.path.insert(0, str(ROOT / "render"))
import quotes_runner as R  # noqa: E402

FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


for d in (R.OUT, R.REQ, R.READY_DIR, R.BATCHES):
    d.mkdir(parents=True, exist_ok=True)

HDR = ["id", "quote", "author"]
ROWS = {"a-1": {"id": "a-1", "quote": "q1", "author": "x"},
        "b-2": {"id": "b-2", "quote": "q2", "author": "y", "avoid": "tint:key"}}

# ── with_avoid ───────────────────────────────────────────────────────────
rows, hdr = R.with_avoid(["a-1"], ROWS, HDR)
ok(hdr == HDR + ["avoid"] and rows == [dict(ROWS["a-1"], avoid="group:highlight; ink:plum; ink:green; ink:red; group:script")],
   f"no list of its own: every quote still avoids a highlighted key word (owner 2026-12-12) ({rows})")
R.save(R.AVOID, {"a-1": {"tokens": ["group:highlight", "treatment:typed"], "previous": []},
                 "b-2": {"tokens": ["frame:double", "tint:key"], "previous": []}})
rows, hdr = R.with_avoid(["a-1", "b-2"], ROWS, HDR)
ok(hdr == HDR + ["avoid"], "with a list: the header gets the avoid column")
ok(rows[0]["avoid"] == "group:highlight; treatment:typed; ink:plum; ink:green; ink:red; group:script", f"the quote's list ({rows[0].get('avoid')})")
ok(rows[1]["avoid"] == "tint:key; frame:double; group:highlight; ink:plum; ink:green; ink:red; group:script",
   f"added to the batch row's own, each once ({rows[1].get('avoid')})")
ok("avoid" not in ROWS["a-1"], "the batch's cached rows are never changed")

# ── a newlook request ────────────────────────────────────────────────────
seen = {}


def fake_batch_rows(path):
    return ROWS, HDR


def done_line(pid, version):
    p = R.OUT / "done.csv"
    new = not p.exists()
    with open(p, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["id", "quote_id", "version"])
        if new:
            w.writeheader()
        w.writerow({"id": pid, "quote_id": "7", "version": version})


def engine_gives_version(*args):
    with open(args[1], encoding="utf-8") as f:
        seen["csv"] = list(csv.DictReader(f))
    done_line(args[3], 2)
    return 0


def engine_no_look(*args):
    with open(R.OUT / "failed.csv", "w", encoding="utf-8", newline="") as f:
        f.write("id,quote,author,why\n" + f"{args[3]},q,x,no look left without the avoided parts\n")
    return 0


R.batches = lambda: [R.BATCHES / "part-01-final.csv"]
R.batch_rows = fake_batch_rows
R.harvest = lambda state: None
R.status = lambda *a, **k: None
done_line("a-1", 1)

R.engine = engine_gives_version
(R.REQ / "a-1.newlook").write_text("a-1", encoding="utf-8")
R.do_requests({})
ok(seen["csv"][0].get("avoid") == "group:highlight; treatment:typed; ink:plum; ink:green; ink:red; group:script",
   "the newlook CSV handed to the engine carries the quote's list")
ok(not R.NOLOOK.exists(), "a newlook that gave version 2: nothing written to rerender_failed.csv")

R.engine = engine_no_look
(R.REQ / "a-1.newlook").write_text("a-1", encoding="utf-8")
R.do_requests({})
lines = list(csv.DictReader(open(R.NOLOOK, encoding="utf-8"))) if R.NOLOOK.exists() else []
ok(len(lines) == 1 and lines[0]["id"] == "a-1" and "no look left" in lines[0]["why"],
   f"no new version: rerender_failed.csv says which and why ({lines})")
ok(not (R.REQ / "a-1.newlook").exists() and any((R.REQ / "done").iterdir()), "the request is moved to done/")

# ── the menu, from the real package ──────────────────────────────────────
R.ENGINE = ROOT.parent / "quote_engine" / "FAA-engine"
R.write_menu()
menu = json.loads(R.MENU.read_text(encoding="utf-8")) if R.MENU.exists() else []
ok(any(m.get("token") == "group:highlight" for m in menu) and len(menu) > 50,
   f"avoid_menu.json from the package's own avoid.py menu ({len(menu)} items)")

print("ALL PASS" if not FAILS else f"{len(FAILS)} FAILED")
sys.exit(1 if FAILS else 0)
