/**
 * Two screenshots of the page as a visitor first meets it: the fold, and the
 * whole scroll. Nothing is posed - no market is selected, no month is set, so
 * what lands in the file is whatever the ranking opens on that day.
 *
 *   BASE=http://127.0.0.1:8080 OUT=/home/user/workspace node shot.mjs
 */
import puppeteer from "puppeteer";

const BASE = process.env.BASE || "http://127.0.0.1:8080";
const OUT = process.env.OUT || ".";

const browser = await puppeteer.launch({
  headless: "new",
  args: [
    "--no-sandbox", "--disable-setuid-sandbox",
    "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
    "--window-size=1440,900",
  ],
});
const page = await browser.newPage();
await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 2 });
await page.goto(BASE + "/", { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForFunction(() => document.querySelector("#market")?.options.length > 0);

// The sky eases towards the month's rainfall over a second or so, and the
// drops need a moment to fill the frame. A screenshot taken at load is of a
// clear night.
await new Promise((r) => setTimeout(r, 4000));

const open = await page.evaluate(() => ({
  market: document.querySelector("#market").value,
  commodity: document.querySelector("#commodity").value,
  month: document.querySelector("#monthOut").textContent.trim(),
  rain: document.querySelector("#rainVal").textContent.trim(),
  price: document.querySelector("#priceVal").textContent.trim(),
  headline: document.querySelector("#hero").innerText.replace(/\s+/g, " ").trim(),
  wet: window.monsoon.bg.wet.v.toFixed(2),
}));
console.log(open);

await page.screenshot({ path: `${OUT}/monsoon-main-page.png` });
await page.screenshot({ path: `${OUT}/monsoon-full-page.png`, fullPage: true });
await browser.close();
console.log(`wrote ${OUT}/monsoon-main-page.png and ${OUT}/monsoon-full-page.png`);
