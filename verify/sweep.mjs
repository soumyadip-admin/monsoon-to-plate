import puppeteer from "puppeteer";

const BASE = process.env.BASE || "http://127.0.0.1:8099";
const LAUNCH = {
  headless: "new",
  args: [
    "--no-sandbox", "--disable-setuid-sandbox",
    "--use-gl=angle", "--use-angle=swiftshader", "--enable-unsafe-swiftshader",
    "--window-size=1440,900",
  ],
};
/* Not networkidle0. Some Chrome builds never emit that event for this page even
   with zero requests in flight, and then every navigation waits out the clock.
   Every goto below is followed by a waitForFunction on something real anyway,
   which is the stronger check: the markets are loaded, or they are not. */
const NAV = { waitUntil: "domcontentloaded", timeout: 45000 };

/* Loaded, not merely parsed. The market list arrives first and the series a
   moment later, so gating on the pickers alone reads the page mid-flight and
   sees a row of em-dashes. Wait for a reading to actually be on screen. */
const ready = (page) => page.waitForFunction(
  () => document.querySelector("#market")?.options.length > 0
     && document.querySelector("#lagNum")?.textContent.trim() !== "—"
     && document.querySelector("#rainVal")?.textContent.trim() !== "—",
  { timeout: 25000 });

let failures = 0;
const ok = (name, cond, extra = "") => {
  if (!cond) failures++;
  console.log(`${cond ? "  ok  " : "FAIL  "}${name}${extra ? "  " + extra : ""}`);
};

/** Attach console / pageerror / request-failure listeners and return the sinks. */
function watch(page) {
  const sink = { console: [], errors: [], failed: [] };
  page.on("console", (m) => {
    if (m.type() === "error" || m.type() === "warning") sink.console.push(`${m.type()}: ${m.text()}`);
  });
  page.on("pageerror", (e) => sink.errors.push(String(e)));
  page.on("requestfailed", (r) => sink.failed.push(`${r.url()} ${r.failure()?.errorText}`));
  return sink;
}

// --------------------------------------------------- 0. the modules parse
// A syntax error in an ES module is silent: nothing throws, the page just
// never initialises. Cheaper to catch here than to read a 30 s timeout.
console.log("\n=== 0. modules parse ===");
{
  const { execFileSync } = await import("node:child_process");
  const { readdirSync, readFileSync } = await import("node:fs");
  const dir = (process.env.REPO || "..") + "/web/js";
  for (const f of readdirSync(dir).filter((f) => f.endsWith(".js"))) {
    let good = true, msg = "";
    try {
      execFileSync(process.execPath, ["--input-type=module", "--check"],
                   { input: readFileSync(`${dir}/${f}`), stdio: ["pipe", "pipe", "pipe"] });
    } catch (e) { good = false; msg = String(e.stderr).split("\n").slice(0, 3).join(" "); }
    ok(`${f} parses`, good, msg);
  }
}

const browser = await puppeteer.launch(LAUNCH);

// ---------------------------------------------------------------- 1. the page
console.log("\n=== 1. first load ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900, deviceScaleFactor: 1 });
  const sink = watch(page);
  const res = await page.goto(BASE + "/", NAV);
  ok("HTTP 200", res.status() === 200, `got ${res.status()}`);

  await ready(page);

  const state = await page.evaluate(() => ({
    tier: document.querySelector("#renderMode")?.textContent?.trim(),
    markets: document.querySelector("#market").options.length,
    commodities: document.querySelector("#commodity").options.length,
    rain: document.querySelector("#rainVal")?.textContent?.trim(),
    price: document.querySelector("#priceVal")?.textContent?.trim(),
    errHidden: document.querySelector("#err")?.hidden,
    canvasPainted: (() => {
      const c = document.querySelector("#bg");
      return c ? c.width > 0 && c.height > 0 : false;
    })(),
  }));
  console.log("      tier:", state.tier, "| markets:", state.markets,
              "| commodities:", state.commodities);
  console.log("      readout:", state.rain, "->", state.price);

  // What the page chooses to open on is the whole first impression.
  const open = await page.evaluate(() => ({
    market: document.querySelector("#market").value,
    commodity: document.querySelector("#commodity").value,
    headline: document.querySelector("#hero")?.innerText.replace(/\s+/g, " ").trim(),
    lag: +document.querySelector("#lagNum").textContent.trim(),
    r: parseFloat(document.querySelector("#lagR").textContent),
    n: +document.querySelector("#lagN").textContent.trim(),
    conf: document.querySelector("#lagConf").textContent.trim().toLowerCase(),
  }));
  console.log("      opens on:", open.market, "/", open.commodity,
              `lag ${open.lag}, r ${open.r}, n ${open.n}, ${open.conf}`);
  console.log("      headline:", JSON.stringify(open.headline.slice(0, 90)));
  ok("opens on a strong curve", open.conf === "strong", open.conf);
  ok("opens on an interior lag, not the window edge",
     open.lag > 0 && open.lag < 8, `lag ${open.lag}`);
  ok("opens on a long history", open.n >= 60, `n=${open.n}`);
  ok("markets loaded", state.markets > 0, `${state.markets}`);
  ok("commodities loaded", state.commodities > 0, `${state.commodities}`);
  ok("rainfall readout filled", !!state.rain && state.rain !== "—");
  ok("background canvas sized", state.canvasPainted);
  ok("error box hidden", state.errHidden !== false);
  ok("webgl2 tier reached", /webgl/i.test(state.tier || ""), state.tier);
  ok("no console errors", sink.console.length === 0, sink.console.join(" | "));
  ok("no page errors", sink.errors.length === 0, sink.errors.join(" | "));
  ok("no failed requests", sink.failed.length === 0, sink.failed.join(" | "));
  await page.screenshot({ path: "shot-desktop.png" });
  await page.close();
}

// -------------------------------------------- 2. every market x every commodity
console.log("\n=== 2. every market x every commodity ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  const sink = watch(page);
  await page.goto(BASE + "/", NAV);
  await ready(page);

  const markets = await page.$$eval("#market option", (o) => o.map((x) => x.value));
  let pairs = 0, blank = [];
  for (const m of markets) {
    await page.select("#market", m);
    await page.waitForFunction(
      (mm) => document.querySelector("#market").value === mm
              && document.querySelector("#commodity").options.length > 0,
      {}, m);
    const commodities = await page.$$eval("#commodity option", (o) => o.map((x) => x.value));
    for (const c of commodities) {
      await page.select("#commodity", c);
      await new Promise((r) => setTimeout(r, 90));
      const s = await page.evaluate(() => ({
        rain: document.querySelector("#rainVal")?.textContent?.trim(),
        err: document.querySelector("#err")?.hidden === false
             ? document.querySelector("#err").innerText : null,
      }));
      pairs++;
      if (s.err || !s.rain || s.rain === "—") blank.push(`${m}/${c} rain=${s.rain} err=${s.err}`);
    }
  }
  console.log(`      swept ${markets.length} markets, ${pairs} pairs`);
  ok("every pair renders", blank.length === 0, blank.slice(0, 5).join(" | "));
  ok("no console errors across sweep", sink.console.length === 0, sink.console.slice(0, 3).join(" | "));
  ok("no page errors across sweep", sink.errors.length === 0, sink.errors.slice(0, 3).join(" | "));
  ok("no failed requests across sweep", sink.failed.length === 0, sink.failed.slice(0, 3).join(" | "));
  await page.close();
}

// ------------------------------------------------------------ 3. playback
console.log("\n=== 3. playback ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  const sink = watch(page);
  await page.goto(BASE + "/", NAV);
  await ready(page);

  /* Watch for the scrubber to move rather than sleeping a fixed number of
     milliseconds and hoping. Playback runs off requestAnimationFrame, and a
     software-rendered window that nobody is looking at gets throttled hard -
     on a slow run nine frames a second becomes one, and a fixed 900 ms wait
     reports a working feature as broken. */
  const moved = (from) => page.waitForFunction(
    (v) => +document.querySelector("#scrub").value > v, { timeout: 15000, polling: 100 }, from)
    .then(() => true, () => false);
  const at = () => page.$eval("#scrub", (e) => +e.value);

  const before = await at();
  await page.click("#play");
  const advanced = await moved(before);
  const during = await at();
  await page.click("#play");
  await new Promise((r) => setTimeout(r, 700));
  const paused = await at();
  await new Promise((r) => setTimeout(r, 700));
  const stillPaused = await at();

  ok("play advances the scrubber", advanced && during > before, `${before} -> ${during}`);
  ok("pause holds it", paused === stillPaused, `${paused} == ${stillPaused}`);

  // Space bar toggles too.
  await page.keyboard.press("Space");
  const resumed = await moved(stillPaused);
  ok("space bar resumes", resumed, `${stillPaused} -> ${await at()}`);
  ok("no errors during playback", sink.errors.length === 0, sink.errors.join(" | "));
  await page.close();
}

// ------------------------------------------------------------ 4. deep links
console.log("\n=== 4. deep links ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  const sink = watch(page);

  // Pick a real in-range month from the API rather than guessing.
  await page.goto(BASE + "/", NAV);
  await ready(page);
  const probe = await page.evaluate(async () => {
    const ms = await (await fetch("/api/markets")).json();
    const m = ms[0];
    const s = await (await fetch(
      `/api/series/${encodeURIComponent(m.market)}/${encodeURIComponent(m.series[0].commodity)}`)).json();
    const priced = s.months.filter((x) => x.price != null);
    return { market: m.market, commodity: m.series[0].commodity,
             month: priced[Math.floor(priced.length / 2)].month };
  });
  const url = `${BASE}/?market=${encodeURIComponent(probe.market)}`
            + `&commodity=${encodeURIComponent(probe.commodity)}&month=${probe.month}`;
  await page.goto(url, NAV);
  await ready(page);
  await new Promise((r) => setTimeout(r, 400));
  const got = await page.evaluate(() => ({
    market: document.querySelector("#market").value,
    commodity: document.querySelector("#commodity").value,
    month: document.querySelector("#monthOut")?.textContent?.trim(),
  }));
  console.log("      asked:", probe.market, probe.commodity, probe.month);
  console.log("      got  :", got.market, got.commodity, got.month);
  ok("deep link restores market", got.market === probe.market);
  ok("deep link restores commodity", got.commodity === probe.commodity);
  ok("no errors on deep link", sink.errors.length === 0, sink.errors.join(" | "));

  // Scrubbing writes the URL back.
  await page.$eval("#scrub", (e) => {
    e.value = String(Math.max(0, +e.value - 10));
    e.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await new Promise((r) => setTimeout(r, 900));
  const href = page.url();
  ok("scrubbing rewrites the URL", /month=\d{4}-\d{2}/.test(href), href.slice(-40));
  await page.close();
}

// ------------------------------------------------------- 5. responsive layout
console.log("\n=== 5. no horizontal overflow ===");
for (const w of [320, 390, 768, 1440]) {
  const page = await browser.newPage();
  await page.setViewport({ width: w, height: 800, deviceScaleFactor: w < 500 ? 3 : 1 });
  await page.goto(BASE + "/", NAV);
  await ready(page);
  await new Promise((r) => setTimeout(r, 300));
  const over = await page.evaluate(() => {
    const d = document.documentElement;
    const wide = [...document.querySelectorAll("*")]
      .filter((e) => e.getBoundingClientRect().right > d.clientWidth + 1)
      .map((e) => `${e.tagName.toLowerCase()}${e.id ? "#" + e.id : ""} ${Math.round(e.getBoundingClientRect().right)}`);
    return { scroll: d.scrollWidth, client: d.clientWidth, wide: wide.slice(0, 4) };
  });
  ok(`${w}px no overflow`, over.scroll <= over.client + 1,
     `scrollWidth ${over.scroll} vs ${over.client} ${over.wide.join(", ")}`);
  if (w === 390) await page.screenshot({ path: "shot-mobile.png" });
  await page.close();
}

// ------------------------------------------- 6. reduced motion -> static tier
console.log("\n=== 6. prefers-reduced-motion ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  await page.emulateMediaFeatures([{ name: "prefers-reduced-motion", value: "reduce" }]);
  const sink = watch(page);
  await page.goto(BASE + "/", NAV);
  await ready(page);
  const tier = await page.$eval("#renderMode", (e) => e.textContent.trim());
  ok("falls back to static", /static/i.test(tier), tier);
  ok("page still usable", await page.$eval("#rainVal", (e) => e.textContent.trim().length > 0));
  ok("no errors under reduced motion", sink.errors.length === 0, sink.errors.join(" | "));
  await page.close();
}

// ----------------------------------------------------------- 7. API failure
console.log("\n=== 7. API down ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  const sink = watch(page);
  await page.setRequestInterception(true);
  page.on("request", (r) => r.url().includes("/api/") ? r.abort() : r.continue());
  await page.goto(BASE + "/", { waitUntil: "domcontentloaded", timeout: 45000 });
  await new Promise((r) => setTimeout(r, 2500));
  const msg = await page.evaluate(() => {
    const e = document.querySelector("#err");
    return { hidden: e.hidden, text: e.innerText.trim() };
  });
  console.log("      message:", JSON.stringify(msg.text));
  ok("error box is shown", msg.hidden === false);
  ok("message is human-readable", msg.text.length > 10 && !/undefined|\[object/.test(msg.text));
  ok("no uncaught page error", sink.errors.length === 0, sink.errors.join(" | "));
  await page.close();
}

// ----------------------------------------------------- 8. accessibility bits
console.log("\n=== 8. accessibility ===");
{
  const page = await browser.newPage();
  await page.setViewport({ width: 1440, height: 900 });
  await page.goto(BASE + "/", NAV);
  await ready(page);
  await new Promise((r) => setTimeout(r, 400));
  const a = await page.evaluate(() => ({
    skip: !!document.querySelector('a[href="#main"], .skip, .skip-link'),
    timeline: document.querySelector("#timeline")?.getAttribute("aria-label"),
    lagcurve: document.querySelector("#lagcurve")?.getAttribute("aria-label"),
    scrubLabel: document.querySelector("#scrub")?.getAttribute("aria-label")
                || document.querySelector('label[for="scrub"]')?.textContent,
    imgRoles: [...document.querySelectorAll("canvas")].map((c) => c.getAttribute("role")),
    lang: document.documentElement.lang,
    title: document.title,
  }));
  console.log("      timeline:", JSON.stringify((a.timeline || "").slice(0, 110)));
  console.log("      lagcurve:", JSON.stringify((a.lagcurve || "").slice(0, 110)));
  ok("skip link present", a.skip);
  ok("timeline has a data-filled label", (a.timeline || "").length > 60);
  ok("lag curve has a data-filled label", (a.lagcurve || "").length > 40);
  ok("scrubber is labelled", !!a.scrubLabel);
  ok("html lang set", !!a.lang, a.lang);
  ok("title set", a.title.length > 5, a.title);

  // Error detail must not run on into the message for a screen reader.
  const spoken = await page.evaluate(() => {
    const e = document.querySelector("#err");
    e.hidden = false;
    e.replaceChildren("Could not load Ernakulam onions.");
    const d = document.createElement("span");
    d.className = "err-detail";
    d.textContent = "Failed to fetch";
    e.append(d);
    return e.innerText;
  });
  ok("error detail breaks onto its own line", /\n/.test(spoken), JSON.stringify(spoken));
  await page.close();
}

// ------------------------------------------------------ 9. link preview card
console.log("\n=== 9. link preview ===");
{
  const page = await browser.newPage();
  const res = await page.goto(BASE + "/", NAV);
  const html = await res.text();
  const og = /<meta[^>]+property="og:image"[^>]+content="([^"]+)"/.exec(html);
  ok("og:image is absolute", !!og && /^https?:\/\//.test(og[1]), og?.[1]);
  const card = await page.goto(og[1], { timeout: 20000 });
  ok("og:image 200s", card.status() === 200, `${card.status()}`);
  const bytes = (await card.buffer()).length;
  ok("og:image under 300 KB", bytes < 300 * 1024, `${Math.round(bytes / 1024)} KB`);
  const url = /<meta[^>]+property="og:url"[^>]+content="([^"]+)"/.exec(html);
  ok("og:url is absolute", !!url && /^https?:\/\//.test(url[1]), url?.[1]);
  const hasTitle = /<meta[^>]+property="og:title"/.test(html);
  const hasDesc = /<meta[^>]+property="og:description"/.test(html);
  ok("og:title present", hasTitle);
  ok("og:description present", hasDesc);
  // Render terminates TLS at its proxy, so without the fix in app.py an
  // https page serves an http card and LinkedIn drops the image.
  const proxied = await fetch(BASE + "/", {
    headers: { "X-Forwarded-Proto": "https", Host: "monsoon.example.in" },
  }).then((r) => r.text());
  const pog = /<meta[^>]+property="og:image"[^>]+content="([^"]+)"/.exec(proxied);
  ok("card is https when the request is", pog?.[1].startsWith("https://"), pog?.[1]);
  await page.close();
}

// ----------------------------------------------------------- 10. API surface
console.log("\n=== 10. API ===");
{
  const page = await browser.newPage();
  await page.goto(BASE + "/health", { timeout: 20000 });
  const probes = await page.evaluate(async (base) => {
    const out = {};
    for (const [k, u] of Object.entries({
      health: "/health",
      markets: "/api/markets",
      commodities: "/api/commodities",
      states: "/api/states",
      badLimit: "/api/prices?commodity=Onions&limit=abc",
      negLimit: "/api/prices?commodity=Onions&limit=-1",
      badLat: "/api/weather?lat=abc&lon=1",
      missing: "/api/series/Nowhere/Nothing",
      slash: "/api/lag/Sugar%20(jaggery%2Fgur)",
    })) {
      const t0 = performance.now();
      const r = await fetch(base + u);
      let len = 0;
      try { len = (await r.text()).length; } catch {}
      out[k] = { status: r.status, ms: Math.round(performance.now() - t0), kb: Math.round(len / 1024),
                 cors: r.headers.get("access-control-allow-origin") };
    }
    return out;
  }, BASE);
  for (const [k, v] of Object.entries(probes)) {
    console.log(`      ${k.padEnd(12)} ${v.status}  ${String(v.ms).padStart(4)} ms  ${String(v.kb).padStart(4)} KB  cors=${v.cors}`);
  }
  ok("health 200", probes.health.status === 200);
  ok("markets 200", probes.markets.status === 200);
  ok("bad limit is 400", probes.badLimit.status === 400, `${probes.badLimit.status}`);
  ok("negative limit does not dump the table", probes.negLimit.status === 400 || probes.negLimit.kb < 600,
     `${probes.negLimit.status} ${probes.negLimit.kb} KB`);
  ok("bad lat is 400", probes.badLat.status === 400, `${probes.badLat.status}`);
  ok("unknown pair is 404", probes.missing.status === 404, `${probes.missing.status}`);
  ok("slash in commodity name resolves", probes.slash.status === 200, `${probes.slash.status}`);
  ok("CORS header present", probes.markets.cors === "*", `${probes.markets.cors}`);
  await page.close();
}

await browser.close();
console.log(`\n${failures === 0 ? "ALL GREEN" : failures + " FAILURE(S)"}`);
process.exit(failures === 0 ? 0 : 1);
