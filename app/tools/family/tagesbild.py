"""Tagesbild: der Tag als Bildkarte für Kinder, die noch nicht lesen – wer geht in die Kita und wer bleibt zu Hause,
wer bringt und holt, was anziehen, was ist besonders (Geburtstag, Termin, Müllauto).

Es gibt immer zwei Karten, heute und morgen. Abends zeigt die Kachel schon morgen."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from . import WEATHER_SYM, birthdays, is_birthday, waste

SWITCH_AT = 18          # ab dieser Stunde zeigt die Kachel morgen (Gute-Nacht-Frage: „Ist morgen Kita?“)
MAX_SPECIALS = 5
WEEKDAYS_LONG = ["Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag"]


def _kids(s: dict, d: date, going: list[dict], public: list[str], closed: list[dict]) -> list[dict]:
    """Je Kind: Kita oder zu Hause. Fällt ein Kita-Tag aus, steht der Grund dabei."""
    from .kalender import child_color
    at_kita = {a["who"]: a for a in going}
    out = []
    for who in sorted({p["who"] for p in s["kita_plan"]}):
        a = at_kita.get(who)
        if a:
            out.append({"who": who, "color": a["color"], "where": "kita", "note": f"bis {a['pick']}" if a.get("pick") else "", "off": False})
            continue
        planned = any(d.weekday() in p["days"] and p["from"] <= d.isoformat() and (not p.get("to") or d.isoformat() <= p["to"])
                      for p in s["kita_plan"] if p["who"] == who)
        off = planned and (bool(public) or any(not c.get("who") or c["who"] == who for c in closed))
        out.append({"who": who, "color": child_color(who), "where": "home", "off": off,
                    "note": ("Feiertag" if public else "Kita zu") if off else ""})
    return out


def _specials(s: dict, d: date, public: list[str], evs: list[dict], bdays: list[dict], pickups: list[dict]) -> list[dict]:
    out = [{"kind": "holiday", "icon": "star", "text": name} for name in public]
    for b in bdays:
        if b["date"] != d:
            continue
        age = b.get("age")
        out.append({"kind": "birthday", "icon": "cake",
                    "text": b["item"]["name"] + (f" {'werden' if isinstance(age, str) else 'wird'} {age}" if age else "")})
    out += [{"kind": "waste", "icon": "truck", "text": p["title"], "tone": p["tone"]} for p in pickups if p["day"] == d]
    skip_birthdays = s.get("birthdays_cal", True)             # stehen schon mit Torte oben
    out += [{"kind": "event", "icon": "calendar", "text": e["title"], "time": e["time"] or "", "color": e.get("color", "")}
            for e in evs if e["day"] == d and not (skip_birthdays and is_birthday(e))]
    return out[:MAX_SPECIALS]


def cards(s: dict, evs: list[dict], wx: dict | None, show: dict[str, bool], now: datetime | None = None) -> dict:
    """{"auto": 0|1, "days": [heute, morgen]} – `auto` ist die Karte, die gerade gilt.

    evs: Termine der nächsten Tage (schon geladen), wx: Wetter mit Stundenvorhersage oder None,
    show: was die Familie eingeschaltet hat (Wetter und Anzieh-Hinweis richten sich danach)."""
    from .kalender import MONTHS, attendance, handover, holidays, kita_days
    from .wear import hint
    now = now or datetime.now()
    today = now.date()
    tomorrow = today + timedelta(days=1)
    hol, _ = holidays(today, tomorrow)
    closures, _ = kita_days(today, tomorrow)
    att = attendance(today, tomorrow, closures, hol)
    hand = handover(today, tomorrow, att)
    bdays = [b for b in birthdays(1, evs) if b["in_days"] in (0, 1)]
    pickups, _ = waste()                 # gleiche Abfrage wie die Müll-Kachel (ihr Zwischenspeicher kennt nur einen Zeitraum)
    days = []
    for i, d in enumerate((today, tomorrow)):
        public = [h["name"] for h in hol.get(d, []) if h["kind"] == "public"]
        fc = wx["days"][i] if wx and show.get("weather") and len(wx.get("days", [])) > i else None
        wear = hint(wx["hourly"], now, d) if wx and show.get("wear") else None
        card = {"date": d, "label": "Morgen" if i else "Heute", "weekday": WEEKDAYS_LONG[d.weekday()], "wd": d.weekday(),
                "date_long": f"{d.day}. {MONTHS[d.month - 1]}",
                "kids": _kids(s, d, att.get(d, []), public, closures.get(d, [])), "handover": hand.get(d),
                "weather": {"sym": WEATHER_SYM.get(fc["icon"], "cloud"), "max": fc["max"], "min": fc["min"], "rain": fc["rain"]} if fc else None,
                "wear": wear["things"] if wear else [],
                "specials": _specials(s, d, public, evs, bdays, pickups)}
        card["empty"] = not (card["kids"] or card["weather"] or card["wear"] or card["specials"])
        days.append(card)
    return {"auto": 1 if now.hour >= SWITCH_AT else 0, "days": days}
