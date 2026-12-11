# Monsoon to Plate

[![tests](https://github.com/soumyadip-admin/monsoon-to-plate/actions/workflows/test.yml/badge.svg)](https://github.com/soumyadip-admin/monsoon-to-plate/actions/workflows/test.yml)
[![deploy check](https://github.com/soumyadip-admin/monsoon-to-plate/actions/workflows/deploy-check.yml/badge.svg)](https://github.com/soumyadip-admin/monsoon-to-plate/actions/workflows/deploy-check.yml)
[![licence: MIT](https://img.shields.io/badge/licence-MIT-blue.svg)](LICENSE)

Rain falls on a field. Months later your grocery bill changes. This measures the gap.

**[Open the live site →](https://monsoon-to-plate.onrender.com)**  — hosted on a free tier, so
the first load after a quiet spell spends about 50 seconds waking up.

![The page as it opens, over a dark monsoon sky: a headline naming the market with the
strongest evidence in the database, the lag in months, the correlation, how many months
of data are behind it, and a confidence badge. Which market that is moves as the backfill
grows.](docs/screenshot.jpg)

For every Indian market in the UN's food price database, it correlates **rainfall at that
market's own coordinate** against **the price of each commodity N months later**, and keeps
the lag where the relationship is strongest.

It exists because `api.data.gov.in` and `agmarknet.gov.in` refuse connections from non-Indian
IP addresses, which makes them unusable from Render or GitHub Actions. The same Department of
Consumer Affairs price data is republished by the World Food Programme via FAO GIEWS, on
infrastructure that answers from anywhere.

## Status

Working end to end. Audited line by line and corrected — see [Audit](#audit). Last re-proved
on 26 Nov 2026 by deleting everything, unpacking a clean clone, and running the build and all
three harnesses against it from scratch.

The four rows below are rewritten from the database by `tools/coverage.py`, which the
nightly job runs, so they do not go stale as the backfill grows.

| | |
|---|---|
<!-- status:start -->
| Price rows | **216,151** (1994-01 → 2026-10, retail, 170 markets, 32 states, 41 commodities) |
| Weather | 743 complete months per coordinate, ERA5 via Open-Meteo, from 1965 |
| Coordinates cached | 145 of 168 — the rest is a rate-limited backfill, see below |
| Lag curves | 2772 over 140 markets, one per market/commodity pair with ≥ 24 joined months |
<!-- status:end -->
| Front end | one page, no framework, no build step, no dependencies |
| Tests | 171 offline (`pytest tests/ -q`) + 315 headless browser checks (`verify/`), on three Python versions in CI |
| Cold deploy | one command, half a second or twenty, no API key — see [Deploying it](#deploying-it) |

## Quick start

```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python bootstrap.py                    # downloads 10 MB, or rebuilds in ~20s
.venv/bin/gunicorn app:app --bind 0.0.0.0:8000   # the page is at /
```

That is the whole thing, from an empty clone to a working site. To grow it past the
<!-- shipped:start -->145<!-- shipped:end --> coordinates that ship in the repo, add `.venv/bin/python ingest/weather.py 8` and then
`.venv/bin/python analysis/lag.py` — see the rate limit below.

`python app.py` also works, but that is Flask's development server. `Procfile` and
`render.yaml` both use gunicorn.

## Deploying it

The database is about 70 MB and deliberately not in git, so a fresh checkout has nothing to
serve. `bootstrap.py` gets one of two ways, and tries them in this order:

**1. Download the artifact the nightly job publishes.** `.github/publish-db.sh` vacuums the
finished database, gzips it to about 10 MB and uploads it to a rolling release tag,
`db-latest`. The asset URL is stable, public, and needs no token to fetch. Measured end to
end against a local copy of the release: **0.53 s**, against 29.5 s to reassemble the same
database from scratch.

**2. Reassemble it**, from the two things that travel well on their own:

| Piece | Where it comes from | Cost |
|---|---|---|
<!-- seed:start -->
| Weather | `data/weather-seed.csv.gz`, committed — 107,622 month-rows, 829 KB | instant |
<!-- seed:end -->
| Prices | one WFP download via HDX, works from any IP, no key | ~20 s |
| Lag curves | arithmetic over the two tables above | ~8 s |

Only the weather is checked in, because only the weather is rate-limited. Prices are a free
global file and the curves are seconds of maths — committing either would be dead weight.

```
Push to GitHub → Render reads render.yaml → pip install && python bootstrap.py → live
```

Nothing to upload by hand, no secret to set, and nothing to configure for either route.
`bootstrap.py` works the artifact's address out from the repository the checkout came from —
`RENDER_GIT_REPO_SLUG` during a Render build, `GITHUB_REPOSITORY` inside Actions, and
otherwise `git config remote.origin.url`, which covers everything else including a plain
local clone. A fork of this repository publishes to, and downloads from, its own releases
without a line being changed. `MONSOON_DB_URL` overrides the whole calculation if you want
the database hosted somewhere else entirely.

### Route 2 is not a fallback in the apologetic sense

It is the route that runs on the very first deploy, before any Action has had a chance to
publish anything, and it produces a complete site on its own. The artifact is a cache in
front of it, and **the committed seed, not the artifact, is the record.** Anything at all
wrong with the download — a 404 before the first publish, a dead host, a timeout, a
half-finished transfer, GitHub serving an HTML error page, a corrupt file, or a technically
valid database with no curves in it — costs one logged line and then the build reassembles
instead. Every one of those is a test.

Two details make "the seed is the record" true in code rather than only in this paragraph.

The download lands beside the real file and is moved into place only after it opens and
reports curves, so a bad artifact cannot damage a database that was already there.

And a deploy that used the artifact then loads the committed seed over it. `INSERT OR
IGNORE`, so this can only add; if the seed turns out to hold coordinates the artifact never
had, the curves are rebuilt over both. In the ordinary case the artifact already contains
the seed, nothing is added and nothing is rebuilt — two tenths of a second.

Measured at a point when the repository held 26 coordinates: an artifact deliberately
stripped of three of them came back with 23 coordinates and 474 curves, the seed put the
missing 2,226 rows back, and the deploy served the full 26 and 547 — in 3.9 s rather than
the 22 s a rebuild would have taken. Without that step the site would have come up three
markets short, and come up perfectly happily. The nightly job does the same thing for the
same reason, before it re-exports the seed.

`bootstrap.py` is also safe to re-run: on a database that already has curves it exits in
0.1 s without touching the network, so a CSS-only redeploy downloads nothing at all.

The seed loads with `INSERT OR IGNORE`, never `REPLACE` — a running database may hold months
the committed file predates, and a stale checkout must not overwrite fresher data.

### It fits in the free tier

Render's free plan is 512 MB of RAM, and a build that gets OOM-killed is a bad thing to
discover after announcing a link. Measured:

| | Peak RSS |
|---|---|
| `bootstrap.py`, empty clone to a servable database | **186 MB** worst of four runs |
| gunicorn, 2 workers × 4 threads, after 40 concurrent `/api/series` | **113 MB** worst of four |

Measured five times from a fresh clone — once at 16 coordinates, three times at 26 and once
at 37 — 186, 181, 180, 169 and 161 MB to build, 114, 113, 112, 108 and 107 MB to serve. Both
figures above are the worst of the five, because the claim being made is that it fits. The
spread is the parse, rather than the coverage:
neither figure tracks how many markets are in the database. The build's peak is the
216,151-row WFP parse, which
is a fixed cost: `lag.build` walks one market/commodity pair at a time and never holds the
set. The server reads precomputed tables and streams nothing large.

Those are the figures for route 2, the reassembly — the expensive route. Downloading the
artifact instead streams the response to disk in chunks and never holds the file in memory,
so it costs a few megabytes on top of the interpreter.

Free services also sleep after 15 minutes idle and take about 50 seconds to wake, which only
matters on the day you post the link.

### How coverage grows after launch

The nightly Action backfills a few more coordinates, rebuilds the curves, **publishes the
database as a release asset, and re-exports the seed and commits it back**. The commit is what
makes new data reach the live site: Render redeploys on push, and the deploy downloads the
asset that was published moments earlier, so the site has more markets in the morning.
Without the commit the work would die in an Actions cache, which Render cannot read.

Two outputs rather than one, because they do different jobs. The asset makes the deploy
fast — ten megabytes instead of twenty seconds of reassembly. The commit is what makes it
*happen*, and it is also the durable copy: release assets can be deleted, a repository's
history is harder to lose. If every asset vanished tomorrow, every deploy would simply take
the slow route and nothing would be lost.

The export is byte-deterministic (`mtime=0`, empty filename in the gzip header), so a night
that adds nothing produces no commit and no pointless redeploy. The asset is republished
either way: an upload nobody needed costs ten megabytes, while an asset that quietly stopped
being refreshed would have every deploy after it serving stale prices, and that is not the
kind of thing anyone notices quickly.

## The rate limit, which is the real constraint

Open-Meteo does **not** charge one call per request. Anything over 14 days or 10 variables is
weighted. A 62-year, three-variable pull works out at roughly:

```
(22,604 days / 14) x (3 variables / 10)  ~=  480 calls
```

against a budget of 5,000/hour and 10,000/day, **per IP**. Measured in practice: somewhere
between five and eleven coordinates go through before the limiter starts returning 429, and
then nothing at all until the hour rolls over.

So the 168-coordinate backfill is a multi-night job, not a single run. This is designed for:

- `backfill()` skips coordinates already cached, so every run resumes where the last stopped
- a 429 stops the run cleanly instead of hammering the endpoint
- the scheduled job chips away nightly and exits in seconds once the backlog clears
- `CHEAP_VARS` fetches rainfall only, roughly 3x cheaper, if that is all you need

**The queue order decides what the site contains for the next month**, not merely what it
contains eventually. At roughly twenty coordinates a day against 168, sorting by latitude —
which is what this did first — walks the backfill north from India's southern tip, and a month
of work buys you Kerala and Tamil Nadu. `coordinates()` instead takes the longest price history
from each state in turn, round-robin, so the first thirty coordinates span thirty states:
Mumbai (355 priced months), Chennai (354), Bhopal (344), Delhi (343), Kolkata (340), and on
down. The map fills out wide and then deepens.

If you ever need the whole thing at once, the Open-Meteo server is AGPL and self-hostable with
no limits.

**Never call Open-Meteo from a web request.** The limit is per IP, so on Render every visitor
would share one budget. All routes in `app.py` read precomputed SQLite tables only.

## How much to trust a number

Nine lags are tested per market/commodity pair, so some strong-looking correlations are luck.
Every curve is scored:

| Label | Meaning |
|---|---|
| `strong` | ≥ 60 months of history and r well clear of the 2/√n threshold |
| `weak` | clears the threshold, but on a short series |
| `noise` | below the threshold, or under 24 months — do not present it |

Prices are de-trended before correlating, so decades of inflation cannot manufacture a
correlation. This still does not demonstrate causation, and the UI should not claim it does.

<!-- tiers:start -->
Over the 145 coordinates cached so far, 1644 pairs scored `noise`, 968 `weak` and 160 `strong`.
<!-- tiers:end -->
<!-- onions:start -->
The closest thing here to a real finding is onions. 137 markets have an onion curve and 129 of
them are **positive**. 45 of those clear the `strong` bar, on separate price series, peaking at
lag 1–5:

| Market | Lag | r | Joined months |
|---|---|---|---|
| Rourkela | 4 | +0.571 | 87 |
| Rajkot | 4 | +0.484 | 120 |
| Bhagalpur | 3 | +0.470 | 122 |
| Bhopal | 3 | +0.454 | 122 |
| Siliguri | 4 | +0.452 | 114 |
| Agartala | 5 | +0.446 | 116 |
| Aizawl | 5 | +0.441 | 93 |
| Panaji | 4 | +0.434 | 103 |
| Dharwad | 3 | +0.434 | 118 |
| Varanasi | 4 | +0.432 | 120 |
| Sambalpur | 3 | +0.430 | 122 |
| Kolkata | 3 | +0.425 | 120 |
| Guwahati | 4 | +0.424 | 118 |
| Kota | 3 | +0.420 | 121 |
| Ernakulam | 4 | +0.419 | 118 |
| Ranchi | 3 | +0.409 | 120 |
| Lucknow | 4 | +0.404 | 120 |
| T.Puram | 4 | +0.403 | 87 |
| Mumbai | 4 | +0.402 | 279 |
| Raipur | 4 | +0.401 | 120 |
| Nagpur | 3 | +0.399 | 116 |
| Bengaluru | 3 | +0.395 | 120 |
| Cuttack | 3 | +0.392 | 122 |
| Kozhikode | 5 | +0.387 | 72 |
| Shillong | 4 | +0.384 | 118 |
| Panchkula | 5 | +0.375 | 87 |
| Indore | 3 | +0.374 | 122 |
| Kanpur | 4 | +0.369 | 120 |
| Thiruchirapalli | 1 | +0.368 | 115 |
| Hyderabad | 3 | +0.367 | 120 |
| Vijaywada | 3 | +0.363 | 118 |
| Patna | 4 | +0.363 | 277 |
| Dindigul | 1 | +0.349 | 118 |
| Jabalpur | 4 | +0.347 | 89 |
| Puducherry | 2 | +0.346 | 121 |
| Dimapur | 4 | +0.341 | 114 |
| Chennai | 1 | +0.335 | 282 |
| Mandi | 3 | +0.333 | 122 |
| Dehradun | 4 | +0.312 | 120 |
| Ahmedabad | 4 | +0.310 | 120 |
| Shimla | 3 | +0.305 | 122 |
| Chandigarh | 4 | +0.301 | 120 |
| Agra | 3 | +0.300 | 122 |
| Bathinda | 5 | +0.285 | 112 |
| Delhi | 3 | +0.272 | 280 |

2 strong onion curves run the other way: **Bhubaneshwar** (lag 8, r = −0.391), **Port Blair**
(lag 8, r = −0.432). Both sit at the edge of the 8-month search window, which is the shape of a
fit with nothing underneath it: the engine had nowhere further to look and stopped there.
<!-- onions:end -->

Port Blair is a negative control nobody designed: an island group 1,300 km offshore that ships
its onions in, so rain falling on Port Blair has nothing to do with the crop that sets the
price. The engine does not know that and still gets it right, because the only curve it can
find there is a boundary fit.

Each stored curve records the `pricetype` and `unit` it describes, because a market can report
the same commodity as both retail ₹/KG and wholesale ₹/100KG and those must never be mixed.

### Which of these survive being looked for

A single r says whether one market's prices move with its own rain. Dozens of markets moving
the *same way* says something that no individual r can, and it is cheap to check: the engine
chooses each lag by the size of `|r|`, which inflates the magnitude it reports — nine tries at
a maximum — but it has no preference between a positive one and a negative one. So under the
null hypothesis the **sign** is a fair coin even though the size is not, and a sign test is
the right instrument.

The site renders this table itself, from the database, above the method cards — so the
result is on the page a visitor actually lands on and not only in the repository:

![The findings section as the site renders it: twenty-one commodities, each with how many of
its markets agree on direction and the sign-test p. Onions is highlighted and marked
"survives". Every other row is printed and none of them clears.](docs/what-survives.jpg)

<!-- signs:start -->
Twenty-one commodities is twenty-one chances to find something, so the bar moves with the number
of tries: 21 commodities have curves in at least 10 markets, which puts a Bonferroni threshold
at 0.05 / 21 = 2.4e-03.

| Commodity | Markets | Same direction | p | |
|---|---:|---:|---:|---|
| Onions | 137 | 129 up | 3.1e-29 | **survives** |
| Lentils (urad) | 137 | 97 down | 1.2e-06 | **survives** |
| Milk (pasteurized) | 131 | 93 down | 1.7e-06 | **survives** |
| Salt (iodised) | 136 | 92 down | 4.7e-05 | **survives** |
| Oil (mustard) | 136 | 90 up | 2.0e-04 | **survives** |
| Lentils (moong) | 137 | 89 down | 5.8e-04 | **survives** |
| Lentils | 137 | 85 down | 6.1e-03 |  |
| Rice | 140 | 86 down | 8.6e-03 |  |
| Potatoes | 137 | 84 up | 1.0e-02 |  |
| Sugar | 137 | 82 up | 2.6e-02 |  |
| Wheat flour | 138 | 81 down | 5.0e-02 |  |
| Tomatoes | 136 | 78 up | 1.0e-01 |  |
| Oil (palm) | 119 | 68 up | 1.4e-01 |  |
| Wheat | 125 | 71 up | 1.5e-01 |  |
| Oil (soybean) | 107 | 60 down | 2.5e-01 |  |
| Lentils (masur) | 138 | 76 up | 2.7e-01 |  |
| Tea (black) | 132 | 71 down | 4.3e-01 |  |
| Oil (sunflower) | 125 | 65 up | 7.2e-01 |  |
| Sugar (jaggery/gur) | 135 | 69 down | 8.6e-01 |  |
| Oil (groundnut) | 108 | 55 down | 9.2e-01 |  |
| Ghee (vanaspati) | 133 | 67 down | 1.0e+00 |  |

One clears it: **Onions** (p = 3e-29), **Lentils (urad)** (p = 1e-06), **Milk (pasteurized)** (p
= 2e-06), **Salt (iodised)** (p = 5e-05), **Oil (mustard)** (p = 2e-04), **Lentils (moong)** (p
= 6e-04). Everything else in the list is the coin landing where coins land. That is the honest
shape of this result — not twenty findings, one.
<!-- signs:end -->

What this does not buy is independence. Neighbouring markets share weather, and onions travel
between them by road, so these are not separate experiments and the p is not a significance
claim. Read it as: *this is not an artefact of how the lag was picked.* The
direction is also the one agronomy would predict — rain damages a standing kharif onion crop
and the shortage reaches the retail price a few months later — and the two markets that run
the other way are the two whose peak sits on the edge of the search window.

## The page

`/` is a single scrubbable month. Drag the slider — or press play — and the readouts walk
forward together: rainfall this month on the left, the price it lands on `best_lag` months
later on the right, with the two charts tracking underneath.

<!-- opens:start -->
It opens on **Patna sugar (jaggery/gur), lag 1, r = +0.693 over 89 months**, and which market
that is gets picked rather than hardcoded.
<!-- opens:end -->
Ranking on the size of `r` alone opened the page on Port Blair — the negative control above,
the one market in the set where the mechanism cannot work — under a `STRONG` badge. So the
rank is confidence tier first, scaled clear of everything else, then `|r|`, then a penalty for
a peak sitting on lag 0 or lag 8. A maximum at the edge of the search window is not
demonstrably a maximum; the real one may lie outside it and the engine simply clipped. Port
Blair is still in the picker. It is not the first thing a visitor sees.

The rule lives once, in `lag.rank`. `app.py` uses it to write the link-preview card, so the
card names the same market the page is about to open on; `web/js/app.js` carries a copy, so
the page can pick without a second request. A test pins the two together.

### The background is the data

The sky behind the page is not a stock animation. It is a WebGL fragment shader whose
rainfall uniform is the actual ERA5 total for the month under the scrubber, at that market's
own coordinate. Ernakulam runs from a 16 mm January average to 1,247 mm in May 2024, so scrubbing
the slider takes the frame from a hazy brown dry-season horizon to a near-black overcast with
three layers of streaking rain, drops running down the glass and lightning behind the cloud
deck. The animation *is* the chart.

![The same market and the same page in two different months. On the left, January 2023 with
2 mm of rain: a hazy brown dry-season horizon. On the right, August 2020 with 947 mm: a
near-black overcast with three layers of streaking rain and drops running down the
glass.](docs/dry-vs-wet.jpg)

Same market, same page, two months apart in the record — 2 mm of rain against 947 mm.
Nothing about the sky is authored; both frames are the shader reading the ERA5 total for
the month under the scrubber.

```
rainfall (mm) -> wetness -> sky palette, cloud opacity, rain density,
                            droplet count, lightning rate
```

Intensity maps as `sqrt`, not linearly. Monthly rainfall is wildly skewed, and on a linear map
ten months of the year look identically dry.

Three renderers, picked at load:

| Tier | When | What you get |
|---|---|---|
| `webgl2` | WebGL 2 available and the shader links | Full shader: FBM cloud deck, three rain layers, refracting drops on glass |
| `canvas` | No WebGL 2, or the shader fails | 2D particle rain over a painted gradient |
| `static` | No canvas at all, or `prefers-reduced-motion` | The painted gradient, still rainfall-coloured |

The current tier is printed in the page footer. The frame loop also watches its own FPS and
steps down — droplet layers first, then device pixel ratio — rather than dropping a phone to a
slideshow.

The drop-on-glass approach (grid cells, a sliding head, a bead trail, refraction by offsetting
the scene lookup) is the technique BigWings made well known in "Heartfelt" on Shadertoy.
**This implementation is written from scratch**, because Shadertoy's default licence is
CC BY-NC-SA and would make this repo non-commercial. No `VANTA.WAVES` either: it is MIT and it
works, but it is also the single most recognisable template on a portfolio site.

### The rest of it

- **Deep links.** `?market=Ernakulam&commodity=Onions&month=2011-12` restores the exact frame.
  The URL rewrite is debounced at 500 ms, because playback renders nine months a second and
  Safari caps `replaceState` at roughly 100 calls per 30 seconds.
- **The scrubber is bounded to the priced stretch.** Rainfall runs from 1965, prices from about
  2010. Let the slider roam all 742 months and nine readouts in ten say "no record". The charts
  still draw the whole record, with the unpriced years dimmed — that gap is the honest part.
- **Nothing from the database is ever written as HTML.** Market and commodity names come out of
  SQLite and are appended as text nodes.
- **Keyboard and screen reader.** Skip link, space bar toggles playback, the scrubber is a real
  `<input type=range>`, the charts have text alternatives.
- **No horizontal overflow at 320, 390, 768 or 1440 px**, verified rather than assumed.
- **A wrong address gets the site's own 404**, in the same palette with a way back, rather
  than Flask's unstyled default — and anything under `/api/` gets JSON instead, because an
  HTML 404 is a parse error at the far end. Both are tested.
- **The security headers are real rather than decorative.** `Content-Security-Policy` is
  `default-src 'self'` with no `unsafe-inline` and no `unsafe-eval`, which it can afford to
  be because the page has no inline script and no inline style — including the noscript
  box, which carries a class instead of a `style=` attribute for exactly that reason. A test
  asserts the policy has no escape hatch, and a second asserts the page still deserves it.
  `frame-ancestors` allows `*.github.io`, so the live site can be embedded in a GitHub Pages
  portfolio — framing only matters where a click can change something, and every route here
  is a GET over a read-only database.

Verified headless in Chrome (puppeteer, SwiftShader) by two harnesses, both in the repo and
both run against a database rebuilt by `bootstrap.py` from a fresh clone — so what is
verified is what a deploy actually serves, not what works on the machine that built it.

`verify/sweep.mjs` — **60 checks**: every market × every commodity loading without error,
play/pause holding, deep links resolving, the API-down path showing a readable message,
console silent, zero page errors, zero failed requests.

`verify/fifteen.mjs` — **255 checks** over fifteen chosen crop/market pairs, from the wettest
market in the set to the driest, a peak at lag 0 and one at lag 8, the longest history and
the shortest the analysis will accept, a slash in a commodity name, and two controls where a
rainfall signal would mean the method was lying. For each pair it drives the scrubber to that
market's driest month and its wettest and asserts that the figure on screen is the figure in
the database, that the sky's wetness is the one `sqrt(rain / local record)` implies, and that
the price quoted is the one `best_lag` months later rather than the one beside it.

`verify/gallery.mjs` takes no measurements. It writes the nine pictures worth putting in a
post — the page on a laptop, the same page on a phone, the charts on their own, one month
with no rain beside one with 947 mm of it, and a pair the method declines to find anything
in. It waits ten seconds before the first shot: the sky reaches full strength immediately
but the drops still have to fall into the frame.

`web/og.png` is the link-preview card — 1,200 × 630, rendered by screenshotting
`verify/card.html` in the same headless Chrome and quantised with ImageMagick to 136 KB. The
`/` route rewrites `og:image` to an absolute URL at request time, because LinkedIn and Slack
fetch it without running any JavaScript and reject a relative path.

## Layout

```
db.py                  schema, migrations, connection
bootstrap.py           empty checkout -> servable database, run at deploy time
ingest/wfp.py          UN food prices  -> prices table
ingest/weather.py      Open-Meteo ERA5 -> weather table
ingest/seed.py         weather table  <-> data/weather-seed.csv.gz
analysis/lag.py        correlation engine -> lags table
app.py                 read-only Flask API, serves the page
data/weather-seed.csv.gz  the rate-limited table, committed so deploys can rebuild
web/index.html         the page
web/css/app.css        all of the styling
web/js/rain.js         the shader background and its two fallbacks
web/js/charts.js       timeline and lag-curve canvases
web/js/app.js          state, fetching, scrubbing, playback
web/og.png             link-preview card, 1200x630
docs/                  the two screenshots embedded in this README
tools/coverage.py      rewrites the counts in this README from the database
tests/test_pipeline.py offline tests, no network
.github/publish-db.sh  vacuums, gzips and uploads the database as a release asset
verify/sweep.mjs       headless browser sweep, 60 checks, dev only
verify/fifteen.mjs     fifteen crops, driest month vs wettest, 255 checks, dev only
verify/card.mjs        renders verify/card.html to web/og.png, dev only
verify/shot.mjs        screenshots the page as a visitor meets it, dev only
verify/gallery.mjs     the set of screenshots worth showing people, dev only
.github/workflows/test.yml          pytest on 3.11/3.12/3.13 + repo hygiene, offline
.github/workflows/deploy-check.yml  weekly: does a real deploy still build and serve
.github/workflows/refresh.yml       monthly prices, nightly weather; both publish and commit
Procfile render.yaml   Render deployment
```

The site itself has no bundler, no `node_modules` and no npm — three ES modules served as
they are written. `verify/` is the one npm thing in the repo and it never ships: it is a
development harness, and nothing under `web/` imports it.

## API

```
GET /                                        the page
GET /health
GET /api/markets                             every playable market, best curve first
GET /api/series/Ernakulam/Onions             rain and price month by month
GET /api/findings                            the sign-test table, as data
GET /api/commodities
GET /api/states
GET /api/prices?commodity=Onions&state=Kerala&pricetype=Retail&limit=100
GET /api/lag/Onions?state=Kerala
GET /api/lag/Sugar%20(jaggery/gur)
GET /api/weather?lat=9.98&lon=76.28
```

`/api/markets` (33 KB, ~5 ms) is what fills the pickers: only markets whose coordinate
already has weather cached, each with its full commodity list and its strongest curve,
ordered by that curve.

`/api/series/<market>/<commodity>` (42 KB, ~27 ms) is everything the page animates — all 742
cached rain months, the 127 of them that have a price, the full lag curve, and the scales.
Unknown pairs are a 404. Unpriced months come back with `"price": null` rather than being
dropped. Written as a CTE plus a `LEFT JOIN`; as a correlated subquery it ran 742 times and
took 569 ms.

`limit` is clamped to 1–2000. Bad numbers return 400, a missing database returns 503, and
every response carries `Access-Control-Allow-Origin: *`. Nothing here writes, and nothing here
reaches the network.

## Audit

A line-by-line pass on 25 Nov 2026 found 19 defects. All are fixed, each with a regression
test. The four that changed published numbers:

| | Defect | Effect |
|---|---|---|
| 1 | Lags stepped forward by array position, not calendar month | 88 of 118 series have gaps, so the wrong months were compared. **63 of 114 curves moved**; Tiruvanantapuram tomatoes went from lag 1 r=+0.42 to lag 7 r=−0.42 |
| 2 | `AVG(price)` blended units and price types | Chennai rice read **834**, the mean of ₹23.2/KG retail and ₹1,982.6/100KG wholesale. Now one series per pair, retail in the smallest unit |
| 3 | De-trending fitted against array position | Same gap problem, on the inflation trend being removed |
| 4 | The newest month was always partial | ERA5 runs ~5 days behind, so the current month looked artificially dry. Short months are dropped |

The rest: `?limit=-1` returned all 216,151 rows in a 28 MB response (SQLite reads `LIMIT -1`
as unlimited); `?limit=abc` and `?lat=abc` were 500s; `Sugar (jaggery/gur)` had no reachable
route; stale curves were never deleted on rebuild; a month with no rain readings was stored as
0 mm rather than unknown; connections leaked 18 handles on a 55 MB file; schema DDL re-ran on
every request; `/api/commodities` took 139 ms (now 18 ms, via covering indexes); and
`.gitignore`, `Procfile`, `render.yaml`, `runtime.txt` and `LICENSE` were all missing — a
`git add .` would have committed the 55 MB database and the virtualenv.

Confirmed safe, no change needed: SQL injection (everything is parameterized), 40 parallel
requests all 200, no file-descriptor growth over 400 requests.

A second pass over the front end, driven headless rather than by eye, found five more:
`onmode` was assigned one line after the constructor that already fired it; the FPS downgrade
undid itself on the next `resize()`; the 2D fallback could never acquire a context once a
WebGL one existed on the same canvas; a `<select>` with a long option forced 407 px of content
into a 390 px viewport (`1fr` cannot shrink below its widest item — `minmax(0, 1fr)` can); and
`/api/markets` looked up each row's commodity list by market name while grouping by market
*and* state. All five are fixed, the last with a regression test.

A third pass, this time over deployment rather than code, found the one defect that would have
mattered most: **the project could not actually be deployed.** The ~70 MB database is
gitignored, the scheduled job built it into a GitHub Actions cache that Render cannot read,
and the environment variable meant to supply it existed only as a comment. A fresh clone would
have started with an empty database, `/health` would have returned 503, Render would have
marked the service unhealthy, and the link on the portfolio would have been dead. Fixed by
`bootstrap.py` plus the committed weather seed, with nine tests covering it — including one
that asserts a warm database never reaches the network, and one that asserts an unbuildable
database exits non-zero instead of quietly serving an empty site. The other half of that
problem — the finished database being trapped in a cache only CI can read — is closed by
`.github/publish-db.sh`, which puts it on a release the deploy can simply fetch.

A fourth pass went crop by crop rather than page by page — `verify/fifteen.mjs`, fifteen
chosen pairs from the wettest market to the driest — and found three more. The headline and
the share card both said *"Jaipur's wheat cost more in December"*: the verb was hardcoded
plural, so every mass noun in the set read as a typo. On a curve peaking below −0.5 the value
label was drawn under the bar, which is exactly where the lag number under the axis already
was, so the two printed on top of each other. And a convenience symlink to `node_modules` had
been committed, because `node_modules/` with a trailing slash matches a directory and a
symlink is a file — a clone would have pulled a dangling link. All three are fixed; the first
has three regression tests, including one pinning the browser's copy of the rule to the
server's.

The same pass, run against a site rebuilt from an empty clone rather than against the
developer's own database, turned up two more. The page opened on Port Blair, because the
ranking looked at the size of `r` and nothing else — fixed above. And the first attempt at
that fix was itself wrong: a flat 0.5 penalty, against tiers only 1.0 apart and an `|r|` that
spans exactly 1.0, could drop a `strong` curve below a `weak` one. The test asserting
"the penalty is a tie-breaker, not a demotion" failed on the first run and the tiers were
scaled apart.

A fifth pass ran the scheduled job itself — three consecutive nights of it, against a local
bare repository standing in for GitHub, a directory standing in for the release, and a
deploy in between each one. Backfilling real coordinates from Open-Meteo each night, the
loop took the site from 27 markets to 38 and found the one defect that only shows up when
the job runs twice. `round(-0.04, 1)` is `-0.0`, and `%g` writes that as `-0`; SQLite reads
it back as plain `0.0`. So exporting the seed, loading that file, and exporting again
produced two files differing by one character — and a Himalayan December supplies the
`-0.04`. Harmless to the data, but it meant that every time the Actions cache was evicted
the job would commit that character and redeploy the site for nothing. Two tests now pin it:
one that no export contains a negative zero, and one that export → load → export is byte
identical.

## Attribution — required, not optional

- **Food prices:** WFP via HDX, CC BY-IGO. Originally Department of Consumer Affairs, Government of India, via FAO GIEWS.
- **Weather:** "Weather data by Open-Meteo.com", CC BY 4.0, ERA5 reanalysis.

`LICENSE` is MIT for the code only; the data keeps its own terms.

Open-Meteo's free tier is **non-commercial**. No ads and no paid plan on top of it without a
commercial subscription. NASA POWER is public domain if you ever need that freedom for free.
