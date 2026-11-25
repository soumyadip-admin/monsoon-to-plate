/**
 * Fifteen crops, fifteen markets, driest month against wettest month.
 *
 * sweep.mjs proves nothing is broken. This proves the thing is *right*: that
 * the number on the screen is the number in the database, that the sky really
 * does respond to the rainfall of the month under the scrubber, and that the
 * price shown is the one `best_lag` months later rather than the one beside it.
 *
 * The fifteen are chosen, not sampled. Between them they cover the wettest
 * market in the set and the driest, a peak at lag 0 and a peak at lag 8, a
 * positive curve and a negative one, the longest history and the shortest one
 * the analysis will accept, a commodity with a slash in its name, and two
 * controls - tea and salt - where a strong rainfall signal would mean the
 * method was lying.
 */
import puppeteer from "puppeteer";
import { mkdirSync } from "node:fs";

const BASE = process.env.BASE || "http://127.0.0.1:8080";
const SHOTS = "shots";
/* Not networkidle0 - see the note in sweep.mjs. The waitForFunction after each
   goto is the real gate. */
const NAV = { waitUntil: "domcontentloaded", timeout: 45000 };

const CASES = [
  { market: "Shillong",     commodity: "Onions",              rain: 3984, note: "wettest market in the set" },
  { market: "Kozhikode",    commodity: "Rice",                rain: 2948, note: "rice in a rice state - and still noise" },
  { market: "Wayanad",      commodity: "Ghee (vanaspati)",    rain: 2618, note: "parentheses in the name" },
  { market: "Ernakulam",    commodity: "Oil (soybean)",       rain: 2569, note: "24 months - the shortest the analysis accepts" },
  { market: "Port Blair",   commodity: "Onions",              rain: 2207, note: "negative, at the far edge of the window" },
  { market: "T.Puram",      commodity: "Milk (pasteurized)",  rain: 2071, note: "a dot in the market name" },
  { market: "Mumbai",       commodity: "Tomatoes",            rain: 1903, note: "peaks at lag 0 - same month" },
  { market: "Kolkata",      commodity: "Tomatoes",            rain: 1611, note: "strongest curve in the whole set" },
  { market: "Bhubaneshwar", commodity: "Sugar (jaggery/gur)", rain: 1575, note: "a slash in the name" },
  { market: "Palakkad",     commodity: "Lentils (moong)",     rain: 1355, note: "30 months, strongly negative" },
  { market: "Bhopal",       commodity: "Onions",              rain: 1088, note: "the onion story, inland" },
  { market: "Chennai",      commodity: "Tea (black)",         rain: 1016, note: "control: tea is not grown here" },
  { market: "Mysore",       commodity: "Salt (iodised)",      rain:  979, note: "control: salt does not grow" },
  { market: "Delhi",        commodity: "Potatoes",            rain:  693, note: "276 months, negative" },
  { market: "Jaipur",       commodity: "Wheat",               rain:  285, note: "driest market, longest history" },
];

let failures = 0;
const ok = (name, cond, extra = "") => {
  if (!cond) failures++;
  console.log(`    ${cond ? "ok  " : "FAIL"}  ${name}${extra ? "  " + extra : ""}`);
};

const rupees = (v) => `₹${v >= 100 ? Math.round(v) : v.toFixed(2)}`;

/** Move the scrubber to `i`, let the easing settle, and read everything back. */
async function frameAt(page, i) {
  await page.$eval("#scrub", (e, idx) => {
    e.value = String(idx);
    e.dispatchEvent(new Event("input", { bubbles: true }));
  }, i);
  await new Promise((r) => setTimeout(r, 900));   // Smooth() needs a few frames
  return page.evaluate(() => ({
    month: document.querySelector("#monthOut").textContent.trim(),
    rain: document.querySelector("#rainVal").textContent.trim(),
    price: document.querySelector("#priceVal").textContent.trim(),
    priceSub: document.querySelector("#priceSub").textContent.trim(),
    wetTarget: window.monsoon.bg.wet.target,
    wetNow: window.monsoon.bg.wet.v,
    heat: window.monsoon.bg.heat.v,
  }));
}

const LAUNCH = {
  headless: "new",
  args: [
    "--no-sandbox", "--disable-setuid-sandbox",
    "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
    "--window-size=1440,900",
  ],
};

// One page, reused. Fifteen separate pages means fifteen software-rendered
// WebGL contexts, and the renderer runs out of memory somewhere around the
// thirteenth - which looks like a bug in the site and is not one.
const bad = { console: [], errors: [], failed: [] };
let browser = await puppeteer.launch(LAUNCH);
let page = await browser.newPage();

async function attach() {
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  page.on("console", (m) => { if (m.type() === "error" || m.type() === "warning") bad.console.push(m.text()); });
  page.on("pageerror", (e) => bad.errors.push(String(e)));
  page.on("requestfailed", (r) => bad.failed.push(`${r.url()} ${r.failure()?.errorText}`));
}
await attach();

mkdirSync(SHOTS, { recursive: true });

let n = 0;
for (const c of CASES) {
  n++;
  console.log(`\n=== ${String(n).padStart(2)}. ${c.market} / ${c.commodity} `
            + `(${c.rain} mm/yr - ${c.note}) ===`);

  bad.console.length = bad.errors.length = bad.failed.length = 0;
  if (!browser.connected) {           // renderer died; that is the harness, not the site
    browser = await puppeteer.launch(LAUNCH);
    page = await browser.newPage();
    await attach();
  }

  const url = `${BASE}/?market=${encodeURIComponent(c.market)}`
            + `&commodity=${encodeURIComponent(c.commodity)}`;
  const res = await page.goto(url, NAV);
  ok("page 200", res.status() === 200, `${res.status()}`);

  await page.waitForFunction(
    (m, k) => window.monsoon?.state?.series?.market === m
           && window.monsoon?.state?.series?.commodity === k,
    { timeout: 25000 }, c.market, c.commodity);

  // The deep link has to land on the pair it names, not on the default.
  const sel = await page.evaluate(() => ({
    market: document.querySelector("#market").value,
    commodity: document.querySelector("#commodity").value,
  }));
  ok("deep link selects this pair",
     sel.market === c.market && sel.commodity === c.commodity,
     `${sel.market} / ${sel.commodity}`);

  // --- the card on screen against the row in the database -------------------
  const s = await page.evaluate(() => {
    const st = window.monsoon.state;
    return {
      lag: st.series.lag, unit: st.series.unit, scale: st.series.scale,
      months: st.series.months, lo: st.lo, hi: st.hi,
    };
  });
  const api = await page.evaluate(
    async (m, k) => (await fetch(`/api/series/${encodeURIComponent(m)}/${encodeURIComponent(k)}`)).json(),
    c.market, c.commodity);
  const shown = await page.evaluate(() => ({
    lag: +document.querySelector("#lagNum").textContent.trim(),
    r: parseFloat(document.querySelector("#lagR").textContent.replace("−", "-")),
    n: +document.querySelector("#lagN").textContent.trim(),
    conf: document.querySelector("#lagConf").textContent.trim().toLowerCase(),
    headline: document.querySelector("#hero").innerText.replace(/\s+/g, " ").trim(),
  }));
  console.log(`    db:     lag ${api.lag.best_lag}  r ${api.lag.best_r.toFixed(3)}  `
            + `n ${api.lag.n_months}  ${api.lag.confidence}`);
  console.log(`    screen: lag ${shown.lag}  r ${shown.r.toFixed(3)}  n ${shown.n}  ${shown.conf}`);
  console.log(`    headline: ${JSON.stringify(shown.headline.slice(0, 80))}`);
  ok("lag on screen = lag in db", shown.lag === api.lag.best_lag);
  ok("r on screen = r in db", Math.abs(shown.r - api.lag.best_r) < 0.006,
     `${shown.r} vs ${api.lag.best_r.toFixed(3)}`);
  ok("months on screen = months in db", shown.n === api.lag.n_months);
  ok("confidence on screen = confidence in db", shown.conf === api.lag.confidence);
  ok("headline names this market", shown.headline.includes(c.market)
     || shown.headline.toLowerCase().includes(c.commodity.split(" ")[0].toLowerCase()),
     shown.headline.slice(0, 50));

  // --- driest month against wettest month -----------------------------------
  const within = s.months
    .map((m, i) => ({ ...m, i }))
    .filter((m) => m.i >= s.lo && m.i <= s.hi && m.rain != null);
  const dry = within.reduce((a, b) => (b.rain < a.rain ? b : a));
  const wet = within.reduce((a, b) => (b.rain > a.rain ? b : a));

  const fDry = await frameAt(page, dry.i);
  const fWet = await frameAt(page, wet.i);
  console.log(`    dry ${fDry.month.padEnd(9)} ${fDry.rain.padStart(8)}  -> ${fDry.price.padEnd(14)} wet=${fDry.wetNow.toFixed(3)}`);
  console.log(`    wet ${fWet.month.padEnd(9)} ${fWet.rain.padStart(8)}  -> ${fWet.price.padEnd(14)} wet=${fWet.wetNow.toFixed(3)}`);

  ok("dry month reads the database figure",
     fDry.rain === `${Math.round(dry.rain)} mm`, `${fDry.rain} vs ${Math.round(dry.rain)} mm`);
  ok("wet month reads the database figure",
     fWet.rain === `${Math.round(wet.rain)} mm`, `${fWet.rain} vs ${Math.round(wet.rain)} mm`);

  // The sky is driven by sqrt(rain / local record), so recompute it here.
  const max = s.scale.rain_max || 1;
  const expect = (r) => Math.min(1, Math.sqrt(Math.min(r, max) / max) * 1.08);
  ok("sky target matches the dry month's rainfall",
     Math.abs(fDry.wetTarget - expect(dry.rain)) < 0.001,
     `${fDry.wetTarget.toFixed(3)} vs ${expect(dry.rain).toFixed(3)}`);
  ok("sky target matches the wet month's rainfall",
     Math.abs(fWet.wetTarget - expect(wet.rain)) < 0.001,
     `${fWet.wetTarget.toFixed(3)} vs ${expect(wet.rain).toFixed(3)}`);
  ok("the sky actually gets wetter", fWet.wetNow > fDry.wetNow + 0.15,
     `${fDry.wetNow.toFixed(3)} -> ${fWet.wetNow.toFixed(3)}`);

  // The price shown is the one `best_lag` months after the month on the dial.
  for (const [label, f, m] of [["dry", fDry, dry], ["wet", fWet, wet]]) {
    const t = s.months[m.i + api.lag.best_lag];
    const want = t && t.price != null
      ? `${rupees(t.price)}/${s.unit.toLowerCase()}` : "no record";
    ok(`${label}: price is the one ${api.lag.best_lag} months later`,
       f.price === want, `${f.price} vs ${want}`);
  }

  ok("no console errors", bad.console.length === 0, bad.console.slice(0, 2).join(" | "));
  ok("no page errors", bad.errors.length === 0, bad.errors.slice(0, 2).join(" | "));
  ok("no failed requests", bad.failed.length === 0, bad.failed.slice(0, 2).join(" | "));

  const slug = `${String(n).padStart(2, "0")}-${c.market}-${c.commodity}`
    .toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/-+$/, "");
  await page.screenshot({ path: `${SHOTS}/${slug}.png` });
}

await browser.close();
console.log(`\n${failures === 0 ? "ALL GREEN" : failures + " FAILURE(S)"}  `
          + `across ${CASES.length} crop/market pairs`);
process.exit(failures === 0 ? 0 : 1);
