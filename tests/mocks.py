"""Fake-Systeme für lokale Tests – nichts davon spricht mit echten Geräten.

  IONOS-API   http://127.0.0.1:8765        Key "pre.secret" (+ /ok, /fail, /ntfy/<topic>)
  FRITZ!Box   http://127.0.0.1:49001       TR-064, Digest-Login fritz_dyndns / test1234
  NPM         http://127.0.0.1:8781        admin@test.local / test1234
  Proxmox     https://127.0.0.1:8006       Token root@pam!dashboard = test-secret (selbstsigniert); ACME (Plugins, Bestellung)
              erst nach POST /api2/json/__acme {"sys_modify": true, "accounts": ["default"]}
  Immich      http://127.0.0.1:8765/immich API-Schlüssel immich-key (Rückblicke a1/a2, Fotorahmen f1–f9, 2 Alben)
  Home Assist http://127.0.0.1:8765/ha     Token ha-token (Heizungen, Fenster, Lichter, Szene, Skript; To-do-Listen wie im
              echten HA: todo.einkauf = Bring! mit Mengen, todo.cookidoo_einkaufsliste = nur abhaken, todo.cookidoo_zusatz
              = ohne Mengen; GET/POST /ha/api/__todo/<liste> liest/ersetzt eine Liste, POST /ha/api/__todo_fail {"n": 2}
              lässt die nächsten n Aufrufe mit 503 scheitern; Fake-KI ai_task.claude_ai_task fasst nach festen Regeln
              zusammen, GET /ha/api/__ai zählt Aufrufe, POST /ha/api/__ai {"fail": true} liefert Unbrauchbares;
              POST /ha/api/__hide {"part": "p1s_"} lässt Geräte mit diesem Namensteil fehlen – wie kurz nach einem Neustart);
              3D-Drucker wie ha-bambulab (deutsch, sensor.p1s_01p00c591501419_*): druckt Schicht 5/139, AMS mit 4 Slots,
              Kamera/Titelbild über /ha/api/camera_proxy bzw. image_proxy;
              Tonies wie die Integration „Toniebox“: POST /ha/api/template liefert die Figuren als Geräte,
              POST /ha/api/__tonies {"rows": […]} ersetzt sie, {"fail": true} lässt die Abfrage scheitern, {"reset": true};
              dieselbe Adresse liefert mit der Vorlage der Hitliste die Boxen und Kennungen ({"found": {…}} ersetzt sie),
              GET /ha/api/history/period/<Beginn> den Verlauf ({"history": {Gerät: [[Zeit, Zustand], …]}}, {"hist_fail": true})
  Tonies      TONIES_CATALOG_URL=http://127.0.0.1:8765/tonies/toniesV2.json TONIES_WEB_PREFIX=http://127.0.0.1:8765/tonies/web/
              Katalog (12 Einträge) und Produktseiten mit __NEXT_DATA__; GET /tonies/__state zählt Abrufe,
              POST /tonies/__state {"page_fail": true, "catalog_fail": true} lässt sie mit 503 scheitern
  Drucker-FTP ftps://127.0.0.1:8990        implizites TLS wie der P1S, Benutzer bblp, Zugangscode 12345678 (nur lesen:
              NLST/LIST/RETR). GET /__ftp zeigt Befehle und Dateien, POST /__ftp {"files": {pfad: base64}, "code": …}
  Battle.net  BATTLENET_OAUTH_URL=http://127.0.0.1:8765/bnet/token BATTLENET_API_BASE=http://127.0.0.1:8765/bnet/{region}
              Client-ID bnet-id / Secret bnet-secret (Regelset 1 „PvP“ gerade offline)
  CalDAV      http://127.0.0.1:8765/caldav/  apple@test.local / abcd-efgh-ijkl-mnop (wie iCloud; auch nur
              http://127.0.0.1:8765 eintragen – dann über /.well-known/caldav). „Privat“ ist beschreibbar
              (PUT/DELETE einzelner .ics), „Familie & Kinder“ ist nur lesbar.
  Medien-Apps http://127.0.0.1:8765/<app>  Radarr radarr-key, Sonarr sonarr-key, Prowlarr prowlarr-key (/prowlarr),
              SABnzbd sab-key (/sab), Seerr seerr-key (/seerr, Anfrage 7 wartet), Jellyfin jf-key (/jf),
              qBittorrent admin / qbit-pass (/qbit, wie 5.x: 204 + Cookie QBT_SID_8080; qbit_v4 → 200 „Ok.“ + SID). GET/POST /__arr liest bzw. ändert den Zustand.

    python tests/mocks.py
    IONOS_API_BASE=http://127.0.0.1:8765 FRITZBOX_PORT=49001 python run.py
"""
import base64
import hashlib
import json
import re
import socket
import socketserver
import ssl
import struct
import threading
import time
import zlib
from datetime import date, datetime, timedelta, timezone
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

KEY = "pre.secret"
CALDAV_AUTH = "Basic " + base64.b64encode(b"apple@test.local:abcd-efgh-ijkl-mnop").decode()
records = {
    "example.de": {"A": ["1.2.3.4"], "AAAA": []},
    "nas.example.de": {"A": ["1.2.3.4"], "AAAA": ["::1"]},
    "cloud.example.de": {"A": ["1.2.3.4"], "AAAA": []},
}
bulks = {}

ALBUMS = [{"id": "11111111-2222-3333-4444-555555555555", "albumName": "Fotorahmen", "assetCount": 5},
          {"id": "66666666-7777-8888-9999-000000000000", "albumName": "Urlaub 2025", "assetCount": 4}]
# Fotorahmen-Bilder: (Breite, Höhe, Farbton) – überwiegend Hochformat wie bei Handyfotos
FRAME = {"f1": (360, 480, 20), "f2": (360, 480, 200), "f3": (480, 320, 120), "f4": (360, 480, 300), "f5": (360, 640, 60),
         "f6": (480, 360, 250), "f7": (360, 480, 160), "f8": (360, 480, 340), "f9": (400, 400, 90)}
_png_cache = {}


def png(w, h, hue):
    """Echtes PNG mit Farbverlauf und einem hellen Kreis – damit man Zuschnitt und Ränder im Browser sieht."""
    if (w, h, hue) in _png_cache:
        return _png_cache[(w, h, hue)]
    import colorsys
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for x in range(w):
            inside = (x - w / 2) ** 2 + (y - h * 0.4) ** 2 < (min(w, h) * 0.22) ** 2
            r, g, b = colorsys.hsv_to_rgb(((hue + 40 * x / w) % 360) / 360, 0.25 if inside else 0.6, 0.98 if inside else 0.45 + 0.4 * y / h)
            rows += bytes((int(r * 255), int(g * 255), int(b * 255)))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    out = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(bytes(rows), 6)) + chunk(b"IEND", b""))
    _png_cache[(w, h, hue)] = out
    return out


def ha_entity(eid, state, name, **attrs):
    return {"entity_id": eid, "state": state, "attributes": {"friendly_name": name, **attrs}}


HA = {e["entity_id"]: e for e in [
    ha_entity("climate.heizung_wohnzimmer", "heat", "Heizung Wohnzimmer", current_temperature=21.4, temperature=21),
    ha_entity("climate.heizung_bad", "off", "Heizung Bad", current_temperature=19.8, temperature=None),
    ha_entity("sensor.aussen_temperatur", "7.23", "Außen Temperatur", unit_of_measurement="°C", device_class="temperature"),
    ha_entity("sensor.luftfeuchte_bad", "58", "Luftfeuchte Bad", unit_of_measurement="%", device_class="humidity"),
    ha_entity("sensor.kaputt", "unavailable", "Kaputter Sensor", unit_of_measurement="°C", device_class="temperature"),
    ha_entity("binary_sensor.fenster_kueche", "on", "Fenster Küche", device_class="window"),
    ha_entity("binary_sensor.fenster_bad", "off", "Fenster Bad", device_class="window"),
    ha_entity("binary_sensor.haustuer", "off", "Haustür", device_class="door"),
    ha_entity("binary_sensor.spuelmaschine", "on", "Spülmaschine", device_class="running"),
    ha_entity("light.stehlampe", "on", "Stehlampe"),
    ha_entity("light.flur_1", "off", "Flur 1"),
    ha_entity("switch.kaffeemaschine", "off", "Kaffeemaschine"),
    ha_entity("scene.essen", "2025-12-24T18:12:11+00:00", "Essen"),
    ha_entity("script.flur_lichter_toggle", "off", "Flur Lichter Toggle"),
    ha_entity("lock.haustuer", "locked", "Haustür Schloss"),
    ha_entity("alarm_control_panel.buero", "armed_home", "Büro Alarm"),
]}
PR = "p1s_01p00c591501419"


def _pr(domain, suffix, state, name, **attrs):
    return ha_entity(f"{domain}.{PR}_{suffix}", state, f"P1S_01P00C591501419 {name}", **attrs)


def _iso(minutes):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(time.time() + minutes * 60, timezone.utc).replace(second=0, microsecond=0).isoformat()


TASK = "checked-920354bb-aedd-422f-b980-534c29c36990-halter-v5-sunlu-supertack-druck"
PRINTER = [
    _pr("sensor", "druckfortschritt", "20", "Druckfortschritt", unit_of_measurement="%"),
    _pr("sensor", "aktuelle_schicht", "5", "Aktuelle Schicht"), _pr("sensor", "gesamtzahl_der_schichten", "139", "Gesamtzahl der Schichten"),
    _pr("sensor", "verbleibende_zeit", "1.1", "Verbleibende Zeit", unit_of_measurement="h"),
    _pr("sensor", "endzeit", _iso(66), "Endzeit", device_class="timestamp"), _pr("sensor", "startzeit", _iso(-20), "Startzeit"),
    _pr("sensor", "druckstatus", "running", "Druckstatus"), _pr("sensor", "aktueller_arbeitsschritt", "printing", "Aktueller Arbeitsschritt"),
    _pr("sensor", "name_der_aufgabe", TASK, "Name der Aufgabe"), _pr("sensor", "gcode_dateiname", TASK + ".3mf", "Gcode Dateiname"),
    _pr("sensor", "temperatur_der_duse", "219.8", "Temperatur der Düse"), _pr("sensor", "zieltemperatur_der_duse", "220", "Zieltemperatur der Düse"),
    _pr("number", "zieltemperatur_der_duse", "220", "Zieltemperatur der Düse"),
    _pr("sensor", "druckbetttemperatur", "45", "Druckbetttemperatur"), _pr("sensor", "zieltemperatur_vom_druckbett", "45", "Zieltemperatur vom Druckbett"),
    _pr("sensor", "gewicht_des_drucks", "46.66", "Gewicht des Drucks"), _pr("sensor", "drucklange", "16.03", "Drucklänge"),
    _pr("sensor", "druckbett_typ", "supertack_plate", "Druckbett-Typ"), _pr("sensor", "dusengrosse", "0.4", "Düsengröße"),
    _pr("sensor", "dusentyp", "hardened_steel", "Düsentyp"), _pr("sensor", "geschwindigkeitsprofil", "standard", "Geschwindigkeitsprofil"),
    _pr("sensor", "ip_adresse", "127.0.0.1", "IP-Adresse"), _pr("sensor", "name_des_druckers", "BambuP1S", "Name des Druckers"),
    _pr("sensor", "druckbare_objekte", "2", "Druckbare Objekte", objects={"15": "halter-v5.stl", "27": "clip.stl"}),
    _pr("sensor", "ubersprungene_objekte", "0", "Übersprungene Objekte", objects=[]),
    _pr("sensor", "externalspool_externe_spule", "Empty", "Externe Spule"),
    _pr("binary_sensor", "online", "on", "Online"), _pr("binary_sensor", "hms_fehler", "off", "HMS-Fehler"),
    _pr("binary_sensor", "druckfehler", "off", "Druckfehler"),
    _pr("camera", "kamera", "streaming", "Kamera", brand="Bambu Lab"), _pr("switch", "kamera_aktivieren", "on", "Kamera aktivieren"),
    _pr("image", "titelbild", "2026-12-02T22:52:32.673311", "Titelbild"), _pr("light", "druckraumbeleuchtung", "on", "Druckraumbeleuchtung"),
    _pr("sensor", "ams_1_slot_1", "Bambu PLA Matte", "AMS 1 Slot 1", color="#000000FF", remain=29, remain_enabled=True, active=True,
        empty=False, type="PLA"),
    _pr("sensor", "ams_1_slot_2", "Empty", "AMS 1 Slot 2", color="#00000000", remain=-1, active=False, empty=True, type=""),
    _pr("sensor", "ams_1_slot_3", "Empty", "AMS 1 Slot 3", color="#00000000", remain=-1, active=False, empty=True, type=""),
    _pr("sensor", "ams_1_slot_4", "PLA", "AMS 1 Slot 4", color="#FF8800FF", remain=-1, remain_enabled=True, active=False, empty=False, type="PLA"),
    _pr("sensor", "ams_1_luftfeuchtigkeit", "34", "AMS 1 Luftfeuchtigkeit", unit_of_measurement="%"),
    _pr("sensor", "ams_1_index_der_luftfeuchtigkeit", "4", "AMS 1 Index der Luftfeuchtigkeit"),
    _pr("sensor", "ams_1_temperatur", "24.0", "AMS 1 Temperatur"),
]
HA.update({e["entity_id"]: e for e in PRINTER})
ha_calls = []
# To-do-Listen wie Bring! und Cookidoo in Home Assistant: (Fähigkeiten, Einträge). 71 = anlegen, löschen, ändern, Menge;
# 4 = nur abhaken (Cookidoo-Einkaufsliste); 7 = ohne Menge (Cookidoo „Zusätzliche Käufe“, Alexa).
TODO_FEATURES = {"todo.einkauf": 71, "todo.cookidoo_einkaufsliste": 4, "todo.cookidoo_zusatz": 7}
TODO_NAMES = {"todo.einkauf": "Einkauf", "todo.cookidoo_einkaufsliste": "Cookidoo Einkaufsliste", "todo.cookidoo_zusatz": "Cookidoo Zusätzliche Käufe"}


def todo_item(summary, status="needs_action", description=None, uid=None):
    it = {"summary": summary, "uid": uid or str(uuid.uuid4()), "status": status}
    if description is not None:
        it["description"] = description
    return it


TODO = {
    "todo.einkauf": [todo_item("Milch", description=""), todo_item("Zwiebeln", description="2"), todo_item("Brot", description=""),
                     todo_item("Butter", description="250 g"), todo_item("Kaffee", "completed", "")],
    "todo.cookidoo_einkaufsliste": [todo_item("Zwiebel", description="1 Stück"), todo_item("Mehl", description="500 g"),
                                    todo_item("Salz", description="0.25 TL"), todo_item("Salz", description="0.5 TL"),
                                    todo_item("Butter", description="50 g"), todo_item("Wasser", "completed", "120 g")],
    "todo.cookidoo_zusatz": [todo_item("Backpapier")],
}
TODO_START = json.loads(json.dumps(TODO))       # Ausgangslage für POST /ha/api/__todo_reset
todo_calls = []        # (Dienst, Liste, Daten) – getrennt von ha_calls, damit die Zuhause-Prüfung gleich bleibt
todo_fail = [0]        # so viele To-do-Aufrufe scheitern noch mit 503
todo_lock = threading.Lock()
ai_state = {"calls": 0, "fail": False}
ha_hidden = {"part": ""}            # POST /ha/api/__hide {"part": "p1s_"}: Geräte mit diesem Namensteil fehlen (HA startet neu)

# --- Tonies: Figuren aus Home Assistant, Katalog (Format toniesV2.json) und Produktseiten -----------------------
TONIE_WEB = "http://127.0.0.1:8765/tonies/web/"
TONIES_START = [
    {"id": "a1" * 16, "model": "Content Tonie", "name": "Benjamin Blümchen - Der Zoo-Kindergarten", "article": "01-0013",
     "image": "https://cdn.tonies.de/thumbnails/01-0013.png", "lang": "Deutsch"},
    {"id": "b2" * 16, "model": "Content Tonie", "name": "Schlummerente", "article": "11001517",
     "image": "https://cdn.tonies.de/thumbnails/11001517.png", "lang": "Deutsch"},
    {"id": "c3" * 16, "model": "Content Tonie", "name": "Favourite Children's Songs", "article": "10000123",
     "image": "http://cdn.tonies.de/unsicher.png", "lang": "English"},
    {"id": "d4" * 16, "model": "Creative Tonie", "name": "Paulas Tonie", "article": "",
     "image": "https://cdn.tonies.de/thumbnails/50001242.png", "lang": ""},
    {"id": "e5" * 16, "model": "Toniebox", "name": "Kinderzimmer", "article": "", "image": "", "lang": ""},        # keine Figur
    {"id": "nicht-hex", "model": "Content Tonie", "name": "Kaputt", "article": "99", "image": "", "lang": ""},     # kaputte ID
]
# Hitliste: eine Box mit zwei Sensoren, die eine Figur nennen (einer den Namen, einer die Kennung), und einem Mediaplayer;
# dazu die Kennung jeder Figur, wie sie im Gerät steht („content_<Kennung>“).
TONIE_TIDS = {"a1": "AAAA000000000001", "b2": "BBBB000000000002", "c3": "CCCC000000000003", "d4": "DDDD000000000004"}
TONIES_FOUND = {
    "boxes": [{"id": "e5" * 16, "name": "Kinderzimmer Toniebox", "player": "media_player.kinderzimmer",
               "figure": [["sensor.kinderzimmer_aktuelle_figur", "mdi:music-note"], ["sensor.kinderzimmer_aktuelle_figur_id", "mdi:identifier"]]},
              {"id": "kaputt", "name": "Ohne Sensor", "player": "", "figure": []}],
    "figures": [[("ct_" if k == "d4" else "content_") + tid, k * 16] for k, tid in TONIE_TIDS.items()] + [["content_zz", "f6" * 16]],
}
tonie_state = {"rows": json.loads(json.dumps(TONIES_START)), "fail": False, "calls": 0,
               "catalog": 0, "catalog_fail": False, "pages": 0, "page_fail": False,
               "found": json.loads(json.dumps(TONIES_FOUND)), "finds": 0, "history": {}, "hist_calls": 0, "hist_fail": False}


def tonie_entry(article, series, episode, *, lang="de-de", category="audio-play", runtime=44, age=3, origin="stock",
                web="", image="", tracks=(), release=1500000000):
    return {"article": article, "data": [{
        "series": series, "episode": episode, "release": release, "language": lang, "category": category, "runtime": runtime,
        "age": age, "origin": origin, "image": image or f"https://cdn.tonies.de/thumbnails/{article}.png", "sample": "",
        "web": (TONIE_WEB + web) if web else "", "shop-id": "", "track-desc": list(tracks), "ids": []}]}


TONIE_CATALOG = [
    tonie_entry("01-0013", "Benjamin Blümchen", "Der Zoo-Kindergarten", web="de-de/tonies/benjamin-bluemchen/zoo-kindergarten/",
                tracks=["Titellied", "Der Zoo-Kindergarten – Teil 1", "Der Zoo-Kindergarten – Teil 2", "  ", "Schlusslied"]),
    tonie_entry("11001517", "Schlummerbande", "Schlummerente", category="music", runtime=57, age=0,
                web="de-de/tonies/schlummerbande/schlummerente/", tracks=["Schlaf, Kindlein, schlaf", "Guten Abend, gut' Nacht"]),
    tonie_entry("10000123", "Favourite Children's Songs", "Bedtime Songs", lang="en-gb", category="music", runtime=32,
                web="en-gb/tonies/favourite-songs/bedtime/"),                          # nur auf Englisch
    tonie_entry("01-0101", "Die Playmos", "Die Playmos - Der Schatz der Teufelsinsel", runtime=58, age=5,
                web="de-de/tonies/die-playmos/schatz/", tracks=["Kapitel 1", "Kapitel 2"], release=1600000000),
    tonie_entry("01-0102", "Die Playmos", "Die Playmos - Manege frei", runtime=55, age=5, web="de-de/tonies/die-playmos/weg/",
                release=1700000000),                                                   # Produktseite gibt es nicht mehr (404)
    tonie_entry("01-0200", "Der Grüffelo", "Der Grüffelo", category="audio-book", runtime=37, age=3, web=""),   # ohne Produktseite
    tonie_entry("01-0201", "Bibi & Tina", "Das Fohlen im Schloss", runtime=49, age=5, web="de-de/tonies/bibi-tina/fohlen/",
                image="https://boese.example/bild.png"),                               # Bild von fremder Adresse: fällt weg
    tonie_entry("01-0202", "Bibi Blocksberg", "Hexen gibt es doch", runtime=47, age=4, web="de-de/tonies/bibi-blocksberg/hexen/"),
    tonie_entry("20000001", "Benjamin Blümchen", "Gute-Nacht-Geschichten (nur zum Hören)", origin="tunes", runtime=2700),
    tonie_entry("01-0300", "Peppa Wutz", "Peppa Pig (English)", lang="en-gb", runtime=41, age=3, web="en-gb/tonies/peppa/"),
    tonie_entry("01-0301", "Die Maus", "Schlaf schön!", runtime=60, age=4, web="de-de/tonies/die-maus/schlaf/"),
    tonie_entry("99-0001", "", "", category="system"),                                 # Systemton: kein Eintrag
    {"article": "kaputt", "data": []}, "kein Objekt",
]
LANG = ("Benjamin und Otto helfen im Zoo-Kindergarten aus. " * 4 + "Dort ist ganz schön was los! " * 6 + "Ende offen und ohne Punkt")
TONIE_PAGES = {
    "de-de/tonies/benjamin-bluemchen/zoo-kindergarten/": {
        "name": "Der Zoo-Kindergarten", "salesId": "01-0013", "ageMin": 3, "runTime": 44, "genre": {"label": "Hörspiel"},
        "series": {"label": "Benjamin Blümchen"}, "description": "<p>" + LANG + "</p>"},
    "de-de/tonies/schlummerbande/schlummerente/": {
        "name": "Schlummerente", "salesId": "11001517", "ageMin": 0, "runTime": 57, "genre": {"label": "Musik"},
        "series": {"label": "Schlummerbande"},
        "description": "**Sanfte** Schlaflieder &amp; Melodien.<script>alert(1)</script> Für ruhige Nächte."},
    "en-gb/tonies/favourite-songs/bedtime/": {"name": "Bedtime Songs", "salesId": "10000123", "ageMin": 2, "runTime": 32,
                                              "genre": {"label": "Music"}, "description": "Calm songs for bedtime."},
    "de-de/tonies/die-playmos/schatz/": {"name": "Der Schatz der Teufelsinsel", "salesId": "01-0101", "ageMin": 5, "runTime": 58,
                                         "genre": {"label": "Hörspiel"}, "description": "Die Playmos suchen einen Schatz."},
    "de-de/tonies/bibi-tina/fohlen/": {"name": "Das Fohlen im Schloss", "salesId": "01-0201", "description": ""},
    "de-de/tonies/bibi-blocksberg/hexen/": {"name": "Hexen gibt es doch", "salesId": "01-0202", "description": "Bibi hext."},
    "de-de/tonies/die-maus/schlaf/": {"name": "Schlaf schön!", "salesId": "01-0301", "description": "Geschichten mit der Maus."},
}

AI_CATS = [("zwiebel", "Obst & Gemüse"), ("hack", "Fleisch & Fisch"), ("milch", "Kühlregal"), ("butter", "Kühlregal"),
           ("brot", "Brot & Backwaren"), ("mehl", "Vorrat"), ("kaffee", "Vorrat"), ("salz", "Gewürze & Backzutaten"),
           ("klopapier", "Drogerie"), ("eier", "Kühlregal")]


def fake_ai(instructions):
    """Wie Claude, nur nach festen Regeln: gleicher Name vor dem Komma = ein Posten, Gramm werden addiert."""
    rows = re.findall(r"^(\d+) \| (.+?) \| (.*?) \| (.*)$", instructions, re.M)
    groups = {}
    for i, name, qty, _src in rows:
        groups.setdefault(name.lower().split(",")[0].strip(), []).append((int(i), qty))
    posten = []
    for key, members in groups.items():
        qtys = [q for _, q in members if q != "-"]
        if len(members) > 1 and qtys and all(q.endswith(" g") for q in qtys):
            menge = f"{sum(int(q[:-2]) for q in qtys)} g"
        elif key.startswith("zwiebel"):
            menge = "ca. 3 Stück"
        else:
            menge = " + ".join(qtys)
        cat = next((c for k, c in AI_CATS if k in key), "Sonstiges")
        posten.append({"ids": [i for i, _ in members], "menge": menge, "kategorie": cat, "meist_da": key in ("salz", "wasser")})
    return "```json\n" + json.dumps({"posten": posten}, ensure_ascii=False) + "\n```"
# --- Bücher: Nationalbibliothek (SRU/MARC21), Open Library, eBay -------------------------------------
BOOKS = [  # (idn, isbn13, isbn10, Titel, Autor, Verlag, Jahr, 020$c, 250$a, Original, 007)
    ("958577617", "9783551551672", "3551551677", "Harry Potter und der Stein der Weisen", "Rowling, J. K.", "Carlsen", "1998",
     "Pp. : DM 26.00", "", "Harry Potter and the philosopher's stone", "tu"),
    ("972000001", "9783551354013", "3551354014", "Harry Potter und der Stein der Weisen", "Rowling, J. K.", "Carlsen", "2005",
     "kart. : EUR 7.90 (DE), EUR 8.20 (AT)", "", "Harry Potter and the philosopher's stone", "tu"),
    ("960000002", "", "", "Harry Potter und der Stein der Weisen", "Rowling, J. K.", "RM-Buch-und-Medien-Vertrieb [u.a.]", "2000",
     "(nur für Mitglieder)", "Ungekürzte Lizenzausg.", "Harry Potter and the philosopher's stone", "tu"),
    ("960000003", "", "", "Harry Potter und der Stein der Weisen", "Rowling, J. K.", "DZB", "(2000)", "Hgewebe", "", "", "fu||||"),
    ("970000004", "9783442000005", "3442000009", "Der Schwarm", "Schätzing, Frank", "Bertelsmann-Club", "2005", "Gb.", "Lizenzausg.", "", "tu"),
    ("361193181", "", "", "Buddenbrooks", "Mann, Thomas", "S. Fischer", "1914", "Hldr.", "67. - 72. Aufl.", "", "tu"),
    ("580647757", "", "", "Buddenbrooks", "Mann, Thomas", "Dt. Buchgemeinschaft", "1930", "Ln.", "Lizenzausg.", "", "tu"),
]
book_calls = {"ebay": 0, "token": 0}


def marc(b):
    idn, i13, i10, title, author, pub, year, price, edition, orig, kind = b
    f = lambda tag, *subs: (f'<datafield tag="{tag}" ind1=" " ind2=" ">'  # noqa: E731
                            + "".join(f'<subfield code="{c}">{v}</subfield>' for c, v in subs) + "</datafield>")
    out = f'<record xmlns="http://www.loc.gov/MARC21/slim"><controlfield tag="001">{idn}</controlfield><controlfield tag="007">{kind}</controlfield>'
    for i in (i13, i10):
        if i:
            out += f("020", ("a", i), ("c", price))
    if not i13:
        out += f("020", ("c", price))
    out += f("041", ("a", "ger"), *([("h", "eng")] if orig else []))
    out += f("100", ("a", author)) + f("245", ("a", title)) + (f("250", ("a", edition)) if edition else "")
    out += f("264", ("a", "Hamburg"), ("b", pub), ("c", year)) + f("300", ("a", "335 S."), ("c", "22 cm"))
    out += f("338", ("a", "Band")) + (f("700", ("a", author), ("t", orig)) if orig else "")
    return out + "</record>"


def dnb_sru(query):
    m = re.fullmatch(r"num=(\w+)", query)
    mi = re.fullmatch(r"idn=(\w+)", query)
    mw = re.fullmatch(r'((?:woe="[^"]+"(?: and )?)+)(?: and jhr=(\d{4}))?( and spr=ger)?( sortBy jhr/sort.ascending)?', query)
    if m:
        hits = [b for b in BOOKS if m.group(1) in (b[1], b[2])]
    elif mi:
        hits = [b for b in BOOKS if b[0] == mi.group(1)]
    elif mw:
        words = [w.lower() for w in re.findall(r'woe="([^"]+)"', mw.group(1))]
        hits = [b for b in BOOKS if all(w in f"{b[3]} {b[4]} {b[5]}".lower() for w in words)
                and (not mw.group(2) or b[6] == mw.group(2))]
        hits.sort(key=lambda b: b[6], reverse=not mw.group(4))
    else:
        m = re.fullmatch(r'tit="(.+?)" and per="(.+?)" and jhr<(\d+) sortBy jhr/sort.ascending', query)
        hits = sorted((b for b in BOOKS if m and b[3] == m.group(1) and m.group(2) in b[4] and int(re.sub(r"\D", "", b[6])) < int(m.group(3))),
                      key=lambda b: b[6]) if m else []
    recs = "".join(f"<record><recordData>{marc(b)}</recordData></record>" for b in hits)
    return (f'<?xml version="1.0"?><searchRetrieveResponse xmlns="http://www.loc.gov/zing/srw/"><numberOfRecords>{len(hits)}</numberOfRecords>'
            f"<records>{recs}</records></searchRetrieveResponse>").encode()


EBAY_ITEMS = [("Harry Potter und der Stein der Weisen Rowling gebunden", 4.5, "5000", "Gut"),
              ("Harry Potter Stein der Weisen Carlsen 1998", 6.0, "4000", "Sehr gut"),
              ("Harry Potter und der Stein der Weisen", 7.5, "3000", "Gebraucht"),
              ("Rowling Harry Potter 1 Stein der Weisen HC", 9.0, "2750", "Wie neu"),
              ("Harry Potter und der Stein der Weisen - neu", 12.0, "1000", "Neu"),
              ("Harry Potter Stein der Weisen ERSTAUSGABE 1. Auflage 1998", 250.0, "5000", "Gut"),
              ("Harry Potter und der Stein der Weisen Erstauflage 1998 Carlsen", 400.0, "4000", "Sehr gut"),
              ("Harry Potter Konvolut Band 1-7", 30.0, "3000", "Gebraucht"),
              ("Harry Potter Stein der Weisen Hörbuch CD", 8.0, "3000", "Gebraucht")]


EBAY_TITLE = [("Thomas Mann Buddenbrooks S. Fischer 1914 Halbleder", 45.0), ("Buddenbrooks Thomas Mann alte Ausgabe", 25.0),
              ("Buddenbrooks Erstausgabe 1901 Fischer", 2500.0), ("Thomas Mann Der Zauberberg", 10.0),
              ("Buddenbrooks - Thomas Mann, Fischer Taschenbuch", 4.0)]


def ebay_search(q):
    items = []
    if q == "Buddenbrooks Mann":
        for n, (title, price) in enumerate(EBAY_TITLE):
            items.append({"itemId": f"v1|t{n}|0", "title": title, "price": {"value": f"{price:.2f}", "currency": "EUR"},
                          "conditionId": "3000", "condition": "Gebraucht", "buyingOptions": ["FIXED_PRICE"],
                          "itemWebUrl": f"https://www.ebay.de/itm/t{n}"})
    if q in ("9783551551672", "3551551677"):
        for n, (title, price, cid, cond) in enumerate(EBAY_ITEMS):
            items.append({"itemId": f"v1|{n}|0", "title": title, "price": {"value": f"{price:.2f}", "currency": "EUR"},
                          "conditionId": cid, "condition": cond, "buyingOptions": ["FIXED_PRICE"],
                          "itemWebUrl": f"https://www.ebay.de/itm/{n}", "shippingOptions": [{"shippingCost": {"value": "1.60", "currency": "EUR"}}]})
        items.append({"itemId": "v1|us|0", "title": "Harry Potter (US)", "price": {"value": "20.00", "currency": "USD"}})
        items.append({"itemId": "v1|evil|0", "title": "Harry Potter Stein der Weisen", "price": {"value": "5.00", "currency": "EUR"},
                      "itemWebUrl": "javascript:alert(1)", "buyingOptions": ["AUCTION"], "currentBidPrice": {"value": "3.00", "currency": "EUR"}})
    return {"total": len(items), "itemSummaries": items}


caldav_files = {}      # vom Dashboard angelegte Termine: Pfad → ICS-Text
caldav_rev = [0]       # zählt Änderungen – daraus entsteht die Änderungsmarke (ctag) der Kalender


ARR_START = {
    "radarr_queue": [{"id": 11, "title": "Dune.Part.Three.2026.German.DL.1080p.WEB.x264-GRP", "size": 8e9, "sizeleft": 2e9,
                      "status": "downloading", "trackedDownloadStatus": "ok", "trackedDownloadState": "downloading",
                      "protocol": "usenet", "downloadClient": "SABnzbd", "statusMessages": [],
                      "estimatedCompletionTime": "2099-01-01T00:00:00Z", "movie": {"title": "Dune: Part Three", "year": 2026}}],
    "sonarr_queue": [{"id": 21, "title": "Severance.S03E04.German.DL.1080p.WEB.h264-GRP", "size": 2e9, "sizeleft": 2e9,
                      "status": "warning", "trackedDownloadStatus": "warning", "trackedDownloadState": "importBlocked",
                      "protocol": "torrent", "downloadClient": "qBittorrent",
                      "statusMessages": [{"title": "x", "messages": ["Keine passende Folge gefunden"]}],
                      "series": {"title": "Severance"}, "episode": {"seasonNumber": 3, "episodeNumber": 4, "title": "Woe's Hollow"}}],
    "imports": [],          # vom Test gesetzt: [{"date": ISO, "movie": "Titel"}]
    "failed": [],           # wie imports, aber fehlgeschlagene Downloads (eventType 4)
    "ep_imports": [], "ep_failed": [],      # Sonarr: [{"date": ISO, "series": "Titel", "s": 3, "e": 5}]
    "cal_days": 2,          # Termine im Kalender in so vielen Tagen (0 = heute)
    "ver": {},              # andere laufende Version für Radarr/Sonarr/Prowlarr
    "updates": {},          # /update von Radarr/Sonarr/Prowlarr: {app: [{version, releaseDate, installed, changes}]}
    "gh": {},               # GitHub-Releases unter /gh/repos/<owner>/<repo>/releases: {"owner/repo": [...]}
    "requests": [{"id": 7, "status": 1, "type": "movie", "createdAt": "2026-11-28T10:00:00.000Z", "is4k": False,
                  "requestedBy": {"displayName": "Paula"}, "media": {"tmdbId": 693134, "mediaType": "movie", "status": 2}, "seasons": []},
                 {"id": 6, "status": 2, "type": "tv", "createdAt": "2026-11-27T10:00:00.000Z", "is4k": False,
                  "requestedBy": {"displayName": "anton"}, "media": {"tmdbId": 95396, "mediaType": "tv", "status": 3},
                  "seasons": [{"seasonNumber": 3}]}],
    "sab_paused": False, "qbit_connection": "connected", "qbit_stopped": False, "qbit_logins": 0, "qbit_v4": False, "removed": [],
    "free": 300e9, "sonarr_down": False,
    "delay": {app: [{"id": 1, "enableUsenet": True, "enableTorrent": True, "preferredProtocol": "torrent", "usenetDelay": 0,
                     "torrentDelay": 0, "order": 2147483647, "tags": []}] for app in ("radarr", "sonarr")},
}
ARR = json.loads(json.dumps(ARR_START))


class Ionos(BaseHTTPRequestHandler):
    def _send(self, code, obj=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        if obj is not None:
            self.wfile.write(json.dumps(obj).encode())

    def log_message(self, *a):
        print("IONOS", self.command, self.path, flush=True)

    def _auth(self):
        if self.headers.get("X-API-Key") != KEY:
            self._send(401, [{"code": "UNAUTHORIZED", "message": "bad key"}])
            return False
        return True

    def do_GET(self):
        if self.path == "/ok":
            return self._send(200, {"ok": True})
        if self.path == "/fail":
            return self._send(503, {"ok": False})
        if self.path.startswith("/domains/v1/domainitems"):
            if not self._auth():
                return
            return self._send(200, {"count": 1, "domains": [{"name": "example.de", "status": {"provisioningStatus": {
                "type": "ACTIVE", "setToRenewOn": (date.today() + timedelta(days=25)).isoformat() + "T10:00:00Z"}}}]})
        if self.path.endswith(".ics"):
            return self._ics()
        if self.path.startswith("/__down"):
            n = int(self.path.split("bytes=")[-1] or 0)
            self.send_response(200); self.send_header("Content-Length", str(n)); self.end_headers()
            self.wfile.write(b"0" * n)
            return
        if self.path.startswith("/immich/api/"):
            return self._immich()
        if self.path.startswith(("/radarr/", "/sonarr/", "/prowlarr/", "/sab/", "/qbit/", "/seerr/", "/jf/", "/recyclarr/", "/__arr", "/gh/")):
            return self._arr()
        if self.path.startswith("/ha/api/"):
            return self._ha()
        if self.path == "/__ftp":
            return self._send(200, {"log": ftp_state["log"], "files": sorted(ftp_state["files"])})
        if self.path == "/__bulks":         # welche DynDNS-Konfigurationen es bei „IONOS“ gerade gibt
            return self._send(200, {"bulks": sorted(bulks)})
        if self.path.startswith("/bnet/"):
            return self._bnet()
        if self.path.startswith(("/dnb/", "/ol/", "/ebay/")):
            return self._books()
        if self.path.startswith("/tonies/"):
            return self._tonies()
        if self.path.startswith("/dyndns-update"):  # simuliert die Update-URL
            for d in bulks.get(self.path.split("q=")[-1], {}).get("domains", []):
                records.setdefault(d, {"A": [], "AAAA": []})["A"] = ["5.6.7.8"]
            print("IONOS update ->", records, flush=True)
            return self._send(200)
        if not self._auth():
            return
        if self.path == "/zones":
            return self._send(200, [{"name": "example.de", "id": "z1", "type": "NATIVE"}])
        if self.path.startswith("/zones/z1"):
            out = [{"name": n, "type": t, "content": ip} for n, r in records.items() for t in r for ip in r[t]]
            return self._send(200, {"name": "example.de", "records": out})
        self._send(404)

    def _arr(self):
        u = urllib.parse.urlsplit(self.path)
        path, q = u.path, dict(urllib.parse.parse_qsl(u.query))
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if self.command in ("POST", "PUT") else b""
        if path == "/__arr":
            if self.command == "POST":
                upd = json.loads(body or b"{}")
                if upd.pop("__reset", False):
                    ARR.clear(); ARR.update(json.loads(json.dumps(ARR_START)))
                ARR.update(upd)
            return self._send(200, ARR)
        app = path.split("/")[1]
        if path == "/recyclarr/api/v1/server" and self.command == "GET":
            if self.headers.get("Authorization") != "Bearer recyclarr-key":
                return self._send(401, {"detail": "Unauthorized"})
            return self._send(200, {"version": ARR["ver"].get("recyclarr", "9.2.0+Branch.master.Sha.abc123")})
        if app == "gh":
            return self._send(200, ARR["gh"].get("/".join(path.split("/")[3:5]), []))
        if app in ("radarr", "sonarr", "prowlarr"):
            if self.headers.get("X-Api-Key") != f"{app}-key":
                return self._send(401, {"message": "Unauthorized"})
            if app == "sonarr" and ARR["sonarr_down"]:
                return self._send(503, {"message": "down"})
            sub = path.split("/api/", 1)[1].split("/", 1)[1]
            if sub == "system/status":
                return self._send(200, {"version": ARR["ver"].get(app) or {"radarr": "7.0.3.10918", "sonarr": "4.0.20.3014",
                                                                         "prowlarr": "3.1.0.5799"}[app]})
            if sub == "update":
                return self._send(200, ARR["updates"].get(app, []))
            if sub == "health":
                return self._send(200, [] if app != "sonarr" else [{"source": "IndexerLongTermStatusCheck", "type": "error",
                                        "message": "Alle Indexer sind aufgrund von Fehlern länger als 6 Stunden nicht verfügbar"}])
            if sub == "diskspace":
                return self._send(200, [{"path": "/", "freeSpace": 12e9, "totalSpace": 16e9},
                                        {"path": "/data", "freeSpace": ARR["free"], "totalSpace": 491e9}])
            if sub == "queue" and self.command == "GET":
                return self._send(200, {"totalRecords": len(ARR[f"{app}_queue"]), "records": ARR[f"{app}_queue"]})
            if sub.startswith("queue/") and self.command == "DELETE":
                qid = int(sub.split("/")[1])
                ARR[f"{app}_queue"] = [x for x in ARR[f"{app}_queue"] if x["id"] != qid]
                ARR["removed"].append([app, qid, q.get("blocklist"), q.get("removeFromClient")])
                return self._send(200, {})
            if sub == "delayprofile" and self.command == "GET":
                return self._send(200, ARR["delay"][app])
            if sub.startswith("delayprofile/") and self.command == "PUT":
                pid, upd = int(sub.split("/")[1]), json.loads(body or b"{}")
                if upd.get("id") != pid or not (upd.get("enableUsenet") or upd.get("enableTorrent")):
                    return self._send(400, {"message": "invalid"})
                ARR["delay"][app] = [upd if x["id"] == pid else x for x in ARR["delay"][app]]
                return self._send(202, upd)
            if sub == "history":
                failed = q.get("eventType") == "4"
                if app == "radarr":
                    recs = [{"id": i, "date": x["date"], "eventType": "downloadFailed" if failed else "downloadFolderImported",
                             "sourceTitle": x["movie"], "quality": {"quality": {"name": "WEBDL-1080p"}},
                             "movie": {"title": x["movie"], "year": 2026}} for i, x in enumerate(ARR["failed" if failed else "imports"])]
                elif app == "sonarr":
                    recs = [{"id": 100 + i, "date": x["date"], "sourceTitle": x["series"], "quality": {"quality": {"name": "WEBDL-1080p"}},
                             "series": {"title": x["series"]}, "episode": {"seasonNumber": x["s"], "episodeNumber": x["e"], "title": "Folge"}}
                            for i, x in enumerate(ARR["ep_failed" if failed else "ep_imports"])]
                else:
                    recs = []
                return self._send(200, {"totalRecords": len(recs), "records": recs})
            if sub == "calendar":
                d = (date.today() + timedelta(days=ARR["cal_days"])).isoformat()
                if app == "radarr":
                    return self._send(200, [{"title": "Dune: Part Three", "year": 2026, "inCinemas": "2026-12-16T00:00:00Z",
                                             "digitalRelease": d + "T00:00:00Z", "hasFile": False}])
                return self._send(200, [{"airDateUtc": d + "T02:00:00Z", "seasonNumber": 3, "episodeNumber": 5, "title": "Neu",
                                         "hasFile": False, "series": {"title": "Severance"}}])
            return self._send(404, {"message": "not found"})
        if app == "sab":
            if q.get("apikey") != "sab-key":
                return self._send(200, {"status": False, "error": "API Key Incorrect"})
            mode = q.get("mode")
            if mode == "version":
                return self._send(200, {"version": "5.1.3"})
            if mode in ("pause", "resume"):
                ARR["sab_paused"] = mode == "pause"
                return self._send(200, {"status": True})
            if mode == "queue":
                return self._send(200, {"queue": {"status": "Paused" if ARR["sab_paused"] else "Downloading", "paused": ARR["sab_paused"],
                                                  "kbpersec": "0.00" if ARR["sab_paused"] else "51200.00", "noofslots": 1, "timeleft": "0:02:40"}})
            return self._send(200, {"error": "not implemented"})
        if app == "qbit":
            sub = path[len("/qbit/api/v2/"):]
            if sub == "auth/login":
                ARR["qbit_logins"] += 1
                form = dict(urllib.parse.parse_qsl(body.decode()))
                if form.get("username") == "admin" and form.get("password") == "qbit-pass":
                    if ARR["qbit_v4"]:                   # 4.x: 200 „Ok.“, Cookie SID
                        self.send_response(200)
                        self.send_header("Set-Cookie", "SID=qsid; HttpOnly; SameSite=Strict; path=/")
                        self.send_header("Content-Type", "text/plain")
                        self.end_headers()
                        self.wfile.write(b"Ok.")
                    else:                                # 5.x: 204 ohne Text, Cookie QBT_SID_<Port>
                        self.send_response(204)
                        self.send_header("Set-Cookie", "QBT_SID_8080=qsid; HttpOnly; SameSite=Strict; "
                                                       "expires=Sun, 06 Dec 2026 12:00:00 GMT; path=/")
                        self.end_headers()
                    return
                self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
                self.wfile.write(b"Fails.")
                return
            if ("SID=qsid" if ARR["qbit_v4"] else "QBT_SID_8080=qsid") != (self.headers.get("Cookie") or ""):
                self.send_response(403); self.end_headers(); self.wfile.write(b"Forbidden")
                return
            if sub == "app/version":
                self.send_response(200); self.send_header("Content-Type", "text/plain"); self.end_headers()
                self.wfile.write(b"v5.1.2")
                return
            if sub == "transfer/info":
                return self._send(200, {"connection_status": ARR["qbit_connection"], "dl_info_speed": 0 if ARR["qbit_stopped"] else 2_000_000,
                                        "up_info_speed": 50_000})
            if sub.startswith("torrents/info"):
                active = q.get("filter") == "active" and not ARR["qbit_stopped"]
                stopped = q.get("filter") == "stopped" and ARR["qbit_stopped"]
                return self._send(200, [{"hash": "abc"}] if active or stopped else [])
            if sub in ("torrents/stop", "torrents/start"):
                ARR["qbit_stopped"] = sub.endswith("stop")
                self.send_response(200); self.end_headers()
                return
            return self._send(404)
        if app == "seerr":
            if self.headers.get("X-Api-Key") != "seerr-key":
                return self._send(403, {"message": "You do not have permission"})
            sub = path[len("/seerr/api/v1/"):]
            if sub == "status":
                return self._send(200, {"version": "3.5.2"})
            if sub == "request":
                flt = q.get("filter")
                res = [r for r in ARR["requests"] if flt != "pending" or r["status"] == 1]
                return self._send(200, {"pageInfo": {"results": len(res)}, "results": res})
            m = re.match(r"request/(\d+)/(approve|decline)$", sub)
            if m and self.command == "POST":
                for r in ARR["requests"]:
                    if r["id"] == int(m[1]):
                        r["status"] = 2 if m[2] == "approve" else 3
                        return self._send(200, r)
                return self._send(404, {"message": "Request not found"})
            if sub.startswith("movie/693134"):
                return self._send(200, {"title": "Dune: Teil Drei", "releaseDate": "2026-12-16", "posterPath": "/dune3.jpg"})
            if sub.startswith("tv/95396"):
                return self._send(200, {"name": "Severance", "firstAirDate": "2022-02-18", "posterPath": "/sev.jpg"})
            return self._send(404, {"message": "not found"})
        if app == "jf":
            if 'Token="jf-key"' not in (self.headers.get("Authorization") or ""):
                return self._send(401)
            sub = path[len("/jf"):]
            if sub == "/System/Info":
                return self._send(200, {"Version": "12.4.0"})
            if sub == "/Items/Counts":
                return self._send(200, {"MovieCount": 3, "SeriesCount": 1, "EpisodeCount": 9})
            if sub == "/Sessions":
                return self._send(200, [{"UserName": "Paula", "DeviceName": "iPhone", "PlayState": {"PositionTicks": 3e10, "IsPaused": False,
                                         "PlayMethod": "DirectPlay"}, "NowPlayingItem": {"Type": "Episode", "SeriesName": "Severance",
                                         "Name": "Hello, Ms. Cobel", "ParentIndexNumber": 2, "IndexNumber": 1, "RunTimeTicks": 6e10}},
                                        {"UserName": "anton", "DeviceName": "TV"}])
            return self._send(404)
        return self._send(404)

    def _ics(self):
        d0 = date.today()
        if "waste" in self.path:
            evs = [("Gelber Sack", d0 + timedelta(days=1)), ("Restmüll", d0 + timedelta(days=4)), ("Papier", d0 + timedelta(days=9))]
            body = "".join(f"BEGIN:VEVENT\r\nUID:w{i}\r\nDTSTART;VALUE=DATE:{d:%Y%m%d}\r\nSUMMARY:{s}\r\nEND:VEVENT\r\n" for i, (s, d) in enumerate(evs))
        else:
            body = (f"BEGIN:VEVENT\r\nUID:a\r\nDTSTART:{d0:%Y%m%d}T160000\r\nDTEND:{d0:%Y%m%d}T170000\r\nSUMMARY:Zahnarzt\r\nLOCATION:Praxis\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:b\r\nDTSTART;VALUE=DATE:{d0 + timedelta(days=2):%Y%m%d}\r\nSUMMARY:Oma Geburtstag\r\nEND:VEVENT\r\n"
                    # jährliche Geburtstage wie im echten Familienkalender („Name 🎂“), dazu eine Feier, die keiner ist
                    f"BEGIN:VEVENT\r\nUID:g1\r\nDTSTART;VALUE=DATE:{d0.replace(year=d0.year - 2) + timedelta(days=5):%Y%m%d}\r\nRRULE:FREQ=YEARLY\r\nSUMMARY:Anna-Lena Beispiel 🎂\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:g2\r\nDTSTART;VALUE=DATE:{d0 + timedelta(days=20):%Y%m%d}\r\nSUMMARY:Geburtstag von Max\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:g3\r\nDTSTART;VALUE=DATE:{d0 + timedelta(days=6):%Y%m%d}\r\nSUMMARY:Kindergeburtstag bei Mia\r\nEND:VEVENT\r\n"
                    f"BEGIN:VEVENT\r\nUID:c\r\nDTSTART:{d0 - timedelta(days=7):%Y%m%d}T180000\r\nDTEND:{d0 - timedelta(days=7):%Y%m%d}T190000\r\n"
                    f"RRULE:FREQ=WEEKLY\r\nSUMMARY:Fußball Training\r\nEND:VEVENT\r\n")
        raw = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:mock\r\n" + body + "END:VCALENDAR\r\n").encode()
        self.send_response(200); self.send_header("Content-Type", "text/calendar"); self.send_header("Content-Length", str(len(raw))); self.end_headers()
        self.wfile.write(raw)

    def _immich(self):
        if self.headers.get("x-api-key") != "immich-key":
            return self._send(401, {"message": "Invalid API key"})
        if self.path.endswith("/server/version"):
            return self._send(200, {"major": 3, "minor": 2, "patch": 4})
        if "/memories" in self.path:
            if re.search(r"for=[^&]*T", self.path):                            # wie Immich 3: nur JJJJ-MM-TT
                return self._send(400, {"message": "Validation failed", "errors": [{"code": "invalid_format", "format": "date"}]})
            return self._send(200, [{"type": "on_this_day", "data": {"year": date.today().year - 3},
                                     "assets": [{"id": "a1", "type": "IMAGE"}, {"id": "a2", "type": "IMAGE"}]}])
        if self.path.endswith("/albums"):
            return self._send(200, ALBUMS)
        if self.path.endswith("/search/random"):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            ids = list(FRAME)[:5] if body.get("albumIds") else (list(FRAME)[:7] if body.get("isFavorite") else list(FRAME))
            return self._send(200, [{"id": i, "type": "IMAGE", "localDateTime": f"202{n % 5}-0{n + 1}-15T10:00:00.000Z", "visibility": "timeline",
                                     "isTrashed": False, "width": FRAME[i][0], "height": FRAME[i][1],
                                     "exifInfo": {"city": ["Stuttgart", "", "Lissabon"][n % 3]}} for n, i in enumerate(ids)]
                              + [{"id": "versteckt", "type": "IMAGE", "visibility": "locked", "localDateTime": "2024-01-01T00:00:00.000Z"}])
        m = re.search(r"/assets/([^/]+)/thumbnail", self.path)
        if m:
            fid = m.group(1)
            if fid in FRAME:
                img, ctype = png(*FRAME[fid]), "image/png"
            elif fid in ("a1", "a2"):
                img, ctype = png(480, 360, 30 if fid == "a1" else 210), "image/png"
            else:
                return self._send(404)
            self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(img))); self.end_headers()
            self.wfile.write(img)
            return
        self._send(404)

    def _ha(self):
        if self.headers.get("Authorization") != "Bearer ha-token":
            return self._send(401, {"message": "Unauthorized"})
        path, _, query = self.path[len("/ha/api"):].partition("?")
        if path.startswith("/__todo") or path.startswith("/services/todo/"):
            return self._todo(path, query)
        if path == "/__ai" or path == "/services/ai_task/generate_data":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}") if self.command == "POST" else {}
            if path == "/__ai":
                if "fail" in body:
                    ai_state["fail"] = bool(body["fail"])
                return self._send(200, ai_state)
            if "return_response" not in query or body.get("entity_id") != "ai_task.claude_ai_task":
                return self._send(400, {"message": "bad ai_task call"})
            ai_state["calls"] += 1
            if body.get("task_name") == "Buchwert schätzen":
                ai_state["books"] = ai_state.get("books", 0) + 1
                first = "1. Auflage / 1. Druck: Ja" in body.get("instructions", "")
                data = "Das kann ich leider nicht." if ai_state["fail"] else "Hier meine Schätzung:\n```json\n" + json.dumps(
                    {"privat_min": 300 if first else 5, "privat_max": 600 if first else 9, "privat_typisch": 400 if first else 6,
                     "ankauf": 0 if first else 1.4, "empfehlung": "sammler" if first else "privat",
                     "wo": "eBay mit Fotos vom Impressum." if first else "booklooker oder Kleinanzeigen.",
                     "sicherheit": "mittel", "sammlerstueck": first, "begruendung": "Erstdruck ist gesucht." if first else "Häufige Ausgabe.",
                     "erstausgabe_merkmale": "Impressum: 1. Auflage 1998, Zahlenreihe endet auf 1." if first else "",
                     "wert_treiber": ["Zustand", "Schutzumschlag"]}, ensure_ascii=False) + "\n```"
                return self._send(200, {"changed_states": [], "service_response": {"conversation_id": "x", "data": data}})
            if body.get("task_name") == "Arr-Neuigkeiten":
                ai_state["news"] = ai_state.get("news", 0) + 1
                ver = re.search(r"Release-Notes von (.+?) für", body.get("instructions", ""))
                data = "Das kann ich leider nicht." if ai_state["fail"] else (
                    f"Gern:\n• Neu in {ver.group(1) if ver else '?'}: Filme nach Qualität filtern\n• Behoben: Import von Freebox\n"
                    "• Sicherheit: Hostnamen werden geprüft\n• Vierter Punkt zu viel")
                return self._send(200, {"changed_states": [], "service_response": {"conversation_id": "x", "data": data}})
            data = "Das kann ich leider nicht." if ai_state["fail"] else fake_ai(body.get("instructions", ""))
            return self._send(200, {"changed_states": [], "service_response": {"conversation_id": "x", "data": data}})
        if self.command == "GET" and path == "/config":
            return self._send(200, {"version": "2026.11.0", "location_name": "Home"})
        if path == "/__tonies":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}") if self.command == "POST" else {}
            if body.get("reset"):
                tonie_state.update(rows=json.loads(json.dumps(TONIES_START)), fail=False, found=json.loads(json.dumps(TONIES_FOUND)),
                                   history={}, hist_fail=False)
            for k in ("rows", "found", "history"):
                if k in body:
                    tonie_state[k] = body[k]
            for k in ("fail", "hist_fail"):
                if k in body:
                    tonie_state[k] = bool(body[k])
            return self._send(200, tonie_state)
        if self.command == "GET" and path.startswith("/history/period/"):
            # wie Home Assistant: je Gerät eine Liste; die erste Zeile ist der Zustand zu Beginn (wenn es davor einen gab)
            # und trägt als einzige die Geräte-ID, alle weiteren nur Zustand und Zeit
            q = urllib.parse.parse_qs(query, keep_blank_values=True)
            try:
                start = datetime.fromisoformat(urllib.parse.unquote(path[len("/history/period/"):])).timestamp()
                end = datetime.fromisoformat(q["end_time"][0]).timestamp()
            except (KeyError, ValueError):
                return self._send(400, {"message": "Invalid datetime"})
            if "minimal_response" not in q or "no_attributes" not in q or start >= end:
                return self._send(400, {"message": "unerwartete Verlaufs-Abfrage"})
            tonie_state["hist_calls"] += 1
            if tonie_state["hist_fail"]:
                return self._send(500, {"message": "Server got itself in trouble"})

            def iso(t):
                return datetime.fromtimestamp(t, timezone.utc).isoformat()
            out = []
            for eid in q.get("filter_entity_id", [""])[0].split(","):
                rows = sorted((float(t), str(v)) for t, v in tonie_state["history"].get(eid) or [])
                before = [r for r in rows if r[0] < start]
                seq = ([(start, before[-1][1])] if before else []) + [r for r in rows if start <= r[0] < end]
                if seq:
                    out.append([{"entity_id": eid, "state": seq[0][1], "attributes": {}, "last_changed": iso(seq[0][0]), "last_updated": iso(seq[0][0])}]
                               + [{"state": v, "last_changed": iso(t)} for t, v in seq[1:]])
            return self._send(200, out)
        if self.command == "POST" and path == "/template":
            # wie Home Assistant: rechnet die Vorlage aus und antwortet mit Text (hier: dem JSON, das die Vorlage ausgibt)
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if "integration_entities('toniebox')" not in str(body.get("template")) or "tojson" not in str(body.get("template")):
                return self._send(400, {"message": "Error rendering template: unbekannte Vorlage"})
            found = "'boxes': ns.boxes" in str(body.get("template"))        # Vorlage der Hitliste: Boxen und Kennungen
            tonie_state["finds" if found else "calls"] += 1
            if tonie_state["fail"]:
                return self._send(500, {"message": "Server got itself in trouble"})
            out = json.dumps(tonie_state["found"] if found else tonie_state["rows"]).encode()
            self.send_response(200); self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(out))); self.end_headers()
            self.wfile.write(out)
            return
        if self.command == "POST" and path == "/__hide":
            ha_hidden["part"] = str(json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}").get("part") or "")
            return self._send(200, ha_hidden)
        gone = lambda eid: bool(ha_hidden["part"]) and ha_hidden["part"] in eid  # noqa: E731
        if self.command == "GET" and path == "/states":
            todos = [ha_entity(e, str(sum(i["status"] == "needs_action" for i in items)), TODO_NAMES[e], supported_features=TODO_FEATURES[e])
                     for e, items in TODO.items()]
            return self._send(200, [e for e in HA.values() if not gone(e["entity_id"])] + todos
                              + [ha_entity("ai_task.claude_ai_task", "unknown", "Claude AI Task")])
        m = re.fullmatch(r"/(camera|image)_proxy/([a-z0-9_.]+)", path)
        if self.command == "GET" and m:
            if m.group(2) not in HA or not m.group(2).startswith(m.group(1) + "."):
                return self._send(404, {"message": "Entity not found."})
            img = png(640, 360, 200) if m.group(1) == "camera" else png(240, 240, 30)
            self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Content-Length", str(len(img)))
            self.end_headers()
            self.wfile.write(img)
            return
        m = re.fullmatch(r"/states/([a-z0-9_.]+)", path)
        if self.command == "GET" and m:
            return (self._send(200, HA[m.group(1)]) if m.group(1) in HA and not gone(m.group(1))
                    else self._send(404, {"message": "Entity not found."}))
        if self.command == "POST" and m and m.group(1) in HA:     # wie Home Assistant: Zustand setzen, last_changed nur bei Änderung
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            e = HA[m.group(1)]
            if str(body.get("state")) != e["state"] or "last_changed" not in e or body.get("touch"):
                e["last_changed"] = datetime.fromtimestamp(time.time() - float(body.get("ago", 0)), timezone.utc).isoformat()
            e["state"] = str(body.get("state", e["state"]))
            if isinstance(body.get("attributes"), dict):
                e.setdefault("attributes", {}).update(body["attributes"])
            return self._send(200, e)
        m = re.fullmatch(r"/services/([a-z0-9_]+)/([a-z0-9_]+)", path)
        if self.command == "POST" and m:
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            eid = body.get("entity_id", "")
            ha_calls.append((m.group(1), m.group(2), eid))
            print("HA CALL", m.group(1), m.group(2), eid, flush=True)
            if eid in HA and m.group(2) in ("turn_on", "turn_off") and m.group(1) in ("light", "switch"):
                HA[eid]["state"] = "on" if m.group(2) == "turn_on" else "off"
            return self._send(200, [])
        if self.command == "GET" and path == "/__calls":
            return self._send(200, ha_calls)
        self._send(404, {"message": "Not found"})

    def _todo(self, path, query):
        """todo.get_items/update_item/add_item/remove_item wie Home Assistant (400 bei ungültigen Aufrufen)."""
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}") if self.command == "POST" else {}
        m = re.fullmatch(r"/__todo/([a-z0-9_.]+)", path)
        with todo_lock:
            if m and m.group(1) in TODO:
                if self.command == "POST":
                    TODO[m.group(1)] = [todo_item(i["summary"], i.get("status", "needs_action"), i.get("description"), i.get("uid")) for i in body]
                return self._send(200, TODO[m.group(1)])
            if path == "/__todo" and self.command == "GET":
                return self._send(200, {"items": TODO, "calls": todo_calls})
            if path == "/__todo_reset":
                TODO.clear()
                TODO.update(json.loads(json.dumps(TODO_START)))
                todo_calls.clear()
                todo_fail[0] = 0
                return self._send(200, {})
            if path == "/__todo_fail":
                todo_fail[0] = int(body.get("n", 0))
                return self._send(200, {"n": todo_fail[0]})
            service = path.rsplit("/", 1)[-1]
            eid = body.get("entity_id", "")
            todo_calls.append([service, eid, {k: v for k, v in body.items() if k != "entity_id"}])
            if todo_fail[0] > 0:
                todo_fail[0] -= 1
                return self._send(503, {"message": "Service Unavailable"})
            if eid not in TODO:
                return self._send(400, {"message": f"Entity {eid} not found"})
            items, feat = TODO[eid], TODO_FEATURES[eid]
            find = lambda key: next((i for i in items if i["uid"] == key or i["summary"] == key), None)     # noqa: E731
            if "description" in body and not feat & 64:
                return self._send(400, {"message": "Entity does not support setting field 'description'"})
            if service == "get_items":
                if "return_response" not in query:
                    return self._send(400, {"message": "Service call requires responses but caller did not ask for responses"})
                return self._send(200, {"changed_states": [], "service_response": {eid: {"items": items}}})
            if service == "update_item":
                it = find(body.get("item"))
                if not feat & 4 or it is None:
                    return self._send(400, {"message": "Unable to find To-do item"})
                if "status" in body:
                    it["status"] = body["status"]
                if "description" in body:
                    it["description"] = body["description"]
                return self._send(200, [])
            if service == "add_item":
                if not feat & 1:
                    return self._send(400, {"message": "Entity does not support adding items"})
                same = next((i for i in items if i["summary"].lower() == body["item"].lower()), None)
                if same and eid == "todo.einkauf":          # Bring!: gleicher Name kommt aus dem Verlauf zurück
                    same["status"] = "needs_action"
                    if "description" in body:
                        same["description"] = body["description"]
                else:
                    items.append(todo_item(body["item"], description=body.get("description", "") if feat & 64 else None))
                return self._send(200, [])
            if service == "remove_item":
                keys = body.get("item") if isinstance(body.get("item"), list) else [body.get("item")]
                TODO[eid] = [i for i in items if i["uid"] not in keys and i["summary"] not in keys]
                return self._send(200, [])
        return self._send(400, {"message": "unknown"})

    def _books(self):
        path, _, query = self.path.partition("?")
        args = dict(urllib.parse.parse_qsl(query))
        if path == "/dnb/sru":
            body = dnb_sru(args.get("query", ""))
            self.send_response(200); self.send_header("Content-Type", "application/xml"); self.end_headers()
            return self.wfile.write(body)
        if path == "/ol/isbn/9783551551672.json":
            return self._send(200, {"title": "Harry Potter und der Stein der Weisen", "publishers": ["Carlsen"], "publish_date": "2000",
                                    "number_of_pages": 335, "physical_format": "Paperback"})
        if path.startswith("/ol/isbn/"):
            return self._send(404, {"error": "notfound"})
        if path == "/ol/search.json" and args.get("q"):
            docs = [{"title": "The Hobbit", "author_name": ["J. R. R. Tolkien"], "first_publish_year": 1937,
                     "isbn": ["0261102214", "9780261102217"]}] if "hobbit" in args["q"].lower() else []
            return self._send(200, {"numFound": len(docs), "docs": docs})
        if path == "/ol/search.json":
            docs = [{"title": "Harry Potter and the Philosopher's Stone", "author_name": ["J. K. Rowling"], "first_publish_year": 1997,
                     "edition_count": 400}] if args.get("isbn") in ("9783551551672", "9783551354013") else []
            return self._send(200, {"numFound": len(docs), "docs": docs})
        if path == "/ebay/buy/browse/v1/item_summary/search":
            if self.headers.get("Authorization") != "Bearer ebay-token" or self.headers.get("X-EBAY-C-MARKETPLACE-ID") != "EBAY_DE":
                return self._send(401, {"errors": [{"message": "Invalid access token"}]})
            book_calls["ebay"] += 1
            return self._send(200, ebay_search(args.get("q", "")))
        if path == "/ebay/__calls":
            return self._send(200, book_calls)
        self._send(404)

    def _tonies(self):
        """Katalog (toniesV2.json) und Produktseiten, wie tonies.com sie ausliefert: Daten als JSON im Seitenquelltext."""
        path = self.path.partition("?")[0]
        if path == "/tonies/__state":
            if self.command == "POST":
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                tonie_state.update({k: bool(body[k]) for k in ("page_fail", "catalog_fail") if k in body})
            return self._send(200, {k: v for k, v in tonie_state.items() if k != "rows"})
        if path == "/tonies/toniesV2.json":
            tonie_state["catalog"] += 1
            return self._send(503, {"message": "busy"}) if tonie_state["catalog_fail"] else self._send(200, TONIE_CATALOG)
        if path.startswith("/tonies/web/"):
            tonie_state["pages"] += 1
            if tonie_state["page_fail"]:
                return self._send(503, {"message": "busy"})
            product = TONIE_PAGES.get(path[len("/tonies/web/"):])
            page = ("<!doctype html><html><head><title>tonies</title></head><body><div id=\"__next\"></div>"
                    "<script id=\"__NEXT_DATA__\" type=\"application/json\">"
                    # wie Next.js: „<“ steht im eingebetteten JSON als \\u003c, sonst endete das Skript mitten im Text
                    + json.dumps({"props": {"pageProps": {"product": product}}, "page": "/[...slug]"}).replace("<", "\\u003c")
                    + "</script></body></html>").encode()
            self.send_response(200 if product else 404); self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page))); self.end_headers()
            self.wfile.write(page)
            return
        self._send(404)

    def _bnet(self):
        if self.headers.get("Authorization") != "Bearer bnet-token":
            return self._send(401, {"code": 401})
        if "namespace=dynamic-forever-eu" not in self.path:
            return self._send(404, {"code": 404})
        names = {1: "PvP", 2: "Normal", 3: "Rollenspiel", 15: "Rollenspiel-PvP"}
        path = self.path.split("?")[0]
        if path.endswith("/data/wow/ruleset/index"):
            return self._send(200, {"rulesets": [{"id": i, "name": n, "key": {"href": f"x/{i}"}} for i, n in names.items()]})
        m = re.search(r"/data/wow/ruleset/(\d+)$", path)
        if m and int(m.group(1)) in names:
            i = int(m.group(1))
            return self._send(200, {"id": i, "name": names[i], "status": {"type": "DOWN" if i == 1 else "UP", "name": "Offline" if i == 1 else "Online"},
                                    "population": {"type": "HIGH", "name": "Hoch"}})
        self._send(404, {"code": 404})

    def do_POST(self):
        if self.path == "/__ftp":
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            if "code" in body:
                ftp_state["code"] = body["code"]
            for path, b64 in (body.get("files") or {}).items():
                if b64 is None:
                    ftp_state["files"].pop(path, None)
                else:
                    ftp_state["files"][path] = base64.b64decode(b64)
            if body.get("clear_log"):
                ftp_state["log"].clear()
            return self._send(200, {"files": sorted(ftp_state["files"])})
        if self.path.startswith("/immich/api/"):
            return self._immich()
        if self.path.startswith(("/radarr/", "/sonarr/", "/prowlarr/", "/sab/", "/qbit/", "/seerr/", "/jf/", "/recyclarr/", "/__arr", "/gh/")):
            return self._arr()
        if self.path.startswith("/ha/api/"):
            return self._ha()
        if self.path == "/tonies/__state":
            return self._tonies()
        if self.path.startswith("/ebay/token"):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            good = self.headers.get("Authorization") == "Basic " + base64.b64encode(b"ebay-id:ebay-secret").decode()
            if not good or "grant_type=client_credentials" not in body or "api_scope" not in body:
                return self._send(401, {"error": "invalid_client"})
            book_calls["token"] += 1
            return self._send(200, {"access_token": "ebay-token", "expires_in": 7200, "token_type": "Application Access Token"})
        if self.path.startswith("/bnet/token"):
            body = self.rfile.read(int(self.headers["Content-Length"])).decode()
            ok = self.headers.get("Authorization") == "Basic " + base64.b64encode(b"bnet-id:bnet-secret").decode()
            if not ok or "grant_type=client_credentials" not in body:
                return self._send(401, {"error": "invalid_client"})
            return self._send(200, {"access_token": "bnet-token", "token_type": "bearer", "expires_in": 86399})
        if self.path.startswith("/__up"):
            self.rfile.read(int(self.headers["Content-Length"]))
            return self._send(200, {})
        if self.path.startswith("/ntfy/") or self.path.startswith("/hook"):
            msg = self.rfile.read(int(self.headers["Content-Length"])).decode()
            print("NOTIFY", self.path, self.headers.get("Title"), self.headers.get("Priority"), repr(msg), flush=True)
            return self._send(200, {"id": "x"})
        if not self._auth():
            return
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        print("IONOS BODY", body, flush=True)
        if self.path == "/zones/z1/records":
            for r in body:
                if r["name"] == "cname.example.de":
                    return self._send(400, [{"code": "RECORD_CONFLICT", "message": "CNAME exists"}])
                records.setdefault(r["name"], {"A": [], "AAAA": []})[r["type"]].append(r["content"])
            return self._send(201, [{"id": str(uuid.uuid4())}])
        b = str(uuid.uuid4())
        bulks[b] = body
        self._send(200, {"bulkId": b, "updateUrl": f"http://127.0.0.1:8765/dyndns-update?q={b}", **body})

    # --- CalDAV wie bei iCloud ------------------------------------------------
    def do_PROPFIND(self):
        self._caldav()

    def do_REPORT(self):
        self._caldav()

    def _multistatus(self, responses):
        def resp(href, props, missing=""):
            extra = (f"<d:propstat><d:prop>{missing}</d:prop><d:status>HTTP/1.1 404 Not Found</d:status></d:propstat>"
                     if missing else "")
            return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop>{props}</d:prop>"
                    f"<d:status>HTTP/1.1 200 OK</d:status></d:propstat>{extra}</d:response>")
        raw = ('<?xml version="1.0" encoding="UTF-8"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav" '
               'xmlns:a="http://apple.com/ns/ical/">' + "".join(resp(*r) for r in responses) + "</d:multistatus>").encode()
        self.send_response(207); self.send_header("Content-Type", "application/xml; charset=utf-8")
        self.send_header("Content-Length", str(len(raw))); self.end_headers()
        self.wfile.write(raw)

    def _caldav(self):
        if self.path.startswith("/.well-known/caldav"):
            self.send_response(301); self.send_header("Location", "/caldav/"); self.send_header("Content-Length", "0"); self.end_headers()
            return
        if not self.path.startswith("/caldav/"):
            return self._send(404)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        print("CALDAV", self.command, self.path, "Depth", self.headers.get("Depth"), flush=True)
        if self.headers.get("Authorization") != CALDAV_AUTH:
            return self._send(401)
        home = "/caldav/123/calendars/"
        cals = [  # (Pfad, Name, Farbe, Komponenten, Reihenfolge)
            ("home/", "Privat", "#1BADF8FF", "VEVENT", 1),
            ("family-shared/", "Familie &amp; Kinder", "#FF2968FF", "VEVENT", 2),
            ("tasks/", "Erinnerungen", "#CC73E1FF", "VTODO", 3),
        ]
        if self.path == "/caldav/":
            return self._multistatus([("/caldav/", "<d:current-user-principal><d:href>/caldav/123/principal/</d:href></d:current-user-principal>")])
        CARDNS = 'xmlns:card="urn:ietf:params:xml:ns:carddav"'
        books = "/caldav/123/carddavhome/"
        if self.path == "/caldav/123/principal/" and "addressbook-home-set" in body:
            return self._multistatus([(self.path, f"<card:addressbook-home-set {CARDNS}><d:href>http://localhost:8765{books}</d:href></card:addressbook-home-set>")])
        if self.path == books and self.command == "PROPFIND":
            return self._multistatus([(books, "<d:resourcetype><d:collection/></d:resourcetype>"),
                                      (books + "card/", f"<d:resourcetype><d:collection/><card:addressbook {CARDNS}/></d:resourcetype>")])
        if self.path == books + "card/" and self.command == "REPORT" and "addressbook-query" in body:
            d0 = date.today()
            a, m = d0 + timedelta(days=5), d0 + timedelta(days=20)
            cards = [   # (Datei, vCard) – wie iCloud: BDAY;value=date, Jahr 1604 = unbekannt; eine Zeile umbrochen
                ("anna.vcf", f"BEGIN:VCARD\r\nVERSION:3.0\r\nN:Beispiel;Anna-Lena;;;\r\nFN:Anna-Lena Beis\r\n piel\r\nBDAY;value=date:1990-{a:%m-%d}\r\nEND:VCARD\r\n"),
                ("erika.vcf", f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Erika Beispiel\r\nBDAY;value=date:1960-{a:%m-%d}\r\nEND:VCARD\r\n"),
                ("max.vcf", f"BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Max Mustermann\r\nitem1.BDAY;value=date:1604-{m:%m-%d}\r\nEND:VCARD\r\n"),
                ("firma.vcf", "BEGIN:VCARD\r\nVERSION:3.0\r\nFN:Praxis Dr. Müller\r\nEND:VCARD\r\n"),
            ]
            return self._multistatus([(self.path + n, f"<card:address-data {CARDNS}>{escape(v)}</card:address-data>") for n, v in cards])
        if self.path == "/caldav/123/principal/":
            # iCloud nennt hier einen anderen Server (pXX-caldav.icloud.com) – hier localhost statt 127.0.0.1
            return self._multistatus([(self.path, f"<c:calendar-home-set><d:href>http://localhost:8765{home}</d:href></c:calendar-home-set>")])
        if self.path == home and self.command == "PROPFIND":
            out = [(home, "<d:resourcetype><d:collection/></d:resourcetype>")]
            if self.headers.get("Depth") == "1":
                rw = "<d:privilege><d:read/></d:privilege><d:privilege><d:write/></d:privilege><d:privilege><d:write-content/></d:privilege><d:privilege><d:bind/></d:privilege>"
                out += [(home + p, f"<d:resourcetype><d:collection/><c:calendar/></d:resourcetype><d:displayname>{n}</d:displayname>"
                                   f'<c:supported-calendar-component-set><c:comp name="{comp}"/></c:supported-calendar-component-set>'
                                   f"<a:calendar-color>{col}</a:calendar-color><a:calendar-order>{o}</a:calendar-order>"
                                   f"<d:current-user-privilege-set>{'<d:privilege><d:read/></d:privilege>' if p == 'family-shared/' else rw}</d:current-user-privilege-set>")
                        for p, n, col, comp, o in cals]
                out += [(home + "inbox/", "<d:resourcetype><d:collection/><c:schedule-inbox/></d:resourcetype>", "<d:displayname/>")]
            return self._multistatus(out)
        if self.command == "PROPFIND" and self.path in (home + "home/", home + "family-shared/"):
            return self._multistatus([(self.path, f'<cs:getctag xmlns:cs="http://calendarserver.org/ns/">tag-{caldav_rev[0]}</cs:getctag>')])
        if self.command == "REPORT" and "time-range" in body and self.path in (home + "home/", home + "family-shared/"):
            d0 = date.today()
            tz = ("BEGIN:VTIMEZONE\r\nTZID:Europe/Berlin\r\nBEGIN:STANDARD\r\nDTSTART:19701025T030000\r\nRRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\n"
                  "TZOFFSETFROM:+0200\r\nTZOFFSETTO:+0100\r\nEND:STANDARD\r\nBEGIN:DAYLIGHT\r\nDTSTART:19700329T020000\r\n"
                  "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU\r\nTZOFFSETFROM:+0100\r\nTZOFFSETTO:+0200\r\nEND:DAYLIGHT\r\nEND:VTIMEZONE\r\n")
            if self.path.endswith("home/"):
                events = [("arzt.ics", f"BEGIN:VEVENT\r\nUID:arzt\r\nDTSTART;TZID=Europe/Berlin:{d0:%Y%m%d}T093000\r\n"
                                       f"DTEND;TZID=Europe/Berlin:{d0:%Y%m%d}T100000\r\nSUMMARY:Arzt (privat)\r\nLOCATION:Praxis Dr. Müller\r\nEND:VEVENT\r\n"),
                          ("urlaub.ics", f"BEGIN:VEVENT\r\nUID:urlaub\r\nDTSTART;VALUE=DATE:{d0 + timedelta(days=1):%Y%m%d}\r\n"
                                         f"DTEND;VALUE=DATE:{d0 + timedelta(days=2):%Y%m%d}\r\nSUMMARY:Urlaub planen\r\nEND:VEVENT\r\n")]
            else:  # wöchentliche Serie seit 2 Wochen; heute ausnahmsweise später (RECURRENCE-ID)
                s0 = d0 - timedelta(days=14)
                events = [("schwimmen.ics", f"BEGIN:VEVENT\r\nUID:schwimmen\r\nDTSTART;TZID=Europe/Berlin:{s0:%Y%m%d}T170000\r\n"
                                            f"DTEND;TZID=Europe/Berlin:{s0:%Y%m%d}T180000\r\nRRULE:FREQ=WEEKLY\r\nSUMMARY:Schwimmkurs & Co\r\nEND:VEVENT\r\n"
                                            f"BEGIN:VEVENT\r\nUID:schwimmen\r\nRECURRENCE-ID;TZID=Europe/Berlin:{d0:%Y%m%d}T170000\r\n"
                                            f"DTSTART;TZID=Europe/Berlin:{d0:%Y%m%d}T183000\r\nDTEND;TZID=Europe/Berlin:{d0:%Y%m%d}T193000\r\n"
                                            f"SUMMARY:Schwimmkurs & Co (verschoben)\r\nEND:VEVENT\r\n")]
            out = []
            for name, ev in events:  # je Termin ein VCALENDAR, XML-maskiert wie bei iCloud
                ics = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:mock-icloud\r\n" + tz + ev + "END:VCALENDAR\r\n"
                out.append((self.path + name, f'<d:getetag>"1"</d:getetag><c:calendar-data>{escape(ics)}</c:calendar-data>'))
            for path, ics in caldav_files.items():      # vom Dashboard angelegt (ohne Zeitfilter – reicht für die Tests)
                if path.startswith(self.path):
                    out.append((path, f'<d:getetag>"2"</d:getetag><c:calendar-data>{escape(ics)}</c:calendar-data>'))
            return self._multistatus(out)
        self._send(404)

    def _caldav_file(self):
        """PUT/DELETE einer einzelnen Termin-Datei, wie es das Dashboard beim Anlegen und Löschen macht."""
        if self.headers.get("Authorization") != CALDAV_AUTH:
            return self._send(401)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        print("CALDAV", self.command, self.path, flush=True)
        if not re.fullmatch(r"/caldav/123/calendars/(home|family-shared)/[\w.-]+\.ics", self.path):
            return self._send(404)
        if "/family-shared/" in self.path:
            return self._send(403)
        if self.command == "PUT":
            if self.path in caldav_files and self.headers.get("If-None-Match") == "*":
                return self._send(412)
            if "BEGIN:VEVENT" not in body or "text/calendar" not in self.headers.get("Content-Type", ""):
                return self._send(400)
            caldav_files[self.path] = body
            caldav_rev[0] += 1
            return self._send(201)
        caldav_rev[0] += 1
        return self._send(204 if caldav_files.pop(self.path, None) else 404)

    def do_PUT(self):
        if self.path.startswith("/caldav/"):
            return self._caldav_file()
        if self.path.startswith(("/radarr/", "/sonarr/")):
            return self._arr()
        self._send(404)

    def do_DELETE(self):
        if self.path.startswith("/caldav/"):
            return self._caldav_file()
        if self.path.startswith(("/radarr/", "/sonarr/", "/prowlarr/", "/sab/", "/qbit/", "/seerr/", "/jf/", "/recyclarr/", "/__arr", "/gh/")):
            return self._arr()
        bid = self.path.rsplit("/", 1)[-1]
        if self.path == "/dyndns":
            bulks.clear()
            return self._send(200)
        if bid in bulks:
            del bulks[bid]
            return self._send(200)
        self._send(404, {"code": "NOT_FOUND"})


# --------------------------------------------------------------------------- #
REALM, NONCE, USER, PW = "F!Box SOAP-Auth", "ABCDEF0123456789", "fritz_dyndns", "test1234"
ddns = {"NewEnabled": "0", "NewProviderName": "", "NewUpdateURL": "", "NewDomain": "",
        "NewStatusIPv4": "unknown", "NewStatusIPv6": "unknown", "NewUsername": "",
        "NewMode": "ddns_v4", "NewServerIPv4": "", "NewServerIPv6": ""}
wlan = {1: ["Heimnetz", "1", "n", "6"], 2: ["Heimnetz", "1", "ac", "36"], 3: ["Gastzugang", "0", "n", "6"]}
SERVICES = {"DeviceInfo:1": "/upnp/control/deviceinfo", "X_AVM-DE_RemoteAccess:1": "/upnp/control/x_remote",
            "Hosts:1": "/upnp/control/hosts", "UserInterface:1": "/upnp/control/userif", "WANIPConnection:1": "/upnp/control/wanipconnection1",
            **{f"WLANConfiguration:{i}": f"/upnp/control/wlanconfig{i}" for i in (1, 2, 3)}}
HOSTLIST = """<List><Item><Index>1</Index><IPAddress>192.168.178.37</IPAddress><MACAddress>AA:BB:CC:00:00:01</MACAddress>
<Active>1</Active><HostName>pve</HostName><InterfaceType>Ethernet</InterfaceType><X_AVM-DE_Speed>1000</X_AVM-DE_Speed></Item>
<Item><Index>2</Index><IPAddress>192.168.178.20</IPAddress><MACAddress>AA:BB:CC:00:00:02</MACAddress>
<Active>0</Active><HostName>gaming-pc</HostName><InterfaceType>Ethernet</InterfaceType></Item>
<Item><Index>3</Index><IPAddress>192.168.178.55</IPAddress><MACAddress>AA:BB:CC:00:00:03</MACAddress>
<Active>1</Active><HostName>handy</HostName><InterfaceType>802.11</InterfaceType><X_AVM-DE_Guest>1</X_AVM-DE_Guest></Item></List>"""


def md5(s):
    return hashlib.md5(s.encode()).hexdigest()


class Fritz(BaseHTTPRequestHandler):
    def log_message(self, *a):
        print("FRITZ", self.command, self.path, (self.headers.get("SOAPAction") or "").split("#")[-1], flush=True)

    def _xml(self, xml: bytes, code=200):
        self.send_response(code)
        self.send_header("Content-Type", "text/xml")
        self.send_header("Content-Length", str(len(xml)))
        self.end_headers()
        self.wfile.write(xml)

    def do_GET(self):
        if self.path == "/tr64desc.xml":
            svc = "".join(f"<service><serviceType>urn:dslforum-org:service:{k}</serviceType><controlURL>{v}</controlURL></service>"
                          for k, v in SERVICES.items())
            return self._xml(f"<root>{svc}</root>".encode())
        if self.path.startswith("/hostlist.xml"):
            return self._xml(HOSTLIST.encode())
        self._xml(b"", 404)

    def _digest_ok(self):
        h = self.headers.get("Authorization", "")
        if not h.startswith("Digest "):
            return False
        f = dict(re.findall(r'(\w+)="?([^",]+)"?', h[7:]))
        ha1 = md5(f"{f.get('username')}:{REALM}:{PW}")
        ha2 = md5(f"POST:{f.get('uri')}")
        exp = md5(f"{ha1}:{f.get('nonce')}:{f.get('nc')}:{f.get('cnonce')}:{f.get('qop')}:{ha2}")
        return f.get("username") == USER and f.get("response") == exp

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"])).decode()
        if not self._digest_ok():
            self.send_response(401)
            self.send_header("WWW-Authenticate", f'Digest realm="{REALM}", nonce="{NONCE}", algorithm=MD5, qop="auth"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        urn, action = self.headers["SOAPAction"].strip('"').split("#")
        args = {k: v.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
                for k, v in re.findall(r"<(New[\w-]+)>(.*?)</\1>", body, re.S)}
        out = {}
        wl = int(self.path[-1]) if "wlanconfig" in self.path else None
        if action == "SetDDNSConfig":
            print("FRITZ SET", {k: v for k, v in args.items() if k != "NewPassword"}, flush=True)
            ddns.update({k: v for k, v in args.items() if k != "NewPassword"})
            ddns["NewStatusIPv4"] = "updated" if ddns["NewEnabled"] == "1" else "offline"
        elif action == "GetDDNSInfo":
            out = ddns
        elif action == "GetInfo" and "x_remote" in self.path:
            out = {"NewEnabled": "1", "NewPort": "47123", "NewUsername": "x"}
        elif action == "GetInfo" and "userif" in self.path:
            out = {"NewUpgradeAvailable": "1", "NewX_AVM-DE_Version": "8.30"}
        elif action == "GetBeaconType":
            out = {"NewBeaconType": "11i"}
        elif action == "GetInfo" and wl:
            s = wlan[wl]
            out = {"NewEnable": s[1], "NewStatus": "Up" if s[1] == "1" else "Disabled", "NewSSID": s[0],
                   "NewStandard": s[2], "NewChannel": s[3]}
        elif action == "GetInfo":
            out = {"NewModelName": "FRITZ!Box 6660 Cable (Fake)", "NewSoftwareVersion": "252.08.25", "NewUpTime": "8640000"}
        elif action == "GetSecurityKeys":
            out = {"NewKeyPassphrase": "geheim;123"}
        elif action == "SetEnable":
            wlan[wl][1] = args["NewEnable"]
        elif action == "GetExternalIPAddress":
            out = {"NewExternalIPAddress": "85.0.0.1"}
        elif action == "X_AVM-DE_GetHostListPath":
            out = {"NewX_AVM-DE_HostListPath": "/hostlist.xml?sid=abc"}
        elif action == "X_AVM-DE_WakeOnLANByMACAddress":
            print("FRITZ WOL", args, flush=True)
        elif action == "GetPortMappingNumberOfEntries":
            out = {"NewPortMappingNumberOfEntries": "2"}
        elif action == "GetGenericPortMappingEntry":
            i = int(args["NewPortMappingIndex"])
            out = [{"NewExternalPort": "443", "NewProtocol": "TCP", "NewInternalPort": "443", "NewInternalClient": "192.168.178.101",
                    "NewEnabled": "1", "NewPortMappingDescription": "NPM HTTPS"},
                   {"NewExternalPort": "80", "NewProtocol": "TCP", "NewInternalPort": "80", "NewInternalClient": "192.168.178.101",
                    "NewEnabled": "1", "NewPortMappingDescription": "NPM HTTP"}][i]
        elif action == "GetDeviceLog":
            out = {"NewDeviceLog": "10.11.26 10:00:00 Test"}
        else:
            return self._xml(b'<?xml version="1.0"?><s:Envelope xmlns:s="x"><s:Body><s:Fault><detail><UPnPError>'
                             b"<errorCode>401</errorCode><errorDescription>Invalid Action</errorDescription>"
                             b"</UPnPError></detail></s:Fault></s:Body></s:Envelope>", 500)
        xml_out = "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in out.items())
        self._xml(('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"><s:Body>'
                   f'<u:{action}Response xmlns:u="{urn}">{xml_out}</u:{action}Response></s:Body></s:Envelope>').encode())


# --------------------------------------------------------------------------- #
npm_hosts = [
    {"id": 1, "domain_names": ["nas.example.de"], "forward_scheme": "http", "forward_host": "192.168.178.42",
     "forward_port": 8000, "certificate_id": 1, "enabled": True, "meta": {"nginx_online": True, "nginx_err": None},
     "certificate": {"id": 1, "expires_on": "2027-01-20 10:00:00"}},
    {"id": 2, "domain_names": ["cloud.example.de"], "forward_scheme": "http", "forward_host": "192.168.178.136",
     "forward_port": 2283, "certificate_id": 2, "enabled": True, "meta": {"nginx_online": True, "nginx_err": None},
     "certificate": {"id": 2, "expires_on": "2026-11-18 10:00:00"}},
    {"id": 5, "domain_names": ["server.example.de"], "forward_scheme": "http", "forward_host": "127.0.0.1",
     "forward_port": 81, "certificate_id": 1, "ssl_forced": True, "block_exploits": True, "access_list_id": 0, "enabled": True,
     "meta": {"nginx_online": True, "nginx_err": None}, "certificate": {"id": 1, "expires_on": "2027-01-20 10:00:00"}},
]
npm_access = []
npm_certs = {1: npm_hosts[0]["certificate"], 2: npm_hosts[1]["certificate"]}


class NPMMock(BaseHTTPRequestHandler):
    def log_message(self, *a):
        print("NPM", self.command, self.path, flush=True)

    def _send(self, code, obj=None):
        data = json.dumps(obj).encode() if obj is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n)) if n else {}

    def _auth(self):
        if self.headers.get("Authorization") != "Bearer tok123":
            self._send(401, {"error": {"message": "Unauthorized"}})
            return False
        return True

    def _find(self):
        hid = int(re.findall(r"/proxy-hosts/(\d+)", self.path)[0])
        return next((h for h in npm_hosts if h["id"] == hid), None)

    def do_GET(self):
        if not self._auth():
            return
        if self.path.startswith("/api/nginx/proxy-hosts/"):
            return self._send(200, self._find())
        if self.path.startswith("/api/nginx/proxy-hosts"):
            return self._send(200, npm_hosts)
        if self.path.startswith("/api/nginx/certificates"):
            return self._send(200, list(npm_certs.values()))
        if self.path.startswith("/api/nginx/access-lists"):
            return self._send(200, npm_access)
        self._send(404)

    def do_POST(self):
        b = self._body()
        if self.path == "/api/tokens":
            if b.get("identity") == "admin@test.local" and b.get("secret") == "test1234":
                return self._send(200, {"token": "tok123", "expires": "2099-01-01T00:00:00.000Z"})
            return self._send(401, {"error": {"message": "Invalid email or password"}})
        if not self._auth():
            return
        if self.path == "/api/nginx/proxy-hosts":
            print("NPM CREATE", b, flush=True)
            h = {**b, "id": max(x["id"] for x in npm_hosts) + 1, "enabled": True, "certificate": None,
                 "meta": {"nginx_online": True, "nginx_err": None}}
            npm_hosts.append(h)
            return self._send(201, h)
        if self.path == "/api/nginx/certificates":
            print("NPM CERT", b, flush=True)
            if any("nocert" in d for d in b["domain_names"]):
                return self._send(400, {"error": {"message": "Some challenges have failed."}})
            cid = max(npm_certs) + 1
            npm_certs[cid] = {"id": cid, "expires_on": "2027-02-08 10:00:00", "domain_names": b["domain_names"]}
            return self._send(201, npm_certs[cid])
        if self.path == "/api/nginx/access-lists":
            print("NPM ACCESS", b, flush=True)
            a = {**b, "id": len(npm_access) + 1}
            npm_access.append(a)
            return self._send(201, a)
        if self.path.endswith("/enable") or self.path.endswith("/disable"):
            self._find()["enabled"] = self.path.endswith("/enable")
            return self._send(200, True)
        self._send(404)

    def do_PUT(self):
        if not self._auth():
            return
        m = re.match(r"/api/nginx/access-lists/(\d+)", self.path)
        if m:
            b = self._body()
            print("NPM ACCESS PUT", b, flush=True)
            a = next(x for x in npm_access if x["id"] == int(m.group(1)))
            a.update(b)
            return self._send(200, a)
        b, h = self._body(), self._find()
        print("NPM PUT", b, flush=True)
        h.update(b)
        h["certificate"] = npm_certs.get(b.get("certificate_id"))
        self._send(200, h)

    def do_DELETE(self):
        if not self._auth():
            return
        h = self._find()
        npm_hosts.remove(h)
        self._send(200, True)


# --------------------------------------------------------------------------- #
pve_guests = [
    {"vmid": 101, "name": "n8n", "type": "lxc", "node": "pve", "status": "running", "cpu": 0.02, "mem": 6e8, "maxmem": 2e9,
     "disk": 8e9, "maxdisk": 11e9, "uptime": 900000, "tags": "192.168.178.47;automation"},
    {"vmid": 102, "name": "paperless-ngx", "type": "lxc", "node": "pve", "status": "running", "cpu": 0.1, "mem": 1e9,
     "maxmem": 4e9, "disk": 14e9, "maxdisk": 63e9, "uptime": 900000, "tags": "192.168.178.42;document"},
    {"vmid": 105, "name": "ollama", "type": "lxc", "node": "pve", "status": "stopped", "cpu": 0, "mem": 0, "maxmem": 12e9,
     "disk": 0, "maxdisk": 37e9, "uptime": 0, "tags": "192.168.178.50;ai"},
    {"vmid": 123, "name": "immich", "type": "lxc", "node": "pve", "status": "running", "cpu": 0.05, "mem": 1.5e9,
     "maxmem": 1e10, "disk": 22e9, "maxdisk": 42e9, "uptime": 800000, "tags": "192.168.178.136;photos"},
]
pve_storages = [
    {"storage": "local", "node": "pve", "status": "available", "disk": 17e9, "maxdisk": 71e9, "plugintype": "dir", "content": "backup,iso,vztmpl"},
    {"storage": "local-lvm", "node": "pve", "status": "available", "disk": 300e9, "maxdisk": 400e9, "plugintype": "lvmthin", "content": "images,rootdir"},
    {"storage": "usb-backup", "node": "pve", "status": "available", "disk": 900e9, "maxdisk": 1000e9, "plugintype": "dir", "content": "backup,images,rootdir"},
]
now = int(time.time())
pve_backups = [{"volid": f"usb-backup:backup/vzdump-lxc-{v}.tar.zst", "vmid": v, "ctime": now - age * 86400, "size": 2e9}
               for v, age in ((101, 1), (101, 2), (102, 12), (123, 1))]
# ACME wie in Proxmox: Plugins, Node-Config und Bestellung brauchen Sys.Modify; ein Konto legt nur root an
# (hier über POST /api2/json/__acme {"sys_modify": true, "accounts": ["default"]}). Eine Bestellung läuft 1 s.
PVE_SELF = {"filename": "pve-ssl.pem", "issuer": "/CN=Proxmox Virtual Environment/OU=x/O=PVE Cluster Manager CA",
            "san": ["127.0.0.1", "localhost", "pve"], "notafter": now + 700 * 86400}
pve_acme = {"sys_modify": False, "accounts": [], "plugins": {}, "config": {}, "certs": [PVE_SELF], "tasks": {}}


def pve_props(value, default_key):
    out = {}
    for part in (value or "").split(","):
        k, sep, v = part.partition("=")
        if part:
            out.update({k: v} if sep else {default_key: k})
    return out


class PVE(BaseHTTPRequestHandler):
    def log_message(self, *a):
        print("PVE", self.command, self.path, flush=True)

    def _send(self, code, data=None, message=None):
        raw = json.dumps({"data": data, **({"message": message} if message else {})}).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)
        return True

    def _auth(self):
        if self.headers.get("Authorization") != "PVEAPIToken=root@pam!dashboard=test-secret":
            self._send(401)
            return False
        return True

    def _form(self):
        import urllib.parse
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        if self.headers.get("Content-Type", "").startswith("application/json"):
            return json.loads(raw or "{}")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def _denied(self):
        return self._send(403, message="Permission check failed (/, Sys.Modify)")

    @staticmethod
    def _tick():
        """Bestellungen nach 1 s abschließen: Zertifikat installieren, dann Aufgabe beenden (wie Proxmox)."""
        a = pve_acme
        for t in a["tasks"].values():
            if t["status"] == "running" and time.time() - t["start"] > 1:
                a["certs"] = [c for c in a["certs"] if c["filename"] != "pveproxy-ssl.pem"] + [{
                    "filename": "pveproxy-ssl.pem", "issuer": "/C=US/O=Let's Encrypt/CN=R11", "san": t["domains"],
                    "notafter": int(time.time()) + 90 * 86400}]
                t.update(status="stopped", exitstatus="OK")

    def _acme_get(self, p):
        """ACME-Teil von Proxmox; None = nicht zuständig."""
        import urllib.parse
        a = pve_acme
        self._tick()
        if p.startswith("/access/permissions"):
            return self._send(200, {"/": {"Sys.Audit": 1, **({"Sys.Modify": 1} if a["sys_modify"] else {})}})
        if p == "/cluster/acme/account":
            return self._send(200, [{"name": n} for n in a["accounts"]])
        if p == "/cluster/acme/plugins":
            return self._send(200, [{"plugin": k, **v} for k, v in a["plugins"].items()]) if a["sys_modify"] else self._denied()
        if p == "/nodes/pve/config":
            return self._send(200, a["config"])
        if p == "/nodes/pve/certificates/info":
            return self._send(200, a["certs"])
        m = re.match(r"/nodes/pve/tasks/([^/]+)/(status|log)", p.split("?")[0])
        if m and urllib.parse.unquote(m[1]) in a["tasks"]:
            t = a["tasks"][urllib.parse.unquote(m[1])]
            if m[2] == "status":
                return self._send(200, {"status": t["status"], "exitstatus": t.get("exitstatus"), "upid": m[1]})
            lines = ["Loading ACME account details", "Placing ACME order", "Sleeping 60 seconds to wait for TXT record propagation"]
            if t["status"] == "stopped":
                lines += ["All domains validated!", "Setting pveproxy certificate and key", "Restarting pveproxy", "TASK OK"]
            return self._send(200, [{"n": i + 1, "t": ln} for i, ln in enumerate(lines)])
        return None

    def _acme_post(self, p):
        a = pve_acme
        self._tick()
        if p == "/__acme":                  # nur Test: Recht und Konto setzen
            a.update(self._form())
            return self._send(200)
        if p == "/cluster/acme/plugins":
            if not a["sys_modify"]:
                return self._denied()
            f = self._form()
            if f.get("id") in a["plugins"]:
                return self._send(500, message=f"ACME plugin ID '{f['id']}' already exists")
            base64.b64decode(f["data"], validate=True)
            a["plugins"][f["id"]] = {"type": f["type"], "api": f["api"], "data": f["data"],
                                     "validation-delay": int(f.get("validation-delay") or 30)}
            return self._send(200)
        if p == "/nodes/pve/certificates/acme/certificate":
            if not a["sys_modify"]:
                return self._denied()
            f = self._form()
            if any(c["filename"] == "pveproxy-ssl.pem" for c in a["certs"]) and f.get("force") != "1":
                return self._send(500, message="Custom certificate exists but 'force' is not set.")
            account = pve_props(a["config"].get("acme", ""), "account").get("account", "default")
            domains = [pve_props(v, "domain") for k, v in a["config"].items() if k.startswith("acmedomain")]
            if account not in a["accounts"] or not domains or any(d.get("plugin") not in a["plugins"] for d in domains):
                return self._send(500, message="ACME account or domain configuration missing")
            upid = f"UPID:pve:{uuid.uuid4().hex[:8]}:acmenewcert::root@pam!dashboard:"
            a["tasks"][upid] = {"status": "running", "start": time.time(), "domains": [d["domain"] for d in domains]}
            return self._send(200, upid)
        return None

    def do_PUT(self):
        if not self._auth():
            return
        p, a = self.path.replace("/api2/json", ""), pve_acme
        if not a["sys_modify"]:
            return self._denied()
        f = self._form()
        print("PVE PUT", p, f, flush=True)
        if p.startswith("/cluster/acme/plugins/") and p.split("/")[-1] in a["plugins"]:
            a["plugins"][p.split("/")[-1]].update({k: (int(v) if k == "validation-delay" else v) for k, v in f.items()})
            return self._send(200)
        if p == "/nodes/pve/config":
            a["config"].update(f)
            return self._send(200)
        self._send(404)

    def do_GET(self):
        if not self._auth():
            return
        if self._acme_get(self.path.replace("/api2/json", "")):
            return
        p = self.path.replace("/api2/json", "")
        if p == "/version":
            return self._send(200, {"version": "9.1.0"})
        if p == "/nodes":
            return self._send(200, [{"node": "pve", "status": "online", "cpu": 0.3, "mem": 21e9, "maxmem": 67e9,
                                     "disk": 17e9, "maxdisk": 71e9, "uptime": 10765637}])
        if p.startswith("/cluster/resources"):
            return self._send(200, pve_guests if "type=vm" in p else pve_storages)
        if re.match(r"/nodes/pve/lxc/\d+/config", p):
            vmid = p.split("/")[4]
            return self._send(200, {"onboot": 1, "description": f'<a href="http://192.168.178.{vmid}:8080/">App</a>'})
        if "/storage/usb-backup/content" in p:
            return self._send(200, pve_backups)
        if "/storage/" in p:
            return self._send(200, [])
        if p.endswith("/apt/update"):
            return self._send(200, [{"Package": "pve-manager", "Origin": "Proxmox"}, {"Package": "openssl", "Origin": "Debian-Security"}])
        if p == "/cluster/backup":
            return self._send(200, [{"id": "backup-1", "schedule": "sun 01:00", "storage": "usb-backup", "enabled": 1,
                                     "vmid": "101,123", "mode": "snapshot"}])
        if "/tasks" in p:
            return self._send(200, [{"upid": "x", "starttime": now - 3600, "endtime": now - 3000, "status": "OK", "id": "101"},
                                    {"upid": "y", "starttime": now - 7200, "endtime": now - 7100, "status": "job errors", "id": "102"}])
        self._send(404)

    def do_POST(self):
        if not self._auth():
            return
        if self._acme_post(self.path.replace("/api2/json", "")):
            return
        m = re.match(r"/api2/json/nodes/pve/(lxc|qemu)/(\d+)/status/(\w+)", self.path)
        if m:
            g = next(x for x in pve_guests if x["vmid"] == int(m[2]))
            g["status"] = "stopped" if m[3] == "shutdown" else "running"
            print("PVE POWER", m[2], m[3], flush=True)
            return self._send(200, "UPID:pve:fake")
        self._send(404)


# --- Drucker-FTP (implizites TLS wie Bambu Lab) ------------------------------------------------------
ftp_state = {"code": "12345678", "files": {}, "log": []}


class FakePrinterFTP(socketserver.BaseRequestHandler):
    ctx = None

    def handle(self):
        try:
            conn = self.ctx.wrap_socket(self.request, server_side=True)
        except (ssl.SSLError, OSError):
            return
        conn.settimeout(15)
        rf = conn.makefile("rb")

        def send(line):
            conn.sendall((line + "\r\n").encode())

        send("220 Fake-Drucker bereit")
        user, authed, data_srv = "", False, None
        try:
            while True:
                raw = rf.readline()
                if not raw:
                    break
                cmd, _, arg = raw.decode(errors="replace").strip().partition(" ")
                cmd = cmd.upper()
                ftp_state["log"].append(f"{cmd} {'***' if cmd == 'PASS' else arg}".strip())
                if cmd == "USER":
                    user = arg
                    send("331 Passwort bitte")
                elif cmd == "PASS":
                    authed = user == "bblp" and arg == ftp_state["code"]
                    send("230 Angemeldet" if authed else "530 Login incorrect.")
                elif cmd == "QUIT":
                    send("221 Tschüss")
                    break
                elif not authed:
                    send("530 Bitte anmelden")
                elif cmd in ("PBSZ", "PROT", "TYPE"):
                    send("200 Ok")
                elif cmd == "PASV":
                    data_srv = socket.socket()
                    data_srv.bind(("127.0.0.1", 0))
                    data_srv.listen(1)
                    port = data_srv.getsockname()[1]
                    send(f"227 Entering Passive Mode (127,0,0,1,{port >> 8},{port & 255})")
                elif cmd in ("NLST", "LIST", "RETR"):
                    if cmd == "RETR":
                        payload = ftp_state["files"].get(arg)
                        if payload is None:
                            send("550 Datei nicht gefunden")
                            continue
                    else:
                        folder = (arg or "/").rstrip("/") or "/"
                        names = [k.rsplit("/", 1)[1] for k in ftp_state["files"] if (k.rsplit("/", 1)[0] or "/") == folder]
                        payload = "".join(n + "\r\n" for n in names).encode()
                    if not data_srv:
                        send("425 Erst PASV")
                        continue
                    send("150 Daten kommen")
                    dc, _ = data_srv.accept()
                    data_srv.close()
                    data_srv = None
                    dc = self.ctx.wrap_socket(dc, server_side=True)
                    dc.sendall(payload)
                    try:
                        dc.unwrap().close()
                    except (ssl.SSLError, OSError):
                        dc.close()
                    send("226 Fertig")
                else:
                    send("502 Nicht unterstützt")
        except (ssl.SSLError, OSError, TimeoutError):
            pass


if __name__ == "__main__":
    import os
    import ssl
    import subprocess
    import tempfile
    d = tempfile.mkdtemp()
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", "/CN=127.0.0.1", "-days", "2",
                    "-keyout", f"{d}/k.pem", "-out", f"{d}/c.pem"], check=True, capture_output=True)
    ThreadingHTTPServer.request_queue_size = 64          # parallele Abfragen (3D-Drucker fragt Home Assistant mit 6 Threads)
    pve = ThreadingHTTPServer(("127.0.0.1", 8006), PVE)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(f"{d}/c.pem", f"{d}/k.pem")
    pve.socket = ctx.wrap_socket(pve.socket, server_side=True)
    FakePrinterFTP.ctx = ctx
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    socketserver.ThreadingTCPServer.daemon_threads = True
    ftps = socketserver.ThreadingTCPServer(("127.0.0.1", 8990), FakePrinterFTP)
    for srv in (ThreadingHTTPServer(("127.0.0.1", 49001), Fritz), ThreadingHTTPServer(("127.0.0.1", 8781), NPMMock), pve, ftps):
        threading.Thread(target=srv.serve_forever, daemon=True).start()
    print("Mocks laufen.", flush=True)
    ThreadingHTTPServer(("127.0.0.1", 8765), Ionos).serve_forever()
