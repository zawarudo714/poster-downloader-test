"""
Behaviour test of the Junique fetch queue, with the owner's own example:
fetch 50, 48 upload, and the next fetch of 20 gives 49, 50, then 18 new.
Uses a throw-away ledger, Storage Box and folder; never touches S: or the
real ledger. Run from the repo root:

    python tools/junique/test_ledger.py
"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402

tmp = Path(tempfile.mkdtemp(prefix="jq_ledger_test_"))
root, folder, led_path = tmp / "S", tmp / "out", tmp / "ledger.json"
ready = []
for i in range(1, 121):
    rel = f"p/{i}.jpg"
    (root / "p").mkdir(parents=True, exist_ok=True)
    (root / rel).write_bytes(b"jpg")
    ready.append({"saved_poster_id": i, "processed_image_id": 1000 + i,
                  "title": f"Place {i}", "storage_path": rel, "approved_at": None})
manual = {3}                       # uploaded by hand: never fetched
real_ids, real_wanted = L.manual_ids, L.manual_wanted
L.manual_ids = lambda path=None: manual
L.manual_wanted = lambda path=None: []   # never the owner's real CSV

ok = lambda cond, msg: print(("PASS " if cond else "FAIL ") + msg) or (cond or sys.exit(1))
quiet = lambda s: None
run = lambda n: L.fetch(n, folder, ready=ready, root=root, ledger_path=led_path, emit=quiet)

run(50)
led = L.load(led_path)
first = led["batch"]
ok(len(first) == 50 and 3 not in first and first[:3] == [1, 2, 4],
   "the first 50 are in order and skip the one uploaded by hand")
ok(len(list(folder.glob("*.jpg"))) == 50, "50 files are in the folder")

for spid in first[:48]:
    L.mark_uploaded(spid, f"j{spid}", ledger_path=led_path)
L.mark_failed(first[49], "quality check refused", ledger_path=led_path)   # 50th failed, 49th never tried

run(20)
led = L.load(led_path)
ok(led["batch"][:2] == first[48:50] and led["batch"][2:] == list(range(52, 70)),
   f"the next 20 are the 2 unfinished, then 18 new ({led['batch'][:4]}...)")
ok(len(list(folder.glob("*.jpg"))) == 20, "files of uploaded designs left the folder")
ok(led["designs"][str(first[49])]["status"] == "failed", "a failed design keeps its failure until it uploads")

for _ in range(L.MAX_TRIES - 1):
    L.mark_failed(first[49], "refused again", ledger_path=led_path)
picked, _ = L.pick(L.load(led_path), ready, 5, manual)
ok(first[49] not in picked, "a design that failed 3 times stops blocking the front")

L.mark_uploaded(first[48], "jx", ledger_path=led_path)
ready_now = [d for d in ready if d["saved_poster_id"] != 52]     # re-made: not ready now
picked, notes = L.pick(L.load(led_path), ready_now, 3, manual)
ok(52 not in picked and any("Place 52" in n for n in notes),
   "an unfinished design that is no longer ready is held back and named")

# The owner's hand picks that Junique refused come first, ahead of other new ones.
picked, _ = L.pick({"designs": {}}, ready, 4, {3}, prefer=[90, 7, 3])
ok(picked == [90, 7, 1, 2], f"refused hand picks go first, a skipped one stays out ({picked})")
rows = tmp / "manual.csv"
rows.write_text("title,saved_poster_id,junique_status\nA,5,picked - upload by hand\n"
                "B,6,refused as upscaled - fetch again\n", encoding="utf-8")
ok(real_wanted(rows) == [6], "the CSV marks which hand picks the tool fetches")
ok(real_ids(rows) == {5}, "a 'fetch again' pick is no longer skipped")
ok(real_wanted() and not set(real_wanted()) & real_ids(),
   f"the real CSV: the 4 refused picks are wanted and not skipped ({real_wanted()})")

for spid in (25, 13, 35, 85, 148):
    ok(spid in real_wanted(), f"the real CSV: deactivated hand upload {spid} is marked 'fetch again'")

# "Fetch re-uploads only" (2026-11-26): exactly the re-uploads, even while
# the queue holds unfinished designs; one already uploaded and one not ready
# are left out, and the not-ready one is named.
L.mark_uploaded(60, "j60", ledger_path=led_path)
led = L.load(led_path)
waiting_before = [k for k, d in led["designs"].items() if d["status"] in L.WAITING]
ok(waiting_before, "positive control: the queue holds unfinished designs")
queue_first, _ = L.pick(led, ready, 5, manual)
queue_first = [s for s in queue_first if str(s) in waiting_before]
ids = L.redo_list(led, [90, 60, 95, 999])
ok(ids == [90, 95, 999], f"an already uploaded re-upload is not fetched again ({ids})")
lines = []
L.fetch(len(ids), folder, ready=ready, root=root, ledger_path=led_path, emit=lines.append, only=ids)
led = L.load(led_path)
ok(led["batch"] == [90, 95], f"only the re-uploads are in the batch, none of the queue ({led['batch']})")
ok(any("999" in s for s in lines), "a re-upload with no ready file is named")
run(5)
after = L.load(led_path)["batch"]
ok(queue_first and after[:len(queue_first)] == queue_first,
   f"the next plain fetch still takes the queue's unfinished designs first ({queue_first} -> {after})")

# A fetch that dies halfway (2026-12-09: 30 asked, died in the 5th, and the
# window said "waiting 0"): what was copied is recorded, no half picture looks
# ready, and the next fetch takes the same designs and copies only the rest.
f2, l2, real_copy, copies = tmp / "out2", tmp / "ledger2.json", L.shutil.copyfile, []
fetch2 = lambda n, rows: L.fetch(n, f2, ready=rows, root=root, ledger_path=l2, emit=quiet)
def dies_in_the_5th(src, dst):
    copies.append(Path(src).name)
    if len(copies) == 5:
        Path(dst).write_bytes(b"j")
        raise SystemExit("the window was killed")
    return real_copy(src, dst)
def counted(src, dst):
    copies.append(Path(src).name)
    return real_copy(src, dst)
plan, _ = L.pick(L.load(l2), ready, 30, manual)
L.shutil.copyfile = dies_in_the_5th
try:
    fetch2(30, ready); died = False
except SystemExit:
    died = True
led = L.load(l2)
ok(died and led["batch"] == plan[:4] and L.summary(led)["waiting"] == 4,
   f"a fetch that dies in the 5th file keeps the 4 before it ({led['batch']})")
ok(len(list(f2.glob("*.jpg"))) == 4, "the half-copied 5th file does not look like a finished picture")
l2.unlink()                        # the real case: 4 whole files and an empty one, none recorded
(f2 / "Place 6.jpg").write_bytes(b"")
copies.clear()
L.shutil.copyfile = counted
fetch2(30, ready)
led = L.load(l2)
ok(led["batch"] == plan and len(copies) == 26 and all(Path(d["file"]).read_bytes() == b"jpg"
                                                     for d in led["designs"].values()),
   f"the next fetch gives the same 30, whole, and copies only the 26 not here ({len(copies)} copied)")
copies.clear()
fetch2(30, [{**r, "processed_image_id": 5001} if r["saved_poster_id"] == 1 else r for r in ready])
ok(copies == ["1.jpg"], f"a picture re-made on the server is copied again, the rest are not ({copies})")
L.shutil.copyfile = real_copy

# Shops (2026-11-26): fill shop A to its cap, then B. Old uploads with no
# shop belong to the first shop; by_hand designs count too.
shops = [{"name": "A", "id": "a", "cap": 4, "by_hand": 1}, {"name": "B", "id": "b", "cap": 2}]
sl = {"designs": {"1": {"status": "uploaded"}, "2": {"status": "uploaded"},
                  "3": {"status": "fetched"}, "4": {"status": "failed"}}}
ok(L.shop_counts(sl, shops) == {"a": 3, "b": 0}, f"old uploads and by-hand count in shop A ({L.shop_counts(sl, shops)})")
ok(L.current_shop(sl, shops)["id"] == "a", "shop A still has room at 3 of 4")
sl["designs"]["3"] = {"status": "uploaded", "shop": "a"}
ok(L.current_shop(sl, shops)["id"] == "b", "at 4 of 4 the next design goes to shop B")
ok(L.current_shop({"designs": {}}, shops, skip={"a"})["id"] == "b", "a shop Junique shows as full is skipped")
sl["designs"].update({"5": {"status": "uploaded", "shop": "b"}, "6": {"status": "uploaded", "shop": "b"}})
ok(L.current_shop(sl, shops) is None, "when every shop is full there is no shop")
L.mark_uploaded(95, "j95", ledger_path=led_path, shop="b")
ok(L.load(led_path)["designs"]["95"]["shop"] == "b", "an upload records its shop")
ok(L.shops_line(sl, shops) == "A 4/4 · B 2/2", L.shops_line(sl, shops))

# The real shops.json and the real ledger: Shop 1 holds 94 tool uploads + 1 by hand
# (Junique showed 95 on 2026-11-26); the 5 re-uploads take it to 100, then Shop 2.
real_shops = L.load_shops()
ok(len(real_shops) >= 2 and all(len(s["id"]) == 36 for s in real_shops), "the real shops.json reads")
if L.LEDGER.exists():
    real = L.load()
    c = L.shop_counts(real, real_shops)[real_shops[0]["id"]]
    left = real_shops[0]["cap"] - c
    print(f"     (real ledger: {L.shops_line(real, real_shops)}; {left} until Shop 1 is full)")

print("ALL PASS")
