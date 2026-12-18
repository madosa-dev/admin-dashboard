"""Termine am Tablet anlegen: schreibt direkt in einen der ausgewählten CalDAV-Kalender (z. B. iCloud).
Der Termin erscheint damit auch auf allen Handys. Löschen lässt sich am Tablet nur, was dort angelegt wurde
(Kennung „dash-…“); alles andere bleibt Sache der Kalender-App."""

from __future__ import annotations

import re
import uuid
from datetime import date, datetime, time, timedelta, timezone

import icalendar
from flask import abort, jsonify, request

from ... import cache, integrations
from ...integrations import IntegrationError
from ...integrations.caldav_api import OWN_UID
from . import bp, caldav_selected, state

TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def event_target(s: dict | None = None) -> dict | None:
    """Kalender, in den das Tablet schreibt: der eingestellte, sonst der erste beschreibbare ausgewählte. None = aus."""
    s = s or state()
    cals = [c for c in caldav_selected(s) if c.get("writable", True)]
    want = s.get("event_cal")
    if want == "off" or not cals:
        return None
    return next((c for c in cals if c["href"] == want), cals[0])


def build_ics(uid: str, title: str, day: date, start: time | None, end: datetime | None, place: str) -> bytes:
    """Ein einzelner Termin als ICS. Ohne Uhrzeit ganztägig; Uhrzeiten gehen als UTC raus (keine Zeitzonen-Tabelle nötig)."""
    cal = icalendar.Calendar()
    cal.add("prodid", "-//admin-dashboard//Familie//DE")
    cal.add("version", "2.0")
    ev = icalendar.Event()
    ev.add("uid", uid)
    ev.add("dtstamp", datetime.now(timezone.utc))
    ev.add("summary", title)
    if start is None:
        ev.add("dtstart", day)
        ev.add("dtend", day + timedelta(days=1))
    else:
        begin = datetime.combine(day, start).astimezone()          # Ortszeit des Servers (TZ=Europe/Berlin)
        ev.add("dtstart", begin.astimezone(timezone.utc))
        ev.add("dtend", (end.astimezone() if end else begin + timedelta(hours=1)).astimezone(timezone.utc))
    if place:
        ev.add("location", place)
    cal.add_component(ev)
    return cal.to_ical()


def _error(text: str, code: int = 400):
    return jsonify({"error": text}), code


@bp.route("/kalender/termin", methods=["POST"])
def event_add():
    s = state()
    target = event_target(s)
    if not target:
        return _error("Am Tablet ist kein Kalender zum Anlegen eingerichtet.")
    f = request.form
    title = " ".join(f.get("title", "").split())[:120]
    if not title:
        return _error("Bitte eintragen, worum es geht.")
    try:
        day = date.fromisoformat(f.get("date", ""))
    except ValueError:
        return _error("Bitte einen Tag wählen.")
    today = date.today()
    if not today - timedelta(days=366) <= day <= today + timedelta(days=5 * 366):
        return _error("Der Tag liegt zu weit weg.")
    start, end = None, None
    if f.get("all_day") != "1":
        if not TIME.match(f.get("start", "")):
            return _error("Bitte eine Uhrzeit wählen.")
        start = time.fromisoformat(f["start"])
        begin = datetime.combine(day, start)
        end = datetime.combine(day, time.fromisoformat(f["end"])) if TIME.match(f.get("end", "")) else begin + timedelta(hours=1)
        if end <= begin:                               # „bis“ vor „von“: eine Stunde annehmen
            end = begin + timedelta(hours=1)
    place = " ".join(f.get("where", "").split())[:120]
    uid = "dash-" + uuid.uuid4().hex[:16]
    try:
        integrations.caldav().create_event(target["href"], uid, build_ics(uid, title, day, start, end, place))
    except IntegrationError as e:
        return _error(str(e), 502)
    cache.clear("family:cal:")
    return jsonify({"ok": True, "uid": uid})


@bp.route("/kalender/termin/loeschen", methods=["POST"])
def event_delete():
    """Löscht einen am Tablet angelegten Termin – nur in ausgewählten Kalendern, nur mit Dashboard-Kennung."""
    uid = request.form.get("uid", "")
    cals = caldav_selected(state())
    try:
        cal = cals[int(request.form.get("cal", ""))]
    except (ValueError, IndexError):
        abort(400, "Unbekannter Kalender.")
    if not OWN_UID.match(uid):
        abort(400, "Dieser Termin wurde nicht am Tablet angelegt.")
    try:
        integrations.caldav().delete_event(cal["href"], uid)
    except IntegrationError as e:
        return _error(str(e), 502)
    cache.clear("family:cal:")
    return jsonify({"ok": True})
