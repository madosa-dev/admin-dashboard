"""Aufbau der Startseite: Kacheln liegen auf einem festen Raster (24 Spalten × 16 Zeilen, füllt den Bildschirm).
Im Bearbeiten-Modus lassen sie sich verschieben, in der Größe ändern, entfernen und wieder hinzufügen.

Gespeichert wird je Kachel {x, y, w, h} in Rasterschritten. Ohne gespeicherten Aufbau gilt eine Vorgabe,
die sich nach den eingeschalteten Kacheln richtet (Kalender links, der Rest in zwei Spalten)."""

from __future__ import annotations

from flask import abort, jsonify, request

from ... import storage
from . import DEFAULTS, STORE, bp

COLS, ROWS = 24, 16
# Kachel → (Bezeichnung, kleinste Größe in Rasterschritten)
TILES = {"month": ("Monatskalender", (6, 6)), "day": ("Tagesbild", (4, 4)), "calendar": ("Termine", (4, 3)), "home": ("Zuhause", (4, 2)),
         "waste": ("Müllabfuhr", (4, 2)), "birthdays": ("Geburtstage", (4, 2)), "draw": ("Pinnwand", (4, 3)),
         "shopping": ("Einkaufsliste", (4, 3)), "tasks": ("Aufgaben", (4, 3)), "wow": ("WoW Forever", (4, 2)),
         "photos": ("Foto", (3, 2))}
# Vorgabe: zwei Spalten neben dem Kalender, Höhe nach Gewicht
COLUMNS = (("day", "calendar", "home", "waste", "birthdays"), ("draw", "shopping", "tasks", "wow", "photos"))
WEIGHT = {"day": 6, "calendar": 6, "home": 5, "waste": 3, "birthdays": 2, "draw": 5, "shopping": 4, "tasks": 3, "wow": 2, "photos": 3}


def _share(total: int, keys: list[str]) -> list[int]:
    """Höhen für eine Spalte: nach Gewicht verteilt, keine unter ihrer Mindesthöhe, zusammen genau `total`."""
    mins = [TILES[k][1][1] for k in keys]
    weights = [WEIGHT[k] for k in keys]
    out = [max(m, round(total * w / sum(weights))) for m, w in zip(mins, weights)]
    while sum(out) != total:
        if sum(out) > total:
            i = max((i for i in range(len(out)) if out[i] > mins[i]), key=lambda i: out[i], default=None)
            if i is None:
                break
            out[i] -= 1
        else:
            out[max(range(len(out)), key=lambda i: weights[i] / out[i])] += 1
    return out


def default_layout(keys: list[str]) -> dict[str, dict]:
    """Vorgabe für die eingeschalteten Kacheln – füllt den Bildschirm ohne Lücken."""
    out: dict[str, dict] = {}
    side_x, side_w = 0, COLS
    if "month" in keys:
        out["month"] = {"x": 0, "y": 0, "w": COLS // 2, "h": ROWS}
        side_x, side_w = COLS // 2, COLS - COLS // 2
    cols = [[k for k in col if k in keys] for col in COLUMNS]
    for a, b in ((0, 1), (1, 0)):                      # eine Spalte leer: die andere aufteilen
        if not cols[a] and len(cols[b]) > 1:
            cols[a], cols[b] = cols[b][1::2], cols[b][::2]
    cols = [c for c in cols if c]
    if not cols:
        if "month" in out:
            out["month"]["w"] = COLS
        return out
    width = side_w // len(cols)
    for i, col in enumerate(cols):
        y = 0
        for k, h in zip(col, _share(ROWS, col)):
            out[k] = {"x": side_x + i * width, "y": y, "w": side_w - i * width if i == len(cols) - 1 else width, "h": h}
            y += h
    return out


def _box(key: str, raw) -> dict | None:
    """Gültiger Platz für eine Kachel oder None (unbekannte Kachel, keine Zahlen, außerhalb des Rasters, zu klein)."""
    if key not in TILES or not isinstance(raw, dict):
        return None
    try:
        b = {f: int(raw[f]) for f in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError):
        return None
    min_w, min_h = TILES[key][1]
    ok = b["x"] >= 0 and b["y"] >= 0 and b["w"] >= min_w and b["h"] >= min_h and b["x"] + b["w"] <= COLS and b["y"] + b["h"] <= ROWS
    return b if ok else None


def _hit(a: dict, b: dict) -> bool:
    return a["x"] < b["x"] + b["w"] and b["x"] < a["x"] + a["w"] and a["y"] < b["y"] + b["h"] and b["y"] < a["y"] + a["h"]


def _free(key: str, size: tuple[int, int], placed: dict[str, dict]) -> dict | None:
    """Erster freier Platz (zeilenweise von oben links); passt die Wunschgröße nicht, wird bis zur Mindestgröße verkleinert."""
    min_w, min_h = TILES[key][1]
    w, h = max(size[0], min_w), max(size[1], min_h)
    while True:
        for y in range(ROWS - h + 1):
            for x in range(COLS - w + 1):
                b = {"x": x, "y": y, "w": w, "h": h}
                if not any(_hit(b, p) for p in placed.values()):
                    return b
        if (w, h) == (min_w, min_h):
            return None
        w, h = max(min_w, w - 1), max(min_h, h - 1)


def layout(s: dict, show: dict[str, bool]) -> dict[str, dict]:
    """Platz jeder sichtbaren Kachel. Gespeicherte Plätze gelten; was neu dazukommt oder kollidiert, rückt auf den ersten freien Platz.
    Ist das Raster voll, bleibt eine neue Kachel weg, statt sich über andere zu legen."""
    keys = [k for k in TILES if show.get(k)]
    saved = s.get("layout") or {}
    preset = default_layout(keys)
    if not saved:
        return preset
    placed: dict[str, dict] = {}
    for k in keys:
        b = _box(k, saved.get(k))
        if b and not any(_hit(b, p) for p in placed.values()):
            placed[k] = b
    for k in keys:
        if k not in placed:
            want = preset.get(k, {"w": 6, "h": 4})
            b = _free(k, (want["w"], want["h"]), placed)
            if b:
                placed[k] = b
    return placed


def tiles_info(show: dict[str, bool], ready: dict[str, bool], preset: dict[str, dict]) -> list[dict]:
    """Für den Bearbeiten-Modus: alle Kacheln mit Namen, Mindestgröße, Wunschgröße und ob sie eingerichtet sind."""
    return [{"key": k, "name": name, "min": list(size), "shown": bool(show.get(k)), "ready": bool(ready.get(k)),
             "want": [preset.get(k, {}).get("w", 6), preset.get(k, {}).get("h", 4)]} for k, (name, size) in TILES.items()]


@bp.route("/layout", methods=["POST"])
def layout_save():
    """Aufbau aus dem Bearbeiten-Modus speichern: {"tiles": {Kachel: {x, y, w, h}}, "hidden": [Kacheln]}."""
    data = request.get_json(silent=True) or {}
    tiles, hidden = data.get("tiles"), data.get("hidden", [])
    if not isinstance(tiles, dict) or not isinstance(hidden, list) or not tiles:
        abort(400, "Kein Aufbau übermittelt.")
    boxes: dict[str, dict] = {}
    for key, raw in tiles.items():
        b = _box(key, raw)
        if not b:
            return jsonify({"error": "Eine Kachel liegt außerhalb des Rasters oder ist zu klein."}), 400
        if any(_hit(b, p) for p in boxes.values()):
            return jsonify({"error": "Kacheln überlappen sich."}), 400
        boxes[key] = b
    with storage.locked(STORE, DEFAULTS) as s:
        s["layout"] = boxes
        for key in boxes:
            s["widgets"][key] = True
        for key in hidden:                      # nur ausdrücklich entfernte ausschalten – nicht eingerichtete bleiben, wie sie sind
            if key in TILES and key not in boxes:
                s["widgets"][key] = False
    return jsonify({"ok": True})


@bp.route("/layout/reset", methods=["POST"])
def layout_reset():
    """Zurück zur Vorgabe (welche Kacheln eingeschaltet sind, bleibt)."""
    with storage.locked(STORE, DEFAULTS) as s:
        s.pop("layout", None)
    return jsonify({"ok": True})
