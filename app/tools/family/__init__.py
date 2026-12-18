"""Familien-Startseite fürs Tablet: Uhr, Wetter mit Anzieh-Hinweis, Termine, Müllabfuhr, Einkaufsliste,
Aufgaben, Geburtstage, Foto-Rückblick („Heute vor … Jahren“ aus Immich), Fotorahmen und die
Kachel „Zuhause“ (Home Assistant).

Termine kommen aus ICS-Adressen und/oder privaten CalDAV-Kalendern (iCloud, Nextcloud …).
Dazu eine Zeichenfläche (Touch/Stift, Bilder werden im Datenverzeichnis gespeichert) und der
Serverstatus von „World of Warcraft: Forever“ (Battle.net-API).

Eigenes Familien-Konto (nur diese Seite). Einrichtung unter /family/settings (Admin).
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
import uuid
import urllib.parse
from datetime import date, datetime, time, timedelta

import icalendar
import recurring_ical_events
from flask import (Blueprint, Response, abort, flash, jsonify, redirect,
                   render_template, request, url_for)

from ... import auth, cache, integrations, storage
from ...integrations import IntegrationError
from ...integrations.caldav_api import OWN_UID
from ...integrations.http import request as http
from .. import Tool

bp = Blueprint("family", __name__)
STORE = "family"
DEFAULTS = {"calendars": [], "caldav": [], "waste_url": "", "location": {}, "shopping": [], "tasks": [],
            "members": "", "show_photos": True, "widgets": {}, "drawings": [], "wow_rulesets": [],
            "region": "DE-BW", "kita_days": [], "kita_ics": "", "kita_plan": [],
            "sleep": {}, "handover": {"people": [], "week": {}, "days": {}}, "frame": {}, "ha": [], "theme": "ruhig", "mode": "auto", "layout": {},
            "event_cal": "", "birthdays_cal": True, "birthdays_contacts": False}
# Aussehen der Familien-Seiten: „ruhig“ (Farbe nur für Daten) oder „bunt“ (jeder Bereich und jeder Wochentag hat seine Farbe)
THEMES = {"ruhig": "Ruhig", "bunt": "Bunt"}
# Hell oder dunkel: wie das Gerät (Systemeinstellung) oder fest gewählt
MODES = {"auto": "Wie das Gerät", "light": "Immer hell", "dark": "Immer dunkel"}
THEME_COLORS = {"ruhig": ("#f5f3ee", "#121110"), "bunt": ("#fcf4e1", "#0f1120")}      # Statusleiste hell/dunkel
# Ruhemodus fürs Wand-Tablet: Bild schwarz nach Inaktivität, wach bei Berührung oder Bewegung (Kamera)
# „look“: was tagsüber im Ruhemodus zu sehen ist – schwarz, alles ausgegraut oder der Fotorahmen (frame.py).
# „debug“: Prüfanzeige auf der Startseite (Zeit bis zur Ruhe, Kamera, Bewegung).
SLEEP_DEFAULTS = {"enabled": False, "minutes": 3, "night_from": "22:00", "night_to": "06:00", "camera": False,
                  "sensitivity": "mittel", "look": "black", "debug": False}
SLEEP_LOOKS = {"black": "Schwarz", "dim": "Ausgegraut", "photos": "Fotos"}
SENSITIVITY = {"niedrig": 0.06, "mittel": 0.025, "hoch": 0.01}   # Anteil veränderter Pixel, ab dem „Bewegung“ gilt
DRAW_DIR = storage.DATA_DIR / "drawings"
MAX_DRAWINGS = 24
# Bereiche der Familien-Seite: (Schlüssel, Bezeichnung, Standard an?)
WIDGETS = [("weather", "🌤️ Wetter", True), ("wear", "🧥 Anzieh-Hinweis", True), ("day", "🙂 Tagesbild (für die Kinder)", True),
           ("month", "🗓️ Monatskalender", True), ("calendar", "📅 Termine", True), ("waste", "🗑️ Müllabfuhr", True),
           ("birthdays", "🎂 Geburtstage", True), ("shopping", "🛒 Einkaufsliste (aus „Einkaufen“)", True), ("tasks", "✅ Aufgaben", True),
           ("photos", "📸 Foto-Rückblick", True), ("draw", "🎨 Pinnwand (Notizen malen)", True),
           ("home", "🏠 Zuhause (Home Assistant)", True), ("wow", "⚔️ WoW Forever – Serverstatus", True)]


def ready(s: dict) -> dict[str, bool]:
    """Welche Bereiche eingerichtet sind (Ort gewählt, Zugangsdaten da …)."""
    return {"weather": bool(s["location"].get("lat")), "wear": bool(s["location"].get("lat")),
            "home": integrations.configured("homeassistant") and bool(s.get("ha")), "calendar": bool(s["calendars"] or caldav_selected(s)),
            "waste": bool(s["waste_url"]),
            "birthdays": True, "shopping": _einkauf().configured(), "tasks": True, "photos": integrations.configured("immich"),
            "draw": True, "wow": integrations.configured("battlenet"), "month": True, "day": True}


def visible(s: dict) -> dict[str, bool]:
    """Welche Bereiche erscheinen: eingeschaltet UND eingerichtet."""
    on = {k: s["widgets"].get(k, default) for k, _, default in WIDGETS}
    if "photos" not in s["widgets"]:
        on["photos"] = s.get("show_photos", True)  # alte Einstellung übernehmen
    ok = ready(s)
    return {k: on[k] and ok[k] for k in on}
WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]
WMO = {0: ("☀️", "klar"), 1: ("🌤️", "überwiegend klar"), 2: ("⛅", "teils bewölkt"), 3: ("☁️", "bedeckt"),
       45: ("🌫️", "Nebel"), 48: ("🌫️", "Reifnebel"), 51: ("🌦️", "Nieselregen"), 53: ("🌦️", "Nieselregen"),
       55: ("🌧️", "Nieselregen"), 61: ("🌦️", "leichter Regen"), 63: ("🌧️", "Regen"), 65: ("🌧️", "starker Regen"),
       66: ("🌧️", "gefrierender Regen"), 67: ("🌧️", "gefrierender Regen"), 71: ("🌨️", "leichter Schnee"),
       73: ("🌨️", "Schnee"), 75: ("❄️", "starker Schnee"), 77: ("🌨️", "Schneegriesel"), 80: ("🌦️", "Schauer"),
       81: ("🌧️", "Schauer"), 82: ("⛈️", "heftige Schauer"), 85: ("🌨️", "Schneeschauer"), 86: ("🌨️", "Schneeschauer"),
       95: ("⛈️", "Gewitter"), 96: ("⛈️", "Gewitter mit Hagel"), 99: ("⛈️", "Gewitter mit Hagel")}
# Wetter-Emoji → Name des SVG-Symbols (templates/family/_icons.html)
WEATHER_SYM = {"☀️": "sun", "🌤️": "partly", "⛅": "partly", "☁️": "cloud", "🌫️": "fog", "🌦️": "rain", "🌧️": "rain",
               "🌨️": "snow", "❄️": "snow", "⛈️": "storm"}
# Müllsorten: Stichwort im Titel → Farbton der Tonne (CSS-Klasse)
WASTE_TONES = [("bio", "brown"), ("papier", "blue"), ("pappe", "blue"), ("gelb", "yellow"), ("wertstoff", "yellow"),
               ("verpackung", "yellow"), ("rest", "dark"), ("schadstoff", "red"), ("glas", "green"), ("sperr", "muted"),
               ("grün", "green"), ("gruen", "green"), ("baum", "green")]


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def edit():
    """Familien-Stand lesen – ändern – schreiben am Stück (zwei Tablets/Handys überschreiben sich so nicht):

        with edit() as s:
            s["tasks"].append(...)
    """
    return storage.locked(STORE, DEFAULTS)


def _einkauf():
    """Die Einkaufsliste gehört dem Tool „Einkaufen“ (Bring!, Cookidoo über Home Assistant); die Kachel zeigt dieselbe Liste."""
    from .. import einkauf
    return einkauf


@bp.context_processor
def _theme() -> dict:
    from .termine import event_target
    s = state()
    name = s.get("theme") if s.get("theme") in THEMES else "ruhig"
    return {"fam_theme": name, "fam_theme_colors": THEME_COLORS[name],
            "fam_mode": s.get("mode") if s.get("mode") in MODES else "auto", "event_cal": event_target(s)}


def sleep_cfg(s: dict | None = None) -> dict:
    saved = dict((s or state())["sleep"])
    if saved.pop("photos", False) and "look" not in saved:      # Einstellung aus v0.8
        saved["look"] = "photos"
    cfg = {**SLEEP_DEFAULTS, **saved}
    if cfg["look"] not in SLEEP_LOOKS:
        cfg["look"] = "black"
    return cfg


def caldav_selected(s: dict) -> list[dict]:
    """Ausgewählte CalDAV-Kalender – nur solange die Zugangsdaten eingerichtet sind."""
    return s["caldav"] if s["caldav"] and integrations.configured("caldav") else []


# --- Datenquellen ---------------------------------------------------------------

def _local(dt: datetime) -> datetime:
    """Zeitpunkt in Ortszeit ohne Zeitzone (Zeiten ohne Zone gelten schon als Ortszeit)."""
    return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt


def _expand(raw: bytes | str, start: date, end: date) -> list[dict]:
    """ICS-Daten → ein Eintrag je Termin und Tag im Zeitraum (Serien aufgelöst, Ausnahmen berücksichtigt).
    Mehrtägige Termine erscheinen an jedem ihrer Tage."""
    cal = icalendar.Calendar.from_ical(raw)
    out = []
    # einen Tag Rand in beide Richtungen: Termine mit Zeitzone landen sonst um Mitternacht im falschen Tag
    for ev in recurring_ical_events.of(cal).between(start - timedelta(days=1), end + timedelta(days=2)):
        s, e = ev.get("DTSTART").dt, ev.get("DTEND").dt if ev.get("DTEND") else None
        all_day = not isinstance(s, datetime)
        if all_day:
            first = s
            last = e - timedelta(days=1) if isinstance(e, date) and e > s else s      # DTEND ist hier exklusiv
            t_start = t_end = None
        else:
            sl = _local(s)
            el = _local(e) if isinstance(e, datetime) else None
            first = sl.date()
            last = el.date() if el and el > sl else first
            if el and last > first and el.time() == time.min:                          # endet genau um Mitternacht
                last -= timedelta(days=1)
            t_start, t_end = sl.strftime("%H:%M"), el.strftime("%H:%M") if el else None
        uid = str(ev.get("UID", "") or "")
        base = {"title": str(ev.get("SUMMARY", "")).strip() or "(ohne Titel)", "all_day": all_day,
                "where": str(ev.get("LOCATION", "") or "").strip(),
                "uid": uid if OWN_UID.match(uid) else ""}       # nur bei Terminen, die das Tablet angelegt hat (termine.py)
        d = max(first, start)
        while d <= min(last, end):
            out.append({**base, "day": d, "time": t_start if d == first else None,       # Folgetage ohne Uhrzeit
                        "end": t_end if d == last and t_start else None})
            d += timedelta(days=1)
    return out


ICS_TTL = 600          # so oft wird ein abonnierter Kalender (ICS-Adresse) höchstens neu geholt
MAX_SUBS = 12
SUB_COLORS = ["#d6409f", "#0090ff", "#30a46c", "#f76b15", "#8e4ec6", "#e5484d", "#12a594", "#ffb224"]    # Vorschläge für neue Abos


def _ics_raw(url: str) -> tuple[bytes, str]:
    """ICS-Datei einer Adresse (kurz gemerkt) samt Kennung ihres Inhalts."""
    def fetch():
        status, raw = http("GET", url.strip().replace("webcal://", "https://", 1), raw=True, timeout=20,
                           headers={"Accept": "text/calendar,*/*"})
        if status >= 400:
            raise IntegrationError(f"Kalender nicht abrufbar (HTTP {status})")
        # Google setzt DTSTAMP bei jedem Abruf neu – für die Kennung zählt nur der eigentliche Inhalt
        stable = re.sub(rb"^DTSTAMP[^\r\n]*\r?\n", b"", raw, flags=re.M)
        return raw, hashlib.sha1(stable).hexdigest()[:10]
    return cache.cached(f"family:ics:{url}", ICS_TTL, fetch)


def _ics_events(url: str, start: date, end: date) -> list[dict]:
    raw, digest = _ics_raw(url)
    # aufgelöste Termine je Inhalt und Zeitraum merken: ändert sich die Datei, zählt sofort der neue Stand
    return cache.cached(f"family:icsx:{url}:{digest}:{start}:{end}", 3600, lambda: _expand(raw, start, end))


def _caldav_events(href: str, start: date, end: date) -> list[dict]:
    t0 = datetime.combine(start, time.min).astimezone()
    t1 = datetime.combine(end + timedelta(days=1), time.min).astimezone()
    out = []
    for text in integrations.caldav().events(href, t0, t1):  # ein ICS-Text je Termin bzw. Serie
        out += _expand(text, start, end)
    return out


def caldav_calendars() -> list[dict]:
    """Alle Kalender des CalDAV-Kontos (für die Auswahl beim Einrichten)."""
    return cache.cached("family:caldav-list", 600, lambda: integrations.caldav().calendars())


def _hex(color: str) -> str:
    """Kalenderfarbe nur als #RGB/#RRGGBB(AA) durchlassen – sie landet in einem style-Attribut."""
    return color if re.fullmatch(r"#[0-9a-fA-F]{3,8}", color or "") else ""


def events(days: int = 7) -> tuple[list[dict], list[str]]:
    today = date.today()
    return events_between(today, today + timedelta(days=days))


_ctags: dict[str, str] = {}          # zuletzt gesehene Änderungsmarke je CalDAV-Kalender
_ctag_lock = threading.Lock()


def calendar_version(s: dict | None = None) -> str:
    """Kurze Kennung des Kalenderstands – die Seite lädt neu, sobald sie sich ändert.

    CalDAV: die Änderungsmarke jedes Kalenders, höchstens einmal pro Minute abgefragt. Hat sie sich geändert,
    werden die gemerkten Termine dieses Kalenders verworfen. Abos: die Kennung des zuletzt geholten Inhalts."""
    s = s or state()
    parts = []
    for c in caldav_selected(s):
        href = c["href"]
        try:
            tag = cache.cached(f"family:ctag:{href}", 60, lambda href=href: integrations.caldav().ctag(href), stale=0)
        except IntegrationError:
            tag = ""                                    # gerade nicht erreichbar: beim letzten bekannten Stand bleiben
        with _ctag_lock:
            old = _ctags.get(href)
            if tag and tag != old:
                if old is not None:
                    cache.clear(f"family:cal:{href}:")
                _ctags[href] = tag
            parts.append(_ctags.get(href, ""))
    for c in s["calendars"]:
        try:
            parts.append(_ics_raw(c["url"])[1])
        except IntegrationError:
            parts.append("")
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


def events_between(start: date, until: date) -> tuple[list[dict], list[str]]:
    """Termine aller Kalender von start bis until (beide einschließlich)."""
    s = state()
    sources = [(c, c["url"], lambda c=c: _ics_events(c["url"], start, until)) for c in s["calendars"]]
    sources += [(c, c["href"], lambda c=c: _caldav_events(c["href"], start, until)) for c in caldav_selected(s)]
    writable = {c["href"]: i for i, c in enumerate(caldav_selected(s))}     # Nummer des Kalenders, fürs Löschen am Tablet
    out, errors = [], []
    for c, key, load in sources:
        try:
            # CalDAV-Termine bleiben gemerkt, bis calendar_version() eine Änderung bemerkt; Abos merken sich selbst
            evs = cache.cached(f"family:cal:{key}:{start}:{until}", 900, load) if key in writable else load()
            out += [{**e, "cal": c.get("name", ""), "color": _hex(c.get("color", "")), "cal_i": writable.get(key),
                     "uid": e.get("uid", "") if key in writable else ""} for e in evs]
        except Exception as e:  # noqa: BLE001 – ein kaputter Kalender soll die Seite nicht kippen
            errors.append(f"{c.get('name') or 'Kalender'}: {e}")
    out.sort(key=lambda e: (e["day"], e["time"] or "00:00"))
    return out, errors


def waste(days: int = 21) -> tuple[list[dict], str | None]:
    url = state()["waste_url"]
    if not url:
        return [], None
    today = date.today()
    try:
        evs = cache.cached(f"family:waste:{url}:{today}", 3600, lambda: _ics_events(url, today, today + timedelta(days=days)))
    except Exception as e:  # noqa: BLE001
        return [], str(e)
    for e in evs:
        low = e["title"].lower()
        e["tone"] = next((t for k, t in WASTE_TONES if k in low), "muted")
        e["in_days"] = (e["day"] - today).days
    return sorted(evs, key=lambda e: e["day"]), None


def weather() -> dict | None:
    loc = state()["location"]
    if not loc.get("lat"):
        return None

    def load():
        q = urllib.parse.urlencode({
            "latitude": loc["lat"], "longitude": loc["lon"], "timezone": "auto", "forecast_days": 4,
            "current": "temperature_2m,weather_code,wind_speed_10m,apparent_temperature",
            "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "hourly": "apparent_temperature,precipitation_probability,precipitation,snowfall,wind_speed_10m,uv_index"})
        status, d = http("GET", f"https://api.open-meteo.com/v1/forecast?{q}", timeout=10)
        if status != 200 or not isinstance(d, dict):
            raise IntegrationError("Wetter nicht abrufbar")
        cur = d["current"]
        days = []
        for i, day in enumerate(d["daily"]["time"]):
            dd = date.fromisoformat(day)
            days.append({"label": "Heute" if i == 0 else ("Morgen" if i == 1 else WEEKDAYS[dd.weekday()]),
                         "icon": WMO.get(d["daily"]["weather_code"][i], ("🌡️", ""))[0],
                         "max": round(d["daily"]["temperature_2m_max"][i]), "min": round(d["daily"]["temperature_2m_min"][i]),
                         "rain": d["daily"]["precipitation_probability_max"][i]})
        icon, text = WMO.get(cur["weather_code"], ("🌡️", ""))
        h = d.get("hourly") or {}
        hourly = {"time": h.get("time", [])[:48], **{k: h.get(src, [])[:48] for k, src in (     # heute und morgen, für wear.py
            ("feels", "apparent_temperature"), ("rain_prob", "precipitation_probability"), ("rain", "precipitation"),
            ("snow", "snowfall"), ("wind", "wind_speed_10m"), ("uv", "uv_index"))}}
        return {"temp": round(cur["temperature_2m"]), "feels": round(cur["apparent_temperature"]), "icon": icon,
                "sym": WEATHER_SYM.get(icon, "cloud"), "hourly": hourly,
                "text": text, "wind": round(cur["wind_speed_10m"]), "days": days, "place": loc.get("name", "")}
    try:
        return cache.cached("family:weather", 1800, load)
    except IntegrationError:
        return None


def memories() -> list[dict]:
    if not visible(state())["photos"]:
        return []
    try:
        return cache.cached(f"family:memories:{date.today()}", 3600, lambda: integrations.immich().memories())
    except IntegrationError:
        return []


def wow_rulesets() -> list[dict]:
    """Alle Regelsets der eingestellten Region (für die Auswahl beim Einrichten)."""
    return cache.cached("family:wow-index", 6 * 3600, lambda: integrations.battlenet().rulesets())


def wow() -> tuple[list[dict], str | None]:
    """Status der ausgewählten Regelsets (keine Auswahl = alle)."""
    if not integrations.configured("battlenet"):
        return [], None

    def load():
        bn = integrations.battlenet()
        ids = state()["wow_rulesets"] or [r["id"] for r in wow_rulesets()]
        out, errors = [], []
        for i in ids:
            try:
                out.append(bn.ruleset_status(i))
            except IntegrationError as e:
                errors.append(str(e))
        if errors and not out:
            raise IntegrationError(errors[0])
        from ...integrations.battlenet_api import HEADER_ICON, icon_url
        return {"items": out, "at": datetime.now().strftime("%H:%M"), "region": bn.region.upper(),
                "icon": icon_url(HEADER_ICON, bn.region)}
    try:
        return cache.cached("family:wow", 120, load), None
    except IntegrationError as e:
        return [], str(e)


# Geburtstag im Kalender: ganztägiger Termin mit Torte oder dem Wort im Titel („Geburtstagsfeier“ und „Kindergeburtstag“ zählen nicht)
BIRTHDAY_MARK = re.compile(r"🎂|\bgeburtstag\b|\bgeb\.|\bbirthday\b|\bb-?day\b", re.I)


def is_birthday(e: dict) -> bool:
    return bool(e.get("all_day") and BIRTHDAY_MARK.search(e.get("title", "")))


BIRTH_YEAR = re.compile(r"[(\[*]?\b(19\d\d|20\d\d)\b[)\]]?")        # „1987“, „(1987)“, „*1987“ im Titel


def birthday_year(title: str, today: date | None = None) -> int | None:
    """Geburtsjahr, wenn es im Titel steht („Max 🎂 1987“) – so lässt sich das Alter allein im Kalender pflegen."""
    m = BIRTH_YEAR.search(title)
    year = int(m.group(1)) if m else None
    return year if year and 1900 <= year <= (today or date.today()).year else None


def birthday_name(title: str) -> str:
    """„Oma Helga 🎂“, „Geburtstag von Max“, „Mia hat Geburtstag“, „Tom's Birthday“, „Max 🎂 1987“ → der Name."""
    name = BIRTHDAY_MARK.sub(" ", title)
    if birthday_year(title):
        name = BIRTH_YEAR.sub(" ", name, count=1)
    name = re.sub(r"^\s*(von|vom|of)\b|\bhat\b|['’]s\b", " ", name, flags=re.I)
    name = " ".join(name.split()).strip(" :–—-!·,")
    return name or title.strip()


def calendar_birthdays(days: int = 30, evs: list[dict] | None = None) -> list[dict]:
    """Geburtstage, die als Termine in den Kalendern stehen – damit sie niemand doppelt pflegen muss.
    `evs`: schon geladene Termine (müssen den Zeitraum abdecken), sonst wird der Kalender gefragt."""
    today = date.today()
    if evs is None:
        evs, _ = events_between(today, today + timedelta(days=days))
    out, seen = [], set()
    for e in evs:
        if not is_birthday(e) or not today <= e["day"] <= today + timedelta(days=days):
            continue
        name = birthday_name(e["title"])
        if (name.lower(), e["day"]) in seen:
            continue
        seen.add((name.lower(), e["day"]))
        born = birthday_year(e["title"], today)
        out.append({"kind": "birthday", "date": e["day"], "in_days": (e["day"] - today).days, "item": {"name": name},
                    "age": e["day"].year - born if born else None, "label": "🎂 Geburtstag"})
    return out


def birthdays(days: int = 30, evs: list[dict] | None = None) -> list[dict]:
    """Nächste Geburtstage: von Hand eingetragene (Erinnerungen, mit Alter) und die aus den Kalendern."""
    from ..reminders import upcoming
    manual = [u for u in upcoming(days) if u["kind"] == "birthday" and u["item"].get("family", True) and u["in_days"] >= 0]
    s = state()
    found = calendar_birthdays(days, evs) if s.get("birthdays_cal", True) and (s["calendars"] or caldav_selected(s)) else []
    if found and s.get("birthdays_contacts") and integrations.configured("caldav"):      # Alter aus dem Adressbuch ergänzen
        from .kontakte import add_ages, contact_birthdays
        try:
            add_ages(found, contact_birthdays())
        except IntegrationError:
            pass                                    # Kontakte gerade nicht erreichbar: Geburtstage ohne Alter zeigen
    have = {(u["item"].get("name", "").strip().lower(), u["date"]) for u in manual}
    return sorted(manual + [b for b in found if (b["item"]["name"].lower(), b["date"]) not in have], key=lambda b: b["date"])


# --- Seiten ---------------------------------------------------------------------

@bp.route("/")
def index():
    s = state()
    show = visible(s)
    cal_version = calendar_version(s)                                                    # vor den Terminen: verwirft Veraltetes
    ok = ready(s)
    all_evs, cal_errors = events(7) if ok["calendar"] else ([], [])       # auch ohne Termine-Kachel: das Tagesbild braucht sie
    evs = all_evs if show["calendar"] else []
    if show["birthdays"] and s.get("birthdays_cal", True):       # Geburtstage haben ihre eigene Kachel – nicht doppelt zeigen
        evs = [e for e in evs if not is_birthday(e)]
    today = date.today()
    groups = []
    from .kalender import attendance, handover, handover_people
    att = attendance(today, today + timedelta(days=1)) if show["calendar"] else {}
    hand = handover(today, today + timedelta(days=1), att)
    for i in range(7):
        d = today + timedelta(days=i)
        items = [e for e in evs if e["day"] == d]
        if items or i < 2:
            groups.append({"label": "Heute" if i == 0 else ("Morgen" if i == 1 else f"{WEEKDAYS[d.weekday()]}, {d:%d.%m.}"),
                           "events": items, "kita": att.get(d, []), "date": d, "handover": hand.get(d)})
    pickups, waste_err = waste() if show["waste"] else ([], None)
    # Foto-Kachel: die Rückblicke von heute, sonst Bilder aus der Fotorahmen-Auswahl
    photos = [{"id": a["id"], "label": f"Heute vor {m['years_ago']} {'Jahr' if m['years_ago'] == 1 else 'Jahren'}"}
              for m in memories() for a in m["assets"] if a.get("type") != "VIDEO"][:30]
    if not photos and show["photos"]:
        from .frame import frame_photos
        photos = frame_photos()[:30]
    members = [m.strip() for m in s["members"].split(",") if m.strip()]
    wow_data, wow_err = wow() if show["wow"] else ([], None)
    from .kalender import MONTHS, kita_upcoming, month_data
    kita_soon = kita_upcoming(14)
    month_md = month_data(today.year, today.month) if show["month"] else None
    from . import layout as lay
    from .frame import frame_ready
    from .wear import hint as wear_hint
    show["month"] = bool(month_md)
    places = lay.layout(s, show)
    for k in lay.TILES:                      # was keinen Platz auf dem Raster fand, erscheint nicht (lässt sich im Bearbeiten-Modus hinzufügen)
        show[k] = show[k] and k in places
    from .tagesbild import cards as day_cards
    from .zuhause import home as ha_home
    wx = weather() if show["weather"] or show["wear"] else None
    return render_template("family/index.html", s=s, show=show, groups=groups, cal_errors=cal_errors, pickups=pickups[:4],
                           wow=wow_data, wow_err=wow_err, kita_soon=kita_soon, md=month_md,
                           wear=wear_hint(wx["hourly"]) if wx and show["wear"] else None, frame_ok=frame_ready(),
                           ha=ha_home(s) if show["home"] else None, day=day_cards(s, all_evs, wx, show), cal_version=cal_version, L=places, grid={"cols": lay.COLS, "rows": lay.ROWS},
                           tiles=lay.tiles_info(show, ok, lay.default_layout(list(lay.TILES))),
                           date_long=f"{today.day}. {MONTHS[today.month - 1]}", people=handover_people(s),
                           lists={"shopping": _einkauf().family_items() if show["shopping"] else [], "tasks": _list_view(s["tasks"])},
                           sleep={**sleep_cfg(s), "threshold": SENSITIVITY.get(sleep_cfg(s)["sensitivity"], 0.025)},
                           waste_err=waste_err, weather=wx if show["weather"] else None, photos=photos,
                           birthdays=birthdays() if show["birthdays"] else [],
                           members=members, today=today, weekday=["Montag", "Dienstag", "Mittwoch", "Donnerstag",
                                                                    "Freitag", "Samstag", "Sonntag"][today.weekday()])


def _list_action(kind: str):
    f = request.form
    act = f.get("act")
    with edit() as s:                    # lesen und schreiben am Stück: gleichzeitige Haken überschreiben sich nicht
        items = s[kind]
        if act == "add" and f.get("text", "").strip():
            # Komma trennt Einträge, aber nicht zwischen Ziffern („2,5 km laufen“)
            for text in [t.strip() for t in re.split(r"(?<!\d),|,(?!\d)", f["text"]) if t.strip()][:20]:
                items.append({"id": uuid.uuid4().hex[:8], "text": text[:100], "done": False,
                              "who": f.get("who", "")[:30], "ts": int(datetime.now().timestamp())})
        elif act == "toggle":
            for it in items:
                if it["id"] == f.get("id"):
                    # die Seite schickt den gewünschten Zustand mit – zwei Geräte heben sich so nicht gegenseitig auf
                    it["done"] = f["done"] == "1" if f.get("done") in ("0", "1") else not it["done"]
        elif act == "clear":
            s[kind] = [it for it in items if not it["done"]]
        elif act == "delete":
            s[kind] = [it for it in items if it["id"] != f.get("id")]
        view = _list_view(s[kind])
    if _wants_json():
        return jsonify(view)
    return redirect(url_for(".index") + f"#{kind}")


def _wants_json() -> bool:
    return request.headers.get("Accept", "").startswith("application/json")


def _list_view(items: list[dict]) -> list[dict]:
    """Offene zuerst, in Eingabereihenfolge – genau das, was die Seite anzeigt."""
    return [{"id": it["id"], "text": it["text"], "done": bool(it["done"]), "who": it.get("who", "")}
            for it in sorted(items, key=lambda it: bool(it["done"]))]


@bp.route("/shopping", methods=["POST"])
def shopping():
    """Kachel „Einkaufsliste“: schreibt in die Liste des Tools „Einkaufen“ (dieselbe wie am Handy)."""
    items = _einkauf().family_action(request.form)
    if _wants_json():
        return jsonify(items)
    return redirect(url_for(".index") + "#shopping")


@bp.route("/tasks", methods=["POST"])
def tasks():
    return _list_action("tasks")


@bp.route("/memories.json")
def memories_json():
    mem = memories()
    return jsonify([{"years_ago": m["years_ago"], "year": m["year"],
                     "photos": [a["id"] for a in m["assets"] if a.get("type") != "VIDEO"][:12]} for m in mem])


@bp.route("/photo/<asset_id>")
def photo(asset_id: str):
    # nur Bilder aus den heutigen Rückblicken und der aktuellen Fotorahmen-Auswahl – kein Zugriff auf beliebige Fotos
    from .frame import frame_photos
    try:
        if asset_id in {a["id"] for m in memories() for a in m["assets"]}:
            data, ctype = cache.cached(f"family:photo:{asset_id}", 3600, lambda: integrations.immich().thumbnail(asset_id))
        elif asset_id in {p["id"] for p in frame_photos()}:
            data, ctype = integrations.immich().thumbnail(asset_id)      # nicht im Speicher halten, der Browser merkt sie sich
        else:
            abort(404)
    except IntegrationError:
        abort(404)
    return Response(data, mimetype=ctype, headers={"Cache-Control": "private, max-age=86400"})


# --- Zeichenfläche ---------------------------------------------------------------

_ID = re.compile(r"^[0-9a-f]{12}$")


@bp.route("/drawings", methods=["POST"])
def save_drawing():
    """Bild der Zeichenfläche speichern (PNG als data:-URL). Die ältesten fallen bei mehr als MAX_DRAWINGS weg."""
    raw = (request.get_json(silent=True) or {}).get("image", "")
    prefix = "data:image/png;base64,"
    if not raw.startswith(prefix) or len(raw) > 6_000_000:
        abort(400, "Kein gültiges Bild.")
    try:
        png = base64.b64decode(raw[len(prefix):], validate=True)
    except ValueError:
        abort(400, "Kein gültiges Bild.")
    if not png.startswith(b"\x89PNG\r\n\x1a\n"):
        abort(400, "Kein gültiges Bild.")
    DRAW_DIR.mkdir(parents=True, exist_ok=True)
    did = uuid.uuid4().hex[:12]
    (DRAW_DIR / f"{did}.png").write_bytes(png)
    with edit() as s:
        s["drawings"].insert(0, {"id": did, "ts": int(datetime.now().timestamp())})
        for old in s["drawings"][MAX_DRAWINGS:]:
            (DRAW_DIR / f"{old['id']}.png").unlink(missing_ok=True)
        s["drawings"] = s["drawings"][:MAX_DRAWINGS]
    return jsonify({"id": did, "url": url_for(".drawing", did=did)})


@bp.route("/live.json")
def live():
    """Was sich ohne Neuladen ändern kann: neueste Notiz, die beiden Listen, wer bringt/holt und der Stand zu Hause.
    Das Tablet fragt alle paar Sekunden – so erscheinen Einträge vom Handy sofort an der Wand."""
    from ...filters import ago
    s = state()
    d = (s["drawings"] or [None])[0]
    from .kalender import handover
    today = date.today()
    hand = {k.isoformat(): v for k, v in handover(today, today + timedelta(days=1)).items()}
    from .zuhause import home as ha_home
    shop = visible(s)["shopping"]
    if shop:
        _einkauf().seen()                # die Kachel zählt als „jemand schaut hin“: Bring! & Co. alle 30 s abgleichen
    return jsonify({"drawing": {"id": d["id"], "url": url_for(".drawing", did=d["id"]), "ago": ago(d["ts"])} if d else None,
                    "shopping": _einkauf().family_items() if shop else [], "tasks": _list_view(s["tasks"]), "handover": hand,
                    "ha": ha_home(s) if visible(s)["home"] else None, "cal": calendar_version(s)})


@bp.route("/drawing/<did>.png")
def drawing(did: str):
    if not _ID.match(did) or did not in {d["id"] for d in state()["drawings"]}:
        abort(404)
    p = DRAW_DIR / f"{did}.png"
    if not p.exists():
        abort(404)
    return Response(p.read_bytes(), mimetype="image/png", headers={"Cache-Control": "private, max-age=31536000"})


@bp.route("/drawing/<did>/delete", methods=["POST"])
def delete_drawing(did: str):
    with edit() as s:
        if _ID.match(did) and did in {d["id"] for d in s["drawings"]}:
            (DRAW_DIR / f"{did}.png").unlink(missing_ok=True)
            s["drawings"] = [d for d in s["drawings"] if d["id"] != did]
    return jsonify({"ok": True})


# --- Einrichtung (nur Admin) -----------------------------------------------------

@bp.route("/settings")
def settings():
    s = state()
    on = {k: s["widgets"].get(k, d) for k, _, d in WIDGETS}
    if "photos" not in s["widgets"]:
        on["photos"] = s.get("show_photos", True)
    caldav_ok, caldav_list, caldav_error = integrations.configured("caldav"), [], None
    if caldav_ok:
        try:
            caldav_list = caldav_calendars()
        except IntegrationError as e:
            caldav_error = str(e)
    wow_ok, wow_list, wow_error = integrations.configured("battlenet"), [], None
    if wow_ok:
        try:
            wow_list = wow_rulesets()
        except IntegrationError as e:
            wow_error = str(e)
    from .frame import albums, frame_cfg
    from .kalender import REGIONS
    from .zuhause import MAX_ENTITIES, names as ha_names
    immich_ok, album_list, album_error = integrations.configured("immich"), [], None
    if immich_ok:
        try:
            album_list = albums()
        except IntegrationError as e:
            album_error = str(e)
    ha_ok = integrations.configured("homeassistant")
    return render_template("family/settings.html", s=s, family_enabled=auth.family_enabled(), regions=REGIONS,
                           sleep=sleep_cfg(s), sensitivities=list(SENSITIVITY), looks=SLEEP_LOOKS, frame=frame_cfg(s), albums=album_list,
                           album_error=album_error, ha_ok=ha_ok, ha_names=ha_names(s) if ha_ok else {}, ha_max=MAX_ENTITIES,
                           wow_ok=wow_ok, wow_list=wow_list, wow_error=wow_error,
                           immich_ok=immich_ok, widgets=WIDGETS, on=on, show=visible(s), themes=THEMES, modes=MODES, sub_colors=SUB_COLORS,
                           caldav_ok=caldav_ok, caldav_list=caldav_list, caldav_error=caldav_error,
                           caldav_on={c["href"] for c in s["caldav"]})


@bp.route("/settings", methods=["POST"])
def save_settings():
    f = request.form
    # Langsame Abfragen zuerst – der Stand wird erst danach geladen, damit Einträge vom Tablet
    # (Einkaufsliste, Notizen), die währenddessen kommen, nicht überschrieben werden.
    caldav_known = wow_known = None
    if f.get("caldav_listed") == "1":
        try:
            caldav_known = {c["href"]: c for c in caldav_calendars()}
        except IntegrationError:
            pass
    if f.get("wow_listed") == "1":
        try:
            wow_known = {r["id"] for r in wow_rulesets()}
        except IntegrationError:
            pass
    with edit() as s:
        if f.get("subs_listed") == "1":     # abonnierte Kalender: Name, ICS-Adresse, Farbe je Zeile
            names, urls, colors = f.getlist("sub_name"), f.getlist("sub_url"), f.getlist("sub_color")
            cals = []
            for i, url in enumerate(urls):
                url = url.strip()
                if url.startswith(("http://", "https://", "webcal://")) and url not in {c["url"] for c in cals}:
                    color = colors[i] if i < len(colors) and re.fullmatch(r"#[0-9a-fA-F]{6}", colors[i]) else SUB_COLORS[len(cals) % len(SUB_COLORS)]
                    cals.append({"name": (names[i].strip()[:40] if i < len(names) else "") or "Kalender", "url": url[:500], "color": color})
            s["calendars"] = cals[:MAX_SUBS]
        if f.get("caldav_listed") == "1":  # nur wenn die Auswahl angezeigt wurde – sonst bleibt sie, wie sie war
            known = caldav_known if caldav_known is not None else {c["href"]: c for c in s["caldav"]}
            # nur Kalender aus dem eigenen Konto übernehmen – keine beliebigen Adressen aus dem Formular
            s["caldav"] = [known[h] for h in f.getlist("caldav") if h in known]
            # wohin das Tablet neue Termine schreibt: einer der ausgewählten Kalender oder „off“
            want = f.get("event_cal", "")
            s["event_cal"] = want if want == "off" or want in {c["href"] for c in s["caldav"]} else ""
        if f.get("wow_listed") == "1":
            known = wow_known if wow_known is not None else set(s["wow_rulesets"])
            s["wow_rulesets"] = [int(x) for x in f.getlist("wow") if x.isdigit() and int(x) in known]
        from .kalender import REGIONS
        if f.get("region") in REGIONS:
            s["region"] = f["region"]
        s["kita_ics"] = f.get("kita_ics", "").strip()
        t = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
        s["sleep"] = {"enabled": f.get("sleep_enabled") == "1", "camera": f.get("sleep_camera") == "1",
                      "look": f.get("sleep_look") if f.get("sleep_look") in SLEEP_LOOKS else "black",
                      "debug": f.get("sleep_debug") == "1",
                      "minutes": max(1, min(60, int(f["sleep_minutes"]) if f.get("sleep_minutes", "").isdigit() else 3)),
                      "night_from": f.get("night_from") if t.match(f.get("night_from", "")) else "",
                      "night_to": f.get("night_to") if t.match(f.get("night_to", "")) else "",
                      "sensitivity": f.get("sensitivity") if f.get("sensitivity") in SENSITIVITY else "mittel"}
        from .frame import ALBUM_ID, FRAME_DEFAULTS, SOURCES
        src, _, album = f.get("frame_source", "").partition(":")
        if src in SOURCES and (src != "album" or ALBUM_ID.match(album)):
            s["frame"] = {"source": src, "album": album if src == "album" else "",
                          "seconds": max(5, min(600, int(f["frame_seconds"]) if f.get("frame_seconds", "").isdigit()
                                                else FRAME_DEFAULTS["seconds"]))}
        if f.get("ha_listed") == "1":       # nur wenn die Auswahl angezeigt wurde
            from .zuhause import parse_selection
            s["ha"] = parse_selection(f.getlist("ha_id"), f.getlist("ha_label"))
        s["birthdays_cal"] = f.get("birthdays_cal") == "1"
        s["birthdays_contacts"] = f.get("birthdays_contacts") == "1"
        if f.get("theme") in THEMES:
            s["theme"] = f["theme"]
        if f.get("mode") in MODES:
            s["mode"] = f["mode"]
        s["waste_url"] = f.get("waste_url", "").strip()
        s["members"] = f.get("members", "").strip()[:200]
        s["widgets"] = {k: f.get(f"w_{k}") == "1" for k, _, _ in WIDGETS}
        if f.get("lat") and f.get("lon"):
            s["location"] = {"name": f.get("place", "")[:60], "lat": float(f["lat"]), "lon": float(f["lon"])}
    cache.clear("family:")
    if f.get("family_password"):
        if len(f["family_password"]) < 6:
            flash("Das Familien-Passwort braucht mindestens 6 Zeichen.", "error")
            return redirect(url_for(".settings"))
        auth.set_family_password(f["family_password"])
        flash("Familien-Passwort gesetzt. Damit am Tablet anmelden – es sieht nur die Familien-Seite.", "ok")
    if f.get("disable_family") == "1":
        auth.set_family_password(None)
        flash("Familien-Konto abgeschaltet, alle Tablets abgemeldet.", "ok")
    if s["birthdays_contacts"] and integrations.configured("caldav"):     # Kontakte gleich testen
        from .kontakte import contact_birthdays
        try:
            found = contact_birthdays()
            flash(f"Kontakte: {len(found)} mit Geburtstag, davon {sum(1 for c in found if c['year'])} mit Jahr.", "ok")
        except IntegrationError as e:
            flash(f"Alter aus den Kontakten: {e}", "error")
    # Kalender gleich testen
    _, errs = events(7)
    _, werr = waste()
    for e in errs + ([werr] if werr else []):
        flash(e, "error")
    flash("Gespeichert.", "ok")
    return redirect(url_for(".settings"))


@bp.route("/geocode")
def geocode():
    q = request.args.get("q", "").strip()
    if len(q) < 2:
        return jsonify([])
    status, d = http("GET", "https://geocoding-api.open-meteo.com/v1/search?" +
                     urllib.parse.urlencode({"name": q, "count": 6, "language": "de"}), timeout=10)
    res = (d or {}).get("results", []) if status == 200 and isinstance(d, dict) else []
    return jsonify([{"name": f"{r['name']}" + (f", {r['admin1']}" if r.get("admin1") else ""),
                     "lat": r["latitude"], "lon": r["longitude"]} for r in res])


def summary() -> str:
    open_items = _einkauf().current()["open"] if _einkauf().configured() else 0
    return f"{open_items} Dinge auf der Einkaufsliste" + ("" if auth.family_enabled() else " · Tablet-Zugang noch nicht eingerichtet")


from . import frame, kalender, layout, termine, zuhause  # noqa: E402,F401  – weitere Routen am selben Blueprint

TOOL = Tool(
    slug="family", name="Familie", icon="🏡", blueprint=bp, endpoint="family.index", summary=summary,
    description="Startseite fürs Tablet: Termine, Müllabfuhr, Einkaufsliste, Aufgaben, Wetter mit Anzieh-Hinweis, Geburtstage, "
                "Fotorahmen, Zeichenfläche, Home Assistant, WoW-Serverstatus.",
    about="Die Küchentafel fürs Wand-Tablet: Uhr, Wetter mit Anzieh-Hinweis für die Kinder, Kalender und Termine, Müllabfuhr, "
          "Aufgaben, Geburtstage, Fotorahmen, Pinnwand zum Malen. Die Familie meldet sich mit einem eigenen Passwort an und sieht"
          " nur diese Seite – keine Server, keine Einstellungen. Jede Kachel ist für sich wählbar; was du nicht brauchst, lässt "
          "du weg.",
    optional=["caldav", "immich", "homeassistant", "battlenet"],
    more=("family.settings", "Familie → Einrichten: Passwort, Ort fürs Wetter, Kalender, Kacheln"),
)
