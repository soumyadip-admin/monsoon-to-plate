/**
 * A set of screenshots for showing the thing to other people.
 *
 * shot.mjs takes one picture of the front page. This takes the handful you
 * would actually put in a post: the website on a laptop, the same site on a
 * phone, the charts on their own, and the page in a dry month beside the same
 * page in a wet one so the sky can be seen doing its job.
 *
 * Every shot waits for the rain to ramp up first - the background eases in
 * over about three seconds, and a picture taken before that is of a dark grey
 * rectangle.
 *
 *   BASE=http://127.0.0.1:8000 OUT=/home/user/workspace/screenshots node gallery.mjs
 */
import puppeteer from "puppeteer";
import { mkdir } from "node:fs/promises";

const BASE = process.env.BASE || "http://127.0.0.1:8000";
const OUT = process.env.OUT || "shots-gallery";
const LAUNCH = {
  headless: "shell",
  args: ["--no-sandbox", "--disable-dev-shm-usage",
    "--use-gl=swiftshader", "--enable-unsafe-swiftshader", "--hide-scrollbars"],
};

const DESKTOP = { width: 1440, height: 900, deviceScaleFactor: 2 };
const PHONE = { width: 390, height: 844, deviceScaleFactor: 3, isMobile: true, hasTouch: true };

/** Load a market/commodity pair and let the sky finish arriving. */
async function visit(page, { market, commodity, month }, settle = 6500) {
  const q = new URLSearchParams({ market, commodity });
  if (month != null) q.set("month", String(month));
  // domcontentloaded, not networkidle0 - see the note in sweep.mjs.
  await page.goto(`${BASE}/?${q}`, { waitUntil: "domcontentloaded", timeout: 60000 });
  await page.waitForFunction(
    () => window.monsoon?.state?.series && document.querySelector("#lagNum")?.textContent !== "—",
    { timeout: 30000 });
  await new Promise((r) => setTimeout(r, settle));
}

/** What the page is showing right now, so the log says more than "saved". */
const readOut = (page) => page.evaluate(() => ({
  hero: document.querySelector("#hero").innerText.replace(/\n/g, " "),
  lag: document.querySelector("#lagNum").textContent.trim(),
  conf: document.querySelector("#lagConf").innerText.trim(),
  month: document.querySelector("#monthOut").textContent.trim(),
  rain: document.querySelector("#rainVal").textContent.trim(),
  price: document.querySelector("#priceVal").textContent.trim(),
  sky: +window.monsoon.bg.wet.target.toFixed(3),
}));

async function save(page, name, opts = {}) {
  const path = `${OUT}/${name}.png`;
  await page.screenshot({ path, ...opts });
  const s = await readOut(page);
  console.log(`  ${name.padEnd(26)} ${s.month.padEnd(14)} rain ${s.rain.padEnd(9)} ` +
    `price ${s.price.padEnd(10)} sky ${String(s.sky).padEnd(5)} | ${s.hero}`);
}

await mkdir(OUT, { recursive: true });
const browser = await puppeteer.launch(LAUNCH);
const page = await browser.newPage();
page.on("console", (m) => m.type() === "error" && console.log("  !! console:", m.text()));
page.on("pageerror", (e) => console.log("  !! page error:", e.message));

// The website, on a laptop. Kolkata's tomatoes are the strongest curve in the
// set, so this is the page at its most convincing.
console.log("website (1440x900)");
await page.setViewport(DESKTOP);
// Ten seconds, not six: the drops fall from above the top of the frame, and
// the first few seconds of a wet month are spent with the storm still on its
// way down. The sky is at full strength long before it looks it.
await visit(page, { market: "Kolkata", commodity: "Tomatoes", month: "2015-07" }, 10000);
await save(page, "website-1-main");
await save(page, "website-2-full", { fullPage: true });

// The charts on their own: rainfall above, price below, and the bar chart of
// every lag from 0 to 11 with the winner picked out.
const charts = await page.$("#console");
await charts.screenshot({ path: `${OUT}/website-3-charts.png` });
console.log("  website-3-charts           (the console section on its own)");

// A dry month and a wet one, same market, so the sky can be compared.
console.log("\nthe sky follows the rain (same market, two months)");
await visit(page, { market: "Mumbai", commodity: "Onions", month: "2023-01" });
await save(page, "website-4-dry-month");
// August 2020, not July 2023: the wettest month of all has no price four
// months after it, so the panel would correctly but unhelpfully read "no
// record" in the shot meant to show the number moving.
await visit(page, { market: "Mumbai", commodity: "Onions", month: "2020-08" });
await save(page, "website-5-wet-month");

// A pair that does not correlate. The site is allowed to say so, and that is
// worth a picture of its own.
console.log("\nthe honest answer");
await visit(page, { market: "Chennai", commodity: "Tea (black)" });
await save(page, "website-6-no-pattern");

// The same site on a phone. Nothing is hidden on mobile - the charts reflow.
console.log("\napp (390x844, 3x)");
await page.setViewport(PHONE);
await visit(page, { market: "Shillong", commodity: "Onions", month: "2015-08" });
await save(page, "app-1-main");
await save(page, "app-2-full", { fullPage: true });
// On a phone the charts are far below the fold, so a viewport shot would just
// be the headline again. Photograph the section itself - but first make the
// window tall enough to hold it. Asking Chrome to shoot past the bottom of the
// window drags `position: fixed` furniture into the frame, and the one piece
// of fixed furniture here is the keyboard-only "Skip to the data" link, which
// a phone user never sees. It would be in the picture and in nobody's browser.
await page.setViewport({ ...PHONE, height: 2000 });
await visit(page, { market: "Delhi", commodity: "Potatoes", month: "2016-07" });
await (await page.$("#console")).screenshot({ path: `${OUT}/app-3-charts.png` });
console.log("  app-3-charts               (the console section, reflowed for a phone)");

await browser.close();
console.log(`\nwritten to ${OUT}`);
