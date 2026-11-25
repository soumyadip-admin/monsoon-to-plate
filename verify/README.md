# verify

The headless sweep behind every claim in the main README. It is a development
tool, not part of the site: nothing in `web/` or `app.py` imports it, and the
offline `pytest` suite does not need it.

```bash
# in one terminal, from the repo root
python bootstrap.py && gunicorn app:app --bind 0.0.0.0:8099

# in another, from here
npm install
BASE=http://127.0.0.1:8099 REPO=.. node sweep.mjs
```

It exits non-zero on the first failure and prints every check it ran. What it
covers, in order:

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

Point `BASE` at a database built by `bootstrap.py` in a **fresh clone**, not at
your working copy. The defect this catches is the one that matters: a site that
works on the machine that built it and is empty everywhere else.
