"""
Behaviour test: a stuck quote render is stopped and tried again, and no quote
is given up for a restart (render/quotes_runner.py, 2026-12-10).

MEASURED 2026-12-09 20:49 Nairobi: the container's 2 GB cap killed one of the
engine's browsers, the engine waited for it for 12 hours, and the runner
waited for the engine. 5 other quotes had been given up because two restarts
each counted as a try.

  * a run that goes silent is stopped, WITH a grandchild in a session of its
    own (as Playwright starts its browsers);
  * a run that keeps talking for longer than the limit is left alone;
  * exit codes and output come through as before;
  * a stuck chunk counts one try; after two the quote is named in `given_up`
    and the next quotes render; a restart mid-chunk counts nothing.

The engine is a small stand-in script; real processes are started and killed.
Run: python tools/test_quotes_runner_stall.py    (also run it in the render
container: the Linux way of killing differs from the Windows one)
"""
import csv
import os
import sys
import tempfile
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="runner_stall_"))
os.environ["QUOTES_DIR"] = str(TMP)
sys.path.insert(0, os.environ.get("RUNNER_DIR") or str(Path(__file__).resolve().parent.parent / "render"))
import quotes_runner as R  # noqa: E402

FAILS = []


def ok(cond, msg):
    print(("PASS " if cond else "FAIL ") + msg, flush=True)
    if not cond:
        FAILS.append(msg)


def script(name, body):
    p = TMP / name
    p.write_text(body, encoding="utf-8")
    return [sys.executable, "-u", str(p)]


for d in (R.OUT, R.REQ, R.READY_DIR, R.BATCHES):
    d.mkdir(parents=True, exist_ok=True)
R.STALL_S = 3

# ── a silent run, with a browser-like grandchild that beats into a file ──
beat = TMP / "beat"
script("grandchild.py", "import time, pathlib\n"
       f"while True:\n    pathlib.Path({str(beat)!r}).write_text(str(time.time())); time.sleep(0.2)\n")
t0 = time.monotonic()
rc = R.run_watched(script("stuck.py", "import subprocess, sys, time\n"
                          f"subprocess.Popen([sys.executable, {str(TMP / 'grandchild.py')!r}], start_new_session=True)\n"
                          "print('shaping 5 new quotes ...')\ntime.sleep(40)\n"), TMP)
took = time.monotonic() - t0
ok(rc == R.STALLED and took < 25, f"a silent run is stopped (exit {rc}, {took:.0f} s)")
ok(beat.exists(), "positive control: the grandchild was running")
time.sleep(1)
last = beat.read_text()
time.sleep(1.5)
ok(beat.read_text() == last, "and its browser, in a session of its own, is stopped with it")

# ── a talking run longer than the limit ──────────────────────────────────
t0 = time.monotonic()
rc = R.run_watched(script("busy.py", "import time\nfor i in range(7):\n    print('ok', i); time.sleep(1)\n"), TMP)
ok(rc == 0 and time.monotonic() - t0 > R.STALL_S + 2, f"a run that keeps talking is left alone (exit {rc})")
ok(R.run_watched(script("bad.py", "import sys\nsys.exit(3)\n"), TMP) == 3, "the engine's own exit code comes through")
ok("stuck" in R.why_no_version("nobody", R.STALLED), "a re-render that got stuck says so in plain words")

# ── tries ────────────────────────────────────────────────────────────────
ROWS = {i: {"id": i, "quote": i} for i in ("a", "b", "c")}
R.CHUNK = 2
R.batches = lambda: [TMP / "part-01-final.csv"]
R.batch_rows = lambda path: (ROWS, ["id", "quote"])
R.held_back = lambda: ""
R.harvest = lambda state: None
asked = []


def fake(result):
    def engine(*args):
        with open(args[1], encoding="utf-8", newline="") as f:
            asked.append([r["id"] for r in csv.DictReader(f)])
        if result == "restart":
            raise KeyboardInterrupt                           # the container is stopped mid-run
        return result
    return engine


R.save(R.STATE, {"tried": {"a": 2, "b": 2}})                  # given up by the old count, for two restarts
state = R.load(R.STATE, {})
R.engine = fake("restart")
for _ in range(3):
    try:
        R.do_chunk(state)
    except KeyboardInterrupt:
        state = R.load(R.STATE, {})
ok(asked == [["a", "b"]] * 3, f"quotes the old count gave up render again, and a restart never counts ({asked})")

asked.clear()
R.engine = fake(R.STALLED)
R.do_chunk(state)
state = R.load(R.STATE, {})
R.do_chunk(state)
ok(asked == [["a", "b"]] * 2, f"a stuck chunk is tried once more ({asked})")
R.do_chunk(R.load(R.STATE, {}))
ok(asked[-1] == ["c"], f"then the queue goes on to the next quotes ({asked[-1]})")
ok(R.load(R.STATUS, {}).get("given_up") == ["a", "b"],
   f"and the given-up quotes are named for the site ({R.load(R.STATUS, {}).get('given_up')})")
with open(R.OUT / "done.csv", "w", encoding="utf-8", newline="") as f:
    f.write("id,quote_id,version\na,1,1\n")
R.status("idle")
ok(R.load(R.STATUS, {}).get("given_up") == ["b"], "a quote that finished after all is not named")

print(f"{len(FAILS)} FAILED" if FAILS else "ALL RENDERER STALL CHECKS PASSED")
sys.exit(1 if FAILS else 0)
