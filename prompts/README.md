# Painting prompts (step 1)

| File | Status |
|---|---|
| `painting_main.txt` | **The main painting prompt** since 2026-12-01 (DECIDED by the owner): the round 20 "Towerfix" prompt, saved on the site with SAVE PROMPT on 2026-12-01 and read back identical (4,927 characters) |
| `deprecated/painting_main_2026-11-04.txt` | The main prompt from 2026-11-04 to 2026-12-01 (the "$60 prompt", round 017/019). To go back: paste it into the prompt box and press SAVE PROMPT |
| `painting_icon_draft.txt` | DRAFT 2026-12-20, not on the site, not yet tested. The "Big local icon" direction the owner picked: the photo is a clue, not the layout; one huge local icon in front, the landmark small behind. Works alone: no style picture and no step 2. The location is typed by hand on the first line, so it has no {LOCATION} placeholder; the copy for the local tester, `site_prompt_tester/prompt_icon.txt`, has it |
| `painting_main_revamp_draft.txt` | DRAFT 2026-12-01, not on the site; the owner tried it (round 22 "Revamped") and turned it down: "not what i want". A rebuild of the main prompt against invented content: two passes (trace the photo, then paint it), a framing rule that crops and extends only plain sky (the fixed 58% horizon is gone), a fidelity block (nothing added, silhouettes kept exactly, sizes kept, unclear parts get less detail), and weaving that uses forms only at their real height. Lettering, colour and painting style are unchanged from the main prompt. About 18% longer than the towerfix draft |
| `painting_main_towerfix_draft.txt` | DRAFT 2026-12-01, not on the site. Holds the NARROWED version (round 21); the round 20 version is now `painting_main.txt`. The old main prompt with four edits against invented towers in blurry or aerial photos (blur rule, weaving fallback, own viewpoint, no "terminals like its parts against the sky"). Round 20 "Towerfix" (2026-12-01): better on 3 of 20, worse on 2 (Ontario's hazy mountains went flat, Sonoran hills got sharper), so the blur rule was narrowed to buildings only. Round 21 "Towerfix v2" (narrowed, 2026-12-01) against the current prompt (round 19): better on 3 of 20 (Lake Lanier boat kept, Yamoussoukro, Ontario keeps a low hazy ridge instead of one raised peak), worse on 1 (Sonoran hills sharper), same on 16. Port Moresby's tower still gets a pointed cap. The 20 samples hold few blurry buildings, so the tower fix itself is still not proven |
| `deprecated/painting_long_2026-11-01.txt` | The long prompt the site used until then. Kept as a backup; why it was dropped: `deprecated/painting_long_2026-11-01_NOTE.md` |

Since 2026-12-01 `painting_main.txt` is the round 20 "Towerfix" prompt. The
rest of this paragraph and the measurements below describe the prompt before
it, now `deprecated/painting_main_2026-11-04.txt`: the "$60 prompt" with the
reworded title, 4,567 characters and 643 words. It is the prompt tested in site_prompt_tester round
017 ("Iteration 2 $60") and is the same text as
`site_prompt_tester/prompt_short_60_v2.txt`.

**The site does not read this folder.** The prompt the site really uses is the
`openai_prompt` setting of the project, saved with SAVE PROMPT on the Pipeline
dashboard. When the prompt changes, paste the new text there AND here, so this
file always matches the site.

What it measured (MEASURED 2026-11-04, rounds 011, 016 and 017, 20 pictures each,
OpenAI's own token counts, batch prices):

- Prompt text: about 1,031 tokens per painting, against 6,978 for the long prompt.
- One painting: about $0.0149, against $0.0297. Half the price.
- At December volume (about 4,060 paintings) that saves about $60 a month.
- Lettering: letters inside a word vary in size and width, and the secondary
  line usually has its own colour and construction (15 of 20, against 11 of 20
  for the long prompt).
- Watch spelling: round 017 drew "DESRT" for Sonoran Desert, and round 016
  dropped "Royal" from Port Royal. That is one error in 20 each, too few to judge.
