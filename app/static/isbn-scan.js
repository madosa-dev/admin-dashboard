/* ISBN-Strichcode (EAN-13) lesen – ohne fremde Bibliothek, für Foto und Kamerabild.

   IsbnScan.decodeImage(imageData, {rows, cols, min}) → "9783551551672" oder null
   IsbnScan.decodeLine(werte)                          → Code oder null (eine Helligkeits-Zeile, für Tests)
   IsbnScan.detector()                                 → BarcodeDetector, wenn der Browser ihn hat (Chrome/Android), sonst null

   Vorgehen je Zeile: Helligkeit → Schwelle aus dem örtlichen Hell/Dunkel → Kanten mit Zwischenpixel-Genauigkeit →
   Balkenbreiten. Dann jede Stelle, an der ein Balken nach einer hellen Ruhezone beginnt, als EAN-13 versuchen
   (3 + 24 + 5 + 24 + 3 = 59 Balken und Lücken), Tintenverlauf aus den Randzeichen herausrechnen, jede Ziffer mit den
   Mustern vergleichen, Prüfziffer prüfen. Rückwärts genauso (Buch steht auf dem Kopf). Viele Zeilen stimmen ab. */
(function (root) {
  "use strict";
  // Breiten der Ziffern im Satz A (Lücke, Balken, Lücke, Balken); Satz B ist gespiegelt, rechts (Satz C) wie A, aber Balken zuerst
  const A = ["3211", "2221", "2122", "1411", "1132", "1231", "1114", "1312", "1213", "3112"].map(s => [...s].map(Number));
  const B = A.map(p => p.slice().reverse());
  const FIRST = ["AAAAAA", "AABABB", "AABBAB", "AABBBA", "ABAABB", "ABBAAB", "ABBBAA", "ABABAB", "ABABBA", "ABBABA"];
  const MAX_ERR = 1.7;

  /* Helligkeits-Zeile → {w: Breiten, dark: ist die erste ein Balken} */
  function runs(v) {
    const n = v.length;
    if (n < 100) return null;
    const bs = Math.max(8, Math.floor(n / 28)), nb = Math.ceil(n / bs);
    const mn = new Float32Array(nb).fill(255), mx = new Float32Array(nb).fill(0);
    for (let i = 0; i < n; i++) {
      const b = (i / bs) | 0;
      if (v[i] < mn[b]) mn[b] = v[i];
      if (v[i] > mx[b]) mx[b] = v[i];
    }
    const thr = new Float32Array(nb);
    for (let b = 0; b < nb; b++) {
      let lo = mn[b], hi = mx[b];
      for (const o of [b - 1, b + 1]) if (o >= 0 && o < nb) { lo = Math.min(lo, mn[o]); hi = Math.max(hi, mx[o]); }
      thr[b] = hi - lo < 28 ? -1 : (lo + hi) / 2;          // kein Kontrast: alles hell
    }
    const t = i => thr[(i / bs) | 0];
    const isDark = i => { const s = t(i); return s >= 0 && v[i] < s; };
    const edges = [];
    let cur = isDark(0);
    const dark0 = cur;
    for (let i = 1; i < n; i++) {
      const d = isDark(i);
      if (d === cur) continue;
      const s = t(i) >= 0 ? t(i) : t(i - 1), a = v[i - 1], c = v[i];
      let f = a === c ? .5 : (s - a) / (c - a);
      f = f < 0 ? 0 : f > 1 ? 1 : f;
      edges.push(i - 1 + f);
      cur = d;
    }
    const w = [];
    let last = 0;
    for (const e of edges) { w.push(e - last); last = e; }
    w.push(n - last);
    return {w, dark: dark0};
  }

  function match(ws, pats) {
    const s = ws[0] + ws[1] + ws[2] + ws[3];
    if (s <= 0) return null;
    let best = -1, err = 99, second = 99;
    for (let d = 0; d < pats.length; d++) {
      const p = pats[d];
      let e = 0;
      for (let k = 0; k < 4; k++) e += Math.abs(ws[k] * 7 / s - p[k]);
      if (e < err) { second = err; err = e; best = d; } else if (e < second) second = e;
    }
    return best < 0 || err > MAX_ERR ? null : {d: best, err, gap: second - err};
  }

  function tryAt(w, k) {
    let total = 0;
    for (let j = 0; j < 59; j++) total += w[k + j];
    const m = total / 95;
    if (m < 0.8) return null;                                            // unter einem Pixel je Strich: zu klein
    if (k === 0 || w[k - 1] < 3 * m || k + 59 >= w.length || w[k + 59] < 3 * m) return null;   // Ruhezonen
    const bars = [0, 2, 28, 30, 56, 58], spaces = [1, 27, 29, 31, 57];
    for (const j of bars.concat(spaces)) { const r = w[k + j] / m; if (r < .35 || r > 2.1) return null; }
    // Tintenverlauf: Balken druckt breiter (oder dünner), Lücken entsprechend schmaler
    const avg = js => js.reduce((a, j) => a + w[k + j], 0) / js.length;
    let spread = (avg(bars) - avg(spaces)) / 2;
    spread = Math.max(-.45 * m, Math.min(.45 * m, spread));
    const fix = (j, bar) => Math.max(.1, w[k + j] - (bar ? spread : -spread));
    let digits = "", parity = "", err = 0;
    for (let d = 0; d < 6; d++) {
      const j = 3 + 4 * d, ws = [fix(j, false), fix(j + 1, true), fix(j + 2, false), fix(j + 3, true)];
      const sum = ws[0] + ws[1] + ws[2] + ws[3];
      if (sum < 5 * m || sum > 9 * m) return null;
      const a = match(ws, A), b = match(ws, B);
      const r = !a ? b : !b ? a : (a.err <= b.err ? a : b);
      if (!r) return null;
      digits += r.d; parity += r === a ? "A" : "B"; err += r.err;
    }
    for (let d = 0; d < 6; d++) {
      const j = 32 + 4 * d, ws = [fix(j, true), fix(j + 1, false), fix(j + 2, true), fix(j + 3, false)];
      const sum = ws[0] + ws[1] + ws[2] + ws[3];
      if (sum < 5 * m || sum > 9 * m) return null;
      const r = match(ws, A);
      if (!r) return null;
      digits += r.d; err += r.err;
    }
    const first = FIRST.indexOf(parity);
    if (first < 0) return null;
    const code = first + digits;
    let sum = 0;
    for (let i = 0; i < 12; i++) sum += (+code[i]) * (i % 2 ? 3 : 1);
    if ((10 - sum % 10) % 10 !== +code[12]) return null;
    return {code, err};
  }

  function decodeRuns(r) {
    if (!r) return null;
    const {w, dark} = r;
    let best = null;
    for (let k = dark ? 0 : 1; k + 59 <= w.length; k += 2) {      // k zeigt immer auf einen Balken
      const got = tryAt(w, k);
      if (got && (!best || got.err < best.err)) best = got;
    }
    return best;
  }

  function both(r) {
    if (!r) return null;
    const fwd = decodeRuns(r);
    const rev = decodeRuns({w: r.w.slice().reverse(), dark: (r.w.length % 2 === 1) === r.dark});
    return !fwd ? rev : !rev ? fwd : (fwd.err <= rev.err ? fwd : rev);
  }

  function decodeLine(v) {
    const best = both(runs(v));
    return best ? best.code : null;
  }

  function decodeImage(img, opts) {
    opts = opts || {};
    const {width: W, height: H, data} = img;
    const lum = new Float32Array(W * H);
    for (let i = 0, p = 0; i < lum.length; i++, p += 4) lum[i] = .299 * data[p] + .587 * data[p + 1] + .114 * data[p + 2];
    const votes = new Map();
    const vote = c => { if (c) votes.set(c, (votes.get(c) || 0) + 1); };
    const rows = opts.rows === undefined ? 24 : opts.rows, cols = opts.cols === undefined ? 16 : opts.cols;
    const from = opts.from === undefined ? .08 : opts.from, to = 1 - from;
    for (let t = 0; t < rows; t++) {
      const y = Math.min(H - 2, Math.max(1, Math.round(H * (from + (to - from) * (rows > 1 ? t / (rows - 1) : .5)))));
      const v = new Float32Array(W);
      for (let x = 0; x < W; x++) v[x] = (lum[(y - 1) * W + x] + lum[y * W + x] + lum[(y + 1) * W + x]) / 3;
      vote(decodeLine(v));
    }
    if (!votes.size) {
      for (let t = 0; t < cols; t++) {                                // Strichcode hochkant fotografiert
        const x = Math.min(W - 2, Math.max(1, Math.round(W * (from + (to - from) * (cols > 1 ? t / (cols - 1) : .5)))));
        const v = new Float32Array(H);
        for (let y = 0; y < H; y++) v[y] = (lum[y * W + x - 1] + lum[y * W + x] + lum[y * W + x + 1]) / 3;
        vote(decodeLine(v));
      }
    }
    let best = null, n = 0;
    for (const [c, k] of votes) {
      const isbn = /^97[89]/.test(c);
      if (k > n || (k === n && isbn && !/^97[89]/.test(best))) { best = c; n = k; }
    }
    return n >= (opts.min || 1) ? best : null;
  }

  function detector() {
    try {
      return "BarcodeDetector" in root ? new root.BarcodeDetector({formats: ["ean_13"]}) : null;
    } catch (e) {
      return null;
    }
  }

  const api = {decodeImage, decodeLine, detector};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.IsbnScan = api;
})(typeof window !== "undefined" ? window : globalThis);
