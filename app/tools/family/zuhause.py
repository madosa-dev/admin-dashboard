"""Kachel „Zuhause“: ausgewählte Geräte aus Home Assistant – Werte (Temperaturen …),
offene Fenster und Türen, Lichter und Schalter, Szenen und Skripte.

Am Tablet lässt sich nur schalten, was der Admin unter Familie → Einrichten ausgewählt hat,
und nur über feste Dienste (an/aus, Szene starten, Taste drücken)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from flask import abort, jsonify, request

from ... import cache, integrations
from ...integrations import IntegrationError
from ...integrations.homeassistant_api import ENTITY_ID
from . import bp, state

MAX_ENTITIES = 24
# Geräteart (Domain) → wie sie auf der Kachel erscheint
KINDS = {"sensor": "value", "climate": "value", "binary_sensor": "binary", "light": "toggle", "switch": "toggle",
         "input_boolean": "toggle", "fan": "toggle", "scene": "press", "script": "press", "button": "press",
         "input_button": "press"}
KIND_LABEL = {"sensor": "Sensor", "climate": "Heizung", "binary_sensor": "Melder", "light": "Licht", "switch": "Schalter",
              "input_boolean": "Schalter", "fan": "Lüfter", "scene": "Szene", "script": "Skript", "button": "Taste",
              "input_button": "Taste"}
KIND_ICON = {"light": "bulb", "switch": "power", "input_boolean": "power", "fan": "power"}
PRESS = {"scene": "turn_on", "script": "turn_on", "button": "press", "input_button": "press"}
OPENINGS = {"window", "door", "opening", "garage_door"}
BINARY_TEXT = {"motion": ("Bewegung", "ruhig"), "occupancy": ("belegt", "frei"), "presence": ("da", "weg"),
               "moisture": ("nass", "trocken"), "smoke": ("Rauch", "ok"), "gas": ("Gas", "ok"), "problem": ("Problem", "ok"),
               "battery": ("schwach", "ok"), "connectivity": ("verbunden", "getrennt"), "plug": ("eingesteckt", "ab"),
               "running": ("läuft", "fertig"), "lock": ("offen", "zu"), "safety": ("Gefahr", "ok")}
GONE = ("unavailable", "unknown", "none", "")


def selected(s: dict | None = None) -> list[dict]:
    return (s or state()).get("ha", [])


def _num(value, digits: int = 1) -> str | None:
    """Zahl in deutscher Schreibweise oder None, wenn es keine Zahl ist."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    if v != v or v in (float("inf"), float("-inf")):
        return None
    if abs(v) >= 100:
        digits = 0
    return f"{v:.{digits}f}".replace(".", ",")


def _value(st: dict) -> tuple[str, str]:
    """(Text, Zusatz) für einen Sensor oder eine Heizung."""
    attrs = st.get("attributes") or {}
    if st["entity_id"].startswith("climate."):
        cur, target = _num(attrs.get("current_temperature")), _num(attrs.get("temperature"))
        heating = st.get("state") not in ("off", *GONE)
        return (f"{cur}°" if cur else "–"), (f"Soll {target.removesuffix(',0')}°" if heating and target else "")
    unit = str(attrs.get("unit_of_measurement") or "")
    raw = st.get("state")
    if str(raw).lower() in GONE:
        return "–", ""
    num = _num(raw)
    if num is None:
        return str(raw)[:24], ""
    if unit in ("°C", "°F"):
        return f"{num}°", ""
    if num.endswith(",0"):
        num = num[:-2]
    return (f"{num} {unit}" if unit else num), ""


def _states(ids: tuple[str, ...]) -> dict[str, dict | None]:
    ha = integrations.homeassistant()
    with ThreadPoolExecutor(max_workers=min(8, len(ids))) as pool:
        return dict(zip(ids, pool.map(ha.state, ids)))


def home(s: dict | None = None) -> dict | None:
    """Stand für die Kachel: {"values": […], "openings": {"count", "open": [Namen]} | None, "controls": […], "error"}."""
    sel = selected(s)
    if not sel or not integrations.configured("homeassistant"):
        return None
    ids = tuple(e["id"] for e in sel)
    view = {"values": [], "openings": None, "controls": [], "error": None}
    try:
        # höchstens eine Minute lang alte Werte zeigen – ein „Fenster zu“ von vor Stunden wäre schlimmer als keins
        states = cache.cached("family:ha:" + ",".join(ids), 10, lambda: _states(ids), stale=60)
    except IntegrationError as e:
        view["error"] = str(e)
        return view
    openings, n_open = [], 0
    for e in sel:
        st = states.get(e["id"])
        domain = e["id"].split(".")[0]
        kind = KINDS.get(domain)
        attrs = (st or {}).get("attributes") or {}
        label = e.get("label") or str(attrs.get("friendly_name") or e["id"])
        raw = str((st or {}).get("state", "")).lower()
        gone = st is None or raw in GONE[:1]
        if kind == "value":
            text, sub = _value(st) if st else ("–", "")
            view["values"].append({"id": e["id"], "label": label, "text": text, "sub": sub, "dim": gone or text == "–"})
        elif kind == "binary":
            if attrs.get("device_class") in OPENINGS:
                if not gone:
                    n_open += 1
                    if raw == "on":
                        openings.append(label)
            else:
                on_text, off_text = BINARY_TEXT.get(attrs.get("device_class"), ("an", "aus"))
                view["values"].append({"id": e["id"], "label": label, "sub": "", "dim": gone,
                                       "text": "–" if gone or raw in GONE else (on_text if raw == "on" else off_text)})
        elif kind in ("toggle", "press"):
            view["controls"].append({"id": e["id"], "label": label, "kind": kind, "on": raw == "on" if kind == "toggle" else None,
                                     "icon": KIND_ICON.get(domain, "play"), "dim": gone})
    if n_open or openings:
        view["openings"] = {"count": n_open, "open": openings}
    return view


@bp.route("/zuhause/action", methods=["POST"])
def home_action():
    """Schalten vom Tablet: nur ausgewählte Geräte, nur an/aus bzw. auslösen."""
    s = state()
    eid = request.form.get("id", "")
    if eid not in {e["id"] for e in selected(s)}:
        abort(400, "Unbekanntes Gerät.")
    domain = eid.split(".")[0]
    kind = KINDS.get(domain)
    if kind not in ("toggle", "press"):
        abort(400, "Dieses Gerät lässt sich nicht schalten.")
    on = request.form.get("on") == "1"
    try:
        integrations.homeassistant().call(domain, ("turn_on" if on else "turn_off") if kind == "toggle" else PRESS[domain], eid)
    except IntegrationError as e:
        return jsonify({"error": str(e)}), 502
    view = home(s) or {}
    if kind == "toggle":            # Home Assistant meldet den neuen Zustand oft erst Sekunden später
        for c in view.get("controls", []):
            if c["id"] == eid:
                c["on"] = on
    cache.clear("family:ha:")       # die nächste Abfrage holt den echten Stand
    return jsonify(view)


def _all_entities() -> list[dict]:
    out = []
    for st in integrations.homeassistant().states():
        eid = str(st.get("entity_id", ""))
        domain = eid.split(".")[0]
        if domain not in KINDS or not ENTITY_ID.match(eid):
            continue
        attrs = st.get("attributes") or {}
        name = str(attrs.get("friendly_name") or eid)
        dc = attrs.get("device_class")
        kind = "Fenster/Tür" if domain == "binary_sensor" and dc in OPENINGS else (
            "Temperatur" if domain == "sensor" and dc == "temperature" else KIND_LABEL[domain])
        raw = str(st.get("state", ""))
        if KINDS[domain] == "value":
            shown = _value(st)[0]
        elif KINDS[domain] == "press":
            shown = ""
        else:
            words = {"on": "offen", "off": "zu"} if kind == "Fenster/Tür" else {"on": "an", "off": "aus"}
            shown = words.get(raw, "–" if raw.lower() in GONE else raw[:16])
        out.append({"id": eid, "name": name, "kind": kind, "state": shown, "gone": raw.lower() in GONE[:1],
                    "hay": f"{name} {eid} {kind}".lower()})
    return out


@bp.route("/zuhause/entities")
def home_entities():
    """Suche über alle passenden Geräte (nur Admin, fürs Einrichten)."""
    words = request.args.get("q", "").lower().split()
    if not words or len("".join(words)) < 2:
        return jsonify([])
    try:
        everything = cache.cached("family:ha-all", 120, _all_entities)
    except IntegrationError as e:
        return jsonify({"error": str(e)}), 502
    hits = [e for e in everything if all(w in e["hay"] for w in words)]
    hits.sort(key=lambda e: (e["gone"], e["name"].lower()))
    return jsonify([{k: e[k] for k in ("id", "name", "kind", "state")} for e in hits[:40]])


def parse_selection(ids: list[str], labels: list[str]) -> list[dict]:
    """Auswahl aus dem Einrichten-Formular: nur gültige Kennungen bekannter Gerätearten, jede einmal."""
    out, seen = [], set()
    for i, eid in enumerate(ids):
        eid = eid.strip()
        if ENTITY_ID.match(eid) and eid.split(".")[0] in KINDS and eid not in seen:
            seen.add(eid)
            out.append({"id": eid, "label": (labels[i] if i < len(labels) else "").strip()[:40]})
    return out[:MAX_ENTITIES]


def names(s: dict | None = None) -> dict[str, str]:
    """Namen der ausgewählten Geräte aus Home Assistant (für die Platzhalter beim Einrichten)."""
    ids = tuple(e["id"] for e in selected(s))
    if not ids:
        return {}
    try:
        states = cache.cached("family:ha:" + ",".join(ids), 10, lambda: _states(ids), stale=60)
    except IntegrationError:
        return {}
    return {i: str(((st or {}).get("attributes") or {}).get("friendly_name") or "") for i, st in states.items()}
