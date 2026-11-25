/* Data-driven monsoon background.
 *
 * This is not a decorative loop. Every frame is driven by one real month of
 * ERA5 rainfall at one real market coordinate, so when the timeline moves from
 * January to June in Ernakulam the sky genuinely goes from 16 mm to 520 mm of
 * rain and the glass genuinely floods. That is the whole point of it.
 *
 * Three renderers, chosen by what the browser can actually do:
 *   webgl2  - full shader: sky, cloud field, falling rain, drops on glass
 *   canvas  - 2D particle rain over a gradient, same intensity signal
 *   static  - a painted gradient, no animation at all
 *
 * The drop-on-glass technique - grid cells, a sliding head, a bead trail, and
 * refraction by offsetting the background lookup - follows the approach made
 * well known by BigWings' "Heartfelt" on Shadertoy. The implementation below
 * is written from scratch so the project stays MIT.
 */

const VERT = `#version 300 es
in vec2 aPos;
void main() { gl_Position = vec4(aPos, 0.0, 1.0); }`;

const FRAG = `#version 300 es
precision highp float;

uniform vec2  uRes;
uniform float uTime;
uniform float uWet;      // 0..1, this month's rainfall against the local record
uniform float uHeat;     // 0..1, this month's mean daily high
uniform float uFlash;    // lightning, decays in JS
uniform int   uLayers;   // glass detail, dropped on slow hardware
out vec4 fragColor;

float hash21(vec2 p) {
    p = fract(p * vec2(123.34, 456.21));
    p += dot(p, p + 45.32);
    return fract(p.x * p.y);
}

float hash11(float n) { return fract(sin(n * 78.233) * 43758.5453); }

float vnoise(vec2 p) {
    vec2 i = floor(p), f = fract(p);
    f = f * f * (3.0 - 2.0 * f);
    float a = hash21(i), b = hash21(i + vec2(1, 0));
    float c = hash21(i + vec2(0, 1)), d = hash21(i + vec2(1, 1));
    return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float fbm(vec2 p, int octaves) {
    float v = 0.0, amp = 0.5;
    for (int i = 0; i < 6; i++) {
        if (i >= octaves) break;
        v += amp * vnoise(p);
        p *= 2.02;
        amp *= 0.5;
    }
    return v;
}

// Falling rain, seen at distance. One slanted column grid per layer.
float rainLayer(vec2 uv, float cols, float speed, float density, float t) {
    uv.x += uv.y * 0.14;                       // wind
    float colId = floor(uv.x * cols);
    float n     = hash11(colId * 1.37);
    float live  = step(1.0 - density, hash11(colId * 7.11 + 3.3));
    float y     = fract(uv.y * 0.55 - t * speed * (0.7 + n * 0.7) + n);
    float x     = fract(uv.x * cols) - 0.5;
    float body  = smoothstep(0.30, 0.0, abs(x) * 5.0);
    float tail  = smoothstep(0.34, 0.0, y) * smoothstep(0.0, 0.05, y);
    return body * tail * live;
}

// Sky, cloud deck and distant rain. lod trims cloud detail for the blurred
// copy that shows through the water.
vec3 scene(vec2 uv, float lod) {
    float h = clamp(uv.y, 0.0, 1.0);

    // Everything below is drawn in aspect-corrected space. Without this a rain
    // streak is a thread on a phone and a stripe on an ultrawide.
    float asp = uRes.x / max(uRes.y, 1.0);
    vec2 auv = vec2(uv.x * asp, uv.y);

    vec3 dryLow  = vec3(0.66, 0.42, 0.22);
    vec3 dryHigh = vec3(0.16, 0.16, 0.25);
    vec3 wetLow  = vec3(0.24, 0.32, 0.40);
    vec3 wetHigh = vec3(0.05, 0.08, 0.14);

    vec3 low  = mix(dryLow,  wetLow,  uWet);
    vec3 high = mix(dryHigh, wetHigh, uWet);

    // The bright band sits at HZ rather than at the bottom edge. Put it at the
    // bottom and the page's own footer scrim covers the only warm thing in the
    // frame; at a third of the way up it reads as a horizon and stays visible.
    const float HZ = 0.34;
    float t = h < HZ ? (HZ - h) / HZ * 0.62 : (h - HZ) / (1.0 - HZ);
    vec3 col = mix(low, high, pow(clamp(t, 0.0, 1.0), 0.72));

    // heat haze banked along that horizon on the dry months
    float band = pow(max(0.0, 1.0 - abs(h - HZ) / 0.46), 2.4);
    col += vec3(0.38, 0.18, 0.05) * uHeat * (1.0 - uWet) * band;

    int oct = lod > 0.5 ? 2 : 4;
    vec2 cp = auv * vec2(2.4, 3.4);
    float drift = uTime * (0.012 + uWet * 0.030);

    float deck = fbm(cp + vec2(drift, 0.0), oct);
    deck = pow(deck, mix(1.70, 1.05, uWet));
    float lowDeck = fbm(cp * 1.9 + vec2(drift * 2.1, uTime * 0.006), oct);

    // bellies lit from below in the dry months, flat and heavy in the monsoon
    vec3 cloudCol = mix(vec3(0.62, 0.50, 0.42), vec3(0.28, 0.34, 0.42), uWet);
    float cover = smoothstep(0.18, 0.80, deck) * (0.46 + uWet * 0.54);
    cover *= smoothstep(HZ - 0.20, HZ + 0.30, h);   // clouds live above the horizon
    col = mix(col, cloudCol, cover);
    col = mix(col, cloudCol * 0.55, smoothstep(0.35, 0.95, lowDeck) * uWet * 0.55);

    // lightning: a flash plus a lit rim on the nearest cloud mass
    col += vec3(0.60, 0.68, 0.85) * uFlash * (0.10 + cover * 0.42);

    if (uWet > 0.02) {
        float r = 0.0;
        r += rainLayer(auv, 34.0, 1.30, 0.60, uTime) * 0.95;
        r += rainLayer(auv, 58.0, 2.10, 0.50, uTime + 11.0) * 0.62;
        r += rainLayer(auv, 94.0, 3.20, 0.40, uTime + 23.0) * 0.40;
        col += vec3(0.66, 0.78, 0.92) * r * uWet * 0.80;
    }

    // vignette, so foreground text stays readable
    vec2 v = uv - 0.5;
    col *= 1.0 - dot(v, v) * 0.55;
    return col;
}

// One grid of water on the pane. Returns xy = refraction offset, z = coverage.
vec3 glass(vec2 uv, float cells, float speed, float amount, float seed) {
    vec2 aspect = vec2(uRes.x / max(uRes.y, 1.0), 1.0);
    vec2 p  = uv * cells;
    vec2 id = floor(p) + seed;
    vec2 gv = fract(p) - 0.5;

    float n     = hash21(id);
    float live  = step(1.0 - amount, hash21(id * 1.31 + 9.7));
    if (live < 0.5) return vec3(0.0);

    // hang, then run: the drop sits until its own phase tips it loose
    float phase = fract(uTime * speed * (0.45 + n * 0.75) + n);
    float run   = smoothstep(0.08, 0.62, phase);
    run *= run;

    float cx = (n - 0.5) * 0.52 + sin(phase * 11.0 + n * 31.0) * 0.035 * run;
    float cy = 0.42 - run * 1.05;
    float rad = (0.09 + n * 0.11) * (1.0 - run * 0.30);

    vec2 d    = (gv - vec2(cx, cy)) * aspect;
    float head = smoothstep(rad, rad * 0.45, length(d));

    // beads left on the path, only above the head and only once it is moving
    vec2 td   = (gv - vec2(cx, cy)) * aspect;
    float along = clamp(td.y / 1.1, 0.0, 1.0);
    td.y = fract(td.y * 8.0) / 8.0 - 0.0625;
    float trail = smoothstep(rad * 0.40, 0.0, length(td * vec2(1.0, 1.7)))
                * smoothstep(0.0, 0.08, along) * (1.0 - along) * run;

    float mask = clamp(head + trail * 0.65, 0.0, 1.0);
    return vec3((head * d + trail * td) * 1.45, mask);
}

void main() {
    vec2 uv  = gl_FragCoord.xy / uRes;
    vec2 suv = uv;

    vec3 water = vec3(0.0);
    // Fraction of grid cells holding a drop. The floor is deliberately almost
    // nothing: a month with 1 mm of rain in it should not have water running
    // down the pane, or the background stops being the reading.
    float amount = 0.03 + uWet * 0.67;
    if (uLayers >= 1) water += glass(suv * vec2(1.9, 1.35), 4.0, 0.20, amount, 0.0);
    if (uLayers >= 2) water += glass(suv * vec2(3.2, 2.30) + 7.3, 5.0, 0.31, amount * 0.85, 4.0);
    if (uLayers >= 3) water += glass(suv * vec2(5.1, 3.70) + 2.1, 6.0, 0.45, amount * 0.70, 9.0);

    float cover = clamp(water.z, 0.0, 1.0);
    vec2 refr = water.xy * 0.165;

    // Mist builds with the rain; the running drops wipe it clear again. The
    // blurred copy is a second full evaluation of the scene, so in a dry month
    // - where mist is zero across the entire frame - it is skipped outright.
    float mist = uWet * 0.55 * (1.0 - cover);
    vec3 col = scene(uv - refr, 0.0);
    if (mist > 0.02) col = mix(col, scene(uv - refr, 1.0), mist * 0.85);

    // light catching the curve of each drop
    vec3 nrm = normalize(vec3(water.xy * 6.0, 0.55));
    float spec = pow(max(dot(nrm, normalize(vec3(-0.45, 0.75, 0.50))), 0.0), 18.0);
    col += vec3(0.80, 0.88, 1.0) * spec * cover * (0.70 + uFlash * 1.4);
    col += vec3(0.16, 0.21, 0.28) * cover * (0.35 + uWet * 0.45);

    // grain, so the gradients do not band on cheap panels
    col += (hash21(gl_FragCoord.xy + fract(uTime)) - 0.5) * 0.015;

    fragColor = vec4(max(col, 0.0), 1.0);
}`;

const REDUCED = typeof matchMedia === "function"
  && matchMedia("(prefers-reduced-motion: reduce)").matches;

/** Eased follow, so scrubbing months does not snap the sky. */
class Smooth {
  constructor(v, rate = 2.4) { this.v = v; this.target = v; this.rate = rate; }
  step(dt) { this.v += (this.target - this.v) * Math.min(1, dt * this.rate); return this.v; }
}

export class MonsoonBackground {
  /* onmode arrives through the constructor rather than as a property you set
     afterwards: _init() picks the renderer synchronously, so anything assigned
     on the line after `new` is already too late to hear about it. */
  constructor(canvas, { onmode = null } = {}) {
    this.canvas = canvas;
    this.onmode = onmode;
    this.wet = new Smooth(0);
    this.heat = new Smooth(0.5);
    this.flash = 0;
    this.nextFlash = 6;
    this.layers = 3;
    this.running = false;
    this.lastT = 0;
    this.elapsed = 0;
    this.frames = 0;
    this.sampleStart = 0;
    this.mode = "static";
    this.capOverride = null;

    this._resize = this._debounce(() => this.resize(), 150);
    this._visibility = () => (document.hidden ? this.pause() : this.start());
    this._lost = (e) => { e.preventDefault(); this.running = false; };
    this._restored = () => { if (this._initGL()) this.start(); };

    this._init();
  }

  _init() {
    if (REDUCED) { this.mode = "static"; this._paint(); this._announce(); return; }
    if (this._initGL()) this.mode = "webgl2";
    else if (this._init2D()) this.mode = "canvas";
    else { this.mode = "static"; this._paint(); }
    this._announce();

    addEventListener("resize", this._resize, { passive: true });
    document.addEventListener("visibilitychange", this._visibility);
    if (this.mode !== "static") {
      this.canvas.addEventListener("webglcontextlost", this._lost, false);
      this.canvas.addEventListener("webglcontextrestored", this._restored, false);
      this.resize();
      this.start();
    }
  }

  _announce() { if (typeof this.onmode === "function") this.onmode(this.mode); }

  _debounce(fn, ms) {
    let t = 0;
    return () => { clearTimeout(t); t = setTimeout(fn, ms); };
  }

  // --- WebGL2 ---------------------------------------------------------------

  _initGL() {
    const gl = this.canvas.getContext("webgl2", {
      alpha: false, antialias: false, depth: false, stencil: false,
      powerPreference: "low-power", preserveDrawingBuffer: false,
    });
    if (!gl) return false;

    const compile = (type, src) => {
      const s = gl.createShader(type);
      gl.shaderSource(s, src);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) {
        console.warn("shader:", gl.getShaderInfoLog(s));
        gl.deleteShader(s);
        return null;
      }
      return s;
    };
    // A canvas that already holds a GL context cannot hand out a 2D one, so a
    // failure here has to release the context or the fallback has nothing to
    // draw into.
    const giveUp = () => {
      this.gl = null;
      const ext = gl.getExtension("WEBGL_lose_context");
      if (ext) ext.loseContext();
      return false;
    };

    const vs = compile(gl.VERTEX_SHADER, VERT);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG);
    if (!vs || !fs) return giveUp();

    const prog = gl.createProgram();
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    if (!gl.getProgramParameter(prog, gl.LINK_STATUS)) {
      console.warn("link:", gl.getProgramInfoLog(prog));
      return giveUp();
    }
    gl.useProgram(prog);

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    const loc = gl.getAttribLocation(prog, "aPos");
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

    this.gl = gl;
    this.u = {};
    for (const n of ["uRes", "uTime", "uWet", "uHeat", "uFlash", "uLayers"]) {
      this.u[n] = gl.getUniformLocation(prog, n);
    }
    return true;
  }

  // --- Canvas 2D fallback ---------------------------------------------------

  _init2D() {
    const ctx = this.canvas.getContext("2d");
    if (!ctx) return false;
    this.ctx = ctx;
    this.drops = [];
    return true;
  }

  _seedDrops(n) {
    const { width: w, height: h } = this.canvas;
    while (this.drops.length < n) {
      this.drops.push({
        x: Math.random() * w, y: Math.random() * h,
        len: 8 + Math.random() * 26, spd: 320 + Math.random() * 680,
        a: 0.14 + Math.random() * 0.4,
      });
    }
    this.drops.length = n;
  }

  _draw2D(dt) {
    const ctx = this.ctx;
    const { width: w, height: h } = this.canvas;
    const wet = this.wet.v;

    const sky = ctx.createLinearGradient(0, 0, 0, h);
    sky.addColorStop(0, wet > 0.5 ? "#04070d" : "#10131f");
    sky.addColorStop(1, wet > 0.5 ? "#17202b" : "#3a2a1c");
    ctx.fillStyle = sky;
    ctx.fillRect(0, 0, w, h);

    if (this.flash > 0.01) {
      ctx.fillStyle = `rgba(150,170,210,${this.flash * 0.35})`;
      ctx.fillRect(0, 0, w, h);
    }

    this._seedDrops(Math.round(wet * 420));
    ctx.strokeStyle = `rgba(170,200,230,0.55)`;
    ctx.lineWidth = Math.max(1, this.dpr * 0.8);
    ctx.beginPath();
    for (const d of this.drops) {
      d.y += d.spd * dt;
      d.x += d.spd * dt * 0.14;
      if (d.y > h) { d.y = -d.len; d.x = Math.random() * w; }
      ctx.globalAlpha = d.a * wet;
      ctx.moveTo(d.x, d.y);
      ctx.lineTo(d.x - d.len * 0.14, d.y - d.len);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }

  /** Last resort: one painted frame, no loop. */
  _paint() {
    const ctx = this.canvas.getContext("2d");
    if (!ctx) return;
    this.resize();
    const g = ctx.createLinearGradient(0, 0, 0, this.canvas.height);
    g.addColorStop(0, "#04070d");
    g.addColorStop(1, "#1b2430");
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, this.canvas.width, this.canvas.height);
  }

  // --- public ---------------------------------------------------------------

  /** Point the sky at one month. rain and rainMax are millimetres. */
  setWeather({ rain, rainMax, tmax }) {
    const max = rainMax > 0 ? rainMax : 1;
    // sqrt, because rainfall is wildly skewed: a linear map leaves ten months
    // of the year looking identically dry.
    const w = rain == null ? 0 : Math.sqrt(Math.min(rain, max) / max);
    this.wet.target = Math.min(1, w * 1.08);
    this.heat.target = tmax == null ? 0.5
      : Math.max(0, Math.min(1, (tmax - 24) / 14));
    if (this.mode === "static") this._paint();
  }

  resize() {
    // capOverride is set by the frame loop when the machine cannot keep up.
    // Without it, recomputing dpr here would silently undo the downgrade.
    const cap = this.capOverride ?? (this.mode === "webgl2" ? 2 : 1.5);
    this.dpr = Math.min(devicePixelRatio || 1, cap);
    const w = Math.max(1, Math.round(innerWidth * this.dpr));
    const h = Math.max(1, Math.round(innerHeight * this.dpr));
    if (this.canvas.width === w && this.canvas.height === h) return;
    this.canvas.width = w;
    this.canvas.height = h;
    if (this.gl) this.gl.viewport(0, 0, w, h);
    if (this.mode === "static") this._paint();
  }

  start() {
    if (this.running || this.mode === "static" || document.hidden) return;
    this.running = true;
    this.lastT = performance.now();
    this.sampleStart = this.lastT;
    this.frames = 0;
    this.raf = requestAnimationFrame(this._frame);
  }

  pause() {
    this.running = false;
    if (this.raf) cancelAnimationFrame(this.raf);
  }

  destroy() {
    this.pause();
    removeEventListener("resize", this._resize);
    document.removeEventListener("visibilitychange", this._visibility);
    this.canvas.removeEventListener("webglcontextlost", this._lost);
    this.canvas.removeEventListener("webglcontextrestored", this._restored);
  }

  _frame = (now) => {
    if (!this.running) return;
    const dt = Math.min((now - this.lastT) / 1000, 0.05);   // clamp tab stalls
    this.lastT = now;
    this.elapsed += dt;

    this.wet.step(dt);
    this.heat.step(dt);

    // storms only in the wet months, and never while the tab is idle
    this.flash = Math.max(0, this.flash - dt * 3.4);
    this.nextFlash -= dt * (0.2 + this.wet.v * 1.6);
    if (this.nextFlash <= 0 && this.wet.v > 0.55) {
      this.flash = 0.55 + Math.random() * 0.45;
      this.nextFlash = 3 + Math.random() * 11;
    } else if (this.nextFlash <= 0) {
      this.nextFlash = 6;
    }

    if (this.gl) {
      const gl = this.gl;
      gl.uniform2f(this.u.uRes, this.canvas.width, this.canvas.height);
      gl.uniform1f(this.u.uTime, this.elapsed);
      gl.uniform1f(this.u.uWet, this.wet.v);
      gl.uniform1f(this.u.uHeat, this.heat.v);
      gl.uniform1f(this.u.uFlash, this.flash);
      gl.uniform1i(this.u.uLayers, this.layers);
      gl.drawArrays(gl.TRIANGLES, 0, 3);
    } else if (this.ctx) {
      this._draw2D(dt);
    }

    // Measure the first two seconds and shed detail if the machine is slow,
    // rather than shipping a background that janks the whole page.
    this.frames++;
    const span = now - this.sampleStart;
    if (span > 2000) {
      const fps = (this.frames * 1000) / span;
      if (fps < 45 && this.layers > 1) this.layers--;
      else if (fps < 24 && !this.capOverride) { this.capOverride = 1; this.resize(); }
      this.frames = 0;
      this.sampleStart = now;
    }

    this.raf = requestAnimationFrame(this._frame);
  };
}
