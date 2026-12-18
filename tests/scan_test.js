// Prüft den Strichcode-Leser (app/static/isbn-scan.js) mit erzeugten EAN-13-Bildern:
// unscharf, verrauscht, ungleich ausgeleuchtet, dick oder dünn gedruckt, klein, verkehrt herum, hochkant.
//   node tests/scan_test.js        (smoke.py ruft es auf, wenn node da ist; Rückgabewert 1 bei Fehlern)
"use strict";
const path = require("path");
const scan = require(path.join(__dirname, "..", "app", "static", "isbn-scan.js"));

const A = ["0001101", "0011001", "0010011", "0111101", "0100011", "0110001", "0101111", "0111011", "0110111", "0001011"];
const B = A.map(p => [...p].map(c => c === "1" ? "0" : "1").reverse().join(""));
const C = A.map(p => [...p].map(c => c === "1" ? "0" : "1").join(""));
const FIRST = ["AAAAAA", "AABABB", "AABBAB", "AABBBA", "ABAABB", "ABBAAB", "ABBBAA", "ABABAB", "ABABBA", "ABBABA"];

function modules(code) {
  const par = FIRST[+code[0]];
  let s = "101";
  for (let i = 0; i < 6; i++) s += (par[i] === "A" ? A : B)[+code[1 + i]];
  s += "01010";
  for (let i = 0; i < 6; i++) s += C[+code[7 + i]];
  return s + "101";
}

let seed = 7;
const rnd = () => ((seed = (seed * 1103515245 + 12345) & 0x7fffffff) / 0x7fffffff);

// Zeile: Strichcode mit `mod` Pixeln je Strich ab `x0`, Tinte `ink` (Strich breiter in Strichen), Unschärfe `blur` (Pixel)
function line(code, {n = 900, mod = 4, x0 = 120, ink = 0, blur = 1, noise = 6, light = 0, lo = 40, hi = 215} = {}) {
  const m = modules(code), v = new Float32Array(n);
  for (let x = 0; x < n; x++) {
    // Flächenanteil Schwarz im Pixel (8-fach abgetastet)
    let dark = 0;
    for (let s = 0; s < 8; s++) {
      const u = (x + (s + .5) / 8 - x0) / mod;
      let d = false;
      for (let k = Math.floor(u - 1); k <= Math.floor(u + 1); k++) {
        if (k >= 0 && k < 95 && m[k] === "1" && u >= k - ink / 2 && u < k + 1 + ink / 2) d = true;
      }
      dark += d ? 1 : 0;
    }
    v[x] = hi - (hi - lo) * dark / 8;
  }
  const r = Math.max(0, Math.round(blur));
  const out = new Float32Array(n);
  for (let x = 0; x < n; x++) {
    let s = 0, c = 0;
    for (let k = -r; k <= r; k++) { const i = x + k; if (i >= 0 && i < n) { s += v[i]; c++; } }
    out[x] = s / c * (1 - light * x / n) + (rnd() - .5) * 2 * noise;
  }
  return out;
}

function ean(prefix) {
  let s = prefix;
  while (s.length < 12) s += Math.floor(rnd() * 10);
  let t = 0;
  for (let i = 0; i < 12; i++) t += (+s[i]) * (i % 2 ? 3 : 1);
  return s + (10 - t % 10) % 10;
}

let fails = 0;
function check(name, ok, info = "") {
  console.log((ok ? "ok    " : "FAIL  ") + name + (info ? "  " + info : ""));
  if (!ok) fails++;
}

const cases = [
  ["sauber", {}],
  ["klein (2 px je Strich)", {mod: 2, x0: 60}],
  ["sehr klein (1,6 px)", {mod: 1.6, x0: 40, blur: 0}],
  ["unscharf", {mod: 4, blur: 2}],
  ["sehr unscharf, aber groß", {mod: 7, blur: 4, x0: 60}],
  ["dick gedruckt", {ink: .35}],
  ["dünn gedruckt", {ink: -.3}],
  ["verrauscht", {noise: 18}],
  ["schief ausgeleuchtet", {light: .55}],
  ["wenig Kontrast", {lo: 110, hi: 190, noise: 4}],
  ["krumme Breite", {mod: 3.37, x0: 77.3, blur: 1}],
];
for (const [name, opt] of cases) {
  let good = 0, wrong = 0;
  const N = 40;
  for (let i = 0; i < N; i++) {
    const code = ean(i % 2 ? "978" : "979");
    const got = scan.decodeLine(line(code, opt));
    if (got === code) good++; else if (got) wrong++;
  }
  check(`Zeile ${name}`, good >= N * .9 && wrong === 0, `${good}/${N} gelesen, ${wrong} falsch`);
}

// verkehrt herum
{
  const code = "9783551551672";
  check("Zeile rückwärts", scan.decodeLine(line(code).reverse()) === code);
}
// kein Strichcode: Rauschen und Text-ähnliche Muster ergeben nichts
{
  let wrong = 0;
  for (let i = 0; i < 300; i++) {
    const v = new Float32Array(900);
    let c = 200;
    for (let x = 0; x < 900; x++) { if (rnd() < .2) c = rnd() < .5 ? 40 : 215; v[x] = c + (rnd() - .5) * 20; }
    if (scan.decodeLine(v)) wrong++;
  }
  check("Zufallsmuster ergeben keinen Code", wrong === 0, `${wrong} von 300`);
}

// ganzes Bild, auch hochkant
function image(code, rotate) {
  const W = 640, H = 420, data = new Uint8ClampedArray(W * H * 4);
  const ln = line(code, {n: rotate ? H : W, mod: rotate ? 3 : 4, x0: rotate ? 60 : 130, blur: 1});
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    const inBar = rotate ? (x > 200 && x < 440) : (y > 120 && y < 300);
    const g = inBar ? ln[rotate ? y : x] : 215 + (rnd() - .5) * 10;
    const p = (y * W + x) * 4;
    data[p] = data[p + 1] = data[p + 2] = g; data[p + 3] = 255;
  }
  return {width: W, height: H, data};
}
check("Bild quer", scan.decodeImage(image("9783551551672", false)) === "9783551551672");
check("Bild hochkant", scan.decodeImage(image("9780747532743", true)) === "9780747532743");
check("Bild ohne Code", scan.decodeImage({width: 320, height: 200, data: new Uint8ClampedArray(320 * 200 * 4).fill(200)}) === null);

process.exit(fails ? 1 : 0);
