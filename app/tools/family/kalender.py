"""Monatskalender der Familien-Seite: Termine, Kita-Schließtage, Feiertage und Schulferien.

Feiertage und Schulferien kommen von openholidaysapi.org (ohne Konto, je Bundesland).
Kita-Schließtage trägt die Familie selbst ein (oder sie kommen aus einer ICS-Adresse der Kita).
"""

from __future__ import annotations

import calendar
import re
import urllib.parse
import uuid
from datetime import date, timedelta

from flask import abort, flash, redirect, render_template, request, url_for

from ... import cache
from ...integrations import IntegrationError
from ...integrations.http import request as http
from . import WEEKDAYS, _ics_events, bp, calendar_version, edit, events_between, state

REGIONS = {"DE-BW": "Baden-Württemberg", "DE-BY": "Bayern", "DE-BE": "Berlin", "DE-BB": "Brandenburg",
           "DE-HB": "Bremen", "DE-HH": "Hamburg", "DE-HE": "Hessen", "DE-MV": "Mecklenburg-Vorpommern",
           "DE-NI": "Niedersachsen", "DE-NW": "Nordrhein-Westfalen", "DE-RP": "Rheinland-Pfalz",
           "DE-SL": "Saarland", "DE-SN": "Sachsen", "DE-ST": "Sachsen-Anhalt", "DE-SH": "Schleswig-Holstein",
           "DE-TH": "Thüringen"}
MONTHS = ["Januar", "Februar", "März", "April", "Mai", "Juni", "Juli", "August", "September", "Oktober",
          "November", "Dezember"]
HOLIDAY_API = "https://openholidaysapi.org"
# Farben je Kind (Reihenfolge wie unter „Familienmitglieder“)
CHILD_COLORS = ["#d6409f", "#0090ff", "#30a46c", "#f76b15", "#8e4ec6", "#ffc53d"]
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


# --- Datenquellen ---------------------------------------------------------------

def _days(a: date, b: date):
    while a <= b:
        yield a
        a += timedelta(days=1)


def holidays(start: date, end: date) -> tuple[dict[date, list[dict]], str | None]:
    """{Tag: [{kind: 'public'|'school', name}]} für das eingestellte Bundesland."""
    region = state()["region"]

    def load(kind: str):
        q = urllib.parse.urlencode({"countryIsoCode": "DE", "subdivisionCode": region, "languageIsoCode": "DE",
                                    "validFrom": start.isoformat(), "validTo": end.isoformat()})
        status, d = http("GET", f"{HOLIDAY_API}/{kind}?{q}", timeout=15)
        if status != 200 or not isinstance(d, list):
            raise IntegrationError(f"Feiertage/Ferien nicht abrufbar (HTTP {status})")
        return d

    out: dict[date, list[dict]] = {}
    try:
        for kind, api in (("public", "PublicHolidays"), ("school", "SchoolHolidays")):
            for h in cache.cached(f"family:hol:{api}:{region}:{start}:{end}", 86400, lambda api=api: load(api)):
                # bundesweit oder für dieses Land
                if not h.get("nationwide") and region not in {x.get("code") for x in h.get("subdivisions", [])}:
                    continue
                name = next((n["text"] for n in h.get("name", []) if n.get("language") == "DE"), "")
                a, b = date.fromisoformat(h["startDate"]), date.fromisoformat(h["endDate"])
                for d in _days(max(a, start), min(b, end)):
                    out.setdefault(d, []).append({"kind": kind, "name": name})
    except IntegrationError as e:
        return out, str(e)
    return out, None


def kita_days(start: date, end: date) -> tuple[dict[date, list[dict]], str | None]:
    """{Tag: [{id, label, who, source}]} – selbst eingetragen und aus der Kita-ICS-Adresse."""
    s = state()
    out: dict[date, list[dict]] = {}
    for k in s["kita_days"]:
        a, b = date.fromisoformat(k["from"]), date.fromisoformat(k["to"])
        for d in _days(max(a, start), min(b, end)):
            out.setdefault(d, []).append({**k, "source": "manual"})
    err = None
    if s["kita_ics"]:
        try:
            evs = cache.cached(f"family:kita-ics:{s['kita_ics']}:{start}:{end}", 3600,
                               lambda: _ics_events(s["kita_ics"], start, end))
            for e in evs:
                if e["all_day"]:        # nur ganztägige Einträge sind Schließtage – ein Elternabend um 19 Uhr nicht
                    out.setdefault(e["day"], []).append({"id": "", "label": e["title"], "who": "", "source": "ics"})
        except Exception as e:  # noqa: BLE001 – ICS der Kita darf den Kalender nicht kippen
            err = f"Kita-Kalender: {e}"
    return out, err


def child_color(who: str) -> str:
    members = [m.strip() for m in state()["members"].split(",") if m.strip()]
    i = members.index(who) if who in members else sum(map(ord, who))
    return CHILD_COLORS[i % len(CHILD_COLORS)]


def attendance(start: date, end: date, closures: dict | None = None,
               hol: dict | None = None) -> dict[date, list[dict]]:
    """Wer an welchem Tag in die Kita geht – aus dem Wochenplan je Kind,
    ohne Feiertage und ohne Schließtage (für alle oder genau dieses Kind)."""
    plan = state()["kita_plan"]
    if not plan:
        return {}
    if closures is None:
        closures, _ = kita_days(start, end)
    if hol is None:
        hol, _ = holidays(start, end)
    out: dict[date, list[dict]] = {}
    for d in _days(start, end):
        if any(h["kind"] == "public" for h in hol.get(d, [])):
            continue
        closed = closures.get(d, [])
        for p in plan:
            if d.weekday() not in p["days"] or d.isoformat() < p["from"] or (p.get("to") and d.isoformat() > p["to"]):
                continue
            if any(not c.get("who") or c["who"] == p["who"] for c in closed):
                continue
            out.setdefault(d, []).append({"who": p["who"], "bring": p.get("bring", ""), "pick": p.get("pick", ""),
                                          "color": child_color(p["who"])})
    for v in out.values():
        v.sort(key=lambda a: a["who"])
    return out


def handover_people(s: dict | None = None) -> list[str]:
    """Wer bringen und abholen kann: eigene Liste, sonst alle Familienmitglieder ohne Kita-Tage (die Erwachsenen)."""
    s = s or state()
    if s["handover"].get("people"):
        return list(s["handover"]["people"])
    kids = {p["who"] for p in s["kita_plan"]}
    return [m.strip() for m in s["members"].split(",") if m.strip() and m.strip() not in kids]


def handover(start: date, end: date, att: dict | None = None) -> dict[date, dict]:
    """Wer bringt, wer holt – je Kita-Tag: {Tag: {"bring": Name, "pick": Name}} ("" = noch offen).
    Grundlage ist der Wochenplan; einzelne Tage können abweichen. Nur für Tage, an denen ein Kind in die Kita geht."""
    h = state()["handover"]
    if att is None:
        att = attendance(start, end)
    out = {}
    for d in _days(start, end):
        if not att.get(d):
            continue
        usual = h["week"].get(str(d.weekday()), {})
        special = h["days"].get(d.isoformat(), {})
        out[d] = {role: special[role] if role in special else usual.get(role, "") for role in ("bring", "pick")}
    return out


def kita_upcoming(days: int = 14) -> list[dict]:
    """Nächste Kita-Schließtage (für den Hinweis auf der Startseite), zusammenhängende Tage gebündelt."""
    today = date.today()
    found, _ = kita_days(today, today + timedelta(days=days))
    out: list[dict] = []
    for d in sorted(found):
        if d.weekday() >= 5:
            continue
        label = ", ".join(sorted({k["label"] + (f" ({k['who']})" if k.get("who") else "") for k in found[d]}))
        gap = [out[-1]["to"] + timedelta(days=i) for i in range(1, (d - out[-1]["to"]).days)] if out else []
        if out and out[-1]["label"] == label and all(g.weekday() >= 5 for g in gap):   # nur über ein Wochenende hinweg bündeln
            out[-1]["to"] = d
        else:
            out.append({"from": d, "to": d, "label": label})
    for o in out:
        o["in_days"] = (o["from"] - today).days
    return out


# --- Seiten ---------------------------------------------------------------------

def _month_arg() -> tuple[int, int]:
    m = re.fullmatch(r"(\d{4})-(\d{1,2})", request.args.get("m", ""))
    today = date.today()
    y, mo = (int(m.group(1)), int(m.group(2))) if m else (today.year, today.month)
    if not (1 <= mo <= 12 and 2000 <= y <= 2100):
        y, mo = today.year, today.month
    return y, mo


def month_data(y: int, mo: int) -> dict:
    """Alles für ein Monatsraster (Wochen ab Montag, mit Rand-Tagen)."""
    first = date(y, mo, 1)
    start = first - timedelta(days=first.weekday())            # Montag vor dem 1.
    last = date(y, mo, calendar.monthrange(y, mo)[1])
    end = last + timedelta(days=6 - last.weekday())             # Sonntag nach dem Letzten
    evs, errors = events_between(start, end)
    hol, hol_err = holidays(start, end)
    kita, kita_err = kita_days(start, end)
    errors += [e for e in (hol_err, kita_err) if e]
    att = attendance(start, end, kita, hol)
    hand = handover(start, end, att)
    today = date.today()
    weeks, week = [], []
    prev_school: list[str] = []
    for d in _days(start, end):
        school = [h["name"] for h in hol.get(d, []) if h["kind"] == "school"]
        # Ferienname nur am ersten Tag der Ferien und am Wochenanfang ausschreiben, sonst reicht der Balken
        label = school[0] if school and (school != prev_school or d.weekday() == 0) else ""
        prev_school = school
        week.append({"date": d, "in_month": d.month == mo, "today": d == today, "weekend": d.weekday() >= 5,
                     "events": [e for e in evs if e["day"] == d], "kita": kita.get(d, []), "att": att.get(d, []),
                     "handover": hand.get(d),
                     "public": [h["name"] for h in hol.get(d, []) if h["kind"] == "public"],
                     "school": school, "school_label": label})
        if len(week) == 7:
            weeks.append(week)
            week = []
    plan = [{**p, "color": child_color(p["who"])} for p in state()["kita_plan"]]
    return {"weeks": weeks, "weeks_n": len(weeks), "title": f"{MONTHS[mo - 1]} {y}", "weekdays": WEEKDAYS,
            "prev_m": (first - timedelta(days=1)).strftime("%Y-%m"), "next_m": (last + timedelta(days=1)).strftime("%Y-%m"),
            "this_m": f"{y}-{mo:02d}", "is_current": (y, mo) == (today.year, today.month), "errors": errors,
            "plan": plan, "children": sorted({p["who"] for p in plan}), "today": today,
            "people": handover_people(), "handover_week": state()["handover"]["week"]}


@bp.route("/kalender")
def month():
    y, mo = _month_arg()
    calendar_version()                  # verwirft gemerkte Termine, wenn sich ein Kalender geändert hat
    md = month_data(y, mo)
    s = state()
    members = [m.strip() for m in s["members"].split(",") if m.strip()]
    sel = request.args.get("d", "")
    today = md["today"]
    selected = sel if re.fullmatch(r"\d{4}-\d{2}-\d{2}", sel) else (today.isoformat() if md["is_current"]
                                                                  else date(y, mo, 1).isoformat())
    return render_template("family/kalender.html", **md, members=members, selected=selected,
                           region=REGIONS.get(s["region"], s["region"]),
                           kita_list=sorted(s["kita_days"], key=lambda k: k["from"]))


def _member(s: dict, who: str) -> str | None:
    """Name aus dem Formular: sind Familienmitglieder eingetragen, zählen nur diese (sonst freier Text)."""
    who = who.strip()[:30]
    members = [m.strip() for m in s["members"].split(",") if m.strip()]
    return who if who and (not members or who in members) else None


@bp.route("/kalender/kita", methods=["POST"])
def kita_save():
    f = request.form
    with edit() as s:
        back = f.get("m", "")
        if f.get("act") == "delete":
            s["kita_days"] = [k for k in s["kita_days"] if k["id"] != f.get("id")]
        else:
            try:
                a = date.fromisoformat(f.get("from", ""))
                b = date.fromisoformat(f.get("to") or f.get("from", ""))
            except ValueError:
                abort(400, "Ungültiges Datum.")
            if b < a:
                a, b = b, a
            if (b - a).days > 366:
                abort(400, "Zeitraum zu lang.")
            s["kita_days"].append({"id": uuid.uuid4().hex[:8], "from": a.isoformat(), "to": b.isoformat(),
                                   "label": (f.get("label", "").strip() or "Kita geschlossen")[:60],
                                   "who": _member(s, f.get("who", "")) or ""})
            back = back or a.strftime("%Y-%m")
    m = back if re.fullmatch(r"\d{4}-\d{2}", back) else ""
    return redirect(url_for(".month", m=m or None) + "#kita")


@bp.route("/kalender/plan", methods=["POST"])
def kita_plan_save():
    """Wochenplan je Kind: an welchen Wochentagen es ab wann in die Kita geht."""
    f = request.form
    with edit() as s:
        if f.get("act") == "delete":
            s["kita_plan"] = [p for p in s["kita_plan"] if p["id"] != f.get("id")]
        else:
            who = _member(s, f.get("who", ""))
            days = sorted({int(x) for x in f.getlist("day") if x.isdigit() and 0 <= int(x) <= 6})
            if not who or not days:
                flash("Bitte Kind und mindestens einen Wochentag wählen.", "error")
                return redirect(url_for(".month", m=f.get("m") or None) + "#plan")
            try:
                a = date.fromisoformat(f.get("from") or date.today().isoformat())
                b = date.fromisoformat(f["to"]) if f.get("to") else None
            except ValueError:
                abort(400, "Ungültiges Datum.")
            bring, pick = f.get("bring", ""), f.get("pick", "")
            known = {p["id"] for p in s["kita_plan"]}
            entry = {"id": f.get("id") if f.get("id") in known else uuid.uuid4().hex[:8], "who": who, "days": days, "from": a.isoformat(),
                     "to": b.isoformat() if b and b >= a else "",
                     "bring": bring if _TIME.match(bring) else "", "pick": pick if _TIME.match(pick) else ""}
            s["kita_plan"] = [p for p in s["kita_plan"] if p["id"] != entry["id"]] + [entry]
    m = f.get("m", "")
    return redirect(url_for(".month", m=m if re.fullmatch(r"\d{4}-\d{2}", m) else None) + "#plan")


@bp.route("/kalender/handover", methods=["POST"])
def handover_set():
    """Für einen Tag festlegen, wer bringt oder holt (Antippen auf der Startseite oder im Kalender)."""
    f = request.form
    role, who = f.get("role"), f.get("who", "").strip()
    try:
        d = date.fromisoformat(f.get("date", ""))
    except ValueError:
        abort(400, "Ungültiges Datum.")
    with edit() as s:
        if role not in ("bring", "pick") or (who and who not in handover_people(s)):
            abort(400, "Unbekannte Person.")
        h = s["handover"]
        day = dict(h["days"].get(d.isoformat(), {}))
        if who == h["week"].get(str(d.weekday()), {}).get(role, ""):
            day.pop(role, None)                 # wie im Wochenplan – keine Ausnahme nötig
        else:
            day[role] = who                     # "" = ausdrücklich offen
        if day:
            h["days"][d.isoformat()] = day
        else:
            h["days"].pop(d.isoformat(), None)
        cutoff = (date.today() - timedelta(days=60)).isoformat()
        h["days"] = {k: v for k, v in h["days"].items() if k >= cutoff}      # alte Ausnahmen aufräumen
    usual = h["week"].get(str(d.weekday()), {})
    now = {r: day[r] if r in day else usual.get(r, "") for r in ("bring", "pick")}
    if request.headers.get("Accept", "").startswith("application/json"):
        return now
    return redirect(url_for(".month", m=d.strftime("%Y-%m"), d=d.isoformat()))


@bp.route("/kalender/handover/week", methods=["POST"])
def handover_week():
    """Wochenplan: wer an welchem Wochentag üblicherweise bringt und holt, und wer dafür zur Auswahl steht."""
    f = request.form
    with edit() as s:
        people = list(dict.fromkeys(p.strip()[:30] for p in f.get("people", "").split(",") if p.strip()))[:12]
        s["handover"]["people"] = people
        allowed = set(people or handover_people({**s, "handover": {**s["handover"], "people": []}}))
        week = {}
        for wd in range(7):
            entry = {r: f.get(f"{r}_{wd}", "") for r in ("bring", "pick")}
            entry = {r: v for r, v in entry.items() if v in allowed}
            if entry:
                week[str(wd)] = entry
        s["handover"]["week"] = week
        # Ausnahmen mit Personen, die es nicht mehr gibt, auf „offen“ setzen
        for day in s["handover"]["days"].values():
            for r in list(day):
                if day[r] and day[r] not in allowed:
                    day[r] = ""
    m = f.get("m", "")
    return redirect(url_for(".month", m=m if re.fullmatch(r"\d{4}-\d{2}", m) else None) + "#handover")
