# verify

The headless harnesses behind every claim in the main README. They are
development tools, not part of the site: nothing in `web/` or `app.py` imports
them, and the offline `pytest` suite does not need them.

```bash
# in one terminal, from the repo root
python bootstrap.py && gunicorn app:app --bind 0.0.0.0:8099

# in another, from here
npm install
BASE=http://127.0.0.1:8099 REPO=.. node sweep.mjs     # 60 checks, breadth
BASE=http://127.0.0.1:8099 node fifteen.mjs           # 255 checks, depth
BASE=http://127.0.0.1:8099 OUT=../../shots node gallery.mjs   # pictures, not checks
```

The two harnesses exit non-zero on failure and print every check they ran.

## sweep.mjs — does anything break?

What it covers, in order:

| | |
|---|---|
| 0 | every ES module in `web/js` parses — a syntax error there is silent, the page simply never initialises |
| 1 | first load: renderer tier, pickers filled, readouts filled, and **what the page opens on** — strong confidence, an interior lag, a long history |
| 2 | every market × every commodity, one at a time, watching for a blank readout or a visible error |
| 3 | play advances the scrubber, pause holds it, the space bar toggles it |
| 4 | a deep link restores market, commodity and month; scrubbing writes the URL back |
| 5 | no horizontal overflow at 320, 390, 768 and 1440 px |
| 6 | `prefers-reduced-motion` drops to the static tier and the page still works |
| 7 | with every `/api/` request aborted, the page shows a readable message and throws nothing |
| 8 | skip link, `lang`, `title`, labelled scrubber, and canvas `aria-label`s carrying the actual reading |
| 9 | `og:image` is absolute, 200s, and is small enough for a link unfurler |
| 10 | status codes and timings across the API, including the malformed-input paths |

Console errors, uncaught page errors and failed network requests are collected
throughout and asserted empty.

## fifteen.mjs — is what it shows actually true?

Fifteen crop/market pairs, chosen rather than sampled. Between them: the
wettest market in the set (Shillong, 3,984 mm/yr) and the driest (Jaipur, 285),
a peak at lag 0 and one at lag 8, a positive curve and a negative one, 318
months of history and the 24-month minimum, brackets and a slash in commodity
names, a dot in a market name, and two controls — tea in Chennai, salt in
Mysore — where a strong rainfall signal would mean the method was lying.

For each pair it opens the deep link, then drives the scrubber to that market's
driest month and its wettest and checks:

| | |
|---|---|
| | the deep link lands on the pair it names |
| | lag, r, n and confidence on screen are the row in the database |
| | the headline names this market |
| | the millimetres on screen are the millimetres in the database, both months |
| | the sky's wetness is the `sqrt(rain / local record)` the renderer should reach |
| | the sky is visibly wetter in the wet month than the dry one |
| | the price quoted is the one `best_lag` months later, not the one beside it |
| | console silent, nothing thrown, nothing failed |

A screenshot of each pair lands in `verify/shots/`, which is gitignored.

## gallery.mjs — pictures for other people

Not a test. Nine screenshots: the page on a 1440 × 900 laptop and on a 390 ×
844 phone, the charts on their own at both widths, a month with 2 mm of rain
beside one with 947, and a pair the method declines to find anything in. Each
shot waits for the sky to arrive before it fires — the wetness is set at once,
but the drops fall into the frame over the following few seconds, and a
screenshot taken early is of a clear night.

Two details worth keeping if you edit it. The first shot waits ten seconds
rather than six, because the heaviest months take longest to look heavy. And
the phone chart shot widens the window before photographing the element:
asking Chrome to capture past the bottom of the window drags `position: fixed`
furniture into the frame, and the one fixed thing here is the keyboard-only
"Skip to the data" link, which would then appear in a picture of a page where
no visitor ever sees it.

## Run it against a fresh clone

Point `BASE` at a database built by `bootstrap.py` in a **fresh clone**, not at
your working copy. The defect this catches is the one that matters: a site that
works on the machine that built it and is empty everywhere else.
