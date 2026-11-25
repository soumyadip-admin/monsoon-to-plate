/* Canvas charts. Two of them, both redrawn on every scrub.
 *
 * Blue is always rain, amber is always price. That pairing is the only thing
 * a reader has to learn to follow the whole page.
 */

export const RAIN = "#4fc3f7";
export const PRICE = "#ffb74d";
const INK = "#e8eef6";
const MUTED = "#7f8fa6";
const GRID = "rgba(255,255,255,0.07)";

const FONT = '12px ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';
const FONT_SM = '10px ui-sans-serif, system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

/** Size the backing store to the element and return a ready 2D context. */
function surface(canvas) {
  const dpr = Math.min(devicePixelRatio || 1, 2);
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(1, Math.round(rect.width * dpr));
  const h = Math.max(1, Math.round(rect.height * dpr));
  if (canvas.width !== w || canvas.height !== h) {
    canvas.width = w;
    canvas.height = h;
  }
  const ctx = canvas.getContext("2d");
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, rect.width, rect.height);
  return { ctx, w: rect.width, h: rect.height };
}

function roundRect(ctx, x, y, w, h, r) {
  const rr = Math.min(r, Math.abs(w) / 2, Math.abs(h) / 2);
  ctx.beginPath();
  ctx.moveTo(x + rr, y);
  ctx.arcTo(x + w, y, x + w, y + h, rr);
  ctx.arcTo(x + w, y + h, x, y + h, rr);
  ctx.arcTo(x, y + h, x, y, rr);
  ctx.arcTo(x, y, x + w, y, rr);
  ctx.closePath();
}

/**
 * The lag curve: correlation between rain and price at every offset 0..8
 * months. The shape is the finding - a single clean peak means something, a
 * flat row of bars means nothing, and the reader can tell those apart on
 * sight.
 */
export function drawLagCurve(canvas, curve, bestLag) {
  const { ctx, w, h } = surface(canvas);
  if (!curve || !curve.length) return;

  const padL = 34, padR = 10, padT = 14, padB = 26;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const maxR = Math.max(0.5, ...curve.map((p) => Math.abs(p.r ?? 0))) * 1.15;
  const zeroY = padT + plotH / 2;
  const yOf = (r) => zeroY - (r / maxR) * (plotH / 2);

  ctx.font = FONT_SM;
  ctx.textAlign = "right";
  ctx.textBaseline = "middle";
  for (const t of [-maxR / 2, 0, maxR / 2]) {
    const y = yOf(t);
    ctx.strokeStyle = t === 0 ? "rgba(255,255,255,0.22)" : GRID;
    ctx.beginPath();
    ctx.moveTo(padL, y);
    ctx.lineTo(w - padR, y);
    ctx.stroke();
    ctx.fillStyle = MUTED;
    ctx.fillText(t.toFixed(1), padL - 6, y);
  }

  const slot = plotW / curve.length;
  const barW = Math.min(26, slot * 0.56);
  ctx.textAlign = "center";

  for (const p of curve) {
    const cx = padL + slot * (p.lag + 0.5);
    const r = p.r ?? 0;
    const y = yOf(r);
    const isBest = p.lag === bestLag;
    const solid = p.confidence === "strong" || p.confidence === "weak";

    ctx.fillStyle = isBest ? PRICE : solid ? "rgba(79,195,247,0.55)" : "rgba(127,143,166,0.26)";
    roundRect(ctx, cx - barW / 2, Math.min(y, zeroY), barW, Math.abs(y - zeroY), 3);
    ctx.fill();

    if (isBest) {
      // Below a deep negative bar there is no room left: the label lands on
      // top of the lag number under the axis. Put it inside the bar instead,
      // in ink dark enough to read against the amber.
      const under = y + 14;
      const inside = r < 0 && under > h - padB - 4;
      ctx.fillStyle = inside ? "#141922" : PRICE;
      ctx.font = FONT;
      ctx.fillText(r >= 0 ? `+${r.toFixed(2)}` : r.toFixed(2),
        cx, r >= 0 ? y - 12 : inside ? y - 11 : under);
    }
    ctx.font = FONT_SM;
    ctx.fillStyle = isBest ? INK : MUTED;
    ctx.fillText(String(p.lag), cx, h - padB + 12);
  }

  ctx.fillStyle = MUTED;
  ctx.font = FONT_SM;
  ctx.textAlign = "center";
  ctx.fillText("months between the rain and the price", padL + plotW / 2, h - 4);
}

/**
 * The timeline: monthly rainfall as bars, price as a line, and a playhead.
 * A second marker sits `lag` months ahead of the playhead, which is the whole
 * claim of the project drawn in one place.
 */
export function drawTimeline(canvas, months, scale, index, lag, win) {
  const { ctx, w, h } = surface(canvas);
  if (!months || !months.length) return;

  const padL = 6, padR = 6, padT = 10, padB = 18;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const n = months.length;
  const stepX = plotW / n;
  const rainMax = scale.rain_max || 1;
  const pMin = scale.price_min, pMax = scale.price_max;
  const hasPrice = pMin != null && pMax != null && pMax > pMin;

  const xOf = (i) => padL + i * stepX;
  const rainH = plotH * 0.62;
  const rainBase = padT + rainH;

  ctx.fillStyle = "rgba(79,195,247,0.42)";
  const bw = Math.max(0.6, stepX * 0.82);
  for (let i = 0; i < n; i++) {
    const r = months[i].rain;
    if (r == null) continue;
    const bh = (r / rainMax) * rainH;
    ctx.fillRect(xOf(i), rainBase - bh, bw, bh);
  }

  // Rainfall runs for sixty-two years; prices for about ten of them. Dimming
  // the rest shows both facts at once - the length of the record, and how
  // little of it the correlation is actually standing on.
  if (win && (win.lo > 0 || win.hi < n - 1)) {
    ctx.fillStyle = "rgba(5,7,12,0.5)";
    ctx.fillRect(padL, padT, xOf(win.lo) - padL, plotH);
    ctx.fillRect(xOf(win.hi + 1), padT, w - padR - xOf(win.hi + 1), plotH);
  }

  if (hasPrice) {
    const priceTop = padT + plotH * 0.34;
    const priceH = plotH - (priceTop - padT);
    const yOf = (p) => priceTop + priceH - ((p - pMin) / (pMax - pMin)) * priceH;
    ctx.strokeStyle = PRICE;
    ctx.lineWidth = 1.9;
    ctx.lineJoin = "round";
    ctx.beginPath();
    let drawing = false;
    for (let i = 0; i < n; i++) {
      const p = months[i].price;
      if (p == null) { drawing = false; continue; }
      const x = xOf(i) + bw / 2, y = yOf(p);
      if (!drawing) { ctx.moveTo(x, y); drawing = true; } else ctx.lineTo(x, y);
    }
    ctx.stroke();
  }

  // the pair: where we are, and where the price is said to answer
  const ahead = Math.min(n - 1, index + lag);
  if (ahead !== index) {
    ctx.fillStyle = "rgba(255,183,77,0.13)";
    ctx.fillRect(xOf(index), padT, xOf(ahead) - xOf(index), plotH);
  }
  for (const [i, colour, width] of [[index, RAIN, 2], [ahead, PRICE, 1.5]]) {
    ctx.strokeStyle = colour;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(xOf(i) + bw / 2, padT);
    ctx.lineTo(xOf(i) + bw / 2, padT + plotH);
    ctx.stroke();
  }

  ctx.font = FONT_SM;
  ctx.fillStyle = MUTED;
  ctx.textBaseline = "alphabetic";
  ctx.textAlign = "left";
  ctx.fillText(months[0].month.slice(0, 4), padL, h - 5);
  ctx.textAlign = "right";
  ctx.fillText(months[n - 1].month.slice(0, 4), w - padR, h - 5);
}
