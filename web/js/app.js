/* State, fetching and wiring.
 *
 * One rule runs through this file: the page never claims more than the data
 * supports. A `noise` curve is labelled noise in the same type size as a
 * `strong` one, and a month with no recorded price says so instead of drawing
 * a convenient zero.
 */

import { MonsoonBackground } from "./rain.js";
import { drawLagCurve, drawTimeline } from "./charts.js";

const MONTHS = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];

const $ = (id) => document.getElementById(id);

const el = {
  bg: $("bg"), mode: $("renderMode"),
  market: $("market"), commodity: $("commodity"),
  scrub: $("scrub"), monthOut: $("monthOut"),
  play: $("play"), playLabel: $("playLabel"),
  rainVal: $("rainVal"), rainSub: $("rainSub"),
  priceVal: $("priceVal"), priceSub: $("priceSub"), priceWhen: $("priceWhen"),
  arrowLag: $("arrowLag"),
  lagNum: $("lagNum"), lagR: $("lagR"), lagN: $("lagN"), lagConf: $("lagConf"),
  hero: $("hero"), nPrices: $("nPrices"),
  timeline: $("timeline"), lagcurve: $("lagcurve"),
  curveNote: $("curveNote"), footerMeta: $("footerMeta"),
  err: $("err"), console: $("console"),
};

const state = {
  markets: [],
  series: null,
  index: 0,
  lo: 0,          // scrub bounds: the stretch that actually has prices in it
  hi: 0,
  playing: false,
  lastTick: 0,
  raf: 0,
};

const bg = new MonsoonBackground(el.bg, {
  onmode(m) {
    el.mode.textContent = { webgl2: "WebGL", canvas: "Canvas 2D", static: "Static" }[m] || m;
    el.mode.title = {
      webgl2: "Full shader background, driven by the rainfall record",
      canvas: "WebGL unavailable — 2D fallback, same rainfall signal",
      static: "Reduced motion or no canvas — the background is a still image",
    }[m] || "";
  },
});

// --- helpers -----------------------------------------------------------------

function fail(msg, detail) {
  // Nodes rather than innerHTML. msg carries market and commodity names out of
  // the database and detail carries whatever string the failure threw, so
  // escaping by hand at every call site would be one forgotten call from a
  // hole. Building it this way there is nothing to forget.
  el.err.hidden = false;
  el.err.replaceChildren(msg);
  if (detail) {
    const d = document.createElement("span");
    d.className = "err-detail";
    d.textContent = detail;
    el.err.append(d);
  }
  console.error(msg, detail || "");
}

function clearFail() { el.err.hidden = true; }

async function getJSON(url) {
  const res = await fetch(url, { headers: { Accept: "application/json" } });
  if (!res.ok) {
    let why = `HTTP ${res.status}`;
    try { why = (await res.json()).error || why; } catch { /* body was not JSON */ }
    throw new Error(why);
  }
  return res.json();
}

const fmtMonth = (m) => {
  if (!m) return "—";
  const [y, mo] = m.split("-");
  return `${MONTHS[+mo - 1]} ${y}`;
};

const rupees = (v) => `₹${v >= 100 ? Math.round(v) : v.toFixed(2)}`;

// --- rendering ---------------------------------------------------------------

function renderHeadline() {
  const s = state.series;
  const { best_lag: lag, best_r: r, n_months: n, confidence } = s.lag;

  el.lagNum.textContent = lag;
  el.lagR.textContent = (r >= 0 ? "+" : "") + r.toFixed(3);
  el.lagN.textContent = n;
  el.lagConf.replaceChildren(Object.assign(document.createElement("span"),
    { className: `badge ${confidence}`, textContent: confidence }));
  el.arrowLag.textContent = lag === 0 ? "same month" : `${lag} month${lag === 1 ? "" : "s"} later`;
  el.priceWhen.textContent = lag === 0 ? "that month" : `${lag} month${lag === 1 ? "" : "s"} later`;

  // The headline uses the market's own wettest calendar month, which is a
  // stable fact about the place rather than whatever the scrubber is on.
  const byCal = new Array(12).fill(0);
  const counts = new Array(12).fill(0);
  for (const m of s.months) {
    if (m.rain == null) continue;
    const i = +m.month.slice(5, 7) - 1;
    byCal[i] += m.rain;
    counts[i]++;
  }
  let wettest = 0;
  for (let i = 1; i < 12; i++) {
    if (counts[i] && byCal[i] / counts[i] > byCal[wettest] / (counts[wettest] || 1)) wettest = i;
  }

  // Built as nodes rather than innerHTML: market and commodity names come out
  // of the database, and nothing from the database should be able to write
  // markup into this page.
  const subject = `${s.market}'s ${s.commodity.toLowerCase()}`;
  // "Onions cost more", but "wheat costs more". The head noun is whatever is
  // in front of the bracket, so "Lentils (moong)" is plural and "Milk
  // (pasteurized)" is not. app.py carries the same rule for the share card.
  const plural = s.commodity.split("(")[0].trim().toLowerCase().endsWith("s");
  el.hero.replaceChildren();
  if (confidence === "noise") {
    el.hero.append(`Rain falls in ${MONTHS[wettest]}.`, document.createElement("br"),
      `${subject} ${plural ? "do" : "does"} not follow it.`);
  } else {
    const month = document.createElement("span");
    month.className = "accent-price";
    month.textContent = MONTHS[(wettest + lag) % 12];
    el.hero.append(`Rain falls in ${MONTHS[wettest]}.`, document.createElement("br"),
      `${subject} cost${plural ? "" : "s"} ${r >= 0 ? "more" : "less"} in `, month, ".");
  }

  el.curveNote.textContent = confidence === "noise"
    ? "No offset here clears the significance threshold. This pair is noise — the bars are "
      + "shown so you can see that for yourself rather than take my word for it."
    : `Correlation at every offset from 0 to 8 months. The peak sits at ${lag}, `
      + `at r = ${(r >= 0 ? "+" : "") + r.toFixed(2)}, measured on ${n} months of overlap.`;

  /* A canvas is an unlabelled graphic to a screen reader. Both get the reading
     in words. Set here rather than in renderMonth, because playback redraws
     nine times a second and that is no way to treat an accessibility tree. */
  const priced = s.months.filter((m) => m.price != null).length;
  el.timeline.setAttribute("aria-label",
    `Rainfall and ${s.commodity.toLowerCase()} price in ${s.market}, month by month. `
    + `${s.months.length} months of rainfall from ${fmtMonth(s.months[0]?.month)}, `
    + `${priced} of them with a recorded price.`);
  el.lagcurve.setAttribute("aria-label",
    confidence === "noise"
      ? `Correlation at offsets of 0 to 8 months for ${s.commodity.toLowerCase()} in `
        + `${s.market}. No offset clears the significance threshold.`
      : `Correlation at offsets of 0 to 8 months for ${s.commodity.toLowerCase()} in `
        + `${s.market}. The peak is at ${lag} month${lag === 1 ? "" : "s"}, `
        + `r = ${(r >= 0 ? "+" : "") + r.toFixed(2)} over ${n} months, rated ${confidence}.`);
}

function renderMonth() {
  const s = state.series;
  const i = state.index;
  const now = s.months[i];
  if (!now) return;

  el.monthOut.textContent = fmtMonth(now.month);
  const max = s.scale.rain_max || 1;
  el.rainVal.textContent = now.rain == null ? "no record" : `${Math.round(now.rain)} mm`;
  if (now.rain == null) {
    el.rainSub.textContent = " ";
  } else {
    const pct = (now.rain / max) * 100;
    el.rainSub.textContent =
      `${pct > 0 && pct < 1 ? "<1" : Math.round(pct)}% of this market's wettest month on record`;
  }

  const lag = s.lag.best_lag;
  const target = s.months[i + lag];
  if (target && target.price != null) {
    el.priceVal.textContent = `${rupees(target.price)}/${s.unit.toLowerCase()}`;
    el.priceSub.textContent = `${s.pricetype.toLowerCase()}, ${fmtMonth(target.month)}`;
  } else {
    el.priceVal.textContent = "no record";
    el.priceSub.textContent = target
      ? `nothing reported for ${fmtMonth(target.month)}`
      : "past the end of the record";
  }

  bg.setWeather({ rain: now.rain, rainMax: max, tmax: now.tmax });
  drawTimeline(el.timeline, s.months, s.scale, i, lag, { lo: state.lo, hi: state.hi });
  syncURL();
}

function redrawCharts() {
  if (!state.series) return;
  drawLagCurve(el.lagcurve, state.series.lag.curve, state.series.lag.best_lag);
  drawTimeline(el.timeline, state.series.months, state.series.scale,
    state.index, state.series.lag.best_lag, { lo: state.lo, hi: state.hi });
}

// --- data --------------------------------------------------------------------

/* Mirrors MAX_LAG in analysis/lag.py. A test asserts the two agree. */
const MAX_LAG = 8;

/* A result ranks by how much weight it can carry, not by the size of r. A
   weak r = 0.62 on 32 months is a worse thing to open on than a strong
   r = 0.42 on 118.

   A peak sitting on lag 0 or lag MAX_LAG is docked, because those are the ends
   of the search window and a maximum at the edge of a range is not
   demonstrably a maximum: the real one may lie outside and the engine simply
   clipped to the boundary. Left unpenalised, the page opened on Port Blair
   onions, lag 8, r = -0.43 - an island group 1,300 km offshore that ships its
   onions in, which is to say the largest number in the set was the one with
   the least behind it. It is still in the picker. It is not the first thing a
   visitor sees.

   The tier is scaled past anything the rest of the expression can reach. At
   its natural 0/1/2 the gap between tiers is 1.0, which is exactly the range
   of |r|, so the edge penalty alone was enough to drop a strong curve under a
   flattering weak one. Evidence first, always; the rest only breaks ties. */
const rank = (c) =>
  ({ strong: 2, weak: 1 }[c.confidence] || 0) * 10
  + Math.abs(c.best_r)
  - (c.best_lag === 0 || c.best_lag === MAX_LAG ? 0.5 : 0);

function fillCommodities(market) {
  const m = state.markets.find((x) => x.market === market);
  el.commodity.replaceChildren();
  if (!m) return;
  let best = null;
  for (const c of m.series) {
    const o = document.createElement("option");
    o.value = c.commodity;
    const r = (c.best_r >= 0 ? "+" : "") + c.best_r.toFixed(2);
    o.textContent = `${c.commodity} — lag ${c.best_lag}, r ${r} (${c.confidence})`;
    el.commodity.append(o);
    if (!best || rank(c) > rank(best)) best = c;
  }
  if (best) el.commodity.value = best.commodity;
}

async function loadSeries(market, commodity, keepIndex = false) {
  el.console.classList.add("loading");
  try {
    const s = await getJSON(
      `/api/series/${encodeURIComponent(market)}/${commodity.split("/").map(encodeURIComponent).join("/")}`);
    state.series = s;
    clearFail();

    // Rainfall goes back to 1965, prices only cover about a decade of that.
    // Let the scrubber roam the whole record and nine readouts in ten say
    // "no record", so it is bounded to the priced stretch - plus the lag, so
    // the handoff is reachable at both ends. The chart still draws all of it.
    let first = -1, last = -1;
    s.months.forEach((m, i) => {
      if (m.price == null) return;
      if (first < 0) first = i;
      last = i;
    });
    state.lo = first < 0 ? 0 : Math.max(0, first - s.lag.best_lag - 2);
    state.hi = last < 0 ? s.months.length - 1 : Math.min(s.months.length - 1, last + 1);
    el.scrub.min = String(state.lo);
    el.scrub.max = String(state.hi);

    if (!keepIndex) {
      // Land on a month that has both halves of the claim, so the first thing
      // on screen is a rainfall figure and the price it is paired with.
      state.index = state.lo;
      for (let i = state.lo; i <= state.hi; i++) {
        const t = s.months[i + s.lag.best_lag];
        if (s.months[i].rain != null && t && t.price != null) { state.index = i; break; }
      }
    }
    state.index = Math.min(Math.max(state.index, state.lo), state.hi);
    el.scrub.value = String(state.index);

    renderHeadline();
    renderMonth();
    redrawCharts();

    const priced = s.months.filter((m) => m.price != null).length;
    el.footerMeta.textContent =
      `${s.market}, ${s.state} · ${s.latitude}, ${s.longitude} · `
      + `${s.months.length} months of rainfall, ${priced} with a recorded price · `
      + `${s.pricetype} ${s.unit}`;
  } catch (e) {
    fail(`Could not load ${commodity} in ${market}.`, e.message);
  } finally {
    el.console.classList.remove("loading");
  }
}

async function boot() {
  try {
    state.markets = await getJSON("/api/markets");
  } catch (e) {
    fail("The API did not answer, so there is nothing to show.", e.message);
    return;
  }
  if (!state.markets.length) {
    fail("No market has weather cached yet. The backfill is rate limited and runs nightly.");
    return;
  }

  // WFP publishes a new month of prices roughly monthly, so the count in the
  // lede comes from the server rather than being typed in and going stale.
  // Deliberately not awaited: a number in a sentence is not worth delaying
  // the page for, and the typed-in figure is a reasonable fallback.
  getJSON("/health")
    .then((h) => {
      const n = h?.rows?.prices;
      if (n) el.nPrices.textContent = n.toLocaleString("en-US");
    })
    .catch(() => {});

  for (const m of state.markets) {
    const o = document.createElement("option");
    o.value = m.market;
    o.textContent = `${m.market}, ${m.state}`;
    el.market.append(o);
  }

  // Prefer whatever is actually defensible: the strongest `strong` curve.
  const params = new URLSearchParams(location.search);
  let market = params.get("market");
  let commodity = params.get("commodity");
  if (!market || !state.markets.some((m) => m.market === market)) {
    let best = null;
    for (const m of state.markets) {
      for (const c of m.series) {
        if (!best || rank(c) > rank(best.c)) best = { c, market: m.market };
      }
    }
    market = best.market;
    commodity = best.c.commodity;
  }

  el.market.value = market;
  fillCommodities(market);
  if (commodity && [...el.commodity.options].some((o) => o.value === commodity)) {
    el.commodity.value = commodity;
  }
  await loadSeries(el.market.value, el.commodity.value);

  const month = params.get("month");
  if (month && state.series) {
    const i = state.series.months.findIndex((m) => m.month === month);
    if (i >= state.lo && i <= state.hi) {
      state.index = i;
      el.scrub.value = String(i);
      renderMonth();
    }
  }
}

/* Debounced: playback calls renderMonth nine times a second, and Safari caps
   replaceState at roughly a hundred calls per thirty seconds. */
let urlT = 0;
function syncURL() {
  clearTimeout(urlT);
  urlT = setTimeout(() => {
    if (!state.series) return;
    const p = new URLSearchParams({
      market: state.series.market,
      commodity: state.series.commodity,
      month: state.series.months[state.index].month,
    });
    history.replaceState(null, "", `?${p}`);
  }, 500);
}

// --- playback ----------------------------------------------------------------

const SPEED = 9;   // months per second

function tick(now) {
  if (!state.playing) return;
  const dt = Math.min((now - state.lastTick) / 1000, 0.25);
  state.lastTick = now;
  state.carry = (state.carry || 0) + dt * SPEED;
  while (state.carry >= 1) {
    state.carry -= 1;
    state.index++;
    if (state.index > state.hi) state.index = state.lo;
  }
  el.scrub.value = String(state.index);
  renderMonth();
  state.raf = requestAnimationFrame(tick);
}

function setPlaying(on) {
  state.playing = on && !!state.series;
  el.play.dataset.playing = String(state.playing);
  el.playLabel.textContent = state.playing ? "Pause" : "Play";
  el.play.setAttribute("aria-label", state.playing ? "Pause the timeline" : "Play the timeline");
  if (state.playing) {
    state.lastTick = performance.now();
    state.carry = 0;
    state.raf = requestAnimationFrame(tick);
  } else if (state.raf) {
    cancelAnimationFrame(state.raf);
  }
}

// --- events ------------------------------------------------------------------

el.market.addEventListener("change", () => {
  fillCommodities(el.market.value);
  loadSeries(el.market.value, el.commodity.value);
});

el.commodity.addEventListener("change", () =>
  loadSeries(el.market.value, el.commodity.value));

el.scrub.addEventListener("input", () => {
  state.index = Number(el.scrub.value);
  renderMonth();
});

el.scrub.addEventListener("pointerdown", () => setPlaying(false));

el.play.addEventListener("click", () => setPlaying(!state.playing));

document.addEventListener("keydown", (e) => {
  const tag = e.target.tagName;
  if (e.code === "Space" && tag !== "SELECT" && tag !== "BUTTON" && tag !== "INPUT") {
    e.preventDefault();
    setPlaying(!state.playing);
  }
});

document.addEventListener("visibilitychange", () => {
  if (document.hidden && state.playing) setPlaying(false);
});

let resizeT = 0;
addEventListener("resize", () => {
  clearTimeout(resizeT);
  resizeT = setTimeout(redrawCharts, 120);
}, { passive: true });

/* Useful from the console, and what the headless checks drive. */
window.monsoon = { bg, state, loadSeries, setPlaying };

boot();
