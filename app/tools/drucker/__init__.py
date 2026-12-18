"""3D-Drucker (Bambu Lab, z. B. P1S) – nur für den Admin.

Status, Fortschritt, Temperaturen, AMS, Kamera, Vorschaubild und Licht kommen aus Home Assistant (Integration
„Bambu Lab“ / ha-bambulab). Das Dashboard baut dafür keine eigene Verbindung zum Drucker auf: Der P1S erlaubt nur eine
Kamera-Verbindung und wenige MQTT-Verbindungen, die hält Home Assistant.

Nur für die 3D-Ansicht holt das Dashboard je Druckauftrag einmal die Druckdatei per FTPS von der SD-Karte (LAN-Zugangscode
unter Einstellungen), zerlegt den G-Code in Bahnen (gcode.py) und legt sie unter <Datenverzeichnis>/drucker ab.
Der Browser zeichnet sie mit WebGL (static/drucker-3d.js): gedruckte Schichten in Filamentfarbe, die aktuelle markiert,
der Rest durchscheinend.

Düsenposition im laufenden Druck: Der Drucker meldet keine Position, nur Schicht, Fortschritt in ganzen Prozent und Restzeit
in Minuten. Diese Werte setzt er an den M73-Marken der Druckdatei – Home Assistant kennt also über „last_changed“ den
Zeitpunkt, an dem der Drucker eine bekannte Stelle der Datei erreicht hat. Von der zuletzt gemeldeten Marke aus wird mit dem
Fahrplan aus gcode.py weitergerechnet, das Tempo aus den Abständen der letzten Marken (siehe estimate()). Mit echten Drucken
gemessen liegt das im Schnitt etwa 1 s neben der Wahrheit.

Übersprungene Objekte: Home Assistant meldet sie („Übersprungene Objekte“, label ids). Das Dashboard merkt sich je Objekt die
Fahrplan-Zeit, zu der es übersprungen wurde (skip_from()): Bis dahin ist es gedruckt, danach fehlt es. Die Blöcke des Objekts
ab diesem Zeitpunkt lässt der Drucker aus – die Schätzung rechnet sie heraus (Warp), die 3D-Ansicht zeigt sie als übersprungen.
"""

from __future__ import annotations

import bisect
import gzip
import hashlib
import itertools
import json
import logging
import os
import re
import threading
import time
import zipfile
from datetime import datetime

from flask import Blueprint, Response, abort, flash, jsonify, redirect, render_template, request, send_file, url_for

from ... import cache, integrations, storage
from ...integrations import IntegrationError
from .. import Tool
from . import gcode

bp = Blueprint("drucker", __name__)
log = logging.getLogger("drucker")
STORE = "drucker"
DEFAULTS = {"found": {}, "model": {}, "last": {}, "skip": {}}
REDISCOVER = 6 * 3600              # so oft die Geräte in Home Assistant neu suchen
RETRY_NONE = 300                   # kein Drucker in Home Assistant: so oft neu suchen
RETRY_LOST, LOST_WINDOW = 30, 600  # war er eben noch da (HA startet neu): 10 Minuten lang alle 30 s nachsehen
KEEP_MODELS = 4                    # so viele 3D-Modelle bleiben auf der Platte
RETRY = [120, 600, 3600]           # Wartezeit nach dem 1., 2., 3. Fehlschlag beim Holen der Druckdatei, danach nur per Knopf
KEY = re.compile(r"^[0-9a-f]{16}$")

# Geräte der Integration: Schlüssel → (Domain, Endungen der entity_id auf Deutsch, Englisch …)
ENTITIES = {
    "progress": ("sensor", "druckfortschritt", "print_progress"),
    "layer": ("sensor", "aktuelle_schicht", "current_layer"),
    "layers": ("sensor", "gesamtzahl_der_schichten", "total_layer_count"),
    "remaining": ("sensor", "verbleibende_zeit", "remaining_time"),
    "end": ("sensor", "endzeit", "end_time"),
    "start": ("sensor", "startzeit", "start_time"),
    "status": ("sensor", "druckstatus", "print_status"),
    "stage": ("sensor", "aktueller_arbeitsschritt", "current_stage"),
    "task": ("sensor", "name_der_aufgabe", "task_name"),
    "file": ("sensor", "gcode_dateiname", "gcode_filename"),
    "nozzle": ("sensor", "temperatur_der_duse", "nozzle_temperature"),
    "nozzle_target": ("sensor", "zieltemperatur_der_duse", "nozzle_target_temperature"),
    "bed": ("sensor", "druckbetttemperatur", "bed_temperature"),
    "bed_target": ("sensor", "zieltemperatur_vom_druckbett", "bed_target_temperature"),
    "weight": ("sensor", "gewicht_des_drucks", "print_weight"),
    "length": ("sensor", "drucklange", "print_length"),
    "plate": ("sensor", "druckbett_typ", "print_bed_type", "bed_type"),
    "nozzle_size": ("sensor", "dusengrosse", "nozzle_size"),
    "nozzle_type": ("sensor", "dusentyp", "nozzle_type"),
    "speed": ("sensor", "geschwindigkeitsprofil", "speed_profile"),
    "ip": ("sensor", "ip_adresse", "ip_address"),
    "name": ("sensor", "name_des_druckers", "printer_name"),
    "objects": ("sensor", "druckbare_objekte", "printable_objects"),
    "skipped": ("sensor", "ubersprungene_objekte", "skipped_objects"),
    "external": ("sensor", "externalspool_externe_spule", "externalspool_external_spool"),
    "online": ("binary_sensor", "online"),
    "hms": ("binary_sensor", "hms_fehler", "hms_errors"),
    "print_error": ("binary_sensor", "druckfehler", "print_error"),
    "camera": ("camera", "kamera", "camera"),
    "camera_on": ("switch", "kamera_aktivieren", "enable_camera", "camera_enabled"),
    "cover": ("image", "titelbild", "cover_image"),
    "light": ("light", "druckraumbeleuchtung", "chamber_light"),
}
KEYS = ",".join(ENTITIES)          # ändert sich die Liste (neue Version), wird gleich neu gesucht statt erst nach 6 h
PROGRESS_SUFFIXES = ("druckfortschritt", "print_progress")
AMS_INFO = {"humidity": ("luftfeuchtigkeit", "humidity"), "humidity_index": ("index_der_luftfeuchtigkeit", "humidity_index"),
            "temp": ("temperatur", "temperature")}

STATUS = {"running": ("Druckt", "ok"), "pause": ("Pausiert", "warn"), "prepare": ("Bereitet vor", "ok"), "init": ("Startet", "ok"),
          "slicing": ("Bereitet vor", "ok"), "finish": ("Fertig", "ok"), "failed": ("Abgebrochen", "err"), "idle": ("Bereit", ""),
          "offline": ("Aus", "off"), "unknown": ("Unbekannt", "")}
ACTIVE = {"running", "pause", "prepare", "init", "slicing"}
STAGES = {
    "printing": "Druckt", "idle": "Bereit", "offline": "Aus", "auto_bed_leveling": "Bett wird vermessen",
    "heatbed_preheating": "Bett heizt", "heating_hotend": "Düse heizt", "sweeping_xy_mech_mode": "Achsen werden geprüft",
    "changing_filament": "Filament wird gewechselt", "filament_loading": "Filament wird geladen",
    "filament_unloading": "Filament wird entladen", "calibrating_extrusion": "Extrusion wird kalibriert",
    "calibrating_extrusion_flow": "Fluss wird kalibriert", "scanning_bed_surface": "Druckbett wird gescannt",
    "inspecting_first_layer": "Erste Schicht wird geprüft", "identifying_build_plate_type": "Druckplatte wird erkannt",
    "calibrating_micro_lidar": "Lidar wird kalibriert", "homing_toolhead": "Druckkopf fährt in Grundstellung",
    "cleaning_nozzle_tip": "Düse wird gereinigt", "checking_extruder_temperature": "Düsentemperatur wird geprüft",
    "calibrating_motor_noise": "Motorgeräusch wird kalibriert", "cooling_chamber": "Druckraum kühlt",
    "m400_pause": "Pause (G-Code)", "paused_user_gcode": "Pause (G-Code)", "paused_user": "Pause (von Hand)",
    "paused_filament_runout": "Pause: Filament leer", "paused_front_cover_falling": "Pause: Frontabdeckung gefallen",
    "paused_nozzle_temperature_malfunction": "Pause: Düsentemperatur gestört",
    "paused_heat_bed_temperature_malfunction": "Pause: Betttemperatur gestört", "paused_skipped_step": "Pause: Schrittverlust",
    "paused_ams_lost": "Pause: AMS getrennt", "paused_low_fan_speed_heat_break": "Pause: Hotend-Lüfter zu langsam",
    "paused_chamber_temperature_control_error": "Pause: Druckraum-Temperatur", "paused_cutter_error": "Pause: Schneider klemmt",
    "paused_first_layer_error": "Pause: erste Schicht fehlerhaft", "paused_nozzle_clog": "Pause: Düse verstopft",
    "paused_nozzle_filament_covered_detected": "Pause: Düse verklebt",
}
PLATES = {"supertack_plate": "SuperTack", "textured_plate": "Strukturierte PEI", "cool_plate": "Cool Plate",
          "eng_plate": "Engineering Plate", "hot_plate": "High Temp Plate", "none": ""}
NOZZLES = {"hardened_steel": "gehärteter Stahl", "stainless_steel": "Edelstahl", "brass": "Messing"}
SPEEDS = {"silent": "Leise", "standard": "Standard", "sport": "Sport", "ludicrous": "Ludicrous"}
GONE = ("unavailable", "unknown", "", None)


def settings() -> dict:
    return storage.load(STORE, DEFAULTS)


def model_dir():
    d = storage.DATA_DIR / "drucker"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- Geräte in Home Assistant finden ------------------------------------------------------------

def discover(ha) -> dict:
    """Drucker an seinem Sensor „Druckfortschritt“ erkennen und alle Geräte mit demselben Präfix zuordnen."""
    ids = [s.get("entity_id", "") for s in ha.states()]
    prefixes = sorted({e.split(".", 1)[1][:-len(suf) - 1] for e in ids if e.startswith("sensor.")
                       for suf in PROGRESS_SUFFIXES if e.endswith("_" + suf)})
    if not prefixes:
        return {"found": time.time()}
    prefix = prefixes[0]
    rest = {e: e.split(".", 1)[1][len(prefix) + 1:] for e in ids if "." in e and e.split(".", 1)[1].startswith(prefix + "_")}
    ents = {}
    for key, (domain, *names) in ENTITIES.items():
        for name in names:                                     # Reihenfolge der Namen zählt (deutsch zuerst)
            hit = next((e for e, r in rest.items() if r == name and e.startswith(domain + ".")), None)
            if hit:
                ents[key] = hit
                break
    ams: dict[str, dict] = {}
    for e, r in sorted(rest.items()):
        m = re.fullmatch(r"ams_(\d+)_(.+)", r)
        if not m or not e.startswith("sensor."):
            continue
        unit = ams.setdefault(m.group(1), {"slots": {}})
        slot = re.fullmatch(r"(?:slot|tray)_(\d+)", m.group(2))
        if slot:
            unit["slots"][slot.group(1)] = e
        for k, names in AMS_INFO.items():
            if m.group(2) in names:
                unit[k] = e
    return {"prefix": prefix, "entities": ents, "ams": {u: v for u, v in ams.items() if v["slots"]},
            "found": time.time(), "more": prefixes[1:], "keys": KEYS}


def _found(ha, force: bool = False) -> dict:
    f = settings().get("found") or {}
    if force or not f or time.time() - f.get("found", 0) > REDISCOVER or (f.get("prefix") and f.get("keys") != KEYS):
        before, f = f, discover(ha)
        if not f.get("prefix"):
            # war er eben noch da (Home Assistant startet neu, Integration lädt noch), bald wieder nachsehen
            f["lost"] = before.get("lost") or (time.time() if before.get("prefix") else 0)
        with storage.locked(STORE, DEFAULTS) as s:
            s["found"] = f
    return f


def _ams_ids(found: dict) -> list[str]:
    return [e for u in found.get("ams", {}).values() for e in [*u["slots"].values(), *(u.get(k) for k in AMS_INFO)] if e]


# --- Zustand zusammenstellen ----------------------------------------------------------------------

def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _epoch(v):
    if v in GONE:
        return None
    try:
        return datetime.fromisoformat(str(v)).timestamp()
    except ValueError:
        return None


def clean_task(name: str) -> str:
    """„checked-<uuid>-halter-v5.3mf“ → „halter-v5“."""
    name = re.sub(r"^checked-[0-9a-fA-F-]{36}-", "", (name or "").strip())
    return re.sub(r"(\.gcode)?(\.3mf)?$", "", name, flags=re.I)


def _hex(c) -> str | None:
    c = str(c or "")
    return c[:7].upper() if re.fullmatch(r"#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?", c) else None


def collect() -> dict:
    """Alles für Seite und Übersicht aus Home Assistant – höchstens alle 4 s neu."""
    return cache.cached("drucker:state", 4, _collect, stale=30)


def _collect() -> dict:
    ha = integrations.homeassistant()
    found = _found(ha)
    if not found.get("prefix"):
        # kein Drucker bekannt: alle 5 Minuten neu suchen – war er gerade noch da, die ersten 10 Minuten alle 30 s
        again = RETRY_LOST if time.time() - found.get("lost", 0) < LOST_WINDOW else RETRY_NONE
        found = _found(ha, force=time.time() - found.get("found", 0) > again)
        if not found.get("prefix"):
            return {"found": False, "now": time.time()}
    ents = found["entities"]
    st = ha.states_of(list(ents.values()) + _ams_ids(found))
    if ents.get("progress") and ents["progress"] not in st:      # umbenannt, Integration neu eingerichtet oder HA startet gerade
        found = _found(ha, force=True)
        if not found.get("prefix"):
            return {"found": False, "now": time.time()}
        ents = found["entities"]
        st = ha.states_of(list(ents.values()) + _ams_ids(found))

    def raw(key):
        s = st.get(ents.get(key, ""))
        return s.get("state") if s else None

    def val(key):
        v = raw(key)
        return None if v in GONE else v

    def attrs(key) -> dict:
        s = st.get(ents.get(key, ""))
        return (s or {}).get("attributes") or {}

    def changed(key):
        s = st.get(ents.get(key, ""))
        return _epoch((s or {}).get("last_changed"))

    now = time.time()
    status = (val("status") or "unknown").lower()
    online = raw("online") != "off" and status != "offline"
    if not online:
        status = "offline"
    label, tone = STATUS.get(status, (status.capitalize(), ""))
    stage = (val("stage") or "").lower()
    end, start = _epoch(val("end")), _epoch(val("start"))
    remaining = None
    if status in ACTIVE:
        if end and end > now:
            remaining = end - now
        elif _num(val("remaining")) is not None:
            unit = str(attrs("remaining").get("unit_of_measurement") or "h")
            remaining = _num(val("remaining")) * {"h": 3600, "min": 60, "s": 1, "d": 86400}.get(unit, 3600)

    file = val("file") or ""
    task = clean_task(val("task") or file)
    errors = []
    if raw("hms") == "on":
        errors += [str(v)[:300] for k, v in attrs("hms").items() if str(k).endswith("-Error") and v]
        errors = errors or ["Der Drucker meldet einen Fehler (HMS)."]
    if raw("print_error") == "on":
        msg = attrs("print_error").get("error") or attrs("print_error").get("Error")
        errors.append(str(msg)[:300] if msg else "Der Druck meldet einen Fehler.")

    ams = []
    for unit, u in sorted(found.get("ams", {}).items(), key=lambda x: int(x[0])):
        slots = []
        for n, e in sorted(u["slots"].items(), key=lambda x: int(x[0])):
            s = st.get(e) or {}
            a = s.get("attributes") or {}
            empty = bool(a.get("empty")) or s.get("state") in ("Empty", "Leer", None, "unavailable")
            remain = a.get("remain")
            slots.append({"n": int(n), "name": "" if empty else str(s.get("state") or "")[:40], "type": str(a.get("type") or "")[:12],
                          "color": None if empty else _hex(a.get("color")), "empty": empty, "active": bool(a.get("active")),
                          "remain": remain if isinstance(remain, (int, float)) and remain >= 0 and a.get("remain_enabled", True) else None})
        hum = st.get(u.get("humidity", "")) or {}
        idx = st.get(u.get("humidity_index", "")) or {}
        temp = st.get(u.get("temp", "")) or {}
        ams.append({"unit": int(unit), "slots": slots, "humidity": _num(hum.get("state")),
                    "humidity_index": _num(idx.get("state")), "temp": _num(temp.get("state"))})
    ext = None
    if ents.get("external"):
        s = st.get(ents["external"]) or {}
        a = s.get("attributes") or {}
        if s and s.get("state") not in ("Empty", "Leer", *GONE):
            ext = {"name": str(s.get("state"))[:40], "type": str(a.get("type") or "")[:12], "color": _hex(a.get("color")),
                   "active": bool(a.get("active"))}

    cam_state = raw("camera")
    objects = attrs("objects").get("objects")
    skipped = attrs("skipped").get("objects") if raw("skipped") not in GONE else None
    skipped = sorted({int(i) for i in skipped if str(i).isdigit()}) if isinstance(skipped, list) else []
    names = objects if isinstance(objects, dict) else {}
    d = {
        "found": True, "now": now, "online": online, "status": status, "label": label, "tone": tone,
        "stage": stage, "stage_label": STAGES.get(stage, stage.replace("_", " ").capitalize()) if stage else "",
        "active": status in ACTIVE, "progress": _num(val("progress")), "layer": int(_num(val("layer")) or 0),
        "layers": int(_num(val("layers")) or 0), "start": start, "end": end, "remaining": remaining,
        "task": task, "file": file, "name": val("name") or found["prefix"].upper(),
        "nozzle": (_num(val("nozzle")), _num(val("nozzle_target"))), "bed": (_num(val("bed")), _num(val("bed_target"))),
        "weight": _num(val("weight")), "length": _num(val("length")),
        "plate": PLATES.get(val("plate") or "", val("plate") or ""), "nozzle_size": _num(val("nozzle_size")),
        "nozzle_type": NOZZLES.get(val("nozzle_type") or "", (val("nozzle_type") or "").replace("_", " ")),
        "speed": SPEEDS.get(val("speed") or "", val("speed") or ""), "ip": val("ip") or "",
        "objects": [str(o)[:60] for o in objects.values()][:20] if isinstance(objects, dict) else [],
        "light": raw("light") if ents.get("light") and raw("light") in ("on", "off") else None,
        "camera": bool(ents.get("camera")) and cam_state not in GONE and raw("camera_on") != "off" and online,
        "camera_off": raw("camera_on") == "off", "cover": val("cover") if ents.get("cover") else None,
        "ams": ams, "external": ext, "errors": errors, "more": found.get("more", []),
        "speed_key": (val("speed") or "").lower(), "marks": _marks(val, attrs, changed), "status_since": changed("status"),
        "skipped": skipped, "skipped_at": changed("skipped"),
        "skipped_names": [str(names.get(str(i)) or f"Objekt {i}").removesuffix(".stl")[:60] for i in skipped][:20],
        "object_count": len(names),
    }
    d["model_key"] = hashlib.sha1(f"{file}|{val('start') or ''}".encode()).hexdigest()[:16] if file else ""
    return d


def _marks(val, attrs, changed) -> dict:
    """Was der Drucker zuletzt an M73-Werten gemeldet hat, mit dem Zeitpunkt der Änderung: {"l"|"p"|"r": (Wert, Zeit)}."""
    out = {}
    for kind, key in (("l", "layer"), ("p", "progress"), ("r", "remaining")):
        v, t = _num(val(key)), changed(key)
        if v is None or t is None:
            continue
        if kind == "r":                                   # Restzeit kommt in Stunden (manchmal Minuten) – der Drucker zählt Minuten
            unit = str(attrs(key).get("unit_of_measurement") or "h")
            v = v * {"h": 60, "min": 1, "s": 1 / 60, "d": 1440}.get(unit, 60)
        out[kind] = (int(round(v)), t)
    return out


def summary_of(d: dict) -> tuple[str, str]:
    if not d.get("found"):
        return "Noch kein Drucker in Home Assistant gefunden", "idle"
    if d["errors"]:
        return f"{d['label']} · Fehler: {d['errors'][0][:60]}", "err"
    if d["status"] == "offline":
        return "Aus", "idle"
    if d["active"]:
        parts = [d["label"]]
        if d["progress"] is not None:
            parts.append(f"{d['progress']:.0f} %")
        if d["end"] and d["status"] == "running":
            parts.append("fertig " + datetime.fromtimestamp(d["end"]).strftime("%H:%M"))
        return " · ".join(parts), "warn" if d["status"] == "pause" else "ok"
    if d["status"] == "finish":
        return f"Fertig · {d['task'][:40]}" if d["task"] else "Fertig", "ok"
    if d["status"] == "failed":
        return "Letzter Druck abgebrochen", ""
    return d["label"], "ok"


def _remember(d: dict) -> None:
    text, tone = summary_of(d)
    s = settings()
    if s.get("last", {}).get("text") != text or time.time() - s.get("last", {}).get("ts", 0) > 300:
        with storage.locked(STORE, DEFAULTS) as s:
            s["last"] = {"text": text, "tone": tone, "ts": time.time()}


def summary():
    if not integrations.configured("homeassistant"):
        return "Braucht Home Assistant"
    last = settings().get("last") or {}
    if not last:
        return "Noch nicht geprüft"
    if time.time() - last.get("ts", 0) > 900:
        return "Home Assistant antwortet nicht", "warn"
    return last["text"], last.get("tone", "")


# --- 3D-Modell: Druckdatei holen und zerlegen ---------------------------------------------------------

_fetch_lock = threading.Lock()


def _model_files(key: str):
    d = model_dir()
    return d / f"{key}.json", d / f"{key}.bin.gz"


def model_meta(key: str) -> dict | None:
    if not KEY.match(key or ""):
        return None
    meta, blob = _model_files(key)
    if not (meta.exists() and blob.exists()):
        return None
    try:
        return json.loads(meta.read_text())
    except (OSError, ValueError):
        return None


def _set_model(**kw) -> None:
    with storage.locked(STORE, DEFAULTS) as s:
        m = s["model"] if s["model"].get("key") == kw.get("key") else {"tries": 0}
        m.update(kw, ts=time.time())
        s["model"] = m


def model_state(d: dict) -> dict:
    """Was die Seite zur 3D-Ansicht sagen soll: ready, loading, wait, error, no_code, none.

    Ein Modell in älterem Format bleibt „ready“, bis das neue da ist (ver ändert sich dann, die Seite lädt neu)."""
    key = d.get("model_key")
    if not key:
        return {"state": "none"}
    meta = model_meta(key)
    if meta:
        return {"state": "ready", "key": key, "ver": int(meta.get("made") or 0)}
    if not integrations.configured("bambu"):
        return {"state": "no_code"}
    m = settings().get("model") or {}
    if m.get("key") == key and m.get("state") in ("loading", "error"):
        if m["state"] == "loading" and time.time() - m.get("ts", 0) > 600:
            return {"state": "error", "key": key, "message": "Laden hängt – wird neu versucht."}
        return {"state": m["state"], "key": key, "message": m.get("error", "")}
    if d.get("status") in ("prepare", "init", "slicing"):
        return {"state": "wait", "key": key}
    return {"state": "loading", "key": key}


def ensure_model(d: dict, background: bool = True) -> None:
    """Druckdatei des aktuellen Auftrags holen, wenn sie noch fehlt (nicht während der Drucker vorbereitet)."""
    key = d.get("model_key")
    if not key or not integrations.configured("bambu") or d.get("status") in ("offline", "prepare", "init", "slicing"):
        return
    meta = model_meta(key)
    if meta and meta.get("format", 0) >= gcode.FORMAT:
        return                                             # älteres Format (ohne Objekte): neu holen, das alte bleibt bis dahin
    m = settings().get("model") or {}
    if m.get("key") == key:
        if m.get("state") == "loading" and time.time() - m.get("ts", 0) < 600:
            return
        if m.get("state") == "error":
            tries = max(1, m.get("tries", 1))
            if tries > len(RETRY) or time.time() - m.get("ts", 0) < RETRY[tries - 1]:
                return                                     # nach drei Fehlschlägen nur noch per Knopf „Erneut versuchen“
    if background:
        threading.Thread(target=fetch_model, args=(d,), name="drucker:modell", daemon=True).start()
    else:
        fetch_model(d)


def fetch_model(d: dict) -> None:
    if not _fetch_lock.acquire(blocking=False):
        return
    key = d["model_key"]
    tmp = model_dir() / f"{key}.download"
    try:
        m = settings().get("model") or {}
        tries = (m.get("tries", 0) if m.get("key") == key else 0) + 1
        _set_model(key=key, state="loading", task=d.get("task", ""), tries=tries, error="")
        file = d.get("file") or ""
        names = list(dict.fromkeys(n for n in (file, os.path.basename(file), f"{d.get('task')}.3mf", f"{d.get('task')}.gcode.3mf")
                                   if n and n != ".3mf"))
        t0 = time.time()
        with integrations.bambu(d.get("ip", "")) as ftp:
            path = ftp.find(names, contains=d.get("task", ""))
            if not path:
                raise IntegrationError(f"Druckdatei „{file[:80]}“ nicht auf der SD-Karte gefunden (gesucht in /cache, / und /model).")
            size = ftp.download(path, str(tmp))
        t1 = time.time()
        meta, blob = gcode.build(str(tmp), d.get("weight"))
        meta.update(key=key, task=d.get("task", ""), file=os.path.basename(path), size=size, made=time.time(),
                    took={"download": round(t1 - t0, 1), "parse": round(time.time() - t1, 1)})
        meta_path, blob_path = _model_files(key)
        part = blob_path.with_suffix(".part")
        with gzip.open(part, "wb", compresslevel=6) as f:
            f.write(blob)
        os.replace(part, blob_path)
        part = meta_path.with_suffix(".part")
        part.write_text(json.dumps(meta, ensure_ascii=False))
        os.replace(part, meta_path)
        _set_model(key=key, state="ready", tries=0)
        log.info("3D-Modell %s: %s, %d Schichten, %d Punkte, %.1f MB in %.1f s + %.1f s", key, meta["file"], meta["layers"],
                 meta["points"], size / 1048576, *meta["took"].values())
        _cleanup()
    except (IntegrationError, ValueError, zipfile.BadZipFile, OSError, UnicodeError) as e:
        log.warning("3D-Modell %s: %s", key, e)
        _set_model(key=key, state="error", error=str(e)[:300])
    finally:
        tmp.unlink(missing_ok=True)
        _fetch_lock.release()


def _cleanup() -> None:
    metas = sorted(model_dir().glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in metas[KEEP_MODELS:]:
        old.unlink(missing_ok=True)
        old.with_name(old.stem + ".bin.gz").unlink(missing_ok=True)
    for stray in model_dir().glob("*.download"):
        if time.time() - stray.stat().st_mtime > 3600:
            stray.unlink(missing_ok=True)


def forget_failures() -> None:
    """Nach neuem Zugangscode: Fehlschläge vergessen, damit es gleich wieder versucht wird."""
    with storage.locked(STORE, DEFAULTS) as s:
        if s["model"].get("state") == "error":
            s["model"] = {}


def test_ftp() -> str:
    """Für „Speichern & testen“: am Drucker anmelden und die SD-Karte lesen."""
    ip = ""
    if integrations.configured("homeassistant"):
        try:
            ip = collect().get("ip", "")
        except IntegrationError:
            pass
    with integrations.bambu(ip) as ftp:
        host = ftp.host
        n = len(ftp.listdir("/cache")) + len(ftp.listdir("/"))
    return f"Drucker {host} verbunden – SD-Karte lesbar ({n} Einträge). Die 3D-Ansicht holt ab jetzt die Druckdateien."


_ha_down = False                   # Home Assistant war beim letzten Lauf nicht erreichbar (nur einmal ins Protokoll)


def check_job() -> None:
    """Jede Minute: Zustand für die Übersicht merken und die Druckdatei holen, wenn ein neuer Auftrag läuft."""
    global _ha_down
    if not integrations.configured("homeassistant"):
        return
    try:
        d = collect()
    except IntegrationError as e:
        # Home Assistant startet neu oder ist kurz weg: einmal melden, nicht jede Minute einen Absturzbericht schreiben
        if not _ha_down:
            log.warning("Home Assistant antwortet nicht – der Drucker wird solange nicht geprüft: %s", e)
        _ha_down = True
        return
    if _ha_down:
        log.info("Home Assistant antwortet wieder.")
        _ha_down = False
    _remember(d)
    if d.get("found"):
        _observe(d)
        ensure_model(d, background=False)
        if d.get("skipped"):
            skip_from(d, model_meta(d.get("model_key", "")))     # Zeitpunkt gleich merken, auch wenn niemand zusieht


# --- Düsenposition schätzen ---------------------------------------------------------------------------

RATE_WINDOW = 120                  # s: Tempo aus den Marken der letzten zwei Minuten
REPORT_GAP = 1.5                   # s: der P1S meldet etwa alle 2 s – so weit darf die Schätzung über die nächste Marke hinaus
SPEED_PRIOR = {"silent": 0.55, "standard": 1.0, "sport": 1.15, "ludicrous": 1.4}   # bis genug Marken da sind
_seen: dict = {"key": None, "marks": {}}               # früheste Zeit je (Art, Wert) des laufenden Auftrags
_seen_lock = threading.Lock()


def _lookup(meta: dict) -> dict:
    """{"p": {Wert: Fahrplan-Zeit}, …} aus den Metadaten (erstes Vorkommen je Wert)."""
    return {k: {int(v): float(g) for v, g in meta.get("sync", {}).get(k, [])} for k in ("l", "p", "r")}


def _next(table: dict, kind: str, value: int) -> float | None:
    """Fahrplan-Zeit der nächsten Marke dieser Art – vorher kann der Drucker nicht dort sein (Restzeit zählt abwärts)."""
    gs = [g for v, g in table.items() if (v < value if kind == "r" else v > value)]
    return min(gs) if gs else None


class Warp:
    """Fahrplan-Zeit ↔ Zeit, die der Drucker wirklich fährt: ohne die Stücke (gaps), die er auslässt (übersprungene Objekte)."""

    def __init__(self, gaps: list | None = None) -> None:
        gaps = gaps or []
        self.gaps = gaps
        self.a = [a for a, _ in gaps]
        self.cum = list(itertools.accumulate((b - a for a, b in gaps), initial=0.0))   # Länge aller Lücken davor
        self.ea = [a - c for a, c in zip(self.a, self.cum)]                          # Lückenanfang in gefahrener Zeit

    def eff(self, g: float) -> float:
        i = bisect.bisect_right(self.a, g)
        if not i:
            return g
        a, b = self.gaps[i - 1]
        return g - self.cum[i - 1] - (min(g, b) - a)

    def raw(self, e: float) -> float:
        """Fahrplan-Zeit zu gefahrener Zeit e – genau am Anfang einer Lücke schon dahinter."""
        return e + self.cum[bisect.bisect_right(self.ea, e)] if self.gaps else e


def skip_gaps(meta: dict, skips: dict) -> list[tuple[float, float]]:
    """Fahrplan-Stücke, die der Drucker auslässt: Blöcke übersprungener Objekte ab ihrem Zeitpunkt, sortiert und verschmolzen."""
    spans = meta.get("spans") or {}
    parts = sorted((max(a, f), b) for i, f in skips.items() for a, b in spans.get(str(i), []) if b > max(a, f))
    out: list[list[float]] = []
    for a, b in parts:
        if out and a <= out[-1][1] + 0.01:                 # Blöcke direkt nacheinander (Objekt an Objekt): eine Lücke
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return [(a, b) for a, b in out]


def estimate(meta: dict, marks: dict, seen: dict, now: float, speed: str = "standard", paused_at: float | None = None,
             warp: Warp | None = None):
    """Geschätzte Fahrplan-Zeit der Düse → {"g", "k", "hi"} oder None.

    marks: zuletzt gemeldete Werte {"l"|"p"|"r": (Wert, Zeit)}; seen: {(Art, Wert): früheste Zeit} aus diesem Auftrag.
    g = Fahrplan-Zeit jetzt, k = Fahrplan-Sekunden je echter Sekunde, hi = weiter kann die Düse noch nicht sein.
    warp: übersprungene Stücke – Tempo und Weiterrechnen in der Zeit, die der Drucker wirklich fährt.

    Weitergerechnet wird von der jüngsten Marke (nicht von der „weitesten“: nach einer Pause, die keine Datei kennt, wäre
    eine ältere Marke zu weit vorn). Restminuten gelten nur bei Standard-Tempo – bei anderen rechnet der Drucker sie um."""
    w = warp or Warp()
    table = _lookup(meta)
    kinds = ("l", "p", "r") if speed in ("standard", "") else ("l", "p")
    anchors, lo, hi = [], 0.0, float(meta.get("total") or 0)
    for kind in kinds:
        if kind not in marks:
            continue
        value, t = marks[kind]
        g = table[kind].get(value)
        if g is None:
            continue                                      # Wert steht nicht in der Datei: andere Datei oder Sonderfall
        anchors.append((t, g))
        lo = max(lo, g)
        nxt = _next(table[kind], kind, value)
        if nxt is not None:
            hi = min(hi, nxt)
    if not anchors or lo > hi + 5:
        return None
    pts = sorted((w.eff(table[k][v]), t) for (k, v), t in seen.items()
                 if k in kinds and v in table[k] and now - RATE_WINDOW < t <= now)
    slopes = []
    for (g1, t1), (g2, t2) in zip(pts, pts[1:]):
        if g2 - g1 >= 5 and t2 - t1 >= 3 and 0.25 < (g2 - g1) / (t2 - t1) < 4:
            slopes.append((g2 - g1) / (t2 - t1))
    k = sorted(slopes)[len(slopes) // 2] if len(slopes) >= 2 else SPEED_PRIOR.get(speed, 1.0)
    t0, g0 = max(anchors)                                 # jüngste Marke; bei gleicher Zeit die spätere in der Datei
    at = min(now, paused_at) if paused_at else now
    soft_hi = hi + REPORT_GAP * k
    g = min(max(w.raw(w.eff(g0) + (at - t0) * k), lo), soft_hi)
    return {"g": round(g, 3), "k": 0.0 if paused_at else round(k, 4), "hi": round(soft_hi, 3)}


_skip_lock = threading.Lock()
SKIP_LATE = 120                    # s: später bemerkt (Dashboard lief nicht/neu) → Stand beim Überspringen aus dem Verlauf


def _history_marks(when: float) -> dict:
    """Schicht und Fortschritt in den Minuten vor „when“ aus dem Verlauf von Home Assistant: {(Art, Wert): Zeit}."""
    ents = (settings().get("found") or {}).get("entities", {})
    ids = {kind: ents[key] for kind, key in (("l", "layer"), ("p", "progress")) if ents.get(key)}
    try:
        hist = integrations.homeassistant().history(list(ids.values()), when - 900, when + 1, timeout=10)
    except IntegrationError as e:
        log.warning("Verlauf für den Zeitpunkt des Überspringens nicht lesbar: %s", e)
        return {}
    out = {}
    for kind, eid in ids.items():
        for t, state in (hist.get(eid) or [])[1:]:       # erste Zeile: Zustand zu Beginn, mit der Anfangszeit statt der echten
            v = _num(state)
            if v is not None:
                out.setdefault((kind, int(round(v))), t)
    return out


def _skip_time(meta: dict, d: dict, when: float, ids=(), have: dict | None = None, extra: dict | None = None) -> float:
    """Fahrplan-Zeit, an der der Drucker zum Zeitpunkt „when“ ungefähr war – von der nächstgelegenen bekannten Marke aus.

    Liegt keine Marke davor (Dashboard neu gestartet), wird von der ersten danach zurückgerechnet – ohne die Stücke, die der
    Drucker seitdem ausgelassen hat (ids: die neu übersprungenen Objekte, have: die schon bekannten)."""
    table = _lookup(meta)
    speed = d.get("speed_key", "")
    kinds = ("l", "p", "r") if speed in ("standard", "") else ("l", "p")
    with _seen_lock:
        seen = dict(_seen["marks"]) if _seen["key"] == d.get("model_key") else {}
    for kind, (v, t) in (d.get("marks") or {}).items():
        seen.setdefault((kind, v), t)
    for m, t in (extra or {}).items():
        seen[m] = min(t, seen.get(m, t))
    anchors = sorted((t, table[k][v]) for (k, v), t in seen.items() if k in kinds and v in table[k])
    if not anchors:
        return 0.0                                         # vor der ersten Meldung (Drucker bereitet vor): von Anfang an
    before = [a for a in anchors if a[0] <= when + 1]
    t, g0 = max(before, key=lambda a: (a[0], a[1])) if before else anchors[0]
    dg = (when - t) * SPEED_PRIOR.get(speed, 1.0)
    g = g0 + dg
    if dg < 0:                                             # rückwärts: was seitdem ausgelassen wurde, hat keine Zeit gekostet
        for _ in range(3):
            w = Warp(skip_gaps(meta, {**(have or {}), **{i: max(g, 0.0) for i in ids}}))
            g = w.raw(max(0.0, w.eff(g0) + dg))
    return round(min(max(g, 0.0), float(meta.get("total") or g)), 2)


def skip_from(d: dict, meta: dict | None) -> dict[str, float]:
    """Übersprungene Objekte dieses Auftrags → {label id: Fahrplan-Zeit, ab der es fehlt}.

    Der Zeitpunkt wird beim ersten Sehen gemerkt (Home Assistant kennt nur „seit wann“ in echter Zeit) und bleibt über das
    Druckende hinaus – zurücknehmen kann man das Überspringen am Drucker nicht."""
    key = d.get("model_key")
    if not key or not meta or not meta.get("objs"):
        return {}
    known = {str(o["id"]) for o in meta["objs"]}
    s = settings().get("skip") or {}
    have = dict(s.get("from") or {}) if s.get("key") == key else {}
    new = [str(i) for i in d.get("skipped", []) if str(i) in known and str(i) not in have]
    if new:
        with _skip_lock:
            when = d.get("skipped_at") or time.time()
            extra = _history_marks(when) if time.time() - when > SKIP_LATE else None
            g = _skip_time(meta, d, when, new, have, extra)
            with storage.locked(STORE, DEFAULTS) as st:
                cur = st.get("skip") or {}
                if cur.get("key") != key:
                    cur = {"key": key, "from": {}}
                for i in new:
                    cur["from"].setdefault(i, g)
                st["skip"] = cur
                have = dict(cur["from"])
        log.info("Druck %s: Objekt %s übersprungen (ab Fahrplan-Zeit %.0f s)", key, ", ".join(new), g)
    return {i: f for i, f in have.items() if i in known}


def _observe(d: dict) -> None:
    """Gemeldete Werte merken (früheste Zeit je Wert) – daraus kommt das Tempo."""
    key = d.get("model_key")
    if not key or not d.get("marks"):
        return
    with _seen_lock:
        if _seen["key"] != key:
            _seen.update(key=key, marks={})
        for kind, (value, t) in d["marks"].items():
            old = _seen["marks"].get((kind, value))
            if old is None or t < old:
                _seen["marks"][(kind, value)] = t
        if len(_seen["marks"]) > 5000:                    # sehr lange Drucke: Altes vergessen
            cut = sorted(_seen["marks"].values())[-3000]
            _seen["marks"] = {m: t for m, t in _seen["marks"].items() if t >= cut}


def live_state(d: dict) -> dict:
    """Für die Seite (alle 3 s): wo die Düse gerade sein müsste."""
    key = d.get("model_key") or ""
    out = {"key": key, "ok": False, "status": d.get("status", "")}
    if not d.get("found") or d.get("status") not in ("running", "pause"):
        return out
    meta = model_meta(key)
    if not meta or not meta.get("timed"):
        return out
    _observe(d)
    with _seen_lock:
        seen = dict(_seen["marks"]) if _seen["key"] == key else {}
    paused = d["status"] == "pause"
    gaps = skip_gaps(meta, skip_from(d, meta))
    est = estimate(meta, d.get("marks", {}), seen, time.time(), d.get("speed_key", ""),
                   paused_at=(d.get("status_since") or time.time()) if paused else None, warp=Warp(gaps))
    if est:
        # Lücken bis kurz hinter die Obergrenze: so weit rechnet die Seite bis zur nächsten Schätzung weiter
        out.update(ok=True, **est, skip=[[a, b] for a, b in gaps if b > est["g"] - 1 and a < est["hi"] + 60][:40])
    return out


# --- Seiten -------------------------------------------------------------------------------------------

@bp.route("/")
def index():
    if not integrations.configured("homeassistant"):
        return render_template("not_configured.html", what="homeassistant", title="3D-Drucker")
    err = None
    try:
        d = collect()
    except IntegrationError as e:
        d, err = {"found": False, "now": time.time()}, str(e)
    if d.get("found"):
        _remember(d)
        ensure_model(d)
    model = model_state(d) if d.get("found") else {"state": "none"}
    skips = skip_from(d, model_meta(model["key"])) if model["state"] == "ready" else {}
    return render_template("drucker/index.html", d=d, err=err, model=model, skips=skips, bambu=integrations.configured("bambu"))


def _image(kind: str, ttl: int):
    try:
        d = collect()
        eid = (settings().get("found") or {}).get("entities", {}).get(kind)
        if not d.get("found") or not eid:
            abort(404)
        data, ctype = cache.cached(f"drucker:{kind}:{d.get(kind) if kind == 'cover' else ''}", ttl,
                                   lambda: integrations.homeassistant().image(eid), stale=0 if kind == "camera" else 3600)
    except IntegrationError:
        return Response(status=503)
    r = Response(data, mimetype=ctype)
    r.headers["Cache-Control"] = "no-store" if kind == "camera" else "private, max-age=600"
    return r


@bp.route("/kamera.jpg")
def camera():
    return _image("camera", 1)


@bp.route("/titelbild")
def cover():
    return _image("cover", 600)


@bp.route("/licht/<state>", methods=["POST"])
def light(state: str):
    if state not in ("on", "off"):
        abort(404)
    eid = (settings().get("found") or {}).get("entities", {}).get("light")
    try:
        if not eid:
            raise IntegrationError("Kein Licht am Drucker gefunden.")
        integrations.homeassistant().call("light", f"turn_{state}", eid)
        cache.clear("drucker:state")
    except IntegrationError as e:
        if request.headers.get("X-Requested-With") == "fetch":
            return jsonify(ok=False, error=str(e)), 502
        flash(str(e), "error")
        return redirect(url_for(".index"))
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify(ok=True, state=state)
    flash("Licht an." if state == "on" else "Licht aus.", "ok")
    return redirect(url_for(".index"))


@bp.route("/live.json")
def live():
    try:
        out = live_state(collect())
    except IntegrationError:
        out = {"ok": False, "error": "Home Assistant antwortet nicht."}
    r = jsonify(out)
    r.headers["Cache-Control"] = "no-store"
    return r


@bp.route("/modell/<key>.json")
def model_json(key: str):
    meta = model_meta(key)
    if not meta:
        abort(404)
    meta.pop("spans", None)                                # nur für die Schätzung hier – der Browser braucht sie nicht
    r = jsonify(meta)
    r.headers["Cache-Control"] = "private, max-age=86400"
    return r


@bp.route("/modell/<key>.bin")
def model_bin(key: str):
    if not model_meta(key):
        abort(404)
    r = send_file(_model_files(key)[1], mimetype="application/octet-stream", conditional=False, max_age=31536000)
    r.headers["Content-Encoding"] = "gzip"
    r.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return r


@bp.route("/modell/neu", methods=["POST"])
def model_retry():
    forget_failures()
    cache.clear("drucker:state")
    try:
        ensure_model(collect())
    except IntegrationError as e:
        flash(str(e), "error")
    return redirect(url_for(".index"))


TOOL = Tool(
    slug="drucker", name="3D-Drucker", icon="🖨️", blueprint=bp, endpoint="drucker.index", summary=summary,
    description="Bambu-Drucker über Home Assistant: Status, Fortschritt, Kamera, Licht und der Druck in 3D.",
    jobs=[("check", 60, check_job)],
    about="Für Bambu-Lab-Drucker: Status, Fortschritt mit Restzeit, Temperaturen, Filament, Kamera und Licht an einer Stelle. "
          "Besonderheit ist der Druck in 3D – du siehst Schicht für Schicht, was schon gedruckt ist und wo die Düse gerade fährt.",
    needs=["homeassistant"],
    optional=["bambu"],
    note="In Home Assistant muss die Integration „Bambu Lab“ eingerichtet sein. Der Zugangscode ist nur für die 3D-Ansicht "
         "nötig.",
)
