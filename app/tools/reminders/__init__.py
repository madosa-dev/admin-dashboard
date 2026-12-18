"""Erinnerungen: Fristen (Verträge, Versicherungen, TÜV, Ausweise, Garantien …) und
Geburtstage mit Geschenkideen. Dazu automatisch Domain-Verlängerungen (IONOS) und
Zertifikate (Proxy Manager). Erinnert per Benachrichtigung.
"""

from __future__ import annotations

import calendar
import uuid
from datetime import date, datetime, timedelta

from flask import Blueprint, flash, redirect, render_template, request, url_for

from ... import cache, integrations, storage
from ...integrations import IntegrationError, notify
from .. import Tool

bp = Blueprint("reminders", __name__)
STORE = "reminders"
DEFAULTS = {"deadlines": [], "birthdays": [], "notified": {}, "wishlist_url": "",
            "domain_remind_days": 30}
CATEGORIES = {"vertrag": "📄 Vertrag", "versicherung": "🛡️ Versicherung", "auto": "🚗 Auto / TÜV",
              "ausweis": "🪪 Ausweis / Pass", "garantie": "🧾 Garantie", "gesundheit": "🩺 Gesundheit",
              "steuer": "💶 Steuer / Finanzen", "sonstiges": "📌 Sonstiges"}
REPEATS = {"": "einmalig", "1": "jeden Monat", "3": "alle 3 Monate", "6": "alle 6 Monate", "12": "jährlich",
           "24": "alle 2 Jahre"}


def state() -> dict:
    return storage.load(STORE, DEFAULTS)


def _days(value, default: int) -> int:
    """Tage aus Formular/Datei als Zahl 0–365; alles andere → Vorgabe."""
    try:
        return max(0, min(365, int(value)))
    except (TypeError, ValueError):
        return default


def add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def next_occurrence(item: dict, today: date) -> date | None:
    """Nächster Termin ≥ heute (bei Wiederholung), sonst das Datum selbst."""
    try:
        d = date.fromisoformat(item["date"])
    except (KeyError, ValueError):
        return None
    try:
        rep = int(item.get("repeat") or 0)
    except ValueError:
        rep = 0
    if rep > 0:
        first, k = d, 0
        while d < today:        # immer vom Ausgangsdatum rechnen – sonst rutscht der 31. dauerhaft auf den 28.
            k += 1
            d = add_months(first, k * rep)
    return d


def next_birthday(b: dict, today: date) -> tuple[date, int | None]:
    m, d = int(b["month"]), int(b["day"])
    day = min(d, calendar.monthrange(today.year, m)[1])
    nxt = date(today.year, m, day)
    if nxt < today:
        nxt = date(today.year + 1, m, min(d, calendar.monthrange(today.year + 1, m)[1]))
    age = nxt.year - int(b["year"]) if b.get("year") else None
    return nxt, age


def auto_items() -> list[dict]:
    """Automatische Einträge: Domains (IONOS) – gecacht 6 h."""
    def load():
        items = []
        if integrations.configured("ionos"):
            try:
                from ...integrations.http import request as http
                from ...integrations.ionos_api import API_BASE
                root = API_BASE.replace("/dns/v1", "")
                st, data = http("GET", f"{root}/domains/v1/domainitems?includeDomainStatus=true",
                                headers={"X-API-Key": integrations.section("ionos")["api_key"]})
                for dom in (data or {}).get("domains", []) if st == 200 else []:
                    renew = ((dom.get("status") or {}).get("provisioningStatus") or {}).get("setToRenewOn")
                    if renew:
                        items.append({"id": f"domain:{dom['name']}", "title": f"Domain {dom['name']} verlängert sich",
                                      "date": renew[:10], "category": "vertrag", "auto": True,
                                      "notes": "Automatische Verlängerung bei IONOS – kündigen nur, wenn du sie nicht mehr brauchst.",
                                      "remind_days": state()["domain_remind_days"]})
            except IntegrationError:
                pass
        return items
    return cache.cached("reminders:auto", 6 * 3600, load)


def upcoming(days: int = 60, today: date | None = None) -> list[dict]:
    """Alle Termine der nächsten Tage (Fristen + Geburtstage), sortiert."""
    today = today or date.today()
    s = state()
    out = []
    for it in s["deadlines"] + auto_items():
        d = next_occurrence(it, today)
        if d and -7 <= (d - today).days <= days:
            out.append({"kind": "deadline", "date": d, "in_days": (d - today).days, "item": it,
                        "label": CATEGORIES.get(it.get("category"), "📌")})
    for b in s["birthdays"]:
        d, age = next_birthday(b, today)
        if (d - today).days <= days:
            out.append({"kind": "birthday", "date": d, "in_days": (d - today).days, "item": b, "age": age,
                        "label": "🎂 Geburtstag"})
    return sorted(out, key=lambda x: x["date"])


LATE_DAYS = 7           # so lange nach dem Termin wird eine verpasste Erinnerung noch nachgeholt


def stage(in_days: int, remind: int) -> int | None:
    """Welche Erinnerung gerade dran ist: die zuletzt erreichte Schwelle – Vorlauf, 1 (morgen) oder 0 (heute).

    Nicht „genau an dem Tag“: Lief das Dashboard an dem Tag nicht, ging die Nachricht nicht raus oder kam der Eintrag
    erst später dazu, wird die Erinnerung beim nächsten Lauf nachgeholt. None: Vorlauf noch nicht erreicht."""
    reached = [t for t in {remind, 1, 0} if t >= in_days]
    return min(reached) if reached else None


def due(s: dict, today: date) -> list[tuple[str, str]]:
    """Fällige Erinnerungen als (Schlüssel, Text) – ohne die schon verschickten."""
    todo = upcoming(400, today)
    # wiederholte Fristen springen am Tag danach auf den nächsten Termin: den gerade verstrichenen auch ansehen
    for it in s["deadlines"] + auto_items():
        d = next_occurrence(it, today - timedelta(days=LATE_DAYS))
        if d and d < today and next_occurrence(it, today) != d:
            todo.append({"kind": "deadline", "date": d, "in_days": (d - today).days, "item": it,
                         "label": CATEGORIES.get(it.get("category"), "📌")})
    out = []
    for u in sorted(todo, key=lambda x: x["date"]):
        it, n = u["item"], u["in_days"]
        st = stage(n, _days(it.get("remind_days"), 7 if u["kind"] == "birthday" else 30))
        key = f"{u['kind']}:{it.get('id')}:{u['date']}:{st}"
        if st is None or n < -LATE_DAYS or s["notified"].get(key):
            continue
        when = "heute" if n == 0 else "morgen" if n == 1 else f"in {n} Tagen"
        if u["kind"] == "birthday":
            age = f" ({u['age']})" if u.get("age") else ""
            ideas = f" – Ideen: {it['ideas']}" if it.get("ideas") else ""
            out.append((key, f"🎂 {it['name']}{age} hat {when} Geburtstag{ideas}"))
        elif n < 0:
            ago = "gestern" if n == -1 else f"vor {-n} Tagen"
            out.append((key, f"{u['label'].split(' ')[0]} {it['title']}: war {ago} fällig ({u['date']:%d.%m.%Y})"))
        else:
            out.append((key, f"{u['label'].split(' ')[0]} {it['title']}: {when} ({u['date']:%d.%m.%Y})"))
    return out


def job(now: datetime | None = None) -> None:
    """Stündlich: je Eintrag und Schwelle (Vorlauf, morgen, heute) einmal erinnern – Verpasstes wird nachgeholt."""
    if not integrations.configured("notify"):
        return
    now = now or datetime.now()
    if now.hour < 8:  # nicht nachts piepen
        return
    today = now.date()
    todo = due(state(), today)
    # erst als erinnert merken, wenn die Nachricht wirklich rausging – sonst in der nächsten Stunde noch einmal
    sent = bool(todo) and not notify.send("Erinnerungen", "\n".join(text for _, text in todo), tags=["bell"])
    cutoff = (today - timedelta(days=400)).isoformat()
    with storage.locked(STORE, DEFAULTS) as s:      # frisch lesen: wurde währenddessen etwas gespeichert, bleibt es erhalten
        s["notified"] = {k: v for k, v in s["notified"].items() if v >= cutoff}       # alte Einträge aufräumen
        if sent:
            s["notified"].update({k: today.isoformat() for k, _ in todo})


def summary() -> str:
    try:
        n = [u for u in upcoming(30) if u["in_days"] >= 0]
    except Exception:  # noqa: BLE001
        return ""
    if not n:
        return "Nichts in den nächsten 30 Tagen"
    first = n[0]
    name = first["item"].get("name") or first["item"].get("title")
    return f"{len(n)} in 30 Tagen · als Nächstes: {name} ({first['date']:%d.%m.})"


# --- Routen -----------------------------------------------------------------

@bp.route("/")
def index():
    s = state()
    today = date.today()
    deadlines = sorted(s["deadlines"], key=lambda it: next_occurrence(it, today) or date.max)
    for it in deadlines:
        it["_next"] = next_occurrence(it, today)
    birthdays = []
    for b in s["birthdays"]:
        d, age = next_birthday(b, today)
        birthdays.append({**b, "_next": d, "_age": age, "_in": (d - today).days})
    birthdays.sort(key=lambda b: b["_in"])
    edit_id = request.args.get("edit")
    edit = next((x for x in s["deadlines"] + s["birthdays"] if x["id"] == edit_id), None)
    return render_template("reminders/index.html", s=s, up=upcoming(60), deadlines=deadlines, birthdays=birthdays,
                           auto=auto_items(), cats=CATEGORIES, repeats=REPEATS, today=today, edit=edit,
                           tab=request.args.get("tab", "fristen"))


@bp.route("/deadline", methods=["POST"])
def save_deadline():
    s = state()
    f = request.form
    try:
        date.fromisoformat(f.get("date", ""))
    except ValueError:
        flash("Bitte ein gültiges Datum angeben.", "error")
        return redirect(url_for(".index"))
    item = {"id": f.get("id") or uuid.uuid4().hex[:10], "title": f.get("title", "").strip()[:120] or "Ohne Titel",
            "date": f["date"], "category": f.get("category", "sonstiges"),
            "repeat": f.get("repeat", "") if f.get("repeat", "") in REPEATS else "",
            "remind_days": _days(f.get("remind_days"), 30), "notes": f.get("notes", "").strip()[:500],
            "link": f.get("link", "").strip()[:300]}
    s["deadlines"] = [x for x in s["deadlines"] if x["id"] != item["id"]] + [item]
    storage.save(STORE, s)
    flash(f"„{item['title']}“ gespeichert.", "ok")
    return redirect(url_for(".index", tab="fristen"))


@bp.route("/birthday", methods=["POST"])
def save_birthday():
    s = state()
    f = request.form
    try:
        d = date.fromisoformat(f.get("date", ""))
    except ValueError:
        flash("Bitte ein gültiges Datum angeben.", "error")
        return redirect(url_for(".index", tab="geburtstage"))
    item = {"id": f.get("id") or uuid.uuid4().hex[:10], "name": f.get("name", "").strip()[:80] or "Ohne Namen",
            "day": d.day, "month": d.month, "year": d.year if f.get("year_known") == "1" else None,
            "remind_days": _days(f.get("remind_days"), 7), "ideas": f.get("ideas", "").strip()[:500],
            "wishlist": f.get("wishlist", "").strip()[:300], "family": f.get("family") == "1"}
    s["birthdays"] = [x for x in s["birthdays"] if x["id"] != item["id"]] + [item]
    storage.save(STORE, s)
    flash(f"Geburtstag von {item['name']} gespeichert.", "ok")
    return redirect(url_for(".index", tab="geburtstage"))


@bp.route("/delete", methods=["POST"])
def delete():
    s = state()
    i = request.form.get("id")
    s["deadlines"] = [x for x in s["deadlines"] if x["id"] != i]
    s["birthdays"] = [x for x in s["birthdays"] if x["id"] != i]
    storage.save(STORE, s)
    flash("Gelöscht.", "ok")
    return redirect(url_for(".index", tab=request.form.get("tab", "fristen")))


@bp.route("/settings", methods=["POST"])
def save_settings():
    s = state()
    s["wishlist_url"] = request.form.get("wishlist_url", "").strip()
    s["domain_remind_days"] = _days(request.form.get("domain_remind_days"), 30)
    storage.save(STORE, s)
    cache.clear("reminders:")
    flash("Gespeichert.", "ok")
    return redirect(url_for(".index", tab=request.form.get("tab", "fristen")))


TOOL = Tool(
    slug="reminders", name="Erinnerungen", icon="🔔", blueprint=bp, endpoint="reminders.index", summary=summary,
    description="Fristen, Verträge, TÜV, Ausweise und Geburtstage mit Geschenkideen – mit rechtzeitiger Nachricht.",
    jobs=[("notify", 3600, job)],
    about="Fristen, die man sonst vergisst: Verträge, Versicherungen, TÜV, Ausweise, Garantien – und Geburtstage mit "
          "Geschenkideen. Das Dashboard schickt rechtzeitig eine Nachricht aufs Handy: einige Tage vorher, am Vortag und am Tag "
          "selbst.",
    optional=["notify", "ionos"],
)
