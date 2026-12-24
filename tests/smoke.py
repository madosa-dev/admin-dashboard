"""Schnelltest gegen die Fake-Systeme aus mocks.py – prüft die wichtigsten Wege durch die Anwendung.

    .venv/bin/python tests/smoke.py        (startet mocks.py selbst, nutzt ein temporäres Datenverzeichnis)

Kein Test-Framework nötig; Rückgabewert 1, wenn etwas fehlschlägt.
"""
import base64
import json
import os
import re
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from datetime import date, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["DASHBOARD_DATA_DIR"] = tempfile.mkdtemp(prefix="dashboard-smoke-")
os.environ.update(IONOS_API_BASE="http://127.0.0.1:8765", FRITZBOX_PORT="49001", TZ="Europe/Berlin",
                  DASHBOARD_LAN="192.168.178.0/24",
                  BATTLENET_OAUTH_URL="http://127.0.0.1:8765/bnet/token",
                  BATTLENET_API_BASE="http://127.0.0.1:8765/bnet/{region}",
                  DNB_SRU_URL="http://127.0.0.1:8765/dnb/sru", OPENLIBRARY_URL="http://127.0.0.1:8765/ol",
                  EBAY_OAUTH_URL="http://127.0.0.1:8765/ebay/token", EBAY_API_BASE="http://127.0.0.1:8765/ebay",
                  BAMBU_FTP_PORT="8990", TONIES_CATALOG_URL="http://127.0.0.1:8765/tonies/toniesV2.json",
                  TONIES_WEB_PREFIX="http://127.0.0.1:8765/tonies/web/")
time.tzset()


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


mocks = None
if not port_open(8765):
    mocks = subprocess.Popen([sys.executable, str(ROOT / "tests" / "mocks.py")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        if port_open(8765) and port_open(8781) and port_open(49001) and port_open(8990):
            break
        time.sleep(0.1)

from app import auth, cache, create_app, integrations, storage  # noqa: E402
from app.integrations import IntegrationError  # noqa: E402
from app.integrations.http import request as http  # noqa: E402

failed = []


def ok(name: str, cond) -> None:
    print(("ok    " if cond else "FAIL  ") + name)
    if not cond:
        failed.append(name)


def token(html: str) -> str:
    return re.search(r'name="_csrf" value="([^"]+)"', html).group(1)


def login(client, password: str, **kw):
    t = token(client.get("/login").get_data(as_text=True))
    return client.post("/login" + kw.pop("query", ""), data={"_csrf": t, "password": password}, **kw)


def png() -> str:
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
           + chunk(b"IDAT", zlib.compress(b"\x00\xff\x00\x00")) + chunk(b"IEND", b""))
    return "data:image/png;base64," + base64.b64encode(raw).decode()


try:
    app = create_app()
    app.testing = True
    auth.set_password("admin-pass-1")
    auth.set_family_password("family-pass-1")
    integrations.save_section("battlenet", {"region": "eu", "client_id": "bnet-id", "client_secret": "bnet-secret"})
    integrations.save_section("npm", {"url": "http://127.0.0.1:8781", "email": "admin@test.local", "password": "test1234"})
    integrations.save_section("fritzbox", {"host": "127.0.0.1", "user": "fritz_dyndns", "password": "test1234"})
    integrations.save_section("immich", {"url": "http://127.0.0.1:8765/immich", "api_key": "immich-key"})
    integrations.save_section("homeassistant", {"url": "http://127.0.0.1:8765/ha", "token": "ha-token"})
    from app.tools.family import WIDGETS, _expand, state
    s = state()
    s["widgets"] = {k: True for k, _, _ in WIDGETS}
    s["calendars"] = [{"name": "Familie", "url": "http://127.0.0.1:8765/cal.ics", "color": "red;position:fixed"}]
    s["waste_url"], s["members"] = "http://127.0.0.1:8765/waste.ics", "Anton, Paula, Jana"
    s["ha"] = [{"id": "climate.heizung_wohnzimmer", "label": "Wohnzimmer"}, {"id": "sensor.aussen_temperatur", "label": ""},
               {"id": "sensor.kaputt", "label": ""}, {"id": "binary_sensor.fenster_kueche", "label": "Küche"},
               {"id": "binary_sensor.fenster_bad", "label": ""}, {"id": "light.flur_1", "label": "Flur"},
               {"id": "scene.essen", "label": ""}, {"id": "sensor.gibt_es_nicht", "label": ""}]
    # Einkaufsliste bis v0.16: lokal in family.json – wird beim ersten Abgleich nach Bring! übernommen
    s["shopping"] = [{"id": "o1", "text": "Klopapier", "done": False}, {"id": "o2", "text": "milch", "done": False},
                     {"id": "o3", "text": "Alt", "done": True}]
    storage.save("family", s)
    HA_H = {"Authorization": "Bearer ha-token"}
    http("POST", "http://127.0.0.1:8765/ha/api/__todo_reset", headers=HA_H, body={})
    from app.tools import einkauf
    with einkauf._edit() as es:
        es.update(sources=["todo.einkauf", "todo.cookidoo_einkaufsliste"], add_to="todo.einkauf",
                  labels={"todo.cookidoo_einkaufsliste": "Cookidoo"}, features={"todo.einkauf": 71, "todo.cookidoo_einkaufsliste": 4})
    einkauf.work()

    # --- Anmeldung, CSRF, Weiterleitung, Bremse ---
    c = app.test_client()
    ok("Login ohne Formular-Token wird abgelehnt", c.post("/login", data={"password": "admin-pass-1"}).status_code == 400)
    r = login(c, "admin-pass-1", query="?next=/%09/evil.example")
    ok("Login leitet nicht auf fremde Adressen weiter", r.status_code == 302 and r.headers["Location"] == "/")
    ok("POST ohne Token nach Login abgelehnt", c.post("/reminders/settings", data={}).status_code == 400)
    sec = app.test_client()
    r = sec.get("/login", base_url="https://localhost")
    ok("Cookie über HTTPS mit Secure", "Secure" in r.headers.get("Set-Cookie", ""))
    ok("Cookie über HTTP ohne Secure", "Secure" not in app.test_client().get("/login").headers.get("Set-Cookie", ""))
    b = app.test_client()
    codes = [login(b, "falsch", environ_base={"REMOTE_ADDR": "10.9.9.9"}).status_code for _ in range(7)]
    ok("Login-Bremse nach 5 Fehlversuchen (429)", codes[:5] == [200] * 5 and codes[5:] == [429, 429])
    ok("andere Quelle darf weiter", login(app.test_client(), "admin-pass-1").status_code == 302)

    # --- Familien-Konto: Rechte ---
    f = app.test_client()
    login(f, "family-pass-1")
    home = f.get("/family/").get_data(as_text=True)
    t = token(home)
    blocked = ["/family/settings", "/family/geocode?q=ab", "/family/zuhause/entities?q=licht", "/settings/", "/", "/proxmox/", "/services/",
               "/proxmox/https"]
    ok("Familie kommt nicht in Admin-Bereiche", all(f.get(u).status_code == 302 for u in blocked))
    fam_rules = {r.endpoint for r in app.url_map.iter_rules() if r.endpoint.startswith("family.")}
    ok("alle Familien-Endpunkte bewusst einsortiert",
       fam_rules - auth.FAMILY_ENDPOINTS == {"family.settings", "family.save_settings", "family.geocode", "family.home_entities"})
    ok("neue Familien-Endpunkte erlaubt", {"family.event_add", "family.event_delete", "family.layout_save"} <= auth.FAMILY_ENDPOINTS)

    # --- Familien-Seite ---
    ok("Startseite mit Monatsraster", 'class="tile fam-month"' in home and home.count('role="gridcell"') in (35, 42))
    ok("Kacheln liegen auf dem Raster", 'data-tile="month" style="--x: 1; --y: 1; --w: 12; --h: 16"' in home and 'id="le-open"' in home)
    ok("Linien-Icons statt Emojis", home.count('<svg class="ic') > 10 and "📅" not in home.split("<body")[1])
    ok("Termine aufklappbar", 'class="agenda-row" aria-expanded="false"' in home and "Praxis" in home)
    ok("fremde Kalenderfarbe landet nicht im style", "position:fixed" not in home)
    ok("WoW-Kachel", 'class="tile wow"' in home and home.count('class="wow-icon') >= 2)
    J = {"X-CSRF-Token": t, "Accept": "application/json"}
    r = f.post("/family/tasks", data={"act": "add", "text": "Müll raus, Blumen"}, headers=J)
    ok("Liste: hinzufügen (JSON)", r.is_json and [i["text"] for i in r.json] == ["Müll raus", "Blumen"])
    iid = r.json[0]["id"]
    f.post("/family/tasks", data={"act": "toggle", "id": iid, "done": "1"}, headers=J)
    r = f.post("/family/tasks", data={"act": "toggle", "id": iid, "done": "1"}, headers=J)
    ok("Liste: zweimal „erledigt“ bleibt erledigt", [i["done"] for i in r.json] == [False, True])
    ok("Liste: ohne Token abgelehnt", f.post("/family/tasks", data={"act": "clear"}, headers={"Accept": "application/json"}).status_code == 400)
    import threading

    def family_client():
        cl = app.test_client()
        login(cl, "family-pass-1")
        with cl.session_transaction() as sess:
            return cl, {"X-CSRF-Token": sess["_csrf"], "Accept": "application/json"}
    clients = [family_client() for _ in range(8)]
    workers = [threading.Thread(target=lambda i=i: clients[i][0].post("/family/tasks", data={"act": "add", "text": f"Aufgabe {i}"}, headers=clients[i][1]))
               for i in range(8)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    ok("Aufgaben: gleichzeitige Änderungen gehen nicht verloren", {f"Aufgabe {i}" for i in range(8)} <= {x["text"] for x in state()["tasks"]})
    r = f.post("/family/drawings", json={"image": png()}, headers={"X-CSRF-Token": t})
    live = f.get("/family/live.json").json
    ok("Notiz speichern + live.json", r.status_code == 200 and live["drawing"]["id"] == r.json["id"] and len(live["tasks"]) == 10
       and "Klopapier" in [x["text"] for x in live["shopping"]])
    ok("kaputtes Bild abgelehnt", f.post("/family/drawings", json={"image": "data:image/png;base64,AAAA"}, headers={"X-CSRF-Token": t}).status_code == 400)

    # --- Kalender ---
    k = f.get("/family/kalender?m=2026-12").get_data(as_text=True)
    ok("Kalender: Ferien und Feiertage", "Dezember 2026" in k and "Weihnachtsferien" in k and "Weihnachtsfeiertag" in k)
    mon = date.today() - timedelta(days=date.today().weekday())
    f.post("/family/kalender/plan", data={"_csrf": t, "who": "');alert(1);('", "day": ["0"], "from": mon.isoformat()})
    ok("Kita-Tage: nur eingetragene Familienmitglieder", state()["kita_plan"] == [])
    f.post("/family/kalender/plan", data={"_csrf": t, "who": "Paula", "day": ["0", "1", "2", "3", "4"], "from": mon.isoformat(), "pick": "14:00"})
    k = f.get("/family/kalender").get_data(as_text=True)
    ok("Kita-Tage im Raster, kein JS im onclick", 'class="cal-kids"' in k and "confirm('" not in k)
    # --- Wer bringt, wer holt ---
    from app.tools.family.kalender import handover, handover_people
    ok("Bringen/Abholen: Erwachsene als Vorgabe", handover_people() == ["Anton", "Jana"])
    f.post("/family/kalender/handover/week", data={"_csrf": t, "people": "Mama, Papa, Oma", **{f"bring_{i}": "Papa" for i in range(5)},
                                                    **{f"pick_{i}": "Mama" for i in range(5)}, "pick_2": "Fremder"})
    wk = state()["handover"]["week"]
    ok("Wochenplan gespeichert, unbekannte Namen verworfen", wk["0"] == {"bring": "Papa", "pick": "Mama"} and wk["2"] == {"bring": "Papa"})
    day = next(d for d in (mon + timedelta(days=i) for i in range(7, 12)) if handover(d, d))        # ein Kita-Tag nächste Woche
    r = f.post("/family/kalender/handover", data={"date": day.isoformat(), "role": "pick", "who": "Oma"}, headers=J)
    ok("Ausnahme für einen Tag (JSON)", r.json == {"bring": "Papa", "pick": "Oma"} and handover(day, day)[day]["pick"] == "Oma")
    f.post("/family/kalender/handover", data={"date": day.isoformat(), "role": "pick", "who": "Mama"}, headers=J)
    ok("zurück auf den Wochenplan räumt die Ausnahme weg", state()["handover"]["days"] == {})
    ok("unbekannte Person abgelehnt", f.post("/family/kalender/handover", data={"date": day.isoformat(), "role": "pick", "who": "Fremder"}, headers=J).status_code == 400)
    sat = mon + timedelta(days=5)
    ok("kein Eintrag an Tagen ohne Kita", handover(sat, sat) == {})
    k = f.get(f"/family/kalender?m={day:%Y-%m}&d={day.isoformat()}").get_data(as_text=True)
    ok("Kalender zeigt bringt/holt und Wochenplan", f'class="handover" data-date="{day.isoformat()}"' in k and 'id="handover"' in k)
    if date.today().weekday() < 5:
        home2 = f.get("/family/").get_data(as_text=True)
        ok("Startseite zeigt bringt/holt bei Heute", f'class="handover" data-date="{date.today().isoformat()}"' in home2)
        ok("live.json liefert bringt/holt", f.get("/family/live.json").json["handover"].get(date.today().isoformat(), {}).get("bring") == "Papa")

    # --- Aussehen ---
    ok("Aussehen: ruhig als Vorgabe", 'class="family fam-home theme-ruhig"' in home)
    st = token(c.get("/family/settings").get_data(as_text=True))
    keep = {"_csrf": st, "subs_listed": "1", "sub_name": "Familie", "sub_url": "http://127.0.0.1:8765/cal.ics", "sub_color": "#d6409f",
            "waste_url": "http://127.0.0.1:8765/waste.ics",
            "members": "Anton, Paula, Jana", **{f"w_{k}": "1" for k, _, _ in WIDGETS}}
    c.post("/family/settings", data={**keep, "theme": "bunt"})
    ok("Aussehen: bunt auf Startseite und Kalender", 'theme-bunt"' in f.get("/family/").get_data(as_text=True)
       and 'class="family cal-page theme-bunt"' in f.get("/family/kalender").get_data(as_text=True))
    c.post("/family/settings", data={**keep, "theme": "<script>", "mode": "dark"})
    ok("Aussehen: unbekanntes Thema wird ignoriert", state()["theme"] == "bunt" and state()["ha"] != [])
    page = f.get("/family/").get_data(as_text=True)
    ok("Hell/Dunkel: fest dunkel auf Startseite und Kalender", '<html lang="de" data-mode="dark">' in page and 'const pref = "dark"' in page
       and '<html lang="de" data-mode="dark">' in f.get("/family/kalender").get_data(as_text=True))
    c.post("/family/settings", data={**keep, "mode": "pink"})
    ok("Hell/Dunkel: unbekannter Wert wird ignoriert, Admin-Seiten folgen dem Gerät",
       state()["mode"] == "dark" and 'const pref = "auto"' in c.get("/family/settings").get_data(as_text=True))
    c.post("/family/settings", data={**keep, "mode": "auto"})

    # --- Ruhemodus ---
    from app.tools.family import sleep_cfg
    ok("Ruhemodus: alte Einstellung „Fotos“ wird übernommen", sleep_cfg({"sleep": {"photos": True}})["look"] == "photos"
       and sleep_cfg({"sleep": {"look": "quatsch"}})["look"] == "black")
    page = f.get("/family/").get_data(as_text=True)
    ok("Ruhemodus aus: keine Prüfanzeige, kein Skript", 'id="dbg"' not in page and 'id="sleep-veil"' not in page)
    c.post("/family/settings", data={**keep, "sleep_enabled": "1", "sleep_look": "dim", "sleep_debug": "1", "sleep_minutes": "5"})
    page = f.get("/family/").get_data(as_text=True)
    ok("Ruhemodus ausgegraut + Prüfanzeige", '"look": "dim"' in page and 'id="dbg"' in page and 'data-k="left"' in page
       and 'if (true && localStorage.getItem("family-dim")' in page)
    ok("Kalender-Seite wird nie ausgegraut geladen", 'if (false && localStorage.getItem("family-dim")' in f.get("/family/kalender").get_data(as_text=True))
    c.post("/family/settings", data={**keep, "sleep_look": "pink"})
    ok("Ruhemodus: unbekannte Variante = schwarz, ohne Haken aus", state()["sleep"]["look"] == "black" and state()["sleep"]["enabled"] is False)

    # --- Kalender abonnieren (ICS, nur lesen) ---
    from werkzeug.datastructures import MultiDict
    subs = MultiDict([(k, v) for k, v in keep.items() if not k.startswith("sub_")] + [
        ("sub_name", "Stammtisch"), ("sub_url", "http://127.0.0.1:8765/cal.ics"), ("sub_color", "#30a46c"),
        ("sub_name", ""), ("sub_url", "webcal://127.0.0.1:8765/waste.ics"), ("sub_color", "rot"),
        ("sub_name", "Doppelt"), ("sub_url", "http://127.0.0.1:8765/cal.ics"), ("sub_color", "#000000"),
        ("sub_name", "Kaputt"), ("sub_url", "file:///etc/passwd"), ("sub_color", "#000000")])
    c.post("/family/settings", data=subs)
    got = state()["calendars"]
    ok("Abos: Name, Adresse, Farbe je Zeile; Doppeltes und Ungültiges fällt weg", [(x["name"], x["url"].split("/")[-1], x["color"]) for x in got]
       == [("Stammtisch", "cal.ics", "#30a46c"), ("Kalender", "waste.ics", "#0090ff")])
    page = f.get("/family/").get_data(as_text=True)
    ok("Abo-Termine erscheinen in der gewählten Farbe", 'style="background: #30a46c"' in page and "Praxis" in page)
    adm = c.get("/family/settings").get_data(as_text=True)
    ok("Einrichten zeigt die Abos als Zeilen", adm.count('name="sub_url"') == 2 and 'value="#30a46c"' in adm and "Privatadresse im iCal-Format" in adm)
    c.post("/family/settings", data=keep)

    # --- Geburtstage aus den Kalendern ---
    from app.tools.family import birthday_name, birthdays as fam_birthdays, is_birthday
    ok("Geburtstag erkennen: Name aus dem Titel", [birthday_name(x) for x in ("Oma Helga 🎂", "Geburtstag von Max", "Mia hat Geburtstag", "Tom’s Birthday", "🎂 Anna-Lena")]
       == ["Oma Helga", "Max", "Mia", "Tom", "Anna-Lena"])
    from app.tools.family import birthday_year
    ok("Geburtsjahr im Titel: Alter ohne Kontakte", [(birthday_name(x), birthday_year(x, date(2026, 11, 10))) for x in
       ("Max Mustermann 🎂 1987", "Oma Helga 🎂 (1950)", "Tom *2019 🎂", "Mia 🎂 2090", "Anna 🎂")]
       == [("Max Mustermann", 1987), ("Oma Helga", 1950), ("Tom", 2019), ("Mia 2090", None), ("Anna", None)])
    ok("Feiern und Termine mit Uhrzeit sind keine Geburtstage", not is_birthday({"all_day": True, "title": "Kindergeburtstag bei Mia"})
       and not is_birthday({"all_day": True, "title": "Geburtstagsfeier"}) and not is_birthday({"all_day": False, "title": "Oma Geburtstag"}))
    s = state(); s["birthdays_cal"] = True; storage.save("family", s)
    got = fam_birthdays()
    ok("Geburtstage aus dem Kalender, nach Datum sortiert", [(b["item"]["name"], b["in_days"]) for b in got] == [("Oma", 2), ("Anna-Lena Beispiel", 5), ("Max", 20)])
    page = f.get("/family/").get_data(as_text=True)
    bday = page.split('id="birthdays"')[1].split("</section>")[0]
    agenda = page.split('id="agenda"')[1].split("</section>")[0]
    ok("Kachel Geburtstage zeigt sie, Termine nicht noch einmal", "Anna-Lena Beispiel" in bday and "Oma" in bday and "Oma Geburtstag" not in agenda
       and "Kindergeburtstag bei Mia" in agenda)
    # Alter aus den Kontakten (CardDAV)
    from app.integrations.carddav_api import parse_bday, parse_vcard
    from app.tools.family.kontakte import add_ages, birth_year, contact_birthdays
    ok("Kontakt-Geburtstag lesen: alle Schreibweisen", [parse_bday(x) for x in ("BDAY;value=date:1985-03-12", "BDAY:19850312", "BDAY:--0312",
        "BDAY;X-APPLE-OMIT-YEAR=1604:1604-03-12", "BDAY;value=date:1604-03-12", "BDAY:1985-03-12T00:00:00Z", "BDAY:irgendwann")]
       == [(1985, 3, 12), (1985, 3, 12), (None, 3, 12), (None, 3, 12), (None, 3, 12), (1985, 3, 12), None])
    ok("vCard: umbrochene und maskierte Zeilen", parse_vcard("BEGIN:VCARD\r\nFN:M\u00fcller\\, An\r\n na\r\nitem1.BDAY:19900101\r\nEND:VCARD")
       == {"name": "M\u00fcller, Anna", "year": 1990, "month": 1, "day": 1} and parse_vcard("BEGIN:VCARD\r\nFN:Ohne\r\nEND:VCARD") is None)
    integrations.save_section("caldav", {"url": "http://127.0.0.1:8765/caldav/", "user": "apple@test.local", "password": "abcd-efgh-ijkl-mnop"})
    people = contact_birthdays()
    ok("Kontakte: nur die mit Geburtstag, Jahr 1604 = unbekannt", [(x["name"], x["year"]) for x in people]
       == [("Anna-Lena Beispiel", 1990), ("Erika Beispiel", 1960), ("Max Mustermann", None)])
    d5 = date.today() + timedelta(days=5)
    ok("Zuordnung: Name und Tag müssen passen, Nachname allein reicht nicht", birth_year("Anna-Lena Beispiel", d5, people) == 1990
       and birth_year("Oma Erika", d5, people) == 1960 and birth_year("Tom Beispiel", d5, people) is None
       and birth_year("Anna-Lena Beispiel", d5 + timedelta(days=1), people) is None and birth_year("Max", date.today() + timedelta(days=20), people) is None)
    pair = [{"item": {"name": "Anna-Lena + Erika"}, "date": d5, "age": None}, {"item": {"name": "Anna-Lena & Unbekannt"}, "date": d5, "age": None}]
    add_ages(pair, people)
    ok("mehrere Personen in einem Eintrag: Alter nur, wenn alle gefunden", pair[0]["age"] == f"{d5.year - 1990} und {d5.year - 1960}" and pair[1]["age"] is None)
    s = state(); s["birthdays_contacts"] = True; storage.save("family", s)
    got = {b["item"]["name"]: b["age"] for b in fam_birthdays()}
    ok("Kachel: Alter ergänzt, wo es sicher ist", got == {"Oma": None, "Anna-Lena Beispiel": d5.year - 1990, "Max": None})
    ok("Startseite zeigt „wird …“", f"wird {d5.year - 1990}</span>" in f.get("/family/").get_data(as_text=True))
    integrations.save_section("caldav", {"url": "", "user": "", "password": ""}); cache.clear("family:")
    ok("ohne Kalender-Konto: Geburtstage bleiben, nur ohne Alter", [b["age"] for b in fam_birthdays()] == [None, None, None])
    s = state(); s["birthdays_cal"] = False; s["birthdays_contacts"] = False; storage.save("family", s)
    page = f.get("/family/").get_data(as_text=True)
    ok("abgeschaltet: Kachel leer, Termine wie im Kalender", fam_birthdays() == [] and "Oma Geburtstag" in page.split('id="agenda"')[1].split("</section>")[0])

    # --- Termine am Tablet anlegen (CalDAV) ---
    from app.tools.family import caldav_calendars, events_between
    from app.tools.family.termine import build_ics, event_target
    from datetime import time as dtime
    integrations.save_section("caldav", {"url": "http://127.0.0.1:8765/caldav/", "user": "apple@test.local", "password": "abcd-efgh-ijkl-mnop"})
    cals = caldav_calendars()
    ok("CalDAV: Schreibrechte je Kalender erkannt", [(x["name"], x["writable"]) for x in cals] == [("Privat", True), ("Familie & Kinder", False)])
    s = state(); s["caldav"] = cals[::-1]; storage.save("family", s); cache.clear("family:")       # schreibgeschützter zuerst
    ok("Ziel fürs Tablet: erster beschreibbarer Kalender", event_target()["name"] == "Privat")
    ics = build_ics("dash-0123456789abcdef", "Zahn; Arzt, Kontrolle", date(2026, 11, 12), dtime(16, 0), None, "Praxis").decode()
    ok("Termin als ICS: UTC-Zeiten, eine Stunde als Vorgabe, Sonderzeichen maskiert", "DTSTART:20261112T150000Z" in ics
       and "DTEND:20261112T160000Z" in ics and "SUMMARY:Zahn\\; Arzt\\, Kontrolle" in ics and "UID:dash-0123456789abcdef" in ics)
    ok("Termin als ICS: ganztägig", "DTSTART;VALUE=DATE:20261112" in build_ics("dash-0123456789abcdef", "Urlaub", date(2026, 11, 12), None, None, "").decode())
    page = f.get("/family/").get_data(as_text=True)
    ok("Startseite: Knopf „Termin anlegen“ und Formular", "data-ev-open aria-label" in page and 'id="ev-form"' in page and '<span class="ev-cal">' in page)
    tomorrow = date.today() + timedelta(days=1)
    r = f.post("/family/kalender/termin", data={"title": "  Kinderarzt   U7 ", "date": tomorrow.isoformat(), "start": "16:00", "end": "16:30", "where": "Praxis"}, headers=J)
    mine = [e for e in events_between(tomorrow, tomorrow)[0] if e["uid"]]
    ok("Termin anlegen: steht im Kalender", r.status_code == 200 and [(e["title"], e["time"], e["end"], e["where"], e["cal"]) for e in mine]
       == [("Kinderarzt U7", "16:00", "16:30", "Praxis", "Privat")] and mine[0]["uid"] == r.json["uid"])
    f.post("/family/kalender/termin", data={"title": "Oma kommt", "date": tomorrow.isoformat(), "all_day": "1"}, headers=J)
    ok("Termin anlegen: ganztägig", any(e["title"] == "Oma kommt" and e["all_day"] for e in events_between(tomorrow, tomorrow)[0]))
    page = f.get("/family/").get_data(as_text=True)
    ok("am Tablet angelegte Termine lassen sich dort löschen, fremde nicht", page.count('class="text-btn ev-del"') == 2 and "Kinderarzt U7" in page)
    ok("Termin anlegen: Eingaben geprüft", all(f.post("/family/kalender/termin", data=d, headers=J).status_code == 400 for d in (
        {"title": " ", "date": tomorrow.isoformat(), "all_day": "1"}, {"title": "x", "date": "morgen", "all_day": "1"},
        {"title": "x", "date": tomorrow.isoformat(), "start": "25:00"}, {"title": "x", "date": "2040-01-01", "all_day": "1"})))
    ok("Termin anlegen: ohne Token abgelehnt", f.post("/family/kalender/termin", data={"title": "x", "date": tomorrow.isoformat(), "all_day": "1"},
                                                      headers={"Accept": "application/json"}).status_code == 400)
    cal_i = str(mine[0]["cal_i"])
    ok("Löschen: nur Termine mit Dashboard-Kennung", f.post("/family/kalender/termin/loeschen", data={"cal": cal_i, "uid": "arzt"}, headers=J).status_code == 400
       and f.post("/family/kalender/termin/loeschen", data={"cal": "9", "uid": mine[0]["uid"]}, headers=J).status_code == 400)
    r = f.post("/family/kalender/termin/loeschen", data={"cal": cal_i, "uid": mine[0]["uid"]}, headers=J)
    ok("Löschen: Termin ist weg", r.status_code == 200 and not any(e["title"] == "Kinderarzt U7" for e in events_between(tomorrow, tomorrow)[0]))
    ok("schreibgeschützter Kalender: verständliche Meldung", f.post("/family/kalender/termin/loeschen",
       data={"cal": "0", "uid": "dash-0123456789abcdef"}, headers=J).json == {"error": "CalDAV: Dieser Kalender ist schreibgeschützt."})
    # Änderung von außen (z. B. am Handy): wird über die Änderungsmarke bemerkt, ohne die Wartezeit des Zwischenspeichers
    from app.tools.family import calendar_version
    v1 = calendar_version()
    ok("Kalenderstand bleibt gleich, solange sich nichts ändert", calendar_version() == v1 and f.get("/family/live.json").json["cal"] == v1)
    ext = build_ics("dash-fedcba9876543210", "Vom Handy", tomorrow, dtime(8, 0), None, "")
    auth_h = {"Authorization": "Basic " + base64.b64encode(b"apple@test.local:abcd-efgh-ijkl-mnop").decode(), "Content-Type": "text/calendar"}
    home_cal = next(x["href"] for x in state()["caldav"] if x["name"] == "Privat")
    http("PUT", home_cal + "dash-fedcba9876543210.ics", headers=auth_h, body=ext, raw=True)
    ok("gemerkte Termine gelten erst weiter", not any(e["title"] == "Vom Handy" for e in events_between(tomorrow, tomorrow)[0]))
    cache.clear("family:ctag:")          # entspricht einer Minute Wartezeit
    v2 = calendar_version()
    ok("Änderung von außen: neuer Stand, Termin sofort da", v2 != v1 and any(e["title"] == "Vom Handy" for e in events_between(tomorrow, tomorrow)[0]))
    ok("Startseite kennt ihren Kalenderstand", f'const CAL_VERSION = "{v2}"' in f.get("/family/").get_data(as_text=True))
    f.post("/family/kalender/termin/loeschen", data={"cal": cal_i, "uid": "dash-fedcba9876543210"}, headers=J)
    s = state(); s["event_cal"] = "off"; storage.save("family", s)
    ok("Anlegen abgeschaltet: kein Knopf, Anlegen abgelehnt", "data-ev-open aria-label" not in f.get("/family/").get_data(as_text=True)
       and f.post("/family/kalender/termin", data={"title": "x", "date": tomorrow.isoformat(), "all_day": "1"}, headers=J).status_code == 400)
    s = state(); s["event_cal"] = ""; s["caldav"] = []; storage.save("family", s); cache.clear("family:")

    # --- Aufbau (Raster) ---
    from app.tools.family import layout as lay
    full = lay.default_layout(list(lay.TILES))
    boxes = list(full.values())
    ok("Vorgabe füllt das Raster ohne Überlappung", sum(b["w"] * b["h"] for b in boxes) == lay.COLS * lay.ROWS
       and not any(lay._hit(a, b) for i, a in enumerate(boxes) for b in boxes[i + 1:]))
    ok("Vorgabe ohne Kalender nutzt die ganze Breite", lay.default_layout(["calendar", "draw"]) ==
       {"calendar": {"x": 0, "y": 0, "w": 12, "h": 16}, "draw": {"x": 12, "y": 0, "w": 12, "h": 16}})
    JJ = {"X-CSRF-Token": t}
    new = {"month": {"x": 12, "y": 0, "w": 12, "h": 10}, "calendar": {"x": 0, "y": 0, "w": 6, "h": 16}, "shopping": {"x": 6, "y": 0, "w": 6, "h": 8}}
    r = f.post("/family/layout", json={"tiles": new, "hidden": ["tasks", "wow", "home"]}, headers=JJ)
    page = f.get("/family/").get_data(as_text=True)
    ok("Aufbau speichern: neue Plätze, entfernte Kacheln weg", r.status_code == 200 and 'data-tile="month" style="--x: 13; --y: 1; --w: 12; --h: 10"' in page
       and 'data-tile="tasks"' not in page and 'data-tile="wow"' not in page and state()["widgets"]["tasks"] is False)
    got = {k: {"x": int(x) - 1, "y": int(y) - 1, "w": int(w), "h": int(h)} for k, x, y, w, h in
           re.findall(r'data-tile="(\w+)" style="--x: (\d+); --y: (\d+); --w: (\d+); --h: (\d+)"', page)}
    bs = list(got.values())
    ok("übrige Kacheln rücken auf freie Plätze, nichts überlappt", {"draw", "waste", "birthdays"} <= set(got)
       and not any(lay._hit(a, b) for i, a in enumerate(bs) for b in bs[i + 1:])
       and all(b["x"] + b["w"] <= lay.COLS and b["y"] + b["h"] <= lay.ROWS for b in bs))
    bad = {"month": {"x": 0, "y": 0, "w": 12, "h": 16}, "calendar": {"x": 6, "y": 0, "w": 6, "h": 6}}
    ok("überlappender Aufbau abgelehnt", f.post("/family/layout", json={"tiles": bad}, headers=JJ).status_code == 400)
    ok("Aufbau außerhalb des Rasters, zu klein oder mit fremder Kachel abgelehnt", all(
       f.post("/family/layout", json={"tiles": x}, headers=JJ).status_code == 400 for x in (
           {"month": {"x": 20, "y": 0, "w": 12, "h": 16}}, {"calendar": {"x": 0, "y": 0, "w": 1, "h": 1}},
           {"evil": {"x": 0, "y": 0, "w": 6, "h": 6}}, {"month": {"x": "a", "y": 0, "w": 12, "h": 16}})))
    ok("Aufbau ohne Token abgelehnt", f.post("/family/layout", json={"tiles": new}).status_code == 400)
    f.post("/family/layout/reset", json={}, headers=JJ)
    for k in ("tasks", "wow", "home"):
        s = state(); s["widgets"][k] = True; storage.save("family", s)
    ok("Zurücksetzen stellt die Vorgabe wieder her", state()["layout"] == {} and
       'data-tile="month" style="--x: 1; --y: 1; --w: 12; --h: 16"' in f.get("/family/").get_data(as_text=True))

    # --- Anzieh-Hinweis ---
    from datetime import datetime
    from app.tools.family.wear import hint

    def fc(day, feels, **kw):
        hours = range(24)
        return {"time": [f"{day}T{h:02d}:00" for h in hours], "feels": [feels(h) for h in hours],
                **{k: [v(h) if callable(v) else v for h in hours] for k, v in kw.items()}}
    w = hint(fc("2026-11-10", lambda h: 1.5 + h / 6, rain_prob=80, rain=0.4, snow=0, wind=20, uv=1), datetime(2026, 11, 10, 6, 30))
    ok("Anziehen: kalt und nass", [x["text"] for x in w["things"]] == ["Winterjacke", "Matschsachen", "Mütze", "Handschuhe"] and w["day"] == "Heute")
    w = hint(fc("2026-07-10", lambda h: 20 + h / 3, rain_prob=5, rain=0, snow=0, wind=8, uv=7), datetime(2026, 7, 10, 8, 0))
    ok("Anziehen: heiß und sonnig", [x["text"] for x in w["things"]] == ["Kurze Sachen", "Sonnenhut", "Sonnencreme"] and "UV 7" in w["why"])
    w = hint(fc("2026-01-11", lambda h: -4, rain_prob=70, rain=0.3, snow=0.3, wind=10, uv=0), datetime(2026, 1, 10, 19, 0))
    ok("Anziehen: abends für morgen, Schnee statt Matsch", w["day"] == "Morgen" and [x["text"] for x in w["things"]] == ["Schneeanzug", "Mütze", "Handschuhe"])
    ok("Anziehen: ohne Vorhersage kein Hinweis", hint({"time": []}) is None and hint(None) is None
       and hint(fc("2026-01-01", lambda h: 5), datetime(2026, 11, 10, 9, 0)) is None)

    # --- Tagesbild ---
    from datetime import time as dtime
    from app.tools.family import tagesbild
    from app.tools.family.kalender import attendance
    w = hint(fc("2026-11-11", lambda h: 6, rain_prob=0, rain=0, snow=0, wind=5, uv=0), datetime(2026, 11, 10, 8, 0), date(2026, 11, 11))
    ok("Anziehen: für einen bestimmten Tag", w["day"] == "Morgen" and w["things"][0]["text"] == "Warme Jacke"
       and hint(fc("2026-11-10", lambda h: 6), datetime(2026, 11, 10, 19, 30), date(2026, 11, 10)) is None)
    today = date.today(); tom = today + timedelta(days=1)
    h1 = fc(today.isoformat(), lambda h: 2, rain_prob=80, rain=0.5, snow=0, wind=10, uv=0)
    h2 = fc(tom.isoformat(), lambda h: 22, rain_prob=0, rain=0, snow=0, wind=5, uv=7)
    wx = {"days": [{"icon": "🌧️", "max": 9, "min": 3, "rain": 80}, {"icon": "☀️", "max": 24, "min": 12, "rain": 0}],
          "hourly": {k: h1[k] + h2[k] for k in h1}}
    evs = [{"day": today, "title": "Turnen", "time": "16:00", "color": "#30a46c"}, {"day": tom, "title": "Oma Inge 🎂", "time": "", "color": "", "all_day": True}]
    on = {"weather": True, "wear": True}
    s = state(); s["birthdays_cal"] = True; storage.save("family", s)
    dc = tagesbild.cards(state(), evs, wx, on, datetime.combine(today, dtime(9, 0)))
    c0, c1 = dc["days"]
    ok("Tagesbild: heute und morgen, morgens gilt heute", dc["auto"] == 0 and [c["label"] for c in dc["days"]] == ["Heute", "Morgen"] and c1["date"] == tom)
    ok("Tagesbild: abends gilt morgen", tagesbild.cards(state(), evs, None, on, datetime.combine(today, dtime(18, 30)))["auto"] == 1)
    for card in (c0, c1):
        going = bool(attendance(card["date"], card["date"]).get(card["date"]))
        kid = card["kids"][0]
        ok(f"Tagesbild {card['label']}: Kind in der Kita oder zu Hause", [k["who"] for k in card["kids"]] == ["Paula"] and kid["where"] == ("kita" if going else "home")
           and (kid["note"] == "bis 14:00" and card["handover"]["bring"] == "Papa" if going else card["handover"] is None))
    ok("Tagesbild: Wetter und Kleidung je Tag", c0["weather"] == {"sym": "rain", "max": 9, "min": 3, "rain": 80} and c0["wear"][0]["text"] == "Winterjacke"
       and [x["text"] for x in c1["wear"]] == ["T-Shirt", "Sonnenhut", "Sonnencreme"])
    ok("Tagesbild: Termin heute, Geburtstag morgen nur einmal", [(x["kind"], x["text"], x.get("time")) for x in c0["specials"] if x["kind"] == "event"] == [("event", "Turnen", "16:00")]
       and [x["text"] for x in c1["specials"] if x["kind"] == "birthday"] == ["Oma Inge"] and not [x for x in c1["specials"] if x["kind"] == "event"])
    s = state(); s["birthdays_cal"] = False; storage.save("family", s)
    ok("Tagesbild: Geburtstage aus dem Kalender abgeschaltet, dann bleibt es ein Termin",
       [x["kind"] for x in tagesbild.cards(state(), evs, None, on)["days"][1]["specials"] if "Oma" in x["text"]] == ["event"])
    off = tagesbild.cards(state(), [], wx, {"weather": False, "wear": False}, datetime.combine(today, dtime(9, 0)))["days"][0]
    ok("Tagesbild: ohne Wetter und Anzieh-Hinweis, wenn ausgeschaltet", off["weather"] is None and off["wear"] == [])
    s = state(); s["kita_days"].append({"id": "zu", "from": tom.isoformat(), "to": tom.isoformat(), "label": "Schließtag", "who": ""}); storage.save("family", s)
    kid = tagesbild.cards(state(), [], None, on)["days"][1]["kids"][0]
    ok("Tagesbild: Kita zu steht beim Kind", kid["where"] == "home" and (kid["off"] and kid["note"] in ("Kita zu", "Feiertag") if tom.weekday() < 5 else not kid["off"]))
    s = state(); s["kita_days"] = [k for k in s["kita_days"] if k["id"] != "zu"]; storage.save("family", s)
    page = f.get("/family/").get_data(as_text=True)
    ok("Startseite: Tagesbild als Kachel und groß", 'data-tile="day"' in page and 'id="day-view"' in page and page.count('class="day-card') == 2
       and 'class="fam-date" data-day-open' in page and page.count('class="day-kid ') == 3)
    f.post("/family/layout", json={"tiles": {"month": {"x": 0, "y": 0, "w": 12, "h": 16}, "calendar": {"x": 12, "y": 0, "w": 12, "h": 16}},
                                   "hidden": [k for k in lay.TILES if k not in ("month", "calendar", "day")]}, headers=JJ)
    page = f.get("/family/").get_data(as_text=True)
    ok("volles Raster: neue Kachel bleibt weg statt sich über andere zu legen", set(re.findall(r'data-tile="(\w+)"', page)) == {"month", "calendar"}
       and 'id="day-view"' in page and state()["widgets"]["day"] is True)
    f.post("/family/layout/reset", json={}, headers=JJ)
    s = state(); s["widgets"] = {k: True for k in s["widgets"]}; storage.save("family", s)

    ok("Rückblick: Immich 3 bekommt das Datum ohne Uhrzeit", [m["years_ago"] for m in integrations.immich().memories()] == [3])

    # --- Fotorahmen ---
    fr = f.get("/family/frame.json").json
    ids = [x["id"] for x in fr["photos"]]
    ok("Fotorahmen: Favoriten + Rückblicke, Verstecktes bleibt draußen",
       fr["seconds"] == 20 and ids[:2] == ["a1", "a2"] and set(ids[2:]) == {f"f{i}" for i in range(1, 8)})
    ok("Fotorahmen: Beschriftung", fr["photos"][0]["label"] == "Heute vor 3 Jahren" and fr["photos"][2]["label"] == "Januar 2020 · Stuttgart")
    r = f.get("/family/photo/f1")
    ok("Fotorahmen: Bild der Auswahl abrufbar", r.status_code == 200 and r.mimetype == "image/png")
    ok("Fotorahmen: fremdes Bild nicht abrufbar", f.get("/family/photo/f9").status_code == 404 and f.get("/family/photo/versteckt").status_code == 404)
    ok("Startseite: Fotorahmen-Knopf", 'id="frame-open"' in home and 'id="frame"' in home)

    # --- Zuhause (Home Assistant) ---
    f.post("/family/zuhause/action", data={"id": "light.flur_1", "on": "0"}, headers=J)      # Ausgangslage, falls mocks.py schon lief
    ha = f.get("/family/live.json").json["ha"]
    ok("Zuhause: Werte", [(v["label"], v["text"], v["sub"]) for v in ha["values"][:2]] == [("Wohnzimmer", "21,4°", "Soll 21°"), ("Außen Temperatur", "7,2°", "")]
       and [v["dim"] for v in ha["values"]] == [False, False, True, True])
    ok("Zuhause: offene Fenster in einer Zeile", ha["openings"] == {"count": 2, "open": ["Küche"]})
    ok("Zuhause: Schalter und Szene", [(c["label"], c["kind"], c["on"]) for c in ha["controls"]] == [("Flur", "toggle", False), ("Essen", "press", None)])
    r = f.post("/family/zuhause/action", data={"id": "light.flur_1", "on": "1"}, headers=J)
    ok("Zuhause: Licht einschalten", r.status_code == 200 and r.json["controls"][0]["on"] is True
       and f.get("/family/live.json").json["ha"]["controls"][0]["on"] is True)
    f.post("/family/zuhause/action", data={"id": "scene.essen"}, headers=J)
    calls = http("GET", "http://127.0.0.1:8765/ha/api/__calls", headers={"Authorization": "Bearer ha-token"})[1]
    ok("Zuhause: feste Dienste", calls[-2:] == [["light", "turn_on", "light.flur_1"], ["scene", "turn_on", "scene.essen"]])
    ok("Zuhause: nicht ausgewähltes Gerät abgelehnt", f.post("/family/zuhause/action", data={"id": "light.stehlampe", "on": "1"}, headers=J).status_code == 400
       and f.post("/family/zuhause/action", data={"id": "sensor.aussen_temperatur"}, headers=J).status_code == 400)
    ok("Zuhause: ohne Token abgelehnt", f.post("/family/zuhause/action", data={"id": "light.flur_1", "on": "0"}, headers={"Accept": "application/json"}).status_code == 400)
    ok("Startseite: Zuhause-Kachel", 'id="zuhause"' in home)
    hits = c.get("/family/zuhause/entities?q=haust").json
    ok("Zuhause: Suche bietet keine Schlösser oder Alarmanlagen an", [h["id"] for h in hits] == ["binary_sensor.haustuer"] and hits[0]["kind"] == "Fenster/Tür")
    from app.tools.family.zuhause import parse_selection
    ok("Zuhause: Auswahl nur mit gültigen Kennungen", parse_selection(["light.flur_1", "lock.haustuer", "x y", "light.flur_1", "scene.essen"], ["Flur"])
       == [{"id": "light.flur_1", "label": "Flur"}, {"id": "scene.essen", "label": ""}])

    # --- Einkaufen (Bring! und Cookidoo über Home Assistant) ---
    from app.tools.einkauf import merge as em
    from werkzeug.datastructures import MultiDict
    ok("Einkauf: gleiche Namen werden eins, im Zweifel bleibt es getrennt", em.norm(" Zwiebeln ") == em.norm("Zwiebel")
       and em.norm("Möhren") == em.norm("Karotte") and em.norm("Kartoffeln, festkochend") != em.norm("Kartoffeln")
       and em.norm("Süßkartoffeln") == "süßkartoffel" and em.norm("Milch") != em.norm("Milchreis"))
    ok("Einkauf: Mengen nur bei gleicher Einheit addiert", em.merge_qty(["2", "1 Stück"]) == "3" and em.merge_qty(["500 g", "200g", "1 Pck."]) == "700 g + 1 Pck."
       and em.merge_qty(["0.25 TL", "0.5 TL"]) == "¾ TL" and em.merge_qty(["Bio", "1 l"]) == "1 l · Bio" and em.merge_qty(["", "1,5 kg"]) == "1,5 kg")
    ok("Einkauf: Menge in der Eingabe", em.split_input("500 g Hack") == ("Hack", "500 g") and em.split_input("3 Stück Zwiebeln") == ("Zwiebeln", "3")
       and em.split_input("7Up") == ("7Up", ""))

    def todo(e):
        return http("GET", f"http://127.0.0.1:8765/ha/api/__todo/{e}", headers=HA_H)[1]

    def todo_set(e, items):
        http("POST", f"http://127.0.0.1:8765/ha/api/__todo/{e}", headers=HA_H, body=items)

    def row(name):
        return next((r for r in einkauf.current()["rows"] if r["name"] == name), None)

    # Abgleich beim Start (Setup): beide Listen zu einer, die alte Liste der Familien-Seite übernommen
    v0 = einkauf.current()
    names = {r["name"]: r for r in v0["rows"]}
    ok("Abgleich: Bring! und Cookidoo als eine Liste, Erledigtes aus dem Verlauf bleibt weg",
       {"Milch", "Zwiebeln", "Brot", "Butter", "Mehl", "Salz", "Klopapier"} == set(names) and v0["open"] == 7)
    ok("gleicher Name = eine Zeile mit allen Quellen, Mengen addiert", names["Zwiebeln"]["qty"] == "3" and names["Butter"]["qty"] == "300 g"
       and names["Salz"]["qty"] == "¾ TL" and names["Salz"]["src"] == ["Cookidoo"] and names["Milch"]["src"] == [] and names["Zwiebeln"]["src"] == ["Cookidoo"])
    bring = [i["summary"] for i in todo("todo.einkauf")]
    ok("alte Einkaufsliste nach Bring! übernommen: Offenes einmal, Erledigtes nicht, lokal abgeschafft",
       bring.count("Klopapier") == 1 and bring.count("Milch") == 1 and "Alt" not in bring and state()["shopping"] == [] and einkauf.state()["migrated"])
    ok("… und nur einmal", einkauf.migrate() == 0)
    page = f.get("/family/").get_data(as_text=True)
    ok("Familien-Kachel zeigt dieselbe Liste (Menge als Zusatz)", 'id="shopping"' in page and '"text": "Klopapier"' in page and '"who": "300 g"' in page)

    # Einrichten (Admin): nur echte To-do-Listen, Hinzufügen nur in eine Liste, die das kann
    adm = c.get("/einkauf/settings").get_data(as_text=True)
    ok("Einrichten: To-do-Listen aus Home Assistant zur Auswahl", all(x in adm for x in ("todo.einkauf", "todo.cookidoo_einkaufsliste", "todo.cookidoo_zusatz"))
       and adm.count('name="add_to"') == 2 and "light.flur_1" not in adm)
    et = token(adm)
    c.post("/einkauf/settings", data=MultiDict([("_csrf", et), ("source", "todo.cookidoo_einkaufsliste"), ("source", "todo.einkauf"), ("source", "todo.gibt_es_nicht"),
           ("source", "light.flur_1"), ("add_to", "todo.cookidoo_einkaufsliste"), ("label_todo.cookidoo_einkaufsliste", " Cookidoo ")]))
    einkauf.join()
    es = einkauf.state()
    ok("Einrichten: Unbekanntes fällt weg, Hinzufügen geht nach Bring!", es["sources"] == ["todo.cookidoo_einkaufsliste", "todo.einkauf"]
       and es["add_to"] == "todo.einkauf" and es["labels"] == {"todo.cookidoo_einkaufsliste": "Cookidoo"} and es["features"]["todo.cookidoo_einkaufsliste"] == 4)
    ok("Familie darf die Liste, aber nicht einrichten", f.get("/einkauf/").status_code == 200 and f.get("/einkauf/settings").status_code == 302)
    ein_rules = {r.endpoint for r in app.url_map.iter_rules() if r.endpoint.startswith("einkauf.")}
    ok("alle Einkaufs-Endpunkte bewusst einsortiert", ein_rules - auth.FAMILY_ENDPOINTS == {"einkauf.settings", "einkauf.save_settings"}
       and auth.SHOP_ENDPOINTS == {"einkauf.index", "einkauf.live", "einkauf.action", "auth.login", "auth.logout", "static", "health"})

    # Abhaken am Handy: sofort sichtbar, dann an alle Quellen zurück
    fam_h = {"X-CSRF-Token": t, "Accept": "application/json"}
    r = f.post("/einkauf/action", json={"act": "toggle", "id": names["Zwiebeln"]["id"], "done": True, "who": "Nadine", "cid": "c1"}, headers=fam_h)
    got = next(x for x in r.json["rows"] if x["name"] == "Zwiebeln")
    ok("Abhaken wirkt sofort, mit Namen", r.status_code == 200 and got["done"] and got["who"] == "Nadine" and r.json["v"] > v0["v"])
    einkauf.join()
    ok("… und geht an alle Quellen zurück", [i["status"] for i in todo("todo.einkauf") if i["summary"] == "Zwiebeln"] == ["completed"]
       and [i["status"] for i in todo("todo.cookidoo_einkaufsliste") if i["summary"] == "Zwiebel"] == ["completed"] and not einkauf.state()["queue"])
    v1 = einkauf.current()["v"]
    ok("live.json: nur die Nummer, solange sich nichts ändert", f.get(f"/einkauf/live.json?v={v1}").json == {"v": v1}
       and len(f.get("/einkauf/live.json?v=0").json["rows"]) == 7)
    einkauf.work()
    ok("Abgleich ohne Änderung: Version bleibt, Haken bleibt", einkauf.current()["v"] == v1 and row("Zwiebeln")["done"])

    # mehrere Handys gleichzeitig
    pick = ["Milch", "Mehl", "Klopapier", "Butter"]
    workers = [threading.Thread(target=lambda i=i, n=n: clients[i][0].post("/einkauf/action", json={"act": "toggle", "id": names[n]["id"], "done": True,
               "cid": f"t{i}"}, headers=clients[i][1])) for i, n in enumerate(pick)]
    for w in workers:
        w.start()
    for w in workers:
        w.join()
    einkauf.join()
    bring = {i["summary"]: i["status"] for i in todo("todo.einkauf")}
    ok("gleichzeitige Haken von mehreren Handys: keiner geht verloren", all(row(n)["done"] for n in pick)
       and all(bring[n] == "completed" for n in ("Milch", "Klopapier", "Butter"))
       and {i["summary"]: i["status"] for i in todo("todo.cookidoo_einkaufsliste")}["Mehl"] == "completed")
    brot = names["Brot"]["id"]
    f.post("/einkauf/action", json={"act": "toggle", "id": brot, "done": True, "cid": "dup"}, headers=fam_h)
    f.post("/einkauf/action", json={"act": "toggle", "id": brot, "done": False, "cid": "b2"}, headers=fam_h)
    f.post("/einkauf/action", json={"act": "toggle", "id": brot, "done": True, "cid": "dup"}, headers=fam_h)      # nach Funkloch noch einmal
    einkauf.join()
    ok("nach Funkloch doppelt geschickte Aktion zählt nur einmal", not row("Brot")["done"]
       and {i["summary"]: i["status"] for i in todo("todo.einkauf")}["Brot"] == "needs_action")

    # Hinzufügen: sofort sichtbar, landet in Bring! (mit Menge); Bekanntes aus dem Verlauf wird wieder geöffnet
    r = f.post("/einkauf/action", json={"act": "add", "text": "500 g Hack, Kaffee, eier", "cid": "a1"}, headers=fam_h)
    ok("Hinzufügen erscheint sofort", {"Hack", "Kaffee", "eier"} <= {x["name"] for x in r.json["rows"] if not x["done"]})
    einkauf.join()
    bring = todo("todo.einkauf")
    ok("… landet in Bring! mit Menge, Kaffee aus dem Verlauf statt doppelt", [i.get("description") for i in bring if i["summary"] == "Hack"] == ["500 g"]
       and [i["status"] for i in bring if i["summary"] == "Kaffee"] == ["needs_action"] and sum(i["summary"] == "eier" for i in bring) == 1)
    ok("… und steht nur einmal in der Liste", [x["name"] for x in einkauf.current()["rows"]].count("Hack") == 1 and not any(
       e.get("tmp") for e in einkauf.state()["entries"].values()))

    # Änderungen in Bring! / Cookidoo kommen beim Abgleich an
    items = todo("todo.einkauf")
    for i in items:
        if i["summary"] == "Brot":
            i["status"] = "completed"
    todo_set("todo.einkauf", items)
    todo_set("todo.cookidoo_einkaufsliste", [i for i in todo("todo.cookidoo_einkaufsliste") if i["summary"] != "Salz"])
    einkauf.work()
    ok("in Bring! abgehakt → hier erledigt; in Cookidoo verschwunden → erledigt", row("Brot")["done"] and row("Salz")["done"] and row("Salz")["who"] == "")

    # Home Assistant weg: Haken bleibt, Hinweis, wird später nachgeschickt
    http("POST", "http://127.0.0.1:8765/ha/api/__todo_fail", headers=HA_H, body={"n": 5})
    eier = row("eier")["id"]
    r = f.post("/einkauf/action", json={"act": "toggle", "id": eier, "done": True, "cid": "e1"}, headers=fam_h)
    einkauf.join()
    q = einkauf.state()["queue"]
    ok("Home Assistant weg: Haken bleibt, Hinweis erscheint", row("eier")["done"] and len(q) == 1 and q[0]["n"] == 1
       and "nachgeschickt" in einkauf.current()["hint"] and "nachgeschickt" in f.get("/einkauf/live.json?v=0").json["hint"])
    http("POST", "http://127.0.0.1:8765/ha/api/__todo_fail", headers=HA_H, body={"n": 0})
    with einkauf._edit() as es:
        es["queue"][0]["next"] = 0                       # entspricht der Wartezeit bis zum nächsten Versuch
    einkauf.work(fetch_too=False)
    ok("… später nachgeschickt, Hinweis weg", not einkauf.state()["queue"] and einkauf.current()["hint"] == ""
       and [i["status"] for i in todo("todo.einkauf") if i["summary"] == "eier"] == ["completed"])

    # Erledigte ausblenden (nur im Tool), Familien-Kachel schreibt in dieselbe Liste
    r = f.post("/einkauf/action", json={"act": "hide", "cid": "h1"}, headers=fam_h)
    ok("Erledigte ausblenden: nur hier, in Bring! bleiben sie erledigt", r.status_code == 200 and not any(x["done"] for x in r.json["rows"])
       and [i["status"] for i in todo("todo.einkauf") if i["summary"] == "Milch"] == ["completed"])
    r = f.post("/family/shopping", data={"act": "add", "text": "Äpfel"}, headers=J)
    einkauf.join()
    ok("Familien-Kachel: hinzufügen landet in Bring!", "Äpfel" in [i["text"] for i in r.json] and "Äpfel" in [i["summary"] for i in todo("todo.einkauf")])
    r = f.post("/family/shopping", data={"act": "toggle", "id": row("Hack")["id"], "done": "1"}, headers=J)
    einkauf.join()
    ok("Familien-Kachel: abhaken geht zurück an Bring!", [i["done"] for i in r.json if i["text"] == "Hack"] == [True]
       and [i["status"] for i in todo("todo.einkauf") if i["summary"] == "Hack"] == ["completed"])
    ok("Aktionen geprüft", f.post("/einkauf/action", json={"act": "drop"}, headers=fam_h).status_code == 400
       and f.post("/einkauf/action", json={"act": "hide"}, headers={"Accept": "application/json"}).status_code == 400)
    lists_saved = einkauf.state()["sources"]
    with einkauf._edit() as es:
        es["sources"] = []
    ok("ohne gewählte Liste: keine Kachel, die Seite sagt es", 'id="shopping"' not in f.get("/family/").get_data(as_text=True)
       and "noch nicht eingerichtet" in f.get("/einkauf/").get_data(as_text=True))
    with einkauf._edit() as es:
        es["sources"] = lists_saved

    # KI (Claude über Home Assistant): zusammenfassen, Abteilungen, „meist da“ – nur Anzeige
    ok("feste Regel: ohne Menge + mit Menge = „+ …“ (nicht nur fürs Rezept kaufen)", em.rows(
       {"a": {"e": "x", "name": "Milch", "desc": "", "status": "needs_action", "first": 1},
        "b": {"e": "y", "name": "Milch", "desc": "200 ml", "status": "needs_action", "first": 1}}, lambda e: True)[0]["qty"] == "+ 200 ml")

    def ai_calls():
        return http("GET", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H)[1]["calls"]
    http("POST", "http://127.0.0.1:8765/ha/api/__todo_reset", headers=HA_H, body={})
    todo_set("todo.einkauf", [{"summary": "Hackfleisch", "description": "500 g"}, {"summary": "Zwiebeln", "description": "2"},
                              {"summary": "Milch", "description": ""}, {"summary": "Klopapier", "description": ""}])
    todo_set("todo.cookidoo_einkaufsliste", [{"summary": "Hackfleisch, gemischt", "description": "300 g"},
                                             {"summary": "Zwiebel", "description": "1 Stück"}, {"summary": "Salz", "description": "0.25 TL"}])
    with einkauf._edit() as es:
        es.update(entries={}, queue=[], cleared=0)
    einkauf.work()
    calls0 = ai_calls()
    ok("KI aus: keine Abteilungen, keine Anfrage", einkauf.ki_step(force=True) == "aus" and not any(x["cat"] for x in einkauf.current()["rows"])
       and ai_calls() == calls0)
    adm = c.get("/einkauf/settings").get_data(as_text=True)
    ok("Einrichten: KI-Aufgaben aus Home Assistant zur Auswahl", 'value="ai_task.claude_ai_task"' in adm)
    c.post("/einkauf/settings", data=MultiDict([("_csrf", token(adm)), ("source", "todo.einkauf"), ("source", "todo.cookidoo_einkaufsliste"),
           ("add_to", "todo.einkauf"), ("label_todo.cookidoo_einkaufsliste", "Cookidoo"), ("ki_entity", "ai_task.claude_ai_task")]))
    einkauf.join()
    c.post("/einkauf/settings", data=MultiDict([("_csrf", token(adm)), ("source", "todo.einkauf"), ("ki_entity", "ai_task.gibt_es_nicht")]))
    einkauf.join()
    ok("Einrichten: nur echte KI-Aufgaben", einkauf.state()["ki"]["entity"] == "")
    c.post("/einkauf/settings", data=MultiDict([("_csrf", token(adm)), ("source", "todo.einkauf"), ("source", "todo.cookidoo_einkaufsliste"),
           ("add_to", "todo.einkauf"), ("label_todo.cookidoo_einkaufsliste", "Cookidoo"), ("ki_entity", "ai_task.claude_ai_task")]))
    einkauf.join()
    ok("KI eingeschaltet, fragt aber erst, wenn die Liste ruhig ist", einkauf.state()["ki"]["entity"] == "ai_task.claude_ai_task"
       and einkauf.ki_step() == "wartet" and ai_calls() == calls0)
    ok("KI gefragt", einkauf.ki_step(force=True) == "5 Posten" and ai_calls() == calls0 + 1)
    rows_ = {x["name"]: x for x in einkauf.current()["rows"]}
    ok("KI fasst zusammen, was die feste Regel nicht kann (Name aus Bring!)", "Hackfleisch, gemischt" not in rows_
       and rows_["Hackfleisch"]["qty"] == "800 g · aus 500 g + 300 g" and rows_["Hackfleisch"]["src"] == ["Cookidoo"])
    ok("… schätzt Mengen, die Angaben dahinter bleiben sichtbar", rows_["Zwiebeln"]["qty"] == "ca. 3 Stück · aus 3"
       and rows_["Zwiebeln"]["amount"] == "ca. 3 Stück")
    ok("… sortiert nach Abteilungen, „meist da“ zuletzt", [x["name"] for x in einkauf.current()["rows"] if not x["done"]]
       == ["Zwiebeln", "Milch", "Hackfleisch", "Klopapier", "Salz"] and rows_["Salz"]["da"] and rows_["Zwiebeln"]["cat"] == "Obst & Gemüse")
    ok("ohne Änderung keine neue Anfrage", einkauf.ki_step(force=True) == "aktuell" and ai_calls() == calls0 + 1)
    ok("Familien-Kachel: geschätzte Menge als Zusatz", {"id": rows_["Zwiebeln"]["id"], "text": "Zwiebeln", "done": False, "who": "ca. 3 Stück"}
       in einkauf.family_items())
    f.post("/einkauf/action", json={"act": "toggle", "id": rows_["Hackfleisch"]["id"], "done": True, "who": "Nadine", "cid": "k1"}, headers=fam_h)
    einkauf.join()
    ok("Abhaken der KI-Zeile geht an beide Quellen", [i["status"] for i in todo("todo.einkauf") if i["summary"] == "Hackfleisch"] == ["completed"]
       and [i["status"] for i in todo("todo.cookidoo_einkaufsliste") if i["summary"] == "Hackfleisch, gemischt"] == ["completed"]
       and row("Hackfleisch")["done"] and row("Hackfleisch")["who"] == "Nadine")
    f.post("/einkauf/action", json={"act": "add", "text": "Brot", "cid": "k2"}, headers=fam_h)
    einkauf.join()
    ok("neuer Eintrag steht oben unter „Neu“, bis die KI ihn einsortiert", row("Brot")["cat"] == "" and
       [x["name"] for x in einkauf.current()["rows"] if not x["done"]][0] == "Brot")
    einkauf.ki_step(force=True)
    ok("… danach in seiner Abteilung", row("Brot")["cat"] == "Brot & Backwaren")
    http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={"fail": True})
    f.post("/einkauf/action", json={"act": "add", "text": "eier", "cid": "k3"}, headers=fam_h)
    einkauf.join()
    res = einkauf.ki_step(force=True)
    ok("unbrauchbare KI-Antwort: Liste bleibt benutzbar, Fehler nur beim Einrichten", res.startswith("Fehler") and row("eier") is not None
       and row("Brot")["cat"] == "Brot & Backwaren" and einkauf.current()["hint"] == ""
       and "keine JSON-Antwort" in c.get("/einkauf/settings").get_data(as_text=True))
    ok("… und danach eine Pause statt Dauerfeuer", einkauf.ki_step() in ("wartet", "pausiert") and ai_calls() == calls0 + 3)
    http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={"fail": False})
    sp = f.get("/einkauf/").get_data(as_text=True)
    ok("Handy-Seite: Abteilungen und „Meist da“", 'id="da-box"' in sp and "shop-cat" in sp)

    # Läden: eigene Reihenfolge der Abteilungen, am Handy angelegt, für alle Handys
    CATS = einkauf.ki.CATS
    v0 = einkauf.current()["v"]
    r = f.post("/einkauf/action", json={"act": "store", "id": "rewe1234", "name": "  Rewe   Mitte ", "cid": "s1",
                                        "order": ["Getränke", "Obst & Gemüse", "Quatsch", "Getränke"]}, headers=fam_h)
    st = einkauf.state()["stores"]
    ok("Laden anlegen: Name bereinigt, Reihenfolge vollständig, alle Handys sehen ihn", r.status_code == 200
       and st == [{"id": "rewe1234", "name": "Rewe Mitte", "order": ["Getränke", "Obst & Gemüse"] + [c for c in CATS if c not in ("Getränke", "Obst & Gemüse")]}]
       and r.json["stores"] == st and r.json["sorted"] is True and einkauf.current()["v"] > v0)
    ok("Laden: ohne Namen oder mit fremder Kennung abgelehnt",
       f.post("/einkauf/action", json={"act": "store", "id": "rewe1234", "name": " "}, headers=fam_h).status_code == 400
       and f.post("/einkauf/action", json={"act": "store", "id": "../x", "name": "A"}, headers=fam_h).status_code == 400
       and einkauf.state()["stores"][0]["name"] == "Rewe Mitte")
    codes = [f.post("/einkauf/action", json={"act": "store", "id": f"laden{i:03d}", "name": f"L{i}", "cid": f"sl{i}"}, headers=fam_h).status_code
             for i in range(9)]
    r = f.post("/einkauf/action", json={"act": "store", "id": "rewe1234", "name": "Rewe", "order": ["Kühlregal"], "cid": "s2"}, headers=fam_h)
    ok("höchstens 8 Läden, ändern geht auch dann", codes == [200] * 7 + [400] * 2 and len(einkauf.state()["stores"]) == 8
       and einkauf.state()["stores"][0]["name"] == "Rewe" and einkauf.state()["stores"][0]["order"][0] == "Kühlregal")
    for i in range(7):
        f.post("/einkauf/action", json={"act": "store_del", "id": f"laden{i:03d}", "cid": f"sd{i}"}, headers=fam_h)
    ok("Laden löschen", [x["id"] for x in einkauf.state()["stores"]] == ["rewe1234"])

    # Einkauf fertig: Abgehaktes ausblenden, Einkauf merken, rückgängig machbar
    cur = einkauf.current()
    done_before = sorted(x["name"] for x in cur["rows"] if x["done"])
    r = f.post("/einkauf/action", json={"act": "finish", "who": "Nadine", "store": "rewe1234", "cid": "trip1"}, headers=fam_h)
    trips = einkauf.state()["trips"]
    ok("Einkauf fertig: Abgehaktes weg, Einkauf gemerkt (wer, wo, wie viel)", done_before and r.status_code == 200
       and not any(x["done"] for x in r.json["rows"]) and len(trips) == 1
       and {k: trips[0][k] for k in ("id", "who", "store", "bought", "left")} == {"id": "trip1", "who": "Nadine", "store": "Rewe",
                                                                                 "bought": len(done_before), "left": cur["open"]})
    f.post("/einkauf/action", json={"act": "finish", "who": "Nadine", "store": "rewe1234", "cid": "trip1"}, headers=fam_h)
    einkauf.join()
    ok("… nach Funkloch doppelt geschickt: einmal gemerkt; in Bring! bleibt es erledigt", len(einkauf.state()["trips"]) == 1
       and [i["status"] for i in todo("todo.einkauf") if i["summary"] == "Hackfleisch"] == ["completed"])
    adm = c.get("/einkauf/settings").get_data(as_text=True)
    ok("Einrichten zeigt Läden und letzte Einkäufe", "Läden: Rewe" in adm and "<td>Nadine</td>" in adm and "<td>Rewe</td>" in adm)
    r = f.post("/einkauf/action", json={"act": "unfinish", "trip": "trip1", "cid": "u1"}, headers=fam_h)
    ok("Rückgängig: Abgehaktes wieder da, Einkauf vergessen", sorted(x["name"] for x in r.json["rows"] if x["done"]) == done_before
       and einkauf.state()["trips"] == [])
    f.post("/einkauf/action", json={"act": "finish", "cid": "trip2"}, headers=fam_h)
    r = f.post("/einkauf/action", json={"act": "finish", "cid": "trip3"}, headers=fam_h)
    ok("fertig ohne Abgehaktes: nichts gemerkt", [x["id"] for x in einkauf.state()["trips"]] == ["trip2"] and not any(x["done"] for x in r.json["rows"]))
    sp = f.get("/einkauf/").get_data(as_text=True)
    ua = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_6 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/27.2 Mobile/15E148 Safari/604.1"
    r = f.post("/einkauf/action", json={"act": "diag", "top": 0, "bottom": 0, "top2": 62, "bottom2": 34, "lvh": 874, "gap": 62, "ih": 812, "sh": 874, "ua": ua, "x": "<b>"}, headers=fam_h)
    ok("Web-App meldet ihre Maße (nur Zahlen und Versionen)", r.status_code == 204 and len(einkauf._diag_seen) == 1
       and '"safari": "27.2"' in next(iter(einkauf._diag_seen)) and '"top2": 62' in next(iter(einkauf._diag_seen)) and "<b>" not in next(iter(einkauf._diag_seen)))
    ok("Handy-Seite: Laden wählen und „Einkauf fertig“", 'id="store-view"' in sp and 'id="finish"' in sp and "einkauf-laden" in sp
       and 'const CATS = ["Obst' in sp and 'id="hide"' not in sp and "ios-app" in sp and "safe-area-inset-top" in sp)

    # Einkaufs-Port (einkaufen.…): nur die Liste, Anmelden nur mit dem Familien-Passwort
    E = {"dashboard.shop": True}
    sh = app.test_client()
    ok("Einkaufs-Port: alles außer der Liste gibt 404", all(sh.get(u, environ_base=E).status_code == 404 for u in
       ("/settings/", "/family/", "/family/live.json", "/proxmox/", "/einkauf/settings", "/security/")))
    ok("Einkaufs-Port: / führt zur Liste, ohne Anmeldung zum Login", sh.get("/", environ_base=E).headers["Location"].endswith("/einkauf/")
       and "/login" in sh.get("/einkauf/", environ_base=E).headers["Location"] and sh.get("/health", environ_base=E).status_code == 200)
    lp = sh.get("/login", environ_base=E).get_data(as_text=True)
    ok("Einkaufs-Port: Anmeldeseite verrät kein Admin-Dashboard", "Admin-Dashboard" not in lp and "Familien-Passwort" in lp and 'href="/static/einkauf-icon.png' in lp)
    r = sh.post("/login", data={"_csrf": token(lp), "password": "admin-pass-1"}, environ_base={**E, "REMOTE_ADDR": "10.7.7.7"})
    ok("Einkaufs-Port: Admin-Passwort gilt dort nicht", r.status_code == 200 and "Falsches Passwort" in r.get_data(as_text=True))
    r = sh.post("/login", data={"_csrf": token(lp), "password": "family-pass-1"}, environ_base=E)
    ok("Einkaufs-Port: Familie landet direkt in der Liste", r.headers["Location"].endswith("/einkauf/") and sh.get("/einkauf/", environ_base=E).status_code == 200
       and sh.get("/family/", environ_base=E).status_code == 404)
    ok("Einkaufs-Port: nicht für Suchmaschinen, nicht einbettbar", sh.get("/einkauf/", environ_base=E).headers.get("X-Robots-Tag") == "noindex, nofollow"
       and sh.get("/einkauf/", environ_base=E).headers.get("X-Frame-Options") == "DENY")
    hm = app.test_client()
    ok("Heimnetz: Familie mit next=/einkauf/ landet in der Liste", login(hm, "family-pass-1", query="?next=/einkauf/").headers["Location"].endswith("/einkauf/"))
    sp = f.get("/einkauf/").get_data(as_text=True)
    ok("Handy-Seite: Home-Bildschirm, Wake Lock, Puffer fürs Funkloch", 'name="apple-mobile-web-app-title" content="Einkaufen"' in sp
       and "wakeLock" in sp and "einkauf-outbox" in sp and 'id="add"' in sp and "theme-" in sp)

    # echter waitress-Server mit beiden Ports und vertrautem Proxy (X-Forwarded-Proto schreibt SERVER_PORT um)
    import http.client as hc
    import run as runmod

    def free_port():
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            return sk.getsockname()[1]
    p_main, p_shop = free_port(), free_port()
    srv = runmod.servers(app, "127.0.0.1", p_main, p_shop, "127.0.0.1")
    threading.Thread(target=srv[0].run, daemon=True).start()

    def get(port, path):
        conn = hc.HTTPConnection("127.0.0.1", port, timeout=5)
        conn.request("GET", path, headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"})
        resp = conn.getresponse()
        resp.read()
        conn.close()
        return resp.status, resp.getheader("Location") or "", resp.getheader("Set-Cookie") or ""
    ok("waitress: Einkaufs-Port sperrt Admin-Seiten auch hinter dem Proxy", get(p_shop, "/settings/")[0] == 404 and get(p_shop, "/family/")[0] == 404
       and get(p_shop, "/health")[0] == 200 and get(p_shop, "/")[1].endswith("/einkauf/"))
    ok("waitress: Haupt-Port bleibt wie er war, Proxy-Kopfzeilen gelten (Secure-Cookie)", get(p_main, "/settings/")[0] == 302
       and "/login" in get(p_main, "/settings/")[1] and "Secure" in get(p_main, "/login")[2] and "Secure" in get(p_shop, "/login")[2])
    # Server läuft als Daemon-Thread bis zum Ende des Tests weiter (Schließen mitten im select gäbe nur Lärm)

    # Sicherheits-Check: Proxy Host auf den Einkaufs-Port ist keine offene Admin-Oberfläche
    from app.tools.security import check_npm
    npm_c = integrations.npm()
    npm_c.create_proxy_host(["einkaufen.example.de"], "127.0.0.1", 8081, "http", True)
    npm_c.create_proxy_host(["offen.example.de"], "127.0.0.1", 8080, "http", True)
    found, fine = [], []
    check_npm(found, fine)
    ok("Sicherheit: Einkaufs-Port nicht als Admin-Oberfläche gemeldet, Haupt-Port schon",
       not any("einkaufen.example.de" in x["title"] for x in found if x["key"].startswith("admin:"))
       and any("einkaufen.example.de: nur die Einkaufsliste" in x for x in fine)
       and any("offen.example.de" in x["title"] for x in found if x["key"].startswith("admin:")))

    ics = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:t\r\n"
           "BEGIN:VEVENT\r\nUID:1\r\nDTSTART;VALUE=DATE:20261109\r\nDTEND;VALUE=DATE:20261112\r\nSUMMARY:Urlaub\r\nEND:VEVENT\r\n"
           "BEGIN:VEVENT\r\nUID:2\r\nDTSTART:20261109T231500Z\r\nDTEND:20261109T234500Z\r\nSUMMARY:Spät\r\nEND:VEVENT\r\n"
           "END:VCALENDAR\r\n")
    ev = _expand(ics, date(2026, 11, 10), date(2026, 11, 11))
    ok("mehrtägiger Termin an jedem Tag", [e["day"].day for e in ev if e["title"] == "Urlaub"] == [10, 11])
    ok("UTC-Termin kurz nach Mitternacht am richtigen Tag", [(e["day"].day, e["time"]) for e in ev if e["title"] == "Spät"] == [(10, "00:15")])

    # --- Admin-Seiten und Dienste ---
    pages = ["/", "/family/", "/family/kalender", "/family/settings", "/einkauf/", "/einkauf/settings", "/settings/", "/security/", "/services/", "/internet/",
             "/internet/?days=abc", "/reminders/", "/monitor/", "/dyndns/", "/proxmox/", "/backups/", "/fritzbox/"]
    ok("Admin-Seiten laden", all(c.get(u).status_code == 200 for u in pages))
    at = token(c.get("/services/").get_data(as_text=True))
    npm = integrations.npm()
    h = npm.create_proxy_host(["familie.example.de"], "127.0.0.1", 8080, "http", True)
    c.post(f"/services/{h['id']}/access", data={"_csrf": at, "lan": "1"})
    ok("„Nur von zu Hause“: Heimnetz + eigene Internet-Adresse",
       [x["address"] for x in npm._lan_list()["clients"]] == ["192.168.178.0/24", "85.0.0.1"])
    ok("Sicherheit: fix mit kaputter Host-ID", c.post("/security/fix", data={"_csrf": at, "action": "cert", "host": "abc"}).status_code == 302)

    # --- HTTPS für Proxmox: Let's Encrypt über die IONOS-DNS-API ---
    from app.integrations.proxmox_api import Proxmox
    from app.tools.proxmox import https as pxh
    PVE = "https://127.0.0.1:8006/api2/json"
    PVE_H = {"Authorization": "PVEAPIToken=root@pam!dashboard=test-secret"}
    integrations.save_section("proxmox", {"host": "127.0.0.1", "port": 8006, "token_id": "root@pam!dashboard",
                                          "secret": "test-secret", "verify_ssl": False})
    integrations.save_section("ionos", {"api_key": "pre.secret"})
    lan_dns = {}
    pxh.resolve = lambda n: lan_dns.get(n, [])                   # kein echtes DNS im Test
    pxh.tls_error = lambda h, p: None if h == "pve.example.de" else "nicht erreichbar"

    def hp(**kw):
        return c.get("/proxmox/https", **kw).get_data(as_text=True)

    def post(path, **data):
        return c.post("/proxmox/https/" + path, data={"_csrf": at, **data}, follow_redirects=True).get_data(as_text=True)
    pg = c.get("/proxmox/").get_data(as_text=True)
    ok("Proxmox: Node zeigt selbstsigniertes Zertifikat mit Link zum Einrichten",
       "Selbstsigniertes Zertifikat" in pg and 'href="/proxmox/https">HTTPS einrichten' in pg)
    ok("HTTPS: Vorschlag pve in der IONOS-Zone", 'name="sub" value="pve"' in hp() and "<option selected>example.de</option>" in hp())
    post("address", sub="pve", zone="example.de", ip="8.8.8.8")
    ok("HTTPS: öffentliche IP wird abgelehnt", pxh.state()["fqdn"] == "")
    post("address", sub="pve", zone="example.de", ip="192.168.178.37")
    page = hp()
    ok("HTTPS: ohne Sys.Modify steht der Befehl da, Plugin wartet",
       pxh.state()["fqdn"] == "pve.example.de" and "pveum role add DashboardZertifikat --privs Sys.Modify" in page
       and "Braucht das Recht aus Schritt 3." in page and "pvenode acme account register" in page)
    post("dns")
    page = post("dns")
    ok("HTTPS: A-Record auf die LAN-IP, nur einmal", integrations.ionos().address_records()["pve.example.de"]["A"] == ["192.168.178.37"]
       and "schon einen Eintrag" in page)
    ok("HTTPS: Rebind-Hinweis, solange der Name im Heimnetz nicht auflöst", "DNS-Rebind-Schutz" in page)
    lan_dns["pve.example.de"] = ["192.168.178.37"]
    ok("HTTPS: Plugin ohne Recht scheitert verständlich", "fehlen Rechte" in post("plugin", delay="120"))
    http("POST", PVE + "/__acme", headers=PVE_H, body={"sys_modify": True}, verify_ssl=False)
    ok("HTTPS: Plugin mit Schlüssel im falschen Format abgelehnt", "präfix.secret" in post("plugin", api_key="ohnepunkt"))
    page = post("plugin", delay="120", plugin_id="ionos")
    px = Proxmox("127.0.0.1", 8006, "root@pam!dashboard", "test-secret")
    plug = px.acme_plugins()
    ok("HTTPS: Plugin mit dem IONOS-Schlüssel des Dashboards (base64, KEY=wert)", len(plug) == 1 and plug[0]["api"] == "ionos"
       and base64.b64decode(plug[0]["data"]).decode() == "IONOS_PREFIX=pre\nIONOS_SECRET=secret" and plug[0]["validation-delay"] == 120
       and "Plugin „ionos“, Wartezeit 120 s" in page)
    ok("HTTPS: Bestellen geht erst mit Konto", "Erst die Schritte davor" in post("order") and not pxh.state()["upid"])
    post("domain")
    ok("HTTPS: Domain am Node, ohne Konto kein acme-Eintrag", px.node_config("pve") == {"acmedomain0": "domain=pve.example.de,plugin=ionos"})
    http("POST", PVE + "/__acme", headers=PVE_H, body={"accounts": ["default"]}, verify_ssl=False)
    page = post("order")
    ok("HTTPS: Bestellung läuft, Seite lädt neu", pxh.state()["upid"].startswith("UPID:pve:") and "Läuft." in page
       and "location.reload" in page)
    time.sleep(1.2)
    page = hp()
    ok("HTTPS: Zertifikat da, Protokoll, Umstellen angeboten", "Let&#39;s Encrypt, noch" in page and "Letzte Bestellung erfolgreich" in page
       and "TASK OK" in page and "/proxmox/https/switch" in page and "pveum acl delete / --tokens" in page)
    ok("HTTPS: gültiges Zertifikat wird nicht noch einmal bestellt", "/proxmox/https/order" not in page
       and "Erst die Schritte davor" in post("order"))
    cache.clear("proxmox:")
    ok("Proxmox: Node zeigt Let's Encrypt", "</svg> Let's Encrypt · <span" in c.get("/proxmox/").get_data(as_text=True))
    post("address", sub="proxmox", zone="example.de", ip="192.168.178.37")
    lan_dns["proxmox.example.de"] = ["192.168.178.37"]
    post("domain")
    page = post("order")
    ok("HTTPS: neuer Name → zweiter Platz am Node, Bestellung ersetzt das Zertifikat (force)",
       px.node_config("pve").get("acmedomain1") == "domain=proxmox.example.de,plugin=ionos" and "Läuft." in page)
    time.sleep(1.2)
    ok("HTTPS: auch die zweite Bestellung klappt", "Letzte Bestellung erfolgreich" in hp() and "noch 8" in hp())
    post("address", sub="pve", zone="example.de", ip="192.168.178.37")
    post("switch")
    pc = integrations.section("proxmox")
    ok("HTTPS: Dashboard nutzt danach den Namen und prüft das Zertifikat", pc["host"] == "pve.example.de" and pc["verify_ssl"] is True)
    integrations.save_section("proxmox", {"host": "127.0.0.1", "verify_ssl": False})   # Test spricht weiter mit dem Fake

    # --- Bücher ---
    from app.integrations import buch_api
    from app.tools import buecher
    ok("ISBN: 10 → 13, Striche egal, X als Prüfziffer", buch_api.isbn13("3-551-55167-7") == "9783551551672"
       and buch_api.isbn13("080442957X") == "9780804429573" and buch_api.isbn10("9783551551672") == "3551551677")
    ok("ISBN: falsche Prüfziffer und Fremd-EAN abgelehnt", buch_api.isbn13("3-551-55167-8") is None
       and buch_api.isbn13("4006381333931") is None and buch_api.isbn13("") is None)
    est = buecher.parse_estimate('Sicher:\n```json\n{"wert_min": "12,5", "wert_max": 4, "wert_typisch": 99, "sicherheit": "egal",'
                                 ' "wert_treiber": ["a", "", "b", "c", "d", "e"]}\n```')
    ok("KI-Antwort: Zahlen geprüft, Spanne sortiert, Unbekanntes ersetzt",
       est["lo"] == 4 and est["hi"] == 99 and est["typ"] == 99 and est["sure"] == "niedrig" and est["drivers"] == ["a", "b", "c", "d"])
    try:
        buecher.parse_estimate("Weiß ich nicht.")
        ok("KI-Antwort ohne JSON wird abgelehnt", False)
    except ValueError:
        ok("KI-Antwort ohne JSON wird abgelehnt", True)
    ek = einkauf.state()["ki"].get("entity", "")
    ok("Bücher: ohne eigene Einstellung gilt die KI vom Einkaufen", buecher.ki_entity() == ek)
    at_b = token(c.get("/buecher/settings").get_data(as_text=True))
    c.post("/buecher/settings", data={"_csrf": at_b, "ki_entity": ""})
    ok("Bücher: KI ausdrücklich aus", buecher.ki_entity() == "" and buecher.state()["ki"] == {"entity": "", "set": True})
    bk_rules = {r.endpoint for r in app.url_map.iter_rules() if r.endpoint.startswith("buecher.")}
    ok("Bücher: Familie darf alles außer Einrichten", bk_rules - auth.FAMILY_ENDPOINTS == {"buecher.settings", "buecher.save_settings"})
    page = f.get("/buecher/").get_data(as_text=True)
    ft = re.search(r"const CSRF = \"([^\"]+)\"", page).group(1)
    FJ = {"X-CSRF-Token": ft}
    ok("Bücher: Seite für die Familie, mit Scanner", 'id="isbn"' in page and "isbn-scan.js" in page and "/buecher/settings" not in page)
    ok("Bücher: Familien-Seite verlinkt sie", 'href="/buecher/"' in f.get("/family/").get_data(as_text=True))
    ok("Bücher: Einrichten nur für den Admin", f.get("/buecher/settings").status_code == 302)
    r = f.post("/buecher/lookup", json={"isbn": "3-551-55167-8"}, headers=FJ)
    ok("Bücher: ungültige ISBN → 400 mit Text", r.status_code == 400 and "Prüfziffer" in r.get_json()["error"])
    ok("Bücher: ohne Formular-Token abgelehnt", f.post("/buecher/lookup", json={"isbn": "3551551677"}).status_code == 400)
    d = f.post("/buecher/lookup", json={"isbn": "3-551-55167-7", "ex": {"zustand": "quatsch"}}, headers=FJ).get_json()
    b = d["book"]
    ok("Bücher: Daten der Nationalbibliothek", b["title"] == "Harry Potter und der Stein der Weisen" and b["author"] == "J. K. Rowling"
       and b["year"] == 1998 and b["binding"] == "Pappband" and b["hardcover"] and b["price"] == {"amount": 26.0, "currency": "DM", "eur": 13.29})
    ok("Bücher: Original aus der DNB, Ersterscheinung aus Open Library",
       b["original_title"] == "Harry Potter and the philosopher's stone" and b["first_year"] == 1997 and b["sources"] == ["Nationalbibliothek", "Open Library"])
    ok("Bücher: 1998 ist die deutsche Erstausgabe", d["edition"]["state"] == "erst" and "deutschen Erstausgabe" in d["edition"]["text"])
    ok("Bücher: unbekannte Angaben → Vorgabe", d["ex"]["zustand"] == "gut")
    ok("Bücher: ohne eBay und KI nur Links", d["market"] is None and d["value"] is None and d["est"] is None and not d["ki"]
       and any("LH_Sold=1" in l["url"] for l in d["links"]))
    d = f.post("/buecher/lookup", json={"isbn": "9783551354013"}, headers=FJ).get_json()
    ok("Bücher: Taschenbuch 2005 → zuerst 1998 bei Carlsen (Lizenz und Blindenschrift zählen nicht)",
       d["edition"]["state"] == "spaeter" and "zuerst 1998 bei Carlsen" in d["edition"]["text"]
       and [e["year"] for e in d["earlier"]] == [1998, 2000] and d["earlier"][1]["license"])
    d = f.post("/buecher/lookup", json={"isbn": "9783442000005"}, headers=FJ).get_json()
    ok("Bücher: Buchclub-Ausgabe erkannt", d["edition"]["state"] == "lizenz")
    d = f.post("/buecher/lookup", json={"isbn": "9783000000003"}, headers=FJ).get_json()
    ok("Bücher: unbekannte ISBN → nicht gefunden, aber Links", d["book"] is None and len(d["links"]) >= 4
       and all(h["isbn"] != "9783000000003" for h in d["history"]["items"]))

    # mit eBay und KI
    integrations.save_section("ebay", {"client_id": "ebay-id", "client_secret": "ebay-secret"})
    ok("Bücher: KI-Aufgabe auswählbar", c.post("/buecher/settings", data={"_csrf": at_b, "ki_entity": "ai_task.claude_ai_task"}).status_code == 302
       and buecher.ki_entity() == "ai_task.claude_ai_task")
    cache.clear("buecher:")
    ex0 = {"zustand": "gut", "erst": "", "umschlag": "", "sign": "", "notiz": ""}
    d = f.post("/buecher/lookup", json={"isbn": "9783551551672", "ex": ex0}, headers=FJ).get_json()
    m = d["market"]
    ok("Bücher: eBay-Angebote eingeteilt (Erstausgabe, Pakete/Hörbuch raus, nur Euro)",
       m["groups"]["normal"]["n"] == 6 and m["groups"]["erst"]["n"] == 2 and m["lots"] == 2 and m["total"] == 11
       and all(x["price"] != 20.0 for x in m["items"]))
    ok("Bücher: Auktion zählt mit Gebot, fremde Links fallen weg",
       any(x["price"] == 3.0 and x["auction"] and x["url"] == "" for x in m["items"]))
    ok("Bücher: Spanne aus den Angeboten (Zustand gut: unteres Viertel bis Median)",
       d["value"] == {"lo": 4.5, "hi": 6.0, "src": "ebay", "basis": "aus 6 Angeboten bei eBay"})
    ok("Bücher: noch keine Schätzung, KI an", d["est"] is None and d["ki"] and not d["running"])
    ai0 = http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={})[1].get("books", 0)
    r = f.post("/buecher/estimate", json={"isbn": "9783551551672", "ex": ex0}, headers=FJ).get_json()
    ok("Bücher: Schätzung läuft im Hintergrund", r["state"] == "running" and re.fullmatch(r"[0-9a-f]{16}", r["key"]))
    r2 = f.post("/buecher/estimate", json={"isbn": "9783551551672", "ex": ex0}, headers=FJ).get_json()
    for _ in range(100):
        j = f.get("/buecher/estimate.json?key=" + r["key"]).get_json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    ok("Bücher: Schätzung fertig, doppelt gestartet = einmal gefragt",
       j["state"] == "done" and j["est"]["lo"] == 5 and j["est"]["hi"] == 9 and r2["state"] in ("running", "done")
       and j["est"]["buy"] == 1.4 and j["est"]["verdict"] == "privat" and "booklooker" in j["est"]["tip"]
       and http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={})[1]["books"] == ai0 + 1)
    hv = j["history"]["items"][0]
    ok("Bücher: Verlauf mit Wert der KI", hv["isbn"] == "9783551551672" and hv["value"]["src"] == "ki" and j["history"]["total"] == 6)
    d = f.post("/buecher/lookup", json={"isbn": "9783551551672", "ex": ex0}, headers=FJ).get_json()
    ok("Bücher: gemerkte Schätzung kommt ohne neue Anfrage", d["est"] and d["est"]["typ"] == 6
       and http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={})[1]["books"] == ai0 + 1)
    ex1 = {**ex0, "erst": "ja"}
    d = f.post("/buecher/lookup", json={"isbn": "9783551551672", "ex": ex1}, headers=FJ).get_json()
    ok("Bücher: 1. Druck → Spanne aus den Erstausgabe-Angeboten, alte Schätzung gilt nicht",
       d["est"] is None and d["value"]["lo"] == 250.0 and "Erstausgabe" in d["value"]["basis"]
       and any("fe=on" in l["url"] for l in d["links"]))
    r = f.post("/buecher/estimate", json={"isbn": "9783551551672", "ex": ex1}, headers=FJ).get_json()
    for _ in range(100):
        j = f.get("/buecher/estimate.json?key=" + r["key"]).get_json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    ok("Bücher: Schätzung mit 1. Druck: Sammlerstück und Merkmale", j["state"] == "done" and j["est"]["collect"] and j["est"]["lo"] == 300
       and "Impressum" in j["est"]["marks"])
    d = f.post("/buecher/lookup", json={"isbn": "9783551551672", "ex": ex0}, headers=FJ).get_json()
    ok("Bücher: zurück zu den alten Angaben – die frühere Schätzung ist noch da", d["est"] and d["est"]["typ"] == 6)
    calls = http("GET", "http://127.0.0.1:8765/ebay/__calls")[1]
    ok("Bücher: eBay nur einmal gefragt (gemerkt), ein Token", calls["ebay"] == 1 and calls["token"] == 1)
    http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={"fail": True})
    r = f.post("/buecher/estimate", json={"isbn": "9783551551672", "ex": {**ex0, "zustand": "stark"}}, headers=FJ).get_json()
    for _ in range(100):
        j = f.get("/buecher/estimate.json?key=" + r["key"]).get_json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    http("POST", "http://127.0.0.1:8765/ha/api/__ai", headers=HA_H, body={"fail": False})
    ok("Bücher: unbrauchbare KI-Antwort → verständlicher Fehler", j["state"] == "error" and "keine brauchbare" in j["error"])
    with storage.locked("buecher", buecher.DEFAULTS) as bs:
        bs["calls"] = {"day": time.strftime("%Y-%m-%d"), "n": buecher.AI_DAY_MAX}
    r = f.post("/buecher/estimate", json={"isbn": "9783551551672", "ex": {**ex0, "sign": "widmung"}}, headers=FJ).get_json()
    for _ in range(100):
        j = f.get("/buecher/estimate.json?key=" + r["key"]).get_json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    ok("Bücher: Tageslimit greift", j["state"] == "error" and "morgen" in j["error"])
    ok("Bücher: Status mit kaputtem Schlüssel → 400", f.get("/buecher/estimate.json?key=../x").status_code == 400)
    ok("Bücher: Einrichten und Startseite (Admin)", c.get("/buecher/settings").status_code == 200
       and "Bücher geprüft" in c.get("/").get_data(as_text=True))
    # Suche nach Titel und Autor, Bücher ohne ISBN
    r = f.post("/buecher/search", json={"q": "stein weisen rowling"}, headers=FJ).get_json()
    ok("Suche: Titel und Autor → Ausgaben, neueste zuerst, nur gedruckte",
       [x["year"] for x in r["results"]] == [2005, 2000, 1998] and r["results"][0]["ref"] == "9783551354013"
       and r["results"][1]["ref"] == "dnb:960000002" and r["results"][1]["license"] and r["source"] == "dnb")
    r = f.post("/buecher/search", json={"q": "stein weisen rowling", "oldest": True}, headers=FJ).get_json()
    ok("Suche: älteste zuerst", [x["year"] for x in r["results"]][0] == 1998 and r["oldest"])
    r = f.post("/buecher/search", json={"q": "Buddenbrooks Mann 1914"}, headers=FJ).get_json()
    ok("Suche: Jahreszahl grenzt ein", [x["ref"] for x in r["results"]] == ["dnb:361193181"])
    ok("Suche: ISBN im Suchfeld → direkt", f.post("/buecher/search", json={"q": "3-551-55167-7"}, headers=FJ).get_json() == {"ref": "9783551551672"})
    ok("Suche: zu kurz → 400", f.post("/buecher/search", json={"q": "a"}, headers=FJ).status_code == 400)
    r = f.post("/buecher/search", json={"q": "hobbit tolkien"}, headers=FJ).get_json()
    ok("Suche: kennt die DNB nichts, hilft Open Library", r["source"] == "ol" and r["results"][0]["ref"] == "9780261102217")
    d = f.post("/buecher/lookup", json={"ref": "dnb:361193181", "ex": ex0}, headers=FJ).get_json()
    ok("Ohne ISBN: Buch über die Katalognummer", d["book"]["title"] == "Buddenbrooks" and d["book"]["isbn"] == "" and d["isbn"] == ""
       and d["book"]["covers"] == [] and d["edition"]["state"] == "spaeter")
    ok("Ohne ISBN: eBay nach Titel und Autor, Fremdes fällt weg", d["market"]["by"] == "titel"
       and {x["price"] for x in d["market"]["items"]} == {45.0, 25.0, 2500.0, 4.0} and d["market"]["groups"]["erst"]["n"] == 1
       and "zu Titel und Autor" in d["value"]["basis"])
    names = [l["name"] for l in d["links"]]
    ok("Ohne ISBN: Links nach Titel (kein momox), Kleinanzeigen", "momox" not in names and "Kleinanzeigen" in names
       and any("_nkw=Buddenbrooks+Mann" in l["url"] for l in d["links"]))
    with storage.locked("buecher", buecher.DEFAULTS) as bs:
        bs["calls"] = {"day": "", "n": 0}
    r = f.post("/buecher/estimate", json={"ref": "dnb:361193181", "ex": ex0}, headers=FJ).get_json()
    for _ in range(100):
        j = f.get("/buecher/estimate.json?key=" + r["key"]).get_json()
        if j["state"] != "running":
            break
        time.sleep(0.05)
    ok("Ohne ISBN: Schätzung und Verlauf", j["state"] == "done" and j["history"]["items"][0]["ref"] == "dnb:361193181"
       and j["history"]["items"][0]["value"]["src"] == "ki")
    ok("Ohne ISBN: Seite öffnet direkt", "dnb:361193181" in f.get("/buecher/?ref=dnb:361193181").get_data(as_text=True))
    ok("ungültige Katalognummer → 400", f.post("/buecher/lookup", json={"ref": "dnb:../x"}, headers=FJ).status_code == 400)
    h = f.post("/buecher/forget", json={"ref": "dnb:361193181"}, headers=FJ).get_json()["history"]
    ok("Ohne ISBN: aus dem Verlauf nehmen", all(x["ref"] != "dnb:361193181" for x in h["items"]))
    h = f.post("/buecher/forget", json={"isbn": "9783551551672"}, headers=FJ).get_json()["history"]
    ok("Bücher: aus dem Verlauf nehmen", all(x["isbn"] != "9783551551672" for x in h["items"]))
    f.post("/buecher/forget", json={"all": True}, headers=FJ)
    ok("Bücher: alles löschen darf nur der Admin", len(buecher.state()["history"]) >= 1)
    integrations.save_section("ebay", {"client_id": "ebay-id", "client_secret": "falsch"})
    cache.clear("buecher:")
    d = f.post("/buecher/lookup", json={"isbn": "9783551551672"}, headers=FJ).get_json()
    ok("Bücher: falscher eBay-Schlüssel → Hinweis, Rest geht", d["book"] and "ungültig" in d["market"]["err"] and d["value"] is None)
    import shutil
    node = shutil.which("node")
    if node:
        res = subprocess.run([node, str(ROOT / "tests" / "scan_test.js")], capture_output=True, text=True, timeout=120)
        ok("Strichcode-Leser (node tests/scan_test.js)", res.returncode == 0)
        if res.returncode:
            print(res.stdout[-2000:])
    else:
        print("skip  Strichcode-Leser (kein node)")

    # --- FRITZ!Box: Weboberflächen der Geräte ---
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from app.tools.fritzbox import webscan

    class Web(BaseHTTPRequestHandler):
        pages: dict = {}

        def log_message(self, *a):
            pass

        def do_GET(self):
            code, headers, body = self.pages.get(self.path, (404, {}, "<title>404 Not Found</title>"))
            self.send_response(code)
            for k, v in {"Content-Type": "text/html; charset=utf-8", **headers}.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body.encode())

    def web_server(pages: dict) -> int:
        srv = ThreadingHTTPServer(("127.0.0.1", 0), type("W", (Web,), {"pages": pages}))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv.server_address[1]

    def free_port() -> int:
        with socket.socket() as sk:
            sk.bind(("127.0.0.1", 0))
            return sk.getsockname()[1]

    pa = web_server({"/": (200, {}, "<html><head><title>Home Assistant</title></head></html>")})
    pb = web_server({"/": (302, {"Location": "/ui/login"}, ""), "/ui/login": (200, {}, "<title>\n Drucker &amp; Scanner </title>")})
    pc = web_server({"/": (400, {}, "The plain HTTP request was sent to HTTPS port")})
    pd = web_server({"/": (301, {"Location": f"http://127.0.0.1:{pa}/"}, "")})
    pe = web_server({"/": (403, {}, "")})                                      # leere Absage (wie AirPlay)
    pf = web_server({})                                                       # 404 auf /
    ph = web_server({"/": (302, {"Location": "/a"}, ""), "/a": (302, {"Location": "/b?x=1"}, ""),
                     "/b?x=1": (200, {}, "<title>NAS</title>")})
    pi = web_server({"/": (200, {}, "<title>Home Assistant</title>")})          # dieselbe Seite auf zweitem Port
    pj = web_server({"/": (401, {"WWW-Authenticate": 'Basic realm="Drucker"'}, "")})
    garbage = socket.socket()
    garbage.bind(("127.0.0.1", 0))
    garbage.listen()
    pg = garbage.getsockname()[1]

    def ssh_like():
        while True:
            conn, _ = garbage.accept()
            conn.sendall(b"SSH-2.0-OpenSSH_9.6\r\n")
            conn.close()
    threading.Thread(target=ssh_like, daemon=True).start()
    pl = web_server({"/": (200, {"Content-Type": "application/json"}, '{"status": "ok"}')})   # API, keine Oberfläche
    pm = web_server({"/": (405, {}, "405: Method Not Allowed")})                              # interner Dienst
    pn = web_server({"/": (200, {}, "<html><body>Hallo</body></html>")})                      # Seite ohne Titel
    closed = free_port()
    ports_before, tls_before = webscan.PORTS, webscan.TLS_FIRST
    answers_before, arp_before = webscan._answers, webscan._arp
    webscan._answers = lambda ip: ip.startswith("127.")      # keine echten Verbindungen ins Netz des Testrechners
    webscan._arp = lambda: None
    webscan.PORTS = {pa: "", pb: "", pc: "", pd: "", pe: "", pf: "", ph: "", pi: "", pj: "Drucker", pg: "", closed: "",
                     pl: "", pm: "", pn: "", 8006: "Proxmox"}
    webscan.TLS_FIRST = {8006}
    res = webscan.scan([
        {"IPAddress": "127.0.0.1", "Active": "1", "MACAddress": "aa:bb:cc:00:00:99", "HostName": "lokal"},
        {"IPAddress": "192.168.179.20", "Active": "1", "X_AVM-DE_Guest": "1", "MACAddress": "AA:BB:CC:00:00:98"},
        {"IPAddress": "192.168.178.20", "Active": "0", "MACAddress": "AA:BB:CC:00:00:97"},
        {"IPAddress": "", "Active": "1", "MACAddress": "AA:BB:CC:00:00:96"},
    ])
    by_port = {x["port"]: x for x in res.get("127.0.0.1", {}).get("services", [])}
    ok("Web: nur Geräte im Heimnetz, die online sind (kein Gast, keine fehlende IP)", list(res) == ["127.0.0.1"])
    ha = min(pa, pi)                                 # von zwei gleichen Seiten bleibt die mit dem kleineren Port
    ok("Web: Seitentitel als Name des Links",
       by_port.get(ha, {}).get("title") == "Home Assistant" and by_port[ha]["url"] == f"http://127.0.0.1:{ha}/")
    ok("Web: Titel steht erst auf der Zielseite der Weiterleitung", by_port.get(pb, {}).get("title") == "Drucker & Scanner")
    ok("Web: HTTPS mit selbst signiertem Zertifikat, Name aus dem Port",
       by_port.get(8006, {}).get("scheme") == "https" and by_port[8006]["title"] == "Proxmox"
       and by_port[8006]["url"] == "https://127.0.0.1:8006/")
    ok("Web: geschlossen, kein HTTP oder „bitte HTTPS“ ohne TLS → kein Link", not {pc, pg, closed} & set(by_port))
    ok("Web: Weiterleitung auf einen schon gefundenen Dienst bekommt keinen eigenen Link", pd not in by_port)
    ok("Web: 404 und leere Absage sind keine Oberfläche", not {pe, pf} & set(by_port))
    ok("Web: Titel nach mehreren Weiterleitungen", by_port.get(ph, {}).get("title") == "NAS")
    ok("Web: gleiche Seite auf zwei Ports nur einmal", len({pa, pi} & set(by_port)) == 1)
    ok("Web: Anmeldung per Browser-Dialog (401) bleibt", by_port.get(pj, {}).get("title") == "Drucker")
    ok("Web: JSON-API und Fehlerseite (405) sind keine Oberfläche, Seite ohne Titel schon",
       not {pl, pm} & set(by_port) and pn in by_port)
    off = {"IPAddress": "127.0.0.1", "Active": "0", "MACAddress": "aa:bb:cc:00:00:47", "HostName": "n8n", "InterfaceType": ""}
    ok("FRITZ!Box sagt offline, Gerät antwortet → online", [h.get("Seen") for h in webscan.scannable([off])] == ["1"])
    ok("… und bekommt den Vollscan (hängt am Kabel bzw. an der Proxmox-Bridge)", len(webscan.full_candidates([off])) == 1)
    ok("alter Eintrag mit derselben IP wie ein aktives Gerät wird nicht doppelt geprüft",
       [h["MACAddress"] for h in webscan.scannable([off, {**off, "Active": "1", "MACAddress": "AA:BB:CC:00:00:48"}])]
       == ["AA:BB:CC:00:00:48"])
    webscan._arp = lambda: {"127.0.0.1": "11:22:33:44:55:66"}
    ok("antwortet, aber laut ARP ein anderes Gerät (IP neu vergeben) → nicht online", webscan.scannable([off]) == [])
    webscan._arp = lambda: {"127.0.0.1": "AA:BB:CC:00:00:47"}
    ok("antwortet und MAC passt → online", len(webscan.scannable([off])) == 1)
    webscan._arp = lambda: None
    ok("Web: Ergebnis gespeichert, MAC zum Abgleich", webscan.state()["hosts"]["127.0.0.1"]["mac"] == "AA:BB:CC:00:00:99")
    storage.save(webscan.STORE, {"last_run": int(time.time()), "duration": 3.2, "hosts": {
        "192.168.178.37": {"mac": "AA:BB:CC:00:00:01", "name": "pve", "services": [
            {"port": 8006, "scheme": "https", "title": "Proxmox <b>", "status": 200, "redirect": "",
             "url": "https://192.168.178.37:8006/"}]},
        "192.168.178.20": {"mac": "AA:BB:CC:00:00:02", "name": "gaming-pc", "seen": True, "services": []},
        "192.168.178.55": {"mac": "FF:FF:FF:00:00:00", "name": "alt", "services": [
            {"port": 80, "scheme": "http", "title": "Alt", "status": 200, "redirect": "", "url": "http://192.168.178.55/"}]}}})
    fp = c.get("/fritzbox/").get_data(as_text=True)
    ok("FRITZ!Box: Link zur Weboberfläche, Titel maskiert",
       'href="https://192.168.178.37:8006/"' in fp and "Proxmox &lt;b&gt;" in fp and "Proxmox <b>" not in fp
       and 'data-web="1"' in fp and 'id="onlyweb"' in fp)
    ok("FRITZ!Box: Fund zu einer IP, die jetzt ein anderes Gerät hat, wird nicht verlinkt", "http://192.168.178.55/" not in fp)
    ok("FRITZ!Box: Gerät, das nur die Suche als online sieht, zählt als online (ohne Wecken-Knopf)",
       "3 online" in fp and "antwortet, auch wenn die FRITZ!Box" in fp and "⏰ Wecken" not in fp)
    ok("Startseite: Geräte mit Weboberfläche", "1 mit Weboberfläche" in c.get("/").get_data(as_text=True))
    webscan.PORTS = {}                               # keine echten Verbindungen ins Netz des Testrechners
    r = c.post("/fritzbox/webscan", data={"_csrf": at})
    ok("FRITZ!Box: „Jetzt suchen“ prüft die Geräte im Heimnetz",
       r.status_code == 302 and list(webscan.state()["hosts"]) == ["192.168.178.37"])
    # Vollscan: alle Ports der Server, gespeichert werden nur Weboberflächen; die schnelle Suche prüft sie danach mit
    pk = web_server({"/": (200, {}, "<title>n8n.io - Workflow Automation</title>")})   # Port auf keiner Liste
    webscan.PORTS = {pa: ""}
    full_before = webscan.FULL_PORTS
    webscan.FULL_PORTS = sorted({pa, pk, pg, closed, 9100})
    lan = [{"IPAddress": "127.0.0.1", "Active": "1", "MACAddress": "bc:24:11:00:00:47", "HostName": "n8n",
            "InterfaceType": "802.11"},
           {"IPAddress": "192.168.178.99", "Active": "1", "MACAddress": "AA:BB:CC:00:00:95", "InterfaceType": "802.11"}]
    ok("Vollscan nur für Server (Proxmox-MAC oder Kabel)", [h["IPAddress"] for h in webscan.full_candidates(lan)] == ["127.0.0.1"])
    full = webscan.full_scan(lan)
    ok("Vollscan findet Weboberfläche auf eigenem Port, nicht SSH & Co.", full.get("127.0.0.1", {}).get("ports") == sorted([pa, pk]))
    ok("Vollscan: Stand gespeichert", webscan.state()["full_checked"] == 1 and webscan.full_running() == 0)
    res = webscan.scan(lan[:1])
    ok("schnelle Suche prüft Funde aus dem Vollscan mit",
       {x["port"]: x["title"] for x in res["127.0.0.1"]["services"]}.get(pk) == "n8n.io - Workflow Automation")
    ok("Druckerport bekommt nie ein GET", webscan.probe("127.0.0.1", 9100) is None)
    from app.tools import fritzbox as fb_tool
    ok("Proxy-Manager-Ziele als zusätzliche Ports", fb_tool.npm_ports().get("192.168.178.42") == {8000})
    webscan.PORTS, cand_before = {}, webscan.full_candidates
    webscan.full_candidates = lambda hosts: []           # keine echten Verbindungen ins Netz des Testrechners
    r = c.post("/fritzbox/fullscan", data={"_csrf": at})
    for _ in range(50):
        if not webscan.full_running():
            break
        time.sleep(0.1)
    fp = c.get("/fritzbox/").get_data(as_text=True)
    ok("„Vollscan starten“ läuft im Hintergrund", r.status_code == 302 and "Vollscan starten" in fp and "0 Geräte" in fp)
    ok("Geräteliste sortierbar", fp.count('class="th-sort"') == 6 and 'data-s-ip="192.168.178.37"' in fp and 'id="hostsort"' in fp)
    webscan.full_candidates, webscan.FULL_PORTS = cand_before, full_before
    webscan._answers, webscan._arp = answers_before, arp_before
    webscan.PORTS, webscan.TLS_FIRST = ports_before, tls_before

    # --- Arr (Medien-Apps) ---
    M = "http://127.0.0.1:8765"
    ok("Arr: ohne Zugang Hinweis statt Fehler", "Jetzt einrichten" in c.get("/arr/").get_data(as_text=True))
    http("POST", M + "/__arr", body={"__reset": True})
    integrations.save_section("arr", {"radarr_url": M + "/radarr", "radarr_key": "radarr-key", "sonarr_url": M + "/sonarr",
                                      "sonarr_key": "sonarr-key", "prowlarr_url": M + "/prowlarr", "prowlarr_key": "prowlarr-key",
                                      "sabnzbd_url": M + "/sab", "sabnzbd_key": "sab-key", "seerr_url": M + "/seerr",
                                      "recyclarr_url": M + "/recyclarr", "recyclarr_key": "recyclarr-key",
                                      "seerr_key": "seerr-key", "jellyfin_url": M + "/jf", "jellyfin_key": "jf-key",
                                      "qbit_url": M + "/qbit", "qbit_user": "admin", "qbit_password": "qbit-pass"})
    st = c.get("/settings/").get_data(as_text=True)
    ok("Arr: Schlüssel erscheinen nie in den Einstellungen", 'id="arr"' in st and "radarr-key" not in st and "qbit-pass" not in st
       and 'name="recyclarr_key"' in st and "recyclarr-key" not in st)
    ARR_FORM = {"_csrf": at, "qbit_url": M + "/qbit", "qbit_user": "admin",
                **{f"{a}_url": M + "/" + {"sabnzbd": "sab", "jellyfin": "jf"}.get(a, a)
                   for a in ("radarr", "sonarr", "prowlarr", "sabnzbd", "seerr", "jellyfin", "recyclarr")}}
    r = c.post("/settings/arr", data={**ARR_FORM, "radarr_key": "falsch"}, follow_redirects=True)
    ok("Arr: falscher Schlüssel wird beim Testen gemeldet, andere Apps trotzdem", "Radarr: API-Schlüssel ungültig" in r.get_data(as_text=True)
       and "Sonarr 4.0.20" in r.get_data(as_text=True))
    r = c.post("/settings/arr", data={**ARR_FORM, "radarr_key": "radarr-key"}, follow_redirects=True)
    ok("Arr: Test über alle acht Apps", "Verbunden: Radarr 7.0.3" in r.get_data(as_text=True) and "Jellyfin 12.4.0" in r.get_data(as_text=True)
       and "qBittorrent v5.1.2" in r.get_data(as_text=True) and "Recyclarr 9.2.0" in r.get_data(as_text=True))
    from app.tools import arr as arr_tool
    cache.clear("arr:")
    ap = c.get("/arr/").get_data(as_text=True)
    ok("Arr: Recyclarr zeigt die Version ohne Build-Metadaten", "Recyclarr" in ap and "9.2.0" in ap and "Branch.master" not in ap)
    ok("Arr: Anfrage mit deutschem Titel, Poster und Knöpfen", "Dune: Teil Drei" in ap and "image.tmdb.org/t/p/w154/dune3.jpg" in ap
       and "/arr/request/7/approve" in ap and "von Paula" in ap)
    ok("Arr: Downloads beider Apps, hängender zuerst mit Grund", ap.index("Severance") < ap.index("Dune: Part Three")
       and "Keine passende Folge gefunden" in ap and "S03E04" in ap and "75 %" in ap)
    ok("Arr: VPN, Usenet-Tempo, Speicher, Jellyfin", "VPN · Port offen" in ap and "50,0 MB/s" in ap and "279,4 GB frei" in ap
       and "3 Filme · 1 Serien" in ap and "Paula" in ap and "S02E01" in ap and ap.count('class="timeline-row"') >= 4)
    ok("Arr: Warnungen der Apps und Kalender", "Alle Indexer sind" in ap and "S03E05" in ap and "Digital" in ap)
    ok("Arr: Familie kommt nicht hinein", f.get("/arr/").status_code == 302)
    c.post("/arr/request/7/approve", data={"_csrf": at, "title": "Dune"})
    ok("Arr: Anfrage freigeben", http("GET", M + "/__arr")[1]["requests"][0]["status"] == 2
       and "/arr/request/7/approve" not in c.get("/arr/").get_data(as_text=True))
    c.post("/arr/sab/pause", data={"_csrf": at})
    c.post("/arr/qbit/stop", data={"_csrf": at})
    c.post("/arr/queue/sonarr/21/remove", data={"_csrf": at, "title": "Severance"})
    ok("Arr: SABnzbd, qBittorrent anhalten, Download ersetzen (Sperrliste + neu suchen)",
       http("GET", M + "/__arr")[1]["sab_paused"] and http("GET", M + "/__arr")[1]["qbit_stopped"]
       and http("GET", M + "/__arr")[1]["removed"] == [["sonarr", 21, "true", "true"]])
    ok("Arr: qBittorrent meldet sich nur einmal an", http("GET", M + "/__arr")[1]["qbit_logins"] == 1)
    from app.integrations import arr_api
    try:
        arr_api.Recyclarr(M + "/recyclarr", "falsch").version()
        bad = ""
    except IntegrationError as e:
        bad = str(e)
    ok("Arr: Recyclarr weist ungültigen Bearer-Token zurück", "Recyclarr: API-Schlüssel ungültig" in bad)
    http("POST", M + "/__arr", body={"qbit_v4": True})
    arr_api._qbit_sid.clear()
    v4_ok = arr_api.QBittorrent(M + "/qbit", "admin", "qbit-pass").version() == "v5.1.2"
    try:
        arr_api.QBittorrent(M + "/qbit", "admin", "falsch").version()
        bad = ""
    except IntegrationError as e:
        bad = str(e)
    http("POST", M + "/__arr", body={"qbit_v4": False})
    arr_api._qbit_sid.clear()
    ok("Arr: qBittorrent-Anmeldung klappt mit 5.x (204, QBT_SID_*) und 4.x (Ok., SID); falsches Passwort erkannt",
       v4_ok and "Passwort falsch" in bad)
    ok("Arr: Aktion ohne Formular-Token abgelehnt", c.post("/arr/sab/resume", data={}).status_code == 400)
    cache.clear("arr:")
    page = c.get("/arr/").get_data(as_text=True)
    ok("Arr: Schalter „Torrents nutzen“ steht auf An", 'id="arr-torrent-switch"' in page
       and 'aria-pressed="true">An<' in page and "VPN · Port offen" in page)
    r = c.post("/arr/torrents/off", data={"_csrf": at}, follow_redirects=True).get_data(as_text=True)
    st = http("GET", M + "/__arr")[1]
    ok("Arr: Torrents aus – Radarr und Sonarr nur noch Usenet, Torrents angehalten",
       "nur noch über Usenet" in r and st["qbit_stopped"]
       and all(not d["enableTorrent"] and d["enableUsenet"] and d["preferredProtocol"] == "usenet"
               for app in ("radarr", "sonarr") for d in st["delay"][app]))
    http("POST", M + "/__arr", body={"qbit_connection": "disconnected"})
    cache.clear("arr:")
    data_off = arr_tool.collect()
    page = c.get("/arr/").get_data(as_text=True)
    ok("Arr: bei Torrents aus kein VPN-Alarm, qBittorrent-Zeile ausgeblendet",
       data_off["torrents"] == "off" and not any(p["key"] in ("vpn", "port") for p in data_off["problems"])
       and "aus – nur Usenet" in page and "keine Verbindung" not in page and 'aria-pressed="true">Aus<' in page)
    http("POST", M + "/__arr", body={"qbit_connection": "connected"})
    ok("Arr: Torrent-Schalter nur mit Formular-Token", c.post("/arr/torrents/on", data={}).status_code == 400
       and not http("GET", M + "/__arr")[1]["delay"]["radarr"][0]["enableTorrent"])
    r = c.post("/arr/torrents/on", data={"_csrf": at}, follow_redirects=True).get_data(as_text=True)
    st = http("GET", M + "/__arr")[1]
    ok("Arr: Torrents wieder an, Torrents laufen weiter",
       "dürfen wieder Torrents nutzen" in r and not st["qbit_stopped"]
       and all(d["enableTorrent"] for app in ("radarr", "sonarr") for d in st["delay"][app]))
    cache.clear("arr:")
    sent = []
    send_before = arr_tool.notify.send
    arr_tool.notify.send = lambda title, msg, **kw: sent.append((title, msg, kw.get("priority"))) or []
    integrations.save_section("notify", {"ntfy_topic": "smoke-arr"})
    arr_tool.check_job()
    ok("Arr: erster Lauf meldet nichts Altes", sent == [] and arr_tool.settings()["last_check"])
    from datetime import datetime as _dt, timezone as _tz
    reqs = http("GET", M + "/__arr")[1]["requests"] + [{"id": 8, "status": 1, "type": "tv", "createdAt": "2026-11-29T10:00:00.000Z",
                                                       "requestedBy": {"displayName": "Paula"}, "seasons": [{"seasonNumber": 1}],
                                                       "media": {"tmdbId": 95396, "mediaType": "tv", "status": 2}}]
    http("POST", M + "/__arr", body={"requests": reqs, "qbit_connection": "disconnected", "sonarr_down": True,
                                     "imports": [{"date": _dt.now(_tz.utc).isoformat().replace("+00:00", "Z"), "movie": "Dune: Part Three"}]})
    arr_tool.check_job()
    msg = sent[0][1] if sent else ""
    ok("Arr: neue Anfrage und fertiger Film gemeldet, Ausfall/VPN noch nicht (Neustart?)",
       len(sent) == 1 and "Neue Anfrage von Paula: Severance (2022) – Staffel 1" in msg and "Fertig: Dune: Part Three (2026)" in msg
       and "VPN" not in msg and "Sonarr" not in msg)
    arr_tool.check_job()
    msg = sent[1][1] if len(sent) > 1 else ""
    ok("Arr: beim zweiten Mal in Folge Ausfall und VPN, dringend", "Sonarr: HTTP 503" in msg and "VPN ist vermutlich getrennt" in msg
       and sent[1][2] == "high" and "Neue Anfrage" not in msg)
    arr_tool.check_job()
    ok("Arr: dasselbe Problem nur einmal", len(sent) == 2)
    http("POST", M + "/__arr", body={"qbit_connection": "connected", "sonarr_down": False})
    arr_tool.check_job()
    ok("Arr: Entwarnung, wenn es wieder läuft", len(sent) == 3 and "wieder verbunden" in sent[2][1] and "Sonarr ist wieder erreichbar" in sent[2][1])
    # Morgenbericht
    from datetime import timedelta as _td
    GiB = 1024 ** 3
    now_iso = _dt.now(_tz.utc).isoformat().replace("+00:00", "Z")
    old_iso = (_dt.now(_tz.utc) - _td(days=3)).isoformat().replace("+00:00", "Z")
    http("POST", M + "/__arr", body={"cal_days": 0, "free": 300 * GiB,
                                     "imports": [{"date": now_iso, "movie": "Dune: Part Three"}, {"date": old_iso, "movie": "Uralt"}],
                                     "ep_imports": [{"date": now_iso, "series": "Severance", "s": 3, "e": 5},
                                                    {"date": now_iso, "series": "Severance", "s": 3, "e": 6}],
                                     "failed": [{"date": now_iso, "movie": "Kaputt"}, {"date": now_iso, "movie": "Dune: Part Three"}]})
    n0 = len(sent)
    morning = _dt.now().replace(hour=7, minute=5, second=0, microsecond=0)
    # Neuigkeiten der Apps: Radarr über /update, die anderen über GitHub; KI wie beim Einkaufen
    from app.tools.arr import releases as arr_rel
    gh_before, arr_rel.GITHUB = arr_rel.GITHUB, M + "/gh"
    with storage.locked("einkauf") as es:
        ki_before = es.setdefault("ki", {}).get("entity", "")
        es["ki"]["entity"] = "ai_task.claude_ai_task"

    def rel_iso(days_before_morning):
        return _dt.fromtimestamp(morning.timestamp() - days_before_morning * 86400, _tz.utc).isoformat().replace("+00:00", "Z")
    ai_news0 = http("POST", M + "/ha/api/__ai", body={"fail": False}, headers={"Authorization": "Bearer ha-token"})[1].get("news", 0)
    http("POST", M + "/__arr", body={
        "updates": {"radarr": [{"version": "7.1.0.11000", "releaseDate": rel_iso(0.1), "installed": False,
                                "changes": {"new": ["Filter movies by movie file quality"], "fixed": ["Importing single files from Freebox"]}},
                               {"version": "7.0.3.10918", "releaseDate": rel_iso(20), "installed": True, "changes": {"fixed": ["Alt"]}}]},
        "gh": {"qbittorrent/qBittorrent": [{"tag_name": "release-5.4.0beta1", "published_at": rel_iso(0.2), "prerelease": True, "body": "- Beta"},
                                           {"tag_name": "release-5.3.1", "published_at": rel_iso(10), "prerelease": False,
                                            "body": "- BUGFIX: Fix crash on start (glassez) #25070"}],
               "recyclarr/recyclarr": [{"tag_name": "v9.3.0", "published_at": rel_iso(20), "body": "- Sync"}],
               "seerr-team/seerr": [{"tag_name": "v3.5.2", "published_at": rel_iso(30), "body": "- alt"}],
               "jellyfin/jellyfin": [{"tag_name": "v12.5.0", "published_at": rel_iso(20), "body": "- Groß"},
                                     {"tag_name": "v10.11.9", "published_at": rel_iso(0.1), "body": "- Nachzügler des alten Zweigs"}]}})
    cache.clear("arr:")
    arr_tool.report_job(now=morning.replace(hour=6, minute=55))
    ok("Arr-Bericht: vor der eingestellten Uhrzeit nichts", len(sent) == n0)
    arr_tool.report_job(now=morning)
    rep = sent[-1][1] if len(sent) > n0 else ""
    ok("Arr-Bericht: um 7 Uhr mit Neuem (Folgen je Serie), Fehlschlag, Anfrage, Terminen und Speicher",
       len(sent) == n0 + 1 and sent[-1][0] == "Arr · Morgenbericht"
       and "Neu seit gestern: 1 Film, 2 Folgen" in rep and "• Dune: Part Three (2026)\n" in rep and "• Severance: S03E05, S03E06" in rep
       and "Uralt" not in rep and "Fehlgeschlagen, wird neu gesucht: 1 Film\n• Kaputt (2026)" in rep
       and "Anfragen warten auf dich: 1\n• Severance (2022) – Staffel 1 (von Paula)" in rep
       and "Dune: Part Three (2026) erscheint digital" in rep and "Severance S03E05 um " in rep
       and "Sonarr: Alle Indexer" in rep and f"300 GB frei von {491e9 / GiB:.0f} GB" in rep and "Jellyfin:" in rep)
    ai_news = http("POST", M + "/ha/api/__ai", body={}, headers={"Authorization": "Bearer ha-token"})[1].get("news", 0) - ai_news0
    ok("Arr-Neuigkeiten: neue Versionen mit KI-Kurzfassung (höchstens 3 Punkte), alte Version wartet, Beta und alter Zweig nicht",
       "\n\n📰 Neuigkeiten der Apps\n🆕 Radarr 7.1.0.11000 – läuft noch 7.0.3.10918\n"
       "  • Neu in Radarr 7.1.0.11000: Filme nach Qualität filtern\n  • Behoben: Import von Freebox\n"
       "  • Sicherheit: Hostnamen werden geprüft\n🆕 qBittorrent 5.3.1 – läuft noch v5.1.2\n" in rep
       and "Vierter Punkt" not in rep and "⬆️ Jellyfin 12.5.0 wartet seit 20 Tagen (läuft: 12.4.0)" in rep
       and "10.11.9" not in rep and "5.4.0" not in rep and "Seerr 3.5.2" not in rep and ai_news == 2
       and "Recyclarr 9.3.0 wartet seit 20 Tagen (läuft: 9.2.0)" in rep
       and "radarr:7.1.0.11000" in arr_tool.settings()["rel_notes"]
       and arr_tool.settings()["versions"].get("radarr") == "7.0.3.10918")
    arr_tool.report_job(now=morning.replace(minute=40))
    ok("Arr-Bericht: nur einmal am Tag", len(sent) == n0 + 1)
    upd = http("GET", M + "/__arr")[1]["updates"]
    upd["sonarr"] = [{"version": "4.1.0.3100", "releaseDate": rel_iso(-0.5), "installed": False,
                      "changes": {"new": ["Add Trusted Networks setting (#123)"],
                                  "fixed": ["Bump FFprobe to 5.1.10", "Importing single files from Freebox [ #2625 ]"]}}]
    http("POST", M + "/ha/api/__ai", body={"fail": True}, headers={"Authorization": "Bearer ha-token"})
    http("POST", M + "/__arr", body={"free": 291 * GiB, "imports": [], "ep_imports": [], "failed": [], "updates": upd,
                                     "ver": {"radarr": "7.1.0.11000"}})
    cache.clear("arr:")
    arr_tool.report_job(now=morning + _td(days=1, hours=4))
    ok("Arr-Bericht: nach 11 Uhr wird ein verpasster Bericht nicht mehr nachgeholt", len(sent) == n0 + 1)
    arr_tool.report_job(now=morning + _td(days=1, hours=2))
    rep = sent[-1][1] if len(sent) > n0 + 1 else ""
    ok("Arr-Bericht: am nächsten Tag seit dem letzten Bericht, mit Speicher-Vergleich",
       len(sent) == n0 + 2 and "Nichts Neues seit gestern" in rep and "291 GB frei" in rep and "(−9 GB seit gestern)" in rep)
    ok("Arr-Neuigkeiten: Update erkannt, ohne KI Auszug im Original (ohne Bump, ohne #Nummern), Erinnerung an wartende Version",
       "✅ Radarr aktualisiert: 7.0.3.10918 → 7.1.0.11000" in rep and "🆕 Radarr" not in rep
       and "🆕 Sonarr 4.1.0.3100 – läuft noch 4.0.20.3014\n  • Neu: Add Trusted Networks setting\n"
           "  • Behoben: Importing single files from Freebox" in rep and "Bump" not in rep
       and "⬆️ qBittorrent 5.3.1 wartet seit 11 Tagen (läuft: v5.1.2)" in rep and "Jellyfin 12.5.0 wartet seit 21 Tagen" in rep
       and "sonarr:4.1.0.3100" not in arr_tool.settings()["rel_notes"])
    r = c.post("/arr/report", data={"_csrf": at}, follow_redirects=True).get_data(as_text=True)
    ok("Arr-Bericht: „Bericht jetzt schicken“ zählt nicht als Tagesbericht",
       "Morgenbericht verschickt" in r and len(sent) == n0 + 3
       and arr_tool.settings()["report_last"] == (morning + _td(days=1)).date().isoformat())
    ok("Arr-Bericht: Knopf nur mit Formular-Token", c.post("/arr/report", data={}).status_code == 400 and len(sent) == n0 + 3)
    page = c.get("/arr/").get_data(as_text=True)
    ok("Arr-Bericht: Einstellungen auf der Seite", 'name="report"' in page and "Bericht jetzt schicken" in page
       and '<option value="7" selected' in page and "Letzter Morgenbericht" in page and 'name="report_news" value="1" checked' in page
       and "Auszug auf Englisch" not in page)
    c.post("/arr/settings", data={"_csrf": at, "report_hour": "9", "notify_requests": "1", "notify_imports": "1",
                                  "notify_problems": "1", "disk_warn_gb": "50"})
    ok("Arr-Bericht: abschalten und Uhrzeit speichern", not arr_tool.settings()["report"] and arr_tool.settings()["report_hour"] == 9
       and not arr_tool.settings()["report_news"])
    arr_tool.report_job(now=morning + _td(days=2, hours=2))
    ok("Arr-Bericht: ausgeschaltet kommt nichts", len(sent) == n0 + 3)
    http("POST", M + "/__arr", body={"cal_days": 2, "free": 300e9, "ver": {}, "updates": {}, "gh": {}})
    http("POST", M + "/ha/api/__ai", body={"fail": False}, headers={"Authorization": "Bearer ha-token"})
    arr_rel.GITHUB = gh_before
    with storage.locked("einkauf") as es:
        es["ki"]["entity"] = ki_before
    arr_tool.notify.send = send_before
    hp = c.get("/").get_data(as_text=True)
    ok("Arr: Karte auf der Startseite", "Anfrage(n) offen" in hp and 'href="/arr/"' in hp)
    # --- 3D-Drucker (Bambu Lab über Home Assistant, Druckdatei per FTPS) ---
    import gzip as _gzip
    import io as _io
    import zipfile as _zip
    from app.tools import drucker as pr_tool
    from app.tools.drucker import gcode as pr_gcode
    HA_H = {"Authorization": "Bearer ha-token"}
    PR_ = "p1s_01p00c591501419"
    FX = {"X-CSRF-Token": at, "X-Requested-With": "fetch"}
    TASK = "checked-920354bb-aedd-422f-b980-534c29c36990-halter-v5-sunlu-supertack-druck"
    http("POST", M + "/__ftp", body={"files": {f"/cache/{TASK}.3mf": None}, "code": "12345678", "clear_log": True})
    cache.clear("drucker:")
    c.post("/drucker/licht/on", headers=FX)                        # Ausgangslage, falls mocks.py schon lief
    page = c.get("/drucker/").get_data(as_text=True)
    ok("Drucker: Auftrag, Schicht und AMS aus Home Assistant", "halter-v5-sunlu-supertack-druck" in page and "Schicht 5 von 139" in page
       and "Bambu PLA Matte" in page and "34 % Feuchte" in page and "SuperTack" in page and "0,4 mm · gehärteter Stahl" in page
       and "checked-920354bb" not in page and 'data-layer="5"' in page and 'data-camera="1"' in page)
    ok("Drucker: ohne Zugangscode Hinweis statt 3D", 'data-state="no_code"' in page and "#bambu" in page)
    ok("Drucker: Licht-Schalter steht auf An", 'aria-pressed="true">An<' in page)
    ok("Drucker: Familie kommt nicht hinein", f.get("/drucker/").status_code == 302 and f.get("/drucker/kamera.jpg").status_code == 302)
    r = c.get("/drucker/kamera.jpg")
    ok("Drucker: Kamerabild über das Dashboard", r.status_code == 200 and r.mimetype == "image/png" and r.headers["Cache-Control"] == "no-store")
    r = c.get("/drucker/titelbild?v=1")
    ok("Drucker: Vorschaubild", r.status_code == 200 and r.data[:4] == b"\x89PNG")
    r = c.post("/drucker/licht/off", headers=FX)
    calls = http("GET", M + "/ha/api/__calls", headers=HA_H)[1]
    ok("Drucker: Licht aus über Home Assistant", r.status_code == 200 and r.json["ok"]
       and calls[-1] == ["light", "turn_off", "light.p1s_01p00c591501419_druckraumbeleuchtung"]
       and 'aria-pressed="true">Aus<' in c.get("/drucker/").get_data(as_text=True))
    c.post("/drucker/licht/on", headers=FX)
    ok("Drucker: Licht nur mit Formular-Token", c.post("/drucker/licht/off", headers={"X-Requested-With": "fetch"}).status_code == 400
       and c.post("/drucker/licht/blinken", headers=FX).status_code == 404)
    pr_tool.check_job()
    ok("Drucker: Karte auf der Startseite", "Druckt · 20 % · fertig" in c.get("/").get_data(as_text=True))

    class _FakeHA:
        def states(self):
            return [{"entity_id": e} for e in ("sensor.x1c_abc_print_progress", "camera.x1c_abc_camera", "light.x1c_abc_chamber_light",
                                               "sensor.x1c_abc_ams_1_tray_2", "sensor.x1c_abc_ams_1_humidity", "sensor.anderes_print_status")]
    fd = pr_tool.discover(_FakeHA())
    ok("Drucker: findet auch englische Gerätenamen", fd["prefix"] == "x1c_abc" and fd["entities"] == {
        "progress": "sensor.x1c_abc_print_progress", "camera": "camera.x1c_abc_camera", "light": "light.x1c_abc_chamber_light"}
       and fd["ams"] == {"1": {"slots": {"2": "sensor.x1c_abc_ams_1_tray_2"}, "humidity": "sensor.x1c_abc_ams_1_humidity"}})

    g = pr_gcode.parse(_io.StringIO("\n".join([
        "M83", "G90", "; FEATURE: Custom", "G1 X0 Y0", "G1 X50 Y0 E10",                      # Startcode: Reinigungslinie
        "; CHANGE_LAYER", "; Z_HEIGHT: 0.2", "; FEATURE: Outer wall", "G1 X100 Y100", "G1 X110 Y100 E1", "G1 X110 Y110 E1",
        "G1 E-.8", "G1 X105 Y105", "G1 E.8", "; FEATURE: Sparse infill", "G3 X95 Y105 I-5 J0 E.5",
        "; CHANGE_LAYER", "; Z_HEIGHT: 0.4", "T1", "T1000", "; FEATURE: Inner wall", "G1 X100 Y100", "G1 X110 Y100 E1",
        "; MACHINE_END_GCODE_START", "G1 X0 Y0 E5", "; filament_colour = #000000;#FF8800"])))
    gp, gcol = g
    arc = [(gp.xy[i], gp.xy[i + 1]) for i in range(2 * gp.starts[1], 2 * (gp.starts[1] + gp.lens[1]), 2)]
    ok("G-Code: Schichten, Arten, Werkzeug, Bogen, ohne Start- und Endcode", gp.z == [0.2, 0.4] and list(gp.codes) == [0, 2, 9]
       and list(gp.layers) == [0, 0, 1] and gcol == ["#000000", "#FF8800"] and len(arc) > 8 and max(y for _, y in arc) > 10990
       and arc[-1] == (9500, 10500) and min(gp.xy) >= 9500)

    gt, _ = pr_gcode.parse(_io.StringIO("\n".join(["M83", "G90", "M204 S10000", "; CHANGE_LAYER", "; Z_HEIGHT: 0.2",
                                                     "; FEATURE: Outer wall", "G1 X0 Y0 F6000", "G1 X100 Y0 E5", "G4 P500",
                                                     "M73 P50 R1", "G1 X100 Y100 E5"])))
    ok("G-Code: Fahrplan mit Beschleunigung, Pause und Marke", abs(gt.t[1] - gt.t[0] - 1.01) < 1e-3
       and abs(gt.sync["p"][0][1] - gt.t[1] - 0.5) < 0.01 and gt.sync["r"] == [[1, gt.sync["p"][0][1]]] and gt.t[2] > gt.t[1] + 0.5)

    def _layer(z, size, tool=None):
        out = ["; CHANGE_LAYER", f"; Z_HEIGHT: {z}", f"G1 Z{z}"] + ([f"T{tool}"] if tool is not None else [])
        out += ["; start printing object, unique label id: 15", "M624 AQAAAAAAAAA="]
        out += ["; FEATURE: Outer wall", "G1 X100 Y100"] + [f"G1 X{x} Y{y} E.5" for x, y in
                                                             ((100 + size, 100), (100 + size, 100 + size), (100, 100 + size), (100, 100))]
        out += ["; stop printing object, unique label id: 15", "M625", "; start printing object, unique label id: 27", "M624 AgAAAAAAAAA="]
        return out + ["; FEATURE: Sparse infill", "G1 X105 Y105", "G3 X115 Y105 I5 J0 E.4", "; stop printing object, unique label id: 27", "M625"]
    head = ["M83", "G90", "; FEATURE: Custom", "G1 X0 Y0", "G1 X50 Y0 E10"]
    tail = ["; MACHINE_END_GCODE_START", "G1 X0 Y0 E3"]
    slices = ('<?xml version="1.0" encoding="UTF-8"?><config><plate><metadata key="index" value="1"/><metadata key="weight" value="10.0"/>'
              '<filament id="1" type="PLA" color="#000000" used_g="10" used_m="3"/></plate><plate><metadata key="index" value="2"/>'
              '<metadata key="weight" value="46.66"/><object identify_id="15" name="halter-v5.stl" skipped="false"/>'
              '<object identify_id="27" name="clip.stl" skipped="false"/>'
              '<filament id="1" type="PLA" color="#000000" used_g="40" used_m="13"/>'
              '<filament id="2" type="PETG" color="#FF8800" used_g="6.66" used_m="3.03"/></plate></config>')
    zbuf = _io.BytesIO()
    with _zip.ZipFile(zbuf, "w", _zip.ZIP_DEFLATED) as z:
        z.writestr("Metadata/plate_1.gcode", "\n".join(head + _layer(0.2, 20) + _layer(0.4, 20) + tail))
        z.writestr("Metadata/plate_2.gcode", "\n".join(head + _layer(0.2, 30) + ["M73 L5", "M73 P20 R66"] + _layer(0.4, 30, 1)
                                                        + ["M73 L6", "M73 P21 R65"] + _layer(0.6, 30, 0) + tail))
        z.writestr("Metadata/slice_info.config", slices)
        z.writestr("3D/3dmodel.model", "<model/>")
    TMF = base64.b64encode(zbuf.getvalue()).decode()
    http("POST", M + "/__ftp", body={"files": {f"/cache/{TASK}.3mf": TMF}})
    r = c.post("/settings/bambu", data={"_csrf": at, "host": "", "access_code": "falsch"}, follow_redirects=True).get_data(as_text=True)
    ok("Drucker: falscher Zugangscode wird gemeldet", "Zugangscode falsch" in r)
    r = c.post("/settings/bambu", data={"_csrf": at, "host": "", "access_code": "12345678"}, follow_redirects=True).get_data(as_text=True)
    ok("Drucker: Zugangscode geprüft, nie angezeigt", "SD-Karte lesbar" in r and 'id="bambu"' in r and "12345678" not in r)
    pr_tool.check_job()
    d = pr_tool.collect()
    meta = pr_tool.model_meta(d["model_key"]) or {}
    ok("Drucker: Druckdatei geholt und zerlegt, Platte nach Gewicht gewählt", meta.get("plate") == 2 and meta.get("layers") == 3
       and [(t["t"], t["color"], t["type"]) for t in meta.get("tools", [])] == [(0, "#000000", "PLA"), (1, "#FF8800", "PETG")]
       and meta.get("objects") == ["halter-v5.stl", "clip.stl"])
    ok("Drucker: Objekte und ihre Blöcke im Fahrplan", meta.get("format") == pr_gcode.FORMAT
       and meta.get("objs") == [{"id": 15, "name": "halter-v5.stl"}, {"id": 27, "name": "clip.stl"}]
       and [len(meta["spans"].get(k, [])) for k in ("15", "27")] == [3, 3] and meta["spans"]["15"][0][1] <= meta["spans"]["27"][0][0])
    r = c.get(f"/drucker/modell/{d['model_key']}.bin")
    blob = _gzip.decompress(r.data) if r.status_code == 200 else b""
    ok("Drucker: Bahnen als gzip-Binärdatei", r.headers.get("Content-Encoding") == "gzip" and blob[:4] == b"PRV3"
       and struct.unpack("<III", blob[4:16]) == (meta.get("layers"), meta.get("polys"), meta.get("points")))
    mj = c.get(f"/drucker/modell/{d['model_key']}.json").json
    ok("Drucker: Blöcke je Objekt bleiben auf dem Server", "spans" not in mj and mj["objs"] == meta["objs"])
    ft = struct.unpack(f"<{meta.get('points', 0)}f", blob[-4 * meta.get("points", 0):]) if blob else ()
    ok("Drucker: Fahrplan je Punkt, aufsteigend, mit M73-Marken", meta.get("timed") and len(ft) == meta.get("points")
       and all(a <= b for a, b in zip(ft, ft[1:])) and ft[0] > 0 and [m[0] for m in meta["sync"]["l"]] == [5, 6]
       and meta["sync"]["p"][0][0] == 20 and dict(meta["sync"]["r"])[66] == dict(meta["sync"]["p"])[20] and meta["total"] >= ft[-1])
    page = c.get("/drucker/").get_data(as_text=True)
    ok("Drucker: 3D-Ansicht bereit", f'data-key="{d["model_key"]}"' in page and 'data-state="ready"' in page and "drucker-3d.js" in page)
    lv = c.get("/drucker/live.json").json
    ok("Drucker live: ohne last_changed keine Schätzung", lv["key"] == d["model_key"] and lv["ok"] is False)
    for sfx, val, ago in (("aktuelle_schicht", "5", 9), ("druckfortschritt", "20", 4), ("verbleibende_zeit", "1.1", 4)):
        http("POST", M + f"/ha/api/states/sensor.{PR_}_{sfx}", headers=HA_H, body={"state": val, "ago": ago, "touch": True})
    cache.clear("drucker:")
    lv = c.get("/drucker/live.json")
    sync_ = meta["sync"]
    g20 = dict(sync_["p"])[20]
    hi_ = min(dict(sync_["p"])[21], dict(sync_["l"])[6])
    ok("Drucker live: Düse von der jüngsten Marke weitergerechnet", lv.status_code == 200 and lv.headers["Cache-Control"] == "no-store"
       and lv.json["ok"] and lv.json["k"] == 1.0 and g20 < lv.json["g"] <= hi_ + 1.5 and lv.json["hi"] == round(hi_ + 1.5, 3))
    ok("Drucker live: Familie kommt nicht hinein", f.get("/drucker/live.json").status_code == 302)
    with storage.locked("drucker") as s_:                 # Zuordnung aus einer älteren Version (ohne „Übersprungene Objekte“)
        s_["found"]["entities"].pop("skipped", None)
        s_["found"].pop("keys", None)
    cache.clear("drucker:")
    pr_tool.collect()
    ok("Drucker: neue Version sucht die Geräte gleich neu", pr_tool.settings()["found"]["entities"].get("skipped")
       == f"sensor.{PR_}_ubersprungene_objekte")
    # Am Drucker wird „clip“ übersprungen (vor 2 s): ab da fehlt es in der 3D-Ansicht, die Düse lässt seine Blöcke aus
    http("POST", M + f"/ha/api/states/sensor.{PR_}_ubersprungene_objekte", headers=HA_H,
         body={"state": "1", "ago": 2, "attributes": {"objects": [27]}})
    cache.clear("drucker:")
    page = c.get("/drucker/").get_data(as_text=True)
    sk = (pr_tool.settings().get("skip") or {})
    g27 = sk.get("from", {}).get("27", -1)
    ok("Drucker: übersprungenes Objekt mit Zeitpunkt gemerkt und genannt", sk.get("key") == d["model_key"]
       and abs(g27 - (g20 + 2)) < 1.5 and "Übersprungen" in page and "clip <span" in page and "(1 von 2)" in page
       and f'data-skip="{{&#34;27&#34;: {g27}}}"' in page)
    lv = c.get("/drucker/live.json").json
    gaps_ = pr_tool.skip_gaps(meta, {"27": g27})
    ahead = [list(x) for x in gaps_ if x[1] > lv.get("g", 0) - 1 and x[0] < lv.get("hi", 0) + 60]
    ok("Drucker live: ausgelassene Stücke für die Düse (ab ihrer Position) und schon herausgerechnet", lv["ok"] and ahead
       and lv["skip"] == ahead and not any(a < lv["g"] < b for a, b in gaps_) and gaps_[0][0] >= g27
       and lv["g"] > pr_tool.estimate(meta, pr_tool.collect()["marks"], {}, time.time())["g"])
    with storage.locked("drucker") as s_:                 # Modell im alten Format (ohne Objekte): wird neu geholt
        old_ = pr_tool._model_files(d["model_key"])[0]
        om = json.loads(old_.read_text())
        om.pop("format"), om.pop("objs"), om.update(made=1)
        old_.write_text(json.dumps(om))
    ok("Drucker: altes Format bleibt sichtbar, bis das neue da ist", pr_tool.model_state(d) == {"state": "ready", "key": d["model_key"], "ver": 1})
    pr_tool.ensure_model(d, background=False)
    nm = pr_tool.model_meta(d["model_key"]) or {}
    ok("Drucker: Modell im alten Format wird neu geholt", nm.get("format") == pr_gcode.FORMAT and nm.get("objs") and nm.get("made", 1) > 1
       and pr_tool.model_state(d)["ver"] == int(nm["made"]))
    # Übersprungen, als das Dashboard nicht lief (vor 10 Minuten): Stand von damals aus dem Verlauf von Home Assistant
    with storage.locked("drucker") as s_:
        s_["skip"] = {}
    now_ = time.time()
    http("POST", M + "/ha/api/__tonies", headers=HA_H, body={"history": {
        f"sensor.{PR_}_aktuelle_schicht": [[now_ - 900, "4"], [now_ - 603, "5"], [now_ - 590, "6"]]}})
    http("POST", M + f"/ha/api/states/sensor.{PR_}_ubersprungene_objekte", headers=HA_H, body={"state": "1", "ago": 600})
    cache.clear("drucker:")
    c.get("/drucker/")
    late = (pr_tool.settings().get("skip") or {}).get("from", {}).get("27", -1)
    ok("Drucker: später bemerktes Überspringen – Zeitpunkt aus dem Verlauf", abs(late - (dict(sync_["l"])[5] + 3)) < 1.5)
    http("POST", M + "/ha/api/__tonies", headers=HA_H, body={"history": {}})
    http("POST", M + f"/ha/api/states/sensor.{PR_}_ubersprungene_objekte", headers=HA_H, body={"state": "0", "attributes": {"objects": []}})
    cache.clear("drucker:")
    T0 = 1_000_000.0
    sm = {"sync": {"l": [[1, 10.0], [2, 30.0], [3, 50.0]], "p": [[10, 12.0], [11, 25.0]], "r": [[5, 11.0], [4, 40.0]]}, "total": 100.0}
    e1 = pr_tool.estimate(sm, {"l": (1, T0), "p": (10, T0 + 2), "r": (5, T0)}, {}, T0 + 7)
    e2 = pr_tool.estimate(sm, {"l": (1, T0), "p": (10, T0 + 2)}, {}, T0 + 60)
    e3 = pr_tool.estimate(sm, {"l": (1, T0), "p": (10, T0 + 2)}, {}, T0 + 60, paused_at=T0 + 4)
    e4 = pr_tool.estimate(sm, {"l": (3, T0 + 80)}, {("l", 1): T0, ("l", 2): T0 + 40, ("l", 3): T0 + 80}, T0 + 84)
    e5 = pr_tool.estimate(sm, {"l": (1, T0), "r": (4, T0 + 5)}, {}, T0 + 6, speed="sport")
    ok("Schätzung: jüngste Marke, Tempo 1, Obergrenze nächste Marke", e1 == {"g": 17.0, "k": 1.0, "hi": 26.5}
       and e2["g"] == 26.5 and e3 == {"g": 14.0, "k": 0.0, "hi": 26.5})
    ok("Schätzung: Tempo aus den Abständen der Marken", e4["k"] == 0.5 and e4["g"] == 52.0 and e4["hi"] == 100.75)
    ok("Schätzung: Restminuten nur bei Standard-Tempo, fremde Werte zählen nicht", e5["g"] == 16.9 and e5["k"] == 1.15
       and pr_tool.estimate(sm, {"l": (9, T0)}, {}, T0) is None)
    w_ = pr_tool.Warp([(10.0, 20.0), (30.0, 35.0)])
    ok("Schätzung: übersprungene Stücke kosten keine Zeit", [w_.eff(x) for x in (5, 15, 25, 40)] == [5, 10, 15, 25]
       and [w_.raw(x) for x in (5, 10, 15, 25)] == [5, 20, 25, 40]
       and pr_tool.skip_gaps({"spans": {"15": [[0, 5], [10, 20]], "27": [[20, 25], [40, 50]]}}, {"15": 12, "27": 0}) == [(12, 25), (40, 50)]
       and pr_tool.estimate(sm, {"l": (1, T0)}, {}, T0 + 5, warp=pr_tool.Warp([(12.0, 20.0)]))["g"] == 23.0
       and pr_tool.estimate(sm, {"l": (1, T0)}, {}, T0 + 5)["g"] == 15.0)
    log = http("GET", M + "/__ftp")[1]["log"]
    ok("Drucker: am Drucker nur gelesen", any(x.startswith(f"RETR /cache/{TASK}.3mf") for x in log)
       and not any(x.split()[0] in ("STOR", "APPE", "DELE", "RNFR", "RNTO", "MKD", "RMD", "SITE") for x in log))
    ok("Drucker: nur gültige Modell-Schlüssel", c.get("/drucker/modell/abc.bin").status_code == 404
       and c.get("/drucker/modell/0123456789abcdef.json").status_code == 404)

    http("POST", M + "/__ftp", body={"files": {f"/cache/{TASK}.3mf": None}, "clear_log": True})
    for fp in pr_tool.model_dir().glob(d["model_key"] + ".*"):
        fp.unlink()
    with storage.locked("drucker") as s_:
        s_["model"] = {}
    pr_tool.ensure_model(d, background=False)
    st = pr_tool.model_state(d)
    pg = c.get("/drucker/").get_data(as_text=True)
    ok("Drucker: fehlende Druckdatei – Fehler mit Knopf", st["state"] == "error" and "nicht auf der SD-Karte" in st["message"]
       and "Erneut versuchen" in pg)
    tries_ = lambda: sum(x.startswith("NLST") for x in http("GET", M + "/__ftp")[1]["log"])     # noqa: E731
    before = tries_()
    pr_tool.ensure_model(d, background=False)
    ok("Drucker: kein neuer Versuch gleich hinterher", tries_() == before)
    http("POST", M + "/__ftp", body={"files": {f"/cache/{TASK}.3mf": TMF}})
    c.post("/drucker/modell/neu", data={"_csrf": at})
    for _ in range(50):
        if pr_tool.model_meta(d["model_key"]):
            break
        time.sleep(0.1)
    ok("Drucker: „Erneut versuchen“ holt die Datei", bool(pr_tool.model_meta(d["model_key"])))
    http("POST", M + "/__ftp", body={"files": {f"/cache/{TASK}.3mf": None, "/cache/halter-v5-sunlu-supertack-druck.3mf": TMF}})
    for fp in pr_tool.model_dir().glob(d["model_key"] + ".*"):
        fp.unlink()
    with storage.locked("drucker") as s_:
        s_["model"] = {}
    pr_tool.ensure_model(d, background=False)
    ok("Drucker: Druckdatei unter kürzerem Namen gefunden", bool(pr_tool.model_meta(d["model_key"])))
    # Home Assistant startet neu: die Geräte des Druckers fehlen kurz (am 11.12. gab das KeyError „ams“ und HTTP 500)
    http("POST", M + "/ha/api/__hide", headers=HA_H, body={"part": PR_})
    cache.clear("drucker:")
    lost = pr_tool.collect()
    pg = c.get("/drucker/")
    crashed = False
    try:
        pr_tool.check_job()
    except Exception:
        crashed = True
    ok("Drucker: fehlen die Geräte in Home Assistant, Hinweis statt Absturz", lost == {"found": False, "now": lost["now"]}
       and pg.status_code == 200 and not crashed and c.get("/drucker/live.json").status_code == 200)
    http("POST", M + "/ha/api/__hide", headers=HA_H, body={"part": ""})
    cache.clear("drucker:")
    ok("Drucker: gleich danach wird nicht bei jedem Aufruf neu gesucht", pr_tool.collect()["found"] is False)
    with storage.locked("drucker") as s_:
        s_["found"]["found"] -= pr_tool.RETRY_LOST + 1       # eine halbe Minute später
    cache.clear("drucker:")
    back = pr_tool.collect()
    ok("Drucker: nach einem Neustart von Home Assistant nach 30 s wieder da (nicht erst nach 5 Minuten)",
       back["found"] and back["ams"] and "Schicht 5 von 139" in c.get("/drucker/").get_data(as_text=True))

    from app.tools.security import check_npm
    npm_c.create_proxy_host(["radarr.example.de"], "127.0.0.1", 8765, "http", True)
    found, fine = [], []
    check_npm(found, fine)
    ok("Sicherheit: Medien-App ohne Zugriffsliste ist offene Admin-Oberfläche",
       any("radarr.example.de" in x["title"] and x["key"].startswith("admin:") for x in found))

    # --- Bausteine ---
    def fails(url):
        try:
            http("GET", url, timeout=2)
        except IntegrationError:
            return True
        return False
    ok("HTTP-Helfer: nur http/https", fails("file:///etc/passwd") and fails("caldav.icloud.com"))
    calls = []

    def boom():
        calls.append(1)
        raise IntegrationError("kaputt")
    for _ in range(3):
        try:
            cache.cached("smoke:x", 10, boom)
        except IntegrationError:
            pass
    ok("Cache: fehlgeschlagene Abfrage wird nicht bei jedem Aufruf wiederholt", len(calls) == 1)

    def slow(n=[0]):
        n[0] += 1
        time.sleep(0.3)
        return n[0]
    got = []
    ts_ = [threading.Thread(target=lambda: got.append(cache.cached("smoke:slow", 10, slow))) for _ in range(8)]
    [t_.start() for t_ in ts_]
    [t_.join() for t_ in ts_]
    ok("Cache: acht gleichzeitige Aufrufer – eine Abfrage, alle bekommen das Ergebnis", got == [1] * 8)
    n_long = []
    cache.cached("smoke:long", 0.2, lambda: (time.sleep(0.4), n_long.append(1))[1])
    cache.cached("smoke:long", 0.2, lambda: n_long.append(1))
    ok("Cache: Wert gilt ab Ankunft, auch wenn die Abfrage länger dauerte als er gilt", len(n_long) == 1)
    cache.cached("smoke:old", 0.05, lambda: "alt")
    time.sleep(0.1)
    gate, seen_ = threading.Event(), []
    lead = threading.Thread(target=lambda: seen_.append(cache.cached("smoke:old", 10, lambda: (gate.wait(5), "neu")[1])))
    lead.start()
    time.sleep(0.1)
    t0_ = time.time()
    while_fetching = cache.cached("smoke:old", 10, lambda: "doppelt")
    quick = time.time() - t0_ < 0.2
    gate.set(); lead.join()
    ok("Cache: läuft schon eine Abfrage, gibt es sofort den alten Wert statt einer zweiten",
       while_fetching == "alt" and quick and seen_ == ["neu"] and cache.cached("smoke:old", 10, lambda: "x") == "neu")
    gate = threading.Event()
    lead = threading.Thread(target=lambda: seen_.append(cache.cached("smoke:drop", 10, lambda: (gate.wait(5), "alter Stand")[1])))
    lead.start()
    time.sleep(0.1)
    cache.clear("smoke:drop")
    gate.set(); lead.join()
    ok("Cache: clear() während einer Abfrage – deren Ergebnis wird nicht gemerkt",
       seen_[-1] == "alter Stand" and cache.cached("smoke:drop", 10, lambda: "frisch") == "frisch")

    from app.integrations.homeassistant_api import HomeAssistant
    hung, asked = HomeAssistant("http://127.0.0.1:9", "x"), []

    def no_answer(eid):
        asked.append(eid)
        time.sleep(0.2)
        raise IntegrationError("antwortet nicht")
    hung.state = no_answer
    t0_ = time.time()
    try:
        hung.states_of([f"sensor.s{i}" for i in range(40)], budget=0.3)
        gave_up = False
    except IntegrationError:
        gave_up = True
    ok("Home Assistant hängt: Abbruch nach der Frist statt 40 Geräte einzeln abzuwarten", gave_up and time.time() - t0_ < 1.5 and len(asked) <= 12)
    flaky, n_try = HomeAssistant("http://127.0.0.1:9", "x"), {}

    def once_broken(eid):
        n_try[eid] = n_try.get(eid, 0) + 1
        if eid == "sensor.s1" and n_try[eid] == 1:
            raise IntegrationError("abgebrochen")
        return {"entity_id": eid, "state": "1"}
    flaky.state = once_broken
    ok("Home Assistant: einzelner Abbruch wird einmal wiederholt", set(flaky.states_of(["sensor.s0", "sensor.s1", "sensor.s2"])) ==
       {"sensor.s0", "sensor.s1", "sensor.s2"} and n_try == {"sensor.s0": 1, "sensor.s1": 2, "sensor.s2": 1})

    from app.integrations import notify as notify_
    integrations.save_section("notify", {"ntfy_url": "http://127.0.0.1:8765/ntfy", "ntfy_topic": "smoke", "ntfy_token": "",
                                         "webhook_url": "http://127.0.0.1:8765/fail"})
    part, strict_ = notify_.send("Test", "ein Kanal weg"), notify_.send("Test", "ein Kanal weg", strict=True)
    integrations.save_section("notify", {"ntfy_url": "http://127.0.0.1:8765/fail", "webhook_url": "http://127.0.0.1:8765/fail"})
    none_ = notify_.send("Test", "beide weg")
    integrations.save_section("notify", {"ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "webhook_url": ""})
    ok("Benachrichtigung: ein Kanal reicht als zugestellt (sonst käme sie bei jedem Lauf wieder), der Test zeigt jeden Fehler",
       part == [] and len(strict_) == 1 and "Webhook" in strict_[0] and len(none_) == 2)

    from app.tools.einkauf import merge as merge_
    ok("Einkauf: Komma trennt Einträge, aber nicht „1,5 kg“", merge_.split_parts("1,5 kg Mehl, Butter,2 Eier") == ["1,5 kg Mehl", "Butter", "2 Eier"]
       and merge_.split_input("1,5 kg Mehl") == ("Mehl", "1,5 kg") and merge_.split_parts(" , ") == [])
    r = f.post("/family/tasks", data={"act": "add", "text": "2,5 km laufen, Müll"}, headers=J)
    texts_ = [x["text"] for x in r.json]
    ok("Aufgaben: „2,5 km“ bleibt ein Eintrag", "2,5 km laufen" in texts_ and "Müll" in texts_ and "5 km laufen" not in texts_)

    ok("Größenlimit: mehr als 8 MB nimmt das Dashboard nicht an",
       c.post("/family/drawings", data=b"x" * (9 << 20), content_type="application/json", headers={"X-CSRF-Token": at}).status_code == 413)
    ok("Größenlimit: am Einkaufs-Port schon ab 256 KB",
       sh.post("/einkauf/action", data=b"x" * 300_000, content_type="application/json", environ_base=E).status_code == 413
       and c.post("/einkauf/action", data=b"x" * 300_000, content_type="application/json", headers={"X-CSRF-Token": at}).status_code == 400)
    import run as run_
    srv_ = run_.servers(app, "127.0.0.1", 0, 0, None)
    ok("Größenlimit: waitress puffert höchstens 16 MB", srv_[0].adj.max_request_body_size == 16 * 1024 * 1024)
    srv_[0].close()
    from app.tools.reminders import next_occurrence
    ok("Erinnerung: Monatsletzter driftet nicht", next_occurrence({"date": "2026-01-31", "repeat": "1"}, date(2026, 11, 1)) == date(2026, 11, 30))
    ok("Erinnerung: kaputte Wiederholung stürzt nicht ab", next_occurrence({"date": "2026-01-31", "repeat": "abc"}, date(2026, 11, 1)) == date(2026, 1, 31))

    # --- Erinnerungen: verpasster Tag wird nachgeholt ---
    from datetime import datetime as dt_
    from app.tools import reminders as rem
    sent_, real_send, real_auto = [], notify_.send, rem.auto_items
    integrations.save_section("notify", {"ntfy_topic": "smoke-rem"})
    notify_.send = lambda title, msg, **kw: sent_.append(msg) or []
    rem.auto_items = lambda: []
    at9 = lambda y, m, d, h=9: dt_(y, m, d, h, 0)                                              # noqa: E731
    storage.save("reminders", {**rem.DEFAULTS, "notified": {}, "deadlines": [
        {"id": "tuev", "title": "TÜV", "date": "2027-03-22", "category": "auto", "repeat": "", "remind_days": 30},
        {"id": "abo", "title": "Abo", "date": "2027-01-08", "category": "vertrag", "repeat": "1", "remind_days": 3}],
        "birthdays": [{"id": "b1", "name": "Oma", "day": 14, "month": 3, "year": 1950, "remind_days": 7}]})
    rem.job(at9(2027, 3, 10, 6))
    ok("Erinnerung: nachts keine Nachricht", sent_ == [])
    rem.job(at9(2027, 3, 10))
    ok("Erinnerung: Vorlauf-Tag verpasst (oder Eintrag kam später dazu) → wird nachgeholt, nicht erst am Vortag",
       len(sent_) == 1 and "TÜV: in 12 Tagen (22.03.2027)" in sent_[0] and "Oma (77) hat in 4 Tagen Geburtstag" in sent_[0])
    ok("Erinnerung: wiederholte Frist, deren Tag verpasst wurde, wird nachgemeldet",
       "Abo: war vor 2 Tagen fällig (08.03.2027)" in sent_[0] and sent_[0].count("\n") == 2)
    rem.job(at9(2027, 3, 10, 10))
    rem.job(at9(2027, 3, 11))
    ok("Erinnerung: je Schwelle nur einmal (Schlüssel wie bisher)", len(sent_) == 1
       and "deadline:tuev:2027-03-22:30" in rem.state()["notified"] and "birthday:b1:2027-03-14:7" in rem.state()["notified"])
    notify_.send = lambda title, msg, **kw: ["ntfy: weg"]
    rem.job(at9(2027, 3, 13))
    notify_.send = lambda title, msg, **kw: sent_.append(msg) or []
    rem.job(at9(2027, 3, 13, 10))
    ok("Erinnerung: ging die Nachricht nicht raus, kommt sie in der nächsten Stunde", len(sent_) == 2 and sent_[1] == "🎂 Oma (77) hat morgen Geburtstag")

    def send_while_editing(title, msg, **kw):
        with storage.locked("reminders") as s_:                # jemand speichert, während die Nachricht unterwegs ist
            s_["deadlines"].append({"id": "neu", "title": "Neu", "date": "2029-01-01", "category": "sonstiges", "repeat": "", "remind_days": 30})
        sent_.append(msg)
        return []
    notify_.send = send_while_editing
    rem.job(at9(2027, 3, 23))                                    # „morgen“ und „heute“ für den TÜV sind ausgefallen
    ok("Erinnerung: Tag selbst verpasst → eine Nachricht „war gestern fällig“", len(sent_) == 3 and sent_[2] == "🚗 TÜV: war gestern fällig (22.03.2027)")
    ok("Erinnerung: was während des Versands gespeichert wurde, bleibt erhalten",
       any(x["id"] == "neu" for x in rem.state()["deadlines"]) and "deadline:tuev:2027-03-22:0" in rem.state()["notified"])
    rem.job(at9(2027, 4, 2))
    ok("Erinnerung: lange Verstrichenes wird nicht mehr gemeldet", len(sent_) == 3)
    notify_.send, rem.auto_items = real_send, real_auto
    storage.save("reminders", dict(rem.DEFAULTS))
    integrations.save_section("notify", {"ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "webhook_url": ""})

    # --- DynDNS: die alte Update-URL lebt, bis der Router die neue hat ---
    import types
    from app.integrations import fritzbox_api as fb_mod
    from app.tools import dyndns as dd
    real_time = fb_mod.time
    fb_mod.time = types.SimpleNamespace(sleep=lambda _s: None)       # der Mock braucht keine Wartezeit
    bulks_ = lambda: set(http("GET", M + "/__bulks")[1]["bulks"])                               # noqa: E731
    router_ = lambda: integrations.fritzbox().ddns_info()["NewUpdateURL"]                       # noqa: E731
    FB = {"host": "127.0.0.1", "user": "fritz_dyndns", "password": "test1234"}
    integrations.save_section("fritzbox", FB)
    storage.save("dyndns", {**dd.DEFAULTS, "domains": ["dyn1.example.de"]})
    c.post("/dyndns/apply", data={"_csrf": at})
    b1, url1 = dd.state()["bulk_id"], dd.state()["update_url"]
    ok("DynDNS: anwenden trägt die neue URL in der FRITZ!Box ein", b1 in bulks_() and router_() == url1 and not dd.state().get("old_bulks"))
    integrations.save_section("fritzbox", {**FB, "password": "falsch"})
    c.post("/dyndns/apply", data={"_csrf": at})
    b2 = dd.state()["bulk_id"]
    integrations.save_section("fritzbox", FB)
    ok("DynDNS: nimmt die FRITZ!Box die neue URL nicht an, bleibt die alte bei IONOS gültig",
       b2 != b1 and {b1, b2} <= bulks_() and dd.state()["old_bulks"] == [b1] and router_() == url1 and dd.state()["fritz_last_error"])
    c.post("/dyndns/fritzbox/push", data={"_csrf": at})
    ok("DynDNS: sobald der Router die neue URL hat, wird die alte gelöscht",
       b1 not in bulks_() and b2 in bulks_() and dd.state()["old_bulks"] == [] and router_() == dd.state()["update_url"])
    integrations.save_section("fritzbox", {"host": "", "user": "", "password": ""})
    c.post("/dyndns/apply", data={"_csrf": at})
    b3 = dd.state()["bulk_id"]
    kept_ = {b2, b3} <= bulks_() and dd.state()["old_bulks"] == [b2]
    c.post("/dyndns/apply", data={"_csrf": at})
    b4 = dd.state()["bulk_id"]
    ok("DynDNS ohne FRITZ!Box-Zugang: die eben abgelöste URL gilt weiter, ältere werden gelöscht",
       kept_ and b2 not in bulks_() and {b3, b4} <= bulks_() and dd.state()["old_bulks"] == [b3])
    integrations.save_section("fritzbox", FB)
    fb_mod.time = real_time

    # --- Drucker: Home Assistant kurz weg ---
    import logging

    class _Catch(logging.Handler):
        def __init__(self):
            super().__init__()
            self.seen = []

        def emit(self, record):
            self.seen.append((record.levelname, record.getMessage()))
    catch = _Catch()
    logging.getLogger("drucker").addHandler(catch)
    logging.getLogger("drucker").setLevel(logging.INFO)
    integrations.save_section("homeassistant", {"url": "http://127.0.0.1:9", "token": "x"})
    cache.clear("drucker:")
    raised = False
    try:
        pr_tool.check_job()
        pr_tool.check_job()
    except Exception:
        raised = True
    integrations.save_section("homeassistant", {"url": "http://127.0.0.1:8765/ha", "token": "ha-token"})
    cache.clear("drucker:")
    pr_tool.check_job()
    logging.getLogger("drucker").removeHandler(catch)
    ok("Drucker: Home Assistant weg → ein Hinweis im Protokoll statt Absturzbericht jede Minute, danach geht es weiter",
       not raised and [lv for lv, m_ in catch.seen if "antwortet nicht" in m_] == ["WARNING"]
       and any("antwortet wieder" in m_ for _, m_ in catch.seen) and pr_tool._ha_down is False)
    # --- Tonies: Bestand aus Home Assistant, Katalog, Beschreibung, von Hand, Teilen über eigenen Port ---
    from app.integrations import tonie_api
    from app.tools import tonies
    tonies.BACKGROUND = False                       # Beschreibungen holt der Test selbst (describe_pending)
    TN = M + "/tonies/__state"

    def tn_state():
        return http("GET", TN)[1]

    def tn_ha(**body):
        return http("POST", M + "/ha/api/__tonies", headers=HA_H, body=body)[1]["rows"]
    A1, B2, C3, D4 = ("ha:" + x * 16 for x in ("a1", "b2", "c3", "d4"))
    ok("Tonies: Bilder nur über https und nur von tonies", tonie_api.image_url("https://cdn.tonies.de/a/b.png") == "https://cdn.tonies.de/a/b.png"
       and not any(tonie_api.image_url(u) for u in ("http://cdn.tonies.de/a.png", "https://boese.example/a.png", "https://cdn.tonies.de.boese.example/a.png",
                                                    'https://cdn.tonies.de/a.png"onerror="x', "javascript:alert(1)", None)))
    ok("Tonies: Suche ohne Umlaute und Satzzeichen", tonie_api.norm("Benjamin Blümchen!") == tonie_api.norm("benjamin  bluemchen") == "benjamin blumchen")
    ok("Tonies: Laufzeit in Minuten (reine Hörinhalte stehen in Sekunden)", (tonie_api.minutes(44), tonie_api.minutes(2700), tonie_api.minutes("x")) == (44, 45, 0))
    ex = tonie_api.excerpt("<p>Erster Satz. " + "Noch ein Satz, der länger ist. " * 20 + "</p>")
    ok("Tonies: Beschreibung wird zum kurzen Anriss, am Satzende", len(ex) <= 280 and ex.endswith(".") and "<" not in ex
       and tonie_api.excerpt("Tom &amp; Jerry") == "Tom & Jerry"
       and tonie_api.excerpt("<b>Neu aufgelegt</b>\n<p></p>\n<p>Zum Jubiläum!</p><p>Mit <b>allen</b> Liedern.</p>") == "Neu aufgelegt. Zum Jubiläum! Mit allen Liedern.")
    tn_rules = {r.endpoint for r in app.url_map.iter_rules() if r.endpoint.startswith("tonies.")}
    ok("Tonies: Familie darf alles außer Einrichten", tn_rules - auth.FAMILY_ENDPOINTS == {"tonies.settings", "tonies.save_settings"}
       and "tonies.ranking" in tn_rules and "tonies.ranking" not in auth.TONIE_ENDPOINTS)

    # erster Aufruf gleicht von selbst ab
    cat0, ha0 = tn_state()["catalog"], tn_state()["calls"]
    page = f.get("/tonies/").get_data(as_text=True)
    figs = tonies.state()["figures"]
    ok("Tonies: erster Aufruf holt Katalog und Bestand – nur echte Figuren, keine Box, keine kaputte ID",
       set(figs) == {A1, B2, C3, D4} and tn_state()["catalog"] == cat0 + 1 and tn_state()["calls"] == ha0 + 1 and tonies.state()["sync"]["count"] == 4)
    ok("Tonies: Serie, Titel, Alter, Laufzeit, Titelliste aus dem Katalog", figs[A1]["series"] == "Benjamin Blümchen" and figs[A1]["title"] == "Der Zoo-Kindergarten"
       and (figs[A1]["age"], figs[A1]["minutes"]) == (3, 44) and figs[A1]["tracks"] == ["Titellied", "Der Zoo-Kindergarten – Teil 1", "Der Zoo-Kindergarten – Teil 2", "Schlusslied"])
    ok("Tonies: unsichere Bildadresse aus Home Assistant fällt weg, das Katalogbild springt ein", figs[C3]["image"] == "https://cdn.tonies.de/thumbnails/10000123.png")
    ok("Tonies: was beim ersten Abgleich schon da war, ist nicht „neu“", all(not x.get("added") for x in figs.values()) and "tn-new" not in page)
    ok("Tonies: zweiter Aufruf gleicht nicht noch einmal ab", f.get("/tonies/").status_code == 200 and tn_state()["calls"] == ha0 + 1)
    pages0 = tn_state()["pages"]
    asked = tonies.describe_pending(pause=0)
    figs = tonies.state()["figures"]
    ok("Tonies: Beschreibung je Figur einmal von der Produktseite", asked == 3 and tn_state()["pages"] == pages0 + 3
       and tonies.describe_pending(pause=0) == 0 and tn_state()["pages"] == pages0 + 3)
    ok("Tonies: nur ein Anriss, ohne Auszeichnung", len(figs[A1]["desc"]) <= 280 and figs[A1]["desc"].endswith(("!", "."))
       and figs[B2]["desc"] == "Sanfte Schlaflieder & Melodien. alert(1) Für ruhige Nächte." and figs[C3]["desc"] == "Calm songs for bedtime.")
    page = f.get("/tonies/").get_data(as_text=True)
    tft = re.search(r"const CSRF = \"([^\"]+)\"", page).group(1)
    TJ = {"X-CSRF-Token": tft}
    ok("Tonies: Seite für die Familie – Bild, Serie, Titel, Eckdaten, Beschreibung, Titelliste",
       "3 Figuren · 1 Kreativ-Tonie" in page and 'src="https://cdn.tonies.de/thumbnails/01-0013.png"' in page and "Benjamin Blümchen" in page
       and "ab 3 Jahren · 44 Min · Hörspiel" in page and "57 Min · Musik" in page and "Englisch" in page and "Sanfte Schlaflieder &amp; Melodien" in page
       and "<li>Schlusslied</li>" in page and "Paulas Tonie" in page and "zum Selbstbespielen" in page)
    ok("Tonies: Bilder ohne Herkunftsangabe, Links zu tonies in neuem Fenster", page.count('referrerpolicy="no-referrer"') >= 4
       and 'rel="noopener noreferrer"' in page and 'href="http://127.0.0.1:8765/tonies/web/de-de/tonies/schlummerbande/schlummerente/"' in page)
    ok("Tonies: Familie kann hinzufügen, aber nicht einrichten", 'id="add-open"' in page and "/tonies/settings" not in page
       and f.get("/tonies/settings").status_code == 302 and "/tonies/settings" in c.get("/tonies/").get_data(as_text=True))
    ok("Tonies: Familien-Seite und Admin-Übersicht verlinken sie", 'href="/tonies/"' in f.get("/family/").get_data(as_text=True)
       and 'href="/tonies/"' in c.get("/").get_data(as_text=True))
    pub = f.get("/tonies/liste").get_data(as_text=True)
    ok("Tonies: geteilte Ansicht nur zum Lesen, Kreativ-Tonie ohne den eigenen Namen", "Kreativ-Tonie" in pub and "Paulas Tonie" not in pub
       and "paulas" not in pub.lower() and 'id="add-open"' not in pub and "CSRF" not in pub and "noindex" in pub and "Benjamin Blümchen" in pub)

    # von Hand aus dem Katalog
    r = f.post("/tonies/search", json={"q": "playmos"}, headers=TJ).get_json()
    ok("Tonies: Katalogsuche – neuere zuerst", [h["article"] for h in r["hits"]] == ["01-0102", "01-0101"] and not any(h["have"] for h in r["hits"]))
    r = f.post("/tonies/search", json={"q": "Benjamin Bluemchen"}, headers=TJ).get_json()
    ok("Tonies: Katalogsuche – nur Figuren zum Anfassen, Vorhandenes markiert", [(h["article"], h["have"]) for h in r["hits"]] == [("01-0013", True)])
    r = f.post("/tonies/search", json={"q": "p"}, headers=TJ)
    ok("Tonies: Katalogsuche braucht zwei Buchstaben und das Formular-Token", r.status_code == 400 and "zwei Buchstaben" in r.get_json()["error"]
       and f.post("/tonies/search", json={"q": "playmos"}).status_code == 400)
    ok("Tonies: Artikelnummer findet genau die Figur, Fremdsprache steht dabei",
       [h["article"] for h in f.post("/tonies/search", json={"q": "01-0200"}, headers=TJ).get_json()["hits"]] == ["01-0200"]
       and "Englisch" in f.post("/tonies/search", json={"q": "peppa"}, headers=TJ).get_json()["hits"][0]["meta"])
    r = f.post("/tonies/add", json={"article": "01-0101"}, headers=TJ)
    fig = tonies.state()["figures"].get("m:01-0101", {})
    ok("Tonies: von Hand aufnehmen", r.get_json() == {"ok": True, "key": "m:01-0101"} and fig.get("source") == "manual"
       and fig.get("tracks") == ["Kapitel 1", "Kapitel 2"] and fig.get("added", 0) > 0)
    bad = [f.post("/tonies/add", json={"article": a}, headers=TJ) for a in ("01-0101", "01-0013", "20000001", "99999999", "../x", "")]
    ok("Tonies: doppelt, nur zum Hören, unbekannt, kaputt → 400 mit Grund", [b.status_code for b in bad] == [400] * 6
       and "schon in der Liste" in bad[0].get_json()["error"] and "schon in der Liste" in bad[1].get_json()["error"]
       and "nicht im Katalog" in bad[2].get_json()["error"])
    f.post("/tonies/add", json={"article": "01-0102"}, headers=TJ)
    f.post("/tonies/add", json={"article": "01-0200"}, headers=TJ)
    pages0 = tn_state()["pages"]
    asked = tonies.describe_pending(pause=0)
    figs = tonies.state()["figures"]
    ok("Tonies: Produktseite weg oder keine bekannt → Figur bleibt ohne Text, gefragt wird nicht ständig", asked == 2 and tn_state()["pages"] == pages0 + 2
       and figs["m:01-0101"]["desc"] == "Die Playmos suchen einen Schatz." and "desc" not in figs["m:01-0102"]
       and figs["m:01-0102"]["desc_at"] > time.time() + 86400 and "desc" not in figs["m:01-0200"] and tonies.describe_pending(pause=0) == 0)
    page = f.get("/tonies/").get_data(as_text=True)
    ok("Tonies: Serie steht nicht doppelt im Titel, von Hand lässt sich entfernen",
       '<b class="tn-title">Der Schatz der Teufelsinsel</b>' in page and "Die Playmos - Der Schatz" not in page
       and page.count('class="text-btn tn-remove"') == 3 and "Der Grüffelo" in page)
    main_, _, packed_ = page.partition('<details class="tn-wrapped" id="wrapped">')
    ok("Tonies: noch Verpacktes liegt im Haus eingeklappt für sich – nicht zwischen den anderen, ohne „Neu“",
       "3 Figuren · 1 Kreativ-Tonie · 3 noch verpackt" in page and "Der Grüffelo" not in main_.split('id="list"')[1]
       and "Der Grüffelo" in packed_ and "· 3</span>" in packed_ and " open" not in page.split('id="wrapped"')[0][-40:]
       and "tn-new" not in page and 'id="add-open2"' in page)
    pub = f.get("/tonies/liste").get_data(as_text=True)
    ok("Tonies: in der geteilten Liste steht noch Verpacktes mit dabei, als „noch verpackt“ markiert", "6 Figuren · 1 Kreativ-Tonie" in pub
       and "verpackt." not in pub and pub.count('<span class="tn-wrap">noch verpackt</span>') == 3 and "Der Grüffelo" in pub
       and 'id="wrapped"' not in pub and "tn-remove" not in pub and 'id="add-open2"' not in pub)
    ok("Tonies: entfernen geht nur für von Hand Eingetragenes", f.post("/tonies/remove", json={"key": "m:01-0102"}, headers=TJ).get_json() == {"ok": True}
       and f.post("/tonies/remove", json={"key": A1}, headers=TJ).status_code == 400 and f.post("/tonies/remove", json={"key": "x"}, headers=TJ).status_code == 400
       and "m:01-0102" not in tonies.state()["figures"] and A1 in tonies.state()["figures"])

    # noch verpackt, später ausgepackt und auf der Box: ein Eintrag, der Text bleibt, ab dann „neu“
    F6, G7 = "ha:" + "f6" * 16, "ha:" + "07" * 16
    rows = tn_ha()
    tn_ha(rows=rows + [{"id": "f6" * 16, "model": "Content Tonie", "name": "Die Playmos", "article": "01-0101", "image": "", "lang": "Deutsch"},
                       {"id": "07" * 16, "model": "Content Disc", "name": "Die Maus", "article": "01-0301", "image": "", "lang": "Deutsch"}])
    got = tonies.sync()
    figs = tonies.state()["figures"]
    ok("Tonies: taucht die Figur in Home Assistant auf, ersetzt sie den Eintrag von Hand", got["error"] == "" and got["count"] == 6 and "m:01-0101" not in figs
       and figs[F6]["source"] == "ha" and figs[F6]["desc"] == "Die Playmos suchen einen Schatz." and figs[F6]["added"] >= got["tried"]
       and f.get("/tonies/").get_data(as_text=True).count('<span class="tn-new">Neu</span>') == 2
       and "1 noch verpackt" in f.get("/tonies/").get_data(as_text=True))
    ok("Tonies: später dazugekommene Figur ist „neu“, auch als Disc", figs[G7]["added"] > 0 and figs[G7]["kind"] == "disc" and figs[G7]["series"] == "Die Maus")
    ok("Tonies: nur die neue Figur braucht noch ihren Text", tonies.describe_pending(pause=0) == 1 and tonies.state()["figures"][G7]["desc"] == "Geschichten mit der Maus.")

    # Störungen: Bestand bleibt
    before = tonies.state()
    tn_ha(fail=True)
    got = tonies.sync()
    ok("Tonies: Home Assistant antwortet mit Fehler → Bestand bleibt, Fehler steht da", "HTTP 500" in got["error"] and got["at"] == before["sync"]["at"]
       and tonies.state()["figures"] == before["figures"])
    tn_ha(fail=False, rows=[])
    got = tonies.sync()
    ok("Tonies: Home Assistant meldet plötzlich gar keine Figur (Neustart) → Bestand bleibt", "keine Tonies" in got["error"]
       and tonies.state()["figures"] == before["figures"] and "gone" not in tonies.state()["figures"][A1])
    tn_ha(rows=[x for x in rows if x["id"] != "b2" * 16])
    got = tonies.sync()
    figs = tonies.state()["figures"]
    ok("Tonies: einzelne Figur fehlt → bleibt erst einmal stehen; von Hand Eingetragenes bleibt immer", got["error"] == "" and figs[B2].get("gone", 0) > 0
       and "Schlummerente" in f.get("/tonies/").get_data(as_text=True) and "m:01-0200" in figs)
    with storage.locked("tonies", tonies.DEFAULTS) as ts_:
        ts_["figures"][B2]["gone"] = int(time.time()) - tonies.GONE_KEEP - 60
        ts_["hidden"] = [B2]
    tonies.sync()
    ok("Tonies: nach einer Woche ohne Meldung fällt die Figur weg (auch aus „ausgeblendet“)", B2 not in tonies.state()["figures"] and tonies.state()["hidden"] == [])
    tn_ha(reset=True)
    http("POST", TN, body={"catalog_fail": True})
    got = tonies.sync(catalog=True)
    ok("Tonies: Katalog nicht erreichbar → alter Katalog gilt weiter, Abgleich klappt trotzdem", got["error"] == "" and "503" in got["catalog_error"]
       and tonie_api.lookup("01-0013")["series"] == "Benjamin Blümchen" and B2 in tonies.state()["figures"])
    http("POST", TN, body={"catalog_fail": False})
    ok("Tonies: zurückgekehrte Figur bekommt ihren Text wieder", tonies.describe_pending(pause=0) == 1 and "Sanfte" in tonies.state()["figures"][B2]["desc"])
    http("POST", TN, body={"page_fail": True})
    rows = tn_ha()
    tn_ha(rows=[{**x, "article": "01-0202", "name": "Bibi Blocksberg"} if x["id"] == "a1" * 16 else x for x in rows])
    tonies.sync()
    fig = tonies.state()["figures"][A1]
    asked = tonies.describe_pending(pause=0)
    again = tonies.state()["figures"][A1].get("desc_at", 0) - time.time()
    ok("Tonies: andere Figur hinter derselben Geräte-ID → Angaben neu, alter Text weg", fig["series"] == "Bibi Blocksberg" and fig["title"] == "Hexen gibt es doch"
       and "desc" not in fig and fig["tracks"] == [])
    ok("Tonies: Produktseite gerade gestört → in einer Stunde noch einmal, nicht erst in zwei Wochen", asked == 1 and 3000 < again < 4000)
    http("POST", TN, body={"page_fail": False})
    tn_ha(reset=True)
    tonies.sync()

    # Einrichten (nur Admin): ausblenden, teilen
    sp_ = c.get("/tonies/settings").get_data(as_text=True)
    tat = token(sp_)
    ok("Tonies: Einrichten zeigt Bestand, Port und den Weg zur Subdomain", "Liste teilen" in sp_ and "<code>8082</code>" in sp_ and "Schlummerente" in sp_
       and "von Hand" in sp_ and "Home Assistant" in sp_ and 'class="tn-thumb"' in sp_)
    ok("Tonies: Familie darf nichts einrichten", f.post("/tonies/settings", data={"act": "hide", "key": B2}, headers=TJ).status_code == 302
       and tonies.state()["hidden"] == [])
    c.post("/tonies/settings", data={"_csrf": tat, "act": "hide", "key": B2})
    c.post("/tonies/settings", data={"_csrf": tat, "act": "hide", "key": "ha:gibtesnicht"})
    ok("Tonies: ausgeblendete Figur fehlt in beiden Listen, bleibt beim Einrichten sichtbar", tonies.state()["hidden"] == [B2]
       and "Schlummerente" not in f.get("/tonies/").get_data(as_text=True) and "Schlummerente" not in f.get("/tonies/liste").get_data(as_text=True)
       and "ausgeblendet" in c.get("/tonies/settings").get_data(as_text=True))
    r = c.post("/tonies/settings", data={"_csrf": tat, "act": "sync"}, follow_redirects=True).get_data(as_text=True)
    ok("Tonies: „Jetzt abgleichen“ meldet das Ergebnis, Ausgeblendetes bleibt ausgeblendet", "Abgeglichen: 4 Tonies" in r and tonies.state()["hidden"] == [B2])

    # Tonie-Port: nur die Liste, ohne Anmeldung, nur wenn geteilt
    E3 = {"dashboard.tonies": True}
    tp = app.test_client()
    r = tp.get("/tonies/liste", environ_base=E3)
    ok("Tonie-Port: nicht geteilt → 404 ohne eine einzige Figur", r.status_code == 404 and "nicht freigegeben" in r.get_data(as_text=True)
       and "Benjamin" not in r.get_data(as_text=True) and "tn-card" not in r.get_data(as_text=True))
    c.post("/tonies/settings", data={"_csrf": tat, "share": "1", "title": "Tonies von <b>Paula</b> " + "x" * 80})
    ok("Tonies: Überschrift gekürzt, teilen eingeschaltet", tonies.state()["share"] is True and len(tonies.state()["title"]) == tonies.TITLE_MAX)
    c.post("/tonies/settings", data={"_csrf": tat, "share": "1", "title": "Tonies von <b>Paula</b>"})
    r = tp.get("/tonies/liste", environ_base=E3)
    pub = r.get_data(as_text=True)
    ok("Tonie-Port: geteilt → Liste ohne Anmeldung, ohne Cookie, nicht für Suchmaschinen", r.status_code == 200 and "Set-Cookie" not in r.headers
       and r.headers.get("X-Robots-Tag") == "noindex, nofollow" and r.headers.get("X-Frame-Options") == "DENY"
       and r.headers.get("Referrer-Policy") == "no-referrer" and "Der Zoo-Kindergarten" in pub and "Diese Figuren haben wir schon" in pub)
    ok("Tonie-Port: Überschrift nur als Text, keine Namen, nichts Ausgeblendetes, keine Wege ins Dashboard", "Tonies von &lt;b&gt;Paula&lt;/b&gt;" in pub
       and "<b>Paula</b>" not in pub and "Paulas Tonie" not in pub and "Kreativ-Tonie" in pub and "Schlummerente" not in pub and "CSRF" not in pub
       and 'id="add-open"' not in pub and 'href="/tonies/"' not in pub and "/family/" not in pub and "/login" not in pub and "tn-remove" not in pub)
    ok("Tonie-Port: alles andere gibt 404", all(tp.get(u, environ_base=E3).status_code == 404 for u in
       ("/tonies/", "/tonies/settings", "/login", "/logout", "/family/", "/einkauf/", "/settings/", "/buecher/", "/tonies/search", "/gibtsnicht"))
       and tp.get("/health", environ_base=E3).status_code == 200 and tp.get("/static/family.css", environ_base=E3).status_code == 200
       and tp.get("/", environ_base=E3).headers["Location"].endswith("/tonies/liste"))
    ok("Tonie-Port: nichts lässt sich ändern", all(tp.post(u, json={"article": "01-0300", "key": A1, "q": "maus"}, environ_base=E3).status_code == 404
                                                    for u in ("/tonies/add", "/tonies/remove", "/tonies/search", "/tonies/settings", "/tonies/liste", "/login"))
       and "m:01-0300" not in tonies.state()["figures"])
    r = c.get("/tonies/liste", environ_base=E3)
    ok("Tonie-Port: auch mit Admin-Cookie nur die geteilte Liste – und die Admin-Sitzung bleibt heil", "Paulas Tonie" not in r.get_data(as_text=True)
       and "Set-Cookie" not in r.headers and c.get("/tonies/settings", environ_base=E3).status_code == 404
       and c.post("/tonies/settings", data={"_csrf": tat, "act": "show", "key": B2}, environ_base=E3).status_code == 404
       and tonies.state()["hidden"] == [B2] and c.get("/tonies/settings").status_code == 200)
    ok("Tonies: Übersicht nennt Anzahl und dass geteilt wird", tonies.summary() == "4 Figuren · 1 Kreativ-Tonie · 1 noch verpackt · Liste geteilt")

    # --- Tonies: Hitliste – gezählt aus dem Verlauf von Home Assistant ---
    from app.tools.tonies import gehoert
    BOX, BOX2 = "e5" * 16, "f7" * 16
    FIG, PLAY = "sensor.kinderzimmer_aktuelle_figur_id", "media_player.kinderzimmer"

    def tn_hist(fig, play, **more):
        return http("POST", M + "/ha/api/__tonies", headers=HA_H, body={"history": {FIG: fig, PLAY: play}, **more})[1]

    def heard():
        return gehoert.totals(gehoert.state())
    ok("Hitliste: Hörzeit und „zuletzt“ in Worten", [gehoert.duration(x) for x in (30, 59, 3600, 5 * 3600 + 20 * 60, 10 * 3600 + 1800)]
       == ["unter 1 Min", "1 Min", "1 Std", "5 Std 20 Min", "10 Std"])
    noon = time.mktime((2026, 6, 15, 12, 0, 0, 0, 0, -1))
    ok("Hitliste: heute, gestern, vor ein paar Tagen, sonst das Datum", [gehoert.when(noon - d * 86400, noon) for d in (0, 1, 5, 20, 300)]
       == ["heute", "gestern", "vor 5 Tagen", "am 26.5.", "am 19.8.2025"] and gehoert.when(0, noon) == "")
    ok("Hitliste: Boxen heißen kurz – der gemeinsame Anfang fällt weg", gehoert.box_labels({"boxes": {
        "a": {"name": "Antons rote Toniebox"}, "b": {"name": "Antons meeresgrüne Toniebox"}}}) == {"a": "Rote Box", "b": "Meeresgrüne Box"}
       and gehoert.box_labels({"boxes": {"a": {"name": "Antons rote Toniebox"}}}) == {"a": "Antons rote Box"}
       and gehoert.box_labels({"boxes": {"a": {"name": "Toniebox"}, "b": {"name": "Toniebox"}}}) == {"a": "Box", "b": "Box"})
    ok("Hitliste: läuft als Job alle fünf Minuten", [(j[0], j[1]) for j in tonies.TOOL.jobs] == [("abgleich", tonies.SYNC_EVERY), ("gehoert", 300)])
    storage.save(gehoert.STORE, {})             # „Jetzt abgleichen“ oben hat schon einmal (leer) eingelesen
    now = int(time.time())
    t0 = now - 7200
    # A1 läuft, wird kurz abgehoben und läuft weiter (ein Mal); B2 steht nur 30 Sekunden drauf (zählt nicht); A1 läuft später
    # noch einmal (zweites Mal); eine fremde Figur ist zu Besuch; C3 läuft gerade noch
    fig = [[t0 - 100, "unknown"], [t0, "AAAA000000000001"], [t0 + 200, "unknown"], [t0 + 230, "aaaa000000000001"], [t0 + 500, "unknown"],
           [t0 + 600, "BBBB000000000002"], [t0 + 630, "unknown"], [t0 + 2000, "AAAA000000000001"], [t0 + 2400, "unavailable"],
           [t0 + 3000, "FFFF000000000009"], [t0 + 3300, "unknown"], [t0 + 6880, "CCCC000000000003"]]
    play = [[t0 - 100, "off"], [t0 + 10, "playing"], [t0 + 200, "idle"], [t0 + 230, "playing"], [t0 + 400, "paused"], [t0 + 500, "idle"],
            [t0 + 600, "playing"], [t0 + 630, "idle"], [t0 + 2000, "playing"], [t0 + 2400, "off"], [t0 + 3000, "playing"], [t0 + 3300, "off"],
            [t0 + 6880, "playing"]]
    st0 = tn_hist(fig, play)
    got = integrations.homeassistant().history([FIG, "böse id", PLAY], t0, now)
    ok("Home Assistant: Verlauf je Gerät in zeitlicher Folge, der Zustand zu Beginn vorweg", set(got) == {FIG, PLAY}
       and [v for _, v in got[FIG]][:3] == ["unknown", "AAAA000000000001", "unknown"] and got[FIG][0][0] == t0
       and all(t0 <= t <= now for t, _ in got[FIG] + got[PLAY]) and integrations.homeassistant().history([], t0, now) == {})
    r1 = gehoert.read(now)
    hs = gehoert.state()
    ok("Hitliste: erster Lauf holt den ganzen Verlauf – Boxen und Kennungen aus Home Assistant", r1 == {"error": "", "new": 2}
       and set(hs["boxes"]) == {BOX} and hs["boxes"][BOX]["figure"][0] == FIG and hs["boxes"][BOX]["player"] == PLAY
       and hs["tids"] == {"AAAA000000000001": A1, "BBBB000000000002": B2, "CCCC000000000003": C3, "DDDD000000000004": D4}
       and tn_hist(fig, play)["finds"] == st0["finds"] + 1 and hs["since"] == t0 - 100 and hs["cursor"] == now - 30)
    ok("Hitliste: kurz abgehoben bleibt ein Mal, gezählt wird nur die Zeit, in der es spielt", heard()[A1] == [2, 760])
    ok("Hitliste: nur kurz draufgestellt zählt nicht, fremde Figuren auch nicht", B2 not in heard() and set(heard()) == {A1, C3})
    ok("Hitliste: was gerade läuft, zählt schon mit", heard()[C3] == [1, 290] and gehoert.live(hs) == {C3: "Kinderzimmer Box"}
       and set(hs["open"]) == {f"{C3}|{BOX}"} and all(C3 not in d for d in hs["days"].values()))
    hp = f.get("/tonies/hitliste")
    hpt = hp.get_data(as_text=True)
    wrapped_title = tonies.state()["figures"]["m:01-0200"]["title"]
    ok("Hitliste: Seite für die Familie – nach Häufigkeit, mit Hörzeit", hp.status_code == 200 and '<b class="rk-val">2×</b>' in hpt
       and hpt.index("Der Zoo-Kindergarten") < hpt.index("Favourite Children") and "<span>13 Min</span><span>zuletzt " in hpt and "3× gehört · 18 Min" in hpt
       and 'aria-current="true">30 Tage' in hpt and "Gezählt wird seit dem" in hpt and "Alle Boxen" not in hpt)
    ok("Hitliste: zeigt, was gerade läuft und auf welcher Box", "Läuft gerade: <b>Bedtime Songs</b> · Kinderzimmer Box" in hpt
       and '<span class="tn-new">läuft</span>' in hpt and '<span class="rk-facts"><span>5 Min</span></span>' in hpt)
    ok("Hitliste: nie Gehörtes steht eingeklappt darunter – Ausgeblendetes und noch Verpacktes gar nicht", "In dieser Zeit nicht gehört" in hpt
       and "Paulas Tonie" in hpt and hpt.count("noch nie gezählt") == 3 and "Schlummerente" not in hpt and wrapped_title and wrapped_title not in hpt)
    hpt = f.get("/tonies/hitliste?nach=lang").get_data(as_text=True)
    ok("Hitliste: nach Hörzeit ordnen", '<b class="rk-val long">13\u00a0Min</b>' in hpt and "Nach Häufigkeit ordnen" in hpt and "<span>2×</span><span>zuletzt " in hpt)
    ip = f.get("/tonies/").get_data(as_text=True)
    ok("Hitliste: die Liste im Haus verlinkt sie und nennt je Figur, wie oft sie lief", 'class="shop-chip tn-rank" href="/tonies/hitliste"' in ip
       and "2× gehört · 13 Min · zuletzt " in ip and "1× gehört · 5 Min · läuft gerade" in ip)
    pub = tp.get("/tonies/liste", environ_base=E3).get_data(as_text=True)
    ok("Hitliste: in der geteilten Liste steht davon nichts, über den Tonie-Port gibt es sie nicht", "Der Zoo-Kindergarten" in pub
       and "gehört" not in pub and "itliste" not in pub and "läuft" not in pub and tp.get("/tonies/hitliste", environ_base=E3).status_code == 404
       and "/login" in app.test_client().get("/tonies/hitliste").headers["Location"])

    # ältere Zahlen und eine zweite Box: Zeitraum und Box wählen
    old = (date.today() - timedelta(days=400)).isoformat()
    with storage.locked(gehoert.STORE, gehoert.DEFAULTS) as hs:
        hs["days"][old] = {D4: {BOX2: [5, 9000]}}
        hs["last"][D4] = now - 400 * 86400
        hs["boxes"][BOX2] = {"name": "Wohnzimmer Toniebox", "player": "", "figure": ["sensor.wohnzimmer_aktuelle_figur_id"], "seen": now}
    hpt = f.get("/tonies/hitliste").get_data(as_text=True)
    ok("Hitliste: 30 Tage sind die Vorgabe – Älteres zählt dort nicht, zeigt aber, wann es zuletzt lief", "5×" not in hpt and "zuletzt am " in hpt
       and "Alle Boxen" in hpt and "Wohnzimmer Box" in hpt and hpt.count("noch nie gezählt") == 2)
    hpt = f.get("/tonies/hitliste?zeit=alle").get_data(as_text=True)
    ok("Hitliste: „Alles“ zählt alles", hpt.index("Paulas Tonie") < hpt.index("Der Zoo-Kindergarten") and '<b class="rk-val">5×</b>' in hpt
       and 'aria-current="true">Alles' in hpt and "8× gehört" in hpt)
    ok("Hitliste: „Dieses Jahr“ und „7 Tage“ lassen das Alte weg", all("5×" not in f.get(f"/tonies/hitliste?zeit={z}").get_data(as_text=True) for z in ("jahr", "7"))
       and 'aria-current="true">7 Tage' in f.get("/tonies/hitliste?zeit=7").get_data(as_text=True))
    hpt = f.get(f"/tonies/hitliste?zeit=alle&box={BOX2}").get_data(as_text=True)
    ok("Hitliste: nur eine Box", '<b class="rk-val">5×</b>' in hpt and '<b class="rk-val">2×</b>' not in hpt and 'aria-current="true">Wohnzimmer Box' in hpt
       and "5× gehört" in hpt)
    hpt = f.get("/tonies/hitliste?zeit=quatsch&box=quatsch&nach=quatsch").get_data(as_text=True)
    ok("Hitliste: unsinnige Auswahl fällt auf die Vorgabe zurück", 'aria-current="true">30 Tage' in hpt and 'aria-current="true">Alle Boxen' in hpt
       and '<b class="rk-val">2×</b>' in hpt)

    # weiterlesen: die Figur wird abgehoben, zehn Minuten später ist das Mal abgeschlossen
    fig, play = fig + [[now + 100, "unknown"]], play + [[now + 100, "idle"]]
    calls = tn_hist(fig, play)["hist_calls"]
    r2 = gehoert.read(now + 400)
    hs = gehoert.state()
    ok("Hitliste: nächster Lauf liest nur weiter – Laufendes wächst, nichts zählt doppelt", r2 == {"error": "", "new": 0} and heard()[C3] == [1, 420]
       and heard()[A1] == [2, 760] and gehoert.live(hs) == {} and f"{C3}|{BOX}" in hs["open"] and hs["cursor"] == now + 370)
    r3 = gehoert.read(now + 1200)
    hs = gehoert.state()
    ok("Hitliste: zehn Minuten nichts mehr → das Mal ist abgeschlossen", r3 == {"error": "", "new": 1} and hs["open"] == {} and heard()[C3] == [1, 420]
       and hs["last"][C3] == now + 100 and sum(d.get(C3, {}).get(BOX, [0])[0] for d in hs["days"].values()) == 1)
    ok("Hitliste: derselbe Zeitraum wird nicht zweimal gelesen", gehoert.read(now + 1200)["new"] == 0 and heard()[C3] == [1, 420]
       and tn_hist(fig, play)["hist_calls"] == calls + 2)
    fig, play = fig + [[now + 1300, "AAAA000000000001"], [now + 1500, "unknown"]], play + [[now + 1300, "playing"], [now + 1500, "idle"]]
    tn_hist(fig, play, hist_fail=True)
    r4 = gehoert.read(now + 2000)
    hs = gehoert.state()
    ok("Hitliste: Home Assistant gestört → Fehler gemerkt, nichts gezählt, der Zeitraum bleibt offen", "Home Assistant" in r4["error"] and r4["new"] == 0
       and hs["error"] == r4["error"] and hs["cursor"] == now + 1170 and heard()[A1] == [2, 760])
    hpt = f.get("/tonies/hitliste").get_data(as_text=True)
    ok("Hitliste: die Seite zeigt dann den alten Stand und sagt es", "Home Assistant war gerade nicht erreichbar" in hpt and '<b class="rk-val">2×</b>' in hpt)
    tn_hist(fig, play, hist_fail=False)
    r5 = gehoert.read(now + 2400)
    hs = gehoert.state()
    ok("Hitliste: beim nächsten Lauf wird der verpasste Zeitraum nachgeholt", r5 == {"error": "", "new": 1} and hs["error"] == "" and heard()[A1] == [3, 960]
       and "nicht erreichbar" not in f.get("/tonies/hitliste").get_data(as_text=True))
    sp_ = c.get("/tonies/settings").get_data(as_text=True)
    ok("Hitliste: Einrichten zeigt Stand und Zählregel", "<h2>Hitliste</h2>" in sp_ and "9-mal gehört" in sp_ and "Kinderzimmer Toniebox" in sp_
       and "mindestens 60 Sekunden" in sp_)
    r = c.post("/tonies/settings", data={"_csrf": tat, "act": "sync"}, follow_redirects=True).get_data(as_text=True)
    ok("Hitliste: „Jetzt abgleichen“ liest sie mit ein, ohne etwas doppelt zu zählen", "Abgeglichen: 4 Tonies" in r and "Hitliste:" not in r
       and heard()[A1] == [3, 960])

    # echter waitress-Server mit dem dritten Port
    p_m2, p_tonie = free_port(), free_port()
    srv_t = runmod.servers(app, "127.0.0.1", p_m2, 0, "127.0.0.1", tonie_port=p_tonie)
    threading.Thread(target=srv_t[0].run, daemon=True).start()
    conn = hc.HTTPConnection("127.0.0.1", p_tonie, timeout=5)
    conn.request("POST", "/tonies/add", body=b'{"article":"01-0300"}', headers={"Content-Type": "application/json"})
    post_t = conn.getresponse().status
    conn.close()
    ok("waitress: Tonie-Port zeigt die Liste ohne Anmeldung und ohne Cookie, sonst 404", len(srv_t) == 2 and get(p_tonie, "/tonies/liste") == (200, "", "")
       and get(p_tonie, "/settings/")[0] == 404 and get(p_tonie, "/tonies/")[0] == 404 and get(p_tonie, "/login")[0] == 404 and post_t == 404
       and get(p_tonie, "/tonies/hitliste")[0] == 404
       and get(p_tonie, "/")[1].endswith("/tonies/liste") and get(p_tonie, "/health")[0] == 200)
    ok("waitress: Haupt-Port daneben unverändert", get(p_m2, "/tonies/liste")[0] == 302 and "/login" in get(p_m2, "/tonies/liste")[1])
    c.post("/tonies/settings", data={"_csrf": tat, "title": "Unsere Tonies"})
    ok("waitress: Teilen aus → der Port gibt nur noch 404", tonies.state()["share"] is False and get(p_tonie, "/tonies/liste")[0] == 404)
    c.post("/tonies/settings", data={"_csrf": tat, "act": "show", "key": B2})
    ok("Tonies: wieder zeigen", tonies.state()["hidden"] == [] and "Schlummerente" in f.get("/tonies/").get_data(as_text=True))

    # Sicherheits-Check: Proxy Host auf den Tonie-Port ist keine offene Admin-Oberfläche
    npm_c.create_proxy_host(["tonies.example.de"], "127.0.0.1", 8082, "http", True)
    found, fine = [], []
    check_npm(found, fine)
    ok("Sicherheit: Tonie-Port nicht als Admin-Oberfläche gemeldet", not any("tonies.example.de" in x["title"] for x in found if x["key"].startswith("admin:"))
       and any("tonies.example.de: nur die Tonie-Liste" in x for x in fine))
    integrations.save_section("homeassistant", {"url": "", "token": ""})
    storage.save("tonies", dict(tonies.DEFAULTS))
    storage.save(gehoert.STORE, {})
    ok("Tonies: ohne Home Assistant sagt die Übersicht, was fehlt – die Seiten laden trotzdem", "Home Assistant" in tonies.summary()
       and f.get("/tonies/").status_code == 200 and "Noch nicht mit Home Assistant abgeglichen" in f.get("/tonies/").get_data(as_text=True)
       and c.get("/tonies/settings").status_code == 200)
    calls = tn_hist([], [])["hist_calls"]
    gehoert.read_job()
    hp = f.get("/tonies/hitliste")
    ok("Hitliste: ohne Home Assistant wird nichts gelesen, die Seite sagt, was fehlt", hp.status_code == 200 and "braucht Home Assistant" in hp.get_data(as_text=True)
       and tn_hist([], [])["hist_calls"] == calls and gehoert.state()["cursor"] == 0 and "tn-rank" not in f.get("/tonies/").get_data(as_text=True))
    integrations.save_section("homeassistant", {"url": "http://127.0.0.1:8765/ha", "token": "ha-token"})

    # --- Tools ein- und ausschalten, Assistent (eine Seite je Tool) ---
    import app as appmod
    from app import tools as toolreg
    from app.tools import TOOLS
    from app.tools import security as sec_tool
    tools_file = storage.DATA_DIR / "tools.json"
    st = toolreg.state()
    ok("Tools: ohne tools.json ist alles an und der Assistent durch (Installation von vor dem Schalter)", not tools_file.exists()
       and st["setup_done"] and st["auto"] and len(toolreg.enabled_tools()) == len(TOOLS) and c.get("/").status_code == 200)
    ok("Tools: jedes Tool erklärt sich und nennt nur Zugänge, die es gibt", all(len(tl.about) > 80 and set(tl.needs + tl.optional) <= set(integrations.DEFAULTS)
       and tl.slug in toolreg.SETUP_ORDER for tl in TOOLS) and all(not tl.more or tl.more[0] in app.view_functions for tl in TOOLS))
    pages = {tl.slug: c.get(f"/setup/tool/{tl.slug}?w=1").get_data(as_text=True) for tl in TOOLS}
    ok("Assistent: jede Tool-Seite lädt mit Erklärung, Schritt und den Zugängen des Tools", all(
        tl.about[:50] in pages[tl.slug].replace("&#39;", "'") and f"Schritt {toolreg.SETUP_ORDER.index(tl.slug) + 3} von {len(TOOLS) + 3}" in pages[tl.slug]
        and all(f"/settings/{n}?next=/setup/tool/{tl.slug}" in pages[tl.slug] for n in tl.needs + tl.optional) for tl in TOOLS))
    ov = c.get("/setup/tools").get_data(as_text=True)
    ok("Tools-Seite: alle Tools mit Stand, Einstellungen verlinken dorthin", all(f'href="/setup/tool/{tl.slug}"' in ov for tl in TOOLS)
       and f"{len(TOOLS)} von {len(TOOLS)} eingeschaltet" in ov and 'href="/setup/tools"' in c.get("/settings/").get_data(as_text=True))
    tt = token(ov)
    r = c.post("/setup/tool/tonies", data={"_csrf": tt, "action": "off"})
    homep = c.get("/").get_data(as_text=True)
    ok("Tool aus: weg aus Menü und Übersicht, die anderen bleiben, Stand in tools.json", r.status_code == 302 and r.headers["Location"] == "/setup/tools"
       and not toolreg.is_enabled("tonies") and toolreg.is_enabled("arr") and 'href="/tonies/"' not in homep and 'href="/arr/"' in homep
       and "1 weiteres Tool ist ausgeschaltet" in homep and tools_file.exists())
    r, rf = c.get("/tonies/"), f.get("/tonies/")
    ok("Tool aus: Admin landet auf der Seite zum Einschalten, Familie auf ihrer Startseite, sonst 404", r.headers.get("Location") == "/setup/tool/tonies"
       and rf.headers.get("Location") == "/family/" and app.test_client().get("/tonies/").status_code == 404
       and c.post("/tonies/settings", data={"_csrf": tt}).status_code == 404 and "/tonies/" not in f.get("/family/").get_data(as_text=True)
       and "/buecher/" in f.get("/family/").get_data(as_text=True))
    ran = []
    appmod._when_on("tonies", lambda: ran.append("tonies"))()
    appmod._when_on("arr", lambda: ran.append("arr"))()
    ok("Tool aus: seine Hintergrund-Aufgaben ruhen", ran == ["arr"])
    off_page = c.get("/setup/tool/tonies").get_data(as_text=True)
    r = c.post("/setup/tool/tonies", data={"_csrf": tt, "action": "on"})
    ok("Tool später wieder einschalten: Seite sagt, was es braucht, danach ist es sofort wieder da", "Tonies einschalten" in off_page
       and "Das braucht es" in off_page and "Home Assistant" in off_page and r.headers["Location"] == "/setup/tool/tonies"
       and c.get("/tonies/settings").status_code == 200 and "eingeschaltet und verbunden" in c.get("/setup/tool/tonies").get_data(as_text=True))
    c.post("/setup/tool/family", data={"_csrf": tt, "action": "off"})
    appmod._when_on("einkauf", lambda: ran.append("einkauf"))()
    f2 = app.test_client()
    r = login(f2, "family-pass-1")
    eink = f2.get("/einkauf/").get_data(as_text=True)
    ok("Familien-Seite aus: das Familien-Konto startet bei der Einkaufsliste, ohne Haus-Knopf", r.headers["Location"] == "/einkauf/"
       and f.get("/family/").headers.get("Location") == "/einkauf/" and "Zur Familien-Seite" not in eink
       and "Zur Familien-Seite" in c.get("/einkauf/").get_data(as_text=True))
    for slug in ("einkauf", "buecher", "tonies"):
        c.post(f"/setup/tool/{slug}", data={"_csrf": tt, "action": "off"})
    appmod._when_on("einkauf", lambda: ran.append("einkauf-aus"))()
    f3 = app.test_client()
    r = login(f3, "family-pass-1")
    ok("Kein Familien-Tool an: Familien-Konto kann sich nicht anmelden, bestehende Sitzung endet", r.status_code == 200
       and "noch kein Tool eingeschaltet" in r.get_data(as_text=True) and f.get("/family/").status_code == 404
       and "/login" in f.get("/settings/").headers.get("Location", ""))
    ok("Aufgabe der Einkaufsliste läuft auch für die Kachel der Familien-Seite", ran == ["arr", "einkauf"])

    # neue Installation: alles aus, die Übersicht führt in den Assistenten
    tools_file.unlink()
    ok("manage.py init: nur bei einer neuen Installation", toolreg.init_fresh() and not toolreg.init_fresh())
    st = toolreg.state()
    r = c.get("/")
    start = c.get("/setup/").get_data(as_text=True)
    ok("Neue Installation: kein Tool an, Übersicht leitet zum Assistenten", st == {"enabled": [], "known": [], "auto": False, "setup_done": False}
       and r.headers.get("Location") == "/setup/" and "Willkommen" in start and f"Schritt 1 von {len(TOOLS) + 3}" in start
       and 'href="/setup/benachrichtigungen"' in start and c.get("/proxmox/").headers.get("Location") == "/setup/tool/proxmox")
    r1 = c.post("/setup/passwort", data={"_csrf": tt, "current": "admin-pass-1", "password": "kurz", "repeat": "kurz"})
    r2 = c.post("/setup/passwort", data={"_csrf": tt, "current": "admin-pass-1", "password": "neues-passwort-1", "repeat": "anders-passwort-1"})
    r0 = c.post("/setup/passwort", data={"_csrf": tt, "current": "geraten", "password": "neues-passwort-1", "repeat": "neues-passwort-1"})
    still_old = login(app.test_client(), "admin-pass-1").status_code == 302 and 'name="current"' in c.get("/setup/").get_data(as_text=True)
    key = auth.settings()["secret_key"]
    r3 = c.post("/setup/passwort", data={"_csrf": tt, "current": "admin-pass-1", "password": "neues-passwort-1", "repeat": "neues-passwort-1"})
    ok("Assistent: eigenes Passwort (aktuelles nötig, mind. 8 Zeichen, zweimal gleich), die Sitzung bleibt", still_old
       and r0.status_code == r1.status_code == r2.status_code == r3.status_code == 302
       and login(app.test_client(), "neues-passwort-1").status_code == 302 and login(app.test_client(), "admin-pass-1").status_code == 200
       and auth.settings()["secret_key"] == key and c.get("/setup/").status_code == 200 and "noch das Startpasswort" not in c.get("/setup/").get_data(as_text=True))
    auth.set_password("start-pass-1", keep_sessions=True, initial=True)
    sp = c.get("/setup/").get_data(as_text=True)
    c.post("/setup/passwort", data={"_csrf": tt, "password": "admin-pass-1", "repeat": "admin-pass-1"})
    ok("Assistent: Startpasswort der Installation fällt auf und lässt sich ohne Rückfrage ersetzen", "noch das Startpasswort" in sp
       and 'name="current"' not in sp and login(app.test_client(), "admin-pass-1").status_code == 302
       and not auth.settings()["initial_password"])
    np = c.get("/setup/benachrichtigungen").get_data(as_text=True)
    r = c.post("/settings/notify?next=/setup/benachrichtigungen", data={"_csrf": tt, "ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "webhook_url": ""})
    r_evil = c.post("/settings/notify?next=//evil.example/setup/", data={"_csrf": tt, "ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "webhook_url": ""})
    r_other = c.post("/settings/notify?next=/proxmox/", data={"_csrf": tt, "ntfy_url": "https://ntfy.sh", "ntfy_topic": "", "webhook_url": ""})
    ok("Assistent: Zugänge speichern führt zurück auf die Seite, fremde Ziele gelten nicht", 'action="/settings/notify?next=/setup/benachrichtigungen"' in np
       and r.headers["Location"] == "/setup/benachrichtigungen" and r_evil.headers["Location"] == "/settings/#notify"
       and r_other.headers["Location"] == "/settings/#notify")
    px_off = c.get("/setup/tool/proxmox?w=1").get_data(as_text=True)
    r = c.post("/setup/tool/proxmox", data={"_csrf": tt, "action": "on", "w": "1"})
    px_on = c.get("/setup/tool/proxmox?w=1").get_data(as_text=True)
    r_skip = c.post("/setup/tool/backups", data={"_csrf": tt, "action": "off", "w": "1"})
    ok("Assistent: Einschalten zeigt die Zugänge des Tools, Überspringen geht zur nächsten Seite", 'name="token_id"' not in px_off
       and "Proxmox einschalten" in px_off and "Überspringen" in px_off and r.headers["Location"] == "/setup/tool/proxmox?w=1"
       and 'name="token_id"' in px_on and "/settings/proxmox?next=/setup/tool/proxmox?w%3D1" in px_on.replace("&amp;", "&")
       and r_skip.headers["Location"] == "/setup/tool/internet?w=1" and toolreg.state()["enabled"] == ["proxmox"]
       and toolreg.state()["known"] == ["backups", "proxmox"])
    last = toolreg.setup_order()[-1].slug
    r_last = c.post(f"/setup/tool/{last}", data={"_csrf": tt, "action": "off", "w": "1"})
    fin = c.get("/setup/fertig").get_data(as_text=True)
    px_secret = integrations.section("proxmox")["secret"]
    integrations.save_section("proxmox", {"secret": ""})
    fin_missing = c.get("/setup/fertig").get_data(as_text=True)
    px_missing = c.get("/setup/tool/proxmox?w=1").get_data(as_text=True)
    integrations.save_section("proxmox", {"secret": px_secret})
    r = c.post("/setup/fertig", data={"_csrf": tt})
    homep = c.get("/").get_data(as_text=True)
    ok("Assistent: Abschluss nennt, was an ist und was fehlt; danach normale Übersicht nur mit dem Gewählten", r_last.headers["Location"] == "/setup/fertig"
       and "Eingeschaltet" in fin and "bereit" in fin and "Zugang fehlt" not in fin and "Zugang fehlt: Proxmox" in fin_missing
       and "fehlt noch" in px_missing and "Es fehlt noch der Zugang zu" in px_missing and "Nicht eingeschaltet" in fin and "Benachrichtigungen</b> sind nicht eingerichtet" in fin
       and r.headers["Location"] == "/" and toolreg.state()["setup_done"] and 'href="/proxmox/"' in homep and 'href="/arr/"' not in homep
       and f"{len(TOOLS) - 1} weitere Tools sind ausgeschaltet" in homep)
    ok("Neues Tool nach einem Update: aus, aber auf der Übersicht angekündigt", "Neu seit dem letzten Update" in homep
       and 'href="/setup/tool/drucker"' in homep and [x.slug for x in toolreg.new_tools()][:1] != [] and "proxmox" not in [x.slug for x in toolreg.new_tools()])
    r = c.post("/setup/neu", data={"_csrf": tt})
    ok("Assistent noch einmal durchgehen", r.headers["Location"] == "/setup/" and not toolreg.state()["setup_done"]
       and c.post("/setup/spaeter", data={"_csrf": tt}).headers["Location"] == "/" and toolreg.state()["setup_done"])
    ok("Familie kommt nicht in den Assistenten", {r.endpoint for r in app.url_map.iter_rules() if r.endpoint.startswith("setup.")} & auth.FAMILY_ENDPOINTS == set())
    tools_file.unlink()

    # Heimnetz: nicht fest verdrahtet
    os.environ.pop("DASHBOARD_LAN")
    net = sec_tool.lan()
    ok("Heimnetz aus der eigenen Adresse ermittelt, keine festen Adressen mehr in den Vorgaben", re.fullmatch(r"\d+\.\d+\.\d+\.\d+/\d+", net)
       and (not sec_tool.own_ip() or sec_tool.own_ip().rsplit(".", 1)[0] == net.rsplit(".", 1)[0] or not net.endswith("/24"))
       and "192.168." not in json.dumps(integrations.DEFAULTS))
    os.environ["DASHBOARD_LAN"] = "192.168.178.0/24"
finally:
    if mocks:
        mocks.terminate()

print(f"\n{len(failed)} fehlgeschlagen" if failed else "\nAlles in Ordnung.")
sys.exit(1 if failed else 0)
