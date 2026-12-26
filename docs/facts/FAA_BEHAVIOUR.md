<!-- Moved out of CLAUDE.md on 2026-11-02 (TOKEN-SAVER tidy), text unchanged. -->

## FineArtAmerica behaviour — `MEASURED` (do not re-derive these)

**There are THREE upload forms live at the same time** — `updateartwork
.html`, `2025` and `2026` — chosen per request, apparently at random.
`MEASURED 2026-09-06` from saved copies of 2025 and 2026, and the pattern
across redesigns is now clear: **the FIELDS keep their names; the
CONTAINERS around the buttons churn.** `artworkname`, `artworkkeywords`,
`artworkdescription` are identical on all three. The submit ANCHOR is the
same `a.buttonSubmit` on 2025 and 2026 — what 2026 removed was the
`submittopdiv` wrapper our old selector reached the button THROUGH. Point
selectors at the control's own name or class, never at the box it sits in.
Since v158 a selector holds `||`-separated alternatives, and the shipped
`submit_button` default covers all three forms. Observed 2026-08-17 (the
original two-form incident): the movie project failed three times in a row
while MUSIK succeeded on the same account minutes later, which looked
exactly like a per-project bug and was not.

Consequences:

  * A missing form field is NOT proof the form changed. It is usually "this
    request got the other page". That is why `upload_pause_after_failures`
    exists — an account is only parked after a RUN of them.
  * When a selector times out, the error lists every field name on the page,
    so the fix is copy-and-paste rather than reading saved HTML.
  * The real fix, not yet built: let a selector hold alternatives, so one
    account can straddle both form versions unattended.

**FAA challenges the Linux server as a bot, but not the Windows node.**
Reading the control panel with a plain HTTP client returns "Verify Visitor —
Are you human? Please check the box in order to continue", regardless of
headers or which URL is used. The node does not see this, because it arrives
in a real Chrome carrying the account's own profile — the one that cleared
the challenge once and holds the cookie. This is why earnings reading is a
node job. Do not try to solve it with headers, a different HTTP client, or a
guessed endpoint; all three were tried and cost three deploy cycles.

**The Balance page is a running ledger and its own checksum.** 78 rows for
this account = 70 sales + 8 payouts, and gross sales $1,477.21 − payouts
$1,178.93 = $298.28, which is exactly the Current Balance FAA prints at the
top. If our arithmetic does not land on their figure, we have missed rows.

**Payouts are on the 15th, for orders SHIPPED before the 15th of the previous
month** — stated on the Balance page. Ship dates are not published, so this
file used to say the next payout could not be computed. **Measured, that was
too pessimistic.** Across his eight payouts, each one equals the balance left
standing after the PREVIOUS one, to the cent — 7 transitions out of 7. Nothing
is held back for late shipping; the whole month moves as one block, a month
late. So `due_next = their balance − everything credited since the last
payout` ($183.78 of the $298.28 balance, the rest in October).

That is a pattern in one account's history, not a rule they state, so
`_payout_rule_holds()` re-tests it on every render and the screen only makes
the claim while it still passes. `Current Balance` remains the authoritative
"what you are owed" — never replace it with arithmetic, which is how the page
once read "probably $1,477.21" against a real $298.28.


**An upload that is not published leaves nothing behind.** The image is
saved to the shop only when PUBLISH is pressed; leaving the submit page
saves nothing, even though the page already has an artwork number in its
address (`updateartwork2026.html?uniqueid=…`). Owner-reported 2026-11-05,
after 117 uploads failed on that page: no unfinished uploads in the shop.

**The upload limit is not a strict 100 in 24 hours.** `MEASURED 2026-11-05`:
FineArtAmerica accepted 201 uploads on one account within about 14 hours
(100 on 4 Nov 07:57–08:44 UTC, 101 on 4 Nov 21:01–21:48 UTC), then logged
the account out ("logged out due to activity"); every later submit stayed
on the form. Which clock or window it uses is still unmeasured.
Owner-reported 2026-12-09: uploading by hand, he could upload 100 at any
time of day and always 100 more the next morning, so the allowance
resets like a day, not 24 hours after the last upload. Watch 9 Dec 2026:
Inner Eye Press put 95 up on 8 Dec 14:00-21:36 Nairobi and up to 100 on
9 Dec from 10:04 (v331); a log-out that day would say otherwise.
`MEASURED 2026-12-09`: the profile `infinite-images` ("Joined 2026", 56,175
images) is listed under FineArtAmerica's **Brands** (breadcrumb Home >
Brands), not as an ordinary member, and sells under artist names such as
"Vintage Travel Posters". Its public pages stop at page 50 (2,400 images).
A sample of 261 of those 2,400 had only 17 distinct upload dates (6 Apr
to 12 Oct 2026), with 35 of the sample on each of 6 Apr, 11 Apr and 22 Apr:
it uploads in bulk dumps of likely thousands per day. That says nothing
about an ordinary member's limit; a brand account's rules are unknown (`LEAD`).

## The recently sold prints page (`/recentprintsales.html`)

`MEASURED 2026-12-26`:
- The Linux server gets 200 on this page with a plain client. (Listing pages answered it 403 on 2026-08-24.) robots.txt
  does not forbid it.
- About 194 sales. The page says "250 randomly selected ... within the past 24 hours", but a refresh shuffles the ORDER,
  not the sales: five loads over nine minutes gave 194 and then only 4 new ones, and the oldest was 11 hours old.
- Every sale has title, artist, product, town and "N Hours Ago", in the page's plain HTML.
- `render.fineartamerica.com` DRAWS the framed previews on that page. A preview it already holds is served to anyone; a
  new one was refused (403) to our server every time, and to the owner's PC after about 56 in half a minute. Do not try
  to get around it. `images.fineartamerica.com` holds the plain artwork and answered our server 23 of 23, one every 4 s.
  Its address follows from the preview's (`market.artwork_url`); a listing page names it as `og:image`.
- Our own rule: one picture every 15 seconds, and an hour's wait after any refusal.
