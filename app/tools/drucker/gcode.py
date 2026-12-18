"""Druckdatei → kompakte Bahnen für die 3D-Ansicht im Browser.

Eingabe: Bambu-Druckdatei (.3mf mit ``Metadata/plate_N.gcode``) oder reiner G-Code. Gelesen werden nur die
Extrusionen (wo Filament fließt), je Schicht als Linienzüge, vereinfacht auf 0,03 mm Abweichung.

Dazu ein Fahrplan: Für jeden Punkt steht drin, wie viele Sekunden nach Dateibeginn die Düse dort sein sollte (Trapez-Profil
mit Beschleunigung aus M204 und Bremsen an Ecken, siehe Clock). Die Marken ``M73 P… R…`` (Fortschritt, Restminuten) und
``M73 L…`` (Schicht), die der Drucker an Home Assistant meldet, kommen mit ihrer Fahrplan-Zeit in die Metadaten („sync“).
Daran richtet die Seite die geschätzte Düsenposition im laufenden Druck aus.

Objekte: Bambu Studio klammert jedes Objekt je Schicht in ``; start printing object, unique label id: N`` … ``; stop printing
object …`` (dazwischen M624/M625). Überspringt man am Drucker ein Objekt, lässt er diese Blöcke aus. Je Linienzug steht deshalb
das Objekt in der Datei, und je Objekt die Fahrplan-Zeiten seiner Blöcke („spans“, nur für den Server: so viel Zeit fällt weg).

Binärformat (little endian, jeder Block auf 4 Byte ausgerichtet), im Browser von ``drucker-3d.js`` gelesen:

    "PRV3", uint32 Schichten, uint32 Linienzüge, uint32 Punkte
    float32[Schichten]    Höhe der Schicht in mm
    uint32[Linienzüge]    Index des ersten Punkts
    int16[2 × Punkte]     x, y in 1/100 mm
    uint16[Linienzüge]    Anzahl Punkte
    uint16[Linienzüge]    Schicht
    uint8[Linienzüge]     Werkzeug × 8 + Art (siehe KINDS)
    uint16[Linienzüge]    Objekt: 0 = keins, sonst Nummer in meta["objs"] + 1
    float32[Punkte]       Fahrplan: Sekunden ab Dateibeginn (Punkte in Druckreihenfolge, also aufsteigend)

„PRV1“ (ohne Fahrplan) und „PRV2“ (ohne Objekte) liest der Browser weiter – dann ohne Düse bzw. ohne übersprungene Objekte.
"""

from __future__ import annotations

import io
import math
import re
import struct
import sys
import zipfile
from array import array
from typing import Iterable
from xml.etree import ElementTree

TOL = 0.03                 # mm: so weit darf die vereinfachte Bahn abweichen
ARC_STEP = 0.4             # mm: Bögen (G2/G3) in Stücke dieser Länge zerlegen
MAX_POINTS = 4_000_000     # mehr schafft kein Handy flüssig
TOOLS = 15                 # Werkzeug 15 ist im Browser die Druckplatte
FORMAT = 3                 # Stand der Metadaten/Binärdaten – ältere Modelle holt das Dashboard neu
OBJ_START = re.compile(r"start printing object, unique label id:\s*(\d+)")
OBJ_STOP = re.compile(r"stop printing object, unique label id:\s*(\d+)")

# Art der Bahn: bestimmt im Browser die Helligkeit (Außenwand voll, Füllung blass)
KINDS = ["Außenwand", "Innenwand", "Füllung", "Massive Füllung", "Stützen", "Rand", "Reinigungsturm", "Sonstiges"]
FEATURES = {
    "outer wall": 0, "overhang wall": 0, "external perimeter": 0, "perimeter": 1, "inner wall": 1, "gap infill": 1,
    "floating vertical shell": 1, "sparse infill": 2, "internal infill": 2, "infill": 2, "internal solid infill": 3,
    "solid infill": 3, "top surface": 3, "bottom surface": 3, "bridge": 3, "internal bridge": 3, "ironing": 3,
    "support": 4, "support interface": 4, "support transition": 4, "support material": 4, "brim": 5, "skirt": 5,
    "prime tower": 6, "wipe tower": 6,
}
SKIP = {"custom"}          # Startcode des Druckers (Reinigungslinie vorne an der Platte)

# Fahrplan: so ungefähr fährt ein Bambu-Drucker (genau muss es nicht sein – die Seite gleicht laufend mit den Meldungen ab)
VMAX = 500.0               # mm/s: schneller fährt der P1S nicht
VZ = 30.0                  # mm/s: Z-Achse
VE = 40.0                  # mm/s: nur Filament (Rückzug)
SCV = 10.0                 # mm/s: Tempo an einer 90°-Ecke (wie square_corner_velocity bei Klipper)


class Clock:
    """Schätzt die Fahrzeit je Bewegung: Trapez-Profil (beschleunigen, fahren, bremsen) mit Eckgeschwindigkeit.

    Die Bremse am Ende einer Bewegung hängt eigentlich von der nächsten ab; angenommen wird, dass sie so schnell
    abbremst, wie sie angefahren ist. Über viele Bewegungen gleicht sich das aus."""

    def __init__(self) -> None:
        self.t = 0.0
        self.feed = 50.0           # mm/s (F3000)
        self.acc = 10000.0         # mm/s² aus M204
        self.acc_max = 20000.0     # mm/s² aus M201
        self.factor = 1.0          # M220
        self._dir: tuple[float, float] | None = None
        self._v = 0.0

    def stop(self) -> None:
        self._dir, self._v = None, 0.0

    def wait(self, seconds: float) -> None:
        self.t += max(0.0, seconds)
        self.stop()

    def move(self, length: float, z_only: bool = False, start: tuple[float, float] | None = None,
             end: tuple[float, float] | None = None) -> None:
        """Eine Bewegung der Länge ``length`` (mm); ``start``/``end`` = Fahrtrichtung am Anfang/Ende (Einheitsvektor)."""
        if length < 1e-9:
            return
        v = min(self.feed * self.factor, VZ if z_only else VMAX)
        a = min(self.acc, self.acc_max)
        vj = 0.0
        if start and self._dir:
            cos = max(-1.0, min(1.0, start[0] * self._dir[0] + start[1] * self._dir[1]))
            vj = min(self._v, v, SCV / math.sqrt(max(1e-9, 1.0 - cos)))
        ve = min(v, math.sqrt(vj * vj + a * length))     # Spitze, wenn die Strecke zum Beschleunigen nicht reicht
        self.t += length / ve + (ve - vj) ** 2 / (a * ve)
        self._dir, self._v = (end, ve) if end else (None, 0.0)

    def extrude_only(self, de: float) -> None:
        self.t += abs(de) / max(1.0, min(self.feed * self.factor, VE))
        self.stop()


def _unit(dx: float, dy: float) -> tuple[float, float] | None:
    n = math.hypot(dx, dy)
    return (dx / n, dy / n) if n > 1e-9 else None


class Paths:
    """Sammelt Linienzüge; ein Zug endet, wenn die nächste Extrusion woanders anfängt oder Schicht/Art wechselt."""

    def __init__(self) -> None:
        self.z: list[float] = []
        self.starts = array("I")
        self.lens = array("H")
        self.layers = array("H")
        self.codes = array("B")
        self.objs = array("H")
        self.xy = array("h")
        self.t = array("f")
        self._cur: tuple[int, int, list] | None = None
        self._end: tuple[float, float] | None = None
        self.raw_points = 0
        self.sync: dict[str, list] = {"p": [], "r": [], "l": []}
        self.total = 0.0
        self.labels: list[int] = []                     # Objekte (label id) in der Reihenfolge ihres ersten Blocks
        self.spans: dict[int, list] = {}                # label id → [[Fahrplan-Zeit Blockanfang, Blockende], …]

    def segment(self, layer: int, code: int, a: tuple[float, float], b: tuple[float, float], ta: float, tb: float,
                obj: int = 0) -> None:
        """Strecke a → b, die Düse ist zur Fahrplan-Zeit ta bei a und tb bei b; obj = Objekt (0 = keins)."""
        cur = self._cur
        if cur and cur[0] == layer and cur[1] == code and cur[3] == obj and self._end == a:
            cur[2].append((b[0], b[1], tb))
        else:
            self.flush()
            self._cur = (layer, code, [(a[0], a[1], ta), (b[0], b[1], tb)], obj)
        self._end = b
        self.raw_points += 1

    def flush(self) -> None:
        if not self._cur:
            return
        layer, code, pts, obj = self._cur
        self._cur = self._end = None
        pts = simplify(pts, TOL)
        for i in range(0, len(pts) - 1, 65000):           # uint16 für die Anzahl
            chunk = pts[i:i + 65001]
            self.starts.append(len(self.xy) // 2)
            self.lens.append(len(chunk))
            self.layers.append(min(layer, 65535))
            self.codes.append(code)
            self.objs.append(obj)
            for x, y, t in chunk:
                self.xy.append(_q(x))
                self.xy.append(_q(y))
                self.t.append(t)
        if len(self.xy) > 2 * MAX_POINTS:
            raise ValueError("Die Druckdatei hat zu viele Bahnen für die 3D-Ansicht.")

    @property
    def points(self) -> int:
        return len(self.xy) // 2


def _q(v: float) -> int:
    return max(-32767, min(32767, round(v * 100)))


def simplify(pts: list, tol: float) -> list:
    """Douglas-Peucker ohne Rekursion (nach x, y; weitere Werte im Punkt reisen mit); Anfang und Ende bleiben immer."""
    n = len(pts)
    if n < 3:
        return pts
    keep = bytearray(n)
    keep[0] = keep[-1] = 1
    tol2 = tol * tol
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        ax, ay = pts[i][0], pts[i][1]
        bx, by = pts[j][0], pts[j][1]
        dx, dy = bx - ax, by - ay
        l2 = dx * dx + dy * dy
        best, idx = -1.0, -1
        for k in range(i + 1, j):
            px, py = pts[k][0], pts[k][1]
            if l2 == 0:
                d = (px - ax) ** 2 + (py - ay) ** 2
            else:
                t = ((px - ax) * dx + (py - ay) * dy) / l2
                t = 0.0 if t < 0 else 1.0 if t > 1 else t
                ex, ey = ax + t * dx - px, ay + t * dy - py
                d = ex * ex + ey * ey
            if d > best:
                best, idx = d, k
        if best > tol2:
            keep[idx] = 1
            stack.append((i, idx))
            stack.append((idx, j))
    return [p for p, k in zip(pts, keep) if k]


def _arc(x, y, nx, ny, i, j, clockwise):
    """Punkte eines Bogens G2 (im Uhrzeigersinn) / G3 von (x, y) nach (nx, ny) um (x+i, y+j), ohne den Start."""
    cx, cy = x + i, y + j
    r = math.hypot(x - cx, y - cy)
    if r < 1e-6:
        return [(nx, ny)]
    a0 = math.atan2(y - cy, x - cx)
    sweep = math.atan2(ny - cy, nx - cx) - a0
    if clockwise:
        if sweep >= -1e-9:
            sweep -= 2 * math.pi
    elif sweep <= 1e-9:
        sweep += 2 * math.pi
    n = max(2, min(256, int(abs(sweep) * r / ARC_STEP) + 1))
    out = [(cx + r * math.cos(a0 + sweep * k / n), cy + r * math.sin(a0 + sweep * k / n)) for k in range(1, n)]
    out.append((nx, ny))
    return out


def parse(lines: Iterable[str]) -> tuple[Paths, list[str]]:
    """G-Code lesen → (Bahnen mit Fahrplan, Filamentfarben aus dem Kopf/Ende der Datei als Fallback).

    Die M73-Marken landen in ``Paths.sync``: {"p": [[Prozent, s]], "r": [[Restminuten, s]], "l": [[Schicht, s]]},
    je Wert das erste Vorkommen; ``Paths.total`` ist die Fahrplan-Zeit am Ende des Drucks."""
    p = Paths()
    clock = Clock()
    sync: dict[str, dict[int, float]] = {"p": {}, "r": {}, "l": {}}
    x = y = z = e = 0.0
    abs_xyz, abs_e = True, True
    tool, kind, skip = 0, 1, False
    layer, markers, pending, ended = -1, False, False, False
    colours: list[str] = []
    obj, obj_t0, index = 0, 0.0, {}                       # Objekt, in dem die Düse gerade druckt (Nummer ab 1), seit wann
    for raw in lines:
        if not raw:
            continue
        if raw[0] == ";":
            s = raw[1:].strip()
            if s.startswith(("start printing object", "stop printing object")):
                stop = s.startswith("stop")
                m = (OBJ_STOP if stop else OBJ_START).match(s)
                if m and not ended:
                    label = int(m.group(1))
                    if stop:                                 # Block zu Ende
                        if obj:
                            p.spans.setdefault(p.labels[obj - 1], []).append([round(obj_t0, 2), round(clock.t, 2)])
                        obj = 0
                    else:
                        if label not in index:
                            p.labels.append(label)
                            index[label] = len(p.labels)
                        obj, obj_t0 = index[label], clock.t
                continue
            if s.startswith("CHANGE_LAYER"):
                markers, pending = True, True
            elif s.startswith("Z_HEIGHT:") and pending and not ended:
                try:
                    zh = float(s[9:])
                except ValueError:
                    continue
                p.flush()
                layer += 1
                p.z.append(zh)
                pending = False
            elif s.startswith("FEATURE:") or s.startswith("TYPE:"):
                f = s.split(":", 1)[1].strip().lower()
                kind, skip = FEATURES.get(f, 7), f in SKIP
            elif s.startswith(("MACHINE_END_GCODE_START", "EXECUTABLE_BLOCK_END")) and layer >= 0:
                p.flush()
                ended = True
            elif s.startswith("filament_colour =") or s.startswith("filament_colour="):
                colours = [c.strip() for c in s.split("=", 1)[1].replace(",", ";").split(";") if c.strip()]
            continue
        if ended:
            continue
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        cmd = parts[0].upper()
        if cmd in ("G1", "G0", "G2", "G3"):
            nx, ny, nz, de, ci, cj = x, y, z, 0.0, 0.0, 0.0
            has_e = has_xy = False
            for t in parts[1:]:
                k = t[0].upper()
                try:
                    v = float(t[1:])
                except ValueError:
                    continue
                if k == "X":
                    nx, has_xy = (v if abs_xyz else x + v), True
                elif k == "Y":
                    ny, has_xy = (v if abs_xyz else y + v), True
                elif k == "Z":
                    nz = v if abs_xyz else z + v
                elif k == "E":
                    has_e = True
                    if abs_e:
                        de, e = v - e, v
                    else:
                        de = v
                elif k == "I":
                    ci = v
                elif k == "J":
                    cj = v
                elif k == "F" and v > 0:
                    clock.feed = v / 60
            arc = cmd in ("G2", "G3") and has_xy
            pts = _arc(x, y, nx, ny, ci, cj, cmd == "G2") if arc else [(nx, ny)]
            t0 = clock.t
            if arc:                                        # Länge und Fahrtrichtung am Anfang/Ende aus den Bogenstücken
                lens, a = [], (x, y)
                for b in pts:
                    lens.append(math.hypot(b[0] - a[0], b[1] - a[1]))
                    a = b
                total = sum(lens)
                clock.move(math.hypot(total, nz - z), start=_unit(pts[0][0] - x, pts[0][1] - y),
                           end=_unit(nx - (pts[-2][0] if len(pts) > 1 else x), ny - (pts[-2][1] if len(pts) > 1 else y)))
            elif nx != x or ny != y or nz != z:
                d = _unit(nx - x, ny - y)
                clock.move(math.sqrt((nx - x) ** 2 + (ny - y) ** 2 + (nz - z) ** 2), z_only=d is None, start=d, end=d)
            elif de:
                clock.extrude_only(de)
            if has_e and de > 0 and has_xy and (nx != x or ny != y or arc) and not skip:
                if not markers and (layer < 0 or nz > p.z[layer] + 1e-4):
                    p.flush()                              # G-Code ohne Schicht-Marken: neue Schicht bei neuer Höhe
                    layer += 1
                    p.z.append(nz)
                if layer >= 0:
                    code = tool * 8 + kind
                    if arc:
                        a, ta, done = (x, y), t0, 0.0
                        for b, ln in zip(pts, lens):
                            done += ln
                            tb = t0 + (clock.t - t0) * (done / total if total else 1.0)
                            p.segment(layer, code, a, b, ta, tb, obj)
                            a, ta = b, tb
                    else:
                        p.segment(layer, code, (x, y), (nx, ny), t0, clock.t, obj)
            x, y, z = nx, ny, nz
        elif cmd == "G90":
            abs_xyz = True
        elif cmd == "G91":
            abs_xyz = False
        elif cmd == "M82":
            abs_e = True
        elif cmd == "M83":
            abs_e = False
        elif cmd == "G92":
            for t in parts[1:]:
                try:
                    v = float(t[1:])
                except ValueError:
                    continue
                k = t[0].upper()
                if k == "E":
                    e = v
                elif k == "X":
                    x = v
                elif k == "Y":
                    y = v
                elif k == "Z":
                    z = v
        elif cmd == "G4":
            w = _args(parts)
            clock.wait(w.get("P", 0) / 1000 + w.get("S", 0))
        elif cmd == "M204":
            w = _args(parts)
            acc = w.get("S") or w.get("P")
            if acc and acc > 0:
                clock.acc = acc
        elif cmd == "M201":
            acc = _args(parts).get("X")
            if acc and acc > 0:
                clock.acc_max = acc
        elif cmd == "M220":
            f = _args(parts).get("S")
            if f and f > 0:
                clock.factor = f / 100
        elif cmd == "M73":
            for k, v in _args(parts).items():
                key = {"P": "p", "R": "r", "L": "l"}.get(k)
                if key and v >= 0:
                    sync[key].setdefault(int(v), clock.t)
        elif cmd[0] == "T" and cmd[1:].isdigit():
            n = int(cmd[1:])
            if n < TOOLS:                                  # T255, T1000 … sind Sonderbefehle, kein Filament
                tool = n
    p.flush()
    p.sync = {k: [[n, round(t, 2)] for n, t in sorted(v.items())] for k, v in sync.items()}
    p.total = math.ceil(clock.t * 100) / 100              # aufrunden: kein Punkt liegt hinter dem Ende
    return p, colours


def _args(parts: list[str]) -> dict[str, float]:
    out = {}
    for t in parts[1:]:
        try:
            out[t[0].upper()] = float(t[1:])
        except (ValueError, IndexError):
            continue
    return out


# --- Bambu-.3mf ------------------------------------------------------------------------------------

def _plates(zf: zipfile.ZipFile) -> dict[int, str]:
    out = {}
    for n in zf.namelist():
        m = re.fullmatch(r"Metadata/plate_(\d+)\.gcode", n)
        if m:
            out[int(m.group(1))] = n
    return out


def _slice_info(zf: zipfile.ZipFile) -> dict[int, dict]:
    """Je Platte: Gewicht, Objekte, Filamente (Farbe, Art, Gramm), Namen je label id aus Metadata/slice_info.config."""
    try:
        root = ElementTree.fromstring(zf.read("Metadata/slice_info.config"))
    except (KeyError, ElementTree.ParseError):
        return {}
    out = {}
    for plate in root.iter("plate"):
        meta = {m.get("key"): m.get("value") for m in plate.findall("metadata")}
        try:
            idx = int(meta.get("index") or 0)
        except ValueError:
            continue
        fils = []
        for f in plate.findall("filament"):
            try:
                fils.append({"t": int(f.get("id") or 1) - 1, "color": _hex(f.get("color")), "type": (f.get("type") or "")[:20],
                             "grams": float(f.get("used_g") or 0), "meters": float(f.get("used_m") or 0)})
            except ValueError:
                continue
        try:
            weight = float(meta.get("weight") or 0)
        except ValueError:
            weight = 0.0
        names = {}
        for o in plate.findall("object"):
            if (o.get("identify_id") or "").isdigit():
                names[int(o.get("identify_id"))] = (o.get("name") or "")[:60]
        out[idx] = {"weight": weight, "filaments": fils, "names": names,
                    "objects": [o.get("name") or "" for o in plate.findall("object") if o.get("skipped") != "true"][:50]}
    return out


def _hex(c: str | None) -> str:
    c = (c or "").strip()
    return c[:7].upper() if re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", c) else "#9AA0A6"


def build(path: str, weight_hint: float | None = None) -> tuple[dict, bytes]:
    """Datei lesen → (Metadaten, Binärdaten). Wirft ValueError, wenn nichts Druckbares darin steht."""
    info: dict = {}
    plate = 0
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            plates = _plates(zf)
            if not plates:
                raise ValueError("In der .3mf steckt kein G-Code – sie wurde nicht geschnitten.")
            slices = _slice_info(zf)
            plate = min(plates)
            if len(plates) > 1 and weight_hint:
                known = [i for i in plates if i in slices and slices[i]["weight"]]
                if known:
                    plate = min(known, key=lambda i: abs(slices[i]["weight"] - weight_hint))
            info = slices.get(plate, {})
            with zf.open(plates[plate]) as raw:
                paths, colours = parse(io.TextIOWrapper(raw, encoding="utf-8", errors="replace"))
    else:
        with open(path, encoding="utf-8", errors="replace") as f:
            paths, colours = parse(f)
    if not paths.points or not paths.z:
        raise ValueError("Keine Druckbahnen in der Datei gefunden.")

    used = sorted({c // 8 for c in paths.codes})
    by_t = {f["t"]: f for f in info.get("filaments", [])}
    tools = []
    for t in used:
        f = by_t.get(t, {})
        color = f.get("color") or (_hex(colours[t]) if t < len(colours) else "#9AA0A6")
        tools.append({"t": t, "color": color, "type": f.get("type", ""), "grams": f.get("grams", 0), "meters": f.get("meters", 0)})

    xs, ys = paths.xy[0::2], paths.xy[1::2]
    names = info.get("names", {})
    meta = {"layers": len(paths.z), "polys": len(paths.starts), "points": paths.points, "raw_points": paths.raw_points,
            "bbox": [min(xs) / 100, min(ys) / 100, 0.0, max(xs) / 100, max(ys) / 100, max(paths.z)],
            "z": [round(v, 3) for v in paths.z], "tools": tools, "kinds": KINDS, "plate": plate,
            "objects": info.get("objects", []), "bed": [256, 256], "sync": paths.sync, "total": paths.total,
            "timed": True, "format": FORMAT, "objs": [{"id": n, "name": names.get(n, "")} for n in paths.labels],
            "spans": {str(n): v for n, v in paths.spans.items()}}
    return meta, _pack(paths)


def _pack(p: Paths) -> bytes:
    arrays = [array("f", p.z), p.starts, p.xy, p.lens, p.layers, p.codes, p.objs, p.t]
    out = bytearray(b"PRV3" + struct.pack("<III", len(p.z), len(p.starts), p.points))
    for a in arrays:
        if sys.byteorder != "little":
            a = array(a.typecode, a)
            a.byteswap()
        out += a.tobytes()
        out += b"\0" * (-len(out) % 4)
    return bytes(out)
