/* 3D-Ansicht der Druckbahnen (Tool „3D-Drucker“) – WebGL 2, ohne Bibliothek.
   Daten: <base>.json (Metadaten) und <base>.bin (Bahnen, Format in app/tools/drucker/gcode.py).
   Gedruckte Schichten in Filamentfarbe (Wände kräftig, Füllung blass), die aktuelle Schicht in --accent,
   was noch kommt als zarte Hülle (nur Außenwände). Ziehen dreht, zwei Finger bzw. Strg/⌘ + Mausrad zoomen,
   Doppeltippen setzt die Ansicht zurück.
   Live (setLive): die aktuelle Schicht wächst als dicke Stränge mit der geschätzten Düsenposition mit. Frisch Gedrucktes
   glüht weiß, wird neon-pink und graut mit Verlauf in die Filamentfarbe aus (FADE); die Düse ist ein leuchtender Punkt.
   Die Schätzung kommt alle paar Sekunden vom Server ({g, k, hi}: Fahrplan-Zeit, Tempo, Obergrenze) und wird hier weich
   weitergerechnet – kleine Korrekturen bremsen, statt zurückzuspringen.
   Übersprungene Objekte (setSkips: label id → Fahrplan-Zeit, ab der es fehlt): bis dahin gedruckt wie alles andere, danach nur
   die Außenwand durchscheinend in --err. Die Stücke, die der Drucker deshalb auslässt, überspringt auch die Düse ({skip} vom Server). */
(() => {
  "use strict";
  const VS = `#version 300 es
in vec2 a_xy; in float a_z; in float a_layer; in float a_code; in float a_t; in float a_skip;
uniform mat4 u_mvp; uniform float u_cur; uniform int u_pass; uniform float u_t;
uniform vec3 u_tool[16]; uniform float u_shade[8]; uniform vec3 u_bg; uniform vec3 u_now; uniform vec4 u_ghost;
out vec4 v_col; out highp float v_t; flat out float v_split; flat out highp float v_skip; flat out float v_wall; flat out float v_vis;
void main() {
  int code = int(a_code + 0.5);
  int tool = code / 8;
  int kind = code - tool * 8;
  v_t = a_t;
  v_split = 0.0;
  v_skip = a_skip;                                     // ab dieser Fahrplan-Zeit übersprungen (1e9: nie)
  v_wall = kind == 0 ? 1.0 : 0.0;
  v_vis = 1.0;
  // Live: aktuelle Schicht in beiden Durchgängen – das Fragment entscheidet nach Fahrplan-Zeit, ob schon gedruckt
  if (u_t >= 0.0 && abs(a_layer - u_cur) < 0.5) {
    v_split = 1.0;
    gl_Position = u_mvp * vec4(a_xy * 0.01, a_z, 1.0);
    v_col = u_pass == 0 ? vec4(u_now, 1.0) : vec4(u_now, 0.3);
    return;
  }
  bool future = a_layer > u_cur + 0.5;
  // Durchgang 0: Gedrucktes, aktuelle Schicht, Platte. Durchgang 1: was noch kommt – nur die Außenwände als zarte Hülle.
  if ((u_pass == 1) != future || (future && kind != 0)) {
    // Außenwand eines übersprungenen Objekts: Durchgang 1 zeichnet sie trotzdem, das Fragment nimmt nur den fehlenden Teil
    if (a_skip > 1e8 || u_pass != 1 || kind != 0) { gl_Position = vec4(0.0, 0.0, 2.0, 1.0); v_col = vec4(0.0); return; }
    v_vis = 0.0;
  }
  gl_Position = u_mvp * vec4(a_xy * 0.01, a_z, 1.0);
  if (future) v_col = u_ghost;
  else if (a_layer > u_cur - 0.5) v_col = vec4(u_now, 1.0);
  else v_col = vec4(mix(u_bg, u_tool[tool], u_shade[kind]), 1.0);
}`;
  const FS = `#version 300 es
precision highp float; precision highp int;
in vec4 v_col; in highp float v_t; flat in float v_split; flat in highp float v_skip; flat in float v_wall; flat in float v_vis;
uniform int u_pass; uniform float u_t; uniform vec4 u_skipcol;
out vec4 o;
void main() {
  if (v_t >= v_skip) {                                 // übersprungen: nur die Außenwand, durchscheinend
    if (u_pass == 0 || v_wall < 0.5) discard;
    o = u_skipcol;
    return;
  }
  if (v_vis < 0.5) discard;
  if (v_split > 0.5 && (u_pass == 0) != (v_t <= u_t)) discard;
  o = v_col;
}`;
  // Live: die aktuelle Schicht als Stränge (Linien sind in WebGL nur 1 px breit). Je Strecke j → j+1 eine Instanz aus
  // zwei Dreiecken, quer zur Strecke auf dem Bildschirm verbreitert: so breit wie die Bahn (0,45 mm), mindestens u_minpx;
  // frisch Gedrucktes zusätzlich mit Leuchtsaum (u_glowpx), der in u_glow Sekunden abklingt. Erst alle Säume (u_part 0),
  // dann alle Kerne (u_part 1) – sonst übermalt der Saum der nächsten Bahn den Kern der vorigen.
  const RVS = `#version 300 es
in vec2 r_xy0; in vec2 r_xy1; in float r_z; in float r_t0; in float r_t1; in float r_first1; in float r_layer; in float r_code;
in float r_skip;
uniform mat4 u_mvp; uniform vec2 u_vp; uniform float u_p11; uniform float u_cur; uniform float u_t;
uniform float u_w; uniform float u_minpx; uniform float u_glowpx; uniform float u_glow; uniform float u_part;
uniform vec3 u_tool[16]; uniform float u_shade[8]; uniform vec3 u_bg;
out highp float v_t; out float v_e; out float v_core; flat out float v_prev; flat out vec3 v_mat; flat out highp float v_skip;
const vec2 C[6] = vec2[6](vec2(0, -1), vec2(1, -1), vec2(1, 1), vec2(0, -1), vec2(1, 1), vec2(0, 1));
void main() {
  float heat0 = clamp(1.0 - (u_t - r_t0) / u_glow, 0.0, 1.0), heat1 = clamp(1.0 - (u_t - r_t1) / u_glow, 0.0, 1.0);
  // dazwischen fährt die Düse ohne Filament; Saum nur, solange die Strecke noch glüht; übersprungen: gar nicht
  if (r_first1 > 0.5 || r_t0 >= r_skip || (u_part < 0.5 && max(heat0, heat1) <= 0.0)) { gl_Position = vec4(0.0, 0.0, 2.0, 1.0); return; }
  v_skip = r_skip;
  vec2 c = C[gl_VertexID];
  vec4 p0 = u_mvp * vec4(r_xy0 * 0.01, r_z, 1.0), p1 = u_mvp * vec4(r_xy1 * 0.01, r_z, 1.0);
  vec4 p = c.x > 0.5 ? p1 : p0;
  float t = c.x > 0.5 ? r_t1 : r_t0;
  vec2 h = 0.5 * u_vp;                                 // NDC → Pixel
  vec2 d = p1.xy / p1.w * h - p0.xy / p0.w * h;
  d = length(d) > 1e-4 ? normalize(d) : vec2(1.0, 0.0);
  float core = max(u_minpx, u_w * h.y * u_p11 / p.w);
  float half_ = 0.5 * core + (u_part < 0.5 ? u_glowpx * (c.x > 0.5 ? heat1 : heat0) : 0.0);
  vec2 off = vec2(-d.y, d.x) * c.y * half_ + d * (c.x > 0.5 ? 0.5 : -0.5) * core;   // Enden um eine halbe Breite verlängert
  gl_Position = p + vec4(off / h * p.w, 0.0, 0.0);
  v_t = t;
  v_e = c.y;
  v_core = 0.5 * core / half_;
  v_prev = r_layer < u_cur - 0.5 ? 1.0 : 0.0;
  int code = int(r_code + 0.5), tool = code / 8;
  v_mat = mix(u_bg, u_tool[tool], u_shade[code - tool * 8]);   // wie die fertigen Schichten
}`;
  const RFS = `#version 300 es
precision highp float;
in highp float v_t; in float v_e; in float v_core; flat in float v_prev; flat in vec3 v_mat; flat in highp float v_skip;
uniform float u_t; uniform vec3 u_pink; uniform float u_fade; uniform float u_hot; uniform float u_glow; uniform float u_part;
out vec4 o;
void main() {
  if (v_t >= v_skip) discard;                          // Rest einer Strecke, ab der das Objekt übersprungen ist
  float age = u_t - v_t;
  if (age < 0.0) discard;                              // noch nicht gedruckt (auch das Stück vor der Düse)
  float f = smoothstep(0.0, 1.0, clamp(age / u_fade, 0.0, 1.0));
  if (v_prev > 0.5 && f >= 1.0) discard;               // Schicht darunter: nur das Nachglühen
  float a = abs(v_e);
  if (u_part > 0.5) {
    float r = a / max(v_core, 1e-3);
    vec3 col = mix(u_pink, v_mat, f);                  // Neon-Pink graut in die Filamentfarbe aus
    float white = clamp(1.0 - age / u_hot, 0.0, 1.0);
    col = mix(col, vec3(1.0), white * (1.0 - r * r) * 0.85);   // weißglühender Kern an der Düse
    col *= 1.0 - 0.3 * r * r;                          // rund wie ein Strang
    o = vec4(col, v_prev > 0.5 ? 1.0 - f : 1.0);
  } else {
    if (a <= v_core) discard;
    float k = 1.0 - (a - v_core) / max(1.0 - v_core, 1e-3);
    float glow = k * k * clamp(1.0 - age / u_glow, 0.0, 1.0) * 0.75;
    if (glow < 0.01) discard;
    o = vec4(u_pink, glow);
  }
}`;
  // Düse als runder Punkt mit Leuchten
  const PVS = `#version 300 es
in vec3 a_p; in float a_s;
uniform mat4 u_mvp; uniform float u_min; uniform float u_max;
out float v_s;
void main() { gl_Position = u_mvp * vec4(a_p, 1.0); gl_PointSize = mix(u_min, u_max, a_s); v_s = a_s; }`;
  const PFS = `#version 300 es
precision mediump float;
in float v_s; uniform vec3 u_pink; uniform int u_mode; out vec4 o;
void main() {
  float d = length(gl_PointCoord - 0.5) * 2.0;
  if (d > 1.0) discard;
  if (u_mode == 1) o = vec4(u_pink, (1.0 - d) * (0.35 + 0.5 * (1.0 - d)));            // Leuchten um die Düse
  else o = vec4(mix(vec3(1.0), u_pink, smoothstep(0.15, 0.75, d)), smoothstep(1.0, 0.8, d));  // Düse
}`;
  const PINK = [1, 16 / 255, 240 / 255];             // Neon-Pink #FF10F0
  const FADE = 8;                                    // s: so lange graut frisch Gedrucktes von Pink in die Filamentfarbe aus
  const HOT = 1.5;                                   // s: weißglühend an der Düse
  const GLOW = 3;                                    // s: Leuchtsaum
  const SMOOTH = 1.2;                                // s: so schnell holt die Anzeige eine neue Schätzung ein
  const SNAP = 8;                                    // s Fahrplan-Zeit: größere Abweichung → springen statt gleiten
  // Helligkeit je Art (KINDS in gcode.py): Außenwand, Innenwand, Füllung, massive Füllung, Stützen, Rand, Turm, Sonstiges
  const SHADE = [1, 0.84, 0.5, 0.72, 0.45, 0.62, 0.55, 0.6];
  const BED_TOOL = 15, BED = 256;
  const NEVER = 1e9;                                 // Fahrplan-Zeit „wird nie übersprungen“

  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  let probe;
  function cssColor(value) {                         // jede CSS-Farbe (auch oklch) → [r, g, b] 0…1
    probe ||= Object.assign(document.createElement("canvas"), {width: 1, height: 1}).getContext("2d", {willReadFrequently: true});
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = "#000";
    probe.fillStyle = value;
    probe.fillRect(0, 0, 1, 1);
    const d = probe.getImageData(0, 0, 1, 1).data;
    return [d[0] / 255, d[1] / 255, d[2] / 255];
  }
  const cssVar = (name) => cssColor(getComputedStyle(document.documentElement).getPropertyValue(name).trim() || "#888");
  const hexColor = (h) => /^#[0-9a-f]{6}/i.test(h || "") ? [1, 3, 5].map(i => parseInt(h.substr(i, 2), 16) / 255) : [0.6, 0.62, 0.65];
  const luma = (c) => 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2];
  const mixc = (a, b, t) => a.map((v, i) => v + (b[i] - v) * t);

  // Spaltenweise 4×4-Matrizen
  function perspective(fovy, aspect, near, far) {
    const f = 1 / Math.tan(fovy / 2), nf = 1 / (near - far);
    return [f / aspect, 0, 0, 0, 0, f, 0, 0, 0, 0, (far + near) * nf, -1, 0, 0, 2 * far * near * nf, 0];
  }
  function lookAt(eye, c, up) {
    const sub = (a, b) => a.map((v, i) => v - b[i]);
    const norm = (a) => { const l = Math.hypot(...a) || 1; return a.map(v => v / l); };
    const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
    const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
    const z = norm(sub(eye, c)), x = norm(cross(up, z)), y = cross(z, x);
    return [x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -dot(x, eye), -dot(y, eye), -dot(z, eye), 1];
  }
  function multiply(a, b) {
    const o = new Array(16);
    for (let i = 0; i < 4; i++) for (let j = 0; j < 4; j++) {
      let s = 0;
      for (let k = 0; k < 4; k++) s += a[k * 4 + j] * b[i * 4 + k];
      o[i * 4 + j] = s;
    }
    return o;
  }

  function parse(buf) {
    const dv = new DataView(buf);
    const magic = String.fromCharCode(dv.getUint8(0), dv.getUint8(1), dv.getUint8(2), dv.getUint8(3));
    if (!["PRV1", "PRV2", "PRV3"].includes(magic)) throw new Error("Unbekanntes Format");
    const L = dv.getUint32(4, true), P = dv.getUint32(8, true), N = dv.getUint32(12, true);
    let off = 16;
    const take = (Type, n) => { const a = new Type(buf, off, n); off += a.byteLength; off += (4 - off % 4) % 4; return a; };
    const d = {L, P, N, z: take(Float32Array, L), starts: take(Uint32Array, P), xy: take(Int16Array, 2 * N),
               lens: take(Uint16Array, P), layers: take(Uint16Array, P), codes: take(Uint8Array, P)};
    d.objs = magic === "PRV3" ? take(Uint16Array, P) : null;   // Objekt je Linienzug (älter: keins → nichts übersprungen)
    d.t = magic !== "PRV1" ? take(Float32Array, N) : null;     // Fahrplan je Punkt (PRV1: keiner → ohne Düse)
    return d;
  }

  class PrintView {
    constructor(canvas) {
      this.canvas = canvas;
      this.gl = canvas.getContext("webgl2", {antialias: true, alpha: false, preserveDrawingBuffer: false});
      this.ok = !!this.gl;
      this.cur = -1;
      this.layers = 0;
      this.key = null;
      this.follow = true;                            // Live-Anzeige nur, wenn die Seite der aktuellen Schicht folgt
      this.est = null;                               // letzte Schätzung vom Server
      this.g = -1;                                   // angezeigte Fahrplan-Zeit (−1 = kein Live)
      this.onLayer = null;
      this.view = {theta: 0.55, phi: 0.5, dist: 300, target: [128, 128, 10], radius: 100};
      if (!this.ok) return;
      this._program();
      this._colors();
      this._controls();
      new ResizeObserver(() => this.draw()).observe(canvas);
      this.visible = true;                           // aus dem Bild gescrollt → keine Animation
      new IntersectionObserver(([e]) => { this.visible = e.isIntersecting; this._animate(); }).observe(canvas);
      document.addEventListener("visibilitychange", () => this._animate());
      new MutationObserver(() => { this._colors(); this.draw(); })
        .observe(document.documentElement, {attributes: true, attributeFilter: ["data-mode", "class"]});
    }

    _program() {
      const gl = this.gl;
      const sh = (type, src) => {
        const s = gl.createShader(type);
        gl.shaderSource(s, src);
        gl.compileShader(s);
        if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
        return s;
      };
      const p = gl.createProgram();
      gl.attachShader(p, sh(gl.VERTEX_SHADER, VS));
      gl.attachShader(p, sh(gl.FRAGMENT_SHADER, FS));
      gl.linkProgram(p);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
      this.prog = p;
      this.u = {};
      for (const n of ["u_mvp", "u_cur", "u_pass", "u_tool", "u_shade", "u_bg", "u_now", "u_ghost", "u_t", "u_skipcol"]) {
        this.u[n] = gl.getUniformLocation(p, n);
      }
      this.a = {};
      for (const n of ["a_xy", "a_z", "a_layer", "a_code", "a_t", "a_skip"]) this.a[n] = gl.getAttribLocation(p, n);
      this.vao = gl.createVertexArray();

      const r = gl.createProgram();
      gl.attachShader(r, sh(gl.VERTEX_SHADER, RVS));
      gl.attachShader(r, sh(gl.FRAGMENT_SHADER, RFS));
      gl.linkProgram(r);
      if (!gl.getProgramParameter(r, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(r));
      this.rprog = r;
      this.ru = {};
      for (const n of ["u_mvp", "u_vp", "u_p11", "u_cur", "u_t", "u_w", "u_minpx", "u_glowpx", "u_glow", "u_part", "u_pink", "u_fade", "u_hot", "u_tool", "u_shade", "u_bg"]) {
        this.ru[n] = gl.getUniformLocation(r, n);
      }
      this.ra = {};
      for (const n of ["r_xy0", "r_xy1", "r_z", "r_t0", "r_t1", "r_first1", "r_layer", "r_code", "r_skip"]) this.ra[n] = gl.getAttribLocation(r, n);
      this.rvao = gl.createVertexArray();

      const q = gl.createProgram();
      gl.attachShader(q, sh(gl.VERTEX_SHADER, PVS));
      gl.attachShader(q, sh(gl.FRAGMENT_SHADER, PFS));
      gl.linkProgram(q);
      if (!gl.getProgramParameter(q, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(q));
      this.pprog = q;
      this.pu = {};
      for (const n of ["u_mvp", "u_min", "u_max", "u_pink", "u_mode"]) this.pu[n] = gl.getUniformLocation(q, n);
      this.pvao = gl.createVertexArray();
      gl.bindVertexArray(this.pvao);
      this.pbuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, this.pbuf);
      const pa = gl.getAttribLocation(q, "a_p"), ps = gl.getAttribLocation(q, "a_s");
      gl.enableVertexAttribArray(pa);
      gl.vertexAttribPointer(pa, 3, gl.FLOAT, false, 16, 0);
      gl.enableVertexAttribArray(ps);
      gl.vertexAttribPointer(ps, 1, gl.FLOAT, false, 16, 12);
      gl.bindVertexArray(null);
      this.maxPoint = gl.getParameter(gl.ALIASED_POINT_SIZE_RANGE)[1] || 32;
    }

    _colors() {
      const dark = document.documentElement.dataset.mode === "dark";
      this.bg = cssVar("--surface");
      this.bed = mixc(this.bg, cssVar("--line-2"), dark ? 1 : 0.9);
      this.now = cssVar("--accent");
      const faint = cssVar("--faint");
      this.ghost = [...faint, dark ? 0.1 : 0.13];
      this.skipCol = [...cssVar("--err"), dark ? 0.22 : 0.2];      // wie die Hülle „kommt noch“, nur in Rot
      this.dark = dark;
      this._toolColors();
    }

    _toolColors() {
      // Filamentfarben so anheben/absenken, dass Schwarz im Dunkeln und Weiß im Hellen sichtbar bleibt
      const cols = new Float32Array(48).fill(0.6);
      for (const t of (this.meta?.tools || [])) {
        let c = hexColor(t.color);
        const y = luma(c);
        if (this.dark && y < 0.38) c = mixc(c, [1, 1, 1], (0.38 - y) / (1 - y));
        if (!this.dark && y > 0.72) c = mixc(c, [0, 0, 0], (y - 0.72) / y);
        cols.set(c, t.t * 3);
      }
      cols.set(this.bed, BED_TOOL * 3);
      this.toolCols = cols;
    }

    _controls() {
      const c = this.canvas, pts = new Map();
      c.addEventListener("pointerdown", (e) => { c.setPointerCapture(e.pointerId); pts.set(e.pointerId, [e.clientX, e.clientY]); });
      c.addEventListener("pointermove", (e) => {
        const prev = pts.get(e.pointerId);
        if (!prev) return;
        const now = [e.clientX, e.clientY];
        if (pts.size === 1) {
          this.view.theta -= (now[0] - prev[0]) * 0.008;
          this.view.phi = clamp(this.view.phi + (now[1] - prev[1]) * 0.008, -0.15, 1.52);
        } else if (pts.size === 2) {
          const other = [...pts.entries()].find(([id]) => id !== e.pointerId)[1];
          const before = Math.hypot(prev[0] - other[0], prev[1] - other[1]), after = Math.hypot(now[0] - other[0], now[1] - other[1]);
          if (before > 0 && after > 0) this._zoom(before / after);
        }
        pts.set(e.pointerId, now);
        this.draw();
      });
      const up = (e) => pts.delete(e.pointerId);
      c.addEventListener("pointerup", up);
      c.addEventListener("pointercancel", up);
      // Mausrad scrollt die Seite; zoomen mit Strg/⌘ + Rad oder Trackpad-Pinch (kommt als Rad mit ctrlKey)
      c.addEventListener("wheel", (e) => {
        if (!e.ctrlKey && !e.metaKey) return;
        e.preventDefault();
        this._zoom(Math.exp(e.deltaY * (e.deltaMode ? 0.05 : 0.004)));
        this.draw();
      }, {passive: false});
      c.addEventListener("dblclick", () => { this.fit(); this.draw(); });
    }

    _zoom(f) {
      const r = this.view.radius;
      this.view.dist = clamp(this.view.dist * f, r * 0.35, r * 10);
    }

    fit() {
      const b = this.meta?.bbox || [0, 0, 0, BED, BED, 10];
      const v = this.view;
      v.target = [(b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2];
      v.radius = Math.max(5, Math.hypot(b[3] - b[0], b[4] - b[1], b[5] - b[2]) / 2);
      const aspect = Math.max(0.3, (this.canvas.clientWidth || 1) / (this.canvas.clientHeight || 1));
      const half = Math.atan(Math.tan(this.fov / 2) * Math.min(1, aspect));
      v.dist = v.radius / Math.sin(half) * 1.08;
      v.theta = 0.55;
      v.phi = 0.5;
    }

    get fov() { return 0.7; }

    async load(base, ver) {
      const q = ver ? "?v=" + encodeURIComponent(ver) : "";  // neues Format unter demselben Schlüssel: andere Adresse
      const [meta, buf] = await Promise.all([
        fetch(base + ".json" + q).then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.json(); }),
        fetch(base + ".bin" + q).then(r => { if (!r.ok) throw new Error("HTTP " + r.status); return r.arrayBuffer(); }),
      ]);
      const d = parse(buf), gl = this.gl;
      const bedLines = [];                            // Druckplatte: Rahmen und Raster alle 32 mm
      for (let i = 0; i <= BED; i += 32) bedLines.push([0, i, BED, i], [i, 0, i, BED]);
      const NB = bedLines.length * 2, N = d.N + NB;
      const xy = new Int16Array(2 * N), z = new Float32Array(N), layer = new Float32Array(N), code = new Uint8Array(N);
      const tt = new Float32Array(N).fill(-1);
      const skip = new Float32Array(N).fill(NEVER);  // je Punkt: ab welcher Fahrplan-Zeit sein Objekt fehlt (setSkips)
      xy.set(d.xy);
      if (d.t) tt.set(d.t);
      const first = new Uint8Array(N).fill(1);        // 1 = erster Punkt eines Linienzugs (davor fährt die Düse ohne Filament)
      const layerStart = new Int32Array(d.L + 1).fill(-1);   // erster Punkt je Schicht
      let segs = 0;
      for (let p = 0; p < d.P; p++) segs += Math.max(0, d.lens[p] - 1);
      const idx = new Uint32Array(2 * (segs + bedLines.length));
      let k = 0;
      for (let p = 0; p < d.P; p++) {
        const s = d.starts[p], n = d.lens[p], l = d.layers[p];
        z.fill(d.z[l] ?? 0, s, s + n);
        layer.fill(l, s, s + n);
        first.fill(0, s + 1, s + n);
        if (layerStart[l] < 0) layerStart[l] = s;
        code.fill(d.codes[p], s, s + n);
        for (let i = 0; i < n - 1; i++) { idx[k++] = s + i; idx[k++] = s + i + 1; }
      }
      bedLines.forEach((ln, i) => {
        const v = d.N + i * 2;
        xy.set([ln[0] * 100, ln[1] * 100, ln[2] * 100, ln[3] * 100], v * 2);
        layer[v] = layer[v + 1] = -1000;
        code[v] = code[v + 1] = BED_TOOL * 8;
        idx[k++] = v; idx[k++] = v + 1;
      });

      gl.bindVertexArray(this.vao);
      const attr = (name, data, size, type) => {
        const b = gl.createBuffer();
        gl.bindBuffer(gl.ARRAY_BUFFER, b);
        gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
        gl.enableVertexAttribArray(this.a[name]);
        gl.vertexAttribPointer(this.a[name], size, type, false, 0, 0);
        return b;
      };
      (this.buffers || []).forEach(b => gl.deleteBuffer(b));
      this.buffers = [attr("a_xy", xy, 2, gl.SHORT), attr("a_z", z, 1, gl.FLOAT), attr("a_layer", layer, 1, gl.FLOAT),
                      attr("a_code", code, 1, gl.UNSIGNED_BYTE), attr("a_t", tt, 1, gl.FLOAT), attr("a_skip", skip, 1, gl.FLOAT)];
      const fb = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, fb);
      gl.bufferData(gl.ARRAY_BUFFER, first, gl.STATIC_DRAW);
      this.buffers.push(fb);
      this.rbuf = {xy: this.buffers[0], z: this.buffers[1], layer: this.buffers[2], code: this.buffers[3], t: this.buffers[4],
                   skip: this.buffers[5], first: fb};
      const ib = gl.createBuffer();
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, ib);
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, idx, gl.STATIC_DRAW);
      this.buffers.push(ib);
      gl.bindVertexArray(null);
      this.count = idx.length;
      this.meta = meta;
      this.layers = d.L;
      this.z = d.z;
      this.key = meta.key;
      layerStart[d.L] = d.N;
      for (let l = d.L - 1; l >= 0; l--) if (layerStart[l] < 0) layerStart[l] = layerStart[l + 1];   // Schichten ohne Bahn
      this.pts = {n: d.N, xy: d.xy, t: d.t, z, layer, first, layerStart, skip};
      this.polys = {starts: d.starts, lens: d.lens, objs: d.objs};
      this.skipSig = "";
      this.timed = !!d.t;
      this.est = null;
      this.g = -1;
      this._toolColors();
      this.fit();
      this.draw();
      return meta;
    }

    /** Übersprungene Objekte {label id: Fahrplan-Zeit, ab der es fehlt} → Anzahl, die in diesem Modell vorkommen. */
    setSkips(map) {
      const objs = this.meta?.objs, p = this.polys;
      if (!this.ok || !objs?.length || !p?.objs || !this.pts?.t) return 0;
      const from = new Float32Array(objs.length + 1).fill(NEVER);
      let n = 0;
      objs.forEach((o, i) => {
        const f = Number((map || {})[String(o.id)]);
        if (map && String(o.id) in map && Number.isFinite(f)) { from[i + 1] = Math.max(0, f); n++; }
      });
      const sig = from.join(",");
      if (sig === this.skipSig) return n;
      this.skipSig = sig;
      const sk = this.pts.skip;
      for (let i = 0; i < p.objs.length; i++) sk.fill(from[p.objs[i]], p.starts[i], p.starts[i] + p.lens[i]);
      const gl = this.gl;
      gl.bindBuffer(gl.ARRAY_BUFFER, this.rbuf.skip);
      gl.bufferSubData(gl.ARRAY_BUFFER, 0, sk);
      this.draw();
      return n;
    }

    // --- Live: geschätzte Düsenposition -------------------------------------------------------------

    /** Neue Schätzung vom Server ({g, k, hi, skip: [[von, bis], …] ausgelassene Stücke}) oder null (kein Live). */
    setLive(est) {
      if (!this.timed || !est) {
        this.est = null;
        if (this.g >= 0) { this.g = -1; this.draw(); }
        this._animate();
        return;
      }
      this.est = {g: est.g, k: est.k, hi: est.hi, skip: est.skip || [], at: performance.now() / 1000};
      if (this.g < 0) this.g = est.g;                // erster Wert: gleich hinspringen
      this._animate();
    }

    get live() { return this.g >= 0 && !!this.est; }

    /** Schicht, in der die Düse gerade ist (−1, wenn unbekannt). */
    get liveLayer() {
      if (!this.live) return -1;
      const i = this._index(this.g);
      return i < 0 ? 0 : this.pts.layer[i];
    }

    _target(now) {
      const e = this.est;
      let g = e.g, d = (now - e.at) * e.k;
      for (const [a, b] of e.skip) {                 // ausgelassene Stücke kosten keine Zeit
        if (b <= g) continue;
        if (g + d <= a) break;
        d -= Math.max(0, a - g);
        g = b;
      }
      return Math.min(e.hi, g + d);
    }

    /** Liegt g in einem ausgelassenen Stück, gleich an dessen Ende. */
    _jump(g) {
      for (const [a, b] of this.est?.skip || []) if (g > a && g < b) return b;
      return g;
    }

    _animate() {
      const run = this.live && this.follow && this.visible && !document.hidden;
      if (!run) { cancelAnimationFrame(this._loop); this._loop = 0; return; }
      if (this._loop) return;
      let last = performance.now() / 1000, drawn = 0;
      // Große Modelle seltener neu zeichnen (Handy-Akku): bis 300 000 Strecken 30 Bilder/s, darüber weniger
      const every = this.count > 2e6 ? 1 / 6 : this.count > 6e5 ? 1 / 12 : 1 / 30;
      const step = () => {
        this._loop = requestAnimationFrame(step);
        const now = performance.now() / 1000, dt = Math.min(0.5, now - last);
        last = now;
        const target = this._target(now), e = this.est;
        let g = this.g + dt * e.k + (target - this.g) * Math.min(1, dt / SMOOTH);
        if (Math.abs(target - this.g) > SNAP) g = target;
        else if (g < this.g) g = this.g;             // nie rückwärts gleiten – lieber kurz stehen bleiben
        this.g = g = this._jump(g);
        if (now - drawn < every || g === this._drawnG) return;   // steht (Pause) → nichts neu zeichnen
        drawn = now;
        this._drawnG = g;
        const cur = this.liveLayer;
        if (cur !== this.cur) { this.cur = cur; this.onLayer?.(cur); }
        this._render();
      };
      this._loop = requestAnimationFrame(step);
    }

    /** Letzter Punkt, an dem die Düse zur Fahrplan-Zeit g schon war (−1: noch vor dem ersten). */
    _index(g) {
      const t = this.pts.t, n = this.pts.n;
      if (!n || g < t[0]) return -1;
      let lo = 0, hi = n - 1;
      while (lo < hi) { const m = (lo + hi + 1) >> 1; if (t[m] <= g) lo = m; else hi = m - 1; }
      return lo;
    }

    _pos(i) {
      const p = this.pts;
      return [p.xy[2 * i] * 0.01, p.xy[2 * i + 1] * 0.01, p.z[i]];
    }

    _skipped(i) { return this.pts.t[i] >= this.pts.skip[i]; }

    /** Wo die Düse zur Fahrplan-Zeit g ist: {i: letzter erreichter Punkt, pos: [x, y, z]} oder null (noch vor dem ersten). */
    _head(g) {
      const p = this.pts, i = this._index(g);
      if (i < 0) return null;
      if (this._skipped(i)) {                        // hinter einem übersprungenen Stück: vom letzten gedruckten Punkt zum nächsten
        let j = i, k = i + 1;
        while (j > 0 && this._skipped(j)) j--;
        while (k < p.n && this._skipped(k)) k++;
        let pos = this._pos(j);
        if (k < p.n && p.t[k] > p.t[i]) {
          const f = clamp((g - p.t[i]) / (p.t[k] - p.t[i]), 0, 1), nx = this._pos(k);
          pos = pos.map((v, n) => v + (nx[n] - v) * f);
        }
        return {i, pos};
      }
      let pos = this._pos(i);
      if (i + 1 < p.n && p.t[i + 1] > p.t[i]) {          // zwischen zwei Punkten (auch auf einer Fahrt ohne Filament)
        const f = Math.min(1, (g - p.t[i]) / (p.t[i + 1] - p.t[i])), nx = this._pos(i + 1);
        pos = pos.map((v, k) => v + (nx[k] - v) * f);
      }
      return {i, pos};
    }

    setLayer(cur) {
      cur = clamp(Math.round(cur), -1, this.layers);
      if (cur !== this.cur) { this.cur = cur; this.draw(); }
    }

    setFollow(on) {
      if (on === this.follow) return;
      this.follow = on;
      this.draw();
      this._animate();
    }

    draw() {
      if (!this.ok || this._raf) return;
      this._raf = requestAnimationFrame(() => { this._raf = 0; this._render(); });
    }

    _render() {
      const gl = this.gl, c = this.canvas;
      const dpr = Math.min(2, window.devicePixelRatio || 1);
      const w = Math.round(c.clientWidth * dpr), h = Math.round(c.clientHeight * dpr);
      if (!w || !h) return;
      if (c.width !== w || c.height !== h) { c.width = w; c.height = h; }
      gl.viewport(0, 0, w, h);
      gl.clearColor(...this.bg, 1);
      gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
      if (!this.count) return;
      const v = this.view, cp = Math.cos(v.phi);
      const eye = [v.target[0] + v.dist * cp * Math.sin(v.theta), v.target[1] - v.dist * cp * Math.cos(v.theta), v.target[2] + v.dist * Math.sin(v.phi)];
      const mvp = multiply(perspective(this.fov, w / h, Math.max(0.5, v.dist * 0.02), v.dist * 4 + BED * 2), lookAt(eye, v.target, [0, 0, 1]));
      gl.useProgram(this.prog);
      gl.bindVertexArray(this.vao);
      gl.uniformMatrix4fv(this.u.u_mvp, false, new Float32Array(mvp));
      gl.uniform1f(this.u.u_cur, this.cur);
      gl.uniform3fv(this.u.u_tool, this.toolCols);
      gl.uniform1fv(this.u.u_shade, SHADE);
      gl.uniform3fv(this.u.u_bg, this.bg);
      gl.uniform3fv(this.u.u_now, this.now);
      gl.uniform4fv(this.u.u_ghost, this.ghost);
      gl.uniform4fv(this.u.u_skipcol, this.skipCol);
      const live = this.live && this.follow;
      const head = live ? this._head(this.g) : null;
      gl.uniform1f(this.u.u_t, live ? this.g : -1);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.disable(gl.BLEND);
      gl.depthMask(true);
      gl.uniform1i(this.u.u_pass, 0);                // Gedrucktes, aktuelle Schicht, Platte
      gl.drawElements(gl.LINES, this.count, gl.UNSIGNED_INT, 0);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
      gl.uniform1i(this.u.u_pass, 1);                // was noch kommt, durchscheinend
      gl.drawElements(gl.LINES, this.count, gl.UNSIGNED_INT, 0);
      gl.depthMask(true);
      gl.bindVertexArray(null);
      if (head) {
        this._strands(mvp, head, dpr, w, h, perspective(this.fov, w / h, 1, 2)[5]);
        this._markers(mvp, head.pos, dpr);
      }
    }

    /** Aktuelle Schicht bis zur Düse als Stränge, dazu das Nachglühen vom Ende der Schicht darunter. */
    _strands(mvp, head, dpr, w, h, p11) {
      const gl = this.gl, p = this.pts, rb = this.rbuf, a = this.ra;
      const cur = p.layer[head.i];
      const s = Math.max(0, Math.min(p.layerStart[cur], this._index(this.g - FADE)));
      const count = Math.min(p.n - 1, head.i + 1) - s;  // Strecken s→s+1 … bis einschließlich der, auf der die Düse ist
      if (count <= 0) return;
      gl.useProgram(this.rprog);
      gl.bindVertexArray(this.rvao);
      const bind = (name, buf, size, type, bytes, off) => {
        gl.bindBuffer(gl.ARRAY_BUFFER, buf);
        gl.enableVertexAttribArray(a[name]);
        gl.vertexAttribPointer(a[name], size, type, false, 0, (s + off) * bytes);
        gl.vertexAttribDivisor(a[name], 1);
      };
      bind("r_xy0", rb.xy, 2, gl.SHORT, 4, 0);
      bind("r_xy1", rb.xy, 2, gl.SHORT, 4, 1);
      bind("r_z", rb.z, 1, gl.FLOAT, 4, 0);
      bind("r_t0", rb.t, 1, gl.FLOAT, 4, 0);
      bind("r_t1", rb.t, 1, gl.FLOAT, 4, 1);
      bind("r_first1", rb.first, 1, gl.UNSIGNED_BYTE, 1, 1);
      bind("r_layer", rb.layer, 1, gl.FLOAT, 4, 0);
      bind("r_code", rb.code, 1, gl.UNSIGNED_BYTE, 1, 1);
      bind("r_skip", rb.skip, 1, gl.FLOAT, 4, 0);
      const u = this.ru;
      gl.uniformMatrix4fv(u.u_mvp, false, new Float32Array(mvp));
      gl.uniform2f(u.u_vp, w, h);
      gl.uniform1f(u.u_p11, p11);
      gl.uniform1f(u.u_cur, cur);
      gl.uniform1f(u.u_t, this.g);
      gl.uniform1f(u.u_w, 0.45);
      gl.uniform1f(u.u_minpx, 2.5 * dpr);
      gl.uniform1f(u.u_glowpx, 4 * dpr);
      gl.uniform1f(u.u_glow, GLOW);
      gl.uniform3fv(u.u_pink, PINK);
      gl.uniform3fv(u.u_tool, this.toolCols);
      gl.uniform1fv(u.u_shade, SHADE);
      gl.uniform3fv(u.u_bg, this.bg);
      gl.uniform1f(u.u_fade, FADE);
      gl.uniform1f(u.u_hot, HOT);
      gl.enable(gl.DEPTH_TEST);
      gl.depthFunc(gl.LEQUAL);
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.depthMask(false);
      for (const part of [0, 1]) {                     // Säume, dann Kerne
        gl.uniform1f(u.u_part, part);
        gl.drawArraysInstanced(gl.TRIANGLES, 0, 6, count);
      }
      gl.depthMask(true);
      gl.disable(gl.BLEND);
      gl.bindVertexArray(null);
    }

    _markers(mvp, pos, dpr) {
      const gl = this.gl, px = (v) => Math.min(this.maxPoint, v * dpr);
      gl.useProgram(this.pprog);
      gl.bindVertexArray(this.pvao);
      gl.uniformMatrix4fv(this.pu.u_mvp, false, new Float32Array(mvp));
      gl.uniform3fv(this.pu.u_pink, PINK);
      gl.disable(gl.DEPTH_TEST);                     // Spur und Düse immer sichtbar, auch hinter Wänden
      gl.enable(gl.BLEND);
      gl.blendFunc(gl.SRC_ALPHA, gl.ONE_MINUS_SRC_ALPHA);
      gl.bindBuffer(gl.ARRAY_BUFFER, this.pbuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([pos[0], pos[1], pos[2] + 0.02, 1]), gl.STREAM_DRAW);
      gl.uniform1i(this.pu.u_mode, 1);               // Leuchten
      gl.uniform1f(this.pu.u_min, px(34));
      gl.uniform1f(this.pu.u_max, px(34));
      gl.drawArrays(gl.POINTS, 0, 1);
      gl.uniform1i(this.pu.u_mode, 2);               // Düse
      gl.uniform1f(this.pu.u_min, px(11));
      gl.uniform1f(this.pu.u_max, px(11));
      gl.drawArrays(gl.POINTS, 0, 1);
      gl.bindVertexArray(null);
      gl.enable(gl.DEPTH_TEST);
      gl.disable(gl.BLEND);
    }
  }
  window.PrintView = PrintView;
})();
